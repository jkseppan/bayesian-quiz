"""The repo's CRPS and points functions against numerically integrated references. See README.md."""
import json
import math
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

import pytest

from bayesian_quiz import scoring

HERE = Path(__file__).parent
LOGNORMAL = json.loads((HERE / "crps_lognormal_reference.json").read_text())
NORMAL = json.loads((HERE / "crps_normal_reference.json").read_text())
LOG_SCALE = json.loads((HERE / "crps_log_scale_reference.json").read_text())
POINTS = json.loads((HERE / "points_reference.json").read_text())
TOL = 1e-9

# The same 1e-9 holds for crps_estimate on the log scale. It must take logarithms of the stored
# best guess, factor and answer; |ln y| stays below about 600 here, so ln m - ln y is off by at
# most ~1e-13 absolute and so is the CRPS (its slope in either argument is at most about 1).
# For points, 100 exp(-c) with c the CRPS over (ln) Scale changes by under 40 times the error
# in c. Anything near 1e-9 is a mistake in the code, not rounding.

worst = {}  # name -> (error by the target's rule, pure relative error, row)


def check(name, got, row, tol, key="crps"):
    ref = Decimal(row[key])
    assert math.isfinite(got), (name, got, row)
    diff = abs(Decimal(got) - ref)
    err = float(diff / max(abs(ref), Decimal(1)))
    rel = float(diff / abs(ref))
    prev = worst.get(name, (0.0, 0.0, None))
    worst[name] = (max(err, prev[0]), max(rel, prev[1]), row if err >= prev[0] else prev[2])
    assert err <= tol, f"{name}: got {got!r}, reference {row[key]}, error {err:.2e}, {row}"


@pytest.fixture(scope="module", autouse=True)
def _report(request):
    yield
    capture = request.config.pluginmanager.getplugin("capturemanager")
    with capture.global_and_fixture_disabled():
        for name, (err, rel, row) in worst.items():
            print(f"\n{name}: worst error {err:.2e} (absolute below 1); "
                  f"worst purely relative {rel:.2e}; worst set {row}")


def test_reference_file_shape():
    assert len(LOGNORMAL) == 200
    assert len(NORMAL) == 30
    assert sum(r["true_value"] <= 0 for r in LOGNORMAL) == 10
    assert len(LOG_SCALE) == 240
    assert {r["factor"] for r in LOG_SCALE} >= {1.001, 1e6}
    assert {r["best_guess"] for r in LOG_SCALE} >= {1e-12, 1e15}
    z = [math.log(r["true_value"] / r["best_guess"]) / math.log(r["factor"]) for r in LOG_SCALE
         if r["tag"] != "motivating"]
    assert min(z) == pytest.approx(-40)
    assert max(z) == pytest.approx(40)
    assert sum(r["true_value"] == r["best_guess"] for r in LOG_SCALE) >= 30
    assert sum(r["distribution"] == "lognormal" for r in POINTS) == 62
    assert sum(r["distribution"] == "normal" for r in POINTS) == 28


def ids(rows):
    return [f"{i}-{r['tag']}" for i, r in enumerate(rows)]


@pytest.mark.parametrize("row", LOGNORMAL, ids=ids(LOGNORMAL))
def test_crps_lognormal(row):
    got = scoring.crps_lognormal(row["mu_log"], row["sigma_log"], row["true_value"])
    check("crps_lognormal", got, row, TOL)


@pytest.mark.parametrize("row", LOG_SCALE, ids=ids(LOG_SCALE))
def test_crps_estimate_lognormal(row):
    got = scoring.crps_estimate("lognormal", row["best_guess"], row["factor"], row["true_value"])
    check("crps_estimate(lognormal)", got, row, TOL)


@pytest.mark.parametrize("row", POINTS, ids=ids(POINTS))
def test_points_estimate(row):
    dist = row["distribution"]
    got = scoring.points_estimate(dist, row["mu"], row["sigma"], row["true_value"], row["scale"])
    check(f"points_estimate({dist})", got, row, TOL, key="points")


@pytest.mark.parametrize("row", NORMAL, ids=ids(NORMAL))
def test_crps_normal(row):
    args = row["mean"], row["stdev"], row["true_value"]
    check("crps_normal", scoring.crps_normal(*args), row, TOL)
    assert scoring.crps_estimate("normal", *args) == scoring.crps_normal(*args)


# --- Properties of the log-scale rule: no reference values needed --------------------

FACTORS = [1.001, 1.1, 2.0, 3.0, 50.0, 1e6]
SCALES = [1.2, 2.0, 10.0, 1000.0]


def points(m, f, y, scale):
    return scoring.points_estimate("lognormal", m, f, y, scale)


def same(a, b):
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


@pytest.mark.parametrize("f", FACTORS)
@pytest.mark.parametrize("k", [1.0005, 1.3, 2.0, 10.0, 1e4])
def test_too_high_and_too_low_score_the_same(f, k):
    for y in (1e-6, 2300.0, 4e12):
        high, low = (scoring.crps_estimate("lognormal", m, f, y) for m in (y * k, y / k))
        assert same(high, low), (y, high, low)
        for scale in SCALES:
            assert same(points(y * k, f, y, scale), points(y / k, f, y, scale)), (y, scale)


@pytest.mark.parametrize("f", FACTORS)
@pytest.mark.parametrize("c", [1e-9, 0.07, 1000.0, 1e12])
def test_units_do_not_matter(f, c):
    for ratio in (0.01, 0.9, 1.0, 7.0):
        m, y = 350 * ratio, 350.0
        assert same(scoring.crps_estimate("lognormal", m, f, y),
                    scoring.crps_estimate("lognormal", c * m, f, c * y)), ratio
        for scale in SCALES:
            assert same(points(m, f, y, scale), points(c * m, f, c * y, scale)), (ratio, scale)


@pytest.mark.parametrize("f", FACTORS)
def test_points_fall_with_distance_and_stay_in_range(f):
    y = 2300.0
    for scale in SCALES:
        for sign in (-1, 1):
            # Distances in units of ln(Scale); at most 30, so that no result underflows to 0.
            got = [points(y * math.exp(sign * d * math.log(scale)), f, y, scale)
                   for d in (0, 0.1, 0.3, 1, 2, 4, 8, 15, 30)]
            assert all(0 < p <= 100 for p in got), (scale, got)
            assert all(a > b for a, b in pairwise(got)), (scale, got)


@pytest.mark.parametrize("scale", [1.0, 0.999, 0.5, 0.0, -10.0])
def test_lognormal_scale_must_exceed_one(scale):
    assert 0 < points(2000.0, 3.0, 2300.0, 1.001) <= 100
    with pytest.raises(ValueError, match=r"(?i)scale"):
        points(2000.0, 3.0, 2300.0, scale)


@pytest.mark.parametrize(("m", "f", "y"), [
    (0.0, 3.0, 2300.0), (-5.0, 3.0, 2300.0), (2000.0, 1.0, 2300.0), (2000.0, 0.5, 2300.0),
    (2000.0, 3.0, 0.0), (2000.0, 3.0, -1.0),
])
def test_lognormal_domain(m, f, y):
    with pytest.raises(ValueError):  # noqa: PT011 (the contract fixes no message)
        scoring.crps_estimate("lognormal", m, f, y)
    with pytest.raises(ValueError):  # noqa: PT011
        points(m, f, y, 10.0)

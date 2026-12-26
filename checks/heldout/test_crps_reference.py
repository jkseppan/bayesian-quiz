"""The repo's CRPS functions against numerically integrated references (see README.md)."""
import json
import math
from decimal import Decimal
from pathlib import Path

import pytest

from bayesian_quiz import scoring

HERE = Path(__file__).parent
LOGNORMAL = json.loads((HERE / "crps_lognormal_reference.json").read_text())
NORMAL = json.loads((HERE / "crps_normal_reference.json").read_text())
FACTOR_MAX = 1e6
TOL = 1e-9

# Tolerance for crps_estimate: also 1e-9, NOT loosened. exp() then log() moves mu_log and
# sigma_log by at most a few 1e-15 absolute. CRPS amplifies a shift in mu_log by at most
# about 1/sigma_log <= 100 (relative), and a shift in sigma_log by at most about
# max(1/sigma_log, sigma_log) <= 100, so the round trip costs under ~1e-12: three orders
# below the target. Anything larger is a mistake in the code, not rounding.
TOL_ROUND_TRIP = 1e-9

worst = {}  # name -> (error by the target's rule, pure relative error, row)


def check(name, got, row, tol):
    ref = Decimal(row["crps"])
    assert math.isfinite(got), (name, got, row)
    diff = abs(Decimal(got) - ref)
    err = float(diff / max(abs(ref), Decimal(1)))
    rel = float(diff / abs(ref))
    prev = worst.get(name, (0.0, 0.0, None))
    worst[name] = (max(err, prev[0]), max(rel, prev[1]), row if err >= prev[0] else prev[2])
    assert err <= tol, f"{name}: got {got!r}, reference {row['crps']}, error {err:.2e}, {row}"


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


def ids(rows):
    return [f"{i}-{r['tag']}" for i, r in enumerate(rows)]


@pytest.mark.parametrize("row", LOGNORMAL, ids=ids(LOGNORMAL))
def test_crps_lognormal(row):
    got = scoring.crps_lognormal(row["mu_log"], row["sigma_log"], row["true_value"])
    check("crps_lognormal", got, row, TOL)


IN_LIMIT = [r for r in LOGNORMAL if 1 < math.exp(r["sigma_log"]) <= FACTOR_MAX]


def test_round_trip_covers_most_sets():
    assert len(IN_LIMIT) >= 170


@pytest.mark.parametrize("row", IN_LIMIT, ids=ids(IN_LIMIT))
def test_crps_estimate_lognormal(row):
    got = scoring.crps_estimate(
        "lognormal", math.exp(row["mu_log"]), math.exp(row["sigma_log"]), row["true_value"])
    check("crps_estimate(lognormal)", got, row, TOL_ROUND_TRIP)


@pytest.mark.parametrize("row", NORMAL, ids=ids(NORMAL))
def test_crps_normal(row):
    args = row["mean"], row["stdev"], row["true_value"]
    check("crps_normal", scoring.crps_normal(*args), row, TOL)
    assert scoring.crps_estimate("normal", *args) == scoring.crps_normal(*args)

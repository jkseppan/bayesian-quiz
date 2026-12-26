"""Pass mark for the lognormal input format, plus the input parsing the contract promises."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import format_loss as fl


@pytest.fixture(scope="module")
def rows():
    result = fl.run()
    with (fl.HERE / "format_loss_report.md").open("w") as f:
        f.write(fl.report(result))
    return result


@pytest.mark.parametrize("i", range(10), ids=[q[0] for q in fl.QUESTIONS])
def test_new_format_loses_under_one_percent(rows, i):
    r = rows[i]
    assert fl.stored_as_lognormal(r["stored"]), (r["typed"], r["status"], r["stored"])
    assert r["new_loss"] < fl.PASS_PERCENT
    assert r["score_gap"] < 1e-3  # app's points vs independent points, out of 100


@pytest.mark.parametrize("i", range(10), ids=[q[0] for q in fl.QUESTIONS])
def test_scale_is_as_the_project_intends(rows, i):
    assert 74 < rows[i]["ideal"] < 76


def test_grid_is_fine_enough():
    """Doubling the grid must not move the ideal points, so the losses are not grid noise."""
    for _, _, comps, _, _ in fl.QUESTIONS:
        a, b = fl.Belief(comps), fl.Belief(comps, n=48001)
        scale = a.quantile(0.84) / 2
        assert abs(a.points(a.crps_of(comps), scale) - b.points(b.crps_of(comps), scale)) < 1e-3


@pytest.mark.parametrize("i", range(10), ids=[q[0] for q in fl.QUESTIONS])
def test_extra_mean_crps_within_one_percent(rows, i):
    """Beyond the stated pass mark: the same comparison under a proper score."""
    assert rows[i]["new_crps"] < 1.0


def test_pass_mark_can_fail():
    """Misreading the factor (squared) or the median (doubled) must cost well over 1%."""
    for r in fl.prepare():
        b, mu, s = r["belief"], *(fl.math.log(float(v)) for v in r["typed"])
        for wrong in ((mu, 2 * s), (mu + fl.math.log(2), s)):
            got = b.points(b.crps_of([(1.0, *wrong)]), r["scale"])
            assert 100 * (1 - got / r["ideal"]) > 5


@pytest.fixture(scope="module")
def active():
    app = fl.App(fl.prepare(), slug="heldout_parse")
    app.to(0, app.phase.QUESTION_ACTIVE)
    return app


@pytest.mark.parametrize(("mu", "sigma", "want"), [
    ("350", "2.5", (350, 2.5)),
    ("350", "2,5", (350, 2.5)),
    ("0,25", "1,8", (0.25, 1.8)),
    (" 350 ", " 2.5\t", (350, 2.5)),
    ("1 400 000", "2.9", (1.4e6, 2.9)),  # plain spaces
    ("1\u2009400\u2009000", "2,9", (1.4e6, 2.9)),  # thin
    ("1\u202f400\u202f000", "2.9", (1.4e6, 2.9)),  # narrow no-break
    ("1\u00a0400\u00a0000", "2.9", (1.4e6, 2.9)),  # no-break
    ("350", "1000000", (350, 1e6)),  # the largest factor allowed
], ids=["plain", "comma-factor", "comma-both", "outer-spaces", "spaces", "thin", "narrow-nbsp",
        "nbsp", "max-factor"])
def test_accepted_input(active, mu, sigma, want):
    status, est = active.post(mu, sigma)
    assert status == 200
    assert (est.mu, est.sigma) == want


@pytest.mark.parametrize(("mu", "sigma"), [
    ("350", "1"), ("350", "0.5"), ("350", "0"), ("350", "-2"), ("350", "1000001"),
    ("0", "2"), ("-5", "2"), ("\u22125", "2"), ("", "2"), ("350", ""), ("abc", "2"),
    ("nan", "2"), ("inf", "2"), ("350", "nan"), ("350", "inf"),
])
def test_rejected_input(active, mu, sigma):
    qi = active.game.state.current_question_index
    resp = active.client.post(f"/api/estimate?{active.slug}", data={"mu": "350", "sigma": "2"})
    assert resp.status_code == 200
    resp = active.client.post(f"/api/estimate?{active.slug}", data={"mu": mu, "sigma": sigma})
    assert resp.status_code == 400
    assert "<p" in resp.text
    kept = active.player.estimates[qi]
    assert (kept.mu, kept.sigma) == (350, 2)  # a rejected edit leaves the saved answer alone

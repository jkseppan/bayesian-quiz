"""Pass mark for the lognormal input format, log-scale points through the app, and parsing."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import format_loss as fl


@pytest.fixture(scope="module")
def rows():
    return fl.run()


@pytest.fixture(scope="module")
def motivating():
    return fl.run_motivating()


def test_write_report(rows, motivating):
    (fl.HERE / "format_loss_report.md").write_text(fl.report(rows, motivating))


@pytest.mark.parametrize("i", range(10), ids=[q[0] for q in fl.QUESTIONS])
def test_new_format_loses_under_one_percent(rows, i):
    r = rows[i]
    assert fl.stored_as_lognormal(r["stored"]), (r["typed"], r["status"], r["stored"])
    assert r["new_loss"] < fl.PASS_PERCENT
    assert r["score_gap"] < 1e-3  # app's points vs independent points, out of 100


@pytest.mark.parametrize("i", range(10), ids=[q[0] for q in fl.QUESTIONS])
def test_scale_is_as_the_project_intends(rows, i):
    assert rows[i]["scale"] in fl.LADDER
    assert 60 < rows[i]["ideal"] < 90
    assert 74 < rows[i]["natural_ideal"] < 76  # the normal-mode comparison keeps its own Scale


def test_unrounded_scale_gives_75_points_at_any_width():
    """Why Scale is the ratio of the 68% range: it does not depend on the player's factor."""
    for factor in (1.3, 3.0, 40.0):
        b = fl.Belief([fl.ln(5000, factor)])
        got = b.points(b.crps_log_of(b.comps), 2 * fl.math.log(factor))
        assert abs(got - 76) < 1.5


def test_grid_is_fine_enough():
    """Doubling the grid must not move the ideal points, so the losses are not grid noise."""
    for _, _, comps, _, _ in fl.QUESTIONS:
        a, b = fl.Belief(comps), fl.Belief(comps, n=48001)
        natural, logs = a.quantile(0.84) / 2, fl.math.log(a.quantile(0.84) / a.quantile(0.16))
        assert abs(a.points(a.crps_natural_of(comps), natural)
                   - b.points(b.crps_natural_of(comps), natural)) < 1e-3
        assert abs(a.points(a.crps_log_of(comps), logs)
                   - b.points(b.crps_log_of(comps), logs)) < 1e-3


@pytest.mark.parametrize("i", range(10), ids=[q[0] for q in fl.QUESTIONS])
def test_extra_mean_crps_within_one_percent(rows, i):
    """Beyond the stated pass mark: the same comparison under a proper score, in both units."""
    assert rows[i]["new_crps"] < 1.0
    assert rows[i]["new_natural_crps"] < 1.0


def test_pass_mark_can_fail():
    """A misread factor (squared) or median (doubled, tenfold) must fail the 1% mark.

    Doubling the median costs a very unsure player little on the log scale (1.6% at factor 6),
    and should: the floors here say what the mark can see, not how bad a misreading is.
    """
    for r in fl.prepare():
        b, mu, s = r["belief"], *(fl.math.log(float(v)) for v in r["typed"])
        for wrong, floor in (((mu, 2 * s), 4), ((mu + fl.math.log(2), s), 1.5),
                             ((mu + fl.math.log(10), s), 15)):
            got = b.points(b.crps_log_of([(1.0, *wrong)]), fl.math.log(r["scale"]))
            assert 100 * (1 - got / r["ideal"]) > floor, (r["name"], wrong)


def test_absurdly_low_guess_scores_far_below_ten_times_too_high(motivating):
    """Answer 2300, Scale 10: 1 x/ 1.1 earns 3.55 points and 23000 x/ 3 earns 47.85."""
    low, high = motivating
    for m, want in zip(motivating, fl.MOTIVATING_GUESSES.values(), strict=True):
        assert abs(m["mine"] - want) < 0.005  # the figures quoted, against the quadrature
        assert abs(m["app"] - m["mine"]) < 1e-6, m
    assert low["app"] < high["app"] / 10


def set_quiz(monkeypatch, slug, extra):
    monkeypatch.setenv(f"QUIZ_{slug.upper()}",
                       "Question: How many?\nAnswer: 2300\nUnit: things\n"
                       f"Distribution: lognormal\n{extra}")


def test_scale_defaults_to_a_factor_of_ten(monkeypatch):
    from bayesian_quiz.questions import load_quiz

    set_quiz(monkeypatch, "heldout_default", "")
    (q,) = load_quiz("heldout_default")
    assert q.scale == 10


@pytest.mark.parametrize("scale", ["1", "0.5", "0", "-3"])
def test_quiz_with_scale_not_above_one_is_refused(monkeypatch, scale):
    from bayesian_quiz.questions import load_quiz

    set_quiz(monkeypatch, "heldout_fine", "Scale: 1.5\n")
    assert len(load_quiz("heldout_fine")) == 1
    set_quiz(monkeypatch, "heldout_bad", f"Scale: {scale}\n")
    with pytest.raises(ValueError, match=r"(?i)scale"):
        load_quiz("heldout_bad")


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

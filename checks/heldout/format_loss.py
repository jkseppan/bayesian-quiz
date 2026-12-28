# /// script
# requires-python = ">=3.14"
# dependencies = ["numpy", "scipy", "fastapi", "jinja2", "python-multipart", "qrcode[pil]",
#                 "uvicorn", "httpx2"]
# ///
"""Points a well-informed player loses to the input format on order-of-magnitude questions.

The truth is a draw from the player's belief. A report R earns, on average,
E_{y~belief} 100 exp(-CRPS_log(R, y) / ln(Scale)), with CRPS_log taken over u = ln x.
"Ideal" reports the belief itself, unrounded. The log-normal format's report is typed as
strings, POSTed to the real app and read back.

Scale is a factor. An honest log-normal player with factor f has mean CRPS_log = ln(f)/sqrt(pi),
so with Scale = f^2 the exponent averages 1/(2 sqrt(pi)) = 0.28: about 75 points whatever f is.
f^2 is the ratio of the ends of the 68% range. Each question gets that ratio, rounded (in logs)
to the ladder of round factors an author would write.

The same questions are also played in normal mode (mean and sd), which the app scores in natural
units. That player is measured under the normal rule, with a natural-unit Scale of its own.

All scoring here is independent of the app (numerical integration over a fine grid in ln x);
the app's own points are then compared with it on each question's actual answer.

Beliefs are mixtures of normals in ln X: weights, centres and sds. One component = lognormal.
"""
import asyncio
import math
import os
import sys
from itertools import pairwise
from pathlib import Path

os.environ.setdefault("QUIZMASTER_PASS", "heldout")
sys.path.insert(0, str(Path(os.environ.get("BQ_REPO", ".")).resolve() / "src"))

import numpy as np
from scipy.integrate import quad
from scipy.optimize import brentq, minimize
from scipy.special import ndtr

HERE = Path(__file__).parent
PASS_PERCENT = 1.0
IDEAL_POINTS = 75.0  # what the normal-mode comparison's natural-unit Scale is set to give
LADDER = (1.5, 2, 3, 5, 10, 20, 30, 50, 100, 200, 300, 500, 1000)  # round factors for Scale
SLUG = "heldout_oom"


def ln(median, factor, weight=1.0):
    return weight, math.log(median), math.log(factor)


# name, unit, belief, z of the quiz file's answer in the belief, why the belief is plausible
QUESTIONS = [
    ("Lamps in a village", "lamps", [ln(347, 1.83)], 0.4,
     "Lognormal. Easy to picture; within a factor of 2."),
    ("Bolts in a footbridge", "bolts", [ln(4620, 2.37)], -0.9,
     "Lognormal. Rough count per metre times a length."),
    ("Books in a town library", "books", [ln(71300, 1.56)], 1.1,
     "Lognormal. Knows a similar library; the tightest belief."),
    ("Yearly riders of a tram line", "riders", [ln(1.447e6, 2.94)], -0.3,
     "Lognormal. Daily riders times days, both uncertain; median rounds badly (1.447)."),
    ("Bricks in a city district", "bricks", [ln(2.86e8, 4.45)], 0.7,
     "Lognormal. A chain of guesses, each off by a factor."),
    ("Grains in a silo", "grains", [ln(6.35e10, 3.49)], -1.3,
     "Lognormal. Volume over grain volume, with cubed length errors."),
    ("Messages sent by a firm in a year", "messages", [ln(1.94e7, 6.15)], 0.2,
     "Lognormal. Order of magnitude only; the widest belief."),
    ("Bees in a valley", "bees",
     [ln(8.3e5, 2.25, 0.82), ln(8.3e5, 5.2, 0.18)], 0.8,
     "Heavier tails: usually trusts hives times bees per hive, but gives 18% to having "
     "the hive count badly wrong, in either direction."),
    ("Cost of a tunnel", "euros",
     [ln(2.15e8, 1.75, 0.72), ln(5.1e8, 2.05, 0.28)], -0.5,
     "Skewed right in log space: a planned cost, with 28% on a serious overrun."),
    ("Visits to a web archive", "visits",
     [ln(5.6e9, 2.1, 0.75), ln(2.2e9, 2.8, 0.25)], 0.5,
     "Skewed left in log space: most weight on current traffic, 25% on the count "
     "covering a shorter period."),
]


class Belief:
    """A mixture in u = ln x on a uniform grid wide enough for the tails that matter."""

    def __init__(self, comps, n=24001):
        assert abs(sum(w for w, _, _ in comps) - 1) < 1e-12
        self.comps = comps
        lo = min(m - 9 * s for _, m, s in comps)
        hi = max(m + s * s + 9 * s for _, m, s in comps)
        self.u = np.linspace(lo, hi, n)
        self.x = np.exp(self.u)
        self.h = self.u[1] - self.u[0]
        self.cdf = sum(w * ndtr((self.u - m) / s) for w, m, s in comps)
        self.sf = sum(w * ndtr((m - self.u) / s) for w, m, s in comps)
        pdf = sum(w * np.exp(-0.5 * ((self.u - m) / s) ** 2) / s for w, m, s in comps)
        self.p = pdf / pdf.sum()  # probability weight of each grid point as the truth

    def quantile(self, q):
        f = lambda u: sum(w * ndtr((u - m) / s) for w, m, s in self.comps) - q  # noqa: E731
        return math.exp(brentq(f, self.u[0], self.u[-1], xtol=1e-13))

    def crps_log_of(self, comps):
        """CRPS_log of a log-space mixture at each grid point: integral of (F - 1{u>=ln y})^2 du."""
        return self._crps(comps, 1.0)

    def crps_natural_of(self, comps):
        """The same report's CRPS in the question's own units: the integral over dx = x du."""
        return self._crps(comps, self.x)

    def _crps(self, comps, weight):
        cdf = sum(w * ndtr((self.u - m) / s) for w, m, s in comps)
        sf = sum(w * ndtr((m - self.u) / s) for w, m, s in comps)
        left, right = cdf**2 * weight, sf**2 * weight
        cum = lambda f: np.concatenate(  # noqa: E731
            ([0.0], np.cumsum((f[1:] + f[:-1]) * self.h / 2)))
        right_total = cum(right[::-1])[::-1]
        return cum(left) + right_total

    def crps_of_normal(self, mean, sd):
        z = (self.x - mean) / sd
        phi = np.exp(-z * z / 2) / math.sqrt(2 * math.pi)
        return sd * (z * (2 * ndtr(z) - 1) + 2 * phi - 1 / math.sqrt(math.pi))

    def points(self, crps, unit):
        """Expected points; `unit` is Scale for a natural-unit CRPS, ln(Scale) for CRPS_log."""
        return float(100 * np.sum(self.p * np.exp(-crps / unit)))


def log_rule(m, f, y, scale):
    """Points of one log-normal answer, by adaptive quadrature: shares no code with the grid."""
    mu, s, w = math.log(m), math.log(f), math.log(y)
    below = lambda u: ndtr((u - mu) / s) ** 2  # noqa: E731
    above = lambda u: ndtr((mu - u) / s) ** 2  # noqa: E731
    total = 0.0
    for g, lo, hi in ((below, min(mu, w) - 12 * s, w), (above, w, max(mu, w) + 12 * s)):
        cuts = sorted({lo, hi, *(c for k in range(-8, 9, 2) if lo < (c := mu + k * s) < hi)})
        total += sum(quad(g, a, b, epsabs=1e-13, epsrel=1e-12)[0]
                     for a, b in pairwise(cuts))
    return 100 * math.exp(-total / math.log(scale))


def round_factor(value):
    return min(LADDER, key=lambda k: abs(math.log(k / value)))


def two_digits(value):
    """How a person types it: 2 significant digits, plain digits, no exponent."""
    rounded = float(f"{value:.1e}")
    return str(int(rounded)) if rounded >= 10 else f"{rounded:.1f}"


def best_normal(b, scale):
    """Maximise expected points under the normal (natural-unit) rule, from several starts."""
    med, lo, hi = b.quantile(0.5), b.quantile(0.16), b.quantile(0.84)

    def loss(p):
        return -b.points(b.crps_of_normal(p[0] * med, math.exp(p[1]) * med), scale)

    starts = [(m, math.log(k * (hi - lo) / 2 / med)) for m in (0.6, 1.0, 1.8)
              for k in (0.3, 0.8, 1.5)]
    runs = [minimize(loss, s, method="Nelder-Mead",
                     options={"xatol": 1e-6, "fatol": 1e-9, "maxiter": 2000}) for s in starts]
    best = min(runs, key=lambda r: r.fun)
    return best.x[0] * med, math.exp(best.x[1]) * med


def best_lognormal(b, scale):
    """Expected points of the best lognormal report: what the format could earn at most."""
    def loss(p):
        return -b.points(b.crps_log_of([(1.0, p[0], math.exp(p[1]))]), math.log(scale))

    start = [math.log(b.quantile(0.5)),
             math.log(math.log(b.quantile(0.84) / b.quantile(0.16)) / 2)]
    return -minimize(loss, start, method="Nelder-Mead").fun


def prepare():
    rows = []
    for name, unit, comps, z, why in QUESTIONS:
        b = Belief(comps)
        own = b.crps_natural_of(comps)
        natural = brentq(lambda s, b=b, own=own: b.points(own, s) - IDEAL_POINTS,
                         own.min() / 10, 1e3 * float(np.sum(b.p * own)))
        natural = float(f"{natural:.2e}")  # as an author would write it
        lo, med, hi = b.quantile(0.16), b.quantile(0.5), b.quantile(0.84)
        scale = round_factor(hi / lo)
        rows.append({
            "name": name, "unit": unit, "why": why, "belief": b, "scale": scale,
            "natural_scale": natural, "natural_ideal": b.points(own, natural),
            "answer": float(f"{b.quantile(float(ndtr(z))):.3e}"),
            "ideal": b.points(b.crps_log_of(comps), math.log(scale)),
            "lo": lo, "median": med, "hi": hi,
            "typed": (two_digits(med), two_digits(math.sqrt(hi / lo))),
        })
    return rows


class App:
    """A one-player game in the real app, driven the way tests/ drives it."""

    def __init__(self, rows, slug=SLUG):
        from fastapi.testclient import TestClient

        from bayesian_quiz.app import app
        from bayesian_quiz.state import GamePhase, games, get_or_create_game

        self.phase, self.slug = GamePhase, slug
        os.environ[f"QUIZ_{slug.upper()}"] = "\n\n".join(
            f"Question: {r['name']}?\nAnswer: {r['answer']!r}\nUnit: {r['unit']}\n"
            f"Scale: {r['scale']!r}\nDistribution: lognormal" for r in rows)
        games.pop(slug, None)
        self.game = get_or_create_game(slug)
        self.client = TestClient(app)
        resp = self.client.post(f"/api/register?{slug}", data={"nickname": "Informed"})
        assert resp.status_code == 200, resp.text
        (self.player,) = self.game.state.participants.values()

    def to(self, index, phase):
        async def go():
            for _ in range(200):
                s = self.game.state
                if s.phase == phase and s.current_question_index == index:
                    return
                await self.game.advance_phase()
            raise AssertionError(f"could not reach {phase} of question {index}")

        asyncio.run(go())

    def post(self, mu, sigma):
        """POST two strings; return (status, stored Estimate or None) for this question."""
        qi = self.game.state.current_question_index
        self.player.estimates.pop(qi, None)
        resp = self.client.post(f"/api/estimate?{self.slug}", data={"mu": mu, "sigma": sigma})
        return resp.status_code, self.player.estimates.get(qi)


def stored_as_lognormal(est):
    return est is not None and getattr(est, "dist", None) == "lognormal" \
        and est.mu > 0 and est.sigma > 1


MOTIVATING = {"answer": 2300.0, "scale": 10}  # Scale: a player with factor 3 is well informed
MOTIVATING_GUESSES = {("1", "1.1"): 3.55, ("23000", "3"): 47.85}  # typed -> points expected


def run_motivating():
    """The organiser's case through the app: absurdly low and sure, against ten times too high."""
    rows = [{"name": f"Transistors {i}", "unit": "transistors", **MOTIVATING}
            for i in range(len(MOTIVATING_GUESSES))]
    app = App(rows, slug="heldout_motivating")
    out = []
    for i, (mu, sigma) in enumerate(MOTIVATING_GUESSES):
        app.to(i, app.phase.QUESTION_ACTIVE)
        status, _ = app.post(mu, sigma)
        assert status == 200
        app.to(i, app.phase.REVEAL_ANSWER)
        mine = log_rule(float(mu), float(sigma), MOTIVATING["answer"], MOTIVATING["scale"])
        out.append({"typed": (mu, sigma), "mine": mine, "app": app.player.scores[i]})
    return out


def run():
    rows = prepare()
    app = App(rows)
    for i, r in enumerate(rows):
        b, unit = r["belief"], math.log(r["scale"])
        app.to(i, app.phase.QUESTION_ACTIVE)
        r["status"], est = app.post(*r["typed"])
        r["stored"] = est
        r["new_loss"] = r["score_gap"] = r["new_crps"] = r["new_natural_crps"] = math.nan
        excess = lambda c, own, b=b: 100 * float(  # noqa: E731
            np.sum(b.p * c) / np.sum(b.p * own) - 1)
        own_log, own_natural = b.crps_log_of(b.comps), b.crps_natural_of(b.comps)
        if stored_as_lognormal(est):
            typed = [(1.0, math.log(est.mu), math.log(est.sigma))]
            crps = b.crps_log_of(typed)
            r["new_loss"] = 100 * (1 - b.points(crps, unit) / r["ideal"])
            r["new_crps"] = excess(crps, own_log)
            r["new_natural_crps"] = excess(b.crps_natural_of(typed), own_natural)
            app.to(i, app.phase.REVEAL_ANSWER)
            r["mine"] = 100 * math.exp(-np.interp(math.log(r["answer"]), b.u, crps) / unit)
            r["app"] = app.player.scores[i]
            r["score_gap"] = abs(r["app"] - r["mine"])
        loss = lambda m, s: 100 * (  # noqa: E731
            1 - b.points(b.crps_of_normal(m, s), r["natural_scale"])  # noqa: B023
            / r["natural_ideal"])  # noqa: B023
        r["best_loss"] = loss(*best_normal(b, r["natural_scale"]))
        natural = r["median"], (r["hi"] - r["lo"]) / 2
        r["natural_loss"] = loss(*natural)
        r["natural_crps"] = excess(b.crps_of_normal(*natural), own_natural)
        r["best_log_loss"] = 100 * (1 - best_lognormal(b, r["scale"]) / r["ideal"])
    return rows


def passed(r):
    return r["new_loss"] < PASS_PERCENT  # False for nan


def report(rows, motivating):
    out = ["# Points lost to the input format", "",
           "Log-normal answers are scored on the log scale: points = 100 exp(-CRPS_log/ln(Scale)), "
           "and Scale is a factor.", "",
           "Loss is relative to reporting the belief itself. Pass: log-normal format under 1%.", "",
           "| Question | Typed | Scale | Ideal points | Loss % | App's points at the answer "
           "| Independent points | Pass |", "|---|---|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        ok = stored_as_lognormal(r["stored"])
        new = f"{r['new_loss']:.3f} | {r['app']:.3f} | {r['mine']:.3f}" if ok \
            else f"not stored as lognormal (HTTP {r['status']}, {r['stored']}) | |"
        out.append(f"| {r['name']} | {r['typed'][0]} x/ {r['typed'][1]} | {r['scale']} "
                   f"| {r['ideal']:.2f} | {new} | {'yes' if passed(r) else 'NO'} |")
    out += ["", f"{sum(map(passed, rows))} of {len(rows)} pass. Largest gap between the app's "
            f"points and the independent points: {max(r['score_gap'] for r in rows):.1e}.", "",
            "Scale is the ratio of the ends of the belief's 68% range (the square of the player's "
            "factor), rounded to a ladder of round factors. Unrounded, that gives an honest player "
            "about 75 points on any question; rounding spreads this a little.", "",
            "Points are 100 exp(-CRPS_log/ln(Scale)), which is not itself a proper score, "
            "so reporting "
            "the belief is not exactly optimal and a small negative loss is possible.", "",
            "## The organiser's case", "",
            f"Answer {MOTIVATING['answer']:g}, Scale {MOTIVATING['scale']}.", "",
            "| Typed | Independent points | App's points |", "|---|---:|---:|"]
    out += [f"| {m['typed'][0]} x/ {m['typed'][1]} | {m['mine']:.2f} | {m['app']:.2f} |"
            for m in motivating]
    out += ["", "## Against answering the same questions in normal mode", "",
            "Normal questions are still scored in the question's own units, so the points of the "
            "two modes are no longer on one scale. The two normal losses below are measured under "
            "the normal rule, against the ideal report under that rule, with a Scale in natural "
            "units that gives it 75 points. They say what a mean and sd cost within "
            "normal mode; do not "
            "subtract them from the losses above.", "",
            "Mean CRPS is a proper score. Its excess over reporting the belief itself is a "
            "percentage of that mode's own ideal, so the log-scale column says how much the typed "
            "answer loses under the rule now in force, and is not comparable with the normal "
            "column either. The like-for-like comparison of the formats is between the two "
            "natural-unit columns. It cannot be made on the log scale: a normal puts some "
            "probability at or below zero, where the logarithm does not exist, and its "
            "CRPS_log is infinite.", "",
            "| Question | Log-normal format, log-scale excess CRPS % "
            "| Log-normal format, natural-unit excess CRPS % "
            "| Natural normal, natural-unit excess CRPS % | Natural normal, points loss % "
            "| Best normal, points loss % | Best log-normal, points loss % |",
            "|---|---:|---:|---:|---:|---:|---:|"]
    out += [f"| {r['name']} | {r['new_crps']:.2f} | {r['new_natural_crps']:.2f} "
            f"| {r['natural_crps']:.1f} | {r['natural_loss']:.2f} | {r['best_loss']:.2f} "
            f"| {r['best_log_loss']:.2f} |" for r in rows]
    out += ["", "The last column is measured under the log-scale rule.", ""]
    out += [f"- {r['name']}: {r['why']} 68% range {r['lo']:.3g} to {r['hi']:.3g}, a ratio of "
            f"{r['hi'] / r['lo']:.1f}. Scale {r['scale']}; in normal mode {r['natural_scale']:g} "
            f"{r['unit']}." for r in rows]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    result = run()
    text = report(result, run_motivating())
    (HERE / "format_loss_report.md").write_text(text)
    print(text)
    sys.exit(not all(map(passed, result)))

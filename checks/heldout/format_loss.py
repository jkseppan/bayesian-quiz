# /// script
# requires-python = ">=3.14"
# dependencies = ["numpy", "scipy", "fastapi", "jinja2", "python-multipart", "qrcode[pil]",
#                 "uvicorn", "httpx2"]
# ///
"""Points a well-informed player loses to the input format on order-of-magnitude questions.

The truth is a draw from the player's belief. A report R earns, on average,
E_{y~belief} 100 exp(-CRPS(R, y) / Scale). "Ideal" reports the belief itself, unrounded.
The new format's report is typed as strings, POSTed to the real app and read back.

All scoring here is independent of the app (numerical integration over a fine grid in ln x);
the app's own points are then compared with it on each question's actual answer.

Beliefs are mixtures of normals in ln X: weights, centres and sds. One component = lognormal.
"""
import asyncio
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("QUIZMASTER_PASS", "heldout")
sys.path.insert(0, str(Path(os.environ.get("BQ_REPO", ".")).resolve() / "src"))

import numpy as np
from scipy.optimize import brentq, minimize
from scipy.special import ndtr

HERE = Path(__file__).parent
PASS_PERCENT = 1.0
IDEAL_POINTS = 75.0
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

    def crps_of(self, comps):
        """CRPS of a log-space mixture at every grid point: integral of (F - 1{x>=y})^2 dx."""
        cdf = sum(w * ndtr((self.u - m) / s) for w, m, s in comps)
        sf = sum(w * ndtr((m - self.u) / s) for w, m, s in comps)
        left, right = cdf**2 * self.x, sf**2 * self.x  # dx = x du
        cum = lambda f: np.concatenate(  # noqa: E731
            ([0.0], np.cumsum((f[1:] + f[:-1]) * self.h / 2)))
        right_total = cum(right[::-1])[::-1]
        return cum(left) + right_total

    def crps_of_normal(self, mean, sd):
        z = (self.x - mean) / sd
        phi = np.exp(-z * z / 2) / math.sqrt(2 * math.pi)
        return sd * (z * (2 * ndtr(z) - 1) + 2 * phi - 1 / math.sqrt(math.pi))

    def points(self, crps, scale):
        return float(100 * np.sum(self.p * np.exp(-crps / scale)))


def two_digits(value):
    """How a person types it: 2 significant digits, plain digits, no exponent."""
    rounded = float(f"{value:.1e}")
    return str(int(rounded)) if rounded >= 10 else f"{rounded:.1f}"


def best_normal(b, scale):
    """Maximise expected points over mean and sd, from several starts."""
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
        return -b.points(b.crps_of([(1.0, p[0], math.exp(p[1]))]), scale)

    start = [math.log(b.quantile(0.5)),
             math.log(math.log(b.quantile(0.84) / b.quantile(0.16)) / 2)]
    return -minimize(loss, start, method="Nelder-Mead").fun


def prepare():
    rows = []
    for name, unit, comps, z, why in QUESTIONS:
        b = Belief(comps)
        own = b.crps_of(comps)
        scale = brentq(lambda s, b=b, own=own: b.points(own, s) - IDEAL_POINTS,
                       own.min() / 10, 1e3 * float(np.sum(b.p * own)))
        scale = float(f"{scale:.2e}")  # as an author would write it
        lo, med, hi = b.quantile(0.16), b.quantile(0.5), b.quantile(0.84)
        rows.append({
            "name": name, "unit": unit, "why": why, "belief": b, "scale": scale,
            "answer": float(f"{b.quantile(float(ndtr(z))):.3e}"),
            "ideal": b.points(own, scale), "lo": lo, "median": med, "hi": hi,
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


def run():
    rows = prepare()
    app = App(rows)
    for i, r in enumerate(rows):
        b, scale = r["belief"], r["scale"]
        app.to(i, app.phase.QUESTION_ACTIVE)
        r["status"], est = app.post(*r["typed"])
        r["stored"] = est
        r["new_loss"] = r["score_gap"] = r["new_crps"] = math.nan
        own = b.crps_of(b.comps)
        excess = lambda c, b=b, own=own: 100 * float(  # noqa: E731
            np.sum(b.p * c) / np.sum(b.p * own) - 1)
        if stored_as_lognormal(est):
            crps = b.crps_of([(1.0, math.log(est.mu), math.log(est.sigma))])
            r["new_loss"] = 100 * (1 - b.points(crps, scale) / r["ideal"])
            r["new_crps"] = excess(crps)
            app.to(i, app.phase.REVEAL_ANSWER)
            mine = 100 * math.exp(-np.interp(math.log(r["answer"]), b.u, crps) / scale)
            r["score_gap"] = abs(app.player.scores[i] - mine)
        loss = lambda m, s: 100 * (  # noqa: E731
            1 - b.points(b.crps_of_normal(m, s), scale) / r["ideal"])  # noqa: B023
        r["best_loss"] = loss(*best_normal(b, scale))
        natural = r["median"], (r["hi"] - r["lo"]) / 2
        r["natural_loss"] = loss(*natural)
        r["natural_crps"] = excess(b.crps_of_normal(*natural))
        r["best_log_loss"] = 100 * (1 - best_lognormal(b, scale) / r["ideal"])
    return rows


def passed(r):
    return r["new_loss"] < PASS_PERCENT  # False for nan


def report(rows):
    out = ["# Points lost to the input format", "",
           "Loss is relative to reporting the belief itself. Pass: new format under 1%.", "",
           "| Question | Typed | Ideal points | New format loss % | Best normal loss % "
           "| Natural normal loss % | Pass |", "|---|---|---:|---:|---:|---:|---|"]
    for r in rows:
        new = f"{r['new_loss']:.3f}" if stored_as_lognormal(r["stored"]) \
            else f"not stored as lognormal (HTTP {r['status']}, {r['stored']})"
        out.append(f"| {r['name']} | {r['typed'][0]} x/ {r['typed'][1]} | {r['ideal']:.2f} "
                   f"| {new} | {r['best_loss']:.2f} | {r['natural_loss']:.2f} "
                   f"| {'yes' if passed(r) else 'NO'} |")
    out += ["", f"{sum(map(passed, rows))} of {len(rows)} pass. Largest gap between the app's "
            f"points and the independent points: {max(r['score_gap'] for r in rows):.1e}.", "",
            "Points are 100 exp(-CRPS/Scale), which is not itself a proper score, so reporting "
            "the belief is not exactly optimal and a small negative loss is possible. The best "
            "normal beats the ideal reporter for this reason, and the natural normal passes the "
            "1% mark too: the mark does not show that the new format is better than the old.", "",
            "Mean CRPS is a proper score and does tell the formats apart. Excess over reporting "
            "the belief itself:", "",
            "| Question | New format, excess CRPS % | Natural normal, excess CRPS % "
            "| Best lognormal, points loss % |", "|---|---:|---:|---:|"]
    out += [f"| {r['name']} | {r['new_crps']:.2f} | {r['natural_crps']:.1f} "
            f"| {r['best_log_loss']:.2f} |" for r in rows]
    out.append("")
    out += [f"- {r['name']}: {r['why']} Scale {r['scale']:g} {r['unit']}." for r in rows]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    result = run()
    text = report(result)
    (HERE / "format_loss_report.md").write_text(text)
    print(text)
    sys.exit(not all(map(passed, result)))

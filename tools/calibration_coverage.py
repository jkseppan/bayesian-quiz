# /// script
# requires-python = ">=3.14"
# dependencies = ["numpy"]
# ///
# ruff: noqa: RUF001  (the multiplication signs in the table headings are meant)
"""Do the calibration report's 95% intervals contain the truth 95% of the time?

Simulates many quiz nights from players whose miscalibration is known to the simulation and
hidden from the report, runs `bayesian_quiz.calibration` on every night and counts how often
each stated interval contains the true value, and how wide it is.

    uv run tools/calibration_coverage.py                 # the full table (a few minutes)
    uv run tools/calibration_coverage.py --nights 200    # quicker, noisier
    uv run tools/calibration_coverage.py --only shock    # scenarios whose name contains "shock"

The model of one answer is

    z = k_i · exp(eta_ij) · (eps_ij + s_j)

k_i   the player's hidden width factor scale (1 = calibrated, 2 = ranges half as wide as needed),
eps   the player's own error on this question (normal, Student t, contaminated, ...),
s_j   a shock shared by the whole room on question j (zero, normal, heavy-tailed, biased, rare),
eta   noise in how wide the player made the range on this question.

The true values are properties of the *process*: for a player, P(|z| <= 1) and the 68.27th
percentile of |z| over questions like tonight's (shocks included, integrated out); for the
room, the same over the population of players and questions. They are computed from a large
independent sample, not from the night.

Columns: "cov" is the share of nights (or of players) whose interval contains the truth;
"width" the median width of the hit-rate interval; "high/low" the median ratio of the two
ends of the width-factor interval; "open" the share of players for whom one end is null;
"too rosy" the share of nights whose room interval lies entirely above the true hit rate
(the room looks better calibrated than it is); "wrong verdicts" the share of players whom
the personal report would tell "too narrow" or "too wide" when the opposite, or neither, is
true. The last columns show what goes wrong without clustering: "naive" treats the room's
answers as independent draws (a Wilson interval).
"""

import argparse
import math
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bayesian_quiz.calibration import P68, player_stats, room_stats

TRUTH_DRAWS = 400_000


# ---------------------------------------------------------------- the hidden models

def draw_k(rng, spec, size):
    kind = spec[0]
    if kind == "const":
        return np.full(size, float(spec[1]))
    if kind == "lognormal":  # median, sd of log
        return spec[1] * np.exp(spec[2] * rng.standard_normal(size))
    if kind == "mix":  # [(weight, value), ...]
        weights = np.array([w for w, _ in spec[1]], dtype=float)
        values = np.array([v for _, v in spec[1]], dtype=float)
        return rng.choice(values, size=size, p=weights / weights.sum())
    raise ValueError(spec)


def draw_noise(rng, spec, size):
    if spec == "normal":
        return rng.standard_normal(size)
    if spec == "t3":
        return rng.standard_t(3, size)
    if spec == "t2":
        return rng.standard_t(2, size)
    if spec == "cauchy10":  # one answer in ten is wildly off
        wild = rng.random(size) < 0.10
        return np.where(wild, rng.standard_cauchy(size) * 3, rng.standard_normal(size))
    if spec == "contam":
        wild = rng.random(size) < 0.10
        return rng.standard_normal(size) * np.where(wild, 5.0, 1.0)
    if spec == "laplace":
        return rng.laplace(0.0, 1.0, size)
    raise ValueError(spec)


def draw_shock(rng, spec, size):
    kind = spec[0]
    if kind == "none":
        return np.zeros(size)
    if kind == "normal":  # sd, mean (a mean != 0 is a bias shared by every question)
        return spec[1] * rng.standard_normal(size) + (spec[2] if len(spec) > 2 else 0.0)
    if kind == "t3":
        return spec[1] * rng.standard_t(3, size)
    if kind == "rare":  # probability, size: a question that fools everybody
        hit = rng.random(size) < spec[1]
        return np.where(hit, spec[2] * rng.choice([-1.0, 1.0], size), 0.0)
    raise ValueError(spec)


def scenario(name, players, questions, k=("const", 1.0), noise="normal", shock=("none",),
             eta=0.0, missing=0.0, late=0.0):
    return dict(name=name, players=players, questions=questions, k=k, noise=noise,
                shock=shock, eta=eta, missing=missing, late=late)


MIXED = ("lognormal", 1.6, 0.5)  # a typical room: mostly overconfident, widely varying
SCENARIOS = [
    # --- the textbook cases, 50 players x 10 questions
    scenario("calibrated", 50, 10),
    scenario("overconfident 2x", 50, 10, k=("const", 2.0)),
    scenario("underconfident 0.5x", 50, 10, k=("const", 0.5)),
    scenario("mixed players", 50, 10, k=MIXED),
    scenario("two camps (0.6x / 3x)", 50, 10, k=("mix", [(0.5, 0.6), (0.5, 3.0)])),
    # --- heavy tails
    scenario("heavy tails t3", 50, 10, k=MIXED, noise="t3"),
    scenario("heavy tails t2", 50, 10, k=MIXED, noise="t2"),
    scenario("10% wild answers", 50, 10, k=MIXED, noise="cauchy10"),
    scenario("contaminated normal", 50, 10, noise="contam"),
    scenario("uneven widths (eta 0.5)", 50, 10, k=MIXED, eta=0.5),
    # --- questions that move the whole room
    scenario("shock sd 1", 50, 10, k=MIXED, shock=("normal", 1.0)),
    scenario("shock sd 2", 50, 10, k=MIXED, shock=("normal", 2.0)),
    scenario("shock t3", 50, 10, k=MIXED, noise="t3", shock=("t3", 1.0)),
    scenario("biased questions (+1 sd)", 50, 10, k=MIXED, shock=("normal", 0.7, 1.0)),
    scenario("calibrated + shock sd 1", 50, 10, shock=("normal", 1.0)),
    scenario("rare shock (1 in 10, 5 sd)", 50, 10, shock=("rare", 0.10, 5.0)),
    scenario("rare shock (1 in 4, 3 sd)", 50, 10, k=MIXED, shock=("rare", 0.25, 3.0)),
    # --- missing answers
    scenario("missing 15%", 50, 10, k=MIXED, shock=("normal", 1.0), missing=0.15),
    scenario("missing 30% + late joiners", 50, 10, k=MIXED, noise="t3", shock=("normal", 1.0),
             missing=0.30, late=0.3),
    # --- room sizes
    scenario("10 players x 5 q", 10, 5, k=MIXED, noise="t3", shock=("normal", 1.0)),
    scenario("10 players x 10 q", 10, 10, k=MIXED, noise="t3", shock=("normal", 1.0)),
    scenario("10 players x 15 q", 10, 15, k=MIXED, noise="t3", shock=("normal", 1.0)),
    scenario("50 players x 5 q", 50, 5, k=MIXED, noise="t3", shock=("normal", 1.0)),
    scenario("50 players x 15 q", 50, 15, k=MIXED, noise="t3", shock=("normal", 1.0)),
    scenario("150 players x 5 q", 150, 5, k=MIXED, noise="t3", shock=("normal", 1.0)),
    scenario("150 players x 10 q", 150, 10, k=MIXED, noise="t3", shock=("normal", 1.0)),
    scenario("150 players x 15 q", 150, 15, k=MIXED, noise="t3", shock=("normal", 1.0)),
    scenario("150 x 5, no shock", 150, 5, k=MIXED),
    scenario("10 x 15, no shock", 10, 15, k=MIXED),
    scenario("10 x 5, calibrated", 10, 5),
    scenario("150 x 15, calibrated", 150, 15),
    scenario("25 x 8, everything", 25, 8, k=MIXED, noise="cauchy10", shock=("t3", 1.0),
             eta=0.4, missing=0.15, late=0.2),
]


# ---------------------------------------------------------------- one scenario

def naive_wilson(k, n, z=1.959964):
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def covers(interval, truth):
    low, high = interval["low"], interval["high"]
    return (low is None or low <= truth) and (high is None or truth <= high)


def run_scenario(args):
    sc, nights, seed = args
    rng = np.random.default_rng(seed)
    n_p, n_q = sc["players"], sc["questions"]

    # The truth, from a large independent sample of the same process.
    w = np.abs(np.exp(sc["eta"] * rng.standard_normal(TRUTH_DRAWS))
               * (draw_noise(rng, sc["noise"], TRUTH_DRAWS)
                  + draw_shock(rng, sc["shock"], TRUTH_DRAWS)))
    w.sort()
    w_q68 = float(np.quantile(w, P68))
    k_pop = draw_k(rng, sc["k"], TRUTH_DRAWS)
    room_abs = np.abs(k_pop * rng.permutation(w))
    room_hit = float(np.mean(room_abs <= 1.0))
    room_wf = float(np.quantile(room_abs, P68))

    out = dict(room_hit_cov=0, room_wf_cov=0, room_hit_width=[], room_wf_ratio=[],
               room_wf_open=0, naive_cov=0, naive_width=[], rosy=0,
               pl_n=0, pl_hit_cov=0, pl_wf_cov=0, pl_hit_width=[], pl_wf_ratio=[],
               pl_wf_open=0, pl_flag_wrong=0, pl_flagged=0)
    for _ in range(nights):
        k = draw_k(rng, sc["k"], n_p)
        shock = draw_shock(rng, sc["shock"], n_q)
        z = (k[:, None] * np.exp(sc["eta"] * rng.standard_normal((n_p, n_q)))
             * (draw_noise(rng, sc["noise"], (n_p, n_q)) + shock[None, :]))
        present = rng.random((n_p, n_q)) >= sc["missing"]
        if sc["late"]:
            late = rng.random(n_p) < sc["late"]
            first = np.where(late, rng.integers(1, n_q, n_p), 0)
            present &= np.arange(n_q)[None, :] >= first[:, None]
        triples = []
        for i in range(n_p):
            zs = [float(z[i, j]) for j in range(n_q) if present[i, j]]
            triples.extend((i, j, float(z[i, j])) for j in range(n_q) if present[i, j])
            if not zs:
                continue
            ps = player_stats(zs)
            true_hit = float(np.searchsorted(w, 1.0 / k[i], side="right")) / TRUTH_DRAWS
            true_wf = float(k[i]) * w_q68
            out["pl_n"] += 1
            out["pl_hit_cov"] += covers(ps["hit68"], true_hit)
            out["pl_wf_cov"] += covers(ps["width_factor"], true_wf)
            out["pl_hit_width"].append(ps["hit68"]["high"] - ps["hit68"]["low"])
            wf = ps["width_factor"]
            if wf["low"] and wf["high"]:
                out["pl_wf_ratio"].append(wf["high"] / wf["low"])
            else:
                out["pl_wf_open"] += 1
            # The personal report's claim: "too narrow" / "too wide" only when both exclude.
            narrow = ps["hit68"]["high"] < P68 and wf["low"] is not None and wf["low"] > 1
            wide = ps["hit68"]["low"] > P68 and wf["high"] is not None and wf["high"] < 1
            if narrow or wide:
                out["pl_flagged"] += 1
                out["pl_flag_wrong"] += (narrow and true_wf <= 1) or (wide and true_wf >= 1)
        if not triples:
            continue
        rs = room_stats(triples)
        hit, wf = rs["hit68"], rs["width_factor"]
        out["room_hit_cov"] += covers(hit, room_hit)
        out["rosy"] += hit["low"] > room_hit  # the interval lies above the truth
        out["room_wf_cov"] += covers(wf, room_wf)
        out["room_hit_width"].append(hit["high"] - hit["low"])
        if wf["low"] and wf["high"]:
            out["room_wf_ratio"].append(wf["high"] / wf["low"])
        else:
            out["room_wf_open"] += 1
        n = rs["n_answers"]
        lo, hi = naive_wilson(round(hit["estimate"] * n), n)
        out["naive_cov"] += lo <= room_hit <= hi
        out["naive_width"].append(hi - lo)

    def med(values):
        return float(np.median(values)) if values else float("nan")

    return dict(
        name=sc["name"], players=n_p, questions=n_q, nights=nights,
        true_hit=room_hit, true_wf=room_wf,
        room_hit_cov=out["room_hit_cov"] / nights, room_wf_cov=out["room_wf_cov"] / nights,
        room_hit_width=med(out["room_hit_width"]), room_wf_ratio=med(out["room_wf_ratio"]),
        room_wf_open=out["room_wf_open"] / nights,
        rosy=out["rosy"] / nights,
        naive_cov=out["naive_cov"] / nights, naive_width=med(out["naive_width"]),
        pl_hit_cov=out["pl_hit_cov"] / max(1, out["pl_n"]),
        pl_wf_cov=out["pl_wf_cov"] / max(1, out["pl_n"]),
        pl_hit_width=med(out["pl_hit_width"]), pl_wf_ratio=med(out["pl_wf_ratio"]),
        pl_wf_open=out["pl_wf_open"] / max(1, out["pl_n"]),
        pl_flagged=out["pl_flagged"] / max(1, out["pl_n"]),
        pl_flag_wrong=out["pl_flag_wrong"] / max(1, out["pl_n"]),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--nights", type=int, default=1000, help="nights per scenario")
    parser.add_argument("--seed", type=int, default=20270119)
    parser.add_argument("--only", default="", help="run scenarios whose name contains this")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()

    todo = [(sc, args.nights, args.seed + n) for n, sc in enumerate(SCENARIOS)
            if args.only in sc["name"]]
    started = time.time()
    with Pool(args.jobs) as pool:
        rows = pool.map(run_scenario, todo, chunksize=1)

    def pct(x):
        return f"{100 * x:5.1f}"

    print(f"{args.nights} nights per scenario; coverage in %, nominal 95. "
          f"SE of a room coverage ≈ {100 * math.sqrt(0.05 * 0.95 / args.nights):.1f} points.\n")
    print("| scenario | I×J | true hit68 | true wf "
          "| room hit68 cov | too rosy | width | room wf cov | high/low "
          "| player hit68 cov | width | player wf cov | high/low | open | wrong verdicts "
          "| naive cov | naive width |")
    print("|" + "---|" * 17)
    for r in rows:
        print(f"| {r['name']} | {r['players']}×{r['questions']} "
              f"| {r['true_hit']:.2f} | {r['true_wf']:.2f} "
              f"| {pct(r['room_hit_cov'])} | {pct(r['rosy'])} | {r['room_hit_width']:.2f} "
              f"| {pct(r['room_wf_cov'])} | {r['room_wf_ratio']:.2f} "
              f"| {pct(r['pl_hit_cov'])} | {r['pl_hit_width']:.2f} "
              f"| {pct(r['pl_wf_cov'])} | {r['pl_wf_ratio']:.1f} | {pct(r['pl_wf_open'])} "
              f"| {pct(r['pl_flag_wrong'])} "
              f"| {pct(r['naive_cov'])} | {r['naive_width']:.2f} |")
    print(f"\n({time.time() - started:.0f} s)", file=sys.stderr)


if __name__ == "__main__":
    main()

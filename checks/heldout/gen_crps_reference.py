# /// script
# requires-python = ">=3.13"
# dependencies = ["mpmath"]
# ///
"""High-precision CRPS reference values, by numerical integration only.

No closed-form CRPS (or closed-form mean) appears in this file. Each value is computed as
  A:  integral of (F(x) - 1{x >= y})^2 dx
  B:  E|X - y| - 0.5 E|X - X'|
with independent integrands, and the script aborts if they differ by more than 1e-25 relative.

Integrals run over t = (ln x - mu)/sigma (lognormal) or t = (x - mu)/sigma (normal), on
panels at most 2 wide, broken at the truth. The integrands are entire functions of t on each
panel, so Gauss-Legendre converges geometrically whether sigma is 0.01 or 13.8.

B cancels: at sigma_log = ln(1e6) both terms are ~1e41 for a CRPS of ~1e20, hence 80 digits.

Four files are written:
  crps_lognormal_reference.json  CRPS of the lognormal in the question's own units
  crps_normal_reference.json     CRPS of the normal
  crps_log_scale_reference.json  what a log-normal question is scored on: the CRPS integral over
                                 u = ln x, for the best guess m, the factor f and the answer y
  points_reference.json          100 exp(-CRPS/Scale) for normal questions,
                                 100 exp(-CRPS_log/ln(Scale)) for log-normal ones
In the last two, m, f, y and Scale are stored as floats and their logarithms are taken here, at
80 digits, so the references carry no rounding of their own.
"""
import json
import math
import random
from multiprocessing import Pool
from pathlib import Path

from mpmath import mp, mpf

mp.dps = 80
AGREE = mpf("1e-25")
HERE = Path(__file__).parent
R2 = mp.sqrt(2)
SIGMA_MAX = math.log(1e6)


def cdf(t):
    return mp.erfc(-t / R2) / 2


def sf(t):
    return mp.erfc(t / R2) / 2


def pdf(t):
    return mp.exp(-t * t / 2) / mp.sqrt(2 * mp.pi)


def integrate(f, lo, hi):
    if hi <= lo:
        return mpf(0)
    n = int(mp.ceil((hi - lo) / 2))
    points = [lo + (hi - lo) * i / n for i in range(n + 1)]
    return mp.quad(f, points, method="gauss-legendre")


def lognormal_pair(mu, s, y):
    """(A, B) for ln X ~ N(mu, s^2)."""
    mu, s, y = mpf(mu), mpf(s), mpf(y)
    x_of = lambda t: mp.exp(mu + s * t)  # noqa: E731
    if y > 0:
        w = (mp.log(y) - mu) / s
        a = integrate(lambda t: cdf(t) ** 2 * s * x_of(t), min(w, 0) - 18, w)
        a += integrate(lambda t: sf(t) ** 2 * s * x_of(t), w, max(w, s / 2) + 18)
    else:
        # F = 0 on [y, 0], indicator 1: contributes -y. Then all of (0, inf).
        w = None
        a = -y + integrate(lambda t: sf(t) ** 2 * s * x_of(t), mpf(-190) / s - 18, s / 2 + 18)

    lo, hi = mpf(-22), s + 22
    dev = lambda t: abs(x_of(t) - y) * pdf(t)  # noqa: E731
    if w is not None and lo < w < hi:
        e1 = integrate(dev, lo, w) + integrate(dev, w, hi)
    else:
        e1 = integrate(dev, lo, hi)
    # X - X' = 2 exp(mu + s U/sqrt2) sinh(s V/sqrt2), U and V independent standard normals.
    eu = integrate(lambda t: mp.exp(mu + s * t / R2) * pdf(t), lo, hi)
    ev = 2 * integrate(lambda t: 2 * mp.sinh(s * t / R2) * pdf(t), mpf(0), hi)
    return a, e1 - eu * ev / 2


def normal_pair(mu, s, y):
    mu, s, y = mpf(mu), mpf(s), mpf(y)
    w = (y - mu) / s
    a = s * integrate(lambda t: cdf(t) ** 2, min(w, 0) - 18, w)
    a += s * integrate(lambda t: sf(t) ** 2, w, max(w, 0) + 18)
    dev = lambda t: abs(mu + s * t - y) * pdf(t)  # noqa: E731
    lo, hi = min(mpf(-22), w), max(mpf(22), w)
    e1 = integrate(dev, lo, w) + integrate(dev, w, hi)
    e2 = 2 * R2 * s * integrate(lambda t: t * pdf(t), mpf(0), mpf(22))
    return a, e1 - e2 / 2


def lognormal_params():
    rng = random.Random(20250607)
    out = []

    def add(tag, mu, s, z=None, y=None):
        out.append((tag, mu, s, math.exp(mu + z * s) if y is None else y))

    for mu in (-9.21, 0.0, 9.9, 25.0):  # very wide, truth near the median
        for z in (-0.3, 0.02, 0.4):
            add("wide-near-median", mu, SIGMA_MAX, z)
    for mu in (-9.21, 0.7, 13.3, 25.0):  # very narrow, truth a few sigma away
        for z in (-6.0, -3.1, 2.7, 5.5):
            add("narrow-off", mu, 0.01, z)
    for s in (0.01, 0.3, 1.1, 4.0, 8.5, SIGMA_MAX):  # deep tails
        for z in (-10.0, 10.0):
            add("deep-tail", rng.uniform(-10, 25), s, z)
            add("deep-tail", rng.uniform(-10, 25), s * 0.97 if s > 0.01 else 0.0117, z * 0.9)
    add("median", 0.0, 1.0, y=1.0)  # exactly at the median, also in floating point
    add("median", 0.0, 0.01, y=1.0)
    add("median", 0.0, SIGMA_MAX, y=1.0)
    for s in (0.05, 0.6, 2.2, 6.0):
        add("median", rng.uniform(-10, 25), s, 0.0)
    for i, s in enumerate((0.01, 0.2, 0.9, 1.7, 3.3, 5.0, 7.7, 10.0, 12.5, SIGMA_MAX)):
        mu = rng.uniform(-10, 25)
        add("nonpositive", mu, s, y=0.0 if i % 3 == 0 else -math.exp(mu) * rng.uniform(0.01, 50))
    for z in (0.999, 1.001):  # truth near exp(mu + s^2): where a formula may switch branch
        for s in (0.05, 0.9, 1.1, 5.0, 9.0):
            add("near-switch", rng.uniform(-10, 20), s, s * z)
    while len(out) < 200:
        s = math.exp(rng.uniform(math.log(0.01), math.log(SIGMA_MAX)))
        z = rng.gauss(0, 1.5) if rng.random() < 0.6 else rng.uniform(-10, 10)
        add("random", rng.uniform(-10, 25), s, z)
    assert len(out) == 200
    return out


def normal_params():
    rng = random.Random(777)
    out = [("mean", 34.0, 5.0, 34.0), ("mean", 0.0, 1e-3, 0.0), ("tail", -20.0, 2.0, 0.0),
           ("tail", 5.0, 0.5, 0.0), ("wide", 0.0, 1e9, 3.0), ("narrow", 1e6, 0.5, 1e6 + 1.5)]
    while len(out) < 30:
        s = 10 ** rng.uniform(-3, 8)
        mu = rng.uniform(-50, 50) * s
        out.append(("random", mu, s, mu + s * rng.uniform(-10, 10)))
    return out


def log_scale_params():
    """(tag, best guess m, factor f, answer y); z is the answer's distance in log-scale sds."""
    rng = random.Random(20261228)
    out = []

    def add(tag, m, f, z):
        out.append((tag, m, f, m if z == 0 else math.exp(math.log(m) + z * math.log(f))))

    factors = (1.001, 1.01, 1.1, 1.5, 2.0, 3.0, 10.0, 300.0, 3e4, 1e6)
    guesses = (1e-12, 1e-5, 0.3, 1.0, 2300.0, 1.6e10, 1e15)
    for f in factors:  # the answer exactly at the median, also in floating point
        for m in (1e-12, 2300.0, 1e15):
            add("median", m, f, 0)
    for i, f in enumerate(factors):  # as far out as the task asks, both sides
        for j, z in enumerate((-40.0, 40.0, -25.0, 25.0, -9.0, 9.0)):
            add("far-tail", guesses[(i + j) % len(guesses)], f, z)
    for m in guesses:  # both ends of the factor range at every size of guess
        for f in (1.001, 1e6):
            for z in (-1.3, 0.6):
                add("extreme-factor", m, f, z)
    out += [("motivating", 1.0, 1.1, 2300.0), ("motivating", 23000.0, 3.0, 2300.0),
            ("motivating", 230.0, 3.0, 2300.0), ("motivating", 2300.0, 3.0, 2300.0)]
    while len(out) < 240:
        m = 10 ** rng.uniform(-12, 15)
        f = math.exp(math.exp(rng.uniform(math.log(math.log(1.001)), math.log(SIGMA_MAX))))
        z = rng.gauss(0, 1.5) if rng.random() < 0.6 else rng.uniform(-40, 40)
        add("random", m, min(f, 1e6), z)
    return out


def points_params():
    """(tag, distribution, mu, sigma, true_value, scale)."""
    rng = random.Random(4004)
    out = [("motivating", "lognormal", 1.0, 1.1, 2300.0, 10.0),
           ("motivating", "lognormal", 23000.0, 3.0, 2300.0, 10.0)]
    for scale in (1.2, 1.5, 2.0, 3.0, 5.0, 10.0, 30.0, 100.0, 300.0, 1000.0):
        for units in (0.0, 0.1, 0.4, 1.0, 2.0, 4.0):  # ln(m/y) in units of ln(Scale)
            y = 10 ** rng.uniform(-9, 14)
            m = y * scale ** (units * rng.choice((-1, 1)))
            f = min(1e6, scale ** rng.uniform(0.05, 1.5))
            out.append(("spread", "lognormal", m, f, y, scale))
    for scale in (1e-3, 0.5, 1.0, 3.0, 10.0, 4000.0, 6e9):  # Scale <= 1 is legal here
        for units in (0.0, 0.3, 1.0, 3.0):
            y = rng.uniform(-20, 20) * scale
            mu = y + units * rng.choice((-1, 1)) * scale
            out.append(("spread", "normal", mu, scale * rng.uniform(0.05, 2), y, scale))
    return out


def agreed(pair, job):
    a, b = pair
    gap = abs(a - b) / abs(a)
    if not gap < AGREE:
        raise ArithmeticError(f"formulations disagree by {mp.nstr(gap, 5)} for {job}")
    return a, float(gap)


def solve_log_scale(job):
    tag, m, f, y = job
    a, gap = agreed(normal_pair(mp.log(mpf(m)), mp.log(mpf(f)), mp.log(mpf(y))), job)
    return {"tag": tag, "best_guess": m, "factor": f, "true_value": y,
            "crps": mp.nstr(a, 35)}, gap


def solve_points(job):
    tag, dist, mu, sigma, y, scale = job
    logs = dist == "lognormal"
    args = [mp.log(mpf(v)) if logs else mpf(v) for v in (mu, sigma, y, scale)]
    a, gap = agreed(normal_pair(*args[:3]), job)
    return {"tag": tag, "distribution": dist, "mu": mu, "sigma": sigma, "true_value": y,
            "scale": scale, "points": mp.nstr(100 * mp.exp(-a / args[3]), 35)}, gap


def solve(job):
    kind, tag, mu, s, y = job
    pair = (lognormal_pair if kind == "lognormal" else normal_pair)(mu, s, y)
    a, gap = agreed(pair, job)
    names = ("mu_log", "sigma_log") if kind == "lognormal" else ("mean", "stdev")
    row = {"tag": tag, names[0]: mu, names[1]: s, "true_value": y, "crps": mp.nstr(a, 35)}
    return row, gap


def main():
    jobs = [("crps_lognormal", solve, [("lognormal", *p) for p in lognormal_params()]),
            ("crps_normal", solve, [("normal", *p) for p in normal_params()]),
            ("crps_log_scale", solve_log_scale, log_scale_params()),
            ("points", solve_points, points_params())]
    with Pool() as pool:
        for name, func, params in jobs:
            res = pool.map(func, params, chunksize=2)
            path = HERE / f"{name}_reference.json"
            path.write_text(json.dumps([r for r, _ in res], indent=1) + "\n")
            print(f"{path.name}: {len(res)} sets, worst A/B disagreement "
                  f"{max(g for _, g in res):.1e} relative")


if __name__ == "__main__":
    main()

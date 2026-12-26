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


def solve(job):
    kind, tag, mu, s, y = job
    a, b = (lognormal_pair if kind == "lognormal" else normal_pair)(mu, s, y)
    gap = abs(a - b) / abs(a)
    if not gap < AGREE:
        raise ArithmeticError(f"formulations disagree by {mp.nstr(gap, 5)} for {job}")
    names = ("mu_log", "sigma_log") if kind == "lognormal" else ("mean", "stdev")
    row = {"tag": tag, names[0]: mu, names[1]: s, "true_value": y, "crps": mp.nstr(a, 35)}
    return row, float(gap)


def main():
    with Pool() as pool:
        for kind, params in (("lognormal", lognormal_params()), ("normal", normal_params())):
            res = pool.map(solve, [(kind, *p) for p in params], chunksize=2)
            path = HERE / f"crps_{kind}_reference.json"
            path.write_text(json.dumps([r for r, _ in res], indent=1) + "\n")
            print(f"{path.name}: {len(res)} sets, worst A/B disagreement "
                  f"{max(g for _, g in res):.1e} relative")


if __name__ == "__main__":
    main()

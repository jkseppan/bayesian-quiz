"""The lognormal CRPS in the question's own units, and points scored on the log scale."""

import math
from statistics import NormalDist

import pytest

from bayesian_quiz.scoring import (
    InvalidScaleError,
    InvalidStandardDeviationError,
    NonFiniteValueError,
    NonPositiveMedianError,
    crps_estimate,
    crps_lognormal,
    crps_normal,
    crps_to_points,
    points_estimate,
)


def _cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2))


def _simpson(f, lo: float, hi: float, steps: int = 4000) -> float:
    h = (hi - lo) / steps
    inner = sum((4 if i % 2 else 2) * f(lo + i * h) for i in range(1, steps))
    return h / 3 * (f(lo) + inner + f(hi))


def _crps_by_integration(mu: float, sigma: float, y: float) -> float:
    """∫ (F(x) - 1[x >= y])² dx, with x = exp(mu + sigma z) and a split at the jump.

    The integrand is smooth on both sides. Below z = -12 it is under Φ(-12)² ~ 1e-65, and
    the upper limit is far enough out that the same holds after the growth of dx/dz.
    """
    z_y = (math.log(y) - mu) / sigma

    def dx(z: float) -> float:
        return sigma * math.exp(mu + sigma * z)

    below = _simpson(lambda z: _cdf(z) ** 2 * dx(z), min(z_y, 0) - 12, z_y)
    above = _simpson(lambda z: _cdf(-z) ** 2 * dx(z), z_y, max(z_y, sigma) + 12)
    return below + above


@pytest.mark.parametrize("factor", [1.2, 2.0, 3.0, 10.0])
@pytest.mark.parametrize("z_y", [-3.0, -0.5, 0.0, 1.0, 3.0])
def test_agrees_with_numerical_integration(factor, z_y):
    """Simpson with 4000 steps over ~25 sd: h ~ 0.006, error of order h⁴ ~ 1e-9 or less."""
    mu, sigma = math.log(50.0), math.log(factor)
    y = math.exp(mu + sigma * z_y)
    assert crps_lognormal(mu, sigma, y) == pytest.approx(_crps_by_integration(mu, sigma, y),
                                                         rel=1e-8)


@pytest.mark.parametrize("z_y", [-2.0, 0.0, 0.7, 3.0])
def test_narrow_lognormal_tends_to_the_normal_with_the_same_moments(z_y):
    """The two differ only by a skewness of about 3σ, so the gap shrinks with σ."""
    gaps = []
    for sigma in (0.1, 0.01, 0.001):
        mean = 100.0 * math.exp(sigma**2 / 2)
        sd = mean * math.sqrt(math.expm1(sigma**2))
        y = mean + z_y * sd
        normal = crps_normal(mean, sd, y)
        gaps.append(abs(crps_lognormal(math.log(100.0), sigma, y) - normal) / sd)
    assert gaps[0] > gaps[1] > gaps[2]
    assert gaps[2] < 1e-3


@pytest.mark.parametrize("sigma", [0.05, 0.5, 1.1, 3.0])
def test_smallest_when_the_truth_is_the_median(sigma):
    """d CRPS/dy = 2F(y) - 1: falling below the median, zero at it, rising above it."""
    mu = math.log(200.0)
    values = [crps_lognormal(mu, sigma, 200.0 * math.exp(sigma * i / 10)) for i in range(-30, 31)]
    assert values.index(min(values)) == 30
    assert values[:31] == sorted(values[:31], reverse=True)
    assert values[30:] == sorted(values[30:])


def test_scales_with_the_unit():
    """Asking in thousands multiplies guess, answer and CRPS alike; the factor stays."""
    assert crps_lognormal(math.log(5000), math.log(3), 2300) == pytest.approx(
        1000 * crps_lognormal(math.log(5), math.log(3), 2.3)
    )


def test_truth_at_or_below_zero_is_the_limit_of_small_truths():
    at_zero = crps_lognormal(1.0, 0.8, 0.0)
    assert crps_lognormal(1.0, 0.8, 1e-12) == pytest.approx(at_zero, rel=1e-9)
    assert crps_lognormal(1.0, 0.8, -5.0) == pytest.approx(at_zero + 5.0)


def test_absurd_guess_is_worth_nothing_and_does_not_raise():
    crps = crps_lognormal(math.log(1e300), math.log(1e6), 2300)
    assert crps_to_points(crps, 4000) == 0
    assert points_estimate("lognormal", 1e300, 1e6, 2300, 5) == pytest.approx(0, abs=1e-100)


def test_estimate_dispatches_on_the_distribution():
    assert crps_estimate("normal", 50, 3, 45) == crps_normal(50, 3, 45)
    assert crps_estimate("lognormal", 50, 3, 45) == crps_normal(
        math.log(50), math.log(3), math.log(45)
    )


def test_bad_parameters_raise():
    with pytest.raises(NonPositiveMedianError):
        crps_estimate("lognormal", 0, 3, 45)
    for true_value in (0, -45):
        with pytest.raises(NonPositiveMedianError):
            crps_estimate("lognormal", 50, 3, true_value)
    with pytest.raises(InvalidStandardDeviationError):
        crps_estimate("lognormal", 50, 1, 45)
    with pytest.raises(InvalidStandardDeviationError):
        crps_lognormal(0, 0, 45)
    with pytest.raises(NonFiniteValueError):
        crps_estimate("lognormal", 50, math.nan, 45)


def _points(guess: float, factor: float, answer: float = 2300, scale: float = 5) -> float:
    return points_estimate("lognormal", guess, factor, answer, scale)


def test_points_follow_the_stated_rule():
    crps = crps_normal(math.log(5000), math.log(3), math.log(2300))
    assert _points(5000, 3) == pytest.approx(100 * math.exp(-crps / math.log(5)))
    assert points_estimate("normal", 50, 3, 45, 20) == crps_to_points(crps_normal(50, 3, 45), 20)


@pytest.mark.parametrize("factor", [1.1, 3, 100])
@pytest.mark.parametrize("k", [1.5, 10, 2300, 1e9])
def test_k_times_too_high_and_too_low_score_the_same(factor, k):
    assert _points(2300 * k, factor) == pytest.approx(_points(2300 / k, factor), rel=1e-9)


@pytest.mark.parametrize("unit", [1e-12, 0.001, 7, 1e9])
def test_points_do_not_depend_on_the_unit(unit):
    assert _points(5000 * unit, 3, 2300 * unit) == pytest.approx(_points(5000, 3), rel=1e-9)


@pytest.mark.parametrize("factor", [1.0001, 1.1, 3, 1e6])
@pytest.mark.parametrize("scale", [1.5, 5, 1000])
def test_points_lie_in_zero_to_one_hundred(factor, scale):
    for decade in range(-30, 31):
        assert 0 < _points(2300 * 10.0**decade, factor, scale=scale) <= 100


def test_points_fall_as_the_guess_moves_away():
    points = [_points(2300 * 2.0**i, 3) for i in range(12)]
    assert points == sorted(points, reverse=True)


def test_a_very_low_guess_is_not_cheap():
    """In the question's own units, 1 scored 56 points here and 23000 scored 2."""
    very_low, ten_times_too_high = _points(1, 1.1), _points(23000, 3)
    assert very_low == pytest.approx(0.843, abs=0.001)
    assert ten_times_too_high == pytest.approx(34.837, abs=0.001)


def test_the_honest_belief_scores_best():
    """Proper for ln X: with truths drawn from the belief 200 ×÷ 3, stating it is best."""
    quantiles = [NormalDist().inv_cdf((i + 0.5) / 2000) for i in range(2000)]
    truths = [200 * 3**z for z in quantiles]

    def mean_crps(guess: float, factor: float) -> float:
        return sum(crps_estimate("lognormal", guess, factor, y) for y in truths) / len(truths)

    honest = mean_crps(200, 3)
    for guess, factor in [(150, 3), (260, 3), (200, 2), (200, 4)]:
        assert mean_crps(guess, factor) > honest


@pytest.mark.parametrize("scale", [1, 0.5, 0, -5, math.nan])
def test_lognormal_scale_must_be_a_factor_above_one(scale):
    with pytest.raises(InvalidScaleError):
        _points(2300, 3, scale=scale)

"""CRPS scoring for normal and lognormal predictions."""

import math


class InvalidStandardDeviationError(ValueError):
    """Raised when sigma is not positive."""


class NonFiniteValueError(ValueError):
    """Raised when an input value is not finite."""


class NonPositiveMedianError(ValueError):
    """Raised when a lognormal best guess, or the true value it aims at, is not positive."""


class InvalidScaleError(ValueError):
    """Raised when the Scale of a lognormal question is not a factor greater than 1."""


def _validate_finite(*values: float) -> None:
    for v in values:
        if not math.isfinite(v):
            raise NonFiniteValueError(f"Non-finite value: {v}")


def crps_normal(mean: float, stdev: float, true_value: float) -> float:
    """Closed-form CRPS for a normal distribution N(mean, stdev) at true_value.

    CRPS = σ * (z * (2Φ(z) - 1) + 2φ(z) - 1/√π)
    where z = (y - μ) / σ, Φ is standard normal CDF, φ is standard normal PDF.
    """
    _validate_finite(mean, stdev, true_value)
    if stdev <= 0:
        raise InvalidStandardDeviationError(f"stdev must be positive, got {stdev}")

    z = (true_value - mean) / stdev
    phi_z = math.exp(-z * z / 2) / math.sqrt(2 * math.pi)
    big_phi_z = 0.5 * (1 + math.erf(z / math.sqrt(2)))

    return stdev * (z * (2 * big_phi_z - 1) + 2 * phi_z - 1 / math.sqrt(math.pi))


def crps_lognormal(mu_log: float, sigma_log: float, true_value: float) -> float:
    """Closed-form CRPS for a lognormal distribution, ln X ~ N(mu_log, sigma_log²).

    This is the CRPS in the question's own units. Points are no longer computed from it:
    see `crps_estimate`, which scores lognormal questions on the log scale.

    With ω = (ln y - μ) / σ and E[X] = exp(μ + σ²/2):

        CRPS = y · erf(ω/√2) - E[X] · (erf((ω - σ)/√2) + erf(σ/2))

    which is the usual y(2Φ(ω) - 1) - 2E[X](Φ(ω - σ) + Φ(σ/√2) - 1). A true value at or
    below zero lies under the whole distribution, where the same formula tends to
    E[X] · erfc(σ/2) - y.

    The bracket nearly cancels for wide distributions, so it is taken as a difference of
    erfc values there: that keeps full relative precision even when E[X] is astronomical.
    """
    _validate_finite(mu_log, sigma_log, true_value)
    if sigma_log <= 0:
        raise InvalidStandardDeviationError(f"sigma_log must be positive, got {sigma_log}")

    try:
        mean = math.exp(mu_log + sigma_log * sigma_log / 2)
    except OverflowError:
        # Only an absurd guess (say 1e300) gets here. It is worth zero points, and one
        # such player must not stop the reveal for the whole room.
        return math.inf
    b = sigma_log / 2
    if true_value <= 0:
        return mean * math.erfc(b) - true_value

    omega = (math.log(true_value) - mu_log) / sigma_log
    a = (omega - sigma_log) / math.sqrt(2)
    if a >= 0:
        bracket = math.erf(a) + math.erf(b)
    elif b > 0.5:
        bracket = math.erfc(-a) - math.erfc(b)
    else:
        bracket = math.erf(b) - math.erf(-a)
    return true_value * math.erf(omega / math.sqrt(2)) - mean * bracket


def crps_estimate(distribution: str, mu: float, sigma: float, true_value: float) -> float:
    """CRPS of an estimate as the app stores it.

    normal: mu is the mean and sigma the standard deviation; the CRPS is in the question's
    own units.
    lognormal: mu is the best guess (the median) and sigma the "times or divide by"
    factor, so ln X ~ N(ln mu, (ln sigma)²). The CRPS is that of ln X at ln true_value, so
    a guess k times too high and one k times too low are equally wrong.
    """
    if distribution == "lognormal":
        _validate_finite(mu, sigma, true_value)
        if mu <= 0:
            raise NonPositiveMedianError(f"best guess must be positive, got {mu}")
        if true_value <= 0:
            raise NonPositiveMedianError(f"true value must be positive, got {true_value}")
        if sigma <= 1:
            raise InvalidStandardDeviationError(f"factor must be greater than 1, got {sigma}")
        return crps_normal(math.log(mu), math.log(sigma), math.log(true_value))
    return crps_normal(mu, sigma, true_value)


def crps_to_points(crps: float, scale: float) -> float:
    """Convert CRPS (lower-is-better) to points (higher-is-better) on a 0-100 scale."""
    return 100.0 * math.exp(-crps / scale)


def crps_scale(distribution: str, scale: float) -> float:
    """The CRPS that costs a player a factor e of their points, from a question's Scale.

    normal: Scale itself. lognormal: Scale is a "times or divide by" factor, and the CRPS
    is measured in logarithms, so it is ln(Scale).
    """
    if distribution != "lognormal":
        return scale
    if not scale > 1:
        raise InvalidScaleError(f"Scale is a factor and must be more than 1, got {scale}")
    return math.log(scale)


def points_estimate(
    distribution: str, mu: float, sigma: float, true_value: float, scale: float
) -> float:
    """Points (0 to 100) of an estimate as the app stores it: the one rule for scoring."""
    crps = crps_estimate(distribution, mu, sigma, true_value)
    return crps_to_points(crps, crps_scale(distribution, scale))

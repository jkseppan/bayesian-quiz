"""A simulated room of players, used to pick a first `Scale` for a question.

The model needs one number per question besides the answer: the *informed sigma*, the
standard deviation of a well-informed player's estimate around the truth. Everything else
is expressed as multiples of it:

- a **well-informed** player's estimate is off by about one informed sigma and they know it
  (the σ they report matches their real error),
- a **typical** player is off by a few informed sigmas and reports a σ that is too small,
- a **guessing** player is far off and much too confident.

On a lognormal question the same room works in multiples: the informed sigma is a "times or
divide by" factor, and every error and reported uncertainty is a multiple of its logarithm.
A player's best guess is then the truth times exp(error), so the points depend on the answer
too.

`Scale` is then chosen so that the median well-informed player gets about 75 points, which
keeps them inside the 60 to 90 band where the game is fun: a good answer is clearly
rewarded, and there is still room at the top for a great one.

A simulated room is a starting point for `Scale` and a way to find bad questions. It is not
evidence about real players: compare with the spread of a real room when you have one.
"""

import math
import random
import statistics
from dataclasses import dataclass

from bayesian_quiz.scoring import crps_estimate, crps_normal, crps_to_points
from bayesian_quiz.state import LOGNORMAL, MAX_FACTOR, NORMAL

TARGET_POINTS = 75.0
BAND = (60.0, 90.0)
_NICE_MANTISSAS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0)


@dataclass(frozen=True)
class PlayerType:
    name: str
    share: float  # fraction of the room
    error: float  # sd of (estimate - truth), in informed sigmas
    confidence: float  # reported sigma divided by the player's real error sd (1 = calibrated)


ROOM: tuple[PlayerType, ...] = (
    PlayerType("well-informed", share=0.2, error=1.0, confidence=1.0),
    PlayerType("typical", share=0.5, error=2.5, confidence=0.7),
    PlayerType("guessing", share=0.3, error=6.0, confidence=0.5),
)

_SIGMA_JITTER = 0.3  # log-sd of the spread in reported sigma between players of one type


@dataclass(frozen=True)
class RoomResult:
    scale: float
    median: dict[str, float]  # median points per player type
    low: dict[str, float]  # 25th percentile
    high: dict[str, float]  # 75th percentile

    @property
    def informed(self) -> float:
        return self.median["well-informed"]

    @property
    def in_band(self) -> bool:
        return BAND[0] <= self.informed <= BAND[1]


def _draw_crps(player: PlayerType, informed_sigma: float, rng: random.Random) -> float:
    error_sd = player.error * informed_sigma
    mu = rng.gauss(0.0, error_sd)
    sigma = error_sd * player.confidence * math.exp(rng.gauss(0.0, _SIGMA_JITTER))
    return crps_normal(mu, sigma, 0.0)


def _draw_crps_lognormal(
    player: PlayerType, informed_factor: float, answer: float, rng: random.Random
) -> float:
    error_sd = player.error * math.log(informed_factor)
    mu = answer * math.exp(rng.gauss(0.0, error_sd))
    sigma_log = error_sd * player.confidence * math.exp(rng.gauss(0.0, _SIGMA_JITTER))
    factor = min(math.exp(min(sigma_log, 700.0)), MAX_FACTOR)  # the most the app accepts
    return crps_estimate(LOGNORMAL, mu, factor, answer)


def _check_informed_sigma(informed_sigma: float, distribution: str, answer: float | None) -> None:
    if distribution == LOGNORMAL:
        if not 1 < informed_sigma <= MAX_FACTOR:
            raise ValueError(
                f"informed factor must be greater than 1 and at most {MAX_FACTOR:.0f},"
                f" got {informed_sigma}"
            )
        if answer is None or answer <= 0 or not math.isfinite(answer):
            raise ValueError(f"a lognormal room needs a positive answer, got {answer}")
    elif informed_sigma <= 0 or not math.isfinite(informed_sigma):
        raise ValueError(f"informed sigma must be positive, got {informed_sigma}")


def _crps_samples(
    informed_sigma: float,
    players_per_type: int,
    seed: int,
    distribution: str,
    answer: float | None,
) -> dict[str, list[float]]:
    rng = random.Random(seed)

    def draw(player: PlayerType) -> float:
        if distribution == LOGNORMAL:
            return _draw_crps_lognormal(player, informed_sigma, answer, rng)
        return _draw_crps(player, informed_sigma, rng)

    return {
        player.name: sorted(draw(player) for _ in range(players_per_type)) for player in ROOM
    }


def _quantile(sorted_values: list[float], q: float) -> float:
    return sorted_values[min(len(sorted_values) - 1, int(q * len(sorted_values)))]


def simulate_room(
    informed_sigma: float,
    scale: float,
    *,
    distribution: str = NORMAL,
    answer: float | None = None,
    players_per_type: int = 2000,
    seed: int = 0,
) -> RoomResult:
    """Points of a simulated room for one question at a given Scale.

    On a normal question the result does not depend on the answer itself, only on how far
    off players are. On a lognormal one, `informed_sigma` is the informed player's factor
    and `answer` is needed.
    """
    _check_informed_sigma(informed_sigma, distribution, answer)
    if scale <= 0 or not math.isfinite(scale):
        raise ValueError(f"scale must be positive, got {scale}")
    samples = _crps_samples(informed_sigma, players_per_type, seed, distribution, answer)
    median, low, high = {}, {}, {}
    for name, crps in samples.items():
        # points fall as CRPS rises, so the low quartile of points is the high one of CRPS
        median[name] = crps_to_points(statistics.median(crps), scale)
        low[name] = crps_to_points(_quantile(crps, 0.75), scale)
        high[name] = crps_to_points(_quantile(crps, 0.25), scale)
    return RoomResult(scale=scale, median=median, low=low, high=high)


def nice_scales(around: float) -> list[float]:
    """Round numbers near `around`, a decade either side."""
    exponent = math.floor(math.log10(around))
    return [
        float(f"{m * 10.0**e:.3g}")  # 1.5e-1 must come out as 0.15, not 0.15000000000000002
        for e in range(exponent - 1, exponent + 2)
        for m in _NICE_MANTISSAS
    ]


def suggest_scale(
    informed_sigma: float,
    *,
    distribution: str = NORMAL,
    answer: float | None = None,
    seed: int = 0,
) -> RoomResult:
    """The round `Scale` that puts the median well-informed player nearest 75 points.

    `distribution` and `answer` mean the same as in `simulate_room`.
    """
    _check_informed_sigma(informed_sigma, distribution, answer)
    samples = _crps_samples(informed_sigma, 2000, seed, distribution, answer)
    informed_crps = statistics.median(samples["well-informed"])
    exact = informed_crps / -math.log(TARGET_POINTS / 100.0)
    best = min(
        nice_scales(exact),
        key=lambda s: abs(crps_to_points(informed_crps, s) - TARGET_POINTS),
    )
    return simulate_room(
        informed_sigma, best, distribution=distribution, answer=answer, seed=seed
    )


def informed_sigma_from_panel(answer: float, estimates: list[tuple[float, float]]) -> float:
    """Informed sigma implied by a panel of well-informed (μ, σ) estimates made blind.

    For a calibrated forecaster the squared miss and the squared reported σ have the same
    expectation, so both are used: the result is the root of the average of the median
    squared miss and the median squared σ. Medians keep one wild panelist from deciding.
    """
    if not estimates:
        raise ValueError("empty panel")
    miss = statistics.median((mu - answer) ** 2 for mu, _ in estimates)
    reported = statistics.median(sigma**2 for _, sigma in estimates)
    return math.sqrt((miss + reported) / 2.0)

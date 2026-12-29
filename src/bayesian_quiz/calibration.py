# ruff: noqa: RUF001, RUF003  (multiplication signs and dashes in the wording are meant)
"""Calibration reports: how well did the stated uncertainties match what happened?

Everything here is computed from a *night dict* (the "bayesian-quiz-night/1" export) or
directly from a live `GameState`, in pure Python.

Definitions (fixed by the contract)
-----------------------------------
For an answer (mu, sigma) to a question whose true answer is y:

    normal:     z = (y - mu) / sigma
    lognormal:  z = (ln y - ln mu) / ln sigma        (sigma is a "times or divide by" factor)

- ``hit68`` is the probability that ``|z| <= 1``: the truth falls inside the stated 68% range.
- ``width_factor`` is the 68.27th percentile of ``|z|``: the factor by which the stated widths
  would have to be multiplied for 68.27% of the answers to fall inside. Above 1 means the
  ranges were too narrow (overconfident), below 1 too wide.

Practice questions are left out. Every answer that is present for a question that counts is
used, whatever the phase of the game, so the report of a live game and the report of the
night file exported from it are the same by construction (`report_from_state` builds the
same structure that `report_from_night` reads).

Intervals: the design, and why
------------------------------
Every interval claims 95% coverage over repeated nights. None assumes that z is normal:
real answers are heavy-tailed.

One player (n answers, k of them inside the 68% range):

- ``hit68``: an exact binomial interval (Blaker's, which is never wider than Clopper-Pearson
  and has the same guarantee). It needs the player's answers to be independent draws of
  "inside or not". That holds across questions even when a question fools the whole room,
  because whether a question does so is itself drawn independently for each question.
- ``width_factor``: an order-statistic interval for a quantile. The number of the n values of
  |z| that lie below the true 68.27th percentile is Binomial(n, 0.6827) whatever the shape of
  the distribution, so the coverage of ``[|z|_(r), |z|_(s)]`` can be computed exactly; r and
  s depend on n alone. With fewer than 8 answers no largest value can bound the upper side
  (0.6827^n > 5%) and ``high`` is null; with fewer than 3 nothing can be bounded. Ten answers
  give ``[4th smallest, largest]``: honest, and wide.

The room (N answers from I players on J questions):

- Answers are not N independent draws. A question that fools everybody moves a whole column
  and an overconfident player moves a whole row. The variance of a room-level fraction is
  therefore estimated with two-way clustering (Cameron, Gelbach & Miller:
  V = V_questions + V_players - V_answers, never less than any one of the three).
- Ten questions are ten clusters, and hit rates per question are skewed (most questions
  behave, a few fool the room). The test statistic is therefore corrected for skewness (Hall's
  monotone transformation of the t statistic, with the third moment estimated from the same
  clusters and bounded so that a noisy estimate cannot run away), and compared with Student's
  t on min(I, J) - 2 degrees of freedom: one fewer than the textbook, because the simulation
  shows that the textbook value under-covers when five questions carry the night.
- ``hit68``: the set of proportions not rejected by that test, widened where needed to the
  score interval the same answers would give if they were all independent (the least that
  can be claimed).
- ``width_factor``: the set of factors q for which "68.27% of |z| lie below q" is not
  rejected by the same test; that is, the test is inverted on the quantile scale. No density
  estimate, no normality; heavy tails show up as a long upper side.

With fewer than three players or three questions there is no clustered interval: ``hit68``
then reports the whole range 0 to 1 and ``width_factor`` has null bounds.

What these intervals cannot do is see a shock that did not happen tonight: if one question in
ten fools the entire room and tonight had none, nothing in tonight's data shows it.
`tools/calibration_coverage.py` measures the coverage on simulated rooms, that case included.

Wording
-------
`personal_view` and `room_view` turn the numbers into sentences. A sentence states a fact
("your 68% ranges caught 4 of your 10 answers") or a conclusion that both intervals support;
when the intervals include calibration it says that the night cannot tell. Nobody is named in
the room report: ten answers bound one person's width factor so loosely that a "best
calibrated" player would be picked by noise, and a "worst calibrated" one would be shamed by
it.
"""

import math
from collections.abc import Iterable, Sequence
from functools import lru_cache
from statistics import NormalDist, median

FORMAT = "bayesian-quiz-report/1"
LEVEL = 0.95
#: The probability mass of a normal distribution within one sigma: 0.6827.
P68 = math.erf(math.sqrt(0.5))
#: Below this many answers the personal report says there is too little to go on.
MIN_ANSWERS = 5
#: Nominal central ranges shown in the coverage chart.
COVERAGE_LEVELS = (0.5, P68, 0.8, 0.9, 0.95)
#: Bound on the skewness correction, as a multiple of 1 / (t critical value).
_SKEW_BOUND = 0.75

_NORMAL = NormalDist()


# --------------------------------------------------------------------------------------
# z scores
# --------------------------------------------------------------------------------------

def z_score(mu: float, sigma: float, answer: float, dist: str = "normal") -> float | None:
    """How many stated widths the truth lies from the estimate; None if it cannot be computed.

    Lognormal answers are measured on the log scale: sigma is the "times or divide by" factor.
    """
    try:
        mu, sigma, answer = float(mu), float(sigma), float(answer)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(mu) and math.isfinite(sigma) and math.isfinite(answer)):
        return None
    if dist == "lognormal":
        if mu <= 0 or answer <= 0 or sigma <= 1:
            return None
        z = (math.log(answer) - math.log(mu)) / math.log(sigma)
    else:
        if sigma <= 0:
            return None
        z = (answer - mu) / sigma
    return z if math.isfinite(z) else None


# --------------------------------------------------------------------------------------
# Small-sample machinery (pure Python)
# --------------------------------------------------------------------------------------

def _binom_pmf(n: int, p: float) -> list[float]:
    return [math.comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(n + 1)]


def _bisect(f, lo: float, hi: float, iterations: int = 60) -> float:
    """A point where f changes sign between lo and hi (a sign change is assumed)."""
    positive_at_lo = f(lo) > 0
    for _ in range(iterations):
        mid = (lo + hi) / 2
        if (f(mid) > 0) == positive_at_lo:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _blaker_acceptability(k: int, n: int, p: float) -> float:
    """Blaker's p-value: the probability of an outcome no more "central" than k."""
    pmf = _binom_pmf(n, p)
    below = [0.0]
    for mass in pmf:
        below.append(below[-1] + mass)  # below[j] = P(X <= j - 1)
    tail = [min(below[x + 1], 1.0 - below[x]) for x in range(n + 1)]  # min(P(X<=x), P(X>=x))
    limit = tail[k] * (1 + 1e-9)
    return math.fsum(pmf[x] for x in range(n + 1) if tail[x] <= limit)


@lru_cache(maxsize=4096)
def binomial_interval(k: int, n: int, level: float = LEVEL) -> tuple[float, float]:
    """Exact interval for a proportion from k successes in n independent trials (Blaker 2000).

    The set of p that an exact test does not reject, so it contains the true p with
    probability >= level for every p; it lies inside the Clopper-Pearson interval.
    """
    if n <= 0:
        return 0.0, 1.0
    alpha = 1.0 - level
    steps = 400

    def accepted(p: float) -> bool:
        return _blaker_acceptability(k, n, p) > alpha

    inside = [i / steps for i in range(1, steps) if accepted(i / steps)]
    if not inside:  # cannot happen for sensible levels; fall back to the whole range
        return 0.0, 1.0
    first, last = inside[0], inside[-1]
    low = 0.0 if k <= 0 else _bisect(lambda p: 1.0 if accepted(p) else -1.0,
                                     first - 1 / steps, first)
    high = 1.0 if k >= n else _bisect(lambda p: 1.0 if accepted(p) else -1.0,
                                      last + 1 / steps, last)
    # The bisection ends a hair to one side of the edge: step outwards.
    return max(0.0, low - 1e-12), min(1.0, high + 1e-12)


def calibrated_hits(n: int, level: float = LEVEL) -> tuple[int, int]:
    """The hit counts k of n that are compatible with perfect calibration.

    These are the k whose `binomial_interval` contains 0.6827; a calibrated player lands in
    this range with probability >= level.
    """
    ks = [k for k in range(n + 1)
          if binomial_interval(k, n, level)[0] <= P68 <= binomial_interval(k, n, level)[1]]
    return (ks[0], ks[-1]) if ks else (0, n)


def _quantile_position(n: int, p: float) -> float:
    """1-based fractional rank of the p-quantile among n sorted values.

    Hyndman & Fan's type 8: approximately median-unbiased whatever the distribution.
    """
    return min(float(n), max(1.0, (n + 1 / 3) * p + 1 / 3))


def sample_quantile(sorted_values: Sequence[float], p: float) -> float | None:
    """The p-quantile of values that are already sorted; None for no values."""
    n = len(sorted_values)
    if n == 0:
        return None
    h = _quantile_position(n, p)
    lo = math.floor(h)
    hi = min(n, lo + 1)
    x_lo, x_hi = sorted_values[lo - 1], sorted_values[hi - 1]
    return x_lo + (h - lo) * (x_hi - x_lo)


@lru_cache(maxsize=1024)
def quantile_ranks(n: int, p: float = P68, level: float = LEVEL) -> tuple[int, int]:
    """Ranks (r, s) such that [x_(r), x_(s)] covers the p-quantile with probability >= level.

    r = 0 stands for "no lower bound" and s = n + 1 for "no upper bound". The count of
    values below the true quantile is Binomial(n, p), so the coverage of a pair is
    P(r <= B <= s - 1), whatever the distribution of the values. Among the pairs that reach
    the level, the choice prefers bounding both sides, then the fewest ranks apart, then the
    most even split of the miss probability. It depends on n only, never on the data.
    """
    if n <= 0:
        return 0, 1
    pmf = _binom_pmf(n, p)
    cdf = [0.0]
    for mass in pmf:
        cdf.append(cdf[-1] + mass)  # cdf[j] = P(B <= j - 1)
    h = _quantile_position(n, p)
    r_max, s_min = math.floor(h), math.ceil(h)
    best_key, best = None, (0, n + 1)
    for r in range(0, r_max + 1):
        for s in range(max(s_min, r + 1), n + 2):
            miss_low = cdf[r]  # P(B <= r - 1): the lower bound lies above the quantile
            miss_high = 1.0 - cdf[s]  # P(B >= s): the upper bound lies below it
            if 1.0 - miss_low - miss_high < level:
                continue
            key = ((r == 0) + (s == n + 1), s - r, max(miss_low, miss_high))
            if best_key is None or key < best_key:
                best_key, best = key, (r, s)
    return best


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (modified Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta function I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log1p(-x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _t_cdf(t: float, df: float) -> float:
    tail = 0.5 * _betainc(df / 2.0, 0.5, df / (df + t * t))
    return 1.0 - tail if t >= 0 else tail


@lru_cache(maxsize=1024)
def t_critical(df: float, level: float = LEVEL) -> float:
    """Two-sided critical value of Student's t: P(|T| <= c) = level."""
    target = 1.0 - (1.0 - level) / 2.0
    return _bisect(lambda t: _t_cdf(t, df) - target, 0.0, 1e6, iterations=100)


def _hall(t_stat: float, skew: float) -> float:
    """Hall's (1992) monotone transformation of a t statistic whose mean has this skewness."""
    a = skew / 3.0
    return t_stat + a * t_stat * t_stat + a * a * t_stat**3 / 3.0 + skew / 6.0


def _hall_inverse(value: float, skew: float) -> float:
    """The t statistic that `_hall` maps to value."""
    a = skew / 3.0
    if abs(a) < 1e-12:
        return value - skew / 6.0
    cube = 1.0 + 3.0 * a * (value - skew / 6.0)
    return (math.copysign(abs(cube) ** (1.0 / 3.0), cube) - 1.0) / a


# --------------------------------------------------------------------------------------
# One player
# --------------------------------------------------------------------------------------

def player_stats(z_values: Iterable[float], level: float = LEVEL) -> dict:
    """The report entry for one player from their z scores (any order)."""
    abs_z = sorted(abs(z) for z in z_values)
    n = len(abs_z)
    hits = sum(1 for a in abs_z if a <= 1.0)
    if n == 0:
        nothing = {"estimate": None, "low": None, "high": None}
        return {"n_answers": 0, "hits": 0, "hit68": dict(nothing), "width_factor": dict(nothing)}
    low, high = binomial_interval(hits, n, level)
    r, s = quantile_ranks(n, P68, level)
    return {
        "n_answers": n,
        "hits": hits,
        "hit68": {"estimate": hits / n, "low": low, "high": high},
        "width_factor": {
            "estimate": sample_quantile(abs_z, P68),
            "low": abs_z[r - 1] if r >= 1 else None,
            "high": abs_z[s - 1] if s <= n else None,
        },
    }


# --------------------------------------------------------------------------------------
# The room
# --------------------------------------------------------------------------------------

class _Sums:
    """Integer sums over the clusters of one kind (players or questions).

    With c = answers in a cluster and h = answers in it that are inside the threshold, the
    sums of h², c·h, h³, c·h², c²·h give the second and third moments of the cluster
    residuals h - c·p for any p, and they can be updated one answer at a time.
    """

    def __init__(self, sizes: list[int]):
        self.sizes = sizes
        self.hits = [0] * len(sizes)
        self.k = len(sizes)
        self.c2 = sum(c * c for c in sizes)
        self.c3 = sum(c**3 for c in sizes)
        self.h2 = self.ch = self.h3 = self.ch2 = self.c2h = 0

    def add(self, cluster: int) -> None:
        h, c = self.hits[cluster], self.sizes[cluster]
        self.h2 += 2 * h + 1
        self.ch += c
        self.h3 += 3 * h * h + 3 * h + 1
        self.ch2 += c * (2 * h + 1)
        self.c2h += c * c
        self.hits[cluster] = h + 1

    def variance(self, p: float, n: int) -> float:
        """Cluster-robust variance of the fraction (CR1: k/(k-1) small-sample factor)."""
        ss = self.h2 - 2 * p * self.ch + p * p * self.c2
        return self.k / (self.k - 1) * ss / (n * n)

    def third_cumulant(self, p: float, n: int) -> float:
        if self.k < 3:
            return 0.0
        s3 = self.h3 - 3 * p * self.ch2 + 3 * p * p * self.c2h - p**3 * self.c3
        return self.k * self.k / ((self.k - 1) * (self.k - 2)) * s3 / n**3


class _Room:
    """Answers as (player, question, |z|), with two-way clustered tests of a fraction.

    Every sum that depends on the order of the answers is a sum of integers, so the result
    does not change when players are shuffled or renamed (the anonymised export relies on it).
    """

    def __init__(self, answers: Iterable[tuple[object, object, float]], level: float = LEVEL):
        triples = sorted(((abs(z), p, q) for p, q, z in answers), key=lambda t: t[0])
        players: dict[object, int] = {}
        questions: dict[object, int] = {}
        self.abs_z = [a for a, _, _ in triples]
        self.player_of = [players.setdefault(p, len(players)) for _, p, _ in triples]
        self.question_of = [questions.setdefault(q, len(questions)) for _, _, q in triples]
        self.n = len(triples)
        self.n_players = len(players)
        self.n_questions = len(questions)
        self._per_player = [0] * self.n_players
        self._per_question = [0] * self.n_questions
        for i, j in zip(self.player_of, self.question_of, strict=True):
            self._per_player[i] += 1
            self._per_question[j] += 1
        self.df = min(self.n_players, self.n_questions) - 2
        self.t = t_critical(self.df, level) if self.df >= 1 else None

    def _fresh(self) -> tuple[_Sums, _Sums]:
        return _Sums(self._per_player), _Sums(self._per_question)

    def _moments(self, m: int, players: _Sums, questions: _Sums) -> tuple[float, float]:
        """Variance and third cumulant of the fraction m/N under two-way clustering."""
        n = self.n
        p = m / n
        v_questions = questions.variance(p, n)
        v_players = players.variance(p, n)
        v_answers = p * (1 - p) / (n - 1) if n > 1 else 0.0
        variance = max(v_questions + v_players - v_answers, v_questions, v_players, v_answers)
        return variance, questions.third_cumulant(p, n) + players.third_cumulant(p, n)

    def _skew(self, variance: float, cumulant: float) -> float:
        if variance <= 0.0:
            return 0.0
        bound = _SKEW_BOUND / self.t
        return max(-bound, min(bound, cumulant / variance**1.5))

    def fraction_within(self, threshold: float) -> dict:
        """Fraction of answers with |z| <= threshold, with its clustered interval."""
        if self.n == 0:
            return {"estimate": None, "low": None, "high": None}
        players, questions = self._fresh()
        m = 0
        for a, i, j in zip(self.abs_z, self.player_of, self.question_of, strict=True):
            if a > threshold:
                break
            m += 1
            players.add(i)
            questions.add(j)
        estimate = m / self.n
        if self.t is None:
            return {"estimate": estimate, "low": 0.0, "high": 1.0}
        t, n = self.t, self.n
        variance, cumulant = self._moments(m, players, questions)
        se = math.sqrt(variance)
        skew = self._skew(variance, cumulant)
        # (estimate - p0) / se must lie between the two inverse-transformed critical values.
        low = estimate - _hall_inverse(t, skew) * se
        high = estimate - _hall_inverse(-t, skew) * se
        # Score ("Wilson") interval for independent answers, with the same t: the floor.
        centre = (estimate + t * t / (2 * n)) / (1 + t * t / n)
        spread = (t * math.sqrt(estimate * (1 - estimate) / n + t * t / (4 * n * n))
                  / (1 + t * t / n))
        low = min(low, centre - spread, estimate)
        high = max(high, centre + spread, estimate)
        return {"estimate": estimate, "low": max(0.0, low), "high": min(1.0, high)}

    def quantile(self, p: float = P68) -> dict:
        """The p-quantile of |z| with the interval obtained by inverting the clustered test."""
        estimate = sample_quantile(self.abs_z, p)
        if self.n == 0 or self.t is None:
            return {"estimate": estimate, "low": None, "high": None}
        n, t = self.n, self.t
        floor = p * (1 - p) / n
        players, questions = self._fresh()

        def accepted(m: int) -> bool:
            variance, cumulant = self._moments(m, players, questions)
            variance = max(variance, floor)
            statistic = (m / n - p) / math.sqrt(variance)
            return abs(_hall(statistic, self._skew(variance, cumulant))) <= t

        lowest = 0 if accepted(0) else None
        highest = lowest
        for m0 in range(n):
            players.add(self.player_of[m0])
            questions.add(self.question_of[m0])
            m = m0 + 1
            if m < n and self.abs_z[m] == self.abs_z[m0]:
                continue  # inside a run of equal values: not a count that can occur
            if accepted(m):
                if lowest is None:
                    lowest = m
                highest = m
        if lowest is None:  # heavy ties: no attainable count is compatible; the estimate stands
            return {"estimate": estimate, "low": estimate, "high": estimate}
        low = None if lowest == 0 else min(self.abs_z[lowest - 1], estimate)
        high = None if highest == n else max(self.abs_z[highest], estimate)
        return {"estimate": estimate, "low": low, "high": high}


def room_stats(answers: Iterable[tuple[object, object, float]], level: float = LEVEL) -> dict:
    """The "room" part of the report from (player, question, z) triples."""
    room = _Room(answers, level)
    return {
        "n_players": room.n_players,
        "n_questions": room.n_questions,
        "n_answers": room.n,
        "hit68": room.fraction_within(1.0),
        "width_factor": room.quantile(P68),
    }


# --------------------------------------------------------------------------------------
# Reading a night
# --------------------------------------------------------------------------------------

class _Answer:
    __slots__ = ("dist", "mu", "question", "seconds", "sigma", "z")

    def __init__(self, question: int, z: float, mu: float, sigma: float, dist: str,
                 seconds: float | None):
        self.question, self.z, self.mu, self.sigma = question, z, mu, sigma
        self.dist, self.seconds = dist, seconds


class _Night:
    """The answers of a night that count: non-practice questions, usable estimates."""

    def __init__(self, night: dict):
        self.questions: dict[int, dict] = {}
        for position, q in enumerate(night.get("questions") or []):
            if q.get("practice"):
                continue
            self.questions[q.get("index", position)] = q
        self.players: list[tuple[str, list[_Answer]]] = []
        for player in night.get("players") or []:
            latest: dict[int, _Answer] = {}
            for a in player.get("answers") or []:
                q = self.questions.get(a.get("question"))
                if q is None:
                    continue
                dist = a.get("dist") or q.get("distribution") or "normal"
                z = z_score(a.get("mu"), a.get("sigma"), q.get("answer"), dist)
                if z is None:
                    continue
                seconds = a.get("seconds_into_question")
                latest[a["question"]] = _Answer(
                    a["question"], z, float(a["mu"]), float(a["sigma"]), dist,
                    float(seconds) if isinstance(seconds, int | float) else None)
            self.players.append((player.get("id"), [latest[qi] for qi in sorted(latest)]))

    def triples(self) -> list[tuple[int, int, float]]:
        return [(n, a.question, a.z) for n, (_, answers) in enumerate(self.players)
                for a in answers]

    def answers_of(self, player_id: str) -> list[_Answer] | None:
        for pid, answers in self.players:
            if pid == player_id:
                return answers
        return None


def _night_from_state(game_state, only: str | None = None) -> dict:
    """The part of a night dict that the report needs, read from a live GameState.

    Works on the current state classes and on the pending ones that add `Estimate.dist`,
    `Question.distribution` and `Question.practice`. `only` reads one participant.
    """
    questions = [
        {
            "index": index,
            "text": q.text,
            "answer": q.answer,
            "unit": getattr(q, "unit", ""),
            "scale": getattr(q, "scale", None),
            "distribution": getattr(q, "distribution", "normal"),
            "practice": bool(getattr(q, "practice", False)),
        }
        for index, q in enumerate(game_state.questions)
    ]
    players = [
        {
            "id": p.id,
            "answers": [
                {"question": qi, "mu": est.mu, "sigma": est.sigma,
                 "dist": getattr(est, "dist", None) or questions[qi]["distribution"]}
                for qi, est in sorted(p.estimates.items()) if 0 <= qi < len(questions)
            ],
        }
        for p in game_state.participants.values() if only is None or p.id == only
    ]
    return {"questions": questions, "players": players}


def combine_nights(nights: Sequence[dict]) -> dict:
    """Several nights as one: questions renumbered, players kept apart night by night.

    A person who came twice counts as two players (ids are per night), which is what the
    clustered intervals need: nothing links their two sets of answers.
    """
    if len(nights) == 1:
        return nights[0]
    questions, players, offset = [], [], 0
    for number, night in enumerate(nights):
        index_map = {}
        for position, q in enumerate(night.get("questions") or []):
            index_map[q.get("index", position)] = offset + position
            questions.append({**q, "index": offset + position})
        offset += len(night.get("questions") or [])
        for player in night.get("players") or []:
            players.append({
                **player,
                "id": f"night{number + 1}:{player.get('id')}",
                "answers": [{**a, "question": index_map[a["question"]]}
                            for a in player.get("answers") or [] if a.get("question") in index_map],
            })
    return {"format": nights[0].get("format"), "questions": questions, "players": players}


# --------------------------------------------------------------------------------------
# The report (contract section 6)
# --------------------------------------------------------------------------------------

def report_from_night(night: dict) -> dict:
    """The calibration report of a night dict ("bayesian-quiz-night/1")."""
    data = _Night(night)
    return {
        "format": FORMAT,
        "level": LEVEL,
        "room": room_stats(data.triples()),
        "players": {pid: player_stats(a.z for a in answers)
                    for pid, answers in data.players if answers},
    }


def report_from_state(game_state) -> dict:
    """The same report, read from a live `GameState`."""
    return report_from_night(_night_from_state(game_state))


# --------------------------------------------------------------------------------------
# Words
# --------------------------------------------------------------------------------------

_NUMBER_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                 "ten", "eleven", "twelve")


def _count_word(n: int) -> str:
    return _NUMBER_WORDS[n] if 0 <= n < len(_NUMBER_WORDS) else str(n)


def format_percent(x: float | None) -> str:
    return "–" if x is None else f"{round(100 * x)}%"


def format_factor(x: float | None) -> str:
    """A width factor for people: 2.3×, 12×, more than 100×."""
    if x is None:
        return "–"
    if x >= 100:
        return "more than 100×"
    if x >= 10:
        return f"{x:.0f}×"
    if x >= 0.1:
        return f"{x:.1f}×"
    return f"{x:.2f}×"


def _factor_range(low: float | None, high: float | None) -> str:
    if low is not None and high is not None:
        low_text, high_text = format_factor(low), format_factor(high)
        return low_text if low_text == high_text else f"{low_text} to {high_text}"
    if low is not None:
        return f"at least {format_factor(low)}"
    if high is not None:
        return f"at most {format_factor(high)}"
    return "an unknown factor"


def verdict(stats: dict, min_answers: int = 1) -> str:
    """What both intervals allow us to say: "narrow", "wide", "unclear" or "too_little".

    "narrow" (ranges too narrow) needs the hit-rate interval to lie below 68.27% *and* the
    width-factor interval to lie above 1; "wide" the reverse. Anything else is "unclear".
    """
    hit, width = stats["hit68"], stats["width_factor"]
    n = stats.get("n_answers", 0)
    if n < min_answers or hit["estimate"] is None:
        return "too_little"
    if hit["high"] < P68 and width["low"] is not None and width["low"] > 1.0:
        return "narrow"
    if hit["low"] > P68 and width["high"] is not None and width["high"] < 1.0:
        return "wide"
    return "unclear"


def personal_sentences(stats: dict) -> dict:
    """Plain-language sentences for one player's report entry.

    Returns {"verdict", "headline", "sentences", "note"}. The headline is a fact. The
    sentences conclude only what `verdict` allows; "unclear" says so.
    """
    n, k = stats["n_answers"], stats["hits"]
    hit, width = stats["hit68"], stats["width_factor"]
    kind = verdict(stats, MIN_ANSWERS)
    if n == 1:
        headline = f"Your 68% range {'caught' if k else 'missed'} the one answer you gave."
    elif k == n:
        headline = f"Your 68% ranges caught all {_count_word(n)} of your answers."
    elif k == 0:
        headline = f"Your 68% ranges caught none of your {_count_word(n)} answers."
    else:
        headline = f"Your 68% ranges caught {k} of your {n} answers."
    note = None
    if kind == "too_little":
        sentences = ["That is too little to say anything about how well your ranges fit."]
    else:
        lo_k, hi_k = calibrated_hits(n)
        typical = f"A perfectly calibrated player catches {lo_k} to {hi_k} of {n} on most nights"
        note = (f"95% interval for your long-run hit rate: {format_percent(hit['low'])} to "
                f"{format_percent(hit['high'])}. Calibrated is 68%.")
        factors = _factor_range(width["low"], width["high"])
        if kind == "narrow":
            sentences = [
                f"{typical}, so your ranges were probably too narrow tonight.",
                f"To catch 68% they would have had to be {factors} as wide.",
            ]
        elif kind == "wide":
            sentences = [f"{typical}, so your ranges were probably wider than they needed to be."]
            if width["high"] < 0.95:  # "1.0× as wide" would say nothing
                sentences.append(f"Ranges {format_factor(width['high'])} as wide would probably "
                                 "still have caught 68%.")
        else:
            sentences = [
                f"{typical}, so {_count_word(n)} answers cannot tell whether your ranges were "
                "too narrow, too wide or just right.",
            ]
    return {"verdict": kind, "headline": headline, "sentences": sentences, "note": note}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def room_sentences(room: dict) -> dict:
    """Plain-language sentences for the room part of a report.

    Returns {"verdict", "headline", "headline_parts", "sentences", "footnote"}; the headline is
    a fact, and `headline_parts` is the same sentence as (before, figure, after) so a template
    can set the figure apart.
    """
    hit, width = room["hit68"], room["width_factor"]
    n = room["n_answers"]
    if not n:
        return {"verdict": "too_little", "headline": "No answers to report on.",
                "headline_parts": ("No answers to report on.", "", ""),
                "sentences": [], "footnote": ""}
    counts = (f"{_plural(n, 'answer')} from {_plural(room['n_players'], 'player')} on "
              f"{_plural(room['n_questions'], 'question')}")
    kind = verdict(room)
    if hit["low"] <= 0.0 and hit["high"] >= 1.0:  # too few clusters: nothing is bounded
        kind = "too_little"
    if kind == "too_little":  # a percentage would dress up a handful of answers
        hits = round(hit["estimate"] * n)
        parts = ("Our 68% ranges caught", f"{hits} of {n}", "answers." if n > 1 else "answer.")
    else:
        parts = ("Our 68% ranges caught the answer", format_percent(hit["estimate"]),
                 "of the time.")
    headline = " ".join(parts)
    interval = f"{format_percent(hit['low'])} to {format_percent(hit['high'])}"
    factors = _factor_range(width["low"], width["high"])
    if kind == "too_little":
        sentences = ["Too few players or questions to say what that means for the room."]
        footnote = f"{counts}."
    else:
        if kind == "narrow":
            sentences = [f"Too narrow: catching 68% would have taken ranges {factors} as wide."]
        elif kind == "wide":
            sentences = [f"Wider than needed: ranges {format_factor(width['high'])} as wide "
                         "would still have caught 68%." if width["high"] < 0.95
                         else "A little wider than needed to catch 68%."]
        else:
            sentences = [f"One night cannot tell whether that is too narrow or too wide: "
                         f"anything from {interval} fits."]
        footnote = (f"{counts}. 95% interval for the hit rate: {interval}, counting each "
                    "question and each player as one cluster.")
    return {"verdict": kind, "headline": headline, "headline_parts": parts,
            "sentences": sentences, "footnote": footnote}


# --------------------------------------------------------------------------------------
# View models: what the templates draw
# --------------------------------------------------------------------------------------

def _bar_path(x: float, y: float, w: float, base_y: float, radius: float = 5.0) -> str:
    """An SVG path for a column: rounded at the data end, square on the baseline."""
    r = max(0.0, min(radius, w / 2, base_y - y))
    return (f"M{x:.1f},{base_y:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
            f"H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{base_y:.1f} Z")


def _coverage_levels(room: _Room) -> list[dict]:
    levels = []
    for level in COVERAGE_LEVELS:
        threshold = 1.0 if level == P68 else _NORMAL.inv_cdf((1 + level) / 2)
        levels.append({"nominal": level, **room.fraction_within(threshold)})
    return levels


def _coverage_chart(levels: list[dict]) -> dict:
    """Bars: of the ranges that claimed X%, how many caught the answer.

    Geometry is in the units of the viewBox; the template only places it.
    """
    width, height = 640, 400
    left, right, top, bottom = 70, 16, 40, 78
    plot_w, plot_h = width - left - right, height - top - bottom
    base_y = top + plot_h

    def y(fraction: float) -> float:
        return round(base_y - fraction * plot_h, 1)

    slot = plot_w / len(levels)
    bar_w = round(slot * 0.42, 1)
    bars = []
    for n, level in enumerate(levels):
        cx = left + slot * (n + 0.5)
        estimate = level["estimate"] or 0.0
        high = level["high"] if level["high"] is not None else estimate
        bars.append({
            "x": round(cx - bar_w / 2, 1),
            "cx": round(cx, 1),
            "w": bar_w,
            "y": y(estimate),
            "h": round(estimate * plot_h, 1),
            "path": _bar_path(cx - bar_w / 2, y(estimate), bar_w, base_y),
            "target_y": y(level["nominal"]),
            "target_x1": round(cx - slot * 0.40, 1),
            "target_x2": round(cx + slot * 0.40, 1),
            "low_y": y(level["low"]) if level["low"] is not None else None,
            "high_y": y(level["high"]) if level["high"] is not None else None,
            "label": format_percent(level["nominal"]),
            "value": format_percent(level["estimate"]),
            # The figure sits on top of the interval, or on the "claimed" line if that is
            # where it would collide.
            "value_y": round((y(level["nominal"]) if 0 <= y(high) - y(level["nominal"]) < 36
                              else y(high)) - 12, 1),
            "title": (f"{format_percent(level['nominal'])} ranges caught "
                      f"{format_percent(level['estimate'])} of the answers (95% interval "
                      f"{format_percent(level['low'])} to {format_percent(level['high'])})"),
        })
    return {
        "width": width, "height": height, "left": left, "right": width - right,
        "base_y": base_y, "top": top, "label_y": base_y + 30, "caption_y": base_y + 62,
        "mid_x": round(left + plot_w / 2, 1),
        "ticks": [{"y": y(f), "label": format_percent(f)} for f in (0, 0.25, 0.5, 0.75, 1.0)],
        "bars": bars,
        "title": "How often the range caught the answer",
        "x_label": "what the range claimed",
        "legend_target": "claimed",
        "legend_bar": "caught",
        "levels": levels,
    }


def _pit_chart(z_values: Sequence[float], bins: int = 10) -> dict:
    """Histogram of where the truth fell inside each person's curve (the PIT).

    0 means far below the curve, 1 far above; calibrated answers give a flat histogram, a
    U shape means the ranges were too narrow, a hump too wide, a slope a shared bias.
    """
    counts = [0] * bins
    for z in z_values:
        counts[min(bins - 1, int(_NORMAL.cdf(z) * bins))] += 1
    total = sum(counts)
    shares = [c / total if total else 0.0 for c in counts]
    width, height = 640, 400
    left, right, top, bottom = 70, 16, 40, 78
    plot_w, plot_h = width - left - right, height - top - bottom
    base_y = top + plot_h
    expected = 1 / bins
    tick_step = 0.1 if max(shares, default=0.0) <= 0.4 else 0.2
    y_max = max(0.2, math.ceil(max(shares, default=0.0) / tick_step - 1e-9) * tick_step)

    def y(share: float) -> float:
        return round(base_y - share / y_max * plot_h, 1)

    slot = plot_w / bins
    bars = [{
        "x": round(left + slot * n + 3, 1),
        "w": round(slot - 6, 1),
        "y": y(share),
        "h": round(share / y_max * plot_h, 1),
        "path": _bar_path(left + slot * n + 3, y(share), slot - 6, base_y),
        "title": f"{counts[n]} answers ({format_percent(share)})",
    } for n, share in enumerate(shares)]
    ticks = [{"y": y(step * tick_step), "label": format_percent(step * tick_step)}
             for step in range(round(y_max / tick_step) + 1)]
    return {
        "width": width, "height": height, "left": left, "right": width - right,
        "base_y": base_y, "top": top, "label_y": base_y + 30, "caption_y": base_y + 62,
        "mid_x": round(left + plot_w / 2, 1),
        "bars": bars, "ticks": ticks,
        "expected_y": y(expected),
        "expected_label": "if calibrated",
        "legend_bar": "share of answers",
        "x_label": "",
        "title": "Where the truth fell inside people's curves",
        "label_low": "far below",
        "label_mid": "near the best guess",
        "label_high": "far above",
        "counts": counts, "shares": shares, "tails": shares[0] + shares[-1],
    }


def room_view(night: dict) -> dict:
    """Everything `fragments/report_room.html` needs, from a night dict."""
    data = _Night(night)
    triples = data.triples()
    room = _Room(triples)
    stats = {
        "n_players": room.n_players, "n_questions": room.n_questions, "n_answers": room.n,
        "hit68": room.fraction_within(1.0), "width_factor": room.quantile(P68),
    }
    words = room_sentences(stats)
    view = {
        "ready": room.n > 0,
        "stats": stats,
        **words,
        "headline_before": words["headline_parts"][0],
        "headline_figure": words["headline_parts"][1],
        "headline_after": words["headline_parts"][2],
        "hit68_text": format_percent(stats["hit68"]["estimate"]),
        "interval_text": (f"{format_percent(stats['hit68']['low'])} to "
                          f"{format_percent(stats['hit68']['high'])}"),
        "width_text": format_factor(stats["width_factor"]["estimate"]),
        "width_interval_text": _factor_range(stats["width_factor"]["low"],
                                             stats["width_factor"]["high"]),
        "coverage_chart": None,
        "pit_chart": None,
    }
    if room.n and view["verdict"] != "too_little":  # a handful of answers: charts of noise
        view["coverage_chart"] = _coverage_chart(_coverage_levels(room))
        view["pit_chart"] = _pit_chart([z for _, _, z in triples])
    return view


def room_view_from_state(game_state) -> dict:
    """`room_view` for a live `GameState`."""
    return room_view(_night_from_state(game_state))


def _strip_chart(z_values: Sequence[float]) -> dict:
    """One dot per answer: where the truth landed, in units of the player's own range."""
    width, row_h, radius = 320, 15, 6
    left, right, limit = 14, 14, 4.0
    plot_w = width - left - right

    def x(z: float) -> float:
        return round(left + (max(-limit, min(limit, z)) + limit) / (2 * limit) * plot_w, 1)

    placed: list[tuple[float, int]] = []
    dots = []
    for z in sorted(z_values, key=abs):
        cx = x(z)
        row = 0
        while any(r == row and abs(px - cx) < 2 * radius + 1 for px, r in placed):
            row += 1
        placed.append((cx, row))
        dots.append({"cx": cx, "row": row, "hit": abs(z) <= 1.0, "beyond": abs(z) > limit})
    rows = max((d["row"] for d in dots), default=0) + 1
    top = 22
    axis_y = top + rows * row_h + 2
    for d in dots:
        cx, cy = d["cx"], axis_y - 3 - radius - d["row"] * row_h
        d["cy"] = cy
        tip = radius + 2 if cx > width / 2 else -(radius + 2)  # off the scale: an arrowhead
        d["arrow"] = (f"{cx - tip / 2:.1f},{cy - radius:.1f} {cx + tip / 2:.1f},{cy:.1f} "
                      f"{cx - tip / 2:.1f},{cy + radius:.1f}") if d["beyond"] else None
    return {
        "width": width, "height": axis_y + 22, "axis_y": axis_y, "radius": radius,
        "left": left, "right": width - right,
        "band_x": x(-1.0), "band_w": round(x(1.0) - x(-1.0), 1), "band_top": top - 4,
        "band_h": axis_y - top + 4, "centre_x": x(0.0),
        "dots": dots,
        "label_band": "your 68% range",
        "label_low": "← truth was lower",
        "label_high": "truth was higher →",
    }


def personal_view(night: dict, player_id: str) -> dict | None:
    """Everything `fragments/report_personal.html` needs; None for a player without answers."""
    answers = _Night(night).answers_of(player_id)
    if not answers:
        return None
    stats = player_stats(a.z for a in answers)
    return {
        "stats": stats,
        **personal_sentences(stats),
        "strip": _strip_chart([a.z for a in answers]),
    }


def personal_view_from_state(game_state, participant_id: str) -> dict | None:
    """`personal_view` for a live `GameState`; reads that participant only."""
    participant = game_state.participants.get(participant_id)
    if participant is None or not participant.estimates:
        return None
    return personal_view(_night_from_state(game_state, only=participant_id), participant_id)


# --------------------------------------------------------------------------------------
# Beyond the report: what the talk deck shows
# --------------------------------------------------------------------------------------

def _closeness(error: float, errors: Sequence[float]) -> float:
    """Share of the answers that were further from the truth (ties count half)."""
    further = sum(1 for e in errors if e > error)
    same = sum(1 for e in errors if e == error)
    return (further + same / 2) / len(errors)


def insights_from_night(night: dict) -> dict:
    """Numbers for the talk deck that are not in the report: questions, crowd, widths.

    Every figure is a plain summary of the night's answers. Names of players never appear.
    """
    data = _Night(night)
    by_question: dict[int, list[tuple[int, _Answer]]] = {qi: [] for qi in data.questions}
    for n, (_, answers) in enumerate(data.players):
        for a in answers:
            by_question[a.question].append((n, a))

    def position(a: _Answer) -> float:  # the scale on which the answer is a distance
        return math.log(a.mu) if a.dist == "lognormal" else a.mu

    def spread(a: _Answer) -> float:
        return math.log(a.sigma) if a.dist == "lognormal" else a.sigma

    questions = []
    closeness: dict[int, list[float]] = {}
    crowd_closeness = []
    thirds = {"narrow": [0, 0], "middle": [0, 0], "wide": [0, 0]}
    width_ratios = []
    seconds = []
    for qi, q in data.questions.items():
        entries = by_question[qi]
        if not entries:
            continue
        zs = [a.z for _, a in entries]
        hits = sum(1 for z in zs if abs(z) <= 1.0)
        n_answers = len(entries)
        # Distances are compared on one scale: the one most answers to the question used.
        lognormal = 2 * sum(1 for _, a in entries if a.dist == "lognormal") > len(entries)
        entries = [(n, a) for n, a in entries if (a.dist == "lognormal") == lognormal]
        truth = math.log(q["answer"]) if lognormal else float(q["answer"])
        positions = [position(a) for _, a in entries]
        errors = [abs(x - truth) for x in positions]
        crowd = median(positions)
        crowd_share = _closeness(abs(crowd - truth), errors)
        if len(entries) >= 3:
            crowd_closeness.append(crowd_share)
            for (n, _), error in zip(entries, errors, strict=True):
                closeness.setdefault(n, []).append(_closeness(error, errors))
        mad = median(abs(x - crowd) for x in positions)
        if len(entries) >= 6 and mad > 0:
            width_ratios.append(median(spread(a) for _, a in entries) / (1.4826 * mad))
        if len(entries) >= 6:
            ranked = sorted(entries, key=lambda e: spread(e[1]))
            cut = len(ranked) // 3
            for name, part in (("narrow", ranked[:cut]), ("middle", ranked[cut:len(ranked) - cut]),
                               ("wide", ranked[len(ranked) - cut:])):
                thirds[name][0] += sum(1 for _, a in part if abs(a.z) <= 1.0)
                thirds[name][1] += len(part)
        seconds.extend(a.seconds for _, a in entries if a.seconds is not None)
        questions.append({
            "index": qi,
            "text": q.get("text", ""),
            "unit": q.get("unit", ""),
            "answer": q.get("answer"),
            "distribution": "lognormal" if lognormal else "normal",
            "n_answers": n_answers,
            "hits": hits,
            "hit_rate": hits / n_answers,
            "median_z": median(zs),
            "crowd_median": math.exp(crowd) if lognormal else crowd,
            "crowd_closer_than": crowd_share,
        })

    # A player who answered the room's median every time: where would they have placed?
    n_scored = len(crowd_closeness)
    crowd = None
    if n_scored:
        crowd_mean = sum(crowd_closeness) / n_scored
        rivals = [sum(v) / len(v) for v in closeness.values() if 2 * len(v) >= n_scored]
        crowd = {
            "closer_than": crowd_mean,
            "rank": 1 + sum(1 for r in rivals if r > crowd_mean),
            "of": len(rivals) + 1,
            "n_questions": n_scored,
            "best_individual": max(rivals, default=None),
        }

    report = report_from_night(night)
    kinds = [verdict(p, MIN_ANSWERS) for p in report["players"].values() if p["n_answers"]]
    room = report["room"]
    naive = None
    if room["n_answers"]:
        n, p = room["n_answers"], room["hit68"]["estimate"]
        z = _NORMAL.inv_cdf(0.975)
        centre = (p + z * z / (2 * n)) / (1 + z * z / n)
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        naive = {"low": centre - half, "high": centre + half}
    full = max((p["n_answers"] for p in report["players"].values()), default=0)
    return {
        "report": report,
        "questions": questions,
        "hardest": sorted((q for q in questions if q["n_answers"] >= 3),
                          key=lambda q: (q["hit_rate"], -abs(q["median_z"])))[:3],
        "crowd": crowd,
        "widths": {
            "thirds": {name: {"hits": h, "n": n, "rate": h / n if n else None}
                       for name, (h, n) in thirds.items()},
            "stated_vs_spread": median(width_ratios) if width_ratios else None,
        },
        "median_seconds": median(seconds) if seconds else None,
        "players": {
            "with_answers": len(kinds),
            "narrow": kinds.count("narrow"),
            "wide": kinds.count("wide"),
            "unclear": kinds.count("unclear"),
            "too_little": kinds.count("too_little"),
            "full_night": full,
            "calibrated_hits": calibrated_hits(full) if full else None,
            "ranks": quantile_ranks(full) if full else None,
        },
        "naive_hit68": naive,
    }

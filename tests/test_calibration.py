"""The calibration report: z scores, the intervals and the report JSON."""

import json
import math
import random
from math import comb
from types import SimpleNamespace

import pytest

from bayesian_quiz import calibration
from bayesian_quiz.calibration import (
    LEVEL,
    P68,
    binomial_interval,
    calibrated_hits,
    player_stats,
    quantile_ranks,
    report_from_night,
    report_from_state,
    room_stats,
    sample_quantile,
    t_critical,
    z_score,
)
from bayesian_quiz.state import Estimate, GameManager, Participant, Question

NICKNAMES = ["Ada Lovelace", "Sigma Grindset", "The Regularizer", "Prior Knowledge", "Overfit Olli",
             "Bayes Watch", "Null Hypothesis", "Markov Chain Gang", "R² Too", "Wide Margin"]


def make_night(players=20, questions=8, seed=1, confidence=0.5, shock=0.5, missing=0.1):
    """A simulated night in the night-file format, with invented nicknames.

    Every player states ranges `confidence` times as wide as their errors really are, and
    every question moves the whole room by a shared shock.
    """
    rng = random.Random(seed)
    start = 1_800_000_000.0
    qs = []
    for index in range(questions):
        answer = round(math.exp(rng.uniform(1.0, 9.0)), 1)
        qs.append({"index": index, "text": f"Simulated question {index + 1}?", "answer": answer,
                   "unit": "units", "scale": round(answer / 5, 2), "distribution": "normal",
                   "practice": False})
    shocks = [rng.gauss(0.0, shock) for _ in qs]
    ps = []
    for number in range(players):
        answers, total = [], 0.0
        for q, s in zip(qs, shocks, strict=True):
            if rng.random() < missing:
                continue
            spread = q["answer"] / 8
            mu = q["answer"] + spread * (rng.gauss(0.0, 1.0) + s)
            sigma = spread * confidence * math.exp(rng.gauss(0.0, 0.2))
            points = round(100 * math.exp(-abs(mu - q["answer"]) / q["scale"]), 1)
            total += points
            seconds = round(rng.uniform(3.0, 29.0), 3)
            answers.append({"question": q["index"], "mu": round(mu, 3), "sigma": round(sigma, 3),
                            "dist": "normal",
                            "submitted_at": start + 600 + 90 * q["index"] + seconds,
                            "seconds_into_question": seconds, "points": points})
        ps.append({"id": f"{rng.getrandbits(128):032x}",
                   "nickname": f"{NICKNAMES[number % len(NICKNAMES)]} {number}",
                   "joined_at": start + rng.uniform(0.0, 500.0), "total_score": round(total, 1),
                   "answers": answers})
    return {"format": "bayesian-quiz-night/1", "slug": "simulated",
            "night_id": "20270119T180000-a1b2c3", "started_at": start, "phase": "end",
            "intro_slide": 0, "current_question_index": questions - 1, "question_deadline": None,
            "seconds_remaining": None, "show_report": True, "questions": qs, "players": ps}


def binomial_pmf(n, p):
    return [comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(n + 1)]


# ---------------------------------------------------------------- z scores

def test_z_score_normal_is_error_in_stated_widths():
    assert z_score(10.0, 2.0, 13.0) == pytest.approx(1.5)
    assert z_score(10.0, 2.0, 7.0, "normal") == pytest.approx(-1.5)


def test_z_score_lognormal_is_measured_on_the_log_scale():
    # "100, times or divide by 2": 400 is two factors of two away.
    assert z_score(100.0, 2.0, 400.0, "lognormal") == pytest.approx(2.0)
    assert z_score(100.0, 2.0, 50.0, "lognormal") == pytest.approx(-1.0)


@pytest.mark.parametrize(("mu", "sigma", "answer", "dist"), [
    (1.0, 0.0, 2.0, "normal"), (1.0, -1.0, 2.0, "normal"), (None, 1.0, 2.0, "normal"),
    ("x", 1.0, 2.0, "normal"), (1.0, float("nan"), 2.0, "normal"),
    (1.0, 1.0, float("inf"), "normal"), (0.0, 2.0, 5.0, "lognormal"),
    (5.0, 1.0, 5.0, "lognormal"), (5.0, 2.0, -1.0, "lognormal"),
])
def test_z_score_refuses_what_it_cannot_measure(mu, sigma, answer, dist):
    assert z_score(mu, sigma, answer, dist) is None


# ---------------------------------------------------------------- one player's hit rate

def test_binomial_interval_known_values():
    low, high = binomial_interval(4, 10)
    assert (round(low, 3), round(high, 3)) == (0.150, 0.717)
    assert binomial_interval(0, 10)[0] == 0.0
    assert binomial_interval(10, 10)[1] == 1.0
    assert binomial_interval(0, 1) == (0.0, pytest.approx(0.95, abs=1e-6))


@pytest.mark.parametrize("n", range(1, 16))
def test_binomial_interval_covers_at_least_95_percent_for_every_true_rate(n):
    intervals = [binomial_interval(k, n) for k in range(n + 1)]
    for step in range(1, 400):
        p = step / 400
        covered = sum(mass for mass, (low, high) in zip(binomial_pmf(n, p), intervals, strict=True)
                      if low <= p <= high)
        assert covered >= LEVEL - 1e-9, (n, p, covered)


def test_binomial_interval_is_no_wider_than_clopper_pearson():
    # Blaker's interval sits inside the classic exact one; 0.122 to 0.738 for 4 of 10.
    low, high = binomial_interval(4, 10)
    assert low >= 0.1215
    assert high <= 0.7377


def test_calibrated_hits_is_the_range_a_calibrated_player_lands_in():
    lo, hi = calibrated_hits(10)
    assert (lo, hi) == (4, 9)
    inside = sum(binomial_pmf(10, P68)[lo:hi + 1])
    assert inside >= LEVEL
    for k in range(11):
        low, high = binomial_interval(k, 10)
        assert (low <= P68 <= high) == (lo <= k <= hi)


# ---------------------------------------------------------------- one player's width factor

@pytest.mark.parametrize("n", range(1, 31))
def test_quantile_ranks_cover_the_quantile_at_least_95_percent(n):
    r, s = quantile_ranks(n)
    assert 0 <= r < s <= n + 1
    # [x_(r), x_(s)] holds the quantile when r..s-1 of the n values fall below it.
    covered = sum(binomial_pmf(n, P68)[r:s])
    assert covered >= LEVEL - 1e-12, (n, r, s, covered)


def test_quantile_ranks_for_the_usual_nights():
    assert quantile_ranks(1) == (0, 2)       # nothing can be bounded
    assert quantile_ranks(4) == (1, 5)       # only from below
    assert quantile_ranks(5) == (2, 6)
    assert quantile_ranks(10) == (4, 10)     # 4th smallest to the largest
    assert quantile_ranks(15) == (7, 14)


def test_sample_quantile():
    assert sample_quantile([], 0.5) is None
    assert sample_quantile([3.0], 0.68) == 3.0
    values = [float(v) for v in range(1, 101)]
    assert sample_quantile(values, 0.5) == pytest.approx(50.5)
    assert 68.0 <= sample_quantile(values, P68) <= 69.5


def test_player_stats_shape_and_values():
    z = [0.2, -0.5, 0.9, 1.4, -2.0, 3.0, 0.1, -0.7, 5.0, 1.1]
    stats = player_stats(z)
    assert stats["n_answers"] == 10
    assert stats["hits"] == 5
    assert stats["hit68"]["estimate"] == 0.5
    assert (stats["hit68"]["low"], stats["hit68"]["high"]) == binomial_interval(5, 10)
    ordered = sorted(abs(v) for v in z)
    assert stats["width_factor"]["low"] == ordered[3]     # 4th smallest
    assert stats["width_factor"]["high"] == ordered[9]    # largest
    assert ordered[3] <= stats["width_factor"]["estimate"] <= ordered[9]
    assert player_stats(reversed(z)) == stats


def test_player_stats_without_answers_is_all_null():
    stats = player_stats([])
    assert stats == {"n_answers": 0, "hits": 0,
                     "hit68": {"estimate": None, "low": None, "high": None},
                     "width_factor": {"estimate": None, "low": None, "high": None}}


def test_player_stats_with_few_answers_leaves_the_width_factor_open():
    stats = player_stats([0.5, -3.0, 1.2])
    assert stats["width_factor"]["high"] is None      # three answers cannot bound it above
    assert stats["width_factor"]["low"] == 0.5
    one = player_stats([0.5])
    assert one["width_factor"]["low"] is None
    assert one["width_factor"]["high"] is None
    assert one["hit68"]["low"] < P68 < one["hit68"]["high"]   # one answer rules nothing out


# ---------------------------------------------------------------- the room

def triples_of(night):
    return calibration._Night(night).triples()


def test_t_critical():
    assert t_critical(8) == pytest.approx(2.306, abs=1e-3)
    assert t_critical(1) == pytest.approx(12.706, abs=1e-3)
    assert t_critical(1e6) == pytest.approx(1.960, abs=1e-3)


def test_room_stats_shape():
    room = room_stats(triples_of(make_night()))
    assert set(room) == {"n_players", "n_questions", "n_answers", "hit68", "width_factor"}
    assert room["n_players"] == 20
    assert room["n_questions"] == 8
    for key in ("hit68", "width_factor"):
        assert set(room[key]) == {"estimate", "low", "high"}
        assert room[key]["low"] <= room[key]["estimate"] <= room[key]["high"]
    assert 0.0 <= room["hit68"]["low"] < room["hit68"]["high"] <= 1.0
    assert room["width_factor"]["low"] > 0


def test_room_estimates_are_the_plain_sample_statistics():
    triples = triples_of(make_night(seed=4))
    room = room_stats(triples)
    z = sorted(abs(t[2]) for t in triples)
    assert room["n_answers"] == len(z)
    assert room["hit68"]["estimate"] == pytest.approx(sum(v <= 1.0 for v in z) / len(z))
    assert room["width_factor"]["estimate"] == pytest.approx(sample_quantile(z, P68))


def test_room_does_not_depend_on_who_is_who_or_on_any_order():
    triples = triples_of(make_night(seed=7))
    expected = room_stats(triples)
    rng = random.Random(3)
    for _ in range(5):
        names = {p: f"anon-{rng.random()}" for p in {t[0] for t in triples}}
        numbers = {q: rng.random() for q in {t[1] for t in triples}}
        shuffled = [(names[p], numbers[q], z) for p, q, z in triples]
        rng.shuffle(shuffled)
        assert room_stats(shuffled) == expected


def test_room_interval_is_wider_than_one_that_treats_answers_as_independent():
    night = make_night(players=50, questions=10, seed=11, shock=1.0, missing=0.05)
    room = room_stats(triples_of(night))
    n, p = room["n_answers"], room["hit68"]["estimate"]
    naive_width = 2 * 1.96 * math.sqrt(p * (1 - p) / n)
    assert room["hit68"]["high"] - room["hit68"]["low"] > 1.5 * naive_width


@pytest.mark.parametrize(("players", "questions"), [(1, 1), (2, 8), (8, 2), (1, 10), (10, 1)])
def test_room_with_too_few_clusters_claims_nothing(players, questions):
    room = room_stats(triples_of(make_night(players, questions, seed=2, missing=0.0)))
    assert room["hit68"]["estimate"] is not None
    assert (room["hit68"]["low"], room["hit68"]["high"]) == (0.0, 1.0)
    assert room["width_factor"]["low"] is None
    assert room["width_factor"]["high"] is None


def test_room_without_answers():
    room = room_stats([])
    assert room["n_answers"] == 0
    assert room["hit68"] == {"estimate": None, "low": None, "high": None}
    assert room["width_factor"] == {"estimate": None, "low": None, "high": None}


def test_room_where_every_range_caught_the_answer_still_has_an_interval():
    triples = [(p, q, 0.1) for p in range(12) for q in range(6)]
    room = room_stats(triples)
    assert room["hit68"]["estimate"] == 1.0
    assert room["hit68"]["high"] == 1.0
    assert 0.5 < room["hit68"]["low"] < 1.0      # 72 hits of 72 is not proof of 100%


# ---------------------------------------------------------------- the report

def test_report_matches_the_contract():
    night = make_night()
    report = report_from_night(night)
    assert report["format"] == "bayesian-quiz-report/1"
    assert report["level"] == 0.95
    assert set(report) == {"format", "level", "room", "players"}
    assert set(report["players"]) == {p["id"] for p in night["players"]}
    for stats in report["players"].values():
        assert set(stats) == {"n_answers", "hits", "hit68", "width_factor"}
    assert report["room"]["n_answers"] == sum(s["n_answers"] for s in report["players"].values())
    assert json.loads(json.dumps(report, allow_nan=False)) == report


def test_report_has_no_nicknames():
    night = make_night()
    text = json.dumps(report_from_night(night), ensure_ascii=False)
    for player in night["players"]:
        assert player["nickname"] not in text


def test_practice_questions_are_left_out():
    night = make_night(seed=5, missing=0.0)
    without = report_from_night({**night, "questions": night["questions"][1:],
                                 "players": [{**p, "answers": p["answers"][1:]}
                                             for p in night["players"]]})
    night["questions"][0]["practice"] = True
    report = report_from_night(night)
    assert report["room"]["n_questions"] == 7
    assert report["room"] == without["room"]
    assert report["players"] == without["players"]


def test_lognormal_answers_use_the_log_scale():
    question = {"index": 0, "text": "How many?", "answer": 1000.0, "unit": "", "scale": 1.0,
                "distribution": "lognormal", "practice": False}
    night = {"questions": [question], "players": [
        {"id": "a", "answers": [{"question": 0, "mu": 500.0, "sigma": 2.1, "dist": "lognormal"}]},
        {"id": "b", "answers": [{"question": 0, "mu": 500.0, "sigma": 1.5, "dist": "lognormal"}]},
        # no dist on the answer: the question's distribution applies
        {"id": "c", "answers": [{"question": 0, "mu": 990.0, "sigma": 1.5}]},
    ]}
    players = report_from_night(night)["players"]
    assert players["a"]["hits"] == 1     # 1000 is within a factor of 2.1 of 500
    assert players["b"]["hits"] == 0
    assert players["c"]["hits"] == 1     # on the linear scale 1.5 would have missed by miles


def test_unusable_answers_are_skipped_and_empty_players_are_kept():
    night = make_night(players=6, questions=6, seed=3, missing=0.0)
    night["players"][0]["answers"][0]["sigma"] = 0          # cannot be scored
    night["players"][0]["answers"].append({"question": 99, "mu": 1, "sigma": 1})  # no such question
    night["players"][1]["answers"] = []
    report = report_from_night(night)
    assert report["players"][night["players"][0]["id"]]["n_answers"] == 5
    empty = report["players"][night["players"][1]["id"]]
    assert empty["n_answers"] == 0
    assert empty["hit68"]["estimate"] is None
    assert report["room"]["n_players"] == 5
    assert report["room"]["n_answers"] == 5 + 4 * 6


def test_report_of_an_empty_night():
    report = report_from_night({"questions": [], "players": []})
    assert report["room"]["n_answers"] == 0
    assert report["players"] == {}


def state_from_night(night):
    """A live GameState holding the same answers as a night dict."""
    game = GameManager([Question(text=q["text"], answer=q["answer"], unit=q["unit"],
                                 scale=q["scale"]) for q in night["questions"]])
    for player in night["players"]:
        participant = Participant(id=player["id"], nickname=player["nickname"])
        for a in player["answers"]:
            participant.estimates[a["question"]] = Estimate(mu=a["mu"], sigma=a["sigma"])
        game.state.participants[player["id"]] = participant
    return game.state


def test_report_from_state_equals_report_from_night():
    night = make_night(seed=9)
    assert report_from_state(state_from_night(night)) == report_from_night(night)


def test_report_from_state_equals_report_of_the_exported_night():
    nights = pytest.importorskip("bayesian_quiz.nights")
    state = state_from_night(make_night(seed=10))
    exported = nights.night_export(state, None)
    assert report_from_night(exported) == report_from_state(state)
    assert report_from_night(json.loads(json.dumps(exported))) == report_from_state(state)


def test_report_from_state_reads_distribution_and_practice_when_the_state_has_them():
    # The shape of the state classes after the pending change: dist on the estimate,
    # distribution and practice on the question.
    questions = [
        SimpleNamespace(text="warm-up", answer=10.0, unit="", scale=1.0, distribution="normal",
                        practice=True),
        SimpleNamespace(text="how many", answer=1000.0, unit="", scale=1.0,
                        distribution="lognormal", practice=False),
        SimpleNamespace(text="how long", answer=50.0, unit="", scale=1.0, distribution="normal",
                        practice=False),
    ]
    player = SimpleNamespace(id="p1", nickname="Ada", estimates={
        0: SimpleNamespace(mu=100.0, sigma=1.0, dist="normal"),       # practice: ignored
        1: SimpleNamespace(mu=500.0, sigma=2.1, dist="lognormal"),    # inside, on the log scale
        2: SimpleNamespace(mu=40.0, sigma=5.0, dist="normal"),        # z = 2
    })
    state = SimpleNamespace(questions=questions, participants={"p1": player})
    stats = report_from_state(state)["players"]["p1"]
    assert stats["n_answers"] == 2
    assert stats["hits"] == 1

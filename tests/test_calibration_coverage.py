"""Do the 95% intervals hold the truth about 95% of the time? A small, seeded simulation.

The full study (32 kinds of night, thousands of nights each, heavy tails, rare shocks, rooms
of 10 to 150) is `tools/calibration_coverage.py`. This is the smoke test that runs with the
suite: nights where every question moves the whole room, so answers are far from
independent, and players of two kinds.
"""

import math
import random

import pytest

from bayesian_quiz.calibration import P68, player_stats, room_stats, verdict

PLAYERS, QUESTIONS, NIGHTS = 24, 8, 600
MISSING = 0.1


def simulate(seed, confidences, shock):
    """One night: z = (noise + question shock) / the player's confidence factor."""
    rng = random.Random(seed)
    shocks = [rng.gauss(0.0, shock) for _ in range(QUESTIONS)]
    players = []
    for i in range(PLAYERS):
        c = confidences[i % len(confidences)]
        players.append((c, [(q, (rng.gauss(0.0, 1.0) + shocks[q]) / c)
                            for q in range(QUESTIONS) if rng.random() > MISSING]))
    return players


def true_hit(c, shock):
    """P(|z| <= 1) for a player with confidence factor c, over questions like these."""
    return math.erf(c / math.sqrt(2 * (1 + shock**2)))


def true_room(confidences, shock):
    hit = sum(true_hit(c, shock) for c in confidences) / len(confidences)

    def share_within(w):
        return sum(math.erf(w * c / math.sqrt(2 * (1 + shock**2))) for c in confidences) / len(
            confidences)

    low, high = 0.0, 100.0
    for _ in range(80):
        mid = (low + high) / 2
        low, high = (mid, high) if share_within(mid) < P68 else (low, mid)
    return hit, (low + high) / 2


def run(confidences, shock, seed0=0):
    room_hit, room_wf = true_room(confidences, shock)
    tally = {"room_hit": 0, "room_wf": 0, "naive": 0, "player_hit": 0, "player_wf": 0,
             "players": 0, "claims": 0, "room_width": 0.0}
    for night in range(NIGHTS):
        players = simulate(seed0 + night, confidences, shock)
        triples = [(i, q, z) for i, (_, answers) in enumerate(players) for q, z in answers]
        room = room_stats(triples)
        tally["room_hit"] += room["hit68"]["low"] <= room_hit <= room["hit68"]["high"]
        tally["room_wf"] += room["width_factor"]["low"] <= room_wf <= room["width_factor"]["high"]
        tally["room_width"] += room["hit68"]["high"] - room["hit68"]["low"]
        tally["claims"] += verdict(room) != "unclear"
        n, p = room["n_answers"], room["hit68"]["estimate"]
        half = 1.96 * math.sqrt(p * (1 - p) / n)
        tally["naive"] += p - half <= room_hit <= p + half
        for c, answers in players:
            stats = player_stats(z for _, z in answers)
            wf = stats["width_factor"]
            truth = math.sqrt(1 + shock**2) / c
            tally["players"] += 1
            hit = stats["hit68"]
            tally["player_hit"] += hit["low"] <= true_hit(c, shock) <= hit["high"]
            tally["player_wf"] += ((wf["low"] is None or wf["low"] <= truth)
                                   and (wf["high"] is None or truth <= wf["high"]))
    return {
        "room_hit": tally["room_hit"] / NIGHTS, "room_wf": tally["room_wf"] / NIGHTS,
        "naive": tally["naive"] / NIGHTS, "claims": tally["claims"] / NIGHTS,
        "room_width": tally["room_width"] / NIGHTS,
        "player_hit": tally["player_hit"] / tally["players"],
        "player_wf": tally["player_wf"] / tally["players"],
    }


@pytest.fixture(scope="module")
def shocked():
    """Players of two kinds, and questions that fool the whole room."""
    return run(confidences=(0.7, 1.3), shock=1.0)


@pytest.fixture(scope="module")
def calibrated():
    return run(confidences=(1.0,), shock=0.0, seed0=10_000)


def test_room_intervals_hold_the_truth_when_questions_move_the_whole_room(shocked):
    # 600 nights: a method with exactly 95% coverage lands above 93% all but 1 time in 100.
    assert shocked["room_hit"] >= 0.93
    assert shocked["room_wf"] >= 0.93


def test_treating_answers_as_independent_would_have_failed(shocked):
    assert shocked["naive"] < 0.80
    assert shocked["room_hit"] > shocked["naive"] + 0.15


def test_player_intervals_hold_the_truth(shocked, calibrated):
    for result in (shocked, calibrated):
        assert result["player_hit"] >= 0.94
        assert result["player_wf"] >= 0.94


def test_calibrated_room_is_covered_and_rarely_called_anything(calibrated):
    assert calibrated["room_hit"] >= 0.93
    assert calibrated["room_wf"] >= 0.93
    assert calibrated["claims"] <= 0.05     # "too narrow" or "too wide" said of a calibrated room


def test_room_interval_is_not_needlessly_wide_for_a_calibrated_room(calibrated):
    # About 170 answers on 8 questions: an interval that took the answers for independent
    # would be 0.14 wide; eight clusters cost about half as much again.
    assert calibrated["room_width"] < 0.25

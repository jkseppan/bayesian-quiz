"""The words and the two report partials: what they say must be what the numbers allow."""

import re
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
from test_calibration import make_night, state_from_night

import bayesian_quiz
from bayesian_quiz.calibration import (
    MIN_ANSWERS,
    P68,
    format_factor,
    format_percent,
    insights_from_night,
    personal_sentences,
    personal_view,
    personal_view_from_state,
    player_stats,
    report_from_night,
    room_sentences,
    room_view,
    room_view_from_state,
    verdict,
)

TEMPLATES = Path(bayesian_quiz.__file__).parent / "templates"
CLAIMS = ("probably too narrow", "probably wider", "Too narrow", "Wider than needed")


@pytest.fixture(scope="module")
def env():
    return Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape())


def render_room(env, night):
    return env.get_template("fragments/report_room.html").render(room_report=room_view(night))


def render_personal(env, night, player_id):
    return env.get_template("fragments/report_personal.html").render(
        personal_report=personal_view(night, player_id))


def visible_text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def z_values(hits, n, miss=3.0):
    """n answers of which `hits` fall inside the stated range."""
    return [0.3] * hits + [miss] * (n - hits)


# ---------------------------------------------------------------- words for one player

def test_narrow_is_said_only_when_both_intervals_exclude_calibration():
    stats = player_stats(z_values(1, 10))
    words = personal_sentences(stats)
    assert words["verdict"] == "narrow"
    assert stats["hit68"]["high"] < P68
    assert stats["width_factor"]["low"] > 1
    assert words["headline"] == "Your 68% ranges caught 1 of your 10 answers."
    assert "probably too narrow" in words["sentences"][0]
    assert format_factor(stats["width_factor"]["low"]) in words["sentences"][1]


def test_wide_is_said_only_when_both_intervals_exclude_calibration():
    stats = player_stats([0.1, -0.2, 0.05, 0.3, -0.1, 0.2, 0.15, -0.25, 0.1, 0.05])
    words = personal_sentences(stats)
    assert words["verdict"] == "wide"
    assert stats["hit68"]["low"] > P68
    assert stats["width_factor"]["high"] < 1
    assert "probably wider than they needed" in words["sentences"][0]


def test_a_typical_night_cannot_tell_and_says_so():
    words = personal_sentences(player_stats(z_values(5, 10)))
    assert words["verdict"] == "unclear"
    text = " ".join(words["sentences"])
    assert "cannot tell" in text
    assert not any(claim in text for claim in CLAIMS)
    assert "22% to 78%" in words["note"]


def test_nine_of_ten_is_what_a_calibrated_player_does():
    stats = player_stats([0.1, -0.2, 0.05, 0.3, -0.1, 0.2, 0.15, -0.25, 0.1, 1.2])
    assert stats["hit68"]["low"] < P68
    assert verdict(stats) == "unclear"


def test_ranges_that_were_only_just_wide_enough_get_no_factor():
    stats = player_stats([0.9, -0.95, 0.8, 0.99, -0.9, 0.85, 0.97, -0.92, 0.88, 0.96])
    words = personal_sentences(stats)
    assert words["verdict"] == "wide"       # ten of ten: the 68th percentile is below 0.99
    assert len(words["sentences"]) == 1
    assert "1.0" not in " ".join(words["sentences"])


@pytest.mark.parametrize("n", range(1, MIN_ANSWERS))
def test_too_few_answers_gets_too_little_to_go_on(n):
    for hits in (0, n):
        words = personal_sentences(player_stats(z_values(hits, n, miss=50.0)))
        assert words["verdict"] == "too_little"
        assert words["sentences"] == [
            "That is too little to say anything about how well your ranges fit."]
        assert words["note"] is None


@pytest.mark.parametrize("n", range(1, 16))
def test_wording_never_claims_more_than_the_intervals_allow(n):
    for hits in range(n + 1):
        for miss in (1.05, 3.0, 40.0):
            for inside in (0.05, 0.95):
                stats = player_stats([inside] * hits + [miss] * (n - hits))
                words = personal_sentences(stats)
                text = " ".join(words["sentences"])
                hit, width = stats["hit68"], stats["width_factor"]
                if "too narrow tonight" in text:
                    assert hit["high"] < P68
                    assert width["low"] > 1
                    assert n >= MIN_ANSWERS
                elif "wider than they needed" in text:
                    assert hit["low"] > P68
                    assert width["high"] < 1
                    assert n >= MIN_ANSWERS
                else:
                    assert words["verdict"] in ("unclear", "too_little")
                    assert not any(claim in text for claim in CLAIMS)
                assert f"{hits}" in words["headline"] or hits in (0, 1, n)


def test_personal_wording_is_about_ranges_not_about_the_person():
    for hits in (0, 3, 10):
        words = personal_sentences(player_stats(z_values(hits, 10)))
        text = (words["headline"] + " " + " ".join(words["sentences"])).lower()
        for word in ("overconfident", "underconfident", "bad", "worst", "wrong", "fail", "poor"):
            assert word not in text


# ---------------------------------------------------------------- words for the room

def test_room_words_for_an_overconfident_room():
    night = make_night(players=50, questions=10, seed=21, confidence=0.4)
    room = report_from_night(night)["room"]
    words = room_sentences(room)
    assert words["verdict"] == "narrow"
    assert room["hit68"]["high"] < P68
    assert room["width_factor"]["low"] > 1
    rate = format_percent(room["hit68"]["estimate"])
    assert words["headline"] == f"Our 68% ranges caught the answer {rate} of the time."
    assert words["sentences"][0].startswith("Too narrow")
    assert format_percent(room["hit68"]["low"]) in words["footnote"]
    assert "50 players" in words["footnote"]


def test_room_words_when_one_night_cannot_tell():
    night = make_night(players=30, questions=8, seed=22, confidence=1.0, shock=0.3)
    room = report_from_night(night)["room"]
    assert room["hit68"]["low"] <= P68 <= room["hit68"]["high"]
    words = room_sentences(room)
    assert words["verdict"] == "unclear"
    assert "cannot tell" in words["sentences"][0]
    assert not any(claim in words["sentences"][0] for claim in CLAIMS)


def test_room_words_for_a_room_too_small_to_bound_anything():
    night = make_night(players=4, questions=2, seed=23, missing=0.0)
    words = room_sentences(report_from_night(night)["room"])
    assert words["verdict"] == "too_little"
    assert re.fullmatch(r"Our 68% ranges caught \d of 8 answers\.", words["headline"])
    assert "%" not in words["headline"].replace("68%", "")
    assert words["sentences"] == [
        "Too few players or questions to say what that means for the room."]


def test_room_words_without_answers():
    words = room_sentences(report_from_night({"questions": [], "players": []})["room"])
    assert words["headline"] == "No answers to report on."


# ---------------------------------------------------------------- the room partial

def test_room_partial_shows_the_report_numbers(env):
    night = make_night(players=50, questions=10, seed=21, confidence=0.4)
    html = render_room(env, night)
    room = report_from_night(night)["room"]
    assert html.count('data-testid="room-report"') == 1
    text = visible_text(html)
    assert "How sure were we?" in text
    assert f"caught the answer {format_percent(room['hit68']['estimate'])} of the time." in text
    low, high = format_percent(room["hit68"]["low"]), format_percent(room["hit68"]["high"])
    assert f"{low} to {high}" in text
    assert f"{room['n_answers']} answers from 50 players on 10 questions" in text
    assert html.count("<svg") == 2
    assert "<script" not in html
    assert "http" not in html


def test_room_partial_names_nobody(env):
    night = make_night(players=50, questions=10, seed=21, confidence=0.4)
    html = render_room(env, night)
    for player in night["players"]:
        assert player["nickname"] not in html
        assert player["id"] not in html


def test_room_partial_does_not_show_the_answers_to_the_questions(env):
    night = make_night(players=12, questions=6, seed=24)
    for q in night["questions"]:
        q["answer"] = 987654.321 + q["index"]
        q["text"] = f"Secret question {q['index']} about zebras?"
    html = render_room(env, night)
    assert "987654" not in html
    assert "zebras" not in html


def test_room_partial_for_a_tiny_room_draws_no_charts(env):
    html = render_room(env, make_night(players=3, questions=2, seed=25, missing=0.0))
    assert 'data-testid="room-report"' in html
    assert "<svg" not in html
    assert "Too few players or questions" in html


def test_room_partial_without_answers(env):
    html = render_room(env, {"questions": [], "players": []})
    assert 'data-testid="room-report"' in html
    assert "No answers to report on." in html


def test_room_view_from_state_equals_room_view(env):
    night = make_night(seed=26)
    assert room_view_from_state(state_from_night(night)) == room_view(night)


def test_coverage_chart_levels_come_with_their_intervals():
    view = room_view(make_night(players=40, questions=10, seed=27))
    levels = view["coverage_chart"]["levels"]
    assert [round(level["nominal"], 2) for level in levels] == [0.5, 0.68, 0.8, 0.9, 0.95]
    assert levels[1]["estimate"] == view["stats"]["hit68"]["estimate"]
    assert levels[1]["low"] == view["stats"]["hit68"]["low"]
    estimates = [level["estimate"] for level in levels]
    assert estimates == sorted(estimates)
    assert sum(view["pit_chart"]["counts"]) == view["stats"]["n_answers"]
    assert sum(view["pit_chart"]["shares"]) == pytest.approx(1.0)


# ---------------------------------------------------------------- the personal partial

def test_personal_partial_shows_only_that_player(env):
    night = make_night(seed=28, missing=0.0)
    player = night["players"][3]
    html = render_personal(env, night, player["id"])
    stats = report_from_night(night)["players"][player["id"]]
    assert html.count('data-testid="personal-report"') == 1
    text = visible_text(html)
    assert "How sure were you?" in text
    assert personal_sentences(stats)["headline"] in text
    assert html.count("<circle") + html.count("<polygon") == stats["n_answers"]
    assert "<script" not in html
    for other in night["players"]:
        assert other["nickname"] not in html
        assert other["id"] not in html


def test_personal_partial_for_a_player_without_answers_is_empty(env):
    night = make_night(seed=29)
    night["players"][0]["answers"] = []
    assert personal_view(night, night["players"][0]["id"]) is None
    assert render_personal(env, night, night["players"][0]["id"]).strip() == ""
    assert personal_view(night, "no-such-player") is None


def test_personal_partial_with_few_answers_says_too_little(env):
    night = make_night(seed=30, missing=0.0)
    night["players"][0]["answers"] = night["players"][0]["answers"][:2]
    html = render_personal(env, night, night["players"][0]["id"])
    assert 'data-verdict="too_little"' in html
    assert "too little to say" in html


def test_personal_view_from_state_equals_personal_view():
    night = make_night(seed=31)
    state = state_from_night(night)
    for player in night["players"][:5]:
        assert personal_view_from_state(state, player["id"]) == personal_view(night, player["id"])
    assert personal_view_from_state(state, "no-such-player") is None


def test_personal_view_ignores_practice_questions():
    night = make_night(seed=32, missing=0.0)
    night["questions"][0]["practice"] = True
    view = personal_view(night, night["players"][0]["id"])
    assert view["stats"]["n_answers"] == len(night["questions"]) - 1
    assert len(view["strip"]["dots"]) == len(night["questions"]) - 1


# ---------------------------------------------------------------- what the deck reads

def test_insights_hold_no_player_names_or_ids():
    night = make_night(players=30, questions=10, seed=33)
    insights = insights_from_night(night)
    text = repr({k: v for k, v in insights.items() if k != "report"})
    for player in night["players"]:
        assert player["nickname"] not in text
        assert player["id"] not in text
    assert insights["report"] == report_from_night(night)


def test_insights_questions_add_up_to_the_room():
    night = make_night(players=30, questions=10, seed=34)
    insights = insights_from_night(night)
    room = insights["report"]["room"]
    assert sum(q["n_answers"] for q in insights["questions"]) == room["n_answers"]
    assert sum(q["hits"] for q in insights["questions"]) == round(
        room["hit68"]["estimate"] * room["n_answers"])
    thirds = insights["widths"]["thirds"]
    assert sum(t["n"] for t in thirds.values()) == room["n_answers"]
    assert sum(t["hits"] for t in thirds.values()) == sum(q["hits"] for q in insights["questions"])
    players = insights["players"]
    assert (players["narrow"] + players["wide"] + players["unclear"] + players["too_little"]
            == players["with_answers"])
    hardest = insights["hardest"][0]
    assert hardest["hit_rate"] == min(q["hit_rate"] for q in insights["questions"])


def test_insights_survive_a_question_answered_on_two_scales():
    night = make_night(players=12, questions=4, seed=35, missing=0.0)
    night["questions"][0]["distribution"] = "lognormal"
    for player in night["players"][:9]:
        player["answers"][0]["dist"], player["answers"][0]["sigma"] = "lognormal", 1.8
    night["players"][9]["answers"][0]["mu"] = -5.0       # a linear answer below zero
    insights = insights_from_night(night)
    first = insights["questions"][0]
    assert first["distribution"] == "lognormal"
    assert first["n_answers"] == 12
    assert first["crowd_median"] > 0

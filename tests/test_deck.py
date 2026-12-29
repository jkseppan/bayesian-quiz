# ruff: noqa: RUF001  (the Greek sigma of the closing slide is meant)
"""The talk deck: one self-contained file, numbers from the report, nobody named."""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_calibration import make_night

from bayesian_quiz.calibration import (
    combine_nights,
    format_factor,
    format_percent,
    insights_from_night,
    report_from_night,
)

DECK = Path(__file__).resolve().parent.parent / "tools" / "deck.py"


@pytest.fixture(scope="module")
def deck():
    spec = importlib.util.spec_from_file_location("deck_tool", DECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def night():
    return make_night(players=50, questions=10, seed=51, confidence=0.45, shock=0.6)


@pytest.fixture(scope="module")
def html(deck, night):
    return deck.build_deck([night])


def slides_of(html):
    return re.findall(r'<section class="slide[^"]*">(.*?)</section>', html, flags=re.S)


def text_of(fragment):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment)).strip()


def deck_data(html):
    match = re.search(r'<script type="application/json" id="deck-data">(.*?)</script>', html,
                      flags=re.S)
    return json.loads(match.group(1))


def test_script_header_declares_python_and_no_dependencies():
    source = DECK.read_text(encoding="utf-8")
    assert source.startswith("# /// script\n")
    header = source.split("# ///\n", 2)[0]
    assert '# requires-python = ">=3.14"' in header
    assert "# dependencies = []" in header


def test_command_line_writes_one_file(night, tmp_path):
    night_file = tmp_path / "night.json"
    night_file.write_text(json.dumps(night), encoding="utf-8")
    out = tmp_path / "deck.html"
    result = subprocess.run([sys.executable, str(DECK), str(night_file), "-o", str(out)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == ["deck.html", "night.json"]
    assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    assert "slides from 1 night" in result.stdout


def test_command_line_rejects_a_file_that_is_not_a_night(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"hello": 1}', encoding="utf-8")
    result = subprocess.run([sys.executable, str(DECK), str(bad), "-o", str(tmp_path / "d.html")],
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert not (tmp_path / "d.html").exists()


def test_deck_is_a_lightning_talk(html):
    assert 8 <= len(slides_of(html)) <= 12


def test_deck_makes_no_network_requests(html):
    assert not re.search(r"https?://", html)
    assert not re.search(r"<link\b|<img\b|<iframe\b|@import|url\(|\bsrc=|\bfetch\(|XMLHttpRequest",
                         html)
    assert html.count("<script") == 2          # the data and the navigation, both inline


def test_deck_has_keyboard_navigation(html):
    for key in ("ArrowRight", "ArrowLeft", "PageDown", "PageUp", "Home", "End"):
        assert key in html
    assert "addEventListener('keydown'" in html


def test_deck_names_no_player(html, night):
    for player in night["players"]:
        assert player["nickname"] not in html
        assert player["id"] not in html
    assert "players" in deck_data(html)        # only counts of players, never one of them
    assert all(isinstance(v, int | list) for v in deck_data(html)["players"].values())


def test_deck_covers_what_the_talk_must_cover(html):
    kickers = [text_of(k) for k in re.findall(r'<p class="kicker">(.*?)</p>', html, flags=re.S)]
    for wanted in ("The game", "How calibrated was the room?", "Question by question",
                   "Wisdom of the crowd", "What people did with their uncertainty",
                   "Honesty slide"):
        assert wanted in kickers
    assert "cannot tell us" in text_of(html)


def test_headline_numbers_are_the_report_numbers(html, night):
    room = report_from_night(night)["room"]
    assert deck_data(html)["room"] == room
    text = text_of(html)
    assert f"caught the answer {format_percent(room['hit68']['estimate'])} of the time" in text
    assert (f"95% interval {format_percent(room['hit68']['low'])} to "
            f"{format_percent(room['hit68']['high'])}") in text
    assert f"had to be {format_factor(room['width_factor']['estimate'])} as wide" in text
    assert (f"95% interval: {format_factor(room['width_factor']['low'])} to "
            f"{format_factor(room['width_factor']['high'])}") in text
    assert (f"{room['n_answers']} answers from {room['n_players']} players on "
            f"{room['n_questions']} questions") in text


def test_every_percentage_on_a_slide_comes_from_the_data(html, night):
    insights = insights_from_night(night)
    room = insights["report"]["room"]
    allowed = {"68%", "95%", "20%", "0%", "25%", "50%", "75%", "100%"}   # definitions and axes
    allowed |= {format_percent(room["hit68"][k]) for k in ("estimate", "low", "high")}
    allowed |= {format_percent(q["hit_rate"]) for q in insights["questions"]}
    allowed |= {format_percent(t["rate"]) for t in insights["widths"]["thirds"].values()}
    allowed |= {format_percent(insights["crowd"][k]) for k in ("closer_than", "best_individual")}
    allowed |= {format_percent(insights["naive_hit68"][k]) for k in ("low", "high")}
    from bayesian_quiz.calibration import room_view
    view = room_view(night)
    for level in view["coverage_chart"]["levels"]:
        allowed |= {format_percent(level[k]) for k in ("nominal", "estimate", "low", "high")}
    pit = view["pit_chart"]
    allowed |= {format_percent(pit["tails"])} | {format_percent(s) for s in pit["shares"]}
    allowed |= {tick["label"] for tick in pit["ticks"]}
    on_slides = set(re.findall(r"\d+%", " ".join(text_of(s) for s in slides_of(html))))
    assert on_slides <= allowed, on_slides - allowed


def test_hardest_question_is_the_one_with_the_lowest_hit_rate(html, night):
    insights = insights_from_night(night)
    hardest = min(insights["questions"], key=lambda q: q["hit_rate"])
    slide = next(s for s in slides_of(html) if "Question by question" in s)
    first_row = re.search(r'<span class="bar-label">(.*?)</span>', slide, flags=re.S).group(1)
    assert text_of(first_row) == hardest["text"]
    assert f"{hardest['hits']} of {hardest['n_answers']}" in text_of(slide)


def test_overconfident_room_is_told_to_widen_and_an_unclear_one_is_not(deck, html):
    assert "Widen your σ." in html
    unclear = deck.build_deck([make_night(players=30, questions=8, seed=52, confidence=1.0,
                                          shock=0.3)])
    assert "Widen your σ." not in unclear
    assert "cannot tell whether that is too narrow or too wide" in text_of(unclear)
    assert 8 <= len(slides_of(unclear)) <= 12


def test_several_nights_are_pooled(deck, night):
    other = make_night(players=20, questions=6, seed=53)
    other["night_id"] = "20270216T180000-ffeedd"
    html = deck.build_deck([night, other])
    assert 8 <= len(slides_of(html)) <= 12
    pooled = report_from_night(combine_nights([night, other]))["room"]
    assert deck_data(html)["room"] == pooled
    assert pooled["n_players"] == 70
    assert pooled["n_questions"] == 16
    text = text_of(html)
    assert "19 January 2027" in text
    assert "16 February 2027" in text
    assert "2 nights" in text
    for player in other["players"]:
        assert player["nickname"] not in html


def test_a_tiny_night_still_makes_a_deck_and_claims_nothing(deck):
    html = deck.build_deck([make_night(players=4, questions=3, seed=54, missing=0.0)])
    assert 8 <= len(slides_of(html)) <= 12
    text = text_of(html)
    assert "Too few players or questions" in text
    assert "Widen your σ." not in text
    assert "95% interval 0% to 100%" not in text


def test_deck_from_an_anonymised_night_is_the_same_talk(deck, night):
    from bayesian_quiz.dataset import anonymise
    anonymous = anonymise(night, seed=1)
    assert deck_data(deck.build_deck([anonymous]))["room"] == report_from_night(night)["room"]


def test_question_text_is_escaped(deck):
    night = make_night(players=12, questions=5, seed=55)
    night["questions"][0]["text"] = 'How many <script>alert("x")</script> tags?'
    html = deck.build_deck([night])
    assert "<script>alert" not in html
    assert html.count("<script") == 2

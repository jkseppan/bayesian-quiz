"""Recorded nights over HTTP and on the command line."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from bayesian_quiz import night_cli, nights
from bayesian_quiz.app import app
from bayesian_quiz.nights import RecordedGameManager
from bayesian_quiz.state import GameManager, GamePhase, Question, games

_AUTH = ("quizmaster", "test-password")
SLUG = "httpnight"
QUIZ = """\
Question: How old is Python?
Answer: 35
Unit: years
Scale: 10

Intro: Some context before the timer.
Question: How many contributors?
Answer: 3100
Unit: people
Scale: 1000
"""


@pytest.fixture(autouse=True)
def _quiz(monkeypatch):
    monkeypatch.setenv("QUIZ_HTTPNIGHT", QUIZ)
    games.pop(SLUG, None)
    yield
    games.pop(SLUG, None)


def restart() -> None:
    """Forget the game, as a killed process does: the next request reads the journal."""
    game = games.pop(SLUG)
    game._journal.close()


def player(nickname: str) -> TestClient:
    client = TestClient(app)
    assert client.post(f"/api/register?{SLUG}", data={"nickname": nickname}).status_code == 200
    return client


def advance(host: TestClient, times: int = 1) -> str:
    for _ in range(times):
        phase = host.post(f"/api/advance?{SLUG}", auth=_AUTH).json()["phase"]
    return phase


# ----------------------------------------------------------------- /api/night


def test_night_needs_the_quizmaster():
    client = TestClient(app)
    assert client.get(f"/api/night?{SLUG}").status_code == 401
    assert client.get(f"/api/night?{SLUG}", auth=("quizmaster", "wrong")).status_code == 401
    assert client.post(f"/api/show-report?{SLUG}", data={"show": "1"}).status_code == 401


def test_night_is_the_live_game():
    host = TestClient(app)
    ada, bob = player("Ada"), player("Bob")
    host.post(f"/api/start-quiz?{SLUG}", auth=_AUTH)
    assert ada.post(f"/api/estimate?{SLUG}", data={"mu": "33", "sigma": "2"}).status_code == 200
    assert bob.post(f"/api/estimate?{SLUG}", data={"mu": "x", "sigma": "2"}).status_code >= 400

    night = host.get(f"/api/night?{SLUG}", auth=_AUTH).json()
    assert night["format"] == "bayesian-quiz-night/1"
    assert (night["slug"], night["phase"], night["current_question_index"]) == (
        SLUG, "question_active", 0)
    assert 29 < night["seconds_remaining"] <= 30
    assert [p["nickname"] for p in night["players"]] == ["Ada", "Bob"]
    assert night["players"][0]["id"] == ada.cookies["participant_id"]
    assert [(a["question"], a["mu"], a["sigma"], a["points"])
            for a in night["players"][0]["answers"]] == [(0, 33.0, 2.0, None)]
    assert night["players"][1]["answers"] == []  # a refused estimate is not an answer
    assert night["questions"][1]["answer"] == 3100.0

    advance(host, 2)
    night = host.get(f"/api/night?{SLUG}", auth=_AUTH).json()
    assert night["seconds_remaining"] is None
    assert night["players"][0]["answers"][0]["points"] == night["players"][0]["total_score"] > 0


def test_night_of_a_game_that_is_not_recorded():
    games[SLUG] = GameManager([Question(text="Q", answer=1.0)], slug=SLUG)
    client = TestClient(app)
    night = client.get(f"/api/night?{SLUG}", auth=_AUTH).json()
    assert (night["night_id"], night["phase"], night["players"]) == (None, "lobby", [])
    assert client.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH).json() == {
        "phase": "lobby", "show_report": False}


# ---------------------------------------------------------- /api/show-report


def test_show_report_only_works_at_the_end():
    host = TestClient(app)
    player("Ada")
    shown = host.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH).json()
    assert shown == {"phase": "lobby", "show_report": False}

    host.post(f"/api/start-quiz?{SLUG}", auth=_AUTH)
    while advance(host) != "end":
        pass
    shown = host.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH).json()
    assert shown == {"phase": "end", "show_report": True}
    assert host.get(f"/api/night?{SLUG}", auth=_AUTH).json()["show_report"] is True

    restart()
    assert host.get(f"/api/night?{SLUG}", auth=_AUTH).json()["show_report"] is True
    shown = host.post(f"/api/show-report?{SLUG}", data={"show": "0"}, auth=_AUTH).json()
    assert shown == {"phase": "end", "show_report": False}
    restart()
    assert host.get(f"/api/night?{SLUG}", auth=_AUTH).json()["show_report"] is False


# ------------------------------------------------- the screens after a restore

_VOLATILE = re.compile(r'data-(deadline|server-now|screen)="[^"]*"')


def screens(host: TestClient, phones: list[TestClient]) -> dict[str, str]:
    """Every view as a fresh page load would get it, minus the countdown's clock."""
    pages = {
        "projector": host.get(f"/projector?{SLUG}"),
        "projector fragment": host.get(f"/fragments/projector?{SLUG}"),
        "quizmaster": host.get(f"/control?{SLUG}", auth=_AUTH),
        "quizmaster fragment": host.get(f"/fragments/quizmaster?{SLUG}", auth=_AUTH),
    }
    for i, phone in enumerate(phones):
        pages[f"phone {i}"] = phone.get(f"/play?{SLUG}")
        pages[f"phone {i} fragment"] = phone.get(f"/fragments/participant?{SLUG}")
    assert {r.status_code for r in pages.values()} == {200}
    return {name: _VOLATILE.sub("", r.text) for name, r in pages.items()}


def test_every_screen_is_the_same_after_a_restart_at_every_phase():
    host = TestClient(app)
    phones = [player("Ada"), player("Bob"), TestClient(app)]  # the last one never joined
    seen = []

    def check():
        seen.append(games[SLUG].state.phase)
        before = screens(host, phones)
        restart()
        after = screens(host, phones)
        assert isinstance(games[SLUG], RecordedGameManager)
        for name in before:
            assert after[name] == before[name], f"{name} differs in {seen[-1]}"

    check()  # lobby
    advance(host)
    check()  # intro
    host.post(f"/api/start-quiz?{SLUG}", auth=_AUTH)
    check()  # question 1 is open, nobody answered
    phones[0].post(f"/api/estimate?{SLUG}", data={"mu": "33", "sigma": "2"})
    phones[1].post(f"/api/estimate?{SLUG}", data={"mu": "50", "sigma": "4"})
    phones[0].post(f"/api/estimate?{SLUG}", data={"mu": "34", "sigma": "3"})
    check()
    for _ in range(40):
        if advance(host) == "end":
            break
        if games[SLUG].state.phase == GamePhase.QUESTION_ACTIVE:
            phones[1].post(f"/api/estimate?{SLUG}", data={"mu": "3000", "sigma": "500"})
        check()
    check()  # end
    assert set(seen) == set(GamePhase)


# ------------------------------------------------------------------------ CLI


@pytest.fixture
def played_night() -> RecordedGameManager:
    host = TestClient(app)
    ada, bob = player("Ada"), player("Bob")
    host.post(f"/api/start-quiz?{SLUG}", auth=_AUTH)
    ada.post(f"/api/estimate?{SLUG}", data={"mu": "33", "sigma": "2"})
    bob.post(f"/api/estimate?{SLUG}", data={"mu": "50", "sigma": "4"})
    advance(host, 2)
    return games[SLUG]


def test_cli_list(played_night, capsys):
    assert night_cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert played_night.night_id in out
    assert "reveal_answer q1/2" in out
    assert out.splitlines()[1].split()[0] == SLUG
    assert "open" in out.splitlines()[1]

    assert night_cli.main(["list", "no-such-quiz"]) == 0
    assert "No recorded nights" in capsys.readouterr().out


def test_cli_export_matches_the_live_night(played_night, capsys, tmp_path):
    live = TestClient(app).get(f"/api/night?{SLUG}", auth=_AUTH).json()

    assert night_cli.main(["export", str(played_night.journal_path)]) == 0
    assert json.loads(capsys.readouterr().out) == live

    target = tmp_path / "night.json"
    assert night_cli.main(["export", SLUG, "-o", str(target)]) == 0  # by quiz code: the latest
    assert json.loads(target.read_text()) == live
    assert capsys.readouterr().out == ""

    # A night file is a night too: it is read as it is.
    assert night_cli.load_night(str(target)) == live
    assert night_cli.load_night(f"{SLUG}/{played_night.night_id}") == live
    with pytest.raises(SystemExit, match="No recorded night"):
        night_cli.main(["export", "no-such-quiz"])


def test_cli_replay_is_a_readable_timeline(played_night, capsys):
    assert night_cli.main(["replay", SLUG]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert re.fullmatch(r"\d\d:\d\d:\d\d  night .*2 questions", lines[0])
    text = "\n".join(lines)
    assert "join      Ada (1 players)" in text
    assert "phase     question_active, question 1: How old is Python?" in text
    assert "estimate  Bob: 50 \u00b1 4" in text
    assert "phase     show_distribution, question 1: 2 of 2 answered" in text
    assert "points for question 1 (answer 35 years): Ada " in text
    assert "tick" not in text


def test_cli_replay_shows_restarts(played_night, capsys):
    restart()
    TestClient(app).get(f"/api/night?{SLUG}", auth=_AUTH)
    assert night_cli.main(["replay", str(nights.list_journals(SLUG)[-1])]) == 0
    assert "restore   server restarted in reveal_answer, question 1" in capsys.readouterr().out

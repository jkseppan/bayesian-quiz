"""A quiz uploaded again under the same code takes effect when the quizmaster resets."""

import pytest
from fastapi.testclient import TestClient

from bayesian_quiz.app import app
from bayesian_quiz.state import games

_AUTH = ("quizmaster", "test-password")
FIRST = "Question: First version?\nAnswer: 1\nUnit: things\nScale: 1\n"
SECOND = FIRST + "\nQuestion: Added later?\nAnswer: 2\nUnit: things\nScale: 1\n"
BROKEN = "Question: Broken?\nAnswer: many\n"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("QUIZ_RELOADME", FIRST)
    games.pop("reloadme", None)
    yield TestClient(app)
    games.pop("reloadme", None)


def test_reset_picks_up_the_new_file(client, monkeypatch):
    assert client.get("/control?reloadme", auth=_AUTH).status_code == 200
    assert len(games["reloadme"].state.questions) == 1

    monkeypatch.setenv("QUIZ_RELOADME", SECOND)
    assert client.get("/control?reloadme", auth=_AUTH).status_code == 200
    assert len(games["reloadme"].state.questions) == 1  # a running game is never swapped

    assert client.post("/api/reset?reloadme", auth=_AUTH).json() == {"status": "reset"}
    assert [q.text for q in games["reloadme"].state.questions] == [
        "First version?",
        "Added later?",
    ]


def test_reset_keeps_the_loaded_questions_when_the_new_file_is_broken(client, monkeypatch):
    client.get("/control?reloadme", auth=_AUTH)
    monkeypatch.setenv("QUIZ_RELOADME", BROKEN)
    assert client.post("/api/reset?reloadme", auth=_AUTH).status_code == 200
    assert [q.text for q in games["reloadme"].state.questions] == ["First version?"]

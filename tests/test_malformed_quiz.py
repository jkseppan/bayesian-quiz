"""A quiz file that cannot be parsed must not take the app down or leak its contents."""

import pytest
from fastapi.testclient import TestClient

from bayesian_quiz.app import app
from bayesian_quiz.state import games

_AUTH = ("quizmaster", "test-password")
BROKEN = "Question: What is the secret?\nAnswer: forty-two\n"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("QUIZ_BROKEN", BROKEN)
    games.pop("broken", None)
    yield TestClient(app)
    games.pop("broken", None)


@pytest.mark.parametrize("url", ["/play?broken", "/projector?broken", "/events?broken"])
def test_players_get_a_plain_503_without_file_contents(client, url):
    response = client.get(url)
    assert response.status_code == 503
    assert "check-quiz" in response.text
    assert "secret" not in response.text
    assert "forty-two" not in response.text


def test_quizmaster_sees_the_parse_error(client):
    response = client.get("/control?broken", auth=_AUTH)
    assert response.status_code == 200
    assert "Bad number for Answer" in response.text
    assert "check-quiz broken" in response.text

"""What the projector, phone and host fragments say about estimates in both modes."""

import re

import pytest
from fastapi.testclient import TestClient

from bayesian_quiz.app import app
from bayesian_quiz.state import LOGNORMAL, GameManager, GamePhase, Question, games

SLUG = "charts-test"
AUTH = ("quizmaster", "test-password")
NOTE = "Practice round: no points on the board"


@pytest.fixture
def client():
    yield TestClient(app)
    games.pop(SLUG, None)


async def play(client, question, mu, sigma, until):
    """One player answers one question; returns (game, projector, phone, host) fragments."""
    gm = games[SLUG] = GameManager([question, Question(text="Next", answer=1.0)])
    player = await gm.add_participant("p1", "Alice")
    await gm.start_quiz()
    await gm.submit_estimate(player.id, mu, sigma)
    while gm.state.phase != until:
        await gm.advance_phase()
    client.cookies.set("participant_id", player.id)
    pages = [client.get(f"/fragments/{name}?{SLUG}", auth=AUTH)
             for name in ("projector", "participant", "quizmaster")]
    assert [p.status_code for p in pages] == [200, 200, 200]
    return gm, *(p.text for p in pages)


def normal(**kw):
    return Question(text="Q", answer=36.5, unit="years", **kw)


def lognormal(**kw):
    return Question(text="Q", answer=8.2e9, unit="people", scale=3e9, distribution=LOGNORMAL, **kw)


def by_testid(html, name):
    m = re.search(rf'data-testid="{name}"[^>]*>\s*(.*?)\s*</p>', html, re.S)
    return m and m.group(1)


@pytest.mark.anyio
@pytest.mark.parametrize("phase", [GamePhase.SHOW_DISTRIBUTION, GamePhase.REVEAL_ANSWER])
async def test_charts_know_the_distribution(client, phase):
    _, projector, phone, _ = await play(client, lognormal(), 5e9, 3.0, phase)
    data = '{"mu":5000000000.0,"sigma":3.0,"dist":"lognormal"}'
    assert f"estimates = [{data}]" in projector
    assert f"estimates = [{data}]" in phone
    assert f"own = {data}" in phone
    _, projector, _, _ = await play(client, normal(), 30.0, 5.0, phase)
    assert '{"mu":30.0,"sigma":5.0,"dist":"normal"}' in projector


@pytest.mark.anyio
async def test_answer_stays_off_every_public_page_until_the_reveal(client):
    _, projector, phone, _ = await play(
        client, lognormal(), 5e9, 3, GamePhase.SHOW_DISTRIBUTION)
    assert "8200000000" not in projector + phone


@pytest.mark.anyio
@pytest.mark.parametrize(("question", "mu", "sigma", "text"), [
    (normal(), 30, 5, "30 \u00b1 5"),
    (lognormal(), 5e9, 3, "5B \u00d7\u00f7 3"),
])
async def test_own_result_on_the_phone(client, question, mu, sigma, text):
    gm, _, phone, _ = await play(client, question, mu, sigma, GamePhase.REVEAL_ANSWER)
    assert by_testid(phone, "own-estimate") == text
    points = gm.state.participants["p1"].scores[0]
    assert by_testid(phone, "own-points") == f"{points:.1f} pts"
    assert "practice" not in phone


@pytest.mark.anyio
async def test_score_tables(client):
    _, projector, phone, host = await play(
        client, lognormal(), 5e9, 3, GamePhase.QUESTION_SCORES)
    assert "Guess</th>" in projector
    assert "&times;&divide;</th>" in projector
    assert "&sigma;</th>" not in projector
    assert ">5B</td>" in projector
    assert ">3</td>" in projector
    assert "5B \u00d7\u00f7 3" in phone
    assert "5B \u00d7\u00f7 3" in host
    _, projector, phone, _ = await play(client, normal(), 30, 5, GamePhase.QUESTION_SCORES)
    assert "&sigma;</th>" in projector
    assert ">30.0</td>" in projector
    assert "30 \u00b1 5" in phone


@pytest.mark.anyio
@pytest.mark.parametrize(("mu", "sigma", "best"), [
    (36.5, 8, "Half as wide"),
    (30, 8, "Your answer"),
    (0, 8, "Twice as wide"),
])
async def test_practice_panel_marks_the_best_width(client, mu, sigma, best):
    _, _, phone, _ = await play(
        client, normal(practice=True), mu, sigma, GamePhase.REVEAL_ANSWER)
    panel = phone.split('data-testid="practice-panel"')[1]
    assert [r for r in ("Half as wide", "Your answer", "Twice as wide") if r in panel] == [
        "Half as wide", "Your answer", "Twice as wide"]
    assert re.findall(r"([A-Z][a-z ]+) <span[^>]*>best</span>", panel) == [best]
    assert "narrower" in panel


@pytest.mark.anyio
async def test_practice_labels(client):
    practice = lognormal(practice=True)
    for phase in (GamePhase.REVEAL_ANSWER, GamePhase.QUESTION_SCORES):
        gm, projector, phone, host = await play(client, practice, 5e9, 3, phase)
        assert NOTE in projector
        assert NOTE in phone
        assert "Practice</p>" in host
    assert "Practice Scores" in projector
    assert "Practice Scores" in phone
    assert "Next Question" in host

    await gm.advance_phase()
    projector = client.get(f"/fragments/projector?{SLUG}").text
    assert "Question 1 of 1" in projector
    host = client.get(f"/fragments/quizmaster?{SLUG}", auth=AUTH).text
    assert "1 / 1</p>" in host

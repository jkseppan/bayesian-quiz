"""Practice questions: scored and shown, but never counted in the standings."""

import asyncio

import pytest
from conftest import advance_to
from fastapi.testclient import TestClient

from bayesian_quiz.app import _serialize_state, app
from bayesian_quiz.state import GameManager, GamePhase, Question, games

PRACTICE = Question(text="P", answer=100.0, scale=50.0, practice=True)


async def _answer(gm: GameManager, mu: float = 110.0, sigma: float = 10.0) -> None:
    await advance_to(gm, GamePhase.QUESTION_ACTIVE)
    await gm.submit_estimate("p1", mu, sigma)


@pytest.mark.anyio
async def test_points_show_but_do_not_count():
    gm = GameManager([PRACTICE, Question(text="Q", answer=200.0, scale=100.0)])
    alice = await gm.add_participant("p1", "Alice")
    await _answer(gm)
    await advance_to(gm, GamePhase.QUESTION_SCORES)
    assert alice.scores[0] > 0
    assert gm.state.get_question_results()[0]["points"] == alice.scores[0]
    assert alice.total_score == 0

    await gm.advance_phase()
    await _answer(gm, mu=210.0)
    await advance_to(gm, GamePhase.LEADERBOARD)
    assert gm.state.phase == GamePhase.LEADERBOARD
    assert alice.total_score == alice.scores[1] > 0


@pytest.mark.anyio
async def test_practice_between_real_questions_keeps_the_standings():
    gm = GameManager([Question(text="Q", answer=100.0), PRACTICE])
    alice = await gm.add_participant("p1", "Alice")
    await _answer(gm)
    await advance_to(gm, GamePhase.LEADERBOARD)
    before = alice.total_score
    await gm.advance_phase()
    await _answer(gm)
    await advance_to(gm, GamePhase.QUESTION_SCORES)
    assert set(alice.scores) == {0, 1}
    assert alice.total_score == before > 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("following", "phase", "index"),
    [
        ([Question(text="Q", answer=1.0)], GamePhase.QUESTION_ACTIVE, 1),
        ([Question(text="Q", answer=1.0, intro="Context")], GamePhase.QUESTION_INTRO, 1),
        ([], GamePhase.END, 0),
    ],
)
async def test_skips_the_leaderboard(following, phase, index):
    gm = GameManager([PRACTICE, *following])
    await advance_to(gm, GamePhase.QUESTION_SCORES)
    await gm.advance_phase()
    assert gm.state.phase == phase
    assert gm.state.current_question_index == index
    assert (gm.state.question_deadline is not None) == (phase == GamePhase.QUESTION_ACTIVE)


def test_advance_endpoint_starts_the_timer_and_ignores_a_double_click():
    games.clear()
    gm = games["q"] = GameManager([PRACTICE, Question(text="Q", answer=1.0)])
    try:
        asyncio.run(advance_to(gm, GamePhase.QUESTION_SCORES))
        with TestClient(app) as client:
            for _ in range(2):
                resp = client.post(
                    "/api/advance?q",
                    data={"from_phase": "question_scores"},
                    auth=("quizmaster", "test-password"),
                )
                assert resp.json()["phase"] == "question_active"
            assert gm.state.current_question_index == 1
            assert gm._auto_advance_task is not None
    finally:
        games.clear()


@pytest.mark.anyio
async def test_sse_payload_marks_practice():
    gm = GameManager([PRACTICE])
    await advance_to(gm, GamePhase.QUESTION_ACTIVE)
    payload = _serialize_state(gm)["question"]
    assert payload["practice"] is True
    assert payload["label"] == "Practice"
    assert payload["distribution"] == "normal"


class TestSigmaWhatIf:
    @pytest.mark.anyio
    async def test_normal_scales_sigma(self):
        gm = GameManager([PRACTICE])
        alice = await gm.add_participant("p1", "Alice")
        await _answer(gm, mu=130.0, sigma=20.0)
        for phase in (GamePhase.QUESTION_ACTIVE, GamePhase.SHOW_DISTRIBUTION):
            await advance_to(gm, phase)
            assert gm.state.sigma_what_if("p1") == []  # would give the answer away
        await advance_to(gm, GamePhase.REVEAL_ANSWER)
        rows = gm.state.sigma_what_if("p1")
        assert [r["label"] for r in rows] == ["Half as wide", "Your answer", "Twice as wide"]
        assert [r["sigma"] for r in rows] == [10.0, 20.0, 40.0]
        assert rows[1]["points"] == alice.scores[0]
        # 30 off: ±10 was overconfident
        assert rows[0]["points"] < rows[1]["points"]
        await gm.advance_phase()
        assert gm.state.sigma_what_if("p1") == rows

    @pytest.mark.anyio
    async def test_lognormal_scales_the_logarithm_of_the_factor(self):
        gm = GameManager([Question(text="P", answer=100.0, distribution="lognormal")])
        alice = await gm.add_participant("p1", "Alice")
        await _answer(gm, mu=50.0, sigma=4.0)
        await advance_to(gm, GamePhase.REVEAL_ANSWER)
        rows = gm.state.sigma_what_if("p1")
        assert [r["sigma"] for r in rows] == pytest.approx([2.0, 4.0, 16.0])
        assert rows[1]["points"] == alice.scores[0]

    @pytest.mark.anyio
    async def test_empty_without_an_estimate(self):
        gm = GameManager([PRACTICE])
        await gm.add_participant("p1", "Alice")
        await advance_to(gm, GamePhase.REVEAL_ANSWER)
        assert gm.state.sigma_what_if("p1") == []
        assert gm.state.sigma_what_if("nobody") == []

    @pytest.mark.anyio
    async def test_a_factor_too_close_to_one_to_halve_is_empty_not_an_error(self):
        gm = GameManager([Question(text="P", answer=100.0, distribution="lognormal")])
        await gm.add_participant("p1", "Alice")
        await _answer(gm, mu=50.0, sigma=1.0000000000000002)
        await advance_to(gm, GamePhase.REVEAL_ANSWER)
        assert gm.state.sigma_what_if("p1") == []


@pytest.mark.anyio
@pytest.mark.parametrize("counted", [False, True], ids=["practice-only", "one-counts"])
async def test_nobody_wins_a_quiz_of_practice_questions(counted):
    questions = [PRACTICE, Question(text="Q", answer=100.0)] if counted else [PRACTICE]
    gm = games["q"] = GameManager(questions)
    try:
        await gm.add_participant("p1", "Alice")
        while gm.state.phase != GamePhase.END:
            await gm.advance_phase()
        client = TestClient(app, cookies={"participant_id": "p1"})
        for page in ("participant", "projector", "quizmaster"):
            html = client.get(f"/fragments/{page}?q", auth=("quizmaster", "test-password")).text
            assert "Game Over" in html
            assert ("\U0001f947" in html) == counted, page
            assert ('data-testid="practice-only"' in html) != counted, page
            if not counted:
                assert "place" not in html
                assert "0.0" not in html
                assert "Final Standings" not in html
                assert "&#127881;" not in html
    finally:
        games.clear()

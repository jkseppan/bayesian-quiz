"""Lognormal questions through the game, the estimate endpoint and the text filters."""

import asyncio
import math
from dataclasses import replace

import pytest
from conftest import advance_to
from fastapi.testclient import TestClient

from bayesian_quiz.app import _fmt_estimate, _fmt_input, _parse_number, _serialize_state, app
from bayesian_quiz.scoring import points_estimate
from bayesian_quiz.state import Estimate, GameManager, GamePhase, Question, games

QUESTION = Question(text="Q", answer=2300.0, scale=5.0, distribution="lognormal")


class TestGame:
    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("mu", "factor", "message"),
        [
            (0.0, 3.0, "Best guess must be greater than zero"),
            (-5.0, 3.0, "Best guess must be greater than zero"),
            (math.nan, 3.0, "Best guess must be a real number"),
            (math.inf, 3.0, "Best guess must be a real number"),
            (1e308, 1000.0, "Best guess must be a smaller number"),
            (1e-323, 1000.0, "Best guess must be a larger number"),
            (5.0, 1.0, "Factor must be greater than 1"),
            (5.0, 0.5, "Factor must be greater than 1"),
            (5.0, -3.0, "Factor must be greater than 1"),
            (5.0, math.nan, "Factor must be a real number"),
            (5.0, math.inf, "Factor must be a real number"),
            (5.0, 1_000_001.0, "Factor must be at most 1 million"),
        ],
    )
    async def test_rejects(self, mu, factor, message):
        gm = GameManager([QUESTION])
        await gm.add_participant("p1", "Alice")
        await advance_to(gm, GamePhase.QUESTION_ACTIVE)
        with pytest.raises(ValueError, match=message):
            await gm.submit_estimate("p1", mu, factor)
        assert gm.state.participants["p1"].estimates == {}

    @pytest.mark.anyio
    @pytest.mark.parametrize(("mu", "factor"), [(5000.0, 3.0), (0.001, 1.0001), (1e9, 1e6)])
    async def test_scores_on_reveal(self, mu, factor):
        gm = GameManager([QUESTION])
        await gm.add_participant("p1", "Alice")
        await advance_to(gm, GamePhase.QUESTION_ACTIVE)
        await gm.submit_estimate("p1", mu, factor)
        await advance_to(gm, GamePhase.REVEAL_ANSWER)
        expected = points_estimate("lognormal", mu, factor, 2300.0, 5.0)
        assert gm.state.participants["p1"].scores[0] == expected
        [row] = gm.state.get_question_results()
        assert (row["mu"], row["sigma"], row["dist"]) == (mu, factor, "lognormal")
        assert row["points"] == expected

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("mu", "factor"), [(1e300, 1e6), (1e-300, 1e6), (1e300, 1.0000000000000002)]
    )
    async def test_absurd_guess_does_not_stop_the_reveal(self, mu, factor):
        gm = GameManager([QUESTION])
        await gm.add_participant("p1", "Alice")
        await advance_to(gm, GamePhase.QUESTION_ACTIVE)
        await gm.submit_estimate("p1", mu, factor)
        await advance_to(gm, GamePhase.QUESTION_SCORES)
        assert gm.state.participants["p1"].scores[0] == pytest.approx(0, abs=1e-100)

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("mu", "factor"), [(0.0, 3.0), (math.inf, 3.0), (math.nan, 3.0), (5.0, 1.0)]
    )
    async def test_unscorable_stored_estimate_gets_zero_and_the_room_plays_on(self, mu, factor):
        gm = GameManager([replace(QUESTION, practice=True)])
        for pid, nickname in (("p1", "Alice"), ("p2", "Bob")):
            await gm.add_participant(pid, nickname)
        await advance_to(gm, GamePhase.QUESTION_ACTIVE)
        await gm.submit_estimate("p2", 2000.0, 3.0)
        gm.state.participants["p1"].estimates[0] = Estimate(mu, factor, "lognormal")
        await advance_to(gm, GamePhase.QUESTION_SCORES)
        assert gm.state.participants["p1"].scores[0] == 0
        assert gm.state.sigma_what_if("p1") == []
        rows = gm.state.get_question_results()
        assert [(r["nickname"], r["points"] > 0) for r in rows] == [("Bob", True), ("Alice", False)]

    @pytest.mark.anyio
    async def test_sse_payload_names_the_mode_only_while_the_question_is_visible(self):
        gm = GameManager([QUESTION])
        await advance_to(gm, GamePhase.INTRO)
        assert _serialize_state(gm)["question"] is None
        await advance_to(gm, GamePhase.QUESTION_ACTIVE)
        payload = _serialize_state(gm)["question"]
        assert payload["distribution"] == "lognormal"
        assert payload["practice"] is False
        assert payload["label"] == "Question 1"


class TestParseNumber:
    @pytest.mark.parametrize(
        ("text", "value"),
        [
            ("42", 42.0),
            ("  42 \n", 42.0),
            ("2.5", 2.5),
            ("2,5", 2.5),
            ("1,234", 1.234),
            (",5", 0.5),
            (".5", 0.5),
            ("5.", 5.0),
            ("+3", 3.0),
            ("-3", -3.0),
            ("\u22123,5", -3.5),
            ("1 234 567", 1234567.0),
            ("1\u00a0234", 1234.0),  # no-break space
            ("1\u202f234,5", 1234.5),  # narrow no-break space
            ("1\u2009234", 1234.0),  # thin space
            ("1e6", 1e6),
            ("1.5E-3", 0.0015),
        ],
    )
    def test_accepts(self, text, value):
        assert _parse_number(text, "Estimate") == value

    @pytest.mark.parametrize(
        "text",
        ["", "   ", "abc", "nan", "inf", "-inf", "Infinity", "1e999", "1,234.5", "1,234,567",
         "1.2.3", "--3", "-", ".", ",", "5k", "1_000", "0x10", "3 apples", "\u0663"],
    )
    def test_rejects(self, text):
        with pytest.raises(ValueError, match=r"^Estimate must be a number$"):
            _parse_number(text, "Estimate")


class TestEndpoint:
    @pytest.fixture(autouse=True)
    def _registry(self):
        games.clear()
        yield
        games.clear()

    def _client(self, question: Question) -> tuple[TestClient, GameManager]:
        game = games["q"] = GameManager([question])
        client = TestClient(app)
        assert client.post("/api/register?q", data={"nickname": "Alice"}).status_code == 200
        asyncio.run(advance_to(game, GamePhase.QUESTION_ACTIVE))
        return client, game

    def _saved(self, game: GameManager) -> dict[int, Estimate]:
        [participant] = game.state.participants.values()
        return participant.estimates

    @pytest.mark.parametrize(
        ("mu", "sigma", "saved"),
        [
            ("5\u202f000", "2,5", Estimate(5000.0, 2.5, "lognormal")),
            ("0,25", " 3 ", Estimate(0.25, 3.0, "lognormal")),
        ],
    )
    def test_lognormal_accepts(self, mu, sigma, saved):
        client, game = self._client(QUESTION)
        resp = client.post("/api/estimate?q", data={"mu": mu, "sigma": sigma})
        assert resp.status_code == 200
        assert self._saved(game) == {0: saved}

    def test_normal_accepts_unicode_minus(self):
        client, game = self._client(Question(text="Q", answer=-40.0))
        resp = client.post("/api/estimate?q", data={"mu": "\u221238,5", "sigma": "0,05"})
        assert resp.status_code == 200
        assert self._saved(game) == {0: Estimate(-38.5, 0.05, "normal")}

    @pytest.mark.parametrize(
        ("distribution", "data", "message"),
        [
            ("lognormal", {"mu": "", "sigma": "3"}, "Best guess must be a number"),
            ("lognormal", {"mu": "nan", "sigma": "3"}, "Best guess must be a number"),
            ("lognormal", {"mu": "5", "sigma": "x3"}, "Factor must be a number"),
            ("lognormal", {"mu": "5", "sigma": "1"}, "Factor must be greater than 1"),
            ("lognormal", {"mu": "-5", "sigma": "3"}, "Best guess must be greater than zero"),
            ("normal", {"mu": "1,234.5", "sigma": "3"}, "Estimate must be a number"),
            ("normal", {"mu": "5"}, "Uncertainty must be a number"),
            ("normal", {"mu": "5", "sigma": "inf"}, "Uncertainty must be a number"),
            ("normal", {"mu": "5", "sigma": "0"}, "Uncertainty must be greater than zero"),
        ],
    )
    def test_rejects_with_a_plain_message(self, distribution, data, message):
        client, game = self._client(Question(text="Q", answer=5.0, distribution=distribution))
        resp = client.post("/api/estimate?q", data=data)
        assert resp.status_code == 400
        assert resp.text == f"<p>{message}</p>"
        assert self._saved(game) == {}


class TestFilters:
    @pytest.mark.parametrize(
        ("value", "text"),
        [
            (0.0, "0"),
            (35.0, "35"),
            (-3.5, "-3.5"),
            (0.25, "0.25"),
            (0.00001, "0.00001"),
            (12345678.0, "12345678"),
            (1234567890123456.0, "1234567890123456"),
            (1e21, "1" + "0" * 21),
        ],
    )
    def test_fmt_input(self, value, text):
        assert _fmt_input(value) == text

    @pytest.mark.parametrize(
        "value", [0.1 + 0.2, 1 / 3, 1e-7, 6.02214076e23, 123456.789, 1e15 + 0.5, 9.9e15, -1e16]
    )
    def test_fmt_input_round_trips_through_the_endpoint_parser(self, value):
        text = _fmt_input(value)
        assert _parse_number(text, "Estimate") == value
        assert "e" not in text.lower()
        assert not text.endswith(".0")

    @pytest.mark.parametrize(
        ("estimate", "text"),
        [
            (Estimate(35.0, 5.0), "35 ± 5"),
            (Estimate(125.3, 0.05), "125.3 ± 0.05"),
            (Estimate(0.0, 2.0), "0 ± 2"),
            (Estimate(2.0, 3.0, "lognormal"), "2 \u00d7\u00f7 3"),
            (Estimate(5e6, 1.25, "lognormal"), "5M \u00d7\u00f7 1.25"),
            (Estimate(5e6, 1.004, "lognormal"), "5M \u00d7\u00f7 1.004"),
            (Estimate(5e6, 1e6, "lognormal"), "5M \u00d7\u00f7 1M"),
            ({"mu": 20.0, "sigma": 3.0, "dist": "lognormal"}, "20 \u00d7\u00f7 3"),
            ({"mu": 20.0, "sigma": 3.0, "dist": "normal"}, "20 ± 3"),
        ],
    )
    def test_fmt_estimate(self, estimate, text):
        assert _fmt_estimate(estimate) == text

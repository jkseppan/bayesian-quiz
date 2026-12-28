"""The answer screen as the server renders it: ids, modes, saved values, coaching.

The live behaviour (typing, steppers, the preview) is in test_answer_screen_browser.py.
"""

from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from bayesian_quiz.app import app
from bayesian_quiz.state import LOGNORMAL, GameManager, GamePhase, Question, games

SLUG = "answer-frag"


class _Elements(HTMLParser):
    """Collects start tags: by id, and all of them in order."""

    def __init__(self) -> None:
        super().__init__()
        self.by_id: dict[str, dict[str, str | None]] = {}
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        self.tags.append((tag, attributes))
        if attributes.get("id"):
            self.by_id[attributes["id"]] = {"tag": tag, **attributes}

    def with_testid(self, testid: str) -> list[dict[str, str | None]]:
        return [a for _tag, a in self.tags if a.get("data-testid") == testid]


def _parse(html: str) -> _Elements:
    parser = _Elements()
    parser.feed(html)
    return parser


def _questions() -> list[Question]:
    return [
        Question(text="How old is Python?", answer=35.8, unit="years", scale=10.0),
        Question(
            text="How many people live on Earth?",
            answer=8.2e9,
            unit="people",
            scale=3e9,
            distribution=LOGNORMAL,
        ),
        Question(text="How long is a football match?", answer=90.0, unit="minutes", practice=True),
        Question(
            text="How many stars are in the Milky Way?",
            answer=2e11,
            unit='<b>"stars"</b>',
            intro="A warm-up with an intro.",
            distribution=LOGNORMAL,
            practice=True,
        ),
    ]


@pytest.fixture(autouse=True)
def _register_game():
    games[SLUG] = GameManager(_questions())
    yield
    games.pop(SLUG, None)


@pytest.fixture
def client():
    return TestClient(app)


def _join(client: TestClient, nickname: str = "Ada") -> str:
    resp = client.post(f"/api/register?{SLUG}", data={"nickname": nickname})
    assert resp.status_code == 200
    pid = resp.cookies.get("participant_id")
    assert pid
    return pid


def _fragment(client: TestClient, pid: str) -> str:
    client.cookies.clear()
    client.cookies.set("participant_id", pid)
    resp = client.get(f"/fragments/participant?{SLUG}")
    assert resp.status_code == 200
    return resp.text


async def _go_to_question(gm: GameManager, index: int, *, stop_at_intro: bool = False) -> None:
    """Open question `index` for answers (or stop at its intro screen)."""
    if gm.state.phase == GamePhase.LOBBY:
        await gm.start_quiz()
    while not (
        gm.state.current_question_index == index
        and (
            gm.state.phase == GamePhase.QUESTION_ACTIVE
            or (stop_at_intro and gm.state.phase == GamePhase.QUESTION_INTRO)
        )
    ):
        await gm.advance_phase()


class TestNormalMode:
    @pytest.mark.anyio
    async def test_form_and_controls(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 0)
        html = _fragment(client, pid)
        page = _parse(html)

        form = page.by_id["estimate-form"]
        assert form["tag"] == "form"
        assert form["data-dist"] == "normal"
        assert form["data-unit"] == "years"
        assert form["hx-post"] == f"/api/estimate?{SLUG}"

        for field, name in (("estimate-mu", "mu"), ("estimate-sigma", "sigma")):
            assert page.by_id[field]["tag"] == "input"
            assert page.by_id[field]["name"] == name
            # Not type="number": the iPhone decimal keypad has no minus key and a
            # Finnish keyboard types a decimal comma.
            assert page.by_id[field]["type"] == "text"
            assert page.by_id[field]["inputmode"] == "decimal"
            assert page.by_id[field]["value"] == ""

        assert len(page.with_testid("sign-toggle")) == 1
        assert len(page.with_testid("sigma-narrower")) == 1
        assert len(page.with_testid("sigma-wider")) == 1
        assert page.with_testid("factor-chip") == []
        assert page.by_id["answer-preview"]["tag"] == "svg"
        assert page.by_id["answer-preview"]["data-state"] == "empty"
        assert "answer-range" in page.by_id
        assert "estimate-error" in page.by_id
        assert page.by_id["submit-btn"]["type"] == "submit"
        assert "disabled" not in page.by_id["submit-btn"]
        assert page.by_id["participant-countdown"]["data-deadline"]

        assert "Your best guess" in html
        assert "Give or take" in html
        assert "Times or divide by" not in html
        assert "Question 1" in html
        assert "AnswerInput.init()" in html

    @pytest.mark.anyio
    async def test_no_slider_and_no_number_inputs(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 0)
        page = _parse(_fragment(client, pid))
        input_types = [a.get("type") for tag, a in page.tags if tag == "input"]
        assert "range" not in input_types
        assert "number" not in input_types

    @pytest.mark.anyio
    async def test_every_tool_button_is_a_plain_button(self, client: TestClient):
        """A stepper that submitted the form would save a half-typed answer."""
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 0)
        page = _parse(_fragment(client, pid))
        for testid in ("sign-toggle", "sigma-narrower", "sigma-wider"):
            (button,) = page.with_testid(testid)
            assert button["type"] == "button"
            assert button.get("aria-label")

    @pytest.mark.anyio
    async def test_saved_values_come_back_as_typed_numbers(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 0)
        await gm.submit_estimate(pid, mu=12345678.0, sigma=0.25)
        page = _parse(_fragment(client, pid))

        assert page.by_id["estimate-mu"]["value"] == "12345678"  # not 1.23457e+07
        assert page.by_id["estimate-sigma"]["value"] == "0.25"
        assert page.by_id["estimate-form"]["data-answered"] == "true"
        assert "disabled" in page.by_id["submit-btn"]
        assert page.by_id["submit-btn"]["data-state"] == "saved"
        assert page.by_id["submit-btn"]["data-label"] == "Update Estimate"

    @pytest.mark.anyio
    async def test_saved_negative_guess(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 0)
        await gm.submit_estimate(pid, mu=-51.5, sigma=3.0)
        page = _parse(_fragment(client, pid))
        assert page.by_id["estimate-mu"]["value"] == "-51.5"
        assert page.by_id["estimate-sigma"]["value"] == "3"

    @pytest.mark.anyio
    async def test_no_coaching_on_a_real_question(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 0)
        assert _parse(_fragment(client, pid)).with_testid("coaching") == []


class TestLognormalMode:
    @pytest.mark.anyio
    async def test_factor_wording_chips_and_no_sign_toggle(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 1)
        html = _fragment(client, pid)
        page = _parse(html)

        assert page.by_id["estimate-form"]["data-dist"] == "lognormal"
        assert "Times or divide by" in html
        assert "Give or take" not in html
        assert "Your best guess" in html
        # The value must be positive, so there is nothing for a sign toggle to do.
        assert page.with_testid("sign-toggle") == []
        assert len(page.with_testid("sigma-narrower")) == 1
        assert len(page.with_testid("sigma-wider")) == 1

        chips = page.with_testid("factor-chip")
        values = [float(chip["data-value"]) for chip in chips]
        assert len(values) >= 3
        assert values == sorted(values)
        assert all(1 < v <= 1e6 for v in values)
        assert {2.0, 3.0, 10.0} <= set(values)
        assert all(chip["type"] == "button" for chip in chips)

        for field in ("estimate-mu", "estimate-sigma"):
            assert page.by_id[field]["type"] == "text"
            assert page.by_id[field]["inputmode"] == "decimal"

    @pytest.mark.anyio
    async def test_saved_big_guess_and_factor(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 1)
        await gm.submit_estimate(pid, mu=8e9, sigma=1.5)
        page = _parse(_fragment(client, pid))
        assert page.by_id["estimate-mu"]["value"] == "8000000000"
        assert page.by_id["estimate-sigma"]["value"] == "1.5"
        assert "disabled" in page.by_id["submit-btn"]


class TestPractice:
    @pytest.mark.anyio
    async def test_coaching_teaches_sigma(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 2)
        html = _fragment(client, pid)
        page = _parse(html)

        assert len(page.with_testid("coaching")) == 1
        coaching = html.split('data-testid="coaching"', 1)[1].split("</p>", 1)[0].lower()
        # Unsure means wider, sure means narrower ...
        assert "unsure" in coaching
        assert "wider" in coaching
        assert "sure?" in coaching
        assert "narrower" in coaching
        # ... and what a narrow answer does to the score.
        assert "scores more" in coaching
        assert "right" in coaching
        assert "much less" in coaching
        assert "wrong" in coaching
        assert "Practice" in html
        assert "Question 3" not in html

    @pytest.mark.anyio
    async def test_practice_intro_screen_carries_the_coaching(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 3, stop_at_intro=True)
        assert gm.state.phase == GamePhase.QUESTION_INTRO
        html = _fragment(client, pid)
        assert "A warm-up with an intro." in html
        assert len(_parse(html).with_testid("coaching")) == 1
        assert "wider" in html
        assert "narrower" in html
        assert "estimate-form" not in html

    @pytest.mark.anyio
    async def test_unit_is_escaped(self, client: TestClient):
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 3)
        html = _fragment(client, pid)
        assert '<b>"stars"</b>' not in html
        assert _parse(html).by_id["estimate-form"]["data-unit"] == '<b>"stars"</b>'


class TestQuestionNumbering:
    @pytest.mark.anyio
    async def test_real_questions_are_numbered_without_the_practice_ones(self, client: TestClient):
        games[SLUG] = GameManager([
            Question(text="Warm-up", answer=1.0, practice=True),
            Question(text="First real one", answer=2.0),
        ])
        gm = games[SLUG]
        pid = _join(client)
        await _go_to_question(gm, 1)
        html = _fragment(client, pid)
        assert "Question 1" in html
        assert "Question 2" not in html


class TestPageShell:
    def test_page_loads_the_answer_script_after_the_chart_script(self, client: TestClient):
        resp = client.get(f"/play?{SLUG}")
        assert resp.status_code == 200
        html = resp.text
        assert "/static/answer-input.js?v=" in html
        assert html.index("/static/dist-chart.js") < html.index("/static/answer-input.js")

    def test_answer_script_is_served(self, client: TestClient):
        resp = client.get("/static/answer-input.js")
        assert resp.status_code == 200
        assert "AnswerInput" in resp.text

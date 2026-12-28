"""The intro slides, on the projector, the phones and the host panel.

They teach the answer format before the first question: a best guess, give or
take; what narrower and wider do to the points; "times or divide by" questions;
and the practice round. A quiz with no log-normal question leaves the "times or
divide by" slide out. Checked here, for both lengths: how many slides there are
and in what order, that each one renders on all three pages, that a reload shows
what the live swap built, that the example numbers are what the scoring code
gives, and that no slide shows a quiz answer.
"""

import base64
import html
import re
import socket
import threading
import time
import urllib.request
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

from bayesian_quiz.app import app, templates
from bayesian_quiz.questions import parse_quiz_file
from bayesian_quiz.scoring import points_estimate
from bayesian_quiz.state import (
    INTRO_SLIDES,
    LOGNORMAL,
    NORMAL,
    GameManager,
    GamePhase,
    Question,
    games,
)

SLUG = "intro-test"
AUTH = ("quizmaster", "test-password")
BASIC = "Basic " + base64.b64encode(b"quizmaster:test-password").decode()
QUIZZES = Path(__file__).resolve().parent.parent / "quizzes"

# The slides in order, by the name each one carries on the projector: for a quiz
# with a log-normal question, and for one without.
SLIDES = ["phrase", "scoring", "factor", "play"]
SHORT = ["phrase", "scoring", "play"]
DECKS = {"lognormal": SLIDES, "normal-only": SHORT}
EVERY_SLIDE = [(deck, index) for deck, names in DECKS.items() for index in range(len(names))]

# Titles, host cues and the worked examples, as the three fragments import them.
SHARED = templates.env.get_template("fragments/intro_shared.html").module
TITLES = {name: slide["title"] for name, slide in SHARED.intro_slides.items()}

# The sign between the two fields of a "times or divide by" question.
TIMES_DIVIDE = "\u00d7\u00f7"

# Answers that could not be mistaken for anything else on a slide.
ANSWERS = [77.31, 613.57, 918273.0]


def make_game(*, practice_first: bool = True, lognormal: bool = True) -> GameManager:
    questions = [
        Question(text="How heavy is the test anvil?", answer=ANSWERS[1], unit="kg", scale=100.0),
        Question(
            text="How many grains are in the test jar?",
            answer=ANSWERS[2],
            unit="grains",
            scale=10.0,
            distribution=LOGNORMAL if lognormal else NORMAL,
        ),
    ]
    if practice_first:
        questions.insert(
            0,
            Question(
                text="How many steps lead up to the lighthouse door?",
                answer=ANSWERS[0],
                unit="steps",
                scale=25.0,
                practice=True,
            ),
        )
    return GameManager(questions)


@pytest.fixture(autouse=True)
def _game():
    games[SLUG] = make_game()
    yield
    games.pop(SLUG, None)


@pytest.fixture
def client():
    return TestClient(app)


def _deal(deck: str) -> list[str]:
    """Put the quiz for this deck in play; the names of the slides it should show."""
    games[SLUG] = make_game(lognormal=deck == "lognormal")
    return DECKS[deck]


def _join(client: TestClient, nickname: str = "Ada") -> str:
    response = client.post(f"/api/register?{SLUG}", data={"nickname": nickname})
    assert response.status_code == 200
    return response.cookies["participant_id"]


def _get(client: TestClient, path: str, pid: str | None = None, *, host: bool = False) -> str:
    client.cookies.clear()
    if pid:
        client.cookies.set("participant_id", pid)
    response = client.get(f"{path}?{SLUG}", auth=AUTH if host else None)
    assert response.status_code == 200, path
    return response.text


def _fragments(client: TestClient, pid: str) -> dict[str, str]:
    """The three fragments an SSE swap would fetch right now."""
    return {
        "projector": _get(client, "/fragments/projector"),
        "phone": _get(client, "/fragments/participant", pid),
        "host": _get(client, "/fragments/quizmaster", host=True),
    }


def _pages(client: TestClient, pid: str) -> dict[str, str]:
    """The three whole pages a reload would fetch right now."""
    return {
        "projector": _get(client, "/projector"),
        "phone": _get(client, "/play", pid),
        "host": _get(client, "/control", host=True),
    }


def _text(markup: str) -> str:
    """What a reader sees: no tags or comments, and thousands joined up (15 000 -> 15000)."""
    markup = re.sub(r"<!--.*?-->", " ", markup, flags=re.DOTALL)
    text = html.unescape(re.sub(r"<[^>]*>", " ", markup))
    text = re.sub(r"(?<=\d)[\u2009\u202f\u00a0](?=\d)", "", text)
    return re.sub(r"\s+", " ", text)


def _numbers(markup: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", _text(markup)))


async def _show_slide(gm: GameManager, index: int) -> None:
    await gm.advance_phase()  # lobby -> first slide
    for _ in range(index):
        await gm.advance_phase()
    assert gm.state.phase == GamePhase.INTRO
    assert gm.state.intro_slide == index


class TestCountAndOrder:
    def test_the_slides_written_are_the_slides_the_game_knows(self):
        assert tuple(SLIDES) == INTRO_SLIDES
        assert set(TITLES) == set(INTRO_SLIDES)
        assert len(set(TITLES.values())) == len(INTRO_SLIDES)
        assert len(INTRO_SLIDES) <= 5  # the host has a room waiting

    @pytest.mark.parametrize("deck", DECKS)
    def test_the_times_or_divide_slide_is_only_for_a_quiz_that_needs_it(self, deck: str):
        names = _deal(deck)
        state = games[SLUG].state
        assert list(state.intro_slides) == names
        assert state.intro_slide_count == len(names)
        assert ("factor" in names) == any(q.distribution == LOGNORMAL for q in state.questions)

    def test_one_log_normal_question_anywhere_is_enough(self):
        normal = Question(text="How long is the test rope?", answer=ANSWERS[0], unit="m")
        log = Question(
            text="How many grains are in the test jar?", answer=ANSWERS[2], distribution=LOGNORMAL
        )
        practice = Question(
            text="How many test pebbles?", answer=ANSWERS[1], distribution=LOGNORMAL, practice=True
        )
        assert GameManager([normal, normal, log]).state.intro_slides == INTRO_SLIDES
        assert GameManager([practice, normal]).state.intro_slides == INTRO_SLIDES
        assert list(GameManager([normal]).state.intro_slides) == SHORT
        assert list(GameManager([]).state.intro_slides) == SHORT

    @pytest.mark.anyio
    @pytest.mark.parametrize("deck", DECKS)
    async def test_advancing_shows_each_slide_in_order_then_the_first_question(
        self, client: TestClient, deck: str
    ):
        names = _deal(deck)
        gm = games[SLUG]
        pid = _join(client)
        await gm.advance_phase()
        for index, name in enumerate(names):
            assert gm.state.phase == GamePhase.INTRO
            assert gm.state.intro_slide == index
            assert gm.state.intro_slide_name == name
            shown = _fragments(client, pid)
            assert f'data-intro="{name}"' in shown["projector"]
            assert f'data-intro-slide="{index}"' in shown["projector"]
            for other in SLIDES:
                if other != name:
                    assert f'data-intro="{other}"' not in shown["projector"]
            for page in ("projector", "phone", "host"):
                assert f'data-screen="{gm.state.screen_key}"' in shown[page], page
                assert gm.state.screen_key.endswith(f"-intro-0-{index}")
            assert f"{index + 1}/{len(names)}" in _text(shown["phone"])
            assert f"Slide {index + 1}/{len(names)}" in _text(shown["host"])
            last = index == len(names) - 1
            assert ("Start Quiz" if last else "Next Slide") in _text(
                shown["host"].split("Skip intro")[0]
            )
            await gm.advance_phase()
        assert gm.state.phase == GamePhase.QUESTION_ACTIVE
        assert gm.state.current_question_index == 0
        assert gm.state.intro_slide == 0

    @pytest.mark.parametrize("deck", DECKS)
    def test_the_host_clicks_through_with_the_buttons_on_the_panel(
        self, client: TestClient, deck: str
    ):
        """Each click sends the slide it was drawn for, as the panel's button does."""
        names = _deal(deck)
        gm = games[SLUG]
        assert "Show Intro" in _text(_get(client, "/fragments/quizmaster", host=True))
        client.post(f"/api/advance?{SLUG}", data={"from_phase": "lobby"}, auth=AUTH)
        for index, name in enumerate(names):
            panel = _get(client, "/fragments/quizmaster", host=True)
            assert TITLES[name] in _text(panel)
            assert f'"from_slide": {index}' in panel
            click = {"from_phase": "intro", "from_slide": str(index)}
            reply = client.post(f"/api/advance?{SLUG}", data=click, auth=AUTH).json()
            again = client.post(f"/api/advance?{SLUG}", data=click, auth=AUTH).json()  # stale
            assert reply == again
            last = index == len(names) - 1
            assert reply == {"phase": "question_active" if last else "intro"}
            assert gm.state.intro_slide == (0 if last else index + 1)
        assert gm.state.current_question_index == 0

    @pytest.mark.anyio
    @pytest.mark.parametrize("deck", DECKS)
    async def test_back_steps_one_slide_and_stops_at_the_first(self, deck: str):
        names = _deal(deck)
        gm = games[SLUG]
        await _show_slide(gm, len(names) - 1)
        for index in range(len(names) - 2, -1, -1):
            await gm.back_slide()
            assert gm.state.intro_slide == index
            assert gm.state.intro_slide_name == names[index]
        await gm.back_slide()
        assert gm.state.phase == GamePhase.INTRO
        assert gm.state.intro_slide == 0

    @pytest.mark.parametrize(("deck", "index"), EVERY_SLIDE)
    def test_skip_intro_starts_the_quiz_from_any_slide(
        self, client: TestClient, deck: str, index: int
    ):
        _deal(deck)
        gm = games[SLUG]
        assert client.post(f"/api/advance?{SLUG}", auth=AUTH).json() == {"phase": "intro"}
        for _ in range(index):
            client.post(f"/api/advance?{SLUG}", auth=AUTH)
        assert gm.state.intro_slide == index
        assert "Skip intro" in _get(client, "/fragments/quizmaster", host=True)
        assert client.post(f"/api/start-quiz?{SLUG}", auth=AUTH).json() == {
            "phase": "question_active"
        }
        assert gm.state.intro_slide == 0
        assert gm.state.current_question_index == 0

    @pytest.mark.parametrize("deck", DECKS)
    def test_a_stale_click_on_the_last_slide_does_not_skip_a_question(
        self, client: TestClient, deck: str
    ):
        names = _deal(deck)
        gm = games[SLUG]
        client.post(f"/api/advance?{SLUG}", auth=AUTH)
        last = len(names) - 1
        for _ in range(last):
            client.post(f"/api/advance?{SLUG}", auth=AUTH)
        click = {"from_phase": "intro", "from_slide": str(last)}
        client.post(f"/api/advance?{SLUG}", data=click, auth=AUTH)
        client.post(f"/api/advance?{SLUG}", data=click, auth=AUTH)  # the double click
        assert gm.state.phase == GamePhase.QUESTION_ACTIVE
        assert gm.state.current_question_index == 0

    @pytest.mark.anyio
    async def test_a_quiz_with_no_log_normal_question_never_mentions_the_factor(
        self, client: TestClient
    ):
        names = _deal("normal-only")
        gm = games[SLUG]
        pid = _join(client)
        await gm.advance_phase()
        for _ in names:
            for page, markup in _fragments(client, pid).items():
                text = _text(markup)
                assert "times or divide" not in text.lower(), page
                assert TIMES_DIVIDE not in text, page
            await gm.advance_phase()
        assert gm.state.phase == GamePhase.QUESTION_ACTIVE


@pytest.mark.parametrize(("deck", "index"), EVERY_SLIDE)
class TestEverySlideOnEveryPage:
    @pytest.mark.anyio
    async def test_the_slide_renders_on_all_three_pages(
        self, client: TestClient, deck: str, index: int
    ):
        name = _deal(deck)[index]
        pid = _join(client)
        await _show_slide(games[SLUG], index)
        shown = _fragments(client, pid)
        for page in ("projector", "phone", "host"):
            assert TITLES[name] in _text(shown[page]), page
        assert _text(SHARED.intro_slides[name]["cue"]) in _text(shown["host"])
        assert "Players can still join" in shown["host"]
        assert "/api/qr?" in shown["projector"]  # late arrivals can still scan in

    @pytest.mark.anyio
    async def test_a_reload_gets_the_markup_the_swap_got(
        self, client: TestClient, deck: str, index: int
    ):
        _deal(deck)
        pid = _join(client)
        await _show_slide(games[SLUG], index)
        swapped = _fragments(client, pid)
        reloaded = _pages(client, pid)
        for page in ("projector", "phone", "host"):
            assert swapped[page].strip() in reloaded[page], page

    @pytest.mark.anyio
    async def test_no_script_runs_in_the_slide(self, client: TestClient, deck: str, index: int):
        # Curves are drawn on the server, so nothing can leak a timer or a listener.
        _deal(deck)
        pid = _join(client)
        await _show_slide(games[SLUG], index)
        shown = _fragments(client, pid)
        for page in ("projector", "phone"):
            assert "<script" not in shown[page], page

    @pytest.mark.anyio
    async def test_no_quiz_answer_is_on_the_slide(self, client: TestClient, deck: str, index: int):
        _deal(deck)
        pid = _join(client)
        await _show_slide(games[SLUG], index)
        for page, markup in _fragments(client, pid).items():
            for answer in ANSWERS:
                assert f"{answer:g}" not in _text(markup), (page, answer)
                assert str(int(answer)) not in _numbers(markup), (page, answer)

    @pytest.mark.anyio
    async def test_no_answer_of_a_shipped_quiz_is_among_the_examples(
        self, client: TestClient, deck: str, index: int
    ):
        """The examples are invented: none equals a real answer, exact or rounded."""
        _deal(deck)
        pid = _join(client)
        await _show_slide(games[SLUG], index)
        on_slide = set().union(*(_numbers(m) for m in _fragments(client, pid).values()))
        quiz_files = sorted(QUIZZES.glob("*.txt"))
        assert quiz_files
        for quiz_file in quiz_files:
            for question in parse_quiz_file(quiz_file.read_text()):
                forms = {f"{question.answer:g}", f"{question.answer:.0f}", f"{question.answer:.1f}"}
                assert not forms & on_slide, (quiz_file.name, question.text)


class TestWhatTheSlidesTeach:
    @pytest.mark.anyio
    async def test_the_first_slide_shows_the_phrase_and_its_68_percent_line(
        self, client: TestClient
    ):
        pid = _join(client)
        await _show_slide(games[SLUG], SLIDES.index("phrase"))
        shown = _fragments(client, pid)
        for page in ("projector", "phone"):
            text = _text(shown[page])
            assert "Your best guess" in text
            assert "Give or take" in text
            assert "35 ± 5" in text
            assert "35 ± 15" in text
            assert "68% chance between 30 and 40" in text  # 35 - 5 and 35 + 5
            assert "68% chance between 20 and 50" in text  # 35 - 15 and 35 + 15
            assert "narrower" in text
            assert "wider" in text
            assert SHARED.intro_question in text
            assert "CRPS" not in text  # no formula where the input is taught
            assert shown[page].count('role="img"') == 2  # a narrow curve and a wide one

    @pytest.mark.anyio
    async def test_the_points_on_the_scoring_slide_are_what_the_scoring_code_gives(
        self, client: TestClient
    ):
        pid = _join(client)
        await _show_slide(games[SLUG], SLIDES.index("scoring"))
        shown = _fragments(client, pid)
        answer = SHARED.intro_answer
        guesses = SHARED.intro_guesses
        scores = [points_estimate(NORMAL, g["mu"], g["sigma"], answer, 10.0) for g in guesses]
        assert [g["points"] for g in guesses] == [round(score) for score in scores]
        # Narrow and right scores most, narrow and wrong scores worst, wide sits between.
        assert scores[0] > scores[1] > scores[2]
        assert guesses[0]["sigma"] == guesses[2]["sigma"] < guesses[1]["sigma"]
        for page in ("projector", "phone"):
            text = _text(shown[page])
            for guess in guesses:
                assert f"{guess['label']} {guess['mu']} ± {guess['sigma']}" in text, page
                assert f"{guess['points']} pts" in text, page
            assert "0 to 100 points" in text
            assert text.count("CRPS") == 1  # the one formula of the whole intro
            assert shown[page].count('role="img"') == len(guesses)

    @pytest.mark.anyio
    async def test_the_factor_slide_reads_the_phrase_as_the_answer_screen_does(
        self, client: TestClient
    ):
        pid = _join(client)
        await _show_slide(games[SLUG], SLIDES.index("factor"))
        shown = _fragments(client, pid)
        low, high = 5000 / 3, 5000 * 3
        assert round(low, -1) == 1670  # three significant digits, as on the phone
        assert high == 15000
        for page in ("projector", "phone"):
            text = _text(shown[page])
            assert "Times or divide by" in text
            assert f"5000 {TIMES_DIVIDE} 3" in text
            assert "68% chance between 1670 and 15000" in text
            for factor in (2, 3, 10):
                assert f"{TIMES_DIVIDE}{factor}" in text
            assert "Ten times too high costs exactly as much as ten times too low" in text
            assert "CRPS" not in text

    @pytest.mark.parametrize("scale", [2.0, 10.0, 100.0])
    def test_ten_times_too_high_does_cost_what_ten_times_too_low_costs(self, scale: float):
        # The slide's two possible answers, 500 and 50 000, around its guess of 5000 (factor 3).
        too_high = points_estimate(LOGNORMAL, 5000, 3, 500, scale)
        too_low = points_estimate(LOGNORMAL, 5000, 3, 50000, scale)
        assert too_high == pytest.approx(too_low, rel=1e-12)
        assert too_high < points_estimate(LOGNORMAL, 5000, 3, 5000, scale)

    @pytest.mark.anyio
    async def test_the_last_slide_gives_the_rules_and_announces_the_practice_round(
        self, client: TestClient
    ):
        pid = _join(client)
        await _show_slide(games[SLUG], SLIDES.index("play"))
        shown = _fragments(client, pid)
        answer = SHARED.intro_answer
        rows = SHARED.intro_widths
        scores = [points_estimate(NORMAL, 35, float(row["sigma"]), answer, 10.0) for row in rows]
        assert [row["label"] for row in rows] == ["Half as wide", "Your answer", "Twice as wide"]
        assert [float(row["sigma"]) for row in rows] == [2.5, 5, 10]
        assert [row["points"] for row in rows] == [f"{score:.1f}" for score in scores]
        assert [row["best"] for row in rows] == [score == max(scores) for score in scores]
        for page in ("projector", "phone"):
            text = _text(shown[page])
            assert "30 seconds" in text
            assert "until the timer ends" in text
            assert "sent automatically" in text
            assert "AI assistants" in text
            assert 'data-testid="intro-practice"' in shown[page]
            assert "A practice round" in text
            assert "It does not count" in text
            for row in rows:
                assert f"35 ± {row['sigma']} {row['points']} pts" in text, page
        assert "a practice round that does not count" in _text(shown["host"])
        # The other side of the lesson: had the answer been close, narrower would have won.
        other = SHARED.intro_other
        close = [
            points_estimate(NORMAL, 35, float(row["sigma"]), other["answer"], 10.0) for row in rows
        ]
        assert close[0] == max(close)
        note = f"held {other['answer']}, half as wide would have scored best"
        assert note in _text(shown["projector"])
        assert note in _text(shown["phone"])

    @pytest.mark.anyio
    @pytest.mark.parametrize("deck", DECKS)
    async def test_a_quiz_without_a_practice_round_does_not_promise_one(
        self, client: TestClient, deck: str
    ):
        games[SLUG] = make_game(practice_first=False, lognormal=deck == "lognormal")
        pid = _join(client)
        await _show_slide(games[SLUG], DECKS[deck].index("play"))
        shown = _fragments(client, pid)
        for page in ("projector", "phone"):
            assert "intro-practice" not in shown[page]
            assert "practice" not in _text(shown[page]).lower()
            assert "30 seconds" in _text(shown[page])
        assert "practice round" not in _text(shown["host"])


# ---- in a real browser ------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        chromium = p.chromium.launch(headless=True)
        yield chromium
        chromium.close()


def _host(server: str, path: str) -> None:
    request = urllib.request.Request(
        f"{server}{path}?{SLUG}", data=b"", headers={"Authorization": BASIC}, method="POST"
    )
    with urllib.request.urlopen(request) as response:
        assert response.status == 200


# The slide is on screen, and htmx and the slide transition have finished with it.
ON_SLIDE = """(index) => {
    const marker = document.querySelector('#main-content [data-screen]');
    return !!marker && marker.dataset.screen.endsWith('-intro-0-' + index)
        && !document.querySelector('.htmx-request,.htmx-swapping,.htmx-settling,.htmx-added')
        && !document.documentElement.dataset.animDir
        && window._quizSSE.readyState === 1;
}"""

# What is drawn and whether it fits: nothing off the screen, every curve really a curve.
LAYOUT = """() => {
    const root = document.documentElement;
    const main = document.querySelector('#main-content');
    const curves = [...main.querySelectorAll('svg[role="img"]')];
    const labels = [...main.querySelectorAll('p, h2, svg text')]
        .filter(el => el.textContent.trim());
    return {
        scripts: main.querySelectorAll('script').length,
        sideways: root.scrollWidth - window.innerWidth,
        below: root.scrollHeight - window.innerHeight,
        curves: curves.length,
        flat: curves.filter(svg => [...svg.querySelectorAll('path')].some(path => {
            const box = path.getBBox();
            return !(box.width > 20 && box.height > 5);
        })).length,
        offscreen: labels.filter(el => {
            const box = el.getBoundingClientRect();
            return box.left < -0.5 || box.right > window.innerWidth + 0.5 || box.top < -0.5;
        }).map(el => el.textContent.trim().slice(0, 40)),
    };
}"""

CURVES = {"phrase": 2, "scoring": 3, "factor": 1, "play": 0}


def _check_slide(page, names: list[str], index: int, *, projector: bool) -> None:
    """Slide `index` is drawn, fits the screen, and a reload shows the same thing."""
    page.wait_for_function(ON_SLIDE, arg=index)
    layout = page.evaluate(LAYOUT)
    assert layout["scripts"] == 0
    assert layout["curves"] == CURVES[names[index]]
    assert layout["flat"] == 0
    assert layout["sideways"] <= 0
    assert layout["offscreen"] == []
    if projector:
        assert layout["below"] <= 0  # a projector cannot scroll
    live = page.inner_html("#main-content").strip()
    assert TITLES[names[index]] in _text(live)
    for other in set(TITLES) - {names[index]}:
        assert TITLES[other] not in _text(live)
    page.reload()
    page.wait_for_function(ON_SLIDE, arg=index)
    assert page.inner_html("#main-content").strip() == live


@pytest.mark.parametrize("deck", DECKS)
@pytest.mark.parametrize("size", [(1280, 720), (1920, 1080)])
def test_projector_slides_fit_and_look_the_same_live_and_reloaded(server, browser, size, deck):
    names = _deal(deck)
    context = browser.new_context(viewport={"width": size[0], "height": size[1]})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(f"{server}/projector?{SLUG}")
        page.wait_for_function("window._quizSSE.readyState === 1")
        _host(server, "/api/advance")
        for index in range(len(names)):
            _check_slide(page, names, index, projector=True)
            if index < len(names) - 1:
                _host(server, "/api/advance")
        _host(server, "/api/back")  # and the swap in the other direction
        _check_slide(page, names, len(names) - 2, projector=True)
        _host(server, "/api/advance")
        page.wait_for_function(ON_SLIDE, arg=len(names) - 1)
        _host(server, "/api/advance")  # past the last slide: the first question
        page.wait_for_function(
            "document.querySelector('#main-content [data-screen]')"
            ".dataset.screen.includes('-question_active-0-')"
        )
        assert errors == []
    finally:
        context.close()


@pytest.mark.parametrize("deck", DECKS)
@pytest.mark.parametrize(
    ("size", "scheme"), [((320, 568), "light"), ((390, 844), "dark")]
)
def test_phone_slides_fit_and_look_the_same_live_and_reloaded(server, browser, size, scheme, deck):
    names = _deal(deck)
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]},
        has_touch=True,
        is_mobile=True,
        color_scheme=scheme,
    )
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(f"{server}/play?{SLUG}")
        page.fill('input[name="nickname"]', "Ada")
        page.click('button[type="submit"]')
        page.wait_for_selector("text=Waiting for the quiz to start")
        _host(server, "/api/advance")
        for index in range(len(names)):
            _check_slide(page, names, index, projector=False)
            assert f"{index + 1}/{len(names)}" in page.inner_text("#main-content")
            if index < len(names) - 1:
                _host(server, "/api/advance")
        _host(server, "/api/back")
        _check_slide(page, names, len(names) - 2, projector=False)
        # The slides are pictures of the answer screen, not the screen: nothing to type in.
        assert page.locator("#main-content input, #main-content button").count() == 0
        assert errors == []
    finally:
        context.close()

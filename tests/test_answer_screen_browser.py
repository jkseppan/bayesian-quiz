"""The answer screen in a real browser, at one phone size.

Typing updates the curve and the 68% line, the steppers and chips work from an
empty field without taking the focus, bad input is named without blocking,
submit saves, an edit after saving re-arms the button, and a reload shows the
same screen as the swap did.
"""

import base64
import socket
import threading
import time
import urllib.request

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from bayesian_quiz.app import app
from bayesian_quiz.state import LOGNORMAL, Estimate, GameManager, Question, games

SLUG = "answer-live"
AUTH = "Basic " + base64.b64encode(b"quizmaster:test-password").decode()
PHONE = {"width": 375, "height": 667}
SMALL_PHONE = {"width": 320, "height": 568}

# What a player can see of the answer screen, minus the ticking clock.
SNAPSHOT = """() => {
    const range = document.getElementById('answer-range');
    const svg = document.getElementById('answer-preview');
    const btn = document.getElementById('submit-btn');
    return {
        mu: document.getElementById('estimate-mu').value,
        sigma: document.getElementById('estimate-sigma').value,
        state: svg.dataset.state,
        drawing: svg.innerHTML,
        range: range.textContent,
        lo: range.dataset.lo || '',
        hi: range.dataset.hi || '',
        error: document.getElementById('estimate-error').textContent,
        button: btn.textContent.trim(),
        buttonState: btn.dataset.state,
        disabled: btn.disabled,
        pressed: [...document.querySelectorAll('[data-testid="factor-chip"][aria-pressed="true"]')]
            .map(chip => chip.dataset.value),
    };
}"""


# Is the error being held back while the player may still be typing a valid number?
SOFT = "document.getElementById('estimate-error').classList.contains('aq-soft')"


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
def phone_browser():
    with sync_playwright() as p:
        chromium = p.chromium.launch(headless=True)
        yield chromium
        chromium.close()


@pytest.fixture(autouse=True)
def _game():
    games[SLUG] = GameManager([
        Question(text="How old is Python?", answer=35.8, unit="years", scale=10.0),
        Question(
            text="How many people live on Earth?",
            answer=8.2e9,
            unit="people",
            scale=3e9,
            distribution=LOGNORMAL,
        ),
    ])
    yield
    games.pop(SLUG, None)


def _host(server: str, path: str) -> None:
    request = urllib.request.Request(
        f"{server}{path}?{SLUG}", data=b"", headers={"Authorization": AUTH}, method="POST"
    )
    with urllib.request.urlopen(request) as response:
        assert response.status == 200


def _open(phone_browser, server: str, viewport: dict, *, question: int = 0, before_join=None):
    """A phone that has joined and is looking at `question`'s answer screen."""
    context = phone_browser.new_context(viewport=viewport, has_touch=True, is_mobile=True)
    page = context.new_page()
    page.goto(f"{server}/play?{SLUG}")
    page.fill('input[name="nickname"]', "Ada")
    page.click('button[type="submit"]')
    page.wait_for_selector("text=Waiting for the quiz to start")
    _host(server, "/api/start-quiz")
    gm = games[SLUG]
    while gm.state.current_question_index < question or gm.state.phase.value != "question_active":
        _host(server, "/api/advance")
    if before_join:
        before_join(gm)
        page.reload()
    page.wait_for_selector(f'#estimate-form[data-dist="{gm.state.current_question.distribution}"]')
    page.wait_for_function("document.getElementById('participant-countdown').textContent !== ''")
    return context, page


def _snapshot(page) -> dict:
    return page.evaluate(SNAPSHOT)


def _saved(page) -> None:
    page.wait_for_function(
        "document.getElementById('submit-btn').dataset.state === 'saved'"
        " && document.getElementById('submit-btn').disabled"
    )


def _estimate():
    gm = games[SLUG]
    (participant,) = gm.state.participants.values()
    return participant.estimates.get(gm.state.current_question_index)


class TestNormalAnswer:
    def test_type_step_validate_save_edit_reload(self, server, phone_browser):
        context, page = _open(phone_browser, server, PHONE)
        try:
            # Nothing typed yet: a placeholder, no range, and the same after a reload.
            swapped = _snapshot(page)
            assert swapped["state"] == "empty"
            assert swapped["lo"] == ""
            assert swapped["hi"] == ""
            assert "68%" not in swapped["range"]
            page.reload()
            page.wait_for_selector("#estimate-form")
            assert _snapshot(page) == swapped

            # A decimal comma is a decimal point. The guess alone draws nothing yet.
            page.tap("#estimate-mu")
            page.keyboard.type("35,5")
            typing = _snapshot(page)
            assert typing["state"] == "empty"
            assert "how sure" in typing["range"].lower()
            assert typing["error"] == ""

            # Enter ("Next" on the keypad) moves on to the uncertainty; nothing is sent.
            page.keyboard.press("Enter")
            assert page.evaluate("document.activeElement.id") == "estimate-sigma"
            assert _estimate() is None
            page.tap("#estimate-mu")

            # The first tap on a stepper proposes about a tenth of the guess, and
            # the focus (so the keyboard) stays in the field being typed in.
            page.tap('[data-testid="sigma-wider"]')
            ready = _snapshot(page)
            assert ready["sigma"] == "5"
            assert ready["state"] == "ready"
            assert (ready["lo"], ready["hi"]) == ("30.5", "40.5")
            assert ready["range"] == "68% chance between 30.5 and 40.5 years"
            assert page.locator("#answer-preview path").count() >= 1
            assert page.evaluate("document.activeElement.id") == "estimate-mu"

            # The 1-2-5 ladder, both ways.
            page.tap('[data-testid="sigma-wider"]')
            assert _snapshot(page)["sigma"] == "10"
            for expected in ("5", "2", "1", "0.5"):
                page.tap('[data-testid="sigma-narrower"]')
                assert _snapshot(page)["sigma"] == expected
            assert page.evaluate("document.activeElement.id") == "estimate-mu"

            # Typing the uncertainty updates the line on every keystroke.
            page.tap("#estimate-sigma")
            page.keyboard.press("Control+A")
            page.keyboard.type("2.5")
            assert (_snapshot(page)["lo"], _snapshot(page)["hi"]) == ("33", "38")

            # The sign toggle stands in for the minus key the iPhone keypad lacks.
            page.tap('[data-testid="sign-toggle"]')
            negative = _snapshot(page)
            assert negative["mu"] == "-35,5"
            assert (negative["lo"], negative["hi"]) == ("-38", "-33")
            assert "\u221238 and \u221233 years" in negative["range"]
            assert page.evaluate("document.activeElement.id") == "estimate-sigma"
            page.tap('[data-testid="sign-toggle"]')
            assert _snapshot(page)["mu"] == "35,5"

            # A zero is an error, without blocking typing. While it may still
            # become 0.5 the message is held back for a moment (the "soft"
            # class); leaving the field shows it straight away.
            page.keyboard.press("Control+A")
            page.keyboard.type("0")
            invalid = _snapshot(page)
            assert invalid["state"] == "invalid"
            assert invalid["error"] == ""
            assert page.evaluate(SOFT)
            page.keyboard.type(".5")
            assert _snapshot(page)["state"] == "ready"
            assert _snapshot(page)["error"] == ""
            page.keyboard.press("Control+A")
            page.keyboard.type("0")
            page.tap("#estimate-mu")
            invalid = _snapshot(page)
            assert not page.evaluate(SOFT)
            assert invalid["state"] == "invalid"
            assert invalid["error"] == "Give or take must be above zero"
            assert invalid["lo"] == ""
            assert "68%" not in invalid["range"]
            page.fill("#estimate-sigma", "2 or 3")
            assert _snapshot(page)["error"] == "Give or take must be a number"

            # Submitting a bad answer sends nothing and says why.
            page.tap("#submit-btn")
            page.wait_for_timeout(150)
            assert _estimate() is None
            assert _snapshot(page)["error"] == "Give or take must be a number"

            page.fill("#estimate-sigma", "2,5")
            fixed = _snapshot(page)
            assert fixed["error"] == ""
            assert fixed["state"] == "ready"

            # Save. The server stores what the 68% line showed.
            page.tap("#submit-btn")
            _saved(page)
            estimate = _estimate()
            assert (estimate.mu, estimate.sigma) == (35.5, 2.5)
            saved = _snapshot(page)
            assert (saved["mu"], saved["sigma"]) == ("35.5", "2.5")
            assert saved["button"].endswith("Saved")
            assert saved["range"] == "68% chance between 33 and 38 years"
            assert saved["state"] == "ready"

            # Reload: the same screen, drawn from the saved values alone.
            page.reload()
            page.wait_for_selector("#estimate-form")
            assert _snapshot(page) == saved

            # An edit after saving re-arms the button, and saves again.
            page.tap('[data-testid="sigma-wider"]')
            edited = _snapshot(page)
            assert edited["sigma"] == "5"
            assert not edited["disabled"]
            assert edited["button"] == "Update Estimate"
            page.tap("#submit-btn")
            _saved(page)
            assert _estimate().sigma == 5
        finally:
            context.close()


class TestLognormalAnswer:
    def test_chips_steppers_validation_save_reload(self, server, phone_browser):
        context, page = _open(phone_browser, server, PHONE, question=1)
        try:
            assert page.locator('[data-testid="sign-toggle"]').count() == 0
            page.tap("#estimate-mu")
            page.keyboard.type("8 000 000 000")
            assert _snapshot(page)["state"] == "empty"

            # A stepper from empty proposes a factor of 2.
            page.tap('[data-testid="sigma-narrower"]')
            first = _snapshot(page)
            assert first["sigma"] == "2"
            assert (first["lo"], first["hi"]) == ("4000000000", "16000000000")
            assert first["pressed"] == ["2"]
            assert page.evaluate("document.activeElement.id") == "estimate-mu"

            # A chip sets the factor outright; the line reads guess / 3 to guess * 3.
            page.tap('[data-testid="factor-chip"][data-value="3"]')
            chip = _snapshot(page)
            assert chip["sigma"] == "3"
            assert float(chip["lo"]) == pytest.approx(8e9 / 3)
            assert float(chip["hi"]) == pytest.approx(24e9)
            assert chip["range"] == "68% chance between 2.67 billion and 24 billion people"
            assert chip["pressed"] == ["3"]
            assert chip["state"] == "ready"
            assert page.locator("#answer-preview path").count() >= 1
            # Low, guess, high under the curve: unequal steps, so plainly a ratio scale.
            labels = page.locator("#answer-preview text").all_text_contents()
            assert labels == ["2.67B", "8B", "24B"]
            assert page.evaluate("document.activeElement.id") == "estimate-mu"

            # The factor ladder.
            page.tap('[data-testid="sigma-wider"]')
            assert _snapshot(page)["sigma"] == "5"
            for expected in ("3", "2", "1.5", "1.2", "1.1"):
                page.tap('[data-testid="sigma-narrower"]')
                assert _snapshot(page)["sigma"] == expected

            # A factor of 1 is no range at all; a guess of zero has no ratio scale.
            page.fill("#estimate-sigma", "1")
            page.tap("#estimate-mu")
            invalid = _snapshot(page)
            assert invalid["state"] == "invalid"
            assert invalid["error"] == "Factor must be more than 1"
            page.fill("#estimate-sigma", "3")
            page.fill("#estimate-mu", "-5")
            assert _snapshot(page)["error"] == "Best guess must be above zero"
            page.tap("#submit-btn")
            page.wait_for_timeout(150)
            assert _estimate() is None

            # A ten-digit guess fits its field.
            page.fill("#estimate-mu", "8000000000")
            assert page.evaluate(
                "(() => { const e = document.getElementById('estimate-mu');"
                " return e.scrollWidth <= e.clientWidth; })()"
            )
            assert _snapshot(page)["error"] == ""

            page.tap("#submit-btn")
            _saved(page)
            estimate = _estimate()
            assert (estimate.mu, estimate.sigma, estimate.dist) == (8e9, 3, LOGNORMAL)
            saved = _snapshot(page)
            assert (saved["mu"], saved["sigma"]) == ("8000000000", "3")
            assert saved["pressed"] == ["3"]

            page.reload()
            page.wait_for_selector("#estimate-form")
            assert _snapshot(page) == saved
        finally:
            context.close()


class TestSmallPhone:
    @pytest.mark.parametrize("question", [0, 1], ids=["normal", "lognormal"])
    def test_everything_fits_above_the_keyboard(self, server, phone_browser, question):
        context, page = _open(phone_browser, server, SMALL_PHONE, question=question)
        try:
            page.fill("#estimate-mu", "8000000000")
            page.tap('[data-testid="sigma-wider"]')
            assert _snapshot(page)["state"] == "ready"
            layout = page.evaluate("""() => {
                const box = id => document.getElementById(id).getBoundingClientRect();
                const controls = [...document.querySelectorAll('#estimate-form input, button')]
                    .filter(el => el.getClientRects().length);
                return {
                    span: box('answer-range').bottom - box('estimate-mu').top,
                    tooSmall: controls.filter(el => {
                        const r = el.getBoundingClientRect();
                        return r.width < 44 || r.height < 44;
                    }).map(el => el.id || el.dataset.testid),
                    fonts: ['estimate-mu', 'estimate-sigma']
                        .map(id => document.getElementById(id))
                        .map(el => parseFloat(getComputedStyle(el).fontSize)),
                    sideways: document.documentElement.scrollWidth - window.innerWidth,
                    guessOverflow: document.getElementById('estimate-mu').scrollWidth
                        - document.getElementById('estimate-mu').clientWidth,
                    chips: [...document.querySelectorAll('[data-testid="factor-chip"]')]
                        .filter(el => el.getClientRects().length).length,
                };
            }""")
            assert layout["span"] <= 260
            assert layout["tooSmall"] == []
            assert min(layout["fonts"]) >= 16
            assert layout["sideways"] <= 0
            assert layout["guessOverflow"] <= 0
            if question == 1:
                assert layout["chips"] >= 3
        finally:
            context.close()


class TestTimer:
    @staticmethod
    def _two_seconds_left(gm: GameManager) -> None:
        gm.state.question_deadline = time.time() + 2

    @pytest.mark.parametrize(
        ("question", "guess", "default"),
        [(0, "42", 1.0), (1, "5000", 2.0)],
        ids=["normal", "lognormal"],
    )
    def test_guess_without_uncertainty_is_saved_at_expiry(
        self, server, phone_browser, question, guess, default
    ):
        context, page = _open(
            phone_browser, server, PHONE, question=question, before_join=self._two_seconds_left
        )
        posts = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        try:
            page.tap("#estimate-mu")
            page.keyboard.type(guess)
            # In the last seconds the screen says what an empty uncertainty becomes.
            warning = page.text_content("#answer-range")
            assert warning.startswith("Add how sure you are, or it is saved as")
            assert warning.endswith(f"{default:g}")
            _saved(page)
            estimate = _estimate()
            assert (estimate.mu, estimate.sigma) == (float(guess), default)
            assert page.text_content("#participant-countdown") == "0:00"
            # The redrawn screen is past its deadline too; it must not submit again.
            page.wait_for_timeout(500)
            assert len(posts) == 1
        finally:
            context.close()

    @pytest.mark.parametrize(
        ("question", "saved", "typed"),
        [
            (0, (100, 10), "0"),
            (0, (100, 10), "1.0.0"),
            (0, (100, 10), ""),
            (1, (5000, 10), "1"),
        ],
        ids=["zero", "garbage", "emptied", "factor-one"],
    )
    def test_unfinished_edit_at_expiry_keeps_the_saved_answer(
        self, server, phone_browser, question, saved, typed
    ):
        def answered(gm: GameManager) -> None:
            self._two_seconds_left(gm)
            (player,) = gm.state.participants.values()
            player.estimates[question] = Estimate(*saved, gm.state.current_question.distribution)

        context, page = _open(
            phone_browser, server, PHONE, question=question, before_join=answered)
        posts = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        try:
            page.fill("#estimate-sigma", typed)
            assert page.text_content("#answer-range").endswith("or your saved answer stays")
            page.wait_for_function(
                "document.getElementById('participant-countdown').textContent === '0:00'")
            page.wait_for_timeout(400)
            assert posts == []
            assert (_estimate().mu, _estimate().sigma) == saved
            # The screen shows what is stored, as a reload does.
            shown = _snapshot(page)
            assert (shown["mu"], shown["sigma"]) == tuple(str(v) for v in saved)
            assert shown["button"].endswith("Saved")
            assert shown["error"] == ""
            page.reload()
            page.wait_for_selector("#estimate-form")
            assert _snapshot(page) == shown
        finally:
            context.close()

    @pytest.mark.parametrize(
        ("question", "typed", "default"), [(0, "0", 1.0), (0, "1.0.0", 1.0), (1, "1", 2.0)])
    def test_unusable_uncertainty_with_nothing_saved_gets_the_default(
        self, server, phone_browser, question, typed, default
    ):
        context, page = _open(
            phone_browser, server, PHONE, question=question, before_join=self._two_seconds_left)
        try:
            page.fill("#estimate-mu", "5000")
            page.fill("#estimate-sigma", typed)
            hint = page.text_content("#answer-range")
            assert "or it is saved as" in hint
            assert hint.endswith(f"{default:g}")
            _saved(page)
            assert (_estimate().mu, _estimate().sigma) == (5000, default)
            assert _snapshot(page)["sigma"] == f"{default:g}"
        finally:
            context.close()

    def test_a_rejected_submit_is_shown_not_lost(self, server, phone_browser):
        def started_long_ago(gm: GameManager) -> None:
            gm.state.question_started_at = time.monotonic() - 3600

        context, page = _open(phone_browser, server, PHONE, before_join=started_long_ago)
        try:
            page.fill("#estimate-mu", "35")
            page.fill("#estimate-sigma", "5")
            page.tap("#submit-btn")
            page.wait_for_function("document.getElementById('estimate-error').textContent !== ''")
            after = _snapshot(page)
            assert after["error"] == "Time expired"
            assert (after["mu"], after["sigma"]) == ("35", "5")
            assert _estimate() is None
        finally:
            context.close()

    def test_many_inits_keep_one_timer_and_it_stops_with_the_screen(self, server, phone_browser):
        context = phone_browser.new_context(viewport=PHONE, has_touch=True, is_mobile=True)
        context.add_init_script("""
            window.__timers = new Set();
            const set = window.setInterval, clear = window.clearInterval;
            window.setInterval = (...args) => {
                const id = set(...args);
                window.__timers.add(id);
                return id;
            };
            window.clearInterval = id => { window.__timers.delete(id); clear(id); };
        """)
        page = context.new_page()
        try:
            page.goto(f"{server}/play?{SLUG}")
            page.fill('input[name="nickname"]', "Ada")
            page.click('button[type="submit"]')
            page.wait_for_selector("text=Waiting for the quiz to start")
            _host(server, "/api/start-quiz")
            page.wait_for_selector("#estimate-form")
            page.fill("#estimate-mu", "35")
            page.evaluate("for (let i = 0; i < 25; i++) window.AnswerInput.init()")
            assert page.evaluate("window.__timers.size") == 1
            # Re-initialising neither loses what was typed nor doubles a step.
            page.tap('[data-testid="sigma-wider"]')
            page.tap('[data-testid="sigma-wider"]')
            assert _snapshot(page)["sigma"] == "10"

            _host(server, "/api/advance")  # the answer screen is swapped away
            page.wait_for_selector("#estimate-form", state="detached")
            page.wait_for_function("window.__timers.size === 0")
        finally:
            context.close()


class TestAnnouncements:
    def test_an_error_is_not_announced_while_the_value_may_still_grow(self, server, phone_browser):
        context, page = _open(phone_browser, server, PHONE, question=1)
        try:
            page.fill("#estimate-mu", "5000")
            page.evaluate("""() => {
                window.__said = [];
                const error = document.getElementById('estimate-error');
                new MutationObserver(() => window.__said.push(error.textContent))
                    .observe(error, {childList: true, characterData: true, subtree: true});
            }""")
            page.tap("#estimate-sigma")
            page.keyboard.type("15", delay=60)
            page.wait_for_timeout(900)
            assert page.evaluate("window.__said") == []

            # Stopping at 1 does get the message, focus and all.
            page.keyboard.press("Backspace")
            assert _snapshot(page)["error"] == ""
            page.wait_for_function("document.getElementById('estimate-error').textContent !== ''")
            assert _snapshot(page)["error"] == "Factor must be more than 1"
            assert page.get_attribute("#estimate-sigma", "aria-invalid") == "true"
            assert page.evaluate("document.activeElement.id") == "estimate-sigma"
        finally:
            context.close()

    def test_an_unchanged_68_line_is_left_alone(self, server, phone_browser):
        context, page = _open(phone_browser, server, PHONE)
        try:
            page.fill("#estimate-mu", "35")
            page.fill("#estimate-sigma", "5")
            page.evaluate("""() => {
                window.__changes = 0;
                new MutationObserver(list => { window.__changes += list.length; }).observe(
                    document.getElementById('answer-range'),
                    {childList: true, characterData: true, subtree: true});
            }""")
            page.tap("#estimate-mu")
            page.tap("#estimate-sigma")
            page.fill("#estimate-sigma", "5.0")
            assert page.evaluate("window.__changes") == 0
            page.fill("#estimate-sigma", "6")
            assert page.evaluate("window.__changes") > 0
            assert _snapshot(page)["range"] == "68% chance between 29 and 41 years"
        finally:
            context.close()


@pytest.mark.parametrize(
    ("question", "mu", "sigma", "ends", "labels"),
    [
        (1, "9.1e-31", "2", ("4.55\u00d710\u207b\u00b3\u00b9", "1.82\u00d710\u207b\u00b3\u2070"),
         ["4.55\u00d710\u207b\u00b3\u00b9", "9.1\u00d710\u207b\u00b3\u00b9",
          "1.82\u00d710\u207b\u00b3\u2070"]),
        (0, "0", "1e-25", ("\u221210\u207b\u00b2\u2075", "10\u207b\u00b2\u2075"),
         ["\u221210\u207b\u00b2\u2075", "0", "10\u207b\u00b2\u2075"]),
    ],
    ids=["lognormal", "normal"],
)
def test_tiny_numbers_are_never_shown_as_zero(
    server, phone_browser, question, mu, sigma, ends, labels
):
    context, page = _open(phone_browser, server, SMALL_PHONE, question=question)
    try:
        page.fill("#estimate-mu", mu)
        page.fill("#estimate-sigma", sigma)
        assert _snapshot(page)["range"].startswith(f"68% chance between {ends[0]} and {ends[1]} ")
        assert page.locator("#answer-preview text").all_text_contents() == labels
    finally:
        context.close()


class TestReconnect:
    """The event stream drops, the quiz moves on, the stream comes back."""

    @staticmethod
    def _drop(context) -> None:
        context.set_offline(True)
        gm = games[SLUG]
        for queue in list(gm._subscribers):   # an open stream can outlive "offline"
            queue._loop.call_soon_threadsafe(queue.put_nowait, None)
        deadline = time.time() + 10
        while gm._subscribers and time.time() < deadline:
            time.sleep(0.02)
        assert not gm._subscribers

    @staticmethod
    def _restore(context) -> None:
        context.set_offline(False)
        deadline = time.time() + 10
        while not games[SLUG]._subscribers and time.time() < deadline:
            time.sleep(0.02)
        assert games[SLUG]._subscribers

    @pytest.mark.parametrize(
        ("path", "lobby", "question"),
        [
            ("play", "text=Waiting for the quiz to start", "#estimate-form"),
            ("projector", "#lobby-header", "#projector-countdown"),
            ("control", "text=Waiting for players", "text=End Submissions"),
        ],
    )
    def test_a_missed_phase_change_is_caught_up(
        self, server, phone_browser, path, lobby, question
    ):
        context = phone_browser.new_context(
            http_credentials={"username": "quizmaster", "password": "test-password"})
        page = context.new_page()
        try:
            page.goto(f"{server}/{path}?{SLUG}")
            if path == "play":
                page.fill('input[name="nickname"]', "Ada")
                page.click('button[type="submit"]')
            page.wait_for_selector(lobby)
            page.wait_for_function("window._quizSSE.readyState === 1")
            self._drop(context)
            _host(server, "/api/start-quiz")
            page.wait_for_timeout(300)
            assert page.locator(question).count() == 0
            self._restore(context)
            page.wait_for_selector(question, timeout=5000)
        finally:
            context.close()

    def test_a_blip_within_a_question_leaves_the_typing_alone(self, server, phone_browser):
        context, page = _open(phone_browser, server, PHONE)
        try:
            fetched = []
            page.on("request", lambda r: fetched.append(r.url) if "/fragments/" in r.url else None)
            page.reload()   # neither does the first connect after a load fetch anything
            page.wait_for_function("window._quizSSE.readyState === 1")
            page.wait_for_timeout(300)
            page.tap("#estimate-mu")
            page.keyboard.type("35")
            self._drop(context)
            self._restore(context)
            page.wait_for_timeout(500)
            page.keyboard.type("5")
            assert _snapshot(page)["mu"] == "355"
            assert fetched == []
        finally:
            context.close()

    def test_a_second_fetch_of_the_shown_question_does_not_wipe_it(self, server, phone_browser):
        context, page = _open(phone_browser, server, PHONE)
        try:
            page.fill("#estimate-mu", "35")
            with page.expect_response("**/fragments/participant?*"):
                page.evaluate("document.getElementById('sse').dispatchEvent(new CustomEvent("
                              "'phase_changed', {bubbles: true}))")
            page.wait_for_timeout(200)
            assert _snapshot(page)["mu"] == "35"
        finally:
            context.close()


class TestSlowLink:
    """A submit whose response is held back while the player, or the quiz, goes on."""

    @staticmethod
    def _hold_posts(page) -> tuple[list, list]:
        """Hold every submit's response (the server has handled it). Returns (held, bodies)."""
        held, bodies = [], []

        def handle(route):
            bodies.append(route.request.post_data)
            held.append((route, route.fetch()))

        page.route("**/api/estimate?*", handle)
        return held, bodies

    @staticmethod
    def _wait_for(page, condition) -> None:
        deadline = time.time() + 8
        while not condition() and time.time() < deadline:
            page.wait_for_timeout(20)
        assert condition()

    @staticmethod
    def _release(held: list) -> None:
        route, response = held.pop(0)
        route.fulfill(response=response)

    def _submit(self, page, held, mu: str, sigma: str) -> None:
        page.fill("#estimate-mu", mu)
        page.fill("#estimate-sigma", sigma)
        page.tap("#submit-btn")
        self._wait_for(page, lambda: len(held) == 1)

    def test_a_second_submit_during_the_first_is_sent(self, server, phone_browser):
        context, page = _open(phone_browser, server, PHONE)
        held, bodies = self._hold_posts(page)
        try:
            self._submit(page, held, "100", "10")
            page.fill("#estimate-sigma", "40")
            page.tap("#submit-btn")
            page.wait_for_timeout(200)
            assert len(bodies) == 1
            self._release(held)
            self._wait_for(page, lambda: len(held) == 1)
            self._release(held)
            _saved(page)
            assert (_estimate().mu, _estimate().sigma) == (100, 40)
            assert _snapshot(page)["sigma"] == "40"
            assert bodies == ["mu=100&sigma=10", "mu=100&sigma=40"]
        finally:
            context.close()

    def test_typing_during_a_submit_survives_its_response(self, server, phone_browser):
        context, page = _open(phone_browser, server, PHONE)
        held, bodies = self._hold_posts(page)
        try:
            self._submit(page, held, "100", "10")
            page.tap("#estimate-sigma")
            page.keyboard.press("Control+A")
            page.keyboard.type("4")
            self._release(held)
            page.wait_for_function(
                "document.getElementById('estimate-form').dataset.answered === 'true'")
            page.keyboard.type("0")
            shown = _snapshot(page)
            assert (shown["mu"], shown["sigma"]) == ("100", "40")
            assert (shown["button"], shown["disabled"]) == ("Update Estimate", False)
            assert _estimate().sigma == 10
            assert len(bodies) == 1
            page.tap("#submit-btn")
            self._wait_for(page, lambda: len(held) == 1)
            self._release(held)
            _saved(page)
            assert _estimate().sigma == 40
        finally:
            context.close()

    @pytest.mark.parametrize(
        ("typed", "stored"), [("40", 40), ("0", 10)], ids=["complete", "unfinished"])
    def test_expiry_during_a_submit(self, server, phone_browser, typed, stored):
        """The newest complete answer goes out at once; an unfinished one changes nothing."""
        context, page = _open(phone_browser, server, PHONE,
                              before_join=TestTimer._two_seconds_left)
        held, bodies = self._hold_posts(page)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            self._submit(page, held, "100", "10")
            page.fill("#estimate-sigma", typed)
            page.wait_for_function(
                "document.getElementById('participant-countdown').textContent === '0:00'")
            if typed == "40":
                self._wait_for(page, lambda: len(bodies) == 2 and len(held) == 2)
                held.pop(0)   # the page gave up on the first one
            page.wait_for_timeout(200)
            self._release(held)
            _saved(page)
            assert _estimate().sigma == stored
            assert _snapshot(page)["sigma"] == str(stored)
            assert len(bodies) == (2 if typed == "40" else 1)
            assert errors == []
        finally:
            context.close()

    @pytest.mark.parametrize("next_question", [False, True], ids=["chart", "next-question"])
    def test_a_late_response_does_not_bring_the_question_back(
        self, server, phone_browser, next_question
    ):
        context, page = _open(phone_browser, server, PHONE)
        held, _ = self._hold_posts(page)
        try:
            self._submit(page, held, "100", "10")
            _host(server, "/api/advance")
            page.wait_for_selector("#participant-dist-chart")
            if next_question:
                while games[SLUG].state.current_question_index == 0:
                    _host(server, "/api/advance")
                page.wait_for_selector('#estimate-form[data-dist="lognormal"]')
                page.fill("#estimate-mu", "7")
            with page.expect_response("**/api/estimate?*"):
                self._release(held)
            page.wait_for_timeout(300)
            if next_question:
                assert page.get_attribute("#estimate-form", "data-dist") == "lognormal"
                assert _snapshot(page)["mu"] == "7"
            else:
                assert page.locator("#estimate-form").count() == 0
                assert page.locator("#participant-dist-chart").count() == 1
        finally:
            context.close()


def test_the_projector_count_looks_the_same_live_and_reloaded(server, phone_browser):
    context, phone = _open(phone_browser, server, PHONE)
    projector = context.new_page()
    try:
        projector.goto(f"{server}/projector?{SLUG}")
        projector.wait_for_function("window._quizSSE.readyState === 1")
        phone.fill("#estimate-mu", "35")
        phone.fill("#estimate-sigma", "5")
        phone.tap("#submit-btn")
        _saved(phone)
        projector.wait_for_function(
            "document.getElementById('estimate-count').textContent.trim().startsWith('1')")
        projector.wait_for_timeout(100)
        live = projector.inner_html("#estimate-count")
        projector.reload()
        assert projector.inner_html("#estimate-count") == live
    finally:
        context.close()

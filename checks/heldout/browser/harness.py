"""Helpers for the held-out browser checks: server, host, phones, measurements, normalisation."""

import base64
import hashlib
import json
import math
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import heldout_quiz as quiz
import pytest
import uvicorn
from playwright.sync_api import Error as PlaywrightError

import bayesian_quiz.app as app_module
import bayesian_quiz.state as state_module

HERE = Path(__file__).parent
SHOTS = HERE / "shots"
CDN_CACHE = HERE / ".cdn_cache"
TIMINGS = HERE / "timings.jsonl"

# name -> (Playwright device descriptor, colour scheme). Widths 320 to 430 CSS px.
PROFILES = {
    "ios-iphone-se1-320-dark": ("iPhone SE", "dark"),
    "ios-iphone-se3-375-light": ("iPhone SE (3rd gen)", "light"),
    "ios-iphone-15-pro-max-430-dark": ("iPhone 15 Pro Max", "dark"),
    "android-galaxy-s9plus-320-light": ("Galaxy S9+", "light"),
    "android-galaxy-s24-360-dark": ("Galaxy S24", "dark"),
    "android-pixel-7-412-light": ("Pixel 7", "light"),
}

ORIGINAL_DURATION = state_module.QUESTION_DURATION_SECONDS
MU = 'input[name="mu"]'  # the wire names exist on the old and the new screen
_shots_taken = set()
SIGMA = 'input[name="sigma"]'


# --- Server and host -----------------------------------------------------------------


class Server:
    def __init__(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self._srv = uvicorn.Server(
            uvicorn.Config(
                app_module.app,
                host="127.0.0.1",
                port=port,
                log_level="error",
                timeout_graceful_shutdown=1,
            )
        )
        self._thread = threading.Thread(target=self._srv.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._srv.started:
            assert time.monotonic() < deadline, "uvicorn did not start within 10 s"
            time.sleep(0.02)
        self.url = f"http://127.0.0.1:{port}"

    def stop(self):
        self._srv.should_exit = True
        self._thread.join(timeout=5)


def set_duration(seconds):
    """Patch QUESTION_DURATION_SECONDS wherever it was imported by name (state and app)."""
    patched = []
    for name, module in list(sys.modules.items()):
        if name.startswith("bayesian_quiz") and hasattr(module, "QUESTION_DURATION_SECONDS"):
            module.QUESTION_DURATION_SECONDS = seconds
            patched.append(name)
    assert {"bayesian_quiz.state", "bayesian_quiz.app"} <= set(patched), patched


class Host:
    """The quizmaster (over HTTP basic auth), plus a read-only look at the stored state."""

    def __init__(self, url):
        self.url = url
        state_module.games.clear()
        self.game = state_module.get_or_create_game(quiz.SLUG)
        assert len(self.state.questions) == 3

    @property
    def state(self):
        return self.game.state

    @property
    def where(self):
        return self.state.phase.value, self.state.current_question_index

    def _post(self, path, data=b"", headers=None):
        req = urllib.request.Request(f"{self.url}{path}?{quiz.SLUG}", data=data, method="POST")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                req, timeout=10
            ) as r:
                return r.status, r.headers, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    def _host_post(self, path):
        token = base64.b64encode(b"quizmaster:" + os.environ["QUIZMASTER_PASS"].encode()).decode()
        status, _, body = self._post(path, headers={"Authorization": f"Basic {token}"})
        assert status == 200, f"{path} answered {status}: {body[:200]}"

    def drive_to(self, phase, index):
        """Advance through the real API until (phase, question index); never goes backwards."""
        if self.state.phase.value == "lobby":
            self._host_post("/api/start-quiz")
        for _ in range(40):
            if self.where == (phase, index):
                return
            self._host_post("/api/advance")
        raise AssertionError(
            f"host never reached {phase} of question index {index}; stuck at {self.where}"
        )

    def add_bots(self):
        self.bots = {}
        for nickname, answers in quiz.BOTS:
            body = urllib.parse.urlencode({"nickname": nickname}).encode()
            status, headers, text = self._post("/api/register", body)
            assert status == 200, text
            self.bots[headers["set-cookie"].split(";")[0]] = answers

    def bots_answer(self):
        for cookie, answers in self.bots.items():
            mu, sigma = answers[self.state.current_question_index]
            body = urllib.parse.urlencode({"mu": mu, "sigma": sigma}).encode()
            status, _, text = self._post("/api/estimate", body, {"Cookie": cookie})
            assert status == 200, f"bot answer {mu}, {sigma} refused: {text}"

    def player(self, nickname):
        return next(p for p in self.state.participants.values() if p.nickname == nickname)

    def stored(self, nickname, index=None):
        """(mu, sigma) as the server holds it, or None."""
        index = self.state.current_question_index if index is None else index
        e = self.player(nickname).estimates.get(index)
        return None if e is None else (e.mu, e.sigma)


# --- Assertions that carry on and report everything ----------------------------------


class Checks:
    """Collects failures so that one run shows every offender, each with its measured value."""

    def __init__(self):
        self.failures = []

    def that(self, ok, message):
        if not ok:
            self.failures.append(message)
        return bool(ok)

    def close(self, actual, expected, message, rel=1e-9):
        ok = actual is not None and math.isclose(actual, expected, rel_tol=rel, abs_tol=1e-9)
        return self.that(ok, f"{message}: expected {expected!r}, measured {actual!r}")

    def done(self, *phones):
        for phone in phones:
            for err in phone.page_errors:
                # Chromium says this when the host clicks on during a projector cross-fade.
                if "Transition was " in err:
                    continue
                self.failures.append(f"[{phone.name}] uncaught JavaScript error: {err}")
        if self.failures:
            pytest.fail("\n".join(self.failures), pytrace=False)


def number(text):
    """Read a number as a player might see it: decimal comma, thin spaces, Unicode minus."""
    if text is None:
        return None
    t = re.sub(r"[\s\u00a0\u2009\u202f]", "", text).replace("\u2212", "-").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def expected_points(index, mu, sigma):
    """Points for an answer by the published rule, by trapezoid integration; no app code.

    normal: 100 exp(-CRPS/Scale). lognormal: the same on logarithms, 100 exp(-CRPS_log/ln(Scale)).
    """
    dist, answer, scale = quiz.SCORING[index]
    values = (mu, sigma, answer, scale)
    mu, sigma, answer, scale = map(math.log, values) if dist == "lognormal" else values
    z = (answer - mu) / sigma

    def integral(sign, lo, hi, n=20000):
        h = (hi - lo) / n
        f = [(math.erfc(sign * (lo + i * h) / math.sqrt(2)) / 2) ** 2 for i in range(n + 1)]
        return h * (sum(f) - (f[0] + f[-1]) / 2)

    crps = sigma * (integral(-1, min(z, 0) - 12, z) + integral(1, z, max(z, 0) + 12))
    return 100 * math.exp(-crps / scale)


# --- Phone ---------------------------------------------------------------------------

# Remembers which elements got click-like listeners, so controls made from a plain <div>
# are measured too. Only observes; every listener is still installed unchanged.
INIT_JS = """
(() => {
  const seen = window.__heldoutClickers = new WeakSet();
  const kinds = new Set(['click','mousedown','mouseup','pointerdown','pointerup','touchstart','touchend']);
  const orig = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function(type, fn, opt) {
    if (kinds.has(type) && this instanceof Element) seen.add(this);
    return orig.call(this, type, fn, opt);
  };
})();
"""

CONTROLS_JS = """
() => {
  const main = document.querySelector('#main-content');
  const css = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],' +
    '[role=slider],[role=radio],[role=switch],[role=checkbox],[tabindex],[contenteditable=true],[onclick],' +
    '[data-testid=factor-chip],[hx-get]:not(form),[hx-post]:not(form)';
  const isControl = el => el.matches(css) || window.__heldoutClickers.has(el) || !!el.onclick;
  const all = [...main.querySelectorAll('*')].filter(isControl);
  const out = [];
  for (const el of all) {
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    if (cs.display === 'none' || cs.visibility !== 'visible' || r.width === 0 || r.height === 0) continue;
    // A container that only delegates clicks to the controls inside it is not itself a control;
    // an icon inside a button is part of that button.
    if (!el.matches(css) && all.some(o => o !== el && el.contains(o))) continue;
    if (el.parentElement.closest('button,a[href]')) continue;
    let name = el.id ? '#' + el.id : el.tagName.toLowerCase();
    if (el.dataset.testid) name += `[data-testid="${el.dataset.testid}"]`;
    if (el.dataset.value) name += `[data-value="${el.dataset.value}"]`;
    if (!el.id && !el.dataset.testid) name += el.name ? `[name="${el.name}"]` : ` "${el.textContent.trim().slice(0, 20)}"`;
    out.push({name, w: r.width, h: r.height, type: el.type || ''});
  }
  return out;
}
"""

OVERFLOW_JS = """
(width) => {
  const wide = [];
  for (const el of document.querySelectorAll('#main-content *')) {
    if (el.closest('svg') && el.tagName.toLowerCase() !== 'svg') continue;
    const cs = getComputedStyle(el);
    if (cs.visibility !== 'visible') continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 1 || r.height <= 1) continue;
    if (r.right > width + 1 || r.left < -1)
      wide.push(`${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''} spans ${r.left.toFixed(1)}..${r.right.toFixed(1)}`);
  }
  const d = document.documentElement;
  return {scrollWidth: Math.max(d.scrollWidth, document.body.scrollWidth), wide: wide.slice(0, 6)};
}
"""

# Colours go through a canvas because Tailwind 4 computes to oklch(), which must become sRGB.
CONTRAST_JS = """
(sel) => {
  const root = document.querySelector(sel);
  if (!root) return null;
  const cv = document.createElement('canvas'); cv.width = cv.height = 1;
  const cx = cv.getContext('2d', {willReadFrequently: true});
  const rgba = c => { cx.clearRect(0,0,1,1); cx.fillStyle = '#000'; cx.fillStyle = c; cx.fillRect(0,0,1,1);
    const d = cx.getImageData(0,0,1,1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const over = (f, b, a) => [0,1,2].map(i => f[i] * a + b[i] * (1 - a));
  const lum = c => { const l = c.map(v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * l[0] + 0.7152 * l[1] + 0.0722 * l[2]; };
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  // All possible backdrops behind el: one, or one per gradient stop.
  const backdrops = el => {
    const chain = []; for (let e = el; e; e = e.parentElement) chain.unshift(e);
    const canvas = rgba(getComputedStyle(document.documentElement).colorScheme.includes('dark')
      && !getComputedStyle(document.documentElement).colorScheme.includes('light') ? '#121212' : '#ffffff');
    let backs = [canvas.slice(0, 3)];
    for (const e of chain) {
      const cs = getComputedStyle(e), op = parseFloat(cs.opacity);
      const c = rgba(cs.backgroundColor); backs = backs.map(b => over(c, b, c[3] * op));
      if (cs.backgroundImage.includes('gradient')) {
        const stops = cs.backgroundImage.match(/(?:rgba?|oklch|oklab|lab|lch|color|hsla?)\\([^()]*\\)|#[0-9a-f]{3,8}/gi) || [];
        if (stops.length) backs = backs.flatMap(b => stops.map(s => { const k = rgba(s); return over(k, b, k[3] * op); }));
      }
    }
    return backs;
  };
  const els = new Set();
  if (root.matches('input')) els.add(root);
  else { const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (w.nextNode()) if (w.currentNode.textContent.trim()) els.add(w.currentNode.parentElement); }
  let worst = null;
  for (const el of els) {
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    if (cs.visibility !== 'visible' || r.width <= 1 || r.height <= 1) continue;
    let op = 1; for (let e = el; e; e = e.parentElement) op *= parseFloat(getComputedStyle(e).opacity);
    const fg = rgba(cs.webkitTextFillColor || cs.color);
    for (const b of backdrops(el)) {
      const k = ratio(over(fg, b, fg[3] * op), b);
      if (!worst || k < worst.ratio) worst = {ratio: k, text: (el.value || el.textContent).trim().slice(0, 40),
        fg: cs.webkitTextFillColor || cs.color, bg: 'rgb(' + b.map(Math.round).join(',') + ')'};
    }
  }
  return worst;
}
"""

# Reload-parity normalisation. The numbered rules are listed in README.md.
CAPTURE_JS = """
() => {
  const main = document.querySelector('#main-content');
  if (!main) return 'no #main-content';
  const c = main.cloneNode(true);
  // 1. countdown digits
  for (const id of ['participant-countdown', 'projector-countdown']) {
    const el = c.querySelector('#' + id); if (el) el.textContent = '<countdown>';
  }
  // 2. server clock at render time
  for (const el of c.querySelectorAll('[data-server-now]')) el.removeAttribute('data-server-now');
  // 3. whitespace at the very ends of the container (the trim below)
  // (not a DOM attribute, so appended) what the player sees in the form
  const live = [...main.querySelectorAll('input,button,select,textarea')].map(e =>
    `${e.id || e.name || e.dataset.testid || e.tagName}: value=${JSON.stringify(e.value)} disabled=${e.disabled}`);
  return c.innerHTML.trim() + '\\n--live form state--\\n' + live.join('\\n');
}
"""

SETTLED_JS = """
() => !document.querySelector('.htmx-request,.htmx-swapping,.htmx-settling,.htmx-added')
      && document.fonts.status === 'loaded'
"""

PHASE_READY_JS = """
([phase, text]) => {
  const main = document.querySelector('#main-content');
  const heading = [...main.querySelectorAll('h1,h2')].map(h => h.textContent).join(' ');
  if (phase === 'question_active') return !!main.querySelector('#estimate-form') && main.textContent.includes(text);
  if (phase === 'show_distribution') return !!main.querySelector('#participant-dist-chart, #dist-chart');
  if (phase === 'reveal_answer') return !!main.querySelector('#participant-reveal-chart, #reveal-chart');
  if (phase === 'question_scores') return /Scores/i.test(heading);
  if (phase === 'leaderboard') return /Leaderboard/i.test(heading);
  return false;
}
"""

CHART_JS = """
(sel) => {
  const svg = document.querySelector(sel);
  if (!svg) return null;
  const drawn = [...svg.querySelectorAll('path')].filter(p => {
    const b = p.getBBox(); return (p.getAttribute('d') || '').length > 10 && (b.width > 0 || b.height > 0); });
  return {axis: svg.getAttribute('data-axis'), paths: drawn.length, html: svg.outerHTML,
          h: svg.getBoundingClientRect().height};
}
"""


def _serve_cdn(route):
    """Third-party files (Tailwind, htmx, fonts) from a disk cache: same bytes on every run."""
    url = route.request.url
    slot = CDN_CACHE / hashlib.sha256(url.encode()).hexdigest()[:20]
    if not slot.exists():
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Chrome/140"})
        with urllib.request.urlopen(req, timeout=30) as r:
            slot.with_suffix(".type").write_text(r.headers.get("content-type", ""))
            slot.write_bytes(r.read())
    route.fulfill(
        body=slot.read_bytes(),
        headers={
            "content-type": slot.with_suffix(".type").read_text(),
            "access-control-allow-origin": "*",
            "cache-control": "public, max-age=3600",
        },
    )


class Screen:
    """A browser page on the held-out quiz, phone or projector."""

    def __init__(self, browser, host, name, path, **context_options):
        self.host, self.name = host, name
        self.context = browser.new_context(**context_options)
        self.context.add_init_script(INIT_JS)
        self.context.route(re.compile(r"^https://"), _serve_cdn)
        self.page = self.context.new_page()
        self.page.set_default_timeout(4000)
        self.page_errors = []
        self.page.on("pageerror", lambda e: self.page_errors.append(str(e)))
        self.posts = []  # times at which this page sent an answer
        self.page.on(
            "request",
            lambda r: self.posts.append(time.time()) if "/api/estimate" in r.url else None,
        )
        self.page.goto(f"{host.url}{path}?{quiz.SLUG}")

    def wait_connected(self):
        self.page.wait_for_function("window._quizSSE && window._quizSSE.readyState === 1")

    def wait_phase(self, phase, index):
        text = quiz.QUESTION_TEXT[index]
        try:
            self.page.wait_for_function(PHASE_READY_JS, arg=[phase, text])
            self.page.wait_for_function(SETTLED_JS)
        except PlaywrightError as e:
            shown = self.page.inner_text("#main-content")[:200]
            pytest.fail(
                f"[{self.name}] {phase}: the page never showed this phase after the "
                f"live swap; it shows {shown!r} ({e.message.splitlines()[0]})",
                pytrace=False,
            )

    def go(self, phase, index):
        """Host advances; this page follows through its own SSE-driven swap."""
        self.host.drive_to(phase, index)
        self.wait_phase(phase, index)

    def capture(self, quiet=0.12, limit=9.0):
        """Normalised #main-content once it has not changed for `quiet` seconds."""
        self.page.wait_for_function(SETTLED_JS)
        last, since, start = None, time.monotonic(), time.monotonic()
        while True:
            now = self.page.evaluate(CAPTURE_JS)
            if now != last:
                last, since = now, time.monotonic()
            elif time.monotonic() - since >= quiet:
                return now
            if time.monotonic() - start > limit:
                pytest.fail(
                    f"[{self.name}] #main-content kept changing for {limit} s", pytrace=False
                )
            time.sleep(0.03)

    def shot(self, label):
        """One picture per profile and label per run: a full-page shot at 3x costs 0.2 s."""
        path = SHOTS / f"{self.name}--{label}.png"
        if path not in _shots_taken:
            _shots_taken.add(path)
            self.page.screenshot(path=path, full_page=True)

    def chart(self, selector):
        self.capture(quiet=0.15)
        return self.page.evaluate(CHART_JS, selector)


class Projector(Screen):
    def __init__(self, browser, host):
        super().__init__(
            browser, host, "projector-1280", "/projector", viewport={"width": 1280, "height": 720}
        )
        self.wait_connected()


class Phone(Screen):
    def __init__(self, playwright, browser, host, name, nickname):
        device, scheme = PROFILES[name]
        super().__init__(
            browser, host, name, "/play", **playwright.devices[device], color_scheme=scheme
        )
        self.nickname = nickname
        self.width = playwright.devices[device]["viewport"]["width"]
        self.height = playwright.devices[device]["viewport"]["height"]
        self.page.locator('input[name="nickname"]').tap()
        self.page.keyboard.type(nickname)
        self.page.locator('button[type="submit"]').tap()
        self.page.wait_for_function(
            "n => document.querySelector('#main-content').textContent.includes('Hi, ' + n)",
            arg=nickname,
        )
        self.wait_connected()

    # -- reading --

    def require(self, *selectors, phase="question_active"):
        missing = [s for s in selectors if self.page.locator(s).count() == 0]
        if missing:
            pytest.fail(
                f"[{self.name}] {phase}: missing from the page: {', '.join(missing)}", pytrace=False
            )

    def value(self, selector):
        return self.page.input_value(selector)

    def attr(self, selector, name):
        return self.page.get_attribute(selector, name)

    def text(self, selector):
        return " ".join(self.page.inner_text(selector).split())

    def bounds(self):
        """(data-lo, data-hi) as JavaScript itself reads them; None where absent or empty."""
        return tuple(
            None if not v else float(v)
            for v in (self.attr("#answer-range", "data-lo"), self.attr("#answer-range", "data-hi"))
        )

    def preview_becomes(self, state):
        try:
            self.page.wait_for_function(
                "s => document.querySelector('#answer-preview')?.dataset.state === s",
                arg=state,
                timeout=1500,
            )
            return True
        except PlaywrightError:
            return False

    def eventually(self, js, arg=None, timeout=1500):
        try:
            self.page.wait_for_function(js, arg=arg, timeout=timeout)
            return True
        except PlaywrightError:
            return False

    # -- doing --

    def click_many(self, selector, times):
        """Repeated presses, dispatched in the page (real taps are used everywhere else)."""
        self.page.evaluate(
            """([sel, n]) => { for (let i = 0; i < n; i++) {
            const b = document.querySelector(sel); if (!b || b.disabled) return; b.click(); } }""",
            [selector, times],
        )

    def tap(self, selector, phase="question_active"):
        try:
            self.page.locator(selector).first.tap(timeout=2000)
        except PlaywrightError as e:
            pytest.fail(
                f"[{self.name}] {phase}: could not tap {selector}: "
                + " / ".join(e.message.splitlines()[:12]),
                pytrace=False,
            )

    def type_into(self, selector, text):
        """Tap the field, clear what is there, type key by key."""
        self.tap(selector)
        if self.value(selector):
            self.page.keyboard.press("Control+a")
            self.page.keyboard.press("Backspace")
        self.page.keyboard.type(text)

    def submit(self, expect=200):
        """Tap submit, return the HTTP status once the page has settled."""
        try:
            with self.page.expect_response(lambda r: "/api/estimate" in r.url, timeout=3000) as r:
                self.page.locator("#submit-btn").tap(timeout=2000)
        except PlaywrightError as e:
            pytest.fail(
                f"[{self.name}] question_active: tapping #submit-btn sent no answer "
                f"(button text {self.text('#submit-btn')!r}, "
                f"mu={self.value(MU)!r}, sigma={self.value(SIGMA)!r}): "
                f"{e.message.splitlines()[0]}",
                pytrace=False,
            )
        status = r.value.status
        self.page.wait_for_function(SETTLED_JS)
        if expect is not None and status != expect:
            pytest.fail(
                f"[{self.name}] question_active: server answered {status} to "
                f"{r.value.request.post_data!r}: {r.value.text()[:200]}",
                pytrace=False,
            )
        return status

    def is_saved(self):
        return self.eventually(
            "() => { const b = document.querySelector('#submit-btn');"
            " return b && /saved/i.test(b.textContent) && b.disabled; }"
        )

    def is_editable_again(self):
        return self.eventually(
            "() => { const b = document.querySelector('#submit-btn');"
            " return b && !b.disabled && !/saved/i.test(b.textContent); }"
        )


# --- Pacing model --------------------------------------------------------------------


class Thumb:
    """Keystroke-level model of a careful one-thumb player. See README.md for the sources."""

    MENTAL = 1.35  # M: decide what to do next, before each field or group of controls
    TAP = 1.10  # P: move the thumb to a control and tap it
    KEY = 0.50  # K: one keypad digit, one thumb, unhurried
    KEYBOARD = 0.50  # the soft keyboard sliding in
    SCROLL = 1.60  # swipe to bring a control into view (P plus settling)
    KEYBOARD_PX = 260  # part of the viewport the open keypad covers

    def __init__(self, phone, paced):
        self.phone, self.paced = phone, paced
        self.log = []
        self.start = time.monotonic()

    def _spend(self, what, seconds):
        self.log.append((what, seconds))
        if self.paced:
            time.sleep(seconds)

    @property
    def modelled(self):
        return sum(s for _, s in self.log)

    @property
    def real(self):
        return time.monotonic() - self.start

    def think(self, what):
        self._spend(f"think: {what}", self.MENTAL)

    def field(self, selector, digits):
        self._spend(f"tap {selector}", self.TAP)
        self.phone.tap(selector)
        self._spend("keyboard opens", self.KEYBOARD)
        for d in digits:
            self._spend(f"key {d}", self.KEY)
            self.phone.page.keyboard.type(d)

    def tap(self, selector):
        """One tap; if the control cannot share the space above the keypad with the estimate
        field, the player must scroll first."""
        span = self.phone.page.evaluate(
            """([a, b]) => document.querySelector(b).getBoundingClientRect().bottom
                         - document.querySelector(a).getBoundingClientRect().top""",
            ["#estimate-mu", selector],
        )
        if span > self.phone.height - self.KEYBOARD_PX:
            self._spend(f"scroll to {selector}", self.SCROLL)
        self._spend(f"tap {selector}", self.TAP)
        self.phone.tap(selector)

    def record(self, key):
        row = {
            "run": key,
            "modelled_s": round(self.modelled, 2),
            "real_scripted_s": round(self.real, 2),
            "paced": self.paced,
            "steps": [f"{w}: {t:.2f}" for w, t in self.log],
        }
        with TIMINGS.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

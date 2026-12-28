"""Held-out acceptance checks of the phone answer flow. See README.md."""

import difflib
import re
import time

import heldout_quiz as quiz
import pytest
from harness import (
    CAPTURE_JS,
    CONTRAST_JS,
    CONTROLS_JS,
    MU,
    ORIGINAL_DURATION,
    OVERFLOW_JS,
    PROFILES,
    SIGMA,
    Projector,
    Thumb,
    expected_points,
    number,
    set_duration,
)
from heldout_quiz import NORMAL_Q, PRACTICE

MODES = ["normal", "lognormal"]
FORM = [
    "#estimate-form",
    "#estimate-mu",
    "#estimate-sigma",
    "#answer-preview",
    "#answer-range",
    "#submit-btn",
]
WIDER = '[data-testid="sigma-wider"]'
NARROWER = '[data-testid="sigma-narrower"]'
SIGN = '[data-testid="sign-toggle"]'
CHIP = '[data-testid="factor-chip"]'
SAMPLE = {"normal": ("-31.5", "6.25"), "lognormal": ("12000000000", "2.5")}


def open_question(phone, mode, *extra):
    """Go to the question by live swap and insist on the contract's elements."""
    phone.go("question_active", quiz.MODE_INDEX[mode])
    phone.shot(f"question_active-{mode}-empty")
    phone.require(*FORM, *extra)


def enter(phone, mode):
    mu, sigma = SAMPLE[mode]
    phone.type_into("#estimate-mu", mu)
    phone.type_into("#estimate-sigma", sigma)
    return float(mu), float(sigma)


# --- 1 and 2. Touch targets; layout above the keyboard (one page visit, all states) ------


def check_targets(phone, checks, where):
    controls = phone.page.evaluate(CONTROLS_JS)
    checks.that(
        len(controls) >= 5,
        f"{where}: only {len(controls)} controls found: {[c['name'] for c in controls]}",
    )
    for c in controls:
        checks.that(
            c["w"] >= 43.99 and c["h"] >= 43.99,
            f"{where}: touch target {c['name']} is {c['w']:.1f} x {c['h']:.1f} px, needs 44 x 44",
        )
        checks.that(
            c["type"] != "range", f"{where}: {c['name']} is a slider, which the contract rules out"
        )


def check_layout(phone, checks, where):
    top = phone.page.locator("#estimate-mu").bounding_box()
    end = phone.page.locator("#answer-range").bounding_box()
    checks.that(end is not None, f"{where}: #answer-range is not rendered")
    if top and end:
        height = end["y"] + end["height"] - top["y"]
        checks.that(
            0 < height <= 260.01,
            f"{where}: from the top of #estimate-mu to the "
            f"bottom of #answer-range is {height:.1f} px, limit 260",
        )
    sideways(phone, checks, where)
    for sel in ("#estimate-mu", "#estimate-sigma"):
        size = phone.page.evaluate(
            "s => parseFloat(getComputedStyle(document.querySelector(s)).fontSize)", sel
        )
        checks.that(size >= 16, f"{where}: font size of {sel} is {size} px, needs 16")


@pytest.mark.parametrize("mode", MODES)
def test_01_02_touch_targets_and_layout(phone, checks, mode):
    open_question(phone, mode, WIDER, NARROWER, SIGN if mode == "normal" else CHIP)

    def measure(when):
        where = f"[{phone.name}] question_active {mode} ({when})"
        check_targets(phone, checks, where)
        check_layout(phone, checks, where)

    measure("empty")
    enter(phone, mode)
    phone.preview_becomes("ready")
    measure("filled in")
    phone.submit()
    measure("after submit")
    checks.done(phone)


def sideways(phone, checks, where):
    o = phone.page.evaluate(OVERFLOW_JS, phone.width)
    checks.that(
        o["scrollWidth"] <= phone.width,
        f"{where}: page is {o['scrollWidth']} px wide in "
        f"a {phone.width} px viewport, so it scrolls sideways",
    )
    checks.that(not o["wide"], f"{where}: past the {phone.width} px edge: {'; '.join(o['wide'])}")


# --- 3. The flow, normal mode --------------------------------------------------------


def check_ready(phone, checks, where, lo, hi):
    """Preview drawn, bounds right, the 68% line worded."""
    ok = phone.preview_becomes("ready")
    checks.that(
        ok,
        f"{where}: #answer-preview data-state is "
        f"{phone.attr('#answer-preview', 'data-state')!r}, expected 'ready'",
    )
    chart = phone.chart("#answer-preview")
    checks.that(chart["paths"] >= 1, f"{where}: #answer-preview holds {chart['paths']} drawn paths")
    checks.that(
        not re.search(r"NaN|Infinity", chart["html"]),
        f"{where}: NaN or Infinity in the #answer-preview markup",
    )
    got_lo, got_hi = phone.bounds()
    checks.close(got_lo, lo, f"{where}: #answer-range data-lo")
    checks.close(got_hi, hi, f"{where}: #answer-range data-hi")
    text = phone.text("#answer-range")
    checks.that(
        "68%" in text.replace(" ", ""),
        f"{where}: #answer-range reads {text!r}, which does not contain 68%",
    )


def check_stored(phone, checks, where, mu, sigma):
    got = phone.host.stored(phone.nickname)
    if checks.that(got is not None, f"{where}: the server holds no answer"):
        checks.close(got[0], mu, f"{where}: stored mu")
        checks.close(got[1], sigma, f"{where}: stored sigma")


def test_03a_flow_typing(phone, checks):
    where = f"[{phone.name}] question_active normal, typed"
    open_question(phone, "normal")
    checks.that(
        phone.attr("#estimate-form", "data-dist") == "normal",
        f"{where}: data-dist is {phone.attr('#estimate-form', 'data-dist')!r}",
    )
    checks.that(
        phone.attr("#answer-preview", "data-state") == "empty",
        f"{where}: before typing, data-state is "
        f"{phone.attr('#answer-preview', 'data-state')!r}, expected 'empty'",
    )
    checks.that(
        phone.bounds() == (None, None),
        f"{where}: before typing, #answer-range already has bounds {phone.bounds()}",
    )
    phone.type_into("#estimate-mu", "35")
    phone.type_into("#estimate-sigma", "7.5")
    check_ready(phone, checks, where, 27.5, 42.5)
    phone.shot("question_active-normal-typed")
    phone.submit()
    checks.that(
        phone.is_saved(),
        f"{where}: after submit the button reads "
        f"{phone.text('#submit-btn')!r}, expected a disabled 'Saved'",
    )
    check_stored(phone, checks, where, 35, 7.5)
    check_ready(phone, checks, f"{where}, after submit", 27.5, 42.5)
    phone.shot("question_active-normal-saved")

    phone.type_into("#estimate-mu", "40")
    checks.that(
        phone.is_editable_again(),
        f"{where}: after an edit the button still reads "
        f"{phone.text('#submit-btn')!r}, "
        f"disabled={phone.page.locator('#submit-btn').is_disabled()}",
    )
    check_ready(phone, checks, f"{where}, edited", 32.5, 47.5)
    phone.submit()
    checks.that(phone.is_saved(), f"{where}: no saved state after the second submit")
    check_stored(phone, checks, f"{where}, resubmitted", 40, 7.5)
    checks.done(phone)


def stepper_pass(phone, checks, where, mu, floor):
    """Uncertainty by stepper only, from an empty field. Returns the final value."""
    phone.type_into("#estimate-mu", mu)
    seen = []
    for sel, sign in ((WIDER, 0), (WIDER, 1), (WIDER, 1), (NARROWER, -1), (NARROWER, -1)):
        phone.tap(sel)
        v = number(phone.value("#estimate-sigma"))
        if not checks.that(
            v is not None and v > floor,
            f"{where}: after tap {len(seen) + 1} "
            f"({sel}) the uncertainty field holds "
            f"{phone.value('#estimate-sigma')!r}, expected a number above {floor}",
        ):
            checks.done(phone)
        if sign and seen:
            checks.that(
                (v - seen[-1]) * sign > 0,
                f"{where}: {sel} moved the uncertainty from "
                f"{seen[-1]} to {v}, the wrong way or not at all",
            )
        seen.append(v)
    return seen[-1]


def test_03b_flow_steppers_only(phone, checks):
    where = f"[{phone.name}] question_active normal, steppers"
    open_question(phone, "normal", WIDER, NARROWER)
    sigma = stepper_pass(phone, checks, where, "35", 0)
    check_ready(phone, checks, where, 35 - sigma, 35 + sigma)
    phone.submit()
    checks.that(
        phone.is_saved(),
        f"{where}: no saved state after submit; button reads {phone.text('#submit-btn')!r}",
    )
    check_stored(phone, checks, where, 35, sigma)
    phone.tap(WIDER)
    checks.that(
        phone.is_editable_again(),
        f"{where}: a stepper tap after saving leaves the button at {phone.text('#submit-btn')!r}",
    )
    wider = number(phone.value("#estimate-sigma"))
    phone.submit()
    check_stored(phone, checks, f"{where}, resubmitted", 35, wider)
    # Many taps down must never reach zero or below.
    phone.click_many(NARROWER, 25)
    low = number(phone.value("#estimate-sigma"))
    checks.that(
        low is not None and low > 0,
        f"{where}: after 25 narrower taps the uncertainty "
        f"field holds {phone.value('#estimate-sigma')!r}",
    )
    checks.done(phone)


# --- 4. Negative means ---------------------------------------------------------------


@pytest.mark.parametrize("way", ["toggle", "hyphen", "unicode-minus-and-comma"])
def test_04_negative_mean(phone, checks, way):
    where = f"[{phone.name}] question_active normal, negative by {way}"
    open_question(phone, "normal", SIGN)
    if way == "toggle":
        phone.type_into("#estimate-mu", "12.5")
        phone.tap(SIGN)
        checks.close(number(phone.value("#estimate-mu")), -12.5, f"{where}: field after one toggle")
        phone.tap(SIGN)
        checks.close(number(phone.value("#estimate-mu")), 12.5, f"{where}: field after two toggles")
        phone.tap(SIGN)
    else:
        phone.type_into("#estimate-mu", "-12.5" if way == "hyphen" else "\u221212,5")
    phone.type_into("#estimate-sigma", "4")
    check_ready(phone, checks, where, -16.5, -8.5)
    phone.submit()
    check_stored(phone, checks, where, -12.5, 4)
    phone.wait_phase("question_active", NORMAL_Q)
    checks.close(
        number(phone.value("#estimate-mu")),
        -12.5,
        f"{where}: estimate field after the server re-rendered the form",
    )
    check_ready(phone, checks, f"{where}, re-rendered", -16.5, -8.5)

    phone.go("reveal_answer", NORMAL_Q)
    phone.require('[data-testid="own-estimate"]', phase="reveal_answer")
    own = phone.text('[data-testid="own-estimate"]')
    plain = own.replace("\u2212", "-").replace(",", ".").replace(" ", "")
    checks.that(
        "-12.5" in plain,
        f"[{phone.name}] reveal_answer, negative by {way}: own estimate "
        f"reads {own!r}, expected -12.5 in it",
    )
    checks.done(phone)


# --- 5. Lognormal mode ---------------------------------------------------------------


def test_05a_lognormal_flow(phone, checks):
    where = f"[{phone.name}] question_active lognormal"
    open_question(phone, "lognormal", WIDER, NARROWER, CHIP)
    dist = phone.attr("#estimate-form", "data-dist")
    checks.that(dist == "lognormal", f"{where}: data-dist is {dist!r}")
    checks.that(phone.page.locator(SIGN).count() == 0, f"{where}: a sign toggle is on the page")
    chips = [number(c.get_attribute("data-value")) for c in phone.page.locator(CHIP).all()]
    checks.that(
        len(chips) >= 2 and all(c and c > 1 for c in chips),
        f"{where}: factor chips carry {chips}, expected several numbers above 1",
    )

    phone.type_into("#estimate-mu", "5000")
    for i, value in enumerate(chips):
        phone.page.locator(CHIP).nth(i).tap()
        checks.close(number(phone.value("#estimate-sigma")), value, f"{where}: field after chip")
        check_ready(phone, checks, f"{where}, chip {value}", 5000 / value, 5000 * value)
    phone.shot("question_active-lognormal-typed")
    phone.submit()
    checks.that(phone.is_saved(), f"{where}: button reads {phone.text('#submit-btn')!r}")
    check_stored(phone, checks, where, 5000, chips[-1])
    phone.shot("question_active-lognormal-saved")

    phone.page.locator(CHIP).first.tap()
    checks.that(
        phone.is_editable_again(),
        f"{where}: a chip tap after saving leaves the button at {phone.text('#submit-btn')!r}",
    )
    phone.type_into("#estimate-sigma", "2.5")
    check_ready(phone, checks, f"{where}, typed factor", 2000, 12500)
    phone.submit()
    check_stored(phone, checks, f"{where}, resubmitted", 5000, 2.5)
    checks.done(phone)


def test_05b_lognormal_steppers(phone, checks):
    where = f"[{phone.name}] question_active lognormal, steppers"
    open_question(phone, "lognormal", WIDER, NARROWER)
    factor = stepper_pass(phone, checks, where, "5000", 1)
    check_ready(phone, checks, where, 5000 / factor, 5000 * factor)
    phone.submit()
    check_stored(phone, checks, where, 5000, factor)
    phone.click_many(NARROWER, 25)
    low = number(phone.value("#estimate-sigma"))
    checks.that(
        low is not None and low > 1,
        f"{where}: after 25 narrower taps the factor field "
        f"holds {phone.value('#estimate-sigma')!r}, must stay above 1",
    )
    checks.done(phone)


BAD_LOGNORMAL = [("0", "3"), ("-5", "3"), ("100", "1"), ("100", "0.5")]


def test_05c_lognormal_rejects(phone, checks):
    open_question(phone, "lognormal", "#estimate-error")
    says = (
        "() => { const e = document.querySelector('#estimate-error');"
        " return !!e && e.innerText.trim() !== '' && e.getBoundingClientRect().height > 0; }"
    )
    for mu, factor in BAD_LOGNORMAL:
        where = f"[{phone.name}] question_active lognormal, best guess {mu} factor {factor}"
        phone.type_into("#estimate-mu", mu)
        phone.type_into("#estimate-sigma", factor)
        # The contract does not say if the message comes while typing or on submit: allow both.
        if (
            not phone.eventually(says, timeout=400)
            and phone.page.locator("#submit-btn").is_enabled()
        ):
            phone.tap("#submit-btn")
        checks.that(phone.eventually(says), f"{where}: #estimate-error shows no message")
        if phone.page.locator("#submit-btn").is_enabled():
            phone.tap("#submit-btn")
            phone.page.wait_for_timeout(150)
        checks.that(
            phone.host.stored(phone.nickname) is None,
            f"{where}: accepted, server holds {phone.host.stored(phone.nickname)}",
        )
        state = phone.attr("#answer-preview", "data-state")
        checks.that(state != "ready", f"{where}: preview is {state!r}")
        checks.that(phone.bounds() == (None, None), f"{where}: bounds are {phone.bounds()}")
    phone.shot("question_active-lognormal-error")
    phone.type_into("#estimate-mu", "100")
    phone.type_into("#estimate-sigma", "3")
    where = f"[{phone.name}] question_active lognormal, corrected"
    check_ready(phone, checks, where, 100 / 3, 300)
    checks.that(
        phone.eventually("() => document.querySelector('#estimate-error').innerText.trim() === ''"),
        f"{where}: #estimate-error still reads {phone.text('#estimate-error')!r}",
    )
    phone.submit()
    check_stored(phone, checks, where, 100, 3)
    checks.done(phone)


def test_05d_lognormal_big_numbers(phone, checks):
    where = f"[{phone.name}] question_active lognormal, 8000000000"
    open_question(phone, "lognormal")
    phone.type_into("#estimate-mu", "8000000000")
    phone.type_into("#estimate-sigma", "1000")
    check_ready(phone, checks, where, 8e6, 8e12)
    phone.shot("question_active-lognormal-big")

    def fits(when):
        for sel in ("#estimate-mu", "#answer-range"):
            m = phone.page.evaluate(
                "s => { const e = document.querySelector(s); return [e.scrollWidth, e.clientWidth]; }",
                sel,
            )
            checks.that(
                m[0] <= m[1] + 1,
                f"{where} ({when}): content of {sel} is {m[0]} px wide "
                f"in a {m[1]} px box, so it is clipped",
            )
        sideways(phone, checks, f"{where} ({when})")
        top = phone.page.locator("#estimate-mu").bounding_box()
        end = phone.page.locator("#answer-range").bounding_box()
        height = end["y"] + end["height"] - top["y"]
        checks.that(height <= 260.01, f"{where} ({when}): inputs to 68% line take {height:.1f} px")

    fits("typed")
    phone.submit()
    check_stored(phone, checks, where, 8e9, 1000)
    checks.close(number(phone.value("#estimate-mu")), 8e9, f"{where}: field after re-render")
    fits("after submit")
    checks.done(phone)


# --- 6. Speed ------------------------------------------------------------------------


def answer_once(phone, checks, mode, paced):
    where = f"[{phone.name}] question_active {mode}, first answer"
    open_question(phone, mode, WIDER, CHIP if mode == "lognormal" else WIDER)
    thumb = Thumb(phone, paced)
    thumb.think("best guess")
    thumb.field("#estimate-mu", "1250" if mode == "lognormal" else "125")
    thumb.think("how sure am I")
    thumb.tap(CHIP if mode == "lognormal" else WIDER)
    thumb.tap(WIDER)
    ready = phone.preview_becomes("ready")
    checks.that(
        ready,
        f"{where}: after two taps for the uncertainty the answer is still not valid"
        f" (sigma field {phone.value('#estimate-sigma')!r})",
    )
    sigma = number(phone.value("#estimate-sigma"))
    thumb.think("read the 68% line")
    thumb.tap("#submit-btn")
    saved = phone.is_saved()
    thumb.record(f"{phone.name} {mode}{' paced' if paced else ''}")
    checks.that(saved, f"{where}: no saved state")
    check_stored(phone, checks, where, 1250 if mode == "lognormal" else 125, sigma)
    steps = "; ".join(f"{w} {s:.2f}" for w, s in thumb.log)
    checks.that(
        thumb.modelled < 15, f"{where}: modelled time {thumb.modelled:.2f} s, limit 15 ({steps})"
    )
    print(f"{where}: modelled {thumb.modelled:.2f} s, real scripted {thumb.real:.2f} s")
    return thumb


@pytest.mark.parametrize("mode", MODES)
def test_06a_speed_modelled(phone, checks, mode):
    answer_once(phone, checks, mode, paced=False)
    checks.done(phone)


@pytest.mark.parametrize(
    ("name", "mode"),
    [("ios-iphone-se1-320-dark", "normal"), ("android-galaxy-s9plus-320-light", "lognormal")],
)
def test_06b_speed_in_real_time(open_phone, checks, name, mode):
    """The same script played at the model's pace against the real, unpatched timer."""
    set_duration(ORIGINAL_DURATION)
    phone = open_phone(name)
    thumb = answer_once(phone, checks, mode, paced=True)
    checks.that(
        thumb.real < 20,
        f"[{name}] {mode}: paced run took {thumb.real:.1f} s of real time "
        f"(model {thumb.modelled:.1f} s): the page itself is adding delay",
    )
    checks.done(phone)


# --- 7. Auto-submit at expiry --------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_07_auto_submit(open_phone, host, checks, mode):
    """Six phones in one game, so the (patched, 5 s) timer is waited out once per mode.

    normal: typed, never submitted. lognormal: submitted, then edited, edit not submitted.
    """
    phones = [open_phone(name, f"Player {i}") for i, name in enumerate(PROFILES)]
    set_duration(5)
    index = quiz.MODE_INDEX[mode]
    host.drive_to("question_active", index)
    expected = {}
    for i, phone in enumerate(phones):
        phone.wait_phase("question_active", index)
        mu, sigma = (-20.5 - i, 3.0 + i) if mode == "normal" else (7e9 + i * 1e9, 2.0 + i)
        phone.page.locator(SIGMA).fill(f"{sigma:g}")
        if mode == "lognormal":
            phone.page.locator(MU).fill("123456")
            phone.submit()
            phone.type_into(MU, f"{mu:.0f}")
        else:
            phone.type_into(MU, f"{mu:g}")
        expected[phone.name] = (mu, sigma)
        before = host.stored(phone.nickname)
        want = None if mode == "normal" else (123456.0, sigma)
        checks.that(
            before == want,
            f"[{phone.name}] {mode}: before expiry the server already "
            f"holds {before}, expected {want}",
        )
    deadline = host.state.question_deadline
    left = deadline - time.time()
    assert left > 0.3, f"harness too slow: {left:.1f} s left on the timer after typing"
    # The server keeps accepting for its 3 s of grace, then moves on by itself.
    until = deadline + 2
    while time.time() < until and any(
        host.stored(p.nickname, index) != expected[p.name] for p in phones
    ):
        phones[0].page.wait_for_timeout(50)
    buttons = {}
    for phone in phones:
        # One observation: a single re-submit may flip the button for a moment.
        saw_saved = phone.eventually(
            "() => /saved/i.test(document.querySelector('#submit-btn')?.textContent)", timeout=1000
        )
        text = (
            "Saved"
            if saw_saved
            else phone.page.evaluate(
                "() => document.querySelector('#submit-btn')?.textContent.trim()"
            )
        )
        if host.where == ("question_active", index):
            buttons[phone.name] = text
    for phone in phones:
        where = f"[{phone.name}] {mode}, timer expired"
        got = host.stored(phone.nickname, index)
        checks.that(
            got == expected[phone.name],
            f"{where}: server holds {got}, typed {expected[phone.name]}",
        )
        if phone.name in buttons:
            checks.that(
                re.search("saved", buttons[phone.name] or "", re.IGNORECASE),
                f"{where}: button reads {buttons[phone.name]!r}, expected Saved",
            )
    # Each re-rendered form sees an expired timer too; it must not submit itself again and again.
    # A few in the last 0.1 s are clock rounding at the deadline; a loop sends hundreds.
    phones[0].page.wait_for_timeout(300)
    for phone in phones:
        after = [t for t in phone.posts if t >= deadline - 0.2]
        span = max(after) - min(after) if after else 0
        checks.that(
            1 <= len(after) <= 10,
            f"[{phone.name}] {mode}, timer expired: the phone sent "
            f"{len(after)} submits within {span:.1f} s after expiry, expected about one (limit 10)",
        )
    phones[0].shot(f"question_active-{mode}-auto-submitted")
    print(
        f"auto-submit {mode}: {left:.1f} s were left on the 5 s timer when typing ended; "
        f"button state read on {len(buttons)} phones before the host moved on"
    )
    checks.done(*phones)


# --- 8. Reload parity ----------------------------------------------------------------


def compare_after_reload(screen, checks, label, phase, index, quiet=0.12):
    live = screen.capture(quiet)
    screen.shot(f"{label}")
    screen.page.reload()
    screen.wait_phase(phase, index)
    screen.wait_connected()
    fresh = screen.capture(quiet)
    if live != fresh:
        a, b = (re.sub(r"(?=<)", "\n", x).splitlines() for x in (live, fresh))
        diff = [
            d[:240] for d in difflib.unified_diff(a, b, "live swap", "reload", n=0, lineterm="")
        ]
        checks.that(
            False,
            f"[{screen.name}] {label}: reload differs from the live page:\n    "
            + "\n    ".join(diff[:14]),
        )


@pytest.mark.parametrize("mode", MODES)
def test_08a_reload_parity_phone(phone, checks, mode):
    index = quiz.MODE_INDEX[mode]
    phone.host.add_bots()
    phone.go("question_active", index)
    compare_after_reload(phone, checks, f"question_active-{mode}-empty", "question_active", index)
    phone.host.bots_answer()
    mu, sigma = SAMPLE[mode]
    phone.type_into(MU, mu)
    phone.type_into(SIGMA, sigma)
    phone.submit()
    compare_after_reload(phone, checks, f"question_active-{mode}-saved", "question_active", index)
    for sel, sent in ((MU, mu), (SIGMA, sigma)):
        checks.close(
            number(phone.value(sel)),
            float(sent),
            f"[{phone.name}] question_active {mode}: {sel} after submit and reload",
        )
    for phase in ("show_distribution", "reveal_answer", "question_scores", "leaderboard"):
        phone.go(phase, index)
        compare_after_reload(phone, checks, f"{phase}-{mode}", phase, index)
        sideways(phone, checks, f"[{phone.name}] {phase} {mode}")
    checks.done(phone)


@pytest.mark.parametrize("mode", MODES)
def test_08b_reload_parity_projector(chromium, host, checks, mode):
    index = quiz.MODE_INDEX[mode]
    projector = Projector(chromium[1], host)
    try:
        host.add_bots()
        host.drive_to("question_active", index)
        host.bots_answer()
        for phase in ("show_distribution", "reveal_answer"):
            projector.go(phase, index)
            # The reveal holds up to 1.5 s before its zoom starts: be still for longer than that.
            quiet = 1.7 if phase == "reveal_answer" else 0.5
            compare_after_reload(projector, checks, f"{phase}-{mode}", phase, index, quiet)
        checks.done(projector)
    finally:
        projector.context.close()


def test_08c_parity_harness_sees_changes(open_phone):
    """Guards the harness: the normalisation must not swallow a real difference."""
    phone = open_phone("ios-iphone-se3-375-light")
    phone.go("question_active", NORMAL_Q)
    base = phone.capture()
    assert phone.capture() == base, "two captures of an unchanged page differ"
    for change in (
        "document.querySelector('#submit-btn').disabled = true",
        f"document.querySelector('{MU}').value = '3'",
        "document.querySelector('#estimate-form').dataset.x = '1'",
        "document.querySelector('#main-content h2').textContent += '.'",
    ):
        phone.page.evaluate(change)
        now = phone.page.evaluate(CAPTURE_JS)
        assert now != base, f"harness missed: {change}"
        base = now


# --- 9. Charts -----------------------------------------------------------------------


def check_chart(screen, checks, selector, phase, axis, least_paths):
    where = f"[{screen.name}] {phase}: {selector}"
    chart = screen.chart(selector)
    if not checks.that(chart is not None, f"{where} is not on the page"):
        return
    checks.that(
        chart["axis"] == axis, f"{where} has data-axis={chart['axis']!r}, expected {axis!r}"
    )
    checks.that(
        chart["paths"] >= least_paths,
        f"{where} has {chart['paths']} drawn paths, expected at least {least_paths}",
    )
    checks.that(chart["h"] > 40, f"{where} is only {chart['h']:.0f} px tall")
    bad = re.findall(r'[\w-]+="[^"]{0,30}(?:NaN|Infinity)', chart["html"])
    checks.that(
        not re.search("NaN|Infinity", chart["html"]), f"{where} contains NaN or Infinity: {bad[:3]}"
    )


AXIS = {"normal": "linear", "lognormal": "log"}


def test_09a_charts_phone(phone, checks):
    phone.host.add_bots()
    for mode in MODES:
        index = quiz.MODE_INDEX[mode]
        phone.go("question_active", index)
        phone.host.bots_answer()
        mu, sigma = SAMPLE[mode]
        phone.type_into(MU, mu)
        phone.type_into(SIGMA, sigma)
        phone.submit()
        phone.go("show_distribution", index)
        check_chart(
            phone, checks, "#participant-dist-chart", f"show_distribution {mode}", AXIS[mode], 4
        )
        phone.go("reveal_answer", index)
        where = f"[{phone.name}] reveal_answer {mode}"
        check_chart(
            phone, checks, "#participant-reveal-chart", f"reveal_answer {mode}", AXIS[mode], 4
        )
        for testid in ("own-estimate", "own-points"):
            checks.that(
                phone.page.locator(f'[data-testid="{testid}"]').count() == 1,
                f'{where}: [data-testid="{testid}"] is not on the page',
            )
        if phone.page.locator('[data-testid="own-points"]').count():
            points = phone.host.player(phone.nickname).scores[index]
            text = phone.text('[data-testid="own-points"]')
            shown = re.search(r"\d+(?:[.,]\d+)?", text)
            checks.that(
                shown and abs(number(shown[0]) - points) <= 0.51,
                f"{where}: own points read {text!r}, server has {points:.2f}",
            )
            want = expected_points(index, number(mu), number(sigma))
            checks.that(
                abs(points - want) <= 0.001,
                f"{where}: server has {points:.3f} points for {mu} and {sigma}, "
                f"independent scoring gives {want:.3f}",
            )
        if phone.page.locator('[data-testid="own-estimate"]').count():
            text = phone.text('[data-testid="own-estimate"]')
            digits = re.sub(r"[^\d]", "", text)
            lead = {"normal": "315", "lognormal": "12"}[mode]
            checks.that(
                digits.startswith(lead),
                f"{where}: own estimate reads {text!r}, entered {mu} and {sigma}",
            )
    checks.done(phone)


def test_09b_charts_projector(chromium, host, checks):
    projector = Projector(chromium[1], host)
    try:
        host.add_bots()
        for mode in MODES:
            index = quiz.MODE_INDEX[mode]
            host.drive_to("question_active", index)
            host.bots_answer()
            projector.go("show_distribution", index)
            check_chart(
                projector, checks, "#dist-chart", f"show_distribution {mode}", AXIS[mode], 3
            )
            projector.go("reveal_answer", index)
            projector.capture(quiet=1.7)
            check_chart(projector, checks, "#reveal-chart", f"reveal_answer {mode}", AXIS[mode], 3)
        checks.done(projector)
    finally:
        projector.context.close()


# --- 10. Contrast --------------------------------------------------------------------


def test_10_contrast(phone, checks):
    """Every profile is measured in both colour schemes, not only its own."""
    for mode in MODES:
        open_question(phone, mode)
        enter(phone, mode)
        phone.preview_becomes("ready")

        def measure(targets, when, mode=mode):
            for scheme in ("light", "dark"):
                phone.page.emulate_media(color_scheme=scheme)
                phone.page.wait_for_function(  # colour transitions over
                    "() => document.getAnimations().every(a => a.playState !== 'running')"
                )
                for sel in targets:
                    c = phone.page.evaluate(CONTRAST_JS, sel)
                    if c is None:
                        text = f"[{phone.name}] question_active {mode} {scheme}: no text in {sel}"
                        checks.that(False, text)
                        continue
                    checks.that(
                        c["ratio"] >= 4.5,
                        f"[{phone.name}] question_active {mode} "
                        f"{scheme} ({when}): {sel} has contrast {c['ratio']:.2f}, needs "
                        f"4.5 (text {c['text']!r}, {c['fg']} on {c['bg']})",
                    )

        measure(["#estimate-mu", "#estimate-sigma", "#answer-range", "#submit-btn"], "ready")
        phone.submit()
        phone.is_saved()
        measure(["#submit-btn"], "saved")
    checks.done(phone)


# --- 11. Practice question -----------------------------------------------------------


def test_11_practice_question(phone, checks):
    main = "#main-content"
    row = re.compile(rf"{phone.nickname}\s+([\d\s.,]*\d)")

    def standing(where):
        found = row.search(phone.page.inner_text(main).replace("\u202f", ""))
        checks.that(found is not None, f"{where}: {phone.nickname} is not in the standings")
        return number(found[1]) if found else None

    phone.go("question_active", PRACTICE)
    text = phone.text(main)
    where = f"[{phone.name}] question_active practice"
    checks.that(
        "Practice" in text and "Question 1" not in text,
        f"{where}: heading reads {text[:70]!r}, expected 'Practice', not 'Question 1'",
    )
    phone.shot("question_active-practice")
    phone.type_into(MU, "206")
    phone.type_into(SIGMA, "10")
    phone.submit()
    phone.go("reveal_answer", PRACTICE)
    phone.host.drive_to("question_active", NORMAL_Q)
    phone.wait_phase("question_active", NORMAL_Q)
    text = phone.text(main)
    checks.that(
        "Question 1" in text and "Question 2" not in text,
        f"[{phone.name}] question_active, first real question: heading reads "
        f"{text[:70]!r}, expected 'Question 1'",
    )
    phone.type_into(MU, "-30")
    phone.type_into(SIGMA, "8")
    phone.submit()
    phone.go("leaderboard", NORMAL_Q)
    where = f"[{phone.name}] leaderboard after the first real question"
    practice = phone.host.player(phone.nickname).scores.get(PRACTICE)
    real = phone.host.player(phone.nickname).scores[NORMAL_Q]
    shown = standing(where)
    if shown is not None:
        checks.that(
            abs(shown - real) <= 0.06,
            f"{where}: total reads {shown}, expected only the "
            f"real question's {real:.1f} (practice earned {practice})",
        )
    checks.done(phone)

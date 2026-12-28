# Held-out browser checks of the phone answer flow

Written without sight of the implementation and kept away from the builders until the build
passed. Not part of `pytest tests/`; CI does not run them.

## Run

From the root of the checkout under test:

    QUIZMASTER_PASS=test uv run --python 3.14 --with playwright==1.63.0 pytest checks/heldout/browser -q

About 3.5 minutes on 4 cores for a passing build. Add `-rP` to see the speed and auto-submit
figures. For a quicker run (about a minute and a half) use
`uv run --python 3.14 --with playwright==1.63.0 --with pytest-xdist pytest <dir> -q -n 3`.
One phone only: `-k se1`.

Outputs: `shots/<profile>--<phase>-<mode>-<state>.png` (overwritten on each run, never deleted)
and `timings.jsonl` (speed runs, step by step).

## Limits

- **Chromium only.** The three "iOS Safari" profiles are Chromium with an iPhone's viewport, user
  agent, pixel ratio, touch and colour scheme. WebKit is not exercised, nor is real Android Chrome.
- **No soft keyboard.** Key presses are injected. "Above the keyboard" is checked by the contract's
  260 px rule and by an assumed 260 px keypad in the pacing model, not by an open keypad. iOS focus
  zoom is checked only through the 16 px font-size rule.
- `QUESTION_DURATION_SECONDS` is patched in `bayesian_quiz.state` **and** `bayesian_quiz.app` (and
  any other app module that imports it by name): 90 s for ordinary tests, 5 s for auto-submit,
  the app's own value (30 s) for the two real-time speed runs. Grace stays at 3 s.
- The server runs in the test process, so stored answers and points are read from
  `bayesian_quiz.state.games`; everything a player or host does goes over HTTP.
- Tailwind, htmx and the fonts come from their CDNs once, then from `.cdn_cache/`. The first run
  needs network access.
- The projector is measured at 1280 x 720.

## Profiles

| Name | Playwright descriptor | Viewport | Scheme |
| --- | --- | --- | --- |
| ios-iphone-se1-320-dark | iPhone SE | 320 x 568 | dark |
| ios-iphone-se3-375-light | iPhone SE (3rd gen) | 375 x 667 | light |
| ios-iphone-15-pro-max-430-dark | iPhone 15 Pro Max | 430 x 739 | dark |
| android-galaxy-s9plus-320-light | Galaxy S9+ | 320 x 658 | light |
| android-galaxy-s24-360-dark | Galaxy S24 | 360 x 780 | dark |
| android-pixel-7-412-light | Pixel 7 | 412 x 839 | light |

## Checks

Failures are collected, so one failing test lists every offender with profile, phase and value.
Every test also fails on an uncaught JavaScript error in the page. The one exception is Chromium's
"Transition was skipped/aborted", which it reports when the host clicks on during a projector
cross-fade (the old projector does this too).

- **01_02** Empty, filled in and after submit, in both modes: every visible control in
  `#main-content` is at least 44 x 44 px (tolerance 0.01). Controls are found by tag, role, tabindex,
  htmx attributes *and* by recorded click/touch/pointer listeners. A plain label is not counted as a
  control. No range slider. Top of `#estimate-mu` to bottom of `#answer-range` at most 260 px; page
  and elements no wider than the viewport; both inputs at least 16 px font.
- **03a** Normal, typed: preview empty, then ready with a drawn path; bounds are mu -/+ sigma (1e-9
  relative); "68%"; submit, saved and disabled button, edit, active button, resubmit; stored values.
- **03b** Normal, steppers from an empty field: positive, moves the right way, saves, a stepper tap
  re-enables the button, 25 taps narrower never reach 0.
- **04** Negative mean by sign toggle (one, two and three taps), "-12.5", and U+2212 with a decimal
  comma: in the field, on the server, in the re-rendered form, on the reveal.
- **05a-d** Lognormal: `data-dist`, no sign toggle, each chip fills the factor, typed factor,
  steppers (always above 1), bounds mu / f and mu * f; best guess 0 or -5 and factor 1 or 0.5 show a
  message, are not ready and are not stored, then recover; 8000000000 with factor 1000 is neither
  clipped nor overflowing, before and after submit.
- **06a** Modelled first answer under 15 s. **06b** Two 320 px phones play the same script at the
  model's pace against the real 30 s timer; under 20 s of real time.
- **07** Six phones in one game per mode. normal: typed, never submitted. lognormal: submitted, then
  edited, edit not submitted. The last typed values are stored at expiry, the button reads Saved
  (only judged while the phase is still open), and each phone sends at most 10 submits around
  expiry (one is ideal; clock rounding at the deadline can add a few within 0.1 s, a loop sends
  hundreds). That last limit is **stricter than the contract's words**: see "Known on the old screen".
- **08a/b** Reload parity, below. **08c** proves the harness notices small changes.
- **09a/b** `data-axis`, drawn paths (own curve and crowd), no NaN or Infinity, for both modes, on
  phone and projector; own estimate and own points on the phone reveal. The points shown must match
  the server's, and the server's must match the harness's own integration of the published rule to
  0.001: natural units for the normal question, the log scale for the lognormal one, whose Scale in
  `heldout_quiz.py` is a factor (10).
- **10** Contrast at least 4.5:1 in both schemes on every profile, for both inputs, the 68% line and
  the submit button. The **disabled "Saved" button is included**; WCAG exempts disabled controls, but
  "Saved" is information the player needs. Those failures say `(saved)`.
- **11** Practice: labelled Practice, next question is Question 1, its points are not in the
  leaderboard total.

## Pacing model (06)

A keystroke-level model (Card, Moran and Newell), slowed for one careful thumb. Times in seconds:

| Step | Time | Why |
| --- | --- | --- |
| Think, before each field or group and before submit | 1.35 | KLM operator M |
| Tap a control | 1.10 | KLM operator P (pointing), taken as reach plus tap |
| Keypad digit | 0.50 | KLM K for typing random characters; about half speed for a thumb |
| Keyboard opens | 0.50 | assumed |
| Scroll | 1.60 | P plus settling; charged only when a control cannot share the space above a 260 px keypad with the estimate field |

The script: think, tap the estimate, 3 or 4 digits, think, two taps for the uncertainty (always the
upper end of "one or two"; lognormal uses a chip and a stepper), read the 68% line, tap submit.
Reading the question is not included. If two taps do not give a valid answer, the check fails. With
no scrolling this comes to 10.45 s (3 digits) or 10.95 s (4 digits); every forced scroll adds 1.6 s.
So the number mostly tests that two taps suffice and that the controls are close together.

## Reload-parity normalisation (complete list)

Compared: `innerHTML` of `#main-content` plus the live value and disabled state of every form
control, as built by the live swap and again after a reload. Phases: question_active empty and after
submit, show_distribution, reveal_answer, question_scores, leaderboard, for a normal and a lognormal
question; projector at show_distribution and reveal_answer.

1. The text of `#participant-countdown` / `#projector-countdown` is replaced (its classes are not).
2. The attribute `data-server-now` is removed.
3. Whitespace at the very start and end of the container is trimmed.

Each rule was switched off in turn on the old screen and parity then failed, so each is needed.
Removing htmx classes turned out not to be needed and is not done. Instead of normalising animation,
the harness waits until no htmx class is left, fonts are loaded and the markup has been still for
0.12 s (phone), 0.5 s (projector) or 1.7 s (projector reveal, which holds before it zooms).
Focus and scroll position are not compared. An inline preview animation that pauses for longer than
0.12 s would need a longer wait: raise `quiet` in `Screen.capture`.

## Calibration

- **Old screen** (commit 08a0e72): 15 pass, 101 fail. Passing: all 12 phone and 2 projector parity
  tests and the harness guard. 86 fail with "missing from the page"; charts fail on `data-axis` and
  the reveal test ids; practice fails because that commit has no practice questions; auto-submit
  stores the right values but fails on repeated submits.
- **Throwaway reference screen**, written from the contract alone on commit 53e7f40 and not kept in
  the repository: everything passed, so no check was impossible to meet. It was a test fixture, not
  a design. Its chart was only labelled "log", not drawn on a log axis: these checks
  read `data-axis`, they do not verify the axis arithmetic.
- **Mutant of that screen** with nine planted faults (40 px button, tall preview, pale Saved button,
  wrong lower bound, missing test id, unstable attribute, factor 1 accepted, submit loop, practice
  points counted): all nine reported.

These three runs predate log-scale scoring and the check of the server's points in 09. That check
was tried separately: it fails when lognormal points are computed in natural units.

## Known on the old screen

When the timer ends, each re-rendered form sees an expired timer and submits itself again until the
phase changes. One phone alone sent 610 submits in the 3 s of grace; six phones sent about 115 to
150 each.

# Answer screen try-out

A static page on which the organiser can play the phone answer screen without a
deployed app, answer what is still open, see what is decided, and see where the
work stands.
It is published as a claude.ai artifact; nothing here is served by the app.

## Rebuild

From the repository root:

```
QUIZMASTER_PASS=test uv run --python 3.14 python tools/tryit/build.py
```

This writes `tools/tryit/dist/` (git-ignored): `index.html` plus the scripts it
loads by relative path, and `status.json`. Publish every file in that folder.
The build needs `node` on the path, for the checks below.

Rebuild whenever the participant template, `answer-input.js`, `dist-chart.js`,
the scoring or the number formatting changes. The build stops with a message
rather than write a page that disagrees with the app.

## What is real

- **The markup.** `build.py` runs the app in-process (FastAPI `TestClient`, the
  four demo questions in `QUIZ_TRYIT`: the practice question and the Intel 4004
  question are read from `quizzes/sample.txt`), registers a player and 40 simulated
  ones, plays every question and stores the participant fragments the app's own
  Jinja template renders: lobby, answer screen, saved answer screen, reveal,
  reveal with no answer, and the four wordings of the practice panel. They sit in
  the page as `<template>` elements.
- **The behaviour.** `answer-input.js` and `dist-chart.js` are copied byte for
  byte (the build checks). htmx 2.0.4, the Tailwind browser build and the fonts
  are the ones `base.html` loads, with Tailwind pinned to the exact version the
  app's `@4` resolves to today (`TAILWIND_PIN` in `build.py`).
- **The styles.** The `<style>` blocks of `base.html` and `participant.html`,
  with one change: what they set on `body` is set on `#tryit-screen`.
- **The countdown, the 68% line, the curve, the steppers, the chips, submit,
  edit, auto-submit at expiry.** All of it is the app's script, driven by real
  htmx requests and events.
- **The refusal messages.** Read from the real `/api/estimate` at build time.
- **The inline scripts of the fragments.** Their statements are copied into
  `fragment-scripts.js` and run after each swap, because a published page cannot
  count on creating inline scripts (`htmx-config` turns `allowScriptTags` off).

## What stands in

- **The server** (`demo.js`). htmx's `XMLHttpRequest` is answered in the page
  for `GET /fragments/participant` and `POST /api/estimate`. The stand-in keeps
  one player's game, checks an answer in the app's order (read the numbers,
  phase, clock, then the estimate) and fills the stored fragments with the
  player's numbers.
- **The app's Python** (`app-port.js`, `crps.js`): reading and refusing numbers,
  `_fmt_input`, `_fmt_compact`, `_fmt_estimate`, the practice panel's choice of
  wording, and the scoring rule `points_estimate` in both modes (a log-normal
  question is scored on the log scale and its `Scale` is a factor). The build
  runs them in node against the Python on about 3 200 cases and refuses to build
  if any text differs or any score differs by more than 0.05 points. It also
  refuses if a demo question's `Scale` puts the checker's well-informed player
  outside 60 to 90 points.
- **The host.** Picking a question starts it; "Skip the timer" gives the
  countdown a deadline of now; the reveal follows two seconds after the timer
  ends. The demo goes from the answer screen straight to the reveal: the
  "everyone's answers" screen, the scores and the leaderboard are not in it.
- **The room.** 40 answers per question from the model in `room.py`, drawn once
  at build time (fixed seed) and submitted through the real endpoint.
- **A reload.** "Reload this screen" renders the current state into the page as
  a page load would; the browser's own reload restarts the demo.
- **No SSE.** A phase change is the same `phase_changed` event on `#sse`, raised
  by `demo.js` instead of an `EventSource`.

## The asks, and where the answers go

`asks.js` saves with the artifact `db` capability (`await claude.use("db")`).
The artifact must declare `capabilities: {db: {}}`. One document per part, in the
collection `answers`, written only when its Save button is tapped:

| Document | Fields |
| --- | --- |
| `answers/phone-test` | `oneThumb` (yes / mostly / no), `keyboardHidSomething` (yes / no), `keyboardHidWhat`, `decimalComma` and `plusMinusButton` (yes / no / not tried), `confusing` |
| `answers/lognormal-questions` | `questions` (one per line) |
| `answers/practice-wording` | `choice` (stadium / piano / football / own), `choiceText` (the question in words), `ownQuestion`, `coachingLine` (empty keeps the current line) |
| `answers/low-guess-scoring` | `choice` (leave / log-scale), `choiceText`, `note` |
| `answers/second-look` | `pointsMakeSense` (yes / no / not sure), `note` |

Every document also has `schema: 1` and `savedAt` (ISO 8601, UTC). An unanswered
field is an empty string.

Without a database (`claude` missing, `use` returning null, or no answer within
ten seconds) the answers stay in `localStorage` as a draft and "Copy my answers"
gives them as plain text.

### Open and decided

The page shows the open asks first (`second-look`, `lognormal-questions`) and
then a "Decided" list. To move a part to that list, wrap its form in a
`<li class="decided" id="decided-<document>">` in `page.html`, as the three there
are: a line stating the decision, the "Change my answer" button, and the form
with `hidden`. `data-decided` on the `<li>` holds the answer the line describes,
in the document's field names. When the stored answer differs from it, the row
says "Changed since"; a part with an unsaved edit opens by itself. Document ids
and field names never change, so earlier answers keep loading.

The before-and-after table under D is worked out at build time: "Before" by the
closed-form log-normal CRPS that `scoring.py` keeps, at the sample question's
old `Scale` (`OLD_SAMPLE_SCALE` in `build.py`), "Now" by `points_estimate`.

## Status

The status section is drawn from `status.json`, which is embedded at build time
and also fetched from beside the page, so republishing that one file updates
the page. `state` is `met`, `in-progress` or `not-met`; `updated` is the stamp
shown under the list.

## Files

| File | What it is |
| --- | --- |
| `build.py` | Captures the fragments, checks the ports, writes `dist/` |
| `page.html` | The page, with `[[MARKERS]]` the build fills |
| `demo.js` | Stand-in server and host |
| `asks.js` | The asks, the Decided list, saving, copy, status |
| `app-port.js`, `crps.js` | The app's Python in JavaScript, checked at build |
| `check-port.js` | Node runner the build uses for those checks |
| `status.json` | Facts for the status section |

# Bayesian Quiz

A real-time pub quiz app for data scientists where participants estimate answers with uncertainty. Instead of just guessing a number, players provide a probability distribution (mean + standard deviation, or on a log-normal question a best guess + a "times or divide by" factor), and scoring rewards both accuracy and well-calibrated confidence.

## Concept

Traditional pub quizzes reward the closest guess. This quiz rewards **calibrated uncertainty** — if you're unsure, say so with a wider σ. If you're confident, a tight σ will score better *if* you're right, but penalize overconfidence if you're wrong.

**Target audience**: Data scientists, statisticians, ML engineers — people who appreciate proper scoring rules and probability distributions.

**Vibe**: Fun first, but the fun has a mathematical dimension. Statistical in-jokes welcome.

## Scoring

We use **CRPS (Continuous Ranked Probability Score)** to evaluate probabilistic predictions. Lower CRPS is better (like a loss function), so we invert/transform it to points where higher is better.

For a predicted distribution and true value y:
- Being close to y is good
- Having appropriate σ is good (not too wide, not too narrow)
- Overconfidence (small σ, wrong μ) is heavily penalized

Points are normalized per-question since different questions have different units/scales.

On a normal question the conversion formula is `points = 100 * exp(-CRPS / scale)` where `scale` is a per-question parameter (default 10.0) chosen to match the question's natural units.

Log-normal questions are scored on the log scale: the CRPS is the normal one for ln(best guess) and ln(factor) at ln(answer), and `points = 100 * exp(-CRPS / ln(scale))`. There `scale` is a "times or divide by" factor and must be more than 1 (default 10: being out by a factor of ten is one unit of error). A guess k times too high and one k times too low score the same, and the unit and the size of the answer make no difference.

Every estimate becomes points through `scoring.points_estimate`. The closed-form log-normal CRPS in the question's own units (`crps_lognormal`) is kept but no longer used for points.

## Distribution Types

Chosen per question:

- **Normal** (default): participants input μ (estimate) and σ (uncertainty).
- **Log-normal**, for strictly positive quantities whose plausible guesses span orders of magnitude: participants input a best guess (the median) and a "times or divide by" factor > 1. The 68% range is best guess ÷ factor to best guess × factor. `Scale` is a factor there too. In the code and on the wire the fields are still `mu` and `sigma`.

Any further type must remain mobile-friendly — complex distribution inputs would hurt UX.

## Three User Types

### 1. Quizmaster
The host who runs the quiz. Controls the flow, entertains participants.

**Happy path**: Just click through — advance question → show distribution → reveal answer → show leaderboard → next question.

**Interface**: Dark mode control panel. Shows current state, answer counts, timer, correct answers (hidden from projector). Minimal cognitive load during the event.

### 2. Projector
The shared display everyone sees. Connected to a projector/large screen.

**Interface**: Light mode (better for projectors). Large text, high contrast. Shows:
- Welcome screen with QR code to join
- Current question with countdown timer
- Aggregate distribution of all guesses
- Correct answer reveal with fun facts
- Leaderboard

**No sensitive info**: Never shows correct answers until revealed.

### 3. Participant
Players on their phones.

**Interface**: Adaptive light/dark mode (user choice). Mobile-first. Shows:
- Registration (pick a nickname)
- Current question with two text fields read as one phrase: "35 ± 5", or "5000 ×÷ 3" on a log-normal question
- Live preview of their distribution
- Their results compared to correct answer
- Their position on leaderboard
- Winner celebration for top 3

## State Machine

```
LOBBY → INTRO → [QUESTION_INTRO →] QUESTION_ACTIVE → SHOW_DISTRIBUTION → REVEAL_ANSWER → QUESTION_SCORES → LEADERBOARD → (next question or END)
```

1. **LOBBY**: QR code displayed, players join, quizmaster waits for enough players
2. **INTRO**: 4 slides (skippable): the answer phrase (best guess ± give or take), how width affects points, "times or divide by" questions, and how to play with the practice round. A quiz with no log-normal question skips the third, so it has 3
3. **QUESTION_INTRO** (optional): If the question has an `Intro` field, show context on projector before timer starts
4. **QUESTION_ACTIVE**: Question displayed, 30-second countdown; players submit estimates; 3-second grace period after timer expires
5. **SHOW_DISTRIBUTION**: Timer ended, show aggregate of all guesses (correct answer still hidden)
6. **REVEAL_ANSWER**: Show correct answer, fun fact
7. **QUESTION_SCORES**: Show per-question top scorers
8. **LEADERBOARD**: Show cumulative standings
9. Repeat from step 3, or if last question → final leaderboard + prize announcement

**Practice questions** (`Practice: yes`) are scored and shown like any other, but never count in the standings, and the leaderboard is skipped after them. They are labelled "Practice"; "Question N" counts only the others.

## Sample Questions

- "How many years old is Python today?" (fractional years from first public release)
- "How many projects does NumFocus sponsor?"
- "How many gigawatt-hours of electrical storage was built in the EU-27 in 2024?"
- "What is the mass of the Higgs boson in GeV?"
- "How many contributors does scikit-learn have on GitHub?"

Questions should have:
- A definitive numerical answer
- Interesting trivia potential
- Relevance to the data science community
- Varied scales (some small numbers, some large)

## Design Principles

### Visual
- **Projector**: Light mode, clean whites and grays, subtle shadows, high contrast for readability
- **Participant**: User-selectable light/dark mode, mobile-optimized touch targets
- **Quizmaster**: Dark mode, information-dense but scannable

### Typography
- Display font: Space Grotesk (modern, geometric)
- Monospace: JetBrains Mono (for numbers, code-like elements)
- Mathematical notation as decorative elements (formulas in corners)

### Color
- Primary: Indigo (#6366f1 / #4f46e5)
- Secondary: Purple (#8b5cf6 / #7c3aed)
- Accent: Cyan (#06b6d4 / #0891b2)
- Success: Emerald (#10b981 / #059669)
- Warning: Amber (#f59e0b / #d97706)
- Danger: Red (#ef4444 / #dc2626)

### Data Visualization
- Gaussian curves rendered as SVG paths
- Distribution previews update live as user adjusts σ
- Aggregate distributions show individual guess markers
- Clear visual comparison between guess and correct answer

### UX
- Two text fields read as one phrase (best guess ± give or take, or best guess ×÷ factor)
- Narrower / wider buttons: σ steps along a 1-2-5 ladder, the factor along a similar fixed ladder (1.5, 2, 3, 5, 10, …)
- Quick chips for the factor (×÷2, ×÷3, ×÷10) on log-normal questions
- No slider: a fixed range cannot suit answers from fractions to billions (one was built and removed in February 2026)
- Live curve, and 68% confidence interval displayed ("68% chance between X and Y")
- Minimal steps to submit — don't make people think during countdown
- Celebration moments for winners (confetti, animations)

## Technical Notes

### Real-time Communication
Server-Sent Events (SSE) for pushing state changes to all clients. Simpler than WebSockets for this unidirectional broadcast pattern.

Use HTMX to replace parts of the page from fragments sent in SSE. **Use HTMX 2.0.4** — HTMX 4.x has a known SSE parser bug that breaks fragment swaps.

The user may reload the page at any time (e.g. if they suspect their SSE connection is down) and the page must show the exact same contents as if built through the SSE replacements.

### State Sync
All clients should see the same state. Quizmaster actions trigger state transitions that broadcast to projector and all participants. Max 500 concurrent SSE subscribers per game.

### Session Management
Participants are identified by a UUID stored in an httponly, SameSite=lax cookie. No login required — just pick a nickname.

### Nickname Sanitization
- NFKC Unicode normalization (collapses fullwidth chars, ligatures)
- Strip Cf category (invisible format characters: zero-width, RTL marks)
- Collapse whitespace; 64-char limit
- Case-insensitive duplicate checking

### Deployment
Environment variables:
- `QUIZMASTER_PASS` / `QUIZMASTER_PASS_FILE` — HTTP basic auth password for quizmaster. Exactly one is required; `_FILE` reads the password from a path (used by the systemd-creds setup on exe.dev).
- `QUIZMASTER_USER` (default: `quizmaster`) — HTTP basic auth username
- `JOIN_DOMAIN` (default: `pydata.win`) — domain shown in QR code on projector

Run locally with: `uv run bayesian-quiz` (or `just dev`); the Procfile runs `uv run uvicorn bayesian_quiz.app:app`.

#### Production: exe.dev
The production deploy lives on a single [exe.dev](https://exe.dev) VM (`pydata-win`, fronted by exe.dev's HTTPS proxy at `pydata-win.exe.xyz`, with `pydata.win` aliased to it). The app runs as a `bayesian-quiz` systemd unit on port 8000.

The quizmaster password is stored as a host-bound `systemd-creds`-encrypted file at `/etc/credstore.encrypted/quizmaster_pass`, loaded into the unit via `LoadCredentialEncrypted=` and surfaced to the app as `QUIZMASTER_PASS_FILE`. The plaintext is encrypted *on the VM* and never lands in exe.dev's stored setup script.

All operations go through `just exe-*` recipes (see `Justfile` and `deploy/README.md`):

| Goal | Command |
| --- | --- |
| First-time deploy | `QUIZMASTER_PASS=… just exe-deploy` |
| Pull latest `master` and restart | `just exe-update` |
| Upload a quiz file (no restart needed) | `just exe-quiz <slug>` |
| Rotate the quizmaster password | `QUIZMASTER_PASS=… just exe-set-pass` |
| Tail logs | `just exe-logs` |
| Open a shell on the VM | `just exe-ssh` |

Override the VM name with `EXE_VM=<name>` (default `pydata-win`). The Justfile derives the GitHub clone URL from `git remote get-url origin`, so a fork's `just exe-deploy` clones the fork.

There is no git-push-to-deploy — code changes ship via `just exe-update`, which SSHes in and `git pull`s.

### Mobile Considerations
- Large touch targets (44px minimum)
- No hover states relied upon
- Number inputs are `type="text"` with `inputmode="decimal"`, parsed leniently: decimal comma, spaces, Unicode minus
- A sign-toggle button on normal questions, because the iPhone decimal keypad has no minus key
- Viewport-aware layouts

## File Structure

```
src/bayesian_quiz/
├── app.py                   # FastAPI routes, SSE endpoints, session handling
├── state.py                 # GameManager, GamePhase state machine, estimate storage
├── scoring.py               # CRPS math
├── questions.py             # RFC 822-style quiz file parser
├── check.py                 # `bayesian-quiz-check` / `just check-quiz`: lint a quiz file
├── room.py                  # Simulated room: suggests Scale from a well-informed sigma
├── static/
│   ├── answer-input.js      # Phone answer screen: parsing, steppers, live preview
│   └── dist-chart.js        # SVG curves; log axis for log-normal questions
└── templates/
    ├── base.html            # Jinja2 base (HTMX, Tailwind, fonts)
    ├── index.html           # Quiz slug entry
    ├── participant.html     # Player page (adaptive light/dark)
    ├── projector.html       # Projector display (light mode, View Transitions)
    ├── quizmaster.html      # Control panel (dark mode)
    ├── control_pick.html    # Quiz selection
    └── fragments/           # HTMX partial responses for SSE swaps
        ├── participant.html
        ├── projector.html
        ├── quizmaster.html
        ├── intro_shared.html  # Intro slides: titles, host cues, examples, server-drawn curves
        └── nickname_arena.html

quizzes/
├── sample.txt               # RFC 822-style question file
└── fetch/                   # Fetch scripts for answers that change (helper: quizfetch.py)

tools/
├── bank.py                  # Question-bank pipeline: drafts → blind check → panel → Scale
├── prompts/                 # Writer, checker and panelist briefs for subagents
├── tryit/                   # Try-it-yourself tooling for the answer screen
└── page/                    # Organiser page: browse, pick, export

bank/                        # Private question bank (git-ignored: it holds answers)

tests/                       # 700+ tests (pytest)
simulate_players.py          # Load testing (up to 150 concurrent players)
```

### Quiz File Format

Questions use an RFC 822-style text format with blank-line separators:

```
Question: How many years old is Python today?
Answer: 34.0
Unit: years
Scale: 10.0
Factoid: Python was conceived in the late 1980s by Guido van Rossum.

Intro: Some context shown on the projector before the timer starts.
Question: What is the mass of the Higgs boson in GeV?
Answer: 125.25
Unit: GeV
Scale: 5.0
Factoid: Discovered at CERN in 2012.
```

Two optional fields change how a question is played:

```
Practice: yes
Distribution: lognormal
Question: How many transistors did the Intel 4004 have?
Answer: 2300
Unit: transistors
Sigma: 3
Scale: 5
```

`Distribution: lognormal` needs a positive `Answer`; the checker's `Sigma` is then the well-informed player's "times or divide by" factor, not a standard deviation, and `Scale` is a factor too, which must be more than 1. `Practice: yes` marks a warm-up that never counts.

`Scale` controls CRPS normalization — set it so a well-informed player scores 60 to 90 points (`just check-quiz <slug> -v` simulates a room from an optional `Sigma` field).
Unknown fields are ignored by the app; the checker understands `Sigma`, `Source`, `As-Of`, `Tolerance` and `Fetch` (a script that prints today's answer).
`Intro` (optional) displays context on the projector before the question timer starts.

## Future Ideas

- More distribution types (beta, etc.)
- Team mode
- Custom question sets / JSON import
- Historical score tracking
- "Wisdom of the crowd" — show how group median compares to correct answer
- Calibration stats — are participants generally overconfident or underconfident?

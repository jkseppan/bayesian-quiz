[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.14+](https://img.shields.io/badge/python-3.14+-blue.svg)](https://www.python.org/downloads/)
[![Vibe-coded](https://img.shields.io/badge/Vibe-coded-c15f3c?logo=Claude&labelColor=f4f3ee)](https://x.com/i/trending/2006300642797625572)
<a href="https://railway.com/deploy/bayesian-quiz?referralCode=TDYt-6"><img src="https://railway.com/button.svg" height="28" align="right" alt="Deploy on Railway"></a>

# Bayesian Quiz

A real-time pub quiz for data scientists where players estimate numerical answers with uncertainty. Instead of just guessing a number, players submit a mean (μ) and standard deviation (σ) — or, on log-normal questions, a best guess and a "times or divide by" factor. Scoring rewards **calibrated confidence** using the Continuous Ranked Probability Score (CRPS) — being right matters, but so does knowing how sure you are.

---

It's like a normal pub quiz:

![Question on the projector with countdown timer](doc/question.png)

But players give both their guess and a standard deviation:

![Two input fields, mean and deviation](doc/user.png)

Once the time is up, see what the crowd thinks...

![Aggregate of all player distributions](doc/distributions.png)

and what the correct answer is:

![Correct answer revealed](doc/correct.png)

---

## Prerequisites

- Python 3.14+
- [uv](https://docs.astral.sh/uv/)

## Quick start

```sh
git clone <this repo>
cd bayesian-quiz

export QUIZMASTER_PASS=trustno1
uv run bayesian-quiz
```

Open these in a browser:

| URL | Who |
|-----|-----|
| <http://localhost:8000/control> | Quizmaster |
| <http://localhost:8000/projector?sample> | Projector |
| <http://localhost:8000/play?sample> | Players |

The sample quiz (`quizzes/sample.txt`) is included.

## Write your own quiz

Create a file in the `quizzes/` directory, e.g. `quizzes/myquiz.txt`.
The quiz code will be `myquiz`. For a sample, see `quizzes/sample.txt`.

Questions are defined in a vaguely rfc822-like format, separated by blank lines. Fields:

| Field | Required | Description |
|-------|----------|-------------|
| `Intro` | no | Text shown on the screen before the question itself |
| `Question` | yes | The question text shown to players |
| `Answer` | yes | The correct numerical answer |
| `Unit` | yes | Unit label shown on the answer (e.g. `years`, `GeV`) |
| `Scale` | yes | How forgiving the scoring is (`lognormal`: a factor, more than 1) — see below |
| `Factoid` | no | Fun fact revealed after the answer |
| `Distribution` | no | `lognormal` for a positive quantity whose guesses span orders of magnitude: players give a best guess and a "times or divide by" factor (3 means within a factor of 3). Default: `normal` |
| `Practice` | no | `yes` for a warm-up: scored and shown, but never in the standings, and no leaderboard after it |

### Mini-markup in question text

Question, Factoid, and Intro fields support a small subset of markup:

| Syntax | Result |
|--------|--------|
| `*text*` | Italic |
| `` `text` `` | Inline code |
| `<br>` | Line break |
| `\*` | Literal asterisk |

### Choosing Scale

`Scale` controls how harshly scores are penalized for being far off: `points = 100 * exp(-CRPS / Scale)`. On a normal question CRPS and `Scale` are in the question's own units.

On a `lognormal` question the scoring works on the log scale, and `Scale` is a "times or divide by" factor, more than 1: `points = 100 * exp(-CRPS / ln(Scale))`, where the CRPS compares the logarithms of the guess and the answer. `Scale: 10` reads "being out by a factor of ten is one unit of error". A guess ten times too high and one ten times too low score the same, and it makes no difference whether the answer is in the thousands or the billions.

Set it from what a *well-informed* player in the room would answer, not by feel. Estimate that player's standard deviation (how far off would a thoughtful person who knows the field typically be?) and write it in the file as `Sigma` (on a `lognormal` question, their "times or divide by" factor). The checker then plays the question in a simulated room and tells you whether `Scale` fits:

```sh
just check-quiz myquiz -v
```

The simulated room (`src/bayesian_quiz/room.py`) has three kinds of player: well-informed (error about `Sigma`, honest about it), typical (2.5 times further off, somewhat overconfident) and guessing (6 times further off, overconfident). A good `Scale` gives the median well-informed player 60 to 90 points; the checker suggests the round number that gives about 75. With that, typical players land around 50 and guessers around 20, so knowledge shows on the leaderboard without anyone scoring zero all night. As a rule of thumb, on a normal question this comes out at about 1.6 times `Sigma`; on a `lognormal` one a `Sigma` of 2 goes with `Scale: 3`, 3 with 5, 5 with 10 and 10 with 30.

A simulated room gives a first `Scale`. The real test is a real room: if the best players of the night sat well below 60 on a question, its `Sigma` was too small.

Keep the numbers comfortable: players type them against the clock, and score tables show values above 1 with one decimal. Ask for percent instead of a fraction, milliseconds instead of seconds, so that `Scale` is at least about 1. (On a `lognormal` question `Scale` is a factor and says nothing about the size of the numbers.)

### Good questions

- Have one definitive numerical answer that a stranger can reproduce from a primary source or by running code. Say according to whom, as of when, which version, in which unit.
- Can be *estimated*, not only recalled: the best ones nobody knows, but a thoughtful person can reason towards them, and the truth is a little surprising. Avoid anything a phone search answers in five seconds.
- Stand alone: the `Intro` is gone when the timer starts, so the `Question` must not say "that limit" or "this dataset".
- Are readable in about eight seconds (the checker warns above 220 characters).
- Fit their distribution: on a normal question plausible guesses are within about a factor of three of the truth. If they would span orders of magnitude, use `Distribution: lognormal`, or ask for a ratio, a share or a per-person figure.
- Close the pedant's exits: "how many times as large" (not "times larger"), "one-sided", "first file uploaded in 2022" (not "released in 2022").
- Come with a factoid that adds something beyond the answer.

### Notes for the organiser

The app reads the fields above and ignores any other. The checker understands these extra ones, which are handy to keep next to a question:

| Field | Description |
|-------|-------------|
| `Sigma` | A well-informed player's standard deviation (`lognormal`: factor, greater than 1); lets the checker judge `Scale` |
| `Source` | Where the answer comes from |
| `As-Of` | The date the answer was read |
| `Tolerance` | How far today's value may drift from `Answer` before the checker calls it stale |
| `Fetch` | Path (relative to the quiz file) of a script that prints today's answer |
| `Id`, `Theme`, `Kind`, `Checked` | Free-form bookkeeping |

### Answers that change over time

Some answers move: ages, download counts, "today". Give such a question a small fetch script and the checker will bring the answer up to date on the day:

```
Question: How many years old is Python today?
Answer: 35.8
Unit: years
Scale: 10.0
Tolerance: 0.05
Fetch: fetch/python_age.py
```

```sh
just check-quiz myquiz --fetch            # compare Answer with today's value
just check-quiz myquiz --fetch --update   # rewrite stale Answer lines in the file
just check-quiz myquiz --replay           # offline: every script must reproduce its stored snapshot
```

A fetch script declares the URLs it reads and a function that turns the responses into the number; see `quizzes/fetch/python_age.py` and the helper `quizzes/fetch/quizfetch.py`. Run a script with `--save snapshots/<name>.json` once to store what it fetched; `--replay` then proves, without the network, that the script still produces the stored value. Scripts for real quizzes compute the answers, so everything in `quizzes/fetch/` except the helper and the sample is git-ignored.

### Check a quiz before the night

```sh
just check-quiz myquiz
```

reads the file exactly as the app will and reports every problem with its line number: unparsable blocks, a non-numeric `Answer`, a missing or non-positive `Scale` (`lognormal`: one that is not more than 1), unbalanced markup, overlong text, duplicate questions, a `Scale` that does not fit `Sigma`, a stale live answer. It exits non-zero on errors (`--strict`: also on warnings). A quiz file with an error no longer takes the app down: players see a plain "cannot be loaded" page and the quizmaster's pick page shows what is wrong.

If you upload a corrected file under a quiz code that has already been opened, press **Reset** in the quizmaster panel: the game then re-reads the file. (Or use a new code.)

## Running a quiz session

You need three browser windows or devices:

| URL | Who | What |
|-----|-----|-------|
| `http://host/control` | Quizmaster | Control panel — advance phases, see answers |
| `http://host/projector?{slug}` | Projector screen | Answer distributions, correct answers, leaderboards |
| `http://host/play?{slug}` | Each player | On their phone or laptop |

Replace `{slug}` with your quiz filename without `.txt` (e.g. `?myquiz`).

The quizmaster interface is protected by HTTP basic auth (`QUIZMASTER_USER` / `QUIZMASTER_PASS`).

### Flow

1. Open `/projector?{slug}` on the big screen — shows a QR code pointing to `/play?{slug}`
2. Players scan the QR code, pick a nickname, and wait in the lobby
3. Quizmaster opens `/control`, selects the quiz, and clicks **Start Quiz**
4. For each question:
   - Players have 30 seconds to submit their answer: two fields read as one phrase ("35 ± 5" or "5000 ×÷ 3"), with narrower / wider buttons and a live curve
   - Quizmaster clicks **Advance** to show the aggregate distribution, reveal the answer, show per-question scores, and then the leaderboard (skipped after a practice question)
5. After the last question the final leaderboard is displayed

## Configuration

| Environment variable | Default | Description |
|---------------------|---------|-------------|
| `QUIZMASTER_PASS` | *(required)* | HTTP basic auth password for `/control` |
| `QUIZMASTER_USER` | `quizmaster` | HTTP basic auth username |
| `QUIZ_*` | | The app reads quizzes from environment variables in addition to files |
| `JOIN_DOMAIN` | `pydata.win` | Domain used to build the QR code URL on the projector |

Set `JOIN_DOMAIN` to your server's public hostname so the QR code links to the right place.

## Development

```sh
just dev          # run dev server
just test         # run test suite
just simulate 20  # simulate 20 players against local server
```

### Building a question bank

`tools/bank.py` is the pipeline used to build a large private bank of questions with subagents: writers draft questions with a source or a computation; blind checkers, who see only the text that goes on the projector, must reproduce each answer from a primary source; a blind panel of simulated players answers as players do on their phones (a mean and a sigma, or a best guess and a factor on a `lognormal` question), which sets `Sigma` and `Scale`; failures are repaired and checked again by a fresh checker. The prompts are in `tools/prompts/`, the organiser's browse-pick-export page in `tools/page/`.

```sh
uv run tools/bank.py --help
```

Questions are normal unless their `distribution` in the bank says `lognormal`. `scale` flags normal questions whose guesses span a wide range (`wide`) and log-normal ones that do not need to be (`narrow`); `stats` lists both. To turn a question into a log-normal one, apply a repair, then check, panel and scale it again like any repaired question:

```sh
echo '[{"id": "py-01", "action": "fix", "distribution": "lognormal", "writer_sigma": 3, "reason": "wide"}]' > bank/_work/to-lognormal.json
uv run tools/bank.py repair bank/_work/to-lognormal.json
```

`writer_sigma` is then the "times or divide by" factor of a well-informed player.

The bank itself lives in `bank/`, which is git-ignored like real quiz files: it holds the answers, and this repository is public.

## Deploying to Railway

Note that you can only have one replica!
For more replicas, add a Redis or something
to coordinate answers.

### First deploy

```bash
railway login
railway init
railway up
```

### Required environment variables

Set these in the Railway dashboard or via the CLI:

```bash
railway variables set QUIZMASTER_PASS=<your-password>
```

Optionally override the quizmaster username (default: `quizmaster`):

```bash
railway variables set QUIZMASTER_USER=<your-username>
```

### Uploading quiz files

Quiz files are not in git. If running on Railway, upload each one with:

```bash
just upload-quiz <slug>
```

For example:

```bash
just upload-quiz python2025
```

This creates an environment variable `QUIZ_python2025` with the file contents.
The app reads `QUIZ_<slug>` env vars in addition to local files, so quizzes uploaded
this way appear alongside any files present in the deployment.

> **Note**: `<slug>` must be lowercase letters, digits, underscores, or hyphens
> (1–64 characters).

## Deploying to exe.dev

[exe.dev](https://exe.dev) hands you a Linux VM with a managed HTTPS proxy in
front. The `Justfile` has `exe-*` recipes that drive an end-to-end deploy; the
runbook lives in [`deploy/README.md`](deploy/README.md).

```bash
export QUIZMASTER_PASS=<your-password>
export EXE_VM=mybox          # optional; defaults to pydata-win
just exe-deploy
```

This creates the VM, runs `deploy/exe-setup.sh` (which clones the fork pointed
to by your `origin` remote, runs `uv sync`, and installs a `systemd` unit on
port 8000), waits for the setup to finish and dumps its journal, then encrypts
`$QUIZMASTER_PASS` *on the VM itself* with `systemd-creds` and starts the
service. The plaintext password never leaves your shell.

### Uploading quiz files

```bash
just exe-quiz <slug>             # uploads quizzes/<slug>.txt
just exe-quiz <slug> path/to.txt # explicit source path
```

This `scp`'s the file to `/opt/bayesian-quiz/quizzes/<slug>.txt` on the VM.
`list_quizzes()` and `load_quiz()` re-read the directory on every request, so
the new quiz shows up in the quizmaster's pick page immediately — no restart
needed. If the code had already been opened, the running game keeps the old
questions until you press Reset in the quizmaster panel. Run
`just check-quiz <slug>` before uploading. Same slug rules as Railway: lowercase letters, digits, underscores or
hyphens, 1–64 characters.

### Routine ops

| Goal | Command |
| --- | --- |
| Pull latest and restart | `just exe-update` |
| Upload a quiz file | `just exe-quiz <slug>` |
| Tail logs | `just exe-logs` |
| Rotate the password | `export QUIZMASTER_PASS=<new>; just exe-set-pass` |
| Open a shell on the VM | `just exe-ssh` |
| Destroy the VM | `just exe-rm` |

### Differences from Railway

- No git-push-to-deploy — `just exe-update` SSHes in and pulls.
- `exe-quiz` `scp`'s the file into `/opt/bayesian-quiz/quizzes/`; the
  quizmaster's pick page re-reads the directory on every request, so no
  restart is needed (no `QUIZ_*` env-var trick required).
- The quizmaster password is provisioned via `systemd-creds` rather than a
  platform secret store.

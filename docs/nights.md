# Recorded nights

Every game is written to disk as it happens, so a restart of the server no longer wipes
it. This page says what is recorded, how a game comes back after a restart, how to get a
night out as a file, and what is kept about the players.

A **night** is one run of a quiz: from the lobby until the quizmaster presses Reset.

## What is recorded, and where

Each night has one append-only file, its **journal**:

```
NIGHTS_DIR/<quiz code>/<night_id>.jsonl      e.g. nights/sample/20270119T173012-3f9c2a.jsonl
```

`NIGHTS_DIR` defaults to `nights/` in the repository (git-ignored). On the exe.dev VM
that is `/opt/bayesian-quiz/nights/`. The night id is the UTC time the night began plus
six random characters. The file is created when the game is first opened, with a header
that holds the quiz as it was loaded, **answers included**.

One line of JSON is appended for:

| Record | When | What it holds |
| --- | --- | --- |
| `night` | the night begins | quiz code, night id, start time, the questions |
| `join` | a player joins | participant id, nickname, time |
| `estimate` | an estimate is accepted | player, question, μ, σ, distribution, time, seconds into the question |
| `phase` | advance, start, back, auto-advance, restart | phase, intro slide, question, deadline; the points when a question was scored |
| `report` | the room report is switched on or off | on or off |
| `tick` | twice a second while a question is open | how long the question has been open |
| `quiz` | a night resumes with a changed quiz file | the new questions |
| `snapshot` | the first write that works after one that failed | the whole state |
| `reset` | the quizmaster presses Reset | closes the night |

The records describe the state that resulted, not the click that caused it, so reading a
journal back does not depend on the rules of the game.

Every record except `tick` is flushed and fsynced before the request that caused it gets
its answer: when a phone shows "Saved", the estimate is on disk. Ticks are only flushed;
they survive a crash of the process, and a power cut loses at most the last ones.

**If the journal cannot be written** (disk full, wrong permissions) the game goes on in
memory. The log says `CANNOT WRITE THE JOURNAL …` once, loudly, and the next write that
works stores a snapshot of everything. A restart before that would lose what happened in
between, so look at `just exe-logs` if in doubt.

## What happens at a restart

Nothing needs to be done. When the server starts again (systemd restarts it 3 s after a
crash) and somebody opens the quiz, the latest night of that quiz is read back:

- the same players with the same ids, so the cookies on the phones stay valid, in the
  same join order;
- every estimate the server had accepted, the latest one per player and question;
- the same phase, intro slide, question, scores, totals and leaderboard order, ties
  included;
- **the question clock stands still while the server is down.** If 12 s of a question had
  passed when it died, 18 s are left when it is back, however long that took. The
  33 s auto-advance fires once, after the remaining time. The resumed clock is at most
  about half a second behind the true open time (the tick interval).

A request that was under way when the process died either happened or did not; a half
written last line of the journal is dropped.

The pages come back by themselves: the projector, the quizmaster page and the phones
notice the new server process on their event stream and reload. On the phones a small
script (`static/draft-keeper.js`) keeps what the player had typed:

- values typed but not sent are in the fields again after the reload;
- a Submit that could not reach the server is sent as soon as the server answers again,
  with no further tap, if the question is still open. Meanwhile the phone says "Not sent
  yet: the quiz is not answering. Your answer is kept and will be sent by itself."

Every time a page's event stream connects, the same script asks `/api/stamp` which screen
is live and fetches it if the page shows another one. That covers a phase change that
falls between drawing a page and connecting its stream, which is most likely right after
a restart, when every page reloads at once. It also redraws the player count on a phone
waiting in the lobby when someone joins.

A night is **not** resumed when

- it was reset (the reset started a new night, and that one is resumed);
- its last record is older than `NIGHT_RESUME_HOURS` (default 12): the quiz starts in a
  fresh lobby and the old journal stays where it is;
- the quiz file now has a different number of questions: fresh lobby as well.

If the quiz file changed but still has the same number of questions (a corrected answer,
say), the night resumes with the new file and the questions already revealed are scored
again against it. The log then says so, and the journal records the new points.

The log line to look for after a restart is
`Resumed night <id> of quiz '<code>': phase …, question …, N players`.

### Stopping the server

`SIGTERM` now ends the event streams, so the server exits in well under a second even with
every phone connected. (Before, uvicorn waited for the streams forever and `systemctl
restart` only got through when systemd killed the process, by default after 90 s.) The systemd unit
from `deploy/exe-setup.sh` also passes `--timeout-graceful-shutdown 5` as a backstop.

`just exe-update` does not rewrite the unit of a VM that is already deployed. To add the
flag there, once:

```bash
just exe-ssh
sudo sed -i 's|--port 8000$|--port 8000 --timeout-graceful-shutdown 5|' /etc/systemd/system/bayesian-quiz.service
sudo systemctl daemon-reload && sudo systemctl restart bayesian-quiz
```

## Getting a night out: the night file

A **night file** is the whole night as one JSON document (`"format":
"bayesian-quiz-night/1"`): the questions with their answers, and the players in join order
with their latest estimate per question, when it came in, and the points (null until the
answer was revealed).

- From the running server: `GET /api/night?<quiz code>` (quizmaster login).
- From a journal, also long after the night:

```bash
uv run bayesian-quiz-night list                      # every recorded night, oldest first
uv run bayesian-quiz-night list sample               # those of one quiz
uv run bayesian-quiz-night export sample -o night.json          # the latest night of "sample"
uv run bayesian-quiz-night export sample/20270119T173012-3f9c2a # a certain night, to stdout
uv run bayesian-quiz-night export nights/sample/20270119T173012-3f9c2a.jsonl
uv run bayesian-quiz-night replay sample             # a readable timeline (add --ticks for the clock)
```

`just nights …` is short for `uv run bayesian-quiz-night …`. The export of a journal is
what the live server would have said at the journal's last record: questions and points as
they were that night, whatever the quiz file and the scoring code say today.

In Python, `bayesian_quiz.nights.Night.load(path).export()` gives the same dict, and
`nights.iter_replay(path)` steps through a journal yielding each record with the night as
it was right after it.

### On the exe.dev VM

```bash
just exe-nights                                   # list
just exe-nights replay sample                     # timeline of the latest night
just exe-nights export sample > night.json        # fetch a night file to your machine
scp -r pydata-win.exe.xyz:/opt/bayesian-quiz/nights ./nights-backup   # the raw journals
```

The recipes honour `EXE_VM` like the other `exe-*` recipes. `git pull` (`just exe-update`)
never touches `nights/`. A night of 50 players and 10 questions is well under 1 MB.

## Nicknames, and how long things are kept

- Journals hold the **nicknames**, the participant ids (the value of the phone's cookie),
  every estimate and the **answers** of the quiz. They are kept on the server **with no
  expiry**: nothing strips or deletes them automatically. Removing a night means deleting
  its file.
- The files are created readable by the server's user only (mode 0600).
- **Never commit a journal or a night file.** `nights/` is git-ignored, and the tests
  record into temporary directories.
- **No dataset is published.** Nothing in the app uploads or shares a night. The
  anonymised export (a night without its nicknames) is a local tool: it writes a file on
  the machine where it is run, and sharing that file is a decision somebody makes by hand.

## Calibration reports

Every answer is an estimate with a width, so a night says how well the widths fitted. For
an answer `mu ± sigma` to a question with true answer `y`, `z = (y - mu) / sigma` (on the
log scale for a "times or divide by" answer). Two numbers summarise a set of answers:

- **hit rate**: how often the stated 68% range caught the answer (calibrated: 68%);
- **width factor**: how many times as wide the ranges would have had to be to catch 68%.

Both come with a 95% interval, and the wording never claims more than the interval allows.
For one player that is an exact binomial interval and an order-statistic interval, which
need no assumption about the shape of the errors; ten answers bound very little, and the
phone says so. For the room, the interval counts each question and each player as one
cluster (ten questions are ten clusters, not 500 independent answers). Practice questions
are left out, and so are players who never answered. The statistics and their limits are documented in
`src/bayesian_quiz/calibration.py`; `tools/calibration_coverage.py` is the simulation that
checks the coverage of the intervals.

- **Projector.** At the end of the game the projector can show the room's report in place
  of the winners. It is **off by default**: the quizmaster switches it on with the
  "Show Room Calibration" button on the control page (and back with "Back to Winners"), or
  `POST /api/show-report?<quiz code>` with `show=1` / `show=0`. It only has an effect in
  the last phase. The switch is recorded like everything else, so it is still on after a
  restart, and a reset turns it off. The room report names nobody.
- **Phones.** At the end each player sees their own report under their final score. It
  shows no other player's data. A player who gave no answer gets none.
- **JSON.** `GET /api/report?<quiz code>` (quizmaster login), or from a night file:

```bash
uv run bayesian-quiz-night report sample            # the room's report in words
uv run bayesian-quiz-night report night.json --json # everything, per player too
```

## Anonymised export

```bash
uv run bayesian-quiz-night export sample --anonymised -o dataset/
```

writes `night.json`, `answers.csv` and `questions.csv` with player ids `P01`…, no
nicknames, shuffled player order and times relative to the start of the night. It refuses
to write if the output would depend on a nickname or an id. What it does not hide (the
estimates themselves, totals that can be matched to a photographed leaderboard, small
rooms) is listed in `src/bayesian_quiz/dataset.py`. This is a local tool; see above.

## Talk deck

```bash
uv run tools/deck.py night.json -o deck.html        # one or more night files
```

writes a self-contained HTML deck (no network requests, arrow keys to move) about what the
room's data shows. Every number comes from the report of those nights; it names nobody.

## Limits

- One server process per `NIGHTS_DIR`: two processes writing the same journal would
  garble it. The app is single-process anyway, since the live game is in memory.
- A restart is noticed by a page through its event stream. If a proxy in front of the app
  answers for the dead server with an error page, a browser gives the stream up for good;
  every page (phones, projector, quizmaster) then asks `/healthz` every 2 s and reloads
  when the server is back.
- The journal is not a backup: it is on the same disk as the server.

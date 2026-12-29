"""Recorded nights: a durable journal of every game, exact restore, export and replay.

A *night* is one run of a quiz, from the lobby to the reset that ends it. Everything that
happens in it is appended to a journal, one JSON object per line, at
``NIGHTS_DIR/<slug>/<night_id>.jsonl``. The records describe the state that resulted, never
the command that caused it, so reading a journal back needs none of the game's rules:

    {"type": "night", "v": 1, "t": …, "slug": …, "night_id": …, "started_at": …, "questions": […]}
    {"type": "join", "t": …, "id": …, "nickname": …}
    {"type": "estimate", "t": …, "id": …, "question": 0, "mu": …, "sigma": …, "dist": …,
     "open_for": 11.2}
    {"type": "phase", "t": …, "cause": "advance" | "start" | "back" | "restore",
     "phase": …, "intro_slide": 0, "question": 0, "question_deadline": … | null,
     "open_for": … | null, "show_report": false, "points": {"0": {"<id>": 81.3}}}
    {"type": "report", "t": …, "show": true}
    {"type": "tick", "t": …, "open_for": 12.5}
    {"type": "quiz", "t": …, "questions": […]}
    {"type": "snapshot", "t": …, …}
    {"type": "reset", "t": …}

``t`` is the wall clock. ``open_for`` is how long the question had been open, counting only
time the server was up. ``points`` is there when a question was scored. ``quiz`` is written
when a night resumes with a changed quiz file, ``snapshot`` (the whole state) after a write
had failed, ``reset`` closes the night. Every record is flushed and fsynced before the
request that caused it is answered; only the clock ticks, twice a second while a question
is open, are merely flushed.

Nothing here may stop a quiz night: when the journal cannot be written the game goes on in
memory, the failure is logged, and the next write that works stores a snapshot.
"""

import asyncio
import dataclasses
import hashlib
import json
import logging
import os
import secrets
import signal
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from bayesian_quiz.state import (
    GRACE_PERIOD_SECONDS,
    QUESTION_DURATION_SECONDS,
    Estimate,
    GameManager,
    GamePhase,
    GameState,
    Participant,
    Question,
)

logger = logging.getLogger(__name__)

NIGHT_FORMAT = "bayesian-quiz-night/1"
JOURNAL_VERSION = 1
TICK_SECONDS = 0.5
DEFAULT_NIGHTS_DIR = Path(__file__).parent.parent.parent / "nights"
DEFAULT_RESUME_HOURS = 12.0
_NO_SLUG = "_"  # directory of a game that was made without a quiz code

_ESTIMATE_FIELDS = {f.name for f in dataclasses.fields(Estimate)}
_QUESTION_FIELDS = {f.name for f in dataclasses.fields(Question)}
_stopping = False  # set once the process was told to stop: streams must not start again


# --------------------------------------------------------------------- where


def nights_dir() -> Path:
    """Where the journals live: ``$NIGHTS_DIR``, or ``nights/`` in the repository."""
    configured = os.environ.get("NIGHTS_DIR")
    return Path(configured) if configured else DEFAULT_NIGHTS_DIR


def resume_hours() -> float:
    """A night whose last record is older than this is not resumed (``NIGHT_RESUME_HOURS``)."""
    try:
        return float(os.environ.get("NIGHT_RESUME_HOURS", ""))
    except ValueError:
        return DEFAULT_RESUME_HOURS


def new_night_id(now: float) -> str:
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime(now)) + "-" + secrets.token_hex(3)


def journal_path(slug: str | None, night_id: str) -> Path:
    return nights_dir() / (slug or _NO_SLUG) / f"{night_id}.jsonl"


def list_journals(slug: str | None = None) -> list[Path]:
    """All journals, or those of one quiz, oldest first."""
    root = nights_dir()
    if not root.is_dir():
        return []
    folders = [root / slug] if slug else sorted(p for p in root.iterdir() if p.is_dir())
    paths = [p for folder in folders if folder.is_dir() for p in folder.glob("*.jsonl")]
    return sorted(paths, key=_journal_order)


def _journal_order(path: Path) -> tuple[float, str]:
    """Sorts journals by when their night started (the header), then by name."""
    started = 0.0
    try:
        with open(path, "rb") as f:
            for _ in range(5):  # the header is the first line, unless a write had failed
                try:
                    header = json.loads(f.readline())
                    started = float(header["started_at"])
                    break
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return started, path.name


# ----------------------------------------------------------------- questions


def question_to_dict(question: Question) -> dict:
    return dataclasses.asdict(question)


def question_from_dict(data: dict) -> Question:
    """A Question from a journal, whatever fields this version of the app knows."""
    return Question(**{k: v for k, v in data.items() if k in _QUESTION_FIELDS})


def _make_estimate(answer: dict, question: Question | None) -> Estimate:
    """An Estimate from a journal; ``dist`` only where the dataclass has that field."""
    if "dist" not in _ESTIMATE_FIELDS:
        return Estimate(mu=answer["mu"], sigma=answer["sigma"])
    dist = answer.get("dist") or getattr(question, "distribution", None)
    if dist is None:
        return Estimate(mu=answer["mu"], sigma=answer["sigma"])
    return Estimate(mu=answer["mu"], sigma=answer["sigma"], dist=dist)


# ------------------------------------------------------------------- journal


class Journal:
    """One append-only JSONL file. ``append`` raises OSError when the write fails."""

    def __init__(self, path: Path, *, started: bool = False) -> None:
        self.path = Path(path)
        self.started = started  # the header is on disk
        self._file = None
        self._needs_newline = False  # a failed write may have left half a line

    def append(self, records: list[dict], *, sync: bool = True) -> None:
        data = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records)
        try:
            if self._file is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                created = not self.path.exists()
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                self._file = os.fdopen(fd, "ab")
            else:
                created = False
            if self._needs_newline:
                data = "\n" + data
            self._file.write(data.encode("ascii"))
            self._file.flush()
            if sync:
                os.fsync(self._file.fileno())
                if created:
                    _fsync_dir(self.path.parent)
        except BaseException:
            self._needs_newline = True
            self.close()
            raise
        self._needs_newline = False
        self.started = True

    def close(self) -> None:
        f, self._file = self._file, None
        if f is not None:
            try:
                f.close()
            except OSError:
                pass


def _fsync_dir(folder: Path) -> None:
    """Make a new file's name durable too. Best effort: not every platform allows it."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def read_journal(path: Path) -> tuple[list[dict], int]:
    """The records of a journal, and the size of its well-formed part in bytes.

    Only lines that end in a newline count: the process may have died in the middle of the
    last one. A line that is not JSON (left by a write that failed) is skipped.
    """
    data = Path(path).read_bytes()
    records: list[dict] = []
    position = 0
    while True:
        end = data.find(b"\n", position)
        if end < 0:
            break
        line = data[position:end]
        position = end + 1
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            logger.warning("%s: skipped a line that is not JSON (byte %d)", path, end - len(line))
            continue
        if isinstance(record, dict):
            records.append(record)
    return records, position


# --------------------------------------------------------------------- night


class Night:
    """What a journal says, record by record: enough to rebuild the game exactly.

    ``players`` is in join order. ``answers`` holds each player's latest estimate per
    question with when it came in. ``scored`` holds, per question and in the order the
    questions were scored, each player's points and the estimate they were given for.
    """

    def __init__(self) -> None:
        self.slug: str | None = None
        self.night_id: str | None = None
        self.started_at: float | None = None
        self.questions: list[dict] = []
        self.phase: str = GamePhase.LOBBY.value
        self.intro_slide: int = 0
        self.question_index: int = 0
        self.question_deadline: float | None = None
        self.open_for: float | None = None
        self.show_report: bool = False
        self.players: dict[str, dict] = {}
        self.answers: dict[str, dict[int, dict]] = {}
        self.scored: dict[int, dict[str, dict]] = {}
        self.closed: bool = False
        self.restores: int = 0
        self.last_t: float | None = None
        self.path: Path | None = None
        self.good_size: int = 0

    @classmethod
    def begin(cls, slug: str | None, questions: list[Question], now: float) -> Night:
        night = cls()
        night.slug = slug
        night.night_id = new_night_id(now)
        night.started_at = now
        night.questions = [question_to_dict(q) for q in questions]
        night.last_t = now
        return night

    @classmethod
    def load(cls, path: Path) -> Night:
        """Read a journal from disk."""
        night = cls()
        night.path = Path(path)
        records, night.good_size = read_journal(path)
        for record in records:
            night.apply_safely(record)
        return night

    # -- records in

    def apply_safely(self, record: dict) -> None:
        try:
            self.apply(record)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            logger.warning("Skipped a journal record that cannot be read (%r): %r", exc, record)

    def apply(self, record: dict) -> None:
        kind = record.get("type")
        if kind == "night":
            self.slug = record.get("slug")
            self.night_id = record["night_id"]
            self.started_at = float(record["started_at"])
            self.questions = list(record["questions"])
        elif kind == "join":
            player = self.players.setdefault(record["id"], {})
            player["nickname"] = record["nickname"]
            player.setdefault("joined_at", record["t"])
        elif kind == "estimate":
            if record["id"] in self.players:
                answer = {k: record[k] for k in ("mu", "sigma", "dist", "t", "open_for")
                          if record.get(k) is not None}
                self.answers.setdefault(record["id"], {})[int(record["question"])] = answer
                self.open_for = record.get("open_for", self.open_for)
        elif kind == "phase":
            self._apply_phase(record)
            if record.get("cause") == "restore":
                self.restores += 1
        elif kind == "report":
            self.show_report = bool(record["show"])
        elif kind == "tick":
            self.open_for = record["open_for"]
        elif kind == "quiz":
            self.questions = list(record["questions"])
        elif kind == "snapshot":
            self._apply_snapshot(record)
        elif kind == "reset":
            self.closed = True
        if record.get("t") is not None:
            self.last_t = record["t"]

    def _apply_phase(self, record: dict) -> None:
        self.phase = GamePhase(record["phase"]).value
        self.intro_slide = int(record.get("intro_slide", 0))
        self.question_index = int(record.get("question", 0))
        self.question_deadline = record.get("question_deadline")
        self.open_for = record.get("open_for")
        self.show_report = bool(record.get("show_report", False))
        for qi_text, points in (record.get("points") or {}).items():
            qi = int(qi_text)
            scored = self.scored.setdefault(qi, {})
            for pid, value in points.items():
                if pid in scored:
                    scored[pid]["points"] = value
                    continue
                # The first time a player has points for a question fixes the estimate
                # they were given for: a later estimate does not change them.
                entry = dict(self.answers.get(pid, {}).get(qi, {}))
                entry["points"] = value
                scored[pid] = entry

    def _apply_snapshot(self, record: dict) -> None:
        self._apply_phase({**record["state"], "points": None})
        self.questions = list(record["questions"])
        self.players = {}
        self.answers = {}
        for player in record["players"]:
            self.players[player["id"]] = {
                "nickname": player["nickname"], "joined_at": player.get("joined_at"),
            }
            answers = {int(qi): dict(a) for qi, a in (player.get("answers") or {}).items()}
            if answers:
                self.answers[player["id"]] = answers
        self.scored = {
            int(qi): {pid: dict(entry) for pid, entry in scored.items()}
            for qi, scored in (record.get("scored") or {}).items()
        }

    # -- records out

    def header_record(self) -> dict:
        return {
            "type": "night", "v": JOURNAL_VERSION, "t": self.started_at, "slug": self.slug,
            "night_id": self.night_id, "started_at": self.started_at,
            "questions": self.questions,
        }

    def state_fields(self) -> dict:
        return {
            "phase": self.phase, "intro_slide": self.intro_slide,
            "question": self.question_index, "question_deadline": self.question_deadline,
            "open_for": self.open_for, "show_report": self.show_report,
        }

    def snapshot_record(self, now: float) -> dict:
        """The whole night in one record: written when earlier records may be missing."""
        return {
            "type": "snapshot", "t": now, "state": self.state_fields(),
            "questions": self.questions,
            "players": [
                {"id": pid, **player,
                 "answers": {str(qi): a for qi, a in self.answers.get(pid, {}).items()}}
                for pid, player in self.players.items()
            ],
            "scored": {str(qi): scored for qi, scored in self.scored.items()},
        }

    # -- the game it describes

    def to_game(self) -> GameManager:
        """A plain (unrecorded) game in the state the journal describes.

        The questions and the points are those of the journal, not of today's quiz file
        or scoring code.
        """
        game = GameManager([question_from_dict(q) for q in self.questions], slug=self.slug)
        restore_state(game, self, live=False)
        return game

    def export(self) -> dict:
        """The night file (see ``night_export``) of the journal's last state."""
        return night_export(self.to_game().state, self, now=self.last_t)


def iter_replay(path: Path, *, ticks: bool = False) -> Iterator[tuple[dict, Night]]:
    """Step through a journal: yields each record and the night as it was right after it.

    The Night is one object that keeps changing; call ``night.export()`` (or copy what you
    need) before taking the next step. Clock ticks are left out unless ``ticks`` is true,
    but the night's ``open_for`` always includes them.
    """
    records, _size = read_journal(path)
    night = Night()
    night.path = Path(path)
    for record in records:
        night.apply_safely(record)
        if ticks or record.get("type") != "tick":
            yield record, night


def restore_state(game: GameManager, night: Night, *, live: bool) -> dict[int, dict[str, float]]:
    """Put ``game`` into the state ``night`` describes, keeping the game's own questions.

    The state is rebuilt from the records; only the points come from the game itself: for
    every question that was scored, ``game._score_current_question()`` runs over the
    estimates that were scored that night, so whatever else scoring keeps track of is
    right too. With ``live`` the result stands (the questions may be a newer file) and the
    question clock starts again from where it stopped; the return value holds the points
    of every question where they differ from the recorded ones. Without ``live`` the
    recorded points and deadline are put back as they were.
    """
    questions = game.state.questions
    if not 0 <= night.question_index < max(len(questions), 1):
        raise ValueError(f"question {night.question_index} is not in the quiz")
    state = GameState(questions=list(questions))
    for pid, player in night.players.items():
        state.participants[pid] = Participant(id=pid, nickname=player["nickname"])
    game.state = state

    differing: dict[int, dict[str, float]] = {}
    for qi, scored in night.scored.items():
        if not 0 <= qi < len(questions):
            continue
        entries = {pid: e for pid, e in scored.items() if pid in state.participants}
        state.current_question_index = qi
        for pid, entry in entries.items():
            if "mu" in entry:
                state.participants[pid].estimates[qi] = _make_estimate(entry, questions[qi])
        try:
            game._score_current_question()
        except Exception:
            logger.exception("Question %d could not be scored again", qi + 1)
        differs = False
        for pid, entry in entries.items():
            participant = state.participants[pid]
            if participant.scores.get(qi) != entry["points"]:
                differs = True
                if not live:
                    participant.scores[qi] = entry["points"]
            participant.estimates.pop(qi, None)
        if differs and live:
            differing[qi] = {pid: p.scores[qi] for pid, p in state.participants.items()
                             if qi in p.scores}

    for pid, answers in night.answers.items():
        participant = state.participants.get(pid)
        if participant is None:
            continue
        for qi, answer in answers.items():
            if 0 <= qi < len(questions):
                participant.estimates[qi] = _make_estimate(answer, questions[qi])

    state.phase = GamePhase(night.phase)
    state.current_question_index = night.question_index
    state.intro_slide = max(0, min(night.intro_slide, state.intro_slide_count - 1))
    state.show_report = night.show_report and state.phase == GamePhase.END
    if state.phase != GamePhase.QUESTION_ACTIVE:
        state.question_started_at = None
        state.question_deadline = None
    elif live:
        open_for = max(0.0, float(night.open_for or 0.0))
        state.question_started_at = time.monotonic() - open_for
        state.question_deadline = time.time() + QUESTION_DURATION_SECONDS - open_for
    else:
        state.question_started_at = None
        state.question_deadline = night.question_deadline
    return differing


# -------------------------------------------------------------------- export


def night_export(state: GameState, night: Night | None, *, now: float | None = None) -> dict:
    """The night as one JSON-ready dict: the "night file" (``bayesian-quiz-night/1``).

    ``state`` is the game; ``night`` adds what only the journal knows (ids, times).
    ``now`` is the clock that ``seconds_remaining`` is measured against.
    """
    if now is None:
        now = time.time()
    remaining = None
    if state.phase == GamePhase.QUESTION_ACTIVE and state.question_deadline is not None:
        remaining = state.question_deadline - now
    players = []
    for participant in state.participants.values():
        meta = night.players.get(participant.id, {}) if night else {}
        times = night.answers.get(participant.id, {}) if night else {}
        answers = []
        for qi in sorted(participant.estimates):
            estimate = participant.estimates[qi]
            answers.append({
                "question": qi,
                "mu": estimate.mu,
                "sigma": estimate.sigma,
                "dist": getattr(estimate, "dist", None) or times.get(qi, {}).get("dist")
                or "normal",
                "submitted_at": times.get(qi, {}).get("t"),
                "seconds_into_question": times.get(qi, {}).get("open_for"),
                "points": participant.scores.get(qi),
            })
        players.append({
            "id": participant.id,
            "nickname": participant.nickname,
            "joined_at": meta.get("joined_at"),
            "total_score": participant.total_score,
            "answers": answers,
        })
    # What an older version of the app cannot hold in a Question is still in the journal.
    recorded = night.questions if night and len(night.questions) == len(state.questions) else []
    return {
        "format": NIGHT_FORMAT,
        "slug": night.slug if night else None,
        "night_id": night.night_id if night else None,
        "started_at": night.started_at if night else None,
        "phase": state.phase.value,
        "intro_slide": state.intro_slide,
        "current_question_index": state.current_question_index,
        "question_deadline": state.question_deadline,
        "seconds_remaining": remaining,
        "show_report": bool(getattr(state, "show_report", False)),
        "questions": [
            {
                "index": index,
                "text": q.text,
                "answer": q.answer,
                "unit": q.unit,
                "scale": q.scale,
                "distribution": getattr(q, "distribution", None)
                or (recorded[index].get("distribution") if recorded else None) or "normal",
                "practice": bool(getattr(q, "practice", False)
                                 or (recorded and recorded[index].get("practice"))),
            }
            for index, q in enumerate(state.questions)
        ],
        "players": players,
    }


def export_game(game: GameManager) -> dict:
    """The night file of a live game, recorded or not."""
    if isinstance(game, RecordedGameManager):
        return game.export()
    return night_export(game.state, None)


async def set_show_report(game: GameManager, show: bool) -> bool:
    """Turn the room report on the projector on or off; only at the end of the game."""
    if isinstance(game, RecordedGameManager):
        return await game.set_show_report(show)
    if game.state.phase == GamePhase.END and game.state.show_report != bool(show):
        game.state.show_report = bool(show)
        await game.broadcast("phase_changed")
    return game.state.show_report


# ------------------------------------------------------------------- manager


class RecordedGameManager(GameManager):
    """A GameManager that journals every change and can pick a night up again."""

    def __init__(
        self, questions: list[Question], slug: str | None = None, *, resume: Night | None = None
    ) -> None:
        """A new night, or with ``resume`` the continuation of one read from its journal."""
        super().__init__(questions, slug=slug)
        self._tick_task: asyncio.Task | None = None
        self._dirty = False  # a record is missing on disk: the next write is a snapshot
        self._last_complaint = 0.0
        if resume is None:
            self._begin_night()
        else:
            self._resume(resume)

    def _begin_night(self) -> None:
        """A new night with a journal of its own; its header goes to disk straight away."""
        now = time.time()
        previous = getattr(self, "_night", None)
        if previous is not None and previous.started_at is not None:
            now = max(now, previous.started_at + 0.001)  # journals sort by this
        self._night = Night.begin(self.slug, self.state.questions, now)
        self._journal = Journal(journal_path(self.slug, self._night.night_id))
        self._dirty = False
        try:
            self._journal.append([self._night.header_record()])
        except Exception as exc:
            self._complain(exc)
        self._name_state_after_night()

    def _name_state_after_night(self) -> None:
        """Where the game state carries an id of its own (``run_id``, which pages use to
        tell whether they show the current screen), derive it from the night, so that a
        resumed night is the same run and not a new one."""
        if hasattr(self.state, "run_id"):
            digest = hashlib.sha256(self._night.night_id.encode()).hexdigest()
            self.state.run_id = digest[:12]

    @property
    def night_id(self) -> str:
        return self._night.night_id

    @property
    def journal_path(self) -> Path:
        return self._journal.path

    def export(self) -> dict:
        return night_export(self.state, self._night)

    # -- writing

    def _record(self, record: dict, *, sync: bool = True) -> None:
        """Note what happened, in memory and on disk. Never raises."""
        try:
            self._night.apply(record)
            if self._journal.started and not self._dirty:
                lines = [record]
            else:
                lines = [] if self._journal.started else [self._night.header_record()]
                if self._dirty:
                    # Everything that was lost before this record, this record included.
                    lines.append(self._night.snapshot_record(record["t"]))
                lines.append(record)
                sync = True
            self._journal.append(lines, sync=sync)
        except Exception as exc:
            self._complain(exc)
            return
        if self._dirty:
            self._dirty = False
            logger.warning("Journal %s can be written again: stored a snapshot",
                           self._journal.path)

    def _complain(self, exc: Exception) -> None:
        now = time.monotonic()
        if not self._dirty:
            logger.critical(
                "CANNOT WRITE THE JOURNAL %s: %r. The game goes on in memory only; "
                "a restart now would lose what happens from here on.",
                self._journal.path, exc, exc_info=exc,
            )
            self._last_complaint = now
        elif now - self._last_complaint > 30:
            logger.error("Journal %s still cannot be written: %r", self._journal.path, exc)
            self._last_complaint = now
        self._dirty = True

    def _open_for(self) -> float | None:
        state = self.state
        if state.phase != GamePhase.QUESTION_ACTIVE or state.question_started_at is None:
            return None
        return max(0.0, time.monotonic() - state.question_started_at)

    def _view(self) -> tuple:
        state = self.state
        return (state.phase, state.intro_slide, state.current_question_index,
                state.question_started_at, state.question_deadline, state.show_report)

    def _all_scores(self) -> dict[str, dict[int, float]]:
        return {pid: dict(p.scores) for pid, p in self.state.participants.items()}

    def _record_phase(
        self, cause: str, view: tuple, scores: dict, points: dict | None = None
    ) -> None:
        """Journal the phase the game is in now, if anything changed since ``view``."""
        try:
            record = self._phase_record(cause, view, scores, points)
        except Exception as exc:
            self._complain(exc)
        else:
            if record is not None:
                self._record(record)
        self._ensure_timers()

    def _phase_record(
        self, cause: str, view: tuple, scores: dict, points: dict | None
    ) -> dict | None:
        state = self.state
        if state.phase != GamePhase.END:
            state.show_report = False
        changed = {
            qi
            for pid, p in state.participants.items()
            for qi, value in p.scores.items()
            if scores.get(pid, {}).get(qi) != value
        }
        if cause != "restore" and not changed and self._view() == view:
            return None
        record = {
            "type": "phase", "t": time.time(), "cause": cause,
            "phase": state.phase.value, "intro_slide": state.intro_slide,
            "question": state.current_question_index,
            "question_deadline": state.question_deadline,
            "open_for": self._open_for(), "show_report": state.show_report,
        }
        scored = {
            str(qi): {pid: p.scores[qi] for pid, p in state.participants.items()
                      if qi in p.scores}
            for qi in sorted(changed)
        }
        scored.update(points or {})
        if scored:
            record["points"] = scored
        return record

    # -- the game, recorded

    async def add_participant(self, *args, **kwargs):
        participant = await super().add_participant(*args, **kwargs)
        self._record({"type": "join", "t": time.time(), "id": participant.id,
                      "nickname": participant.nickname})
        self._ensure_timers()
        return participant

    async def submit_estimate(self, *args, **kwargs):
        result = await super().submit_estimate(*args, **kwargs)
        try:
            pid = args[0] if args else kwargs["participant_id"]
            qi = self.state.current_question_index
            estimate = self.state.participants[pid].estimates[qi]
            record = {"type": "estimate", "t": time.time(), "id": pid, "question": qi,
                      "mu": estimate.mu, "sigma": estimate.sigma}
            if hasattr(estimate, "dist"):
                record["dist"] = estimate.dist
            record["open_for"] = self._open_for()
        except Exception as exc:
            self._complain(exc)
        else:
            self._record(record)
        self._ensure_timers()
        return result

    async def advance_phase(self, *args, **kwargs):
        view, scores = self._view(), self._all_scores()
        result = await super().advance_phase(*args, **kwargs)
        self._record_phase("advance", view, scores)
        return result

    async def start_quiz(self, *args, **kwargs):
        view, scores = self._view(), self._all_scores()
        result = await super().start_quiz(*args, **kwargs)
        self._record_phase("start", view, scores)
        return result

    async def back_slide(self, *args, **kwargs):
        view, scores = self._view(), self._all_scores()
        result = await super().back_slide(*args, **kwargs)
        self._record_phase("back", view, scores)
        return result

    async def reset(self, *args, **kwargs):
        """Close this night (its journal stays on disk) and start a new one."""
        result = await super().reset(*args, **kwargs)
        if self._journal.started or self._dirty:
            self._record({"type": "reset", "t": time.time()})
        self._journal.close()
        self._begin_night()
        return result

    async def set_show_report(self, show: bool) -> bool:
        """Show or hide the room report on the projector. Only has an effect in END."""
        show = bool(show)
        if self.state.phase != GamePhase.END or self.state.show_report == show:
            return self.state.show_report
        self.state.show_report = show
        self._record({"type": "report", "t": time.time(), "show": show})
        await self.broadcast("phase_changed")
        return show

    def subscribe(self, *args, **kwargs):
        queue = super().subscribe(*args, **kwargs)
        self._ensure_timers()
        return queue

    async def shutdown(self, *args, **kwargs):
        self.note_stopping()
        self._journal.close()
        return await super().shutdown(*args, **kwargs)

    def note_stopping(self) -> None:
        """A last clock tick, fsynced, so a clean stop loses no open time."""
        task, self._tick_task = self._tick_task, None
        if task is not None and not task.done():
            task.cancel()
        open_for = self._open_for()
        if open_for is not None and self._journal.started:
            self._record({"type": "tick", "t": time.time(), "open_for": open_for})

    # -- the clock of an open question

    def _ensure_timers(self) -> None:
        """While a question is open: tick the journal, and close the question when due."""
        state = self.state
        if (state.phase != GamePhase.QUESTION_ACTIVE or state.question_started_at is None
                or self._shutting_down):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no event loop here: the next request starts them
        if not _alive(self._tick_task, loop):
            self._tick_task = loop.create_task(self._tick_loop())
        if not _alive(self._auto_advance_task, loop):
            self._auto_advance_task = loop.create_task(
                self._auto_advance(state.question_started_at, state.current_question_index)
            )

    async def _tick_loop(self) -> None:
        limit = QUESTION_DURATION_SECONDS + GRACE_PERIOD_SECONDS + 10
        while True:
            await asyncio.sleep(TICK_SECONDS)
            open_for = self._open_for()
            if open_for is None or open_for > limit or self._shutting_down:
                return
            self._record({"type": "tick", "t": time.time(), "open_for": open_for}, sync=False)

    async def _auto_advance(self, started_at: float, question_index: int) -> None:
        due = QUESTION_DURATION_SECONDS + GRACE_PERIOD_SECONDS - (time.monotonic() - started_at)
        await asyncio.sleep(max(0.0, due))
        state = self.state
        if (state.phase == GamePhase.QUESTION_ACTIVE
                and state.current_question_index == question_index
                and state.question_started_at == started_at):
            await self.advance_phase()

    # -- picking a night up again

    def _resume(self, night: Night) -> None:
        """Continue ``night`` (read from its journal) in this freshly made game."""
        if night.good_size < night.path.stat().st_size:
            os.truncate(night.path, night.good_size)  # half a line from a killed process
        differing = restore_state(self, night, live=True)
        self._night = night
        self._journal = Journal(night.path, started=True)
        self._dirty = False
        self._name_state_after_night()
        now_questions = [question_to_dict(q) for q in self.state.questions]
        if now_questions != night.questions:
            logger.warning("Night %s resumes with a changed quiz file", night.night_id)
            self._record({"type": "quiz", "t": time.time(), "questions": now_questions})
        for qi in differing:
            logger.warning("Night %s: question %d was scored again and the points differ "
                           "from the recorded ones", night.night_id, qi + 1)
        self._record_phase(
            "restore", self._view(), self._all_scores(),
            points={str(qi): points for qi, points in differing.items()},
        )
        logger.warning(
            "Resumed night %s of quiz %r: phase %s, question %d, %d players",
            night.night_id, self.slug, self.state.phase.value,
            self.state.current_question_index + 1, len(self.state.participants),
        )


def _alive(task: asyncio.Task | None, loop: asyncio.AbstractEventLoop) -> bool:
    return task is not None and not task.done() and task.get_loop() is loop


def _resumable_night(slug: str | None, questions: list[Question]) -> Night | None:
    """The night to continue for this quiz, if its latest journal allows it."""
    journals = list_journals(slug or _NO_SLUG)
    if not journals:
        return None
    night = Night.load(journals[-1])
    if night.night_id is None or night.started_at is None:
        logger.warning("%s has no header: starting a new night", night.path)
        return None
    if night.closed:
        return None
    age = time.time() - (night.last_t or night.started_at)
    if age > resume_hours() * 3600:
        logger.info("Night %s is %.1f h old: starting a new one", night.night_id, age / 3600)
        return None
    if len(night.questions) != len(questions):
        logger.warning(
            "Night %s had %d questions and the quiz file now has %d: starting a new night",
            night.night_id, len(night.questions), len(questions),
        )
        return None
    return night


def open_game(questions: list[Question], slug: str | None = None) -> GameManager:
    """The game for a quiz: the night that was running when the server stopped, or a new one.

    Never fails because of the journals: at worst the game is a fresh one, or not recorded.
    """
    game = None
    try:
        night = _resumable_night(slug, questions)
        if night is not None:
            game = RecordedGameManager(questions, slug=slug, resume=night)
    except Exception:
        logger.exception("Could not resume the last night of quiz %r: starting a new one", slug)
        game = None
    if game is None:
        try:
            game = RecordedGameManager(questions, slug=slug)
        except Exception:
            logger.exception("Recording is off for quiz %r", slug)
            return GameManager(questions, slug=slug)
    game._shutting_down = _stopping
    return game


# ---------------------------------------------------------------- clean stop


def wake_streams_on_signal(games: dict[str, GameManager]) -> None:
    """Make SIGTERM and SIGINT end the event streams, so the server can stop.

    uvicorn waits for every open response before it runs the lifespan shutdown, and an
    event stream only ends when told to: without this the process hangs until it is
    killed. Call it from the lifespan startup; the server's own handlers still run.
    """
    if threading.current_thread() is not threading.main_thread():
        return  # signal handlers belong to the main thread (a test server runs in another)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    def wake() -> None:
        global _stopping
        _stopping = True
        for game in list(games.values()):
            game._shutting_down = True
            if isinstance(game, RecordedGameManager):
                game.note_stopping()
            for queue in list(game._subscribers):
                queue.put_nowait(None)

    def chain(signum: int) -> None:
        previous = signal.getsignal(signum)
        if getattr(previous, "wakes_streams", False):
            return

        def handler(sig, frame):
            try:
                loop.call_soon_threadsafe(wake)
            except RuntimeError:
                pass  # the loop is closed already
            if callable(previous):
                previous(sig, frame)
            elif previous == signal.SIG_DFL:
                signal.signal(sig, signal.SIG_DFL)
                signal.raise_signal(sig)

        handler.wakes_streams = True
        signal.signal(signum, handler)

    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            chain(signum)
        except (ValueError, OSError):
            logger.warning("Could not hook signal %s", signum)

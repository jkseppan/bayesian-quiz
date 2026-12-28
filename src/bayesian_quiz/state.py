"""Game state management for Bayesian Quiz."""

import asyncio
import logging
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import uuid4

from bayesian_quiz.scoring import crps_estimate, points_estimate

logger = logging.getLogger(__name__)

QUESTION_DURATION_SECONDS = 30
GRACE_PERIOD_SECONDS = 3
# The intro slides by name, in the order they are shown. "factor" explains the
# "times or divide by" answer and is left out when the quiz has no log-normal question.
INTRO_SLIDES = ("phrase", "scoring", "factor", "play")
_WHITESPACE_RUN = re.compile(r"\s+")

# How a question's estimates are entered and scored
NORMAL = "normal"
LOGNORMAL = "lognormal"
DISTRIBUTIONS = (NORMAL, LOGNORMAL)
MAX_FACTOR = 1e6  # largest "times or divide by" factor a player may enter


def sanitize_nickname(raw: str) -> str:
    """Normalize and sanitize a nickname.

    NFKC normalization collapses fullwidth/compatibility characters.
    Stripping Unicode category Cf removes zero-width chars, RTL/LTR marks,
    directional overrides, and other invisible format characters.
    """
    normalized = unicodedata.normalize("NFKC", raw)
    cleaned = "".join(ch for ch in normalized if unicodedata.category(ch) != "Cf")
    return _WHITESPACE_RUN.sub(" ", cleaned).strip()


class GamePhase(StrEnum):
    """The current phase of the quiz."""

    LOBBY = "lobby"
    INTRO = "intro"
    QUESTION_INTRO = "question_intro"
    QUESTION_ACTIVE = "question_active"
    SHOW_DISTRIBUTION = "show_distribution"
    REVEAL_ANSWER = "reveal_answer"
    QUESTION_SCORES = "question_scores"
    LEADERBOARD = "leaderboard"
    END = "end"


_REVEALED_PHASES = frozenset(
    {
        GamePhase.REVEAL_ANSWER,
        GamePhase.QUESTION_SCORES,
        GamePhase.LEADERBOARD,
        GamePhase.END,
    }
)


@dataclass
class Estimate:
    """A participant's estimate for a question."""

    mu: float  # normal: mean. lognormal: best guess (the median), > 0
    sigma: float  # normal: standard deviation. lognormal: "times or divide by" factor, > 1
    dist: str = NORMAL  # the distribution of the question it answers

    @property
    def interval68(self) -> tuple[float, float]:
        """The central 68% range: μ ± σ, or best guess ÷ factor to best guess × factor."""
        if self.dist == LOGNORMAL:
            return self.mu / self.sigma, self.mu * self.sigma
        return self.mu - self.sigma, self.mu + self.sigma


@dataclass
class Participant:
    """A quiz participant."""

    id: str
    nickname: str
    scores: dict[int, float] = field(default_factory=dict)  # question_index -> score
    estimates: dict[int, Estimate] = field(default_factory=dict)  # question_index -> estimate
    practice_indexes: set[int] = field(default_factory=set)  # scored, but not in the total

    @property
    def total_score(self) -> float:
        """Points that count in the standings: every score except those from practice."""
        return sum(s for qi, s in self.scores.items() if qi not in self.practice_indexes)


@dataclass
class Question:
    """A quiz question."""

    text: str
    answer: float
    unit: str = ""
    fun_fact: str = ""
    scale: float = 10.0
    intro: str = ""
    distribution: str = NORMAL  # NORMAL or LOGNORMAL
    practice: bool = False  # a warm-up: scored and shown, never counted in the standings


@dataclass
class GameState:
    """The complete state of a quiz game."""

    phase: GamePhase = GamePhase.LOBBY
    intro_slide: int = 0
    questions: list[Question] = field(default_factory=list)
    current_question_index: int = 0
    participants: dict[str, Participant] = field(default_factory=dict)
    question_started_at: float | None = None
    question_deadline: float | None = None
    run_id: str = field(default_factory=lambda: uuid4().hex[:12])  # new after every reset

    @property
    def screen_key(self) -> str:
        """Names the screen every client should show now.

        Fragments carry it as data-screen, so that a page whose event stream was cut
        can tell on reconnecting whether it missed a change.
        """
        return f"{self.run_id}-{self.phase}-{self.current_question_index}-{self.intro_slide}"

    @property
    def practice_only(self) -> bool:
        """No question counts, so there are no standings and nobody has won."""
        return bool(self.questions) and all(q.practice for q in self.questions)

    @property
    def seconds_remaining(self) -> int | None:
        if self.phase != GamePhase.QUESTION_ACTIVE or self.question_started_at is None:
            return None
        elapsed = time.monotonic() - self.question_started_at
        return max(0, int(QUESTION_DURATION_SECONDS - elapsed))

    @property
    def intro_slides(self) -> tuple[str, ...]:
        """The names of the intro slides this quiz shows, in order."""
        if any(q.distribution == LOGNORMAL for q in self.questions):
            return INTRO_SLIDES
        return tuple(name for name in INTRO_SLIDES if name != "factor")

    @property
    def intro_slide_count(self) -> int:
        return len(self.intro_slides)

    @property
    def intro_slide_name(self) -> str:
        """The intro slide on screen; intro_slide is its place in intro_slides."""
        slides = self.intro_slides
        return slides[min(self.intro_slide, len(slides) - 1)]

    @property
    def current_question(self) -> Question | None:
        if 0 <= self.current_question_index < len(self.questions):
            return self.questions[self.current_question_index]
        return None

    def question_label(self, index: int | None = None) -> str:
        """"Practice" for a practice question, else "Question N" counting only real ones."""
        if index is None:
            index = self.current_question_index
        if not 0 <= index < len(self.questions):
            return ""
        if self.questions[index].practice:
            return "Practice"
        number = sum(1 for q in self.questions[: index + 1] if not q.practice)
        return f"Question {number}"

    def get_current_estimates(self) -> list[Estimate]:
        """Get all estimates for the current question."""
        return [
            p.estimates[self.current_question_index]
            for p in self.participants.values()
            if self.current_question_index in p.estimates
        ]

    def get_question_results(self) -> list[dict]:
        """Get per-participant results for the current question, sorted by points descending."""
        qi = self.current_question_index
        question = self.current_question
        if question is None:
            return []
        results = []
        for p in self.participants.values():
            if qi not in p.estimates:
                continue
            est = p.estimates[qi]
            try:
                crps = crps_estimate(question.distribution, est.mu, est.sigma, question.answer)
            except ValueError:
                crps = math.inf  # it scored 0 at the reveal, see _score_current_question
            points = p.scores.get(qi, 0.0)
            results.append({
                "nickname": p.nickname,
                "participant_id": p.id,
                "mu": est.mu,
                "sigma": est.sigma,
                "dist": est.dist,
                "crps": crps,
                "points": points,
            })
        results.sort(key=lambda r: r["points"], reverse=True)
        return results

    def sigma_what_if(self, participant_id: str) -> list[dict]:
        """The player's own estimate re-scored with half, the same and twice the width.

        Shown after a practice reveal to teach what the uncertainty does to the points.
        A lognormal width is the logarithm of the factor, so half as wide is the factor's
        square root and twice as wide its square. Empty before the answer is revealed
        (the points would give it away) and for a player without an estimate.
        """
        question = self.current_question
        participant = self.participants.get(participant_id)
        if question is None or participant is None or self.phase not in _REVEALED_PHASES:
            return []
        est = participant.estimates.get(self.current_question_index)
        if est is None:
            return []
        rows = []
        for label, width in (("Half as wide", 0.5), ("Your answer", 1), ("Twice as wide", 2)):
            sigma = est.sigma**width if est.dist == LOGNORMAL else est.sigma * width
            try:
                points = points_estimate(
                    est.dist, est.mu, sigma, question.answer, question.scale
                )
            except ValueError:
                return []  # a width at the edge of what a float holds cannot be halved/doubled
            rows.append({"label": label, "sigma": sigma, "points": points})
        return rows


def _validate_estimate(dist: str, mu: float, sigma: float) -> None:
    """Raise ValueError, with a message for the player, if an estimate cannot be scored."""
    if dist == LOGNORMAL:
        if not math.isfinite(mu):
            raise ValueError("Best guess must be a real number")
        if mu <= 0:
            raise ValueError("Best guess must be greater than zero")
        if not math.isfinite(sigma):
            raise ValueError("Factor must be a real number")
        if sigma <= 1:
            raise ValueError("Factor must be greater than 1")
        if sigma > MAX_FACTOR:
            raise ValueError("Factor must be at most 1 million")
        # The 68% range is drawn on a log axis, so both of its ends must be usable numbers.
        if mu / sigma == 0:
            raise ValueError("Best guess must be a larger number")
        if math.isinf(mu * sigma):
            raise ValueError("Best guess must be a smaller number")
        return
    if not math.isfinite(mu):
        raise ValueError("Estimate must be a real number")
    if not math.isfinite(sigma):
        raise ValueError("Uncertainty must be a real number")
    if sigma <= 0:
        raise ValueError("Uncertainty must be greater than zero")


class GameManager:
    """Manages game state and broadcasts updates to connected clients."""

    def __init__(self, questions: list[Question], slug: str | None = None) -> None:
        self.state = GameState(questions=list(questions))
        self.slug = slug
        self._subscribers: list[asyncio.Queue[str]] = []
        self._auto_advance_task: asyncio.Task | None = None
        self._shutting_down = False

    _MAX_SUBSCRIBERS = 500

    def subscribe(self) -> asyncio.Queue[str]:
        """Subscribe to state updates. Returns a queue that receives update events."""
        if len(self._subscribers) >= self._MAX_SUBSCRIBERS:
            raise ConnectionError("Too many active SSE connections")
        queue: asyncio.Queue[str] = asyncio.Queue()
        self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        """Unsubscribe from state updates."""
        if queue in self._subscribers:
            self._subscribers.remove(queue)

    async def broadcast(self, event: str = "state_update") -> None:
        """Broadcast an event to all subscribers."""
        for queue in self._subscribers:
            await queue.put(event)

    async def shutdown(self) -> None:
        """Signal all subscribers to disconnect."""
        self._shutting_down = True
        for queue in self._subscribers:
            await queue.put(None)

    async def add_participant(self, participant_id: str, nickname: str) -> Participant:
        """Add a new participant to the game."""
        nickname = sanitize_nickname(nickname)[:64]
        if not nickname:
            raise ValueError("Nickname cannot be empty")
        existing = {p.nickname.casefold() for p in self.state.participants.values()}
        if nickname.casefold() in existing:
            raise ValueError("Nickname already taken")
        participant = Participant(id=participant_id, nickname=nickname)
        self.state.participants[participant_id] = participant
        await self.broadcast("participant_joined")
        return participant

    async def submit_estimate(
        self, participant_id: str, mu: float, sigma: float
    ) -> None:
        """Submit an estimate for the current question."""
        if participant_id not in self.state.participants:
            raise ValueError("Participant not found")
        if self.state.phase != GamePhase.QUESTION_ACTIVE:
            raise ValueError("Not accepting estimates")
        if self.state.question_started_at is not None:
            elapsed = time.monotonic() - self.state.question_started_at
            if elapsed > QUESTION_DURATION_SECONDS + GRACE_PERIOD_SECONDS:
                raise ValueError("Time expired")
        question = self.state.current_question
        dist = question.distribution if question else NORMAL
        _validate_estimate(dist, mu, sigma)
        estimate = Estimate(mu=mu, sigma=sigma, dist=dist)
        self.state.participants[participant_id].estimates[
            self.state.current_question_index
        ] = estimate
        await self.broadcast("estimate_submitted")

    async def advance_phase(self) -> None:
        """Advance to the next phase in the quiz flow."""
        if self.state.phase == GamePhase.INTRO:
            if self.state.intro_slide < self.state.intro_slide_count - 1:
                self.state.intro_slide += 1
                await self.broadcast("phase_changed")
                return
            self.state.intro_slide = 0
            await self._enter_question()
            return

        transitions = {
            GamePhase.LOBBY: GamePhase.INTRO,
            GamePhase.QUESTION_INTRO: GamePhase.QUESTION_ACTIVE,
            GamePhase.QUESTION_ACTIVE: GamePhase.SHOW_DISTRIBUTION,
            GamePhase.SHOW_DISTRIBUTION: GamePhase.REVEAL_ANSWER,
            GamePhase.REVEAL_ANSWER: GamePhase.QUESTION_SCORES,
            GamePhase.QUESTION_SCORES: self._leaderboard_or_next_question,
            GamePhase.LEADERBOARD: self._next_question_or_end,
        }

        next_phase = transitions.get(self.state.phase)
        if callable(next_phase):
            next_phase = next_phase()
        if next_phase:
            if next_phase == GamePhase.REVEAL_ANSWER:
                self._score_current_question()
            self.state.phase = next_phase
            if next_phase == GamePhase.QUESTION_ACTIVE:
                self.state.question_started_at = time.monotonic()
                self.state.question_deadline = time.time() + QUESTION_DURATION_SECONDS
            else:
                self.state.question_started_at = None
                self.state.question_deadline = None
            await self.broadcast("phase_changed")

    async def start_quiz(self) -> None:
        """Skip intro and jump directly to the first question."""
        self.state.intro_slide = 0
        await self._enter_question()

    async def back_slide(self) -> None:
        """Go back one intro slide. No-op if not in INTRO or already at slide 0."""
        if self.state.phase == GamePhase.INTRO and self.state.intro_slide > 0:
            self.state.intro_slide -= 1
            await self.broadcast("phase_changed")

    async def _enter_question(self) -> None:
        question = self.state.current_question
        if question and question.intro:
            self.state.phase = GamePhase.QUESTION_INTRO
            await self.broadcast("phase_changed")
        else:
            await self._enter_question_active()

    async def _enter_question_active(self) -> None:
        self.state.phase = GamePhase.QUESTION_ACTIVE
        self.state.question_started_at = time.monotonic()
        self.state.question_deadline = time.time() + QUESTION_DURATION_SECONDS
        await self.broadcast("phase_changed")

    def _score_current_question(self) -> None:
        question = self.state.current_question
        if question is None:
            return
        qi = self.state.current_question_index
        for participant in self.state.participants.values():
            if qi not in participant.estimates or qi in participant.scores:
                continue
            est = participant.estimates[qi]
            try:
                points = points_estimate(
                    question.distribution, est.mu, est.sigma, question.answer, question.scale
                )
            except ValueError as exc:
                # One estimate that cannot be scored must not stop the reveal for the room.
                logger.error("Scored 0 points for %r: %s", est, exc)
                points = 0.0
            participant.scores[qi] = points
            if question.practice:
                participant.practice_indexes.add(qi)

    def _leaderboard_or_next_question(self) -> GamePhase:
        """Show the standings, except after a practice question, which does not change them."""
        question = self.state.current_question
        if question and question.practice:
            return self._next_question_or_end()
        return GamePhase.LEADERBOARD

    def _next_question_or_end(self) -> GamePhase:
        """Move to next question or end the game."""
        if self.state.current_question_index < len(self.state.questions) - 1:
            self.state.current_question_index += 1
            question = self.state.current_question
            if question and question.intro:
                return GamePhase.QUESTION_INTRO
            return GamePhase.QUESTION_ACTIVE
        return GamePhase.END

    async def reset(self) -> None:
        """Reset the game to initial state.

        A game opened by quiz code re-reads its quiz, so a file uploaded again under the
        same code takes effect here without a restart. If the new file is missing or does
        not parse, the questions already loaded stay.
        """
        questions = self.state.questions
        if self.slug is not None:
            from bayesian_quiz.questions import load_quiz

            try:
                questions = load_quiz(self.slug)
            except (FileNotFoundError, ValueError) as exc:
                logger.error("Quiz %r not reloaded, keeping the loaded questions: %s",
                             self.slug, exc)
        self.state = GameState(questions=list(questions))
        await self.broadcast("phase_changed")


games: dict[str, GameManager] = {}


def get_or_create_game(slug: str) -> GameManager:
    if slug not in games:
        from bayesian_quiz.questions import load_quiz
        games[slug] = GameManager(load_quiz(slug), slug=slug)
    return games[slug]

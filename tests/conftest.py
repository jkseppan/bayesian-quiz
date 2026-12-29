import atexit
import os
import shutil
import tempfile

# Force, don't setdefault: a QUIZMASTER_PASS exported in the developer's shell
# would otherwise be baked into the app at import time and break auth in tests.
os.environ["QUIZMASTER_PASS"] = "test-password"

# Recorded nights hold answers and nicknames: tests never write them into the repository.
# This directory is for whatever runs outside a test; each test gets its own (see below).
os.environ["NIGHTS_DIR"] = tempfile.mkdtemp(prefix="bayesian-quiz-nights-")

import pytest

from bayesian_quiz.state import GameManager, GamePhase

atexit.register(shutil.rmtree, os.environ["NIGHTS_DIR"], ignore_errors=True)


@pytest.fixture(autouse=True)
def _nights_dir(tmp_path, monkeypatch):
    """Every test records into a directory of its own, so no test resumes another's night."""
    monkeypatch.setenv("NIGHTS_DIR", str(tmp_path / "nights"))


@pytest.fixture
def two_question_game() -> GameManager:
    from bayesian_quiz.state import Question
    return GameManager([
        Question(text="Q1", answer=100.0, scale=50.0),
        Question(text="Q2", answer=200.0, scale=100.0),
    ])


async def advance_to(gm: GameManager, target: GamePhase) -> None:
    phase_order = [
        GamePhase.LOBBY,
        GamePhase.INTRO,
        GamePhase.QUESTION_INTRO,
        GamePhase.QUESTION_ACTIVE,
        GamePhase.SHOW_DISTRIBUTION,
        GamePhase.REVEAL_ANSWER,
        GamePhase.QUESTION_SCORES,
        GamePhase.LEADERBOARD,
    ]
    while gm.state.phase != target:
        current_idx = phase_order.index(gm.state.phase)
        target_idx = phase_order.index(target)
        if current_idx >= target_idx:
            break
        await gm.advance_phase()

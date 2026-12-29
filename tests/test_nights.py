"""Recorded nights: the journal, exact restore, the night export and the replay."""

import asyncio
import dataclasses
import json
import logging
import time

import pytest

from bayesian_quiz import nights
from bayesian_quiz.nights import Night, RecordedGameManager
from bayesian_quiz.questions import parse_quiz_file
from bayesian_quiz.state import GameManager, GamePhase, Question, games, get_or_create_game

QUIZ = """\
Question: How old is Python?
Answer: 35
Unit: years
Scale: 10

Intro: Some context before the timer.
Question: How many contributors?
Answer: 3100
Unit: people
Scale: 1000

Question: Mass of the Higgs boson?
Answer: 125.25
Unit: GeV
Scale: 25
"""
SLUG = "nightly"
HAS_DISTRIBUTIONS = "distribution" in {f.name for f in dataclasses.fields(Question)}
CLOCK = ("question_deadline", "seconds_remaining")


@pytest.fixture
def anyio_backend():
    return "asyncio"  # the journal's clock and the auto-advance are asyncio tasks, as in the app


@pytest.fixture(autouse=True)
def _quiz(monkeypatch):
    monkeypatch.setenv("QUIZ_NIGHTLY", QUIZ)
    games.pop(SLUG, None)
    yield
    crash(games.pop(SLUG, None))


def crash(game) -> None:
    """Drop a game the way SIGKILL would: nothing more is written, no goodbye."""
    if game is None:
        return
    for task in (getattr(game, "_tick_task", None), game._auto_advance_task):
        if task is not None and not task.done():
            try:
                task.cancel()
            except RuntimeError:
                pass  # its event loop is gone already
    if isinstance(game, RecordedGameManager):
        game._journal.close()


def restart(slug: str = SLUG) -> RecordedGameManager:
    """Kill the game and open it again from its journal, as a new process would."""
    crash(games.pop(slug, None))
    return get_or_create_game(slug)


def add_record(path, record: dict) -> None:
    """Write into a journal behind the game's back: what a dead server left there."""
    with open(path, "a") as f:
        f.write(json.dumps(record) + "\n")


def records(game: RecordedGameManager, kind: str | None = None) -> list[dict]:
    found = [json.loads(line) for line in game.journal_path.read_text().splitlines()]
    return [r for r in found if kind is None or r["type"] == kind]


def fingerprint(game: GameManager) -> dict:
    """Everything a screen can show, in the order it would show it."""
    state = game.state
    return {
        "phase": state.phase,
        "intro_slide": state.intro_slide,
        "question": state.current_question_index,
        "show_report": state.show_report,
        "open": state.question_deadline is not None,
        "players": [
            (p.id, p.nickname,
             [(qi, dataclasses.astuple(e)) for qi, e in p.estimates.items()],
             list(p.scores.items()), p.total_score,
             sorted(getattr(p, "practice_indexes", ())))
            for p in state.participants.values()
        ],
        "leaderboard": [
            p.id for p in sorted(state.participants.values(),
                                 key=lambda p: p.total_score, reverse=True)
        ],
        "results": [(r["participant_id"], r["points"]) for r in state.get_question_results()],
    }


def without_clock(export: dict) -> dict:
    return {k: v for k, v in export.items() if k not in CLOCK}


def a_night():
    """A whole quiz as steps: late joiners, ties, changed answers, questions left out."""
    def join(pid, name):
        return lambda g: g.add_participant(pid, name)

    def answer(pid, mu, sigma):
        return lambda g: g.submit_estimate(pid, mu, sigma)

    def advance(g):
        return g.advance_phase()

    return [
        join("id-ada", "Ada"), join("id-bob", "Bob"),
        advance, advance, lambda g: g.back_slide(), join("id-cy", "Cy  Twombly"),
        lambda g: g.start_quiz(),
        answer("id-ada", 30.0, 5.0), answer("id-bob", 31.0, 4.0), answer("id-cy", 31.0, 4.0),
        answer("id-ada", 34.5, 3.0),
        advance, advance, advance, advance,
        join("id-dee", "Dee"),
        advance, advance,
        answer("id-dee", 2500.0, 800.0), answer("id-ada", 100.0, 10.0),
        answer("id-ada", 3000.0, 500.0),
        advance, advance, advance, advance, advance,
        answer("id-cy", 125.0, 1.0),
        advance, advance, advance, advance, advance,
        lambda g: nights.set_show_report(g, True),
        advance,
        lambda g: nights.set_show_report(g, False),
    ]


# ------------------------------------------------------------------ recording


@pytest.mark.anyio
async def test_every_event_is_on_disk_when_the_call_returns():
    game = get_or_create_game(SLUG)
    assert isinstance(game, RecordedGameManager)
    assert game.journal_path.parent == nights.nights_dir() / SLUG
    assert game.journal_path.name == f"{game.night_id}.jsonl"
    assert [r["type"] for r in records(game)] == ["night"]  # the night exists from the start

    await game.add_participant("id-ada", "  Ada  ")
    header, join = records(game)
    assert header["type"] == "night"
    assert header["night_id"] == game.night_id
    assert [q["answer"] for q in header["questions"]] == [35.0, 3100.0, 125.25]
    assert (join["type"], join["id"], join["nickname"]) == ("join", "id-ada", "Ada")

    await game.start_quiz()
    await game.submit_estimate("id-ada", 33.0, 2.0)
    estimate = records(game, "estimate")[-1]
    assert (estimate["id"], estimate["question"], estimate["mu"], estimate["sigma"]) == (
        "id-ada", 0, 33.0, 2.0)
    assert 0 <= estimate["open_for"] < 1
    await game.advance_phase()
    await game.advance_phase()
    reveal = records(game, "phase")[-1]
    assert reveal["phase"] == "reveal_answer"
    assert reveal["points"] == {"0": {"id-ada": game.state.participants["id-ada"].scores[0]}}


@pytest.mark.anyio
async def test_what_did_not_happen_is_not_recorded():
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    with pytest.raises(ValueError, match="already taken"):
        await game.add_participant("id-eve", "ADA")
    with pytest.raises(ValueError, match="Not accepting"):
        await game.submit_estimate("id-ada", 1.0, 1.0)
    await game.back_slide()  # not in the intro: nothing changes
    assert [r["type"] for r in records(game)] == ["night", "join"]


@pytest.mark.anyio
async def test_clock_ticks_while_a_question_is_open(monkeypatch):
    assert nights.TICK_SECONDS == 0.5
    monkeypatch.setattr(nights, "TICK_SECONDS", 0.2)  # a faster clock for the test
    game = get_or_create_game(SLUG)
    await game.start_quiz()
    await asyncio.sleep(0.5)
    ticks = records(game, "tick")
    assert len(ticks) == 2
    assert [round(t["open_for"], 1) for t in ticks] == [0.2, 0.4]
    await game.advance_phase()
    await asyncio.sleep(0.25)
    assert len(records(game, "tick")) == 2  # the question is closed: no more ticks


# -------------------------------------------------------------------- restore


@pytest.mark.anyio
async def test_a_restart_after_any_step_changes_nothing():
    """Restart after every single step; a game that never restarted is the reference."""
    reference = GameManager(parse_quiz_file(QUIZ), slug=SLUG)
    game = get_or_create_game(SLUG)
    night_id = game.night_id
    seen = set()
    for step in a_night():
        await step(reference)
        await step(game)
        seen.add(game.state.phase)
        before = game.export()
        assert fingerprint(game) == fingerprint(reference)

        game = restart()
        assert game.night_id == night_id
        assert fingerprint(game) == fingerprint(reference)
        assert without_clock(game.export()) == without_clock(before)
        game = restart()  # and once more, straight away
        assert fingerprint(game) == fingerprint(reference)
    assert seen == set(GamePhase)
    assert game.state.phase == GamePhase.END
    players = game.state.participants
    assert players["id-bob"].scores[0] == players["id-cy"].scores[0] > 0  # a tie on question 1
    assert game.state.participants["id-ada"].estimates[1].mu == 3000.0  # the later answer


@pytest.mark.anyio
async def test_participants_keep_their_ids_and_order():
    game = get_or_create_game(SLUG)
    for pid, name in [("z-last", "Zed"), ("a-first", "Amy"), ("m-mid", "Mo")]:
        await game.add_participant(pid, name)
    game = restart()
    assert list(game.state.participants) == ["z-last", "a-first", "m-mid"]
    with pytest.raises(ValueError, match="already taken"):
        await game.add_participant("other", "zed")


@pytest.mark.anyio
async def test_torn_last_line_is_dropped_and_the_journal_goes_on():
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    await game.add_participant("id-bob", "Bob")
    path = game.journal_path
    crash(games.pop(SLUG))
    whole = path.read_bytes()
    path.write_bytes(whole + b'{"type":"join","t":1.0,"id":"id-torn","nick')

    game = get_or_create_game(SLUG)
    assert list(game.state.participants) == ["id-ada", "id-bob"]
    await game.add_participant("id-cy", "Cy")
    lines = path.read_text().splitlines()
    assert all(json.loads(line) for line in lines)  # no half line left in the middle
    assert list(restart().state.participants) == ["id-ada", "id-bob", "id-cy"]


@pytest.mark.anyio
async def test_a_complete_last_line_without_its_newline_did_not_happen():
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    path = game.journal_path
    crash(games.pop(SLUG))
    path.write_bytes(path.read_bytes() + b'{"type":"join","t":1.0,"id":"id-bob","nickname":"Bob"}')
    assert list(get_or_create_game(SLUG).state.participants) == ["id-ada"]
    assert list(restart().state.participants) == ["id-ada"]


@pytest.mark.anyio
async def test_the_question_clock_counts_only_time_the_server_was_up():
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    await game.start_quiz()
    path = game.journal_path
    crash(games.pop(SLUG))
    # The server was up for 12 s of the question, then down for an hour.
    add_record(path, {"type": "tick", "t": time.time() - 3600 + 12, "open_for": 12.0})

    game = get_or_create_game(SLUG)
    assert game.state.phase == GamePhase.QUESTION_ACTIVE
    remaining = game.export()["seconds_remaining"]
    assert 17.9 < remaining <= 18.0
    assert game.state.question_deadline == pytest.approx(time.time() + 18, abs=0.2)
    await game.submit_estimate("id-ada", 30.0, 5.0)  # still open
    assert records(game, "estimate")[-1]["open_for"] == pytest.approx(12.0, abs=0.2)
    resumed = records(game, "phase")[-1]
    assert (resumed["cause"], resumed["phase"]) == ("restore", "question_active")
    assert resumed["open_for"] == pytest.approx(12.0, abs=0.1)


@pytest.mark.anyio
async def test_auto_advance_fires_once_after_the_remaining_open_time():
    game = get_or_create_game(SLUG)
    await game.start_quiz()
    path = game.journal_path
    crash(games.pop(SLUG))
    add_record(path, {"type": "tick", "t": time.time(), "open_for": 32.7})

    game = get_or_create_game(SLUG)
    assert game.state.phase == GamePhase.QUESTION_ACTIVE
    assert game.export()["seconds_remaining"] == pytest.approx(-2.7, abs=0.1)  # in the grace
    await asyncio.sleep(0.15)
    assert game.state.phase == GamePhase.QUESTION_ACTIVE
    await asyncio.sleep(0.35)
    assert game.state.phase == GamePhase.SHOW_DISTRIBUTION
    await asyncio.sleep(0.2)
    assert game.state.phase == GamePhase.SHOW_DISTRIBUTION  # once
    assert [r["phase"] for r in records(game, "phase")][-1] == "show_distribution"


@pytest.mark.anyio
async def test_a_question_that_ran_out_while_the_server_was_down_closes_at_once():
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    await game.start_quiz()
    path = game.journal_path
    crash(games.pop(SLUG))
    add_record(path, {"type": "tick", "t": time.time(), "open_for": 33.4})
    game = get_or_create_game(SLUG)
    with pytest.raises(ValueError, match="Time expired"):
        await game.submit_estimate("id-ada", 30.0, 5.0)
    await asyncio.sleep(0.05)
    assert game.state.phase == GamePhase.SHOW_DISTRIBUTION


@pytest.mark.anyio
async def test_an_old_night_is_not_resumed(monkeypatch):
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    old = game.journal_path
    monkeypatch.setenv("NIGHT_RESUME_HOURS", "0.000001")
    await asyncio.sleep(0.01)
    game = restart()
    assert game.state.phase == GamePhase.LOBBY
    assert not game.state.participants
    assert game.journal_path != old
    assert old.exists()
    assert records_of(old)[-1]["type"] == "join"  # left as it was


@pytest.mark.anyio
async def test_reset_closes_the_night_and_starts_a_new_one():
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    await game.start_quiz()
    first_id, first_path = game.night_id, game.journal_path
    await game.reset()
    assert game.night_id != first_id
    assert records_of(first_path)[-1]["type"] == "reset"
    assert nights.list_journals(SLUG) == [first_path, game.journal_path]
    second_id = game.night_id

    game = restart()  # a restart right after the reset: the new, empty night goes on
    assert game.night_id == second_id
    assert game.state.phase == GamePhase.LOBBY
    assert not game.state.participants
    await game.add_participant("id-bob", "Bob")
    game = restart()
    assert list(game.state.participants) == ["id-bob"]
    assert [p.parent.name for p in nights.list_journals()] == [SLUG, SLUG]
    assert nights.list_journals(SLUG) == [first_path, game.journal_path]


def records_of(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.mark.anyio
async def test_a_changed_quiz_file_with_the_same_number_of_questions_is_scored_again(
    monkeypatch, caplog
):
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    await game.add_participant("id-bob", "Bob")
    await game.start_quiz()
    await game.submit_estimate("id-ada", 35.0, 2.0)
    await game.submit_estimate("id-bob", 45.0, 2.0)
    await game.advance_phase()
    await game.advance_phase()
    old = {pid: p.scores[0] for pid, p in game.state.participants.items()}
    assert old["id-ada"] > old["id-bob"]

    monkeypatch.setenv("QUIZ_NIGHTLY", QUIZ.replace("Answer: 35\n", "Answer: 45\n"))
    with caplog.at_level(logging.WARNING, logger="bayesian_quiz.nights"):
        game = restart()
    assert "changed quiz file" in caplog.text
    assert "points differ" in caplog.text
    assert game.state.phase == GamePhase.REVEAL_ANSWER
    assert game.state.questions[0].answer == 45.0
    new = {pid: p.scores[0] for pid, p in game.state.participants.items()}
    assert new == pytest.approx({"id-ada": old["id-bob"], "id-bob": old["id-ada"]})
    # The journal now tells the new story, and a second restart agrees with it.
    assert Night.load(game.journal_path).export()["players"][0]["answers"][0]["points"] == (
        new["id-ada"])
    before = fingerprint(game)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="bayesian_quiz.nights"):
        assert fingerprint(restart()) == before
    assert "points differ" not in caplog.text


@pytest.mark.anyio
async def test_a_quiz_file_with_another_number_of_questions_starts_fresh(monkeypatch):
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    old = game.journal_path
    monkeypatch.setenv("QUIZ_NIGHTLY", QUIZ + "\nQuestion: One more?\nAnswer: 1\n")
    game = restart()
    assert game.state.phase == GamePhase.LOBBY
    assert not game.state.participants
    assert len(game.state.questions) == 4
    assert old.exists()


@pytest.mark.anyio
async def test_points_stay_with_the_estimate_they_were_given_for():
    """start-quiz reopens the question after the reveal: old points, new estimate."""
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    await game.add_participant("id-bob", "Bob")
    await game.start_quiz()
    await game.submit_estimate("id-ada", 35.0, 1.0)
    await game.advance_phase()
    await game.advance_phase()
    await game.start_quiz()  # question 1 is open again
    await game.submit_estimate("id-ada", 1000.0, 1.0)
    await game.submit_estimate("id-bob", 36.0, 1.0)
    await game.advance_phase()
    await game.advance_phase()
    before = fingerprint(game)
    assert before["players"][0][3][0][1] > 90  # Ada keeps the points of 35 ± 1
    assert fingerprint(restart()) == before


# ------------------------------------------------------- when the disk fails


@pytest.mark.anyio
async def test_the_game_goes_on_when_the_journal_cannot_be_written(monkeypatch, tmp_path, caplog):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x")
    monkeypatch.setenv("NIGHTS_DIR", str(blocker / "nights"))
    with caplog.at_level(logging.ERROR, logger="bayesian_quiz.nights"):
        game = get_or_create_game(SLUG)
        await game.add_participant("id-ada", "Ada")
        await game.start_quiz()
        await game.submit_estimate("id-ada", 30.0, 5.0)
        for _ in range(4):
            await game.advance_phase()
    assert game.state.phase == GamePhase.LEADERBOARD
    assert game.state.participants["id-ada"].total_score > 0
    assert caplog.text.count("CANNOT WRITE THE JOURNAL") == 1  # loud, but once
    assert game.export()["players"][0]["answers"][0]["points"] > 0


@pytest.mark.anyio
async def test_a_snapshot_heals_the_journal_after_failed_writes(monkeypatch, caplog):
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    await game.start_quiz()

    real_append = nights.Journal.append
    monkeypatch.setattr(nights.Journal, "append", _disk_full)
    with caplog.at_level(logging.ERROR, logger="bayesian_quiz.nights"):
        await game.add_participant("id-bob", "Bob")
        await game.submit_estimate("id-ada", 30.0, 5.0)
        await game.submit_estimate("id-bob", 40.0, 5.0)
        await game.advance_phase()
        await game.advance_phase()
    assert "CANNOT WRITE THE JOURNAL" in caplog.text
    lost = fingerprint(game)
    assert [r["type"] for r in records(game)] == ["night", "join", "phase"]  # nothing since

    monkeypatch.setattr(nights.Journal, "append", real_append)
    await game.advance_phase()
    assert [r["type"] for r in records(game)][-2:] == ["snapshot", "phase"]
    before = fingerprint(game)
    assert before != lost
    assert without_clock(Night.load(game.journal_path).export()) == without_clock(game.export())
    assert fingerprint(restart()) == before


def _disk_full(self, records, *, sync=True):
    raise OSError(28, "No space left on device")


@pytest.mark.anyio
async def test_a_reset_while_the_disk_was_full_still_closes_the_night(monkeypatch):
    game = get_or_create_game(SLUG)
    await game.add_participant("id-ada", "Ada")
    first = game.journal_path
    real_append = nights.Journal.append
    monkeypatch.setattr(nights.Journal, "append", _disk_full)
    await game.add_participant("id-bob", "Bob")
    monkeypatch.setattr(nights.Journal, "append", real_append)
    await game.reset()
    assert [r["type"] for r in records_of(first)] == ["night", "join", "snapshot", "reset"]
    assert Night.load(first).closed
    assert list(Night.load(first).players) == ["id-ada", "id-bob"]
    assert not restart().state.participants


def test_a_broken_journal_never_stops_a_game_from_opening(tmp_path):
    folder = nights.nights_dir() / SLUG
    folder.mkdir(parents=True)
    (folder / "20270101T000000-aaaaaa.jsonl").write_bytes(b"\x00\xff not json at all\n{}\n[1]\n")
    game = get_or_create_game(SLUG)
    assert isinstance(game, RecordedGameManager)
    assert game.state.phase == GamePhase.LOBBY


# --------------------------------------------------------------------- export


@pytest.mark.anyio
async def test_night_export_has_the_documented_shape():
    game = get_or_create_game(SLUG)
    t0 = time.time()
    await game.add_participant("id-ada", "Ada")
    await game.add_participant("id-bob", "Bob")
    await game.start_quiz()
    await game.submit_estimate("id-bob", 20.0, 4.0)
    await game.submit_estimate("id-bob", 33.0, 2.0)

    night = game.export()
    assert list(night) == [
        "format", "slug", "night_id", "started_at", "phase", "intro_slide",
        "current_question_index", "question_deadline", "seconds_remaining", "show_report",
        "questions", "players",
    ]
    assert night["format"] == "bayesian-quiz-night/1"
    assert (night["slug"], night["night_id"]) == (SLUG, game.night_id)
    assert night["started_at"] == pytest.approx(t0, abs=1)
    assert night["phase"] == "question_active"
    assert isinstance(night["seconds_remaining"], float)
    assert 29 < night["seconds_remaining"] <= 30
    assert night["show_report"] is False
    assert night["questions"][0] == {
        "index": 0, "text": "How old is Python?", "answer": 35.0, "unit": "years",
        "scale": 10.0, "distribution": "normal", "practice": False,
    }
    assert [p["id"] for p in night["players"]] == ["id-ada", "id-bob"]  # join order
    ada, bob = night["players"]
    assert ada == {"id": "id-ada", "nickname": "Ada", "joined_at": ada["joined_at"],
                   "total_score": 0, "answers": []}
    assert ada["joined_at"] == pytest.approx(t0, abs=1)
    (answer,) = bob["answers"]  # the latest estimate only
    assert answer == {
        "question": 0, "mu": 33.0, "sigma": 2.0, "dist": "normal",
        "submitted_at": answer["submitted_at"],
        "seconds_into_question": answer["seconds_into_question"], "points": None,
    }
    assert answer["submitted_at"] == pytest.approx(t0, abs=1)
    assert 0 <= answer["seconds_into_question"] < 1
    json.dumps(night, allow_nan=False)

    await game.advance_phase()
    assert game.export()["seconds_remaining"] is None
    assert game.export()["players"][1]["answers"][0]["points"] is None  # not revealed yet
    await game.advance_phase()
    revealed = game.export()["players"][1]
    assert revealed["answers"][0]["points"] == revealed["total_score"] > 0


@pytest.mark.anyio
async def test_export_from_the_journal_equals_the_live_game_at_every_step():
    game = get_or_create_game(SLUG)
    for step in a_night():
        await step(game)
        live = game.export()
        offline = Night.load(game.journal_path).export()
        assert {k: v for k, v in offline.items() if k != "seconds_remaining"} == {
            k: v for k, v in live.items() if k != "seconds_remaining"}
    assert live["phase"] == "end"
    assert [p["nickname"] for p in live["players"]] == ["Ada", "Bob", "Cy Twombly", "Dee"]


def test_export_of_a_game_that_is_not_recorded():
    game = GameManager([Question(text="Q", answer=1.0)])
    night = nights.export_game(game)
    assert (night["format"], night["night_id"], night["phase"]) == (
        "bayesian-quiz-night/1", None, "lobby")


# --------------------------------------------------------------------- replay


@pytest.mark.anyio
async def test_replay_gives_the_state_after_each_record(monkeypatch):
    monkeypatch.setattr(nights, "TICK_SECONDS", 0.1)
    game = get_or_create_game(SLUG)
    exports = []
    for step in a_night()[:11]:  # up to the answers to question 1
        await step(game)
        exports.append(without_clock(game.export()))
    await asyncio.sleep(0.15)  # one clock tick

    steps = list(nights.iter_replay(game.journal_path))
    assert [record["type"] for record, _night in steps][:3] == ["night", "join", "join"]
    assert "tick" not in {record["type"] for record, _night in steps}
    assert len(steps) == 1 + len(exports)
    replayed = [without_clock(night.export())
                for _record, night in nights.iter_replay(game.journal_path)][1:]
    assert replayed == exports
    with_ticks = [r["type"] for r, _n in nights.iter_replay(game.journal_path, ticks=True)]
    assert with_ticks.count("tick") == 1


# ---------------------------------------------------------------- room report


@pytest.mark.anyio
async def test_show_report_only_at_the_end_and_it_survives_a_restart():
    game = get_or_create_game(SLUG)
    queue = game.subscribe()
    assert await game.set_show_report(True) is False  # lobby: no effect
    assert queue.empty()
    assert [r["type"] for r in records(game)] == ["night"]

    await game.start_quiz()
    while game.state.phase != GamePhase.END:
        await game.advance_phase()
    while not queue.empty():
        queue.get_nowait()
    assert await game.set_show_report(True) is True
    assert queue.get_nowait() == "phase_changed"
    assert game.export()["show_report"] is True
    assert records(game)[-1] == {"type": "report", "t": records(game)[-1]["t"], "show": True}

    game = restart()
    assert game.state.show_report is True
    assert await game.set_show_report(False) is False
    assert restart().state.show_report is False

    game = get_or_create_game(SLUG)
    await game.set_show_report(True)
    await game.reset()
    assert game.state.show_report is False


# ------------------------------------------------- lognormal, practice (PR 7)

LOG_QUIZ = """\
Question: A warm-up nobody is ranked on?
Answer: 50
Scale: 10
Practice: yes

Question: How many stars in the galaxy?
Answer: 200000000000
Unit: stars
Scale: 10
Distribution: lognormal

Question: An ordinary one?
Answer: 10
Scale: 5
"""


@pytest.mark.skipif(not HAS_DISTRIBUTIONS, reason="needs lognormal and practice questions")
@pytest.mark.anyio
async def test_lognormal_and_practice_questions_restore_exactly(monkeypatch):
    monkeypatch.setenv("QUIZ_NIGHTLY", LOG_QUIZ)
    reference = GameManager(parse_quiz_file(LOG_QUIZ), slug=SLUG)
    game = get_or_create_game(SLUG)

    def answer(pid, mu, sigma):
        return lambda g: g.submit_estimate(pid, mu, sigma)

    def advance(g):
        return g.advance_phase()

    steps = [
        lambda g: g.add_participant("id-ada", "Ada"),
        lambda g: g.add_participant("id-bob", "Bob"),
        advance, advance, advance, advance, advance,  # every intro slide, then the practice
        answer("id-ada", 48.0, 5.0), answer("id-bob", 80.0, 5.0),
        advance, advance, advance, advance,  # no leaderboard after a practice question
        answer("id-ada", 1e11, 3.0), answer("id-bob", 5e9, 1.5), answer("id-bob", 4e11, 10.0),
        advance, advance, advance, advance, advance,
        answer("id-bob", 10.0, 1.0),
        advance, advance, advance, advance, advance,
    ]
    for step in steps:
        await step(reference)
        await step(game)
        before = game.export()
        game = restart()
        assert fingerprint(game) == fingerprint(reference)
        assert without_clock(game.export()) == without_clock(before)
        offline = Night.load(game.journal_path).export()
        assert without_clock(offline) == without_clock(before)
    assert game.state.phase == GamePhase.END

    night = game.export()
    assert [q["distribution"] for q in night["questions"]] == ["normal", "lognormal", "normal"]
    assert [q["practice"] for q in night["questions"]] == [True, False, False]
    ada, bob = night["players"]
    assert [a["dist"] for a in bob["answers"]] == ["normal", "lognormal", "normal"]
    assert bob["answers"][1]["sigma"] == 10.0
    # Practice points are shown but never counted.
    assert ada["answers"][0]["points"] > 0
    assert ada["total_score"] == pytest.approx(ada["answers"][1]["points"])
    assert bob["total_score"] == pytest.approx(
        bob["answers"][1]["points"] + bob["answers"][2]["points"])
    assert records(game, "estimate")[2]["dist"] == "lognormal"

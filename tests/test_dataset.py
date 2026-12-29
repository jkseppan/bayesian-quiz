"""The anonymised dataset: what must not be in it, and what must not change."""

import csv
import json

import pytest
from test_calibration import make_night

from bayesian_quiz import dataset
from bayesian_quiz.calibration import report_from_night, z_score
from bayesian_quiz.dataset import (
    ANSWER_COLUMNS,
    QUESTION_COLUMNS,
    anonymise,
    answer_rows,
    depends_on_identities,
    find_leaks,
    write_answers_csv,
    write_dataset,
    write_night_json,
    write_questions_csv,
)


@pytest.fixture
def night():
    return make_night(players=30, questions=8, seed=41)


def all_text(paths):
    return {name: path.read_text(encoding="utf-8") for name, path in paths.items()}


# ---------------------------------------------------------------- anonymise

def test_players_get_numbered_ids_and_lose_their_nicknames(night):
    anonymous = anonymise(night)
    assert anonymous["format"] == "bayesian-quiz-night/1"
    assert anonymous["anonymised"] is True
    assert [p["id"] for p in anonymous["players"]] == [f"P{n:02d}" for n in range(1, 31)]
    for player in anonymous["players"]:
        assert "nickname" not in player
        assert player["joined_at"] is None
        assert set(player) == {"id", "joined_at", "total_score", "answers"}


def test_ids_stay_sortable_in_a_big_room():
    anonymous = anonymise(make_night(players=120, questions=3, seed=42))
    assert anonymous["players"][0]["id"] == "P001"
    assert anonymous["players"][-1]["id"] == "P120"


def test_no_nickname_and_no_participant_id_survives(night):
    text = json.dumps(anonymise(night), ensure_ascii=False)
    for player in night["players"]:
        assert player["nickname"] not in text
        assert player["id"] not in text


def test_player_order_is_shuffled(night):
    def signature(player):
        return [(a["question"], a["mu"], a["sigma"]) for a in player["answers"]]

    source = [signature(p) for p in night["players"]]
    orders = set()
    for _ in range(4):
        anonymous = anonymise(night)
        shuffled = [signature(p) for p in anonymous["players"]]
        assert sorted(shuffled) == sorted(source)        # the same players, every answer kept
        orders.add(tuple(source.index(s) for s in shuffled))
    assert len(orders) == 4                              # a fresh order each time
    assert tuple(range(len(source))) not in orders


def test_a_seed_makes_the_shuffle_repeatable(night):
    assert anonymise(night, seed=5) == anonymise(night, seed=5)
    assert anonymise(night, seed=5) != anonymise(night, seed=6)


def test_times_are_relative_to_the_start_of_the_night(night):
    anonymous = anonymise(night)
    assert anonymous["started_at"] == 0.0
    assert anonymous["night_id"] == "20270119"           # the date; not the time, not the token
    times = [a["submitted_at"] for p in anonymous["players"] for a in p["answers"]]
    assert times
    assert min(times) >= 0.0
    assert max(times) < 6 * 3600
    assert all(round(t, 1) == t for t in times)
    text = json.dumps(anonymous)
    assert str(int(night["started_at"]))[:6] not in text  # no absolute clock time anywhere
    assert "a1b2c3" not in text


def test_a_night_without_a_start_time_uses_its_earliest_time():
    night = make_night(players=5, questions=3, seed=43, missing=0.0)
    night["started_at"] = None
    night["night_id"] = None
    anonymous = anonymise(night)
    times = [a["submitted_at"] for p in anonymous["players"] for a in p["answers"]]
    assert min(times) >= 0.0
    assert max(times) < 3600
    assert anonymous["night_id"] == "undated"


def test_unknown_fields_are_not_copied(night):
    night["operator_ip"] = "203.0.113.7"
    night["players"][0]["user_agent"] = "Mozilla/5.0 (Ada's phone)"
    night["players"][0]["email"] = "ada@example.org"
    night["players"][0]["answers"][0]["ip"] = "203.0.113.9"
    night["questions"][0]["author"] = "Grace Hopper"
    text = json.dumps(anonymise(night))
    for secret in ("203.0.113", "Mozilla", "example.org", "Grace Hopper"):
        assert secret not in text


def test_text_smuggled_into_number_fields_is_dropped(night):
    night["players"][0]["answers"][0]["mu"] = "call me on 555-0199"
    night["players"][0]["total_score"] = "Ada"
    night["players"][1]["answers"][0]["points"] = float("nan")
    anonymous = anonymise(night, seed=1)
    text = json.dumps(anonymous, allow_nan=False)
    assert "555-0199" not in text
    assert "Ada" not in text


def test_questions_and_estimates_are_kept(night):
    anonymous = anonymise(night)
    assert [(q["text"], q["answer"], q["unit"], q["scale"]) for q in anonymous["questions"]] == [
        (q["text"], q["answer"], q["unit"], q["scale"]) for q in night["questions"]]
    assert sum(len(p["answers"]) for p in anonymous["players"]) == sum(
        len(p["answers"]) for p in night["players"])
    assert sorted(p["total_score"] for p in anonymous["players"]) == sorted(
        p["total_score"] for p in night["players"])


def test_the_room_report_is_unchanged_by_anonymising(night):
    before = report_from_night(night)
    for seed in (None, 1, 2):
        after = report_from_night(anonymise(night, seed))
        assert after["room"] == before["room"]
        assert sorted(json.dumps(s, sort_keys=True) for s in after["players"].values()) == sorted(
            json.dumps(s, sort_keys=True) for s in before["players"].values())


def test_practice_and_lognormal_survive(night):
    night["questions"][0]["practice"] = True
    night["questions"][1]["distribution"] = "lognormal"
    for player in night["players"]:
        for a in player["answers"]:
            if a["question"] == 1:
                a["dist"], a["sigma"] = "lognormal", 1.5
    anonymous = anonymise(night)
    assert anonymous["questions"][0]["practice"] is True
    assert anonymous["questions"][1]["distribution"] == "lognormal"
    assert report_from_night(anonymous)["room"] == report_from_night(night)["room"]


def test_anonymising_twice_is_harmless(night):
    once = anonymise(night, seed=3)
    twice = anonymise(once, seed=4)
    assert report_from_night(twice)["room"] == report_from_night(night)["room"]
    assert twice["night_id"] == "20270119"


def test_an_empty_night():
    anonymous = anonymise({"questions": [], "players": []})
    assert anonymous["players"] == []
    assert anonymous["questions"] == []


# ---------------------------------------------------------------- the files

def test_write_dataset_writes_the_three_files(night, tmp_path):
    paths = write_dataset(night, tmp_path / "out")
    assert sorted(paths) == ["answers.csv", "night.json", "questions.csv"]
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == sorted(paths)
    written = json.loads(paths["night.json"].read_text(encoding="utf-8"))
    assert written["anonymised"] is True
    assert report_from_night(written)["room"] == report_from_night(night)["room"]


def test_no_nickname_and_no_participant_id_in_any_file(night, tmp_path):
    texts = all_text(write_dataset(night, tmp_path))
    for player in night["players"]:
        for text in texts.values():
            assert player["nickname"] not in text
            assert player["id"] not in text
    assert find_leaks(night, texts) == []


def test_answers_csv(night, tmp_path):
    paths = write_dataset(night, tmp_path, seed=7)
    with open(paths["answers.csv"], newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert tuple(rows[0]) == ANSWER_COLUMNS
    assert len(rows) == sum(len(p["answers"]) for p in night["players"])
    answers = {q["index"]: q["answer"] for q in night["questions"]}
    for row in rows[:40]:
        z = z_score(float(row["mu"]), float(row["sigma"]), answers[int(row["question"])])
        assert float(row["z"]) == pytest.approx(z)
        assert row["hit68"] == str(int(abs(z) <= 1.0))
        assert row["night"] == "20270119"
        assert row["player"].startswith("P")
    hits = sum(int(row["hit68"]) for row in rows)
    room = report_from_night(night)["room"]
    assert hits == round(room["hit68"]["estimate"] * room["n_answers"])


def test_questions_csv(night, tmp_path):
    paths = write_dataset(night, tmp_path)
    with open(paths["questions.csv"], newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert tuple(rows[0]) == QUESTION_COLUMNS
    assert [row["text"] for row in rows] == [q["text"] for q in night["questions"]]
    assert sum(int(row["n_answers"]) for row in rows) == sum(
        len(p["answers"]) for p in night["players"])


def test_writers_refuse_a_night_that_was_not_anonymised(night, tmp_path):
    for writer in (write_night_json, write_answers_csv, write_questions_csv):
        with pytest.raises(ValueError, match="anonymise"):
            writer(night, tmp_path / "leak")
    assert not (tmp_path / "leak").exists()


def test_output_does_not_depend_on_who_played(night):
    assert depends_on_identities(night) is False


def test_write_dataset_refuses_when_an_identity_would_get_through(night, tmp_path, monkeypatch):
    real = dataset._anonymise

    def leaky(source, order):
        anonymous = real(source, order)
        for position, player in zip(order, anonymous["players"], strict=True):
            player["note"] = source["players"][position]["nickname"][:3]
        return anonymous

    monkeypatch.setattr(dataset, "_anonymise", leaky)
    assert depends_on_identities(night) is True
    with pytest.raises(ValueError, match="nicknames or participant ids"):
        write_dataset(night, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_nickname_that_is_also_a_number_does_not_block_the_export(tmp_path):
    night = make_night(players=6, questions=4, seed=44)
    night["players"][0]["nickname"] = "42"
    night["players"][1]["nickname"] = "normal"
    paths = write_dataset(night, tmp_path)
    assert paths["night.json"].exists()


def test_find_leaks_reports_what_it_finds(night):
    nickname = night["players"][2]["nickname"]
    leaks = find_leaks(night, {"notes.txt": f"thanks to {nickname} for the questions",
                               "clean.txt": "nothing here"})
    assert leaks == [f"notes.txt: nickname {nickname!r}"]


def test_answer_rows_are_ordered_by_question_then_player(night):
    rows = answer_rows(anonymise(night, seed=8))
    keys = [(row["question"], row["player"]) for row in rows]
    assert keys == sorted(keys)

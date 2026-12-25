"""Tests for the quiz checker command."""

import json

import pytest

from bayesian_quiz.check import apply_updates, check_text, main

GOOD = (
    "Question: How old is Python?\n"
    "Answer: 35.8\n"
    "Unit: years\n"
    "Scale: 5\n"
    "Factoid: Named after Monty Python.\n"
)


def _messages(report, level):
    return [f.message for f in report.findings if f.level == level]


class TestCheckText:
    def test_clean_file(self, tmp_path):
        report = check_text(GOOD, tmp_path / "q.txt")
        assert report.questions == 1
        assert report.findings == []

    def test_empty_file_is_an_error(self, tmp_path):
        report = check_text("\n\n", tmp_path / "q.txt")
        assert report.errors == 1

    def test_parse_error_reports_line_and_keeps_going(self, tmp_path):
        text = GOOD + "\nQuestion: Broken\nAnswer: many\n\n" + GOOD.replace("old", "tall")
        report = check_text(text, tmp_path / "q.txt")
        assert report.questions == 3
        errors = [f for f in report.findings if f.level == "error"]
        assert len(errors) == 1
        assert errors[0].line == 7
        assert "Bad number for Answer" in errors[0].message

    def test_missing_unit_and_scale_warn(self, tmp_path):
        report = check_text("Question: Q?\nAnswer: 1\n", tmp_path / "q.txt")
        warnings = _messages(report, "warning")
        assert any("no Scale" in w for w in warnings)
        assert any("no Unit" in w for w in warnings)

    @pytest.mark.parametrize("scale", ["0", "-3", "inf", "nan"])
    def test_bad_scale_is_an_error(self, tmp_path, scale):
        report = check_text(GOOD.replace("Scale: 5", f"Scale: {scale}"), tmp_path / "q.txt")
        assert any("Scale must be a positive number" in e for e in _messages(report, "error"))

    def test_non_finite_answer_is_an_error(self, tmp_path):
        report = check_text(GOOD.replace("35.8", "inf"), tmp_path / "q.txt")
        assert any("not a finite number" in e for e in _messages(report, "error"))

    def test_unknown_field_warns(self, tmp_path):
        report = check_text(GOOD.replace("Factoid", "Factiod"), tmp_path / "q.txt")
        assert any("unknown field 'factiod'" in w for w in _messages(report, "warning"))

    def test_note_fields_are_known(self, tmp_path):
        text = GOOD + "Source: https://example.org\nId: py-01\nTheme: Python\nChecked: yes\n"
        assert check_text(text, tmp_path / "q.txt").findings == []

    def test_long_question_warns(self, tmp_path):
        text = GOOD.replace("How old is Python?", "How old " * 40 + "?")
        report = check_text(text, tmp_path / "q.txt")
        assert any("hard to read" in w for w in _messages(report, "warning"))

    def test_duplicate_question_warns(self, tmp_path):
        report = check_text(GOOD + "\n" + GOOD, tmp_path / "q.txt")
        assert any("same question" in w for w in _messages(report, "warning"))

    def test_unbalanced_markup_warns(self, tmp_path):
        report = check_text(GOOD.replace("Monty Python", "*Monty Python"), tmp_path / "q.txt")
        assert any("odd number of *" in w for w in _messages(report, "warning"))

    def test_escaped_asterisk_and_code_are_fine(self, tmp_path):
        text = GOOD.replace("Monty Python", r"`a * b` and 2 \* 3 and *Monty*")
        assert check_text(text, tmp_path / "q.txt").findings == []


class TestScaleAgainstRoom:
    def test_scale_that_fits_sigma_is_quiet(self, tmp_path):
        report = check_text(GOOD + "Sigma: 3.5\n", tmp_path / "q.txt")
        assert report.findings == []

    def test_scale_too_harsh_warns_with_suggestion(self, tmp_path):
        report = check_text(GOOD + "Sigma: 40\n", tmp_path / "q.txt")
        warnings = _messages(report, "warning")
        assert len(warnings) == 1
        assert "outside 60 to 90" in warnings[0]
        assert "try Scale" in warnings[0]

    def test_scale_too_generous_warns(self, tmp_path):
        report = check_text(GOOD + "Sigma: 0.2\n", tmp_path / "q.txt")
        assert any("outside 60 to 90" in w for w in _messages(report, "warning"))

    def test_non_positive_sigma_is_an_error(self, tmp_path):
        report = check_text(GOOD + "Sigma: 0\n", tmp_path / "q.txt")
        assert any("Sigma must be positive" in e for e in _messages(report, "error"))


FETCH_SCRIPT = """\
import json, sys
if "--replay" in sys.argv:
    print(json.load(open(sys.argv[sys.argv.index("--replay") + 1]))["value"])
else:
    print({today})
"""


@pytest.fixture
def quiz_with_fetch(tmp_path, monkeypatch):
    """A quiz whose question has a Fetch script; `uv` is hidden so plain python runs it."""
    monkeypatch.setattr("bayesian_quiz.check.shutil.which", lambda name: None)
    fetch_dir = tmp_path / "fetch"
    (fetch_dir / "snapshots").mkdir(parents=True)

    def make(today: float, snapshot: float | None = None):
        (fetch_dir / "age.py").write_text(FETCH_SCRIPT.format(today=today))
        if snapshot is not None:
            (fetch_dir / "snapshots" / "age.json").write_text(json.dumps({"value": snapshot}))
        path = tmp_path / "q.txt"
        path.write_text(GOOD + "Fetch: fetch/age.py\nTolerance: 0.05\n")
        return path

    return make


class TestFetch:
    def test_missing_script_is_an_error(self, tmp_path):
        report = check_text(GOOD + "Fetch: fetch/nope.py\n", tmp_path / "q.txt")
        assert any("Fetch script not found" in e for e in _messages(report, "error"))

    def test_scripts_do_not_run_by_default(self, quiz_with_fetch):
        path = quiz_with_fetch(today=99.0)
        assert check_text(path.read_text(), path).findings == []

    def test_fresh_answer_is_quiet(self, quiz_with_fetch):
        path = quiz_with_fetch(today=35.8)
        report = check_text(path.read_text(), path, fetch=True)
        assert report.findings == []
        assert report.updates == {}

    def test_stale_answer_warns_and_offers_update(self, quiz_with_fetch):
        path = quiz_with_fetch(today=36.1)
        report = check_text(path.read_text(), path, fetch=True)
        assert any("today's value is 36.1" in w for w in _messages(report, "warning"))
        assert report.updates == {2: "36.1"}

    def test_replay_matches_snapshot(self, quiz_with_fetch):
        path = quiz_with_fetch(today=1.0, snapshot=35.8)
        assert check_text(path.read_text(), path, replay=True).findings == []

    def test_replay_without_snapshot_warns(self, quiz_with_fetch):
        path = quiz_with_fetch(today=1.0)
        report = check_text(path.read_text(), path, replay=True)
        assert any("no stored snapshot" in w for w in _messages(report, "warning"))


class TestApplyUpdates:
    def test_rewrites_only_the_answer_line(self):
        assert apply_updates(GOOD, {2: "36.1"}) == GOOD.replace("35.8", "36.1")


class TestMain:
    def test_sample_quiz_passes(self, capsys):
        assert main(["sample"]) == 0
        assert "3 question(s), 0 error(s), 0 warning(s)" in capsys.readouterr().out

    def test_errors_give_exit_status_1(self, tmp_path, capsys):
        path = tmp_path / "bad.txt"
        path.write_text("Question: Q?\nAnswer: x\n")
        assert main([str(path)]) == 1
        assert f"{path}:1: error:" in capsys.readouterr().out

    def test_strict_fails_on_warnings(self, tmp_path):
        path = tmp_path / "warn.txt"
        path.write_text("Question: Q?\nAnswer: 1\n")
        assert main([str(path)]) == 0
        assert main([str(path), "--strict"]) == 1

    def test_unknown_quiz(self, capsys):
        assert main(["no_such_quiz_xyz"]) == 1

    def test_update_writes_todays_answer(self, quiz_with_fetch):
        path = quiz_with_fetch(today=36.1)
        assert main([str(path), "--fetch", "--update"]) == 0
        assert "Answer: 36.1\n" in path.read_text()


def test_small_scale_warns_about_the_sigma_input(tmp_path):
    text = "Question: What is R squared?\nAnswer: 0.75\nUnit: R2\nScale: 0.08\nFactoid: f\n"
    report = check_text(text, tmp_path / "q.txt")
    assert any("smaller unit" in w for w in _messages(report, "warning"))

"""Tests for the fetch-script helper and the sample fetch script."""

import datetime
import importlib.util
import json
import sys
from pathlib import Path

import pytest

FETCH_DIR = Path(__file__).parent.parent / "quizzes" / "fetch"


def _load(name: str):
    sys.path.insert(0, str(FETCH_DIR))
    try:
        spec = importlib.util.spec_from_file_location(name, FETCH_DIR / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(FETCH_DIR))


@pytest.fixture
def quizfetch():
    return _load("quizfetch")


def test_live_then_replay_gives_the_same_value(quizfetch, monkeypatch):
    calls = []

    def fake_download(url):
        calls.append(url)
        return json.dumps({"releases": {"1.0": [], "1.1": [], "2.0": []}}).encode()

    monkeypatch.setattr(quizfetch, "_download", fake_download)
    urls = {"pypi": "https://pypi.org/pypi/example/json"}

    def answer(get, today):
        get("pypi")  # asking twice must not download twice
        return len(get("pypi").json()["releases"])

    value, snapshot = quizfetch.compute(urls, answer)
    assert value == 3.0
    assert calls == [urls["pypi"]]
    assert snapshot["value"] == 3.0

    monkeypatch.setattr(quizfetch, "_download", lambda url: pytest.fail("network in replay"))
    stored = json.loads(json.dumps(snapshot))
    replayed, again = quizfetch.compute(urls, answer, replay=stored)
    assert replayed == 3.0
    assert again["date"] == snapshot["date"]


def test_replay_uses_the_stored_date(quizfetch):
    snapshot = {"date": "2027-01-19", "value": 0, "responses": {}}
    value, _ = quizfetch.compute({}, lambda get, today: today.year, replay=snapshot)
    assert value == 2027.0


def test_sample_script_matches_its_snapshot(quizfetch):
    script = _load("python_age")
    snapshot = json.loads((FETCH_DIR / "snapshots" / "python_age.json").read_text())
    value, _ = quizfetch.compute(script.URLS, script.answer, replay=snapshot)
    assert value == snapshot["value"]


def test_python_age_on_the_quiz_night(quizfetch):
    script = _load("python_age")
    assert script.answer(None, datetime.date(2027, 1, 19)) == 35.9

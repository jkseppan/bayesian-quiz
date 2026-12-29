"""The calibration reports where people meet them: endpoint, END screens, command line."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from bayesian_quiz import calibration, night_cli
from bayesian_quiz.app import app
from bayesian_quiz.state import games

_AUTH = ("quizmaster", "test-password")
SLUG = "reportnight"
QUIZ = "\n\n".join(
    f"Question: Question number {i}?\nAnswer: {answer}\nUnit: things\nScale: {scale}"
    for i, (answer, scale) in enumerate([(35, 10), (3100, 1000), (125.25, 5), (12, 4), (640, 200)])
)
# (nickname, how far off each estimate is in units of the stated width)
PLAYERS = [("ada", 0.3), ("grace", 1.6), ("alan", -2.5), ("emmy", 0.9)]


@pytest.fixture(autouse=True)
def _quiz(monkeypatch):
    monkeypatch.setenv("QUIZ_REPORTNIGHT", QUIZ)
    games.pop(SLUG, None)
    yield
    games.pop(SLUG, None)


def _play_to_end() -> tuple[TestClient, dict[str, TestClient]]:
    host = TestClient(app)
    phones = {}
    for nickname, _ in PLAYERS:
        phone = TestClient(app)
        assert phone.post(f"/api/register?{SLUG}", data={"nickname": nickname}).status_code == 200
        phones[nickname] = phone
    lurker = TestClient(app)
    lurker.post(f"/api/register?{SLUG}", data={"nickname": "lurker"})
    phones["lurker"] = lurker
    game = None
    assert host.post(f"/api/start-quiz?{SLUG}", auth=_AUTH).status_code == 200
    for _ in range(200):
        game = games[SLUG]
        phase = game.state.phase.value
        if phase == "end":
            break
        if phase == "question_active":
            question = game.state.current_question
            for nickname, off in PLAYERS:
                sigma = question.scale / 2
                response = phones[nickname].post(
                    f"/api/estimate?{SLUG}",
                    data={"mu": question.answer - off * sigma, "sigma": sigma},
                )
                assert response.status_code == 200
        host.post(f"/api/advance?{SLUG}", auth=_AUTH)
    assert game is not None
    assert game.state.phase.value == "end"
    return host, phones


def test_report_needs_the_quizmaster():
    client = TestClient(app)
    assert client.get(f"/api/report?{SLUG}").status_code == 401
    assert client.post(f"/api/show-report?{SLUG}", data={"show": "1"}).status_code == 401


def test_report_endpoint_matches_the_night_file():
    host, _ = _play_to_end()
    report = host.get(f"/api/report?{SLUG}", auth=_AUTH).json()
    night = host.get(f"/api/night?{SLUG}", auth=_AUTH).json()
    assert report["format"] == "bayesian-quiz-report/1"
    assert report == calibration.report_from_night(night)
    assert report == calibration.report_from_state(games[SLUG].state)
    assert report["room"]["n_answers"] == len(PLAYERS) * 5
    by_nickname = {p["nickname"]: report["players"].get(p["id"]) for p in night["players"]}
    assert by_nickname["lurker"] is None  # never answered: not in the report
    assert by_nickname["ada"]["hits"] == 5
    assert by_nickname["alan"]["hits"] == 0


def test_projector_shows_the_room_report_only_when_switched_on():
    host, _ = _play_to_end()
    for path in ("/projector", "/fragments/projector"):
        page = host.get(f"{path}?{SLUG}").text
        assert 'data-testid="room-report"' not in page
        assert "Game Over!" in page

    shown = host.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH).json()
    assert shown == {"phase": "end", "show_report": True}
    for path in ("/projector", "/fragments/projector"):
        page = host.get(f"{path}?{SLUG}").text
        assert 'data-testid="room-report"' in page
        assert "Game Over!" not in page
        for nickname, _ in PLAYERS:
            assert nickname not in page  # the room report names nobody

    host.post(f"/api/show-report?{SLUG}", data={"show": "0"}, auth=_AUTH)
    assert 'data-testid="room-report"' not in host.get(f"/fragments/projector?{SLUG}").text


def test_page_and_fragment_agree_with_the_report_shown():
    host, _ = _play_to_end()
    host.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH)
    fragment = host.get(f"/fragments/projector?{SLUG}").text
    page = host.get(f"/projector?{SLUG}").text
    assert fragment.strip() in page


def test_report_cannot_be_switched_on_before_the_end():
    host = TestClient(app)
    host.post(f"/api/start-quiz?{SLUG}", auth=_AUTH)
    answer = host.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH).json()
    assert answer["show_report"] is False
    assert 'data-testid="room-report"' not in host.get(f"/fragments/projector?{SLUG}").text


def test_quizmaster_button_toggles():
    host, _ = _play_to_end()
    panel = host.get(f"/fragments/quizmaster?{SLUG}", auth=_AUTH).text
    assert 'data-testid="report-toggle"' in panel
    assert "Show Room Calibration" in panel
    assert re.search(r'hx-vals=\'\{"show": "1"\}\'', panel)
    host.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH)
    panel = host.get(f"/control?{SLUG}", auth=_AUTH).text
    assert "Back to Winners" in panel
    assert re.search(r'hx-vals=\'\{"show": "0"\}\'', panel)


def test_quizmaster_has_no_report_button_mid_game():
    host = TestClient(app)
    host.post(f"/api/start-quiz?{SLUG}", auth=_AUTH)
    assert 'data-testid="report-toggle"' not in host.get(
        f"/fragments/quizmaster?{SLUG}", auth=_AUTH
    ).text


def test_each_phone_shows_only_its_own_report():
    _, phones = _play_to_end()
    for nickname, _ in PLAYERS:
        for path in ("/play", "/fragments/participant"):
            page = phones[nickname].get(f"{path}?{SLUG}").text
            assert page.count('data-testid="personal-report"') == 1
            start = page.index('data-testid="personal-report"')
            card = page[start : page.index("Join <strong>#pydata-helsinki", start)]
            for other, _ in PLAYERS:
                if other != nickname:
                    assert other not in card
    ada = phones["ada"].get(f"/fragments/participant?{SLUG}").text
    assert "caught all five of your answers" in ada


def test_a_player_without_answers_gets_no_report():
    _, phones = _play_to_end()
    page = phones["lurker"].get(f"/play?{SLUG}").text
    assert "Game Over!" in page
    assert 'data-testid="personal-report"' not in page


def test_report_survives_a_restart():
    host, phones = _play_to_end()
    host.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH)
    before = host.get(f"/api/report?{SLUG}", auth=_AUTH).json()
    projector = host.get(f"/fragments/projector?{SLUG}").text
    phone = phones["grace"].get(f"/fragments/participant?{SLUG}").text
    games.pop(SLUG)._journal.close()  # as a killed process: the next request reads the journal
    assert host.get(f"/api/report?{SLUG}", auth=_AUTH).json() == before
    assert host.get(f"/fragments/projector?{SLUG}").text == projector
    assert phones["grace"].get(f"/fragments/participant?{SLUG}").text == phone


def test_cli_report_and_anonymised_export(tmp_path, capsys):
    host, _ = _play_to_end()
    night = host.get(f"/api/night?{SLUG}", auth=_AUTH).json()
    night_file = tmp_path / "night.json"
    night_file.write_text(json.dumps(night))

    assert night_cli.main(["report", str(night_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == calibration.report_from_night(night)

    assert night_cli.main(["report", str(night_file)]) == 0
    text = capsys.readouterr().out
    assert "20 answers from 4 players on 5 questions" in text

    out = tmp_path / "dataset"
    assert night_cli.main(["export", str(night_file), "--anonymised", "-o", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["answers.csv", "night.json", "questions.csv"]
    written = "".join(p.read_text() for p in out.iterdir())
    for player in night["players"]:
        assert player["id"] not in written
        assert player["nickname"] not in written
    anonymous = json.loads((out / "night.json").read_text())
    assert (
        calibration.report_from_night(anonymous)["room"]
        == calibration.report_from_night(night)["room"]
    )

    assert night_cli.main(["export", str(night_file), "--anonymised"]) == 2


def test_every_page_names_the_screen_it_shows():
    """Pages ask /api/stamp when their event stream connects, and redraw if it differs."""
    host = TestClient(app)

    def live() -> str:
        return host.get(f"/api/stamp?{SLUG}").json()["stamp"]

    def on_pages() -> set[str]:
        pages = [host.get(f"/projector?{SLUG}").text, host.get(f"/play?{SLUG}").text,
                 host.get(f"/control?{SLUG}", auth=_AUTH).text]
        found = set()
        for page in pages:
            match = re.search(r'draft-keeper\.js[^"]*" data-stamp="([^"]+)" '
                              rf'data-stamp-url="/api/stamp\?{SLUG}"', page)
            assert match, "the page does not carry its stamp"
            found.add(match.group(1))
        return found

    seen = [live()]
    assert on_pages() == {seen[0]}
    host.post(f"/api/start-quiz?{SLUG}", auth=_AUTH)
    for _ in range(8):  # intro slides, then the first question
        seen.append(live())
        assert on_pages() == {seen[-1]}
        host.post(f"/api/advance?{SLUG}", auth=_AUTH)
    assert len(set(seen)) == len(seen)  # every screen has its own name


def test_the_stamp_changes_with_the_room_report():
    host, _ = _play_to_end()
    before = host.get(f"/api/stamp?{SLUG}").json()["stamp"]
    host.post(f"/api/show-report?{SLUG}", data={"show": "1"}, auth=_AUTH)
    assert host.get(f"/api/stamp?{SLUG}").json()["stamp"] != before

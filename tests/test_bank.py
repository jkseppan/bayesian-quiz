"""The question-bank pipeline (tools/bank.py) and the organiser page it builds.

Every question here is an invented fixture. The commands run on a temporary bank folder.
"""

import functools
import http.server
import importlib.util
import json
import math
import threading
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from bayesian_quiz.check import check_text
from bayesian_quiz.questions import parse_quiz_file
from bayesian_quiz.room import simulate_room
from bayesian_quiz.state import LOGNORMAL, NORMAL

TIMES = "\u00d7"  # the multiplication sign in the page's "times or divide by" phrases
SCRIPT = Path(__file__).parent.parent / "tools" / "bank.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("bank_tool", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bank_tool = _load_script()


def draft(qid: str, **fields) -> dict:
    return {
        "id": qid,
        "theme": "Test",
        "question": f"How many widgets are in box {qid}?",
        "answer": 100,
        "unit": "widgets",
        "factoid": "The box is imaginary.",
        "method": "computation",
        "source": "computation",
        "evidence": "SECRET-EVIDENCE",
        "kind": "reasoning",
        "writer_sigma": 20,
        **fields,
    }


def log_draft(qid: str, **fields) -> dict:
    return draft(qid, **{"distribution": "lognormal", "answer": 2300, "writer_sigma": 3, **fields})


class Tool:
    """Runs subcommands on a temporary bank folder."""

    def __init__(self, tmp_path: Path, capsys):
        self.tmp = tmp_path
        self.root = tmp_path / "bank"
        self.root.mkdir()
        self.capsys = capsys
        self.files = 0

    def __call__(self, *args) -> str:
        self.capsys.readouterr()
        bank_tool.main(["--bank", str(self.root), *map(str, args)])
        return self.capsys.readouterr().out

    def json_file(self, content) -> Path:
        self.files += 1
        path = self.tmp / f"input-{self.files}.json"
        path.write_text(json.dumps(content))
        return path

    def questions(self) -> dict[str, dict]:
        return {q["id"]: q for q in json.loads((self.root / "bank.json").read_text())}

    def edit(self, qid: str, **fields) -> None:
        """Change bank.json by hand; a field set to `...` is removed."""
        questions = self.questions()
        for name, value in fields.items():
            if value is ...:
                del questions[qid][name]
            else:
                questions[qid][name] = value
        (self.root / "bank.json").write_text(json.dumps(list(questions.values())))

    def ingest(self, *drafts, options=()) -> str:
        return self("ingest", self.json_file(list(drafts)), *options)

    def repair(self, *items) -> str:
        return self("repair", self.json_file(list(items)))

    def packet(self, command: str, name: str) -> tuple[Path, list[dict]]:
        option = "--round" if command == "packets" else "--name"
        folder = Path(self(command, option, name, "--out", self.tmp / "out").strip())
        return folder, json.loads((folder / "packet.json").read_text())

    def panel(self, name: str, *panelists: list) -> str:
        folder, _ = self.packet("panel", name)
        for number, estimates in enumerate(panelists):
            (folder / f"estimates-{number}.json").write_text(json.dumps(estimates))
        return self("panel", "--name", name, "--read")

    def estimates(self, qid: str, *pairs, name: str = "p1") -> str:
        """A panel where each (mu, sigma) comes from its own panelist."""
        return self.panel(name, *([{"id": qid, "mu": m, "sigma": s, "fun": 4}] for m, s in pairs))

    def grade(self, name: str, **answers) -> str:
        """Check answers by question id, with _ for - in the id."""
        folder, _ = self.packet("packets", name)
        results = [
            {"id": qid.replace("_", "-"), "verdict": "reproduced", "answer": value,
             "source": "computation"}
            for qid, value in answers.items()
        ]
        (folder / "result.json").write_text(json.dumps(results))
        return self("grade", "--round", name)


@pytest.fixture
def tool(tmp_path, capsys):
    return Tool(tmp_path, capsys)


# --- validate and ingest ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "problem"),
    [
        ({"distribution": "beta"}, "distribution must be normal or lognormal"),
        ({"distribution": "lognormal", "writer_sigma": 3, "answer": 0}, "greater than 0"),
        ({"distribution": "lognormal", "writer_sigma": 3, "answer": -5}, "greater than 0"),
        ({"distribution": "lognormal", "writer_sigma": 1}, "factor: it must be greater than 1"),
        ({"distribution": "lognormal", "writer_sigma": 0.5}, "factor: it must be greater than 1"),
        ({"distribution": "lognormal", "writer_sigma": 2e6}, "at most 1 million"),
        ({"distribution": "lognormal", "writer_sigma": "3"}, "factor"),
        ({"writer_sigma": 0}, "writer_sigma is not positive"),
    ],
)
def test_bad_drafts_are_named_and_not_ingested(tool, fields, problem):
    bad = draft("aa-01", **fields)
    out = tool("validate", tool.json_file([bad]))
    assert problem in out
    assert "1 questions, 1 with problems" in out
    assert problem in tool.ingest(bad)
    assert tool.questions() == {}


def test_good_drafts_of_both_kinds_are_accepted(tool):
    drafts = [
        draft("aa-01"),
        draft("aa-02", distribution="normal", answer=-4, writer_sigma=0.5),
        log_draft("aa-03"),
        log_draft("aa-04", writer_sigma=None),
        draft("aa-05", distribution=None),
    ]
    assert "5 questions, 0 with problems" in tool("validate", tool.json_file(drafts))
    tool.ingest(*drafts)
    assert [q["distribution"] for q in tool.questions().values()] == [
        NORMAL, NORMAL, LOGNORMAL, LOGNORMAL, NORMAL,
    ]


def test_validate_suspects_a_standard_deviation_given_as_a_factor(tool):
    out = tool("validate", tool.json_file([log_draft("aa-01", writer_sigma=1500)]))
    assert "writer_sigma 1500 is a factor" in out
    out = tool("validate", tool.json_file([draft("aa-02", writer_sigma=1500)]))
    assert "0 with problems" in out


def test_replacing_a_question_voids_the_packets_cut_from_the_old_one(tool):
    tool.ingest(draft("aa-01"))
    folder, _ = tool.packet("panel", "p1")
    tool.ingest(log_draft("aa-01"), options=["--replace"])
    (folder / "estimates-a.json").write_text(json.dumps([{"id": "aa-01", "mu": 90, "sigma": 20}]))
    assert "read 0 estimates" in tool("panel", "--name", "p1", "--read")


# --- packets and grading ----------------------------------------------------------------


@pytest.mark.parametrize("command", ["packets", "panel"])
def test_packets_show_the_kind_of_question_and_nothing_secret(tool, command):
    tool.ingest(draft("aa-01", answer=98765), log_draft("aa-02", answer=98765))
    tool.edit("aa-01", distribution=...)
    _, packet = tool.packet(command, "r1")
    assert {q["id"]: q["distribution"] for q in packet} == {"aa-01": NORMAL, "aa-02": LOGNORMAL}
    for q in packet:
        assert set(q) == {"id", "intro", "question", "unit", "distribution"}
    assert "98765" not in json.dumps(packet)


@pytest.mark.parametrize(
    ("fields", "value", "status"),
    [
        # normal: 5% of the sigma, or the tolerance
        ({"writer_sigma": 20}, 101, "verified"),
        ({"writer_sigma": 20}, 101.1, "failed"),
        ({"writer_sigma": 20, "tolerance": 5}, 95, "verified"),
        # lognormal, factor 2: 5% of ln 2 is a ratio of 1.035, either way
        ({"distribution": "lognormal", "writer_sigma": 2}, 103.4, "verified"),
        ({"distribution": "lognormal", "writer_sigma": 2}, 100 / 1.034, "verified"),
        ({"distribution": "lognormal", "writer_sigma": 2}, 103.6, "failed"),
        # a wide factor never excuses more than 5%, the tolerance does
        ({"distribution": "lognormal", "writer_sigma": 50}, 104.9, "verified"),
        ({"distribution": "lognormal", "writer_sigma": 50}, 105.1, "failed"),
        ({"distribution": "lognormal", "writer_sigma": 50, "tolerance": 10}, 91, "verified"),
        ({"distribution": "lognormal", "writer_sigma": 50}, -100, "failed"),
        ({"distribution": "lognormal", "writer_sigma": None}, 100, "verified"),
        ({"distribution": "lognormal", "writer_sigma": None}, 101, "failed"),
    ],
)
def test_grading_threshold(tool, fields, value, status):
    tool.ingest(draft("aa-01", **fields))
    tool.grade("r1", aa_01=value)
    assert tool.questions()["aa-01"]["status"] == status


@pytest.mark.parametrize("answer", [0.002, 2300, 4e12])
def test_lognormal_grading_does_not_depend_on_the_size_of_the_answer(tool, answer):
    tool.ingest(log_draft("aa-01", answer=answer, writer_sigma=2))
    tool.ingest(log_draft("aa-02", answer=answer, writer_sigma=2))
    tool.grade("r1", aa_01=answer * 1.03, aa_02=answer * 1.04)
    assert [q["status"] for q in tool.questions().values()] == ["verified", "failed"]


# --- the panel --------------------------------------------------------------------------


def test_panel_reading_validates_per_kind(tool):
    tool.ingest(draft("aa-01"), log_draft("aa-02"))
    out = tool.panel(
        "p1",
        [{"id": "aa-01", "mu": -5, "sigma": 0.5}, {"id": "aa-02", "mu": 5000, "sigma": 3}],
        [{"id": "aa-01", "mu": 5, "sigma": 0}, {"id": "aa-02", "mu": 0, "sigma": 3}],
        [{"id": "aa-01", "mu": "5", "sigma": 1}, {"id": "aa-02", "mu": -10, "sigma": 3}],
        [{"id": "aa-01", "mu": 5}, {"id": "aa-02", "mu": 5000, "sigma": 1}],
        [{"id": "aa-01", "mu": math.nan, "sigma": 1}, {"id": "aa-02", "mu": 5000, "sigma": 1.1e6}],
        [{"id": "aa-02", "mu": 5000, "sigma": 1e6}, "not an object", {"id": "zz-99", "mu": 1}],
    )
    assert "read 3 estimates, skipped 9 malformed" in out
    questions = tool.questions()
    assert [(p["mu"], p["sigma"]) for p in questions["aa-01"]["panel"]] == [(-5, 0.5)]
    assert [(p["mu"], p["sigma"]) for p in questions["aa-02"]["panel"]] == [(5000, 3), (5000, 1e6)]


# --- scale ------------------------------------------------------------------------------


def _scaled(tool, question: dict, *pairs) -> dict:
    tool.ingest(question)
    tool.estimates(question["id"], *pairs)
    assert "scaled 1 questions" in tool("scale")
    return tool.questions()[question["id"]]


def test_normal_question_is_scaled_as_before(tool):
    q = _scaled(tool, draft("aa-01"), (90, 10), (110, 10), (120, 12))
    assert (q["sigma"], q["scale"], q["fun"]) == (14.1, 20.0, 4.0)
    assert q["room"] == {"well-informed": 73, "typical": 47, "guessing": 17}
    assert q["flags"] == []


@pytest.mark.parametrize("writer", [None, 1.6, 3, 40])
@pytest.mark.parametrize("answer", [0.7, 2300, 6e9])
def test_lognormal_question_gets_factors_in_the_band(tool, answer, writer):
    q = _scaled(
        tool,
        log_draft("aa-01", answer=answer, writer_sigma=writer),
        (answer * 2, 2.5), (answer / 3, 3), (answer * 1.2, 4),
    )
    assert q["sigma"] > 1
    assert q["scale"] > 1
    assert simulate_room(q["sigma"], q["scale"], distribution=LOGNORMAL).in_band


def test_two_factors_are_combined_on_the_log_scale(tool):
    # every panelist is out by a factor of 2 and says so; the writer said 16
    q = _scaled(tool, log_draft("aa-01", writer_sigma=16), (4600, 2), (1150, 2), (4600, 2))
    assert q["sigma"] == 4.0


def test_a_factor_close_to_one_never_rounds_to_one(tool):
    q = _scaled(
        tool, log_draft("aa-01", answer=1000, writer_sigma=1.002),
        (1000, 1.001), (1000, 1.001), (1001, 1.001),
    )
    assert 1 < q["sigma"] < 1.01
    assert "narrow" in q["flags"]
    tool("build")


def test_a_panel_that_is_out_by_astronomical_factors_still_scales(tool):
    q = _scaled(tool, log_draft("aa-01", writer_sigma=None), (1e30, 10), (1e30, 10), (1e29, 10))
    assert q["sigma"] == 1e6
    assert "surprising" in q["flags"]


@pytest.mark.parametrize(
    ("question", "pairs", "flags"),
    [
        (draft("aa-01", writer_sigma=90), [(50, 60), (190, 80), (180, 90)], ["wide"]),
        (log_draft("aa-01", writer_sigma=10), [(500, 5), (9000, 5), (20000, 8)], []),
        (log_draft("aa-01", writer_sigma=1.3), [(2500, 1.3), (2000, 1.2), (2300, 1.3)], ["narrow"]),
        (log_draft("aa-01", writer_sigma=20), [(2500, 1.2), (2300, 1.2), (2400, 1.2)], ["sharp"]),
        (log_draft("aa-01", tolerance=2300), [(2500, 2), (4000, 2), (1500, 2)], ["sharp"]),
        (log_draft("aa-01"), [(50, 2), (60, 2), (2300, 2)], ["surprising"]),
        (log_draft("aa-01", answer=0.02), [(0.01, 3), (0.05, 3), (0.03, 3)], ["small"]),
        (draft("aa-01", answer=0.5, writer_sigma=0.1), [(0.4, 0.1), (0.6, 0.1)], ["small"]),
        (draft("aa-01"), [(10, 5), (20, 5), (100, 5)], ["surprising"]),
    ],
)
def test_flags(tool, question, pairs, flags):
    assert _scaled(tool, question, *pairs)["flags"] == flags
    out = tool("stats")
    for flag in flags:
        assert f"  {flag}: {bank_tool.FLAGS[flag]}" in out


# --- repair -----------------------------------------------------------------------------


def test_changing_the_distribution_voids_the_panel_and_the_scale(tool):
    _scaled(tool, draft("aa-01", writer_sigma=90), (50, 60), (190, 80), (180, 90))
    tool.repair({"id": "aa-01", "action": "fix", "distribution": "lognormal", "writer_sigma": 3})
    q = tool.questions()["aa-01"]
    assert (q["distribution"], q["writer_sigma"], q["rev"]) == (LOGNORMAL, 3, 2)
    assert (q["panel"], q["sigma"], q["scale"], q["room"], q["flags"]) == ([], None, None, None, [])

    tool.estimates("aa-01", (50, 3), (190, 3), (180, 3), name="p2")
    tool("scale")
    q = tool.questions()["aa-01"]
    assert simulate_room(q["sigma"], q["scale"], distribution=LOGNORMAL).in_band

    tool.repair({"id": "aa-01", "action": "fix", "distribution": "normal", "writer_sigma": 60})
    q = tool.questions()["aa-01"]
    assert (q["distribution"], q["panel"], q["scale"]) == (NORMAL, [], None)


def test_changing_only_the_distribution_keeps_a_verified_question_verified(tool):
    question = draft("aa-01", writer_sigma=90)
    _scaled(tool, question, (50, 60), (190, 80), (180, 90))
    tool.grade("r1", aa_01=question["answer"])
    assert tool.questions()["aa-01"]["status"] == "verified"
    tool.repair({"id": "aa-01", "action": "fix", "distribution": "lognormal", "writer_sigma": 3})
    q = tool.questions()["aa-01"]
    assert (q["status"], q["rev"], q["panel"], q["scale"]) == ("verified", 2, [], None)
    assert [c["rev"] for c in q["checks"]] == [2]  # the check that passed still counts
    assert not bank_tool._needs_check(q)

    tool.estimates("aa-01", (50, 3), (190, 3), (180, 3), name="p2")
    tool("scale")
    tool("build")
    text = next(tool.root.glob("*.txt")).read_text()
    assert "Distribution: lognormal" in text
    assert "independent check passed" in text


def test_a_change_to_the_question_with_the_distribution_still_needs_a_check(tool):
    question = draft("aa-01", writer_sigma=90)
    _scaled(tool, question, (50, 60), (190, 80), (180, 90))
    tool.grade("r1", aa_01=question["answer"])
    tool.repair({"id": "aa-01", "action": "fix", "distribution": "lognormal", "writer_sigma": 3,
                 "question": "A reworded question?"})
    assert tool.questions()["aa-01"]["status"] == "draft"


def test_a_panel_packet_cut_before_the_change_is_void(tool):
    tool.ingest(draft("aa-01"))
    folder, _ = tool.packet("panel", "p1")
    tool.repair({"id": "aa-01", "action": "fix", "distribution": "lognormal", "writer_sigma": 3})
    (folder / "estimates-a.json").write_text(json.dumps([{"id": "aa-01", "mu": 90, "sigma": 20}]))
    assert "read 0 estimates" in tool("panel", "--name", "p1", "--read")


def test_an_old_writer_sigma_is_not_taken_for_a_factor(tool):
    tool.ingest(draft("aa-01", writer_sigma=20), draft("aa-02", writer_sigma=3))
    out = tool.repair(
        {"id": "aa-01", "action": "fix", "distribution": "lognormal"},
        {"id": "aa-02", "action": "fix", "distribution": "lognormal", "writer_sigma": 3},
    )
    assert "the old writer_sigma 20 is cleared" in out
    assert [q["writer_sigma"] for q in tool.questions().values()] == [None, 3]


def test_a_repair_that_cannot_be_lognormal_is_rejected(tool):
    tool.ingest(draft("aa-01", answer=-3))
    out = tool.repair({"id": "aa-01", "action": "fix", "distribution": "lognormal"})
    assert "repair rejected: a lognormal question needs an answer greater than 0" in out
    q = tool.questions()["aa-01"]
    assert (q["distribution"], q["writer_sigma"], q["rev"]) == (NORMAL, 20, 1)


@pytest.mark.parametrize("stored", [NORMAL, ...])
def test_repeating_the_distribution_changes_nothing(tool, stored):
    _scaled(tool, draft("aa-01"), (90, 10), (110, 10))
    tool.edit("aa-01", distribution=stored)
    tool.repair({"id": "aa-01", "action": "fix", "distribution": "normal", "factoid": "New."})
    q = tool.questions()["aa-01"]
    assert (len(q["panel"]), q["scale"], q["writer_sigma"]) == (2, 20.0, 20)


# --- build ------------------------------------------------------------------------------


def _full_bank(tool) -> None:
    """Scaled and verified questions of both kinds, one of each unscaled."""
    tool.ingest(draft("aa-01", tolerance=1), log_draft("aa-02"), draft("aa-03"), log_draft("aa-04"),
                log_draft("aa-05", writer_sigma=None))
    tool.panel("p1", *(
        [{"id": "aa-01", "mu": m, "sigma": 12}, {"id": "aa-02", "mu": m * 40, "sigma": 3}]
        for m in (90, 110, 120)
    ))
    tool("scale")
    tool.grade("r1", aa_01=100, aa_02=2300)


def test_built_quiz_file_is_accepted_by_the_app_and_the_checker(tool):
    _full_bank(tool)
    tool("build")
    path = tool.root / "test.txt"
    text = path.read_text()
    parsed = parse_quiz_file(text)
    assert sorted(q.distribution for q in parsed) == [LOGNORMAL] * 3 + [NORMAL] * 2
    assert all(q.scale > 1 for q in parsed)
    report = check_text(text, path)
    assert report.errors == 0, report.findings
    assert not [f for f in report.findings if "outside 60 to 90" in f.message], report.findings


def test_unscaled_questions_get_a_scale_of_their_own_kind(tool):
    _full_bank(tool)
    questions = tool.questions()
    assert bank_tool._scale(questions["aa-03"]) == 40.0  # twice the standard deviation
    guess = bank_tool._scale(questions["aa-04"])
    assert simulate_room(3, guess, distribution=LOGNORMAL).in_band
    assert bank_tool._scale(questions["aa-05"]) == 10.0


def test_page_data_carries_the_distribution(tool):
    _full_bank(tool)
    tool.edit("aa-01", distribution=...)
    tool("build")
    rows = {q["id"]: q for q in json.loads((tool.root / "page" / "bank.json").read_text())}
    assert rows["aa-01"]["distribution"] == NORMAL
    assert rows["aa-02"]["distribution"] == LOGNORMAL
    assert rows["aa-02"]["scaled"] is True
    assert rows["aa-04"]["scaled"] is False
    assert rows["aa-04"]["scale"] == bank_tool._scale(tool.questions()["aa-04"])


# What tools/bank.py wrote for the bank below before it knew about distributions.
OLD_QUIZ_TEXT = """\
Id: aa-01
Theme: Test
Kind: reasoning
Question: How many widgets are in box aa-01?
Answer: 100
Unit: widgets
Scale: 25
Factoid: The box is imaginary.
Sigma: 14.9
Source: computation
Tolerance: 1.5
Checked: independent check passed (r1); computation

Id: aa-02
Theme: Test
Kind: reasoning
Intro: A hint.
Question: How many widgets are in box aa-02?
Answer: -2.5
Unit: widgets
Scale: 40
Factoid: The box is imaginary.
Source: computation
Checked: NOT VERIFIED (draft)

Id: aa-03
Theme: Test
Kind: reasoning
Question: How many widgets are in box aa-03?
Answer: 100
Unit: widgets
Scale: 10
Factoid: The box is imaginary.
Source: computation
Checked: NOT VERIFIED (draft)
"""


def test_a_bank_without_the_field_is_normal_and_builds_the_same_text(tool):
    tool.ingest(draft("aa-01", tolerance=1.5), draft("aa-02", answer=-2.5, intro="A hint."),
                draft("aa-03", writer_sigma=None))
    for qid in ("aa-01", "aa-02", "aa-03"):
        tool.edit(qid, distribution=...)
    tool.estimates("aa-01", (90, 12), (110, 12), (120, 12))
    tool("scale")
    tool.grade("r1", aa_01=101)
    assert not any("distribution" in q for q in tool.questions().values())
    tool("build")
    assert (tool.root / "test.txt").read_text() == OLD_QUIZ_TEXT
    out = tool("stats")
    assert "answered as: normal 3, lognormal 0" in out


def test_stats_and_remarks_know_both_kinds(tool):
    _full_bank(tool)
    out = tool("stats")
    assert "answered as: normal 2, lognormal 3" in out
    assert "verified and scaled: 2; well-informed player in 60 to 90: 2" in out
    questions = tool.questions()
    checks = questions["aa-02"]["checks"]
    checks[-1]["wording"] = "Which box?"
    tool.edit("aa-02", checks=checks)
    tool("remarks", "--name", "e1", "--out", tool.tmp / "remarks")
    (row,) = json.loads((tool.tmp / "remarks" / "remarks-e1-01.json").read_text())
    assert row["distribution"] == LOGNORMAL


# --- the organiser page -----------------------------------------------------------------


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def chromium():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield browser
        browser.close()


@pytest.fixture
def organiser_page(tool, chromium):
    _full_bank(tool)
    tool("build")
    handler = functools.partial(_QuietHandler, directory=str(tool.root / "page"))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/"
    page = chromium.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route(lambda url: not url.startswith(base), lambda route: route.abort())  # web fonts
    page.goto(base + "#browse")
    page.locator("#f-status").select_option("all")
    yield page
    page.close()
    server.shutdown()
    server.server_close()
    assert errors == []


def test_page_shows_a_lognormal_question_as_one(organiser_page):
    normal = organiser_page.locator('.card[data-id="aa-01"]')
    lognormal = organiser_page.locator('.card[data-id="aa-02"]')
    assert normal.locator(".chip.log").count() == 0
    assert lognormal.locator(".chip.log").inner_text() == f"{TIMES}÷ times or divide by"
    normal.locator("summary").click()
    lognormal.locator("summary").click()
    assert "90 ± 12" in normal.locator("dl").inner_text()
    assert "Informed sigma" in normal.locator("dl").inner_text()
    details = lognormal.locator("dl").inner_text()
    assert f"3600 {TIMES}÷ 3" in details
    assert "Informed factor" in details
    assert "±" not in details
    assert lognormal.locator(".scale").inner_text().startswith(f"Scale factor {TIMES}÷ ")
    assert normal.locator(".scale").inner_text().startswith("Scale 25")


def test_page_filters_lognormal_questions(organiser_page):
    organiser_page.locator("#f-kind").select_option("lognormal")
    ids = organiser_page.locator("#browse-list .qid").all_inner_texts()
    assert ids == ["aa-02", "aa-04", "aa-05"]


def test_page_exports_the_distribution(organiser_page, tool):
    for qid in ("aa-01", "aa-02", "aa-04"):
        organiser_page.locator(f'.card[data-id="{qid}"] .pick').click()
    organiser_page.locator('a[data-view="quiz"]').click()
    organiser_page.locator("#export").wait_for(state="visible")
    for with_notes in (False, True):
        organiser_page.locator("#with-notes").set_checked(with_notes)
        text = organiser_page.locator("#export-text").text_content()
        parsed = parse_quiz_file(text)
        assert [q.distribution for q in parsed] == [NORMAL, LOGNORMAL, LOGNORMAL]
        stored = tool.questions()
        assert [q.scale for q in parsed[:2]] == [stored["aa-01"]["scale"], stored["aa-02"]["scale"]]
        assert text.count("Distribution:") == 2
        assert check_text(text, Path("export.txt")).errors == 0
    subtitles = organiser_page.locator("#quiz-list .s").all_inner_texts()
    assert ["times or divide by" in s for s in subtitles] == [False, True, True]

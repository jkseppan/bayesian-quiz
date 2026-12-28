"""Build the organiser's try-out page: the real answer screen, playable without a server.

Run from the repo root:

    QUIZMASTER_PASS=test uv run --python 3.14 python tools/tryit/build.py

The script drives the real app in-process (FastAPI's TestClient), plays a four-question
demo quiz as a player would, and keeps what the app rendered: the answer screen in each
state the demo needs, the reveal screens, the page's own styles and the wording of every
refusal. It writes tools/tryit/dist/ with those fragments embedded in index.html and the
app's two static scripts copied beside it unchanged.

It also steps a game through the intro slides and keeps each one as the projector and
as a phone show it (see "the intro slides" below).

Nothing of the answer screen or of the slides is written by hand here. What the page does itself, because
it has no server, lives in crps.js and app-port.js; this script runs both under node
against the Python and refuses to build when they disagree.
"""

import asyncio
import base64
import hashlib
import html
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
DIST = HERE / "dist"
SLUG = "tryit"
NICKNAME = "Organiser"
CROWD_SIZE = 40
# The app loads "@tailwindcss/browser@4", which follows the newest 4.x. A published page
# must not change under its reader, so the page pins the release that tag pointed to when
# this was written (4.3.5, published 6 November 2026).
TAILWIND_PIN = "https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4.3.5"
POINTS_TOLERANCE = 0.05
# The sample quiz's Scale for the Intel 4004 question while log-normal questions were
# scored in their own units (before 28 December 2026), for the before-and-after table.
OLD_SAMPLE_SCALE = 4000.0

# The demo quiz. Public, easily checked facts. The practice question and the Intel 4004
# question are read from quizzes/sample.txt; the other two were written for this page.
# On a log-normal question Scale is a factor: the one the checker suggests for its Sigma. `title` and `blurb` are the chooser's wording.
DEMO_QUESTIONS = [
    {
        "key": "practice",
        "title": "Practice round",
        "blurb": "A tower\u2019s height. Shows the coaching line.",
        "sample": "Helsinki Olympic Stadium",
    },
    {
        "key": "below-zero",
        "title": "Below zero",
        "blurb": "A freezing point. Needs the +/\u2212 button.",
        "quiz": """\
Question: At what temperature does mercury freeze, in degrees Celsius?
Answer: -38.83
Unit: \u00b0C
Scale: 25
Sigma: 15
Factoid: Mercury is the only metal that is liquid at room temperature. It freezes at
  \u221238.83 \u00b0C, so a mercury thermometer cannot show a colder night than that.""",
    },
    {
        "key": "huge",
        "title": "Huge number",
        "blurb": "World population. Times-or-divide entry.",
        "quiz": """\
Question: How many people were living on Earth in mid-2024, by the UN\u2019s estimate?
Answer: 8200000000
Unit: people
Distribution: lognormal
Scale: 1.5
Sigma: 1.25
Factoid: The UN marked the eight-billionth person in November 2022. It expects the
  world\u2019s population to peak at about 10.3 billion in the 2080s.""",
    },
    {
        "key": "thousands",
        "title": "A few thousand",
        "blurb": "Transistors in a 1971 chip. Times-or-divide entry.",
        "sample": "Intel 4004",
    },
]


def fail(message: str) -> None:
    sys.exit(f"build.py: {message}")


def sample_block(needle: str) -> str:
    """The lines of the question in quizzes/sample.txt whose text contains `needle`."""
    text = (REPO / "quizzes" / "sample.txt").read_text()
    for block in re.split(r"\n\s*\n", text.strip()):
        if needle in block:
            return block.strip("\n")
    fail(f"quizzes/sample.txt has no question containing {needle!r}")


def quiz_text() -> str:
    blocks = [q["quiz"] if "quiz" in q else sample_block(q["sample"]) for q in DEMO_QUESTIONS]
    return "\n\n".join(blocks) + "\n"


os.environ.setdefault("QUIZMASTER_PASS", "build-only")
os.environ[f"QUIZ_{SLUG.upper()}"] = quiz_text()
# The same quiz without its log-normal questions: only to see which intro slide it drops.
PLAIN_SLUG = SLUG + "plain"
os.environ[f"QUIZ_{PLAIN_SLUG.upper()}"] = (
    "\n\n".join(b for b in quiz_text().strip().split("\n\n") if "lognormal" not in b) + "\n"
)

from fastapi.testclient import TestClient  # noqa: E402

from bayesian_quiz import app as app_module  # noqa: E402
from bayesian_quiz.app import app  # noqa: E402
from bayesian_quiz.questions import parse_quiz_blocks  # noqa: E402
from bayesian_quiz.room import _SIGMA_JITTER, BAND, ROOM, simulate_room  # noqa: E402
from bayesian_quiz.scoring import crps_lognormal, crps_to_points, points_estimate  # noqa: E402
from bayesian_quiz.state import (  # noqa: E402
    INTRO_SLIDES,
    LOGNORMAL,
    GameManager,
    GamePhase,
    games,
    get_or_create_game,
)

# ------------------------------------------------------------------ a tiny HTML reader


class Node:
    def __init__(self, tag: str, attrs: dict[str, str], parent: Node | None) -> None:
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children: list[Node | str] = []

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def find_all(self, **attrs: str) -> list[Node]:
        def match(node: Node) -> bool:
            for key, want in attrs.items():
                have = node.attrs.get("class" if key == "class_" else key.replace("_", "-"))
                if have is None:
                    return False
                if key == "class_":
                    if not set(want.split()) <= set(have.split()):
                        return False
                elif have != want:
                    return False
            return True

        return [node for node in self.walk() if match(node)]

    def find(self, **attrs: str) -> Node | None:
        found = self.find_all(**attrs)
        return found[0] if found else None

    @property
    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text for c in self.children)


class _TreeBuilder(HTMLParser):
    VOID = frozenset({"input", "br", "img", "meta", "link", "hr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.here = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: v or "" for k, v in attrs}, self.here)
        self.here.children.append(node)
        if tag not in self.VOID:
            self.here = node

    def handle_startendtag(self, tag, attrs):
        self.here.children.append(Node(tag, {k: v or "" for k, v in attrs}, self.here))

    def handle_endtag(self, tag):
        node = self.here
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:
            self.here = node.parent

    def handle_data(self, data):
        self.here.children.append(data)


def parse_html(text: str) -> Node:
    builder = _TreeBuilder()
    builder.feed(text)
    builder.close()
    return builder.root


def squash(text: str) -> str:
    """Collapse the template's indentation; keep the narrow spaces inside numbers."""
    return re.sub(r"[ \t\r\n]+", " ", text).strip(" ")


# ------------------------------------------------------------------ the simulated room


def round_sig(x: float, digits: int) -> float:
    return float(f"{x:.{digits}g}")


FACTORS = [1.05, 1.1, 1.2, 1.3, 1.5, 2, 3, 5, 10, 20, 50, 100]


def simulated_room(question, informed_sigma: float, seed: int) -> list[tuple[str, str]]:
    """About forty answers as text, drawn from the repo's own room model (room.py).

    The model gives each kind of player an error and a confidence in multiples of the
    informed sigma. The numbers are then rounded the way people type them.
    """
    rng = random.Random(seed)
    log = question.distribution == LOGNORMAL
    unit_error = math.log(informed_sigma) if log else informed_sigma
    answers = []
    for player in ROOM:
        for _ in range(round(player.share * CROWD_SIZE)):
            error_sd = player.error * unit_error
            miss = rng.gauss(0.0, error_sd)
            width = error_sd * player.confidence * math.exp(rng.gauss(0.0, _SIGMA_JITTER))
            if log:
                mu = round_sig(question.answer * math.exp(miss), 2)
                factor = min(FACTORS, key=lambda f: abs(math.log(f) - width))
                answers.append((app_module._fmt_input(mu), app_module._fmt_input(float(factor))))
            else:
                mu = round_sig(question.answer + miss, 2)
                sigma = max(round_sig(width, 1), 10.0 ** (math.floor(math.log10(unit_error)) - 2))
                answers.append((app_module._fmt_input(mu), app_module._fmt_input(sigma)))
    rng.shuffle(answers)
    return answers


def informed_sigmas() -> list[float]:
    blocks = parse_quiz_blocks(os.environ[f"QUIZ_{SLUG.upper()}"])
    return [float(block.fields["sigma"]) for block in blocks]


# ------------------------------------------------------------------ playing the real app


class Player:
    def __init__(self, nickname: str) -> None:
        self.client = TestClient(app)
        response = self.client.post(f"/api/register?{SLUG}", data={"nickname": nickname})
        if response.status_code != 200 or "participant_id" not in self.client.cookies:
            fail(f"could not register {nickname!r}: {response.status_code}")
        self.id = self.client.cookies["participant_id"]

    def fragment(self) -> str:
        response = self.client.get(f"/fragments/participant?{SLUG}")
        if response.status_code != 200:
            fail(f"fragment request failed: {response.status_code}")
        return response.text

    def answer(self, mu: str, sigma: str):
        return self.client.post(f"/api/estimate?{SLUG}", data={"mu": mu, "sigma": sigma})


def advance(game: GameManager) -> None:
    asyncio.run(game.advance_phase())


def next_question(game: GameManager) -> None:
    """From a reveal to the next question's answer screen (or the end)."""
    advance(game)  # question scores
    advance(game)  # leaderboard, or straight on after a practice question
    if game.state.phase == GamePhase.LEADERBOARD:
        advance(game)


def refusal_text(response) -> str:
    if response.status_code != 400:
        fail(f"expected a refusal, got {response.status_code}: {response.text[:80]!r}")
    match = re.fullmatch(r"<p>(.*)</p>", response.text, re.DOTALL)
    if not match:
        fail(f"a refusal is no longer a single <p>: {response.text[:80]!r}")
    return html.unescape(match.group(1))


# Canonical ways to draw each refusal from the real endpoint: (name, mu, sigma).
NORMAL_REFUSALS = [
    ("normal_guess_not_number", "abc", "5"),
    ("normal_width_not_number", "5", "abc"),
    ("normal_width_not_positive", "5", "0"),
]
LOG_REFUSALS = [
    ("log_guess_not_number", "abc", "2"),
    ("log_factor_not_number", "5", "abc"),
    ("log_guess_not_positive", "0", "2"),
    ("log_factor_too_small", "5", "1"),
    ("log_factor_too_big", "5", "2000000"),
    ("log_guess_underflow", "1e-320", "1000000"),
    ("log_guess_overflow", "1e305", "1000000"),
]

# Things a phone keyboard, a paste or a slip can produce. Each is sent to the real
# endpoint and to the page's stand-in, which must give the same verdict and numbers.
JUDGE_TEXTS = [
    ("12", "3"),
    ("12,5", "0,5"),
    ("12.5", ".5"),
    ("12.", "3"),
    (" 12 ", " 3 "),
    ("1 234", "100"),
    ("12\u2009345", "1\u202f000"),
    ("12\u00a0345", "50"),
    ("+7", "2"),
    ("\u221240", "5"),
    ("-40", "5"),
    ("-0", "2"),
    ("1e3", "2e1"),
    ("1E3", "2"),
    ("1e-2", "1,5"),
    ("", "5"),
    ("5", ""),
    (" ", " "),
    ("1,2,3", "5"),
    ("1.2.3", "5"),
    ("--5", "2"),
    ("5", "-2"),
    ("5", "0"),
    ("1e400", "2"),
    ("5", "1e400"),
    ("0x10", "2"),
    ("\u0663", "2"),
    ("5e", "2"),
    ("nan", "2"),
    ("inf", "2"),
    ("5", "1"),
    ("5", "1.0000001"),
    ("5", "1000000"),
    ("5", "1000001"),
    ("0", "2"),
    ("-3", "2"),
    ("0.000001", "1.5"),
    ("123456789012", "1.2"),
    ("1e-320", "1000000"),
    ("1e305", "1000000"),
    ("1e305", "2"),
    ("7", "0.5"),
]

# Estimates whose own reveal screen is read back to check how the page writes an
# estimate and its points. They include ties (1.25, 122500) that Python and JavaScript
# round differently unless the port takes care.
REVEAL_PROBES = {
    "normal": [
        ("72", "10"),
        ("62.71", "12"),
        ("40", "5"),
        ("100000", "1"),
        ("72.71", "0.25"),
        ("1.25", "2.25"),
        ("122500", "123500"),
        ("-38.8", "4"),
        ("-1234.5", "99994"),
        ("99995", "0.125"),
        ("0.00012345", "0.0625"),
        ("1234567", "2.5"),
        ("85", "3"),
        ("70", "40"),
        ("-0.5", "12.25"),
        ("8200000000", "1e12"),
        ("3.14159", "0.001"),
        ("1e-7", "1e-5"),
        ("999.95", "999.94"),
        ("12345678901234", "5e15"),
        ("73", "1"),
    ],
    "lognormal": [
        ("2300", "3"),
        ("1", "1.1"),
        ("23000", "3"),
        ("8000000000", "1.2"),
        ("5000", "2"),
        ("1.25", "1.004"),
        ("122500", "1.0000001"),
        ("2500", "10"),
        ("9999", "999.9"),
        ("0.00012345", "1000"),
        ("7500000000", "123456"),
        ("1e15", "1000000"),
        ("2300", "1.25"),
        ("300", "77.5"),
        ("12345678", "1.125"),
        ("99994", "1.5"),
        ("99995", "2.5"),
        ("3", "50"),
        ("8200000000", "1.01"),
        ("82000000", "100"),
    ],
}

VERDICTS = {
    "Too far off": "far",
    "You were close": "narrower",
    "Your width was": "same",
    "You were further": "wider",
}


def read_panel(fragment: str) -> dict | None:
    """The practice panel of a rendered reveal, as data."""
    panel = parse_html(fragment).find(data_testid="practice-panel")
    if panel is None:
        return None
    rows = [c for c in panel.children if isinstance(c, Node) and c.tag == "div"]
    sentence = squash([c for c in panel.children if isinstance(c, Node) and c.tag == "p"][-1].text)
    verdict = next((v for start, v in VERDICTS.items() if sentence.startswith(start)), None)
    if len(rows) != 3 or verdict is None:
        fail("the practice panel in fragments/participant.html has changed shape")
    out = {"rows": [], "best": None, "verdict": verdict}
    for i, row in enumerate(rows):
        estimate = row.find(class_="font-mono text-xs")
        points = row.find(class_="font-mono font-bold")
        if estimate is None or points is None:
            fail("a practice panel row has changed shape")
        if "ring-2" in row.attrs.get("class", ""):
            out["best"] = i
        out["rows"].append({"estimate": squash(estimate.text), "points": squash(points.text)})
    return out


def play(*, with_answers: bool, crowd: list[list[tuple[str, str]]]) -> dict:
    """One whole game through the real app. Returns what the demo player's phone showed.

    with_answers=False is the clean run: the demo player and the room only, the player
    never answering. It gives the lobby, the empty answer screens, the reveal for someone
    who did not answer and the room exactly as the template writes it out.
    with_answers=True gives the saved answer screens and the reveals with an estimate,
    and brings the probes that the port is checked against.
    """
    games.clear()
    game = get_or_create_game(SLUG)
    questions = game.state.questions
    demo = Player(NICKNAME)
    room = [Player(f"Player {i + 1}") for i in range(CROWD_SIZE)]
    out: dict = {"questions": [], "page": demo.client.get(f"/play?{SLUG}").text}
    out["lobby"] = demo.fragment()
    judges: list[Player] = []
    probes: dict[int, list[tuple[Player, str, str]]] = {}
    if with_answers:
        judges = [Player(f"Judge {i + 1}") for i in range(len(JUDGE_TEXTS))]
        for qi, question in enumerate(questions):
            kind = "lognormal" if question.distribution == LOGNORMAL else "normal"
            probes[qi] = [
                (Player(f"Probe {qi}-{i}"), mu, sigma)
                for i, (mu, sigma) in enumerate(REVEAL_PROBES[kind])
            ]

    asyncio.run(game.start_quiz())
    for qi, question in enumerate(questions):
        if game.state.phase != GamePhase.QUESTION_ACTIVE or game.state.current_question_index != qi:
            fail(f"expected question {qi} to be open, the game is at {game.state.phase}")
        log = question.distribution == LOGNORMAL
        shot: dict = {"active": demo.fragment()}

        if not with_answers:
            shot["refusals"] = {
                name: refusal_text(demo.answer(mu, sigma))
                for name, mu, sigma in (LOG_REFUSALS if log else NORMAL_REFUSALS)
            }
            started = game.state.question_started_at
            game.state.question_started_at = started - 1000
            shot["refusals"]["expired"] = refusal_text(demo.answer("5", "2"))
            game.state.question_started_at = started
        for player, (mu, sigma) in zip(room, crowd[qi], strict=True):
            if player.answer(mu, sigma).status_code != 200:
                fail(f"the app refused a simulated answer: {mu!r}, {sigma!r}")

        if with_answers:
            saved = demo.answer("7770001", "7.25")
            if saved.status_code != 200:
                fail("the app refused the demo player's placeholder answer")
            shot["saved"] = saved.text
            shot["judged"] = []
            for judge, (mu, sigma) in zip(judges, JUDGE_TEXTS, strict=True):
                response = judge.answer(mu, sigma)
                if response.status_code == 200:
                    stored = game.state.participants[judge.id].estimates[qi]
                    shot["judged"].append({"mu": stored.mu, "sigma": stored.sigma})
                else:
                    shot["judged"].append({"refusal": refusal_text(response)})
            for player, mu, sigma in probes[qi]:
                if player.answer(mu, sigma).status_code != 200:
                    fail(f"the app refused probe {mu!r}, {sigma!r} on question {qi}")

        advance(game)  # show distribution
        advance(game)  # reveal
        if game.state.phase != GamePhase.REVEAL_ANSWER:
            fail(f"expected the reveal, the game is at {game.state.phase}")
        shot["reveal"] = demo.fragment()
        if not with_answers:
            shot["refusals"]["not_accepting"] = refusal_text(demo.answer("5", "2"))
        shot["probes"] = []
        for player, _mu, _sigma in probes.get(qi, []):
            fragment = player.fragment()
            tree = parse_html(fragment)
            stored = game.state.participants[player.id].estimates[qi]
            shot["probes"].append(
                {
                    "mu": stored.mu,
                    "sigma": stored.sigma,
                    "estimate": squash(tree.find(data_testid="own-estimate").text),
                    "points": squash(tree.find(data_testid="own-points").text),
                    "panel": read_panel(fragment),
                    "fragment": fragment,
                }
            )
        out["questions"].append(shot)
        next_question(game)
    games.clear()
    return out


# ------------------------------------------------------------------ checking the ports


def run_js(calls: list[list]) -> list:
    node = shutil.which("node")
    if node is None:
        fail("node is needed to check crps.js and app-port.js against the Python; it was not found")
    done = subprocess.run(
        [node, str(HERE / "check-port.js")],
        input=json.dumps({"calls": calls}),
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        fail(f"check-port.js failed:\n{done.stderr}")
    return json.loads(done.stdout)


def decode(value):
    return (
        {"nan": math.nan, "inf": math.inf, "-inf": -math.inf}.get(value, value)
        if isinstance(value, str)
        else value
    )


def check_crps(questions) -> str:
    """crps.js against scoring.points_estimate, in both modes. Refuses the build beyond the tolerance."""
    cases = []
    for question in questions:
        scale, answer = question.scale, question.answer
        if question.distribution == LOGNORMAL:
            # The question's own Scale, and others a quiz file might carry: all factors.
            for factor_scale in (scale, 1.01, 2.0, 10.0, 1e6):
                for decade in (
                    -9,
                    -6,
                    -3,
                    -2,
                    -1,
                    -0.5,
                    -0.2,
                    -0.05,
                    0,
                    0.05,
                    0.2,
                    0.5,
                    1,
                    2,
                    3,
                    6,
                ):
                    for factor in (1.0001, 1.01, 1.1, 1.5, 2, 3, 10, 100, 1e4, 1e6):
                        cases.append(
                            (
                                "lognormal",
                                answer * 10.0**decade,
                                float(factor),
                                answer,
                                factor_scale,
                            )
                        )
        else:
            for offset in (
                -200,
                -20,
                -5,
                -2,
                -1,
                -0.5,
                -0.1,
                -0.01,
                0,
                0.01,
                0.1,
                0.5,
                1,
                2,
                5,
                20,
                200,
            ):
                for width in (1e-6, 1e-3, 0.01, 0.1, 0.3, 1, 3, 10, 100, 1e4):
                    cases.append(("normal", answer + offset * scale, width * scale, answer, scale))
    theirs = [decode(v) for v in run_js([["points", *case] for case in cases])]
    worst = 0.0
    for case, js_points in zip(cases, theirs, strict=True):
        dist, mu, sigma, answer, scale = case
        ours = points_estimate(dist, mu, sigma, answer, scale)
        difference = abs(ours - js_points)
        if not difference <= POINTS_TOLERANCE:
            fail(
                f"crps.js disagrees with scoring.points_estimate by {difference:.4g} points for {case}: "
                f"Python {ours!r}, JavaScript {js_points!r}"
            )
        worst = max(worst, difference)

    # What the Python refuses to score, the page must refuse too.
    unscorable = [
        ("lognormal", 0.0, 2.0, 100.0, 5.0),
        ("lognormal", 100.0, 1.0, 100.0, 5.0),
        ("lognormal", 100.0, 2.0, 100.0, 1.0),
        ("lognormal", 100.0, 2.0, 100.0, 0.5),
        ("normal", 1.0, 0.0, 2.0, 10.0),
    ]
    for case, js_points in zip(
        unscorable,
        run_js([["points", *case] for case in unscorable]),
        strict=True,
    ):
        try:
            points_estimate(*case)
        except ValueError:
            refused = True
        else:
            refused = False
        if not refused or js_points is not None:
            fail(
                f"an unscorable estimate {case}: Python refused={refused}, crps.js gave {js_points!r}"
            )

    xs = [x / 8 for x in range(-80, 81)] + [1e-12, 1e-6, 12.5, 20.0, 26.0]
    erf_js = run_js([["erf", x] for x in xs])
    worst_erf = max(abs(math.erf(x) - got) for x, got in zip(xs, erf_js, strict=True))
    if worst_erf > 1e-12:
        fail(f"crps.js erf is off by {worst_erf:.3g}")
    return f"{len(cases)} scoring cases within {worst:.2g} points; erf within {worst_erf:.1g}"


def check_port(questions, answered: dict, refusals: list[dict]) -> str:
    """app-port.js against the real endpoint and the real templates."""
    checked = 0
    # 1. Reading and refusing the two form fields.
    for question, shot, names in zip(questions, answered["questions"], refusals, strict=True):
        dist = "lognormal" if question.distribution == LOGNORMAL else "normal"
        verdicts = run_js([["judge", dist, mu, sigma] for mu, sigma in JUDGE_TEXTS])
        for (mu, sigma), real, js in zip(JUDGE_TEXTS, shot["judged"], verdicts, strict=True):
            if "refusal" in real:
                same = names.get(js.get("refusal")) == real["refusal"]
            else:
                same = (
                    "refusal" not in js and js["mu"] == real["mu"] and js["sigma"] == real["sigma"]
                )
            if not same:
                fail(f"app-port.js judges {mu!r}, {sigma!r} ({dist}) as {js}, the app as {real}")
            checked += 1

    # 2. An estimate and its points as the reveal writes them; the practice panel.
    for question, shot in zip(questions, answered["questions"], strict=True):
        dist = "lognormal" if question.distribution == LOGNORMAL else "normal"
        calls = []
        for probe in shot["probes"]:
            est = {"mu": probe["mu"], "sigma": probe["sigma"], "dist": dist}
            calls.append(["fmtEstimate", est])
            calls.append(
                ["points", dist, probe["mu"], probe["sigma"], question.answer, question.scale]
            )
            calls.append(["whatIf", est, question.answer, question.scale])
        results = run_js(calls)
        follow_up = []
        for i, probe in enumerate(shot["probes"]):
            text, points, what_if = results[3 * i : 3 * i + 3]
            if text != probe["estimate"]:
                fail(
                    f"app-port.js writes {probe['mu']!r}, {probe['sigma']!r} as {text!r}, "
                    f"the app as {probe['estimate']!r}"
                )
            follow_up.append(["fmtPoints", decode(points)])
            if question.practice:
                panel = probe["panel"]
                if (panel is None) != (what_if is None):
                    fail(f"practice panel present in one and not the other for {probe['mu']!r}")
                if panel is not None:
                    if what_if["best"] != panel["best"] or what_if["verdict"] != panel["verdict"]:
                        fail(
                            f"practice panel verdict differs for {probe['mu']!r}, {probe['sigma']!r}: "
                            f"page {what_if['best']}, {what_if['verdict']}; app {panel}"
                        )
                    for row in what_if["rows"]:
                        follow_up.append(
                            [
                                "fmtEstimate",
                                {"mu": probe["mu"], "sigma": decode(row["sigma"]), "dist": dist},
                            ]
                        )
                        follow_up.append(["fmtPoints", decode(row["points"])])
        written = iter(run_js(follow_up))
        for probe in shot["probes"]:
            if next(written) != probe["points"]:
                fail(
                    f"points for {probe['mu']!r}, {probe['sigma']!r} are written differently "
                    f"from the app's {probe['points']!r}"
                )
            checked += 1
            if question.practice and probe["panel"] is not None:
                for row in probe["panel"]["rows"]:
                    if next(written) != row["estimate"] or next(written) != row["points"]:
                        fail(
                            f"a practice panel row for {probe['mu']!r}, {probe['sigma']!r} differs from the app's {row}"
                        )
                    checked += 1

    # 3. The formatters directly, over many magnitudes.
    rng = random.Random(7)
    values = [
        0.0,
        -0.0,
        1.0,
        1.25,
        2.5,
        0.125,
        99994.9,
        99995.0,
        122500.0,
        123500.0,
        999500.0,
        999499.0,
        1e9,
        1.5e12,
        1e16,
        1e21,
        1.5e-7,
        5e-324,
        1.7976931348623157e308,
    ]
    values += [
        sign * round_sig(10 ** rng.uniform(-9, 16), rng.randint(1, 9))
        for sign in (1, -1)
        for _ in range(150)
    ]
    for value, got in zip(values, run_js([["fmtInput", v] for v in values]), strict=True):
        if got != app_module._fmt_input(value):
            fail(f"fmtInput({value!r}) gives {got!r}, the app {app_module._fmt_input(value)!r}")
    pairs = []
    for _ in range(300):
        mu = rng.choice((1, -1)) * round_sig(10 ** rng.uniform(-6, 13), rng.randint(1, 7))
        pairs.append(
            {
                "mu": mu,
                "sigma": round_sig(10 ** rng.uniform(-6, 13), rng.randint(1, 7)),
                "dist": "normal",
            }
        )
        pairs.append(
            {
                "mu": abs(mu),
                "sigma": 1 + round_sig(10 ** rng.uniform(-4, 6), rng.randint(1, 5)),
                "dist": "lognormal",
            }
        )
    for est, got in zip(pairs, run_js([["fmtEstimate", est] for est in pairs]), strict=True):
        if got != app_module._fmt_estimate(est):
            fail(f"fmtEstimate({est}) gives {got!r}, the app {app_module._fmt_estimate(est)!r}")
    checked += len(values) + len(pairs)
    return f"{checked} cases of reading, refusing and writing answers agree with the app"


# ------------------------------------------------------------------ taking the page apart


def one(pattern: str, text: str, what: str, flags: int = 0) -> re.Match:
    found = list(re.finditer(pattern, text, flags))
    if len(found) != 1:
        fail(f"expected exactly one {what} in the app's page, found {len(found)}")
    return found[0]


# The two elements of the page that stand for a phone's <body>: the demo and the phone
# beside the intro slides.
PHONE_SCOPE = ":is(#tryit-screen, #slides-phone)"


def app_styles(page: str) -> str:
    """The participant page's own <style> blocks, with the rules that the app puts on
    <body> moved to the elements that play a phone's screen here."""
    blocks = re.findall(r"<style>(.*?)</style>", page.split("</head>")[0], re.DOTALL)
    if len(blocks) != 2:
        fail(f"expected two <style> blocks in the participant page's head, found {len(blocks)}")
    css = "\n".join(blocks)
    css, bodies = re.subn(r"(?m)^(\s*)body(\s*\{)", rf"\1{PHONE_SCOPE}\2", css)
    css, codes = re.subn(
        r"(?m)^(\s*)code(\s*\+\s*code)?(\s*\{)",
        lambda m: f"{m.group(1)}{PHONE_SCOPE} code{' + code' if m.group(2) else ''}{m.group(3)}",
        css,
    )
    if bodies != 3 or codes != 2:
        fail(
            f"the participant page's styles have changed (body rules: {bodies}, code rules: {codes}); "
            "check app_styles() still scopes them correctly"
        )
    if re.search(r"(?m)^\s*(html|\*|body\b)", css):
        fail("the participant page now styles html, * or body in a way app_styles() does not scope")
    return css


def page_parts(page: str) -> dict:
    head = page.split("</head>")[0]
    scripts = re.findall(r'<script src="([^"]+)"></script>', head)
    tailwind = [s for s in scripts if "tailwindcss" in s]
    htmx = [s for s in scripts if "htmx" in s]
    static = [s for s in scripts if s.startswith("/static/")]
    if len(tailwind) != 1:
        fail(f"expected one Tailwind script in the participant page, found {tailwind}")
    if re.search(r"@\d+\.\d+\.\d+$", tailwind[0]):
        tailwind_src = tailwind[0]  # the app pins an exact release itself: use that one
    elif TAILWIND_PIN.startswith(tailwind[0] + "."):
        tailwind_src = TAILWIND_PIN
    else:
        fail(f"the app's Tailwind script is {tailwind[0]}; update TAILWIND_PIN to a release of it")
    if len(htmx) != 1 or not re.search(r"cdn\.jsdelivr\.net/npm/htmx\.org@\d+\.\d+\.\d+/", htmx[0]):
        fail(f"the app's htmx script is not pinned to an exact version on jsDelivr: {htmx}")
    names = [re.fullmatch(r"/static/([\w.-]+)\?v=\w+", s) for s in static]
    if not names or not all(names):
        fail(f"unexpected static scripts in the participant page: {static}")
    fonts = one(
        r'<link href="(https://fonts\.googleapis\.com/[^"]+)" rel="stylesheet">',
        head,
        "font stylesheet",
    )
    body = one(r'<body class="([^"]*)">', page, "<body> tag")
    screen_classes = [c for c in body.group(1).split() if c != "min-h-screen"]
    one(r'<div id="sse" hidden></div>', page, "#sse element")
    main = one(r'<div id="main-content"[^>]*>', page, "#main-content element")
    for needed in (
        'hx-get="/fragments/participant?',
        'hx-trigger="phase_changed from:#sse"',
        'hx-swap="innerHTML"',
    ):
        if needed not in main.group(0):
            fail(f"#main-content no longer carries {needed}")
    return {
        "tailwind": tailwind_src,
        "htmx": htmx[0],
        "fonts": html.unescape(fonts.group(1)),
        "static": [m.group(1) for m in names],
        "screen_class": " ".join(screen_classes),
        "main_open": main.group(0),
    }


def inline_scripts(fragment: str) -> list[str]:
    return [s.strip() for s in re.findall(r"<script>(.*?)</script>", fragment, re.DOTALL)]


REVEAL_SCRIPT = re.compile(
    r"\(function\(\) \{\s*"
    r"var estimates = (?P<estimates>\[.*?\]);\s*"
    r"var unit = (?P<unit>.*?);\s*"
    r"var answer = (?P<answer>.*?);\s*"
    r"var own = (?P<own>.*?);\s*"
    r"(?P<call>renderDistChart\([^\n]*\);)\s*"
    r"\}\)\(\);",
    re.DOTALL,
)


def fragment_scripts(clean: dict, answered: dict) -> tuple[str, list[dict]]:
    """The fragments' inline scripts, as functions in a file of the page's own.

    htmx runs a swapped-in fragment's inline <script> by creating a new script element.
    A published page cannot count on being allowed to do that, so the same statements
    are written out here, word for word, and the page calls them after each swap.
    """
    active_bodies = set()
    for run in (clean, answered):
        for shot in run["questions"]:
            for key in ("active", "saved"):
                if key in shot:
                    scripts = inline_scripts(shot[key])
                    if len(scripts) != 1:
                        fail("the answer screen fragment no longer has exactly one inline script")
                    active_bodies.add(scripts[0])
    if len(active_bodies) != 1:
        fail("the answer screen's inline script differs between questions")
    calls = set()
    charts = []
    for shot in clean["questions"]:
        scripts = inline_scripts(shot["reveal"])
        match = REVEAL_SCRIPT.fullmatch(scripts[0]) if len(scripts) == 1 else None
        if not match or match.group("own") != "null":
            fail("the reveal fragment's chart script has changed shape")
        calls.add(match.group("call"))
        charts.append(
            {
                "estimates": json.loads(match.group("estimates")),
                "unit": json.loads(match.group("unit")),
                "answer": json.loads(match.group("answer")),
            }
        )
    for shot in answered["questions"]:
        scripts = inline_scripts(shot["reveal"])
        match = REVEAL_SCRIPT.fullmatch(scripts[0]) if len(scripts) == 1 else None
        if not match:
            fail("the reveal fragment's chart script has changed shape")
        calls.add(match.group("call"))
    if len(calls) != 1:
        fail("the reveal chart is drawn differently on different questions")
    source = (
        "// Written by tools/tryit/build.py. Do not edit.\n"
        "// These are the inline scripts of the real fragments\n"
        "// (src/bayesian_quiz/templates/fragments/participant.html), word for word.\n"
        "// In the app htmx runs them when it swaps a fragment in; here the page calls\n"
        "// them after each swap, so nothing depends on running inline script text.\n"
        "window.TryItFragmentScripts = {\n"
        "    question_active: function () {\n"
        f"        {active_bodies.pop()}\n"
        "    },\n"
        "    reveal_answer: function (estimates, unit, answer, own) {\n"
        f"        {calls.pop()}\n"
        "    }\n"
        "};\n"
    )
    return source, charts


def check_fragment(name: str, fragment: str, needs: list[str]) -> None:
    for needle in needs:
        if needle not in fragment:
            fail(f"the {name} fragment has no {needle}; the template has changed")
    if "</template" in fragment:
        fail(f"the {name} fragment contains a template end tag")


def template(name: str, fragment: str) -> str:
    return f'<template id="frag-{name}">\n{fragment.strip()}\n</template>'


# ------------------------------------------------------------------ the intro slides


def capture_intro() -> dict:
    """The intro as the real app shows it: the projector page, and for each slide the
    projector fragment and the fragment on a player's phone."""
    games.clear()
    game = get_or_create_game(SLUG)
    demo = Player(NICKNAME)
    viewer = TestClient(app)
    page = viewer.get(f"/projector?{SLUG}")
    qr = viewer.get(f"/api/qr?{SLUG}")
    if page.status_code != 200 or qr.status_code != 200:
        fail("the projector page or its QR code could not be fetched")
    advance(game)  # lobby -> intro
    slides = []
    for index, name in enumerate(game.state.intro_slides):
        if game.state.phase != GamePhase.INTRO or game.state.intro_slide != index:
            fail(f"expected intro slide {index}, the game is at {game.state.phase}")
        projector = viewer.get(f"/fragments/projector?{SLUG}")
        if projector.status_code != 200:
            fail("the projector fragment could not be fetched")
        slides.append({"name": name, "projector": projector.text, "phone": demo.fragment()})
        advance(game)
    if game.state.phase != GamePhase.QUESTION_ACTIVE:
        fail("the intro did not end on the first question")
    games.clear()
    plain = get_or_create_game(PLAIN_SLUG).state.intro_slides
    games.clear()
    names = tuple(slide["name"] for slide in slides)
    if names != INTRO_SLIDES or len(names) != 4:
        fail(f"expected the four intro slides {INTRO_SLIDES}, the demo quiz shows {names}")
    if plain != names[:2] + names[3:]:
        fail(f"a quiz with no log-normal question shows {plain}: the page says it skips slide 3")
    return {"page": page.text, "qr": qr.content, "slides": slides}


def intro_parts(intro: dict, tailwind_src: str) -> tuple[str, str, list[dict]]:
    """The projector's own document for the preview, the phone fragments as templates
    for the main page, and each slide's name and title."""
    page = intro["page"]
    head = page.split("</head>")[0]
    styles = re.findall(r"<style>.*?</style>", head, re.DOTALL)
    if len(styles) != 2:
        fail(f"expected two <style> blocks in the projector page's head, found {len(styles)}")
    fonts = one(
        r'<link href="https://fonts\.googleapis\.com/[^"]+" rel="stylesheet">',
        head,
        "font stylesheet",
    )
    body = one(r'<body class="([^"]*)">', page, "the projector's <body> tag")
    main = one(r'<div id="main-content"[^>]*>', page, "the projector's #main-content")
    qr_uri = "data:image/png;base64," + base64.b64encode(intro["qr"]).decode("ascii")

    templates, phone_templates, listing = [], [], []
    for index, slide in enumerate(intro["slides"]):
        name = slide["name"]
        projector, phone = slide["projector"], slide["phone"]
        check_fragment(f"projector intro {name}", projector, [f'data-intro="{name}"', "/api/qr?"])
        check_fragment(f"phone intro {name}", phone, [f'data-intro-slide="{index}"'])
        for where, fragment in (("projector", projector), ("phone", phone)):
            if "<script" in fragment:
                fail(f"the {where} intro slide {name} now has a script; the preview runs none")
        if re.search(r'\sid="', phone):
            fail(f"the phone intro slide {name} has an id that could clash with the demo's")
        # The one change to the projector's markup: a page here can only show an image
        # that it carries, so the QR code the app serves is put in as data.
        projector, swapped = re.subn(r'src="/api/qr\?[^"]*"', f'src="{qr_uri}"', projector)
        if swapped != 1:
            fail(f"expected one QR image on the projector intro slide {name}, found {swapped}")
        titles = [node for node in parse_html(phone).walk() if node.tag == "h2"]
        if len(titles) != 1 or squash(titles[0].text) not in squash(parse_html(projector).text):
            fail(f"the intro slide {name} has no one title shared by the projector and the phone")
        title = titles[0]
        templates.append(f'<template id="slide-{name}">\n{projector.strip()}\n</template>')
        phone_templates.append(template(f"intro-{name}", phone))
        listing.append({"name": name, "title": squash(title.text)})

    document = "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en">',
            "<head>",
            '    <meta charset="UTF-8">',
            '    <meta name="viewport" content="width=device-width, initial-scale=1.0">',
            "    <title>Intro slide, as the projector shows it</title>",
            "    <!-- Built by tools/tryit/build.py from the app's projector page: its Tailwind build,",
            "         fonts, styles, <body> class and #main-content, and one fragment per intro slide",
            "         as the app's own template rendered it. slides-projector.js shows one of them. -->",
            f'    <script src="{html.escape(tailwind_src, quote=True)}"></script>',
            '    <link rel="preconnect" href="https://fonts.googleapis.com">',
            '    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>',
            f"    {fonts.group(0)}",
            *[f"    {block}" for block in styles],
            "    <style>html { -webkit-text-size-adjust: 100%; text-size-adjust: 100%; overflow: hidden; }</style>",
            "</head>",
            f'<body class="{body.group(1)}">',
            f"    {main.group(0)}",
            "    </div>",
            *templates,
            '    <script src="slides-projector.js"></script>',
            "</body>",
            "</html>",
            "",
        ]
    )
    return document, "\n".join(phone_templates), listing


# ------------------------------------------------------------------ writing the page


def git(*args: str) -> str:
    # Read-only: GIT_OPTIONAL_LOCKS=0 keeps "git status" from refreshing the index.
    done = subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def json_for_html(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1).replace("<", "\\u003c")


def fmt_spaced(value: float) -> str:
    return f"{value:,.0f}".replace(",", "\u202f")


def main() -> None:
    crowd_sigmas = informed_sigmas()
    games.clear()
    questions = get_or_create_game(SLUG).state.questions
    games.clear()
    if len(questions) != len(DEMO_QUESTIONS):
        fail("the demo quiz did not parse into four questions")
    crowd = [
        simulated_room(q, s, seed=1900 + i)
        for i, (q, s) in enumerate(zip(questions, crowd_sigmas, strict=True))
    ]

    clean = play(with_answers=False, crowd=crowd)
    answered = play(with_answers=True, crowd=crowd)

    crps_report = check_crps(questions)
    refusals = [shot["refusals"] for shot in clean["questions"]]
    port_report = check_port(questions, answered, refusals)

    parts = page_parts(clean["page"])
    styles = app_styles(clean["page"])
    intro = capture_intro()
    projector_page, intro_templates, intro_listing = intro_parts(intro, parts["tailwind"])
    phone_main = one(
        r'<div id="main-content" class="([^"]*)"', clean["page"], "#main-content class"
    )
    last = intro["slides"][-1]
    if not questions[0].practice or not all(
        'data-testid="intro-practice"' in last[where] for where in ("projector", "phone")
    ):
        fail("the last intro slide no longer shows the practice round that the page describes")
    scripts_js, charts = fragment_scripts(clean, answered)

    # Fragments, each checked for the hooks the page relies on.
    templates = []
    check_fragment("lobby", clean["lobby"], ["Waiting for the quiz to start"])
    templates.append(template("lobby", clean["lobby"]))
    data_questions = []
    messages: dict[str, str] = {}
    for qi, (question, meta) in enumerate(zip(questions, DEMO_QUESTIONS, strict=True)):
        empty, done = clean["questions"][qi], answered["questions"][qi]
        screen_hooks = [
            'id="participant-countdown"',
            "data-deadline=",
            "data-server-now=",
            'id="estimate-form"',
            'id="estimate-mu"',
            'id="estimate-sigma"',
            'id="submit-btn"',
        ]
        check_fragment("answer screen", empty["active"], [*screen_hooks, 'data-answered="false"'])
        check_fragment(
            "saved answer screen",
            done["saved"],
            [*screen_hooks, 'data-answered="true"', 'value="7770001"', 'value="7.25"'],
        )
        check_fragment(
            "reveal",
            done["reveal"],
            [
                'data-testid="own-estimate"',
                'data-testid="own-points"',
                'id="participant-reveal-chart"',
            ],
        )
        check_fragment(
            "reveal without an answer", empty["reveal"], ['id="participant-reveal-chart"']
        )
        if 'data-testid="own-estimate"' in empty["reveal"]:
            fail("the reveal for a player without an answer shows an estimate")
        if question.practice != ('data-testid="practice-panel"' in done["reveal"]):
            fail("the practice panel is not where the page expects it")
        templates += [
            template(f"q{qi}-active", empty["active"]),
            template(f"q{qi}-saved", done["saved"]),
            template(f"q{qi}-reveal", done["reveal"]),
            template(f"q{qi}-reveal-none", empty["reveal"]),
        ]
        if len(charts[qi]["estimates"]) != CROWD_SIZE:
            fail(
                f"expected {CROWD_SIZE} simulated answers on question {qi}, the app wrote {len(charts[qi]['estimates'])}"
            )
        for name, text in empty["refusals"].items():
            if messages.setdefault(name, text) != text:
                fail(f"the refusal {name} is worded differently on different questions")
        data_questions.append(
            {
                "key": meta["key"],
                "practice": question.practice,
                "dist": "lognormal" if question.distribution == LOGNORMAL else "normal",
                "answer": charts[qi]["answer"],
                "unit": charts[qi]["unit"],
                "scale": question.scale,
                "crowd": charts[qi]["estimates"],
            }
        )

    # One rendered practice panel for each of its four sentences.
    practice_index = next(i for i, q in enumerate(questions) if q.practice)
    panels = {}
    for probe in answered["questions"][practice_index]["probes"]:
        if probe["panel"] is not None:
            panels.setdefault(probe["panel"]["verdict"], probe["fragment"])
    if set(panels) != set(VERDICTS.values()):
        fail(f"the probes did not produce every practice panel sentence: got {sorted(panels)}")
    templates += [
        template(f"practice-{verdict}", fragment) for verdict, fragment in sorted(panels.items())
    ]

    coaching = parse_html(clean["questions"][practice_index]["active"]).find(data_testid="coaching")
    if coaching is None:
        fail("the practice question's coaching line is gone from the answer screen")

    # Each demo question's Scale must put a well-informed player where the checker wants.
    informed = []
    for meta, question, sigma in zip(DEMO_QUESTIONS, questions, crowd_sigmas, strict=True):
        room = simulate_room(
            sigma, question.scale, distribution=question.distribution, answer=question.answer
        )
        if not room.in_band:
            fail(
                f"Scale {question.scale:g} on the {meta['key']} question gives a well-informed player "
                f"{room.informed:.0f} points, outside {BAND[0]:.0f} to {BAND[1]:.0f}"
            )
        informed.append(f"{meta['key']} Scale {question.scale:g}: {room.informed:.0f}")

    # The sample question before and after the change of rule, by the app's own scoring.
    sample = next(q for q in questions if "Intel 4004" in q.text)
    if sample.distribution != LOGNORMAL:
        fail("the sample quiz's Intel 4004 question is no longer log-normal")

    def before(mu: float, factor: float) -> float:
        crps = crps_lognormal(math.log(mu), math.log(factor), sample.answer)
        return crps_to_points(crps, OLD_SAMPLE_SCALE)

    def now(mu: float, factor: float, scale: float = sample.scale) -> float:
        return points_estimate(LOGNORMAL, mu, factor, sample.answer, scale)

    guesses = [
        ("far too low", 1.0, 1.1),
        ("ten times too low", sample.answer / 10, 3.0),
        ("ten times too high", sample.answer * 10, 3.0),
        ("spot on", sample.answer, 3.0),
    ]
    scoring_rows = "\n".join(
        '                            <tr><th scope="row"><span class="guess">'
        + html.escape(app_module._fmt_estimate({"mu": mu, "sigma": factor, "dist": LOGNORMAL}))
        + f'</span><br><span class="th-note">{note}</span></th>'
        + f'<td>{before(mu, factor):.1f}</td><td class="now">{now(mu, factor):.1f}</td></tr>'
        for note, mu, factor in guesses
    )
    low, high = now(sample.answer / 10, 3.0), now(sample.answer * 10, 3.0)
    if abs(low - high) > 1e-9:
        fail("ten times too low and ten times too high no longer score the same")

    # The two questions of the sample quiz that show the fields, without their factoids.
    def shown(block: str) -> str:
        keep = ("practice", "question", "answer", "unit", "distribution", "sigma", "scale")
        return "\n".join(
            line for line in block.splitlines() if line.split(":")[0].strip().lower() in keep
        )

    event_example = "\n\n".join(
        shown(sample_block(q["sample"])) for q in DEMO_QUESTIONS if "sample" in q
    )
    for needed in ("Practice: yes", "Distribution: lognormal", "Sigma: ", "Scale: "):
        if needed not in event_example:
            fail(f"the sample quiz no longer shows {needed!r} in the two questions the page quotes")

    chooser = "\n".join(
        f'            <button type="button" class="pick" id="pick-{meta["key"]}" data-question="{qi}">'
        f'<span class="pick-title">{html.escape(meta["title"])}</span>'
        f'<span class="pick-blurb">{html.escape(meta["blurb"])}</span></button>'
        for qi, meta in enumerate(DEMO_QUESTIONS)
    )

    status_text = (HERE / "status.json").read_text()
    try:
        status = json.loads(status_text)
    except ValueError as exc:
        fail(f"status.json does not parse: {exc}")

    commit = git("rev-parse", "--short", "HEAD") or "unknown"
    dirty = bool(git("status", "--porcelain", "--", "src/bayesian_quiz"))
    data = {
        "slug": SLUG,
        "duration": 30,
        "grace": 3,
        "questions": data_questions,
        "messages": messages,
        "build": {
            "commit": commit + (" plus uncommitted changes" if dirty else ""),
            "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }

    replacements = {
        "FONTS_HREF": html.escape(parts["fonts"], quote=True),
        "TAILWIND_SRC": html.escape(parts["tailwind"], quote=True),
        "HTMX_SRC": html.escape(parts["htmx"], quote=True),
        "APP_STYLES": styles,
        "STATIC_SCRIPTS": "\n".join(
            f'    <script src="{name}"></script>' for name in parts["static"]
        ),
        "CHOOSER": chooser,
        "SCREEN_CLASS": html.escape(parts["screen_class"], quote=True),
        "MAIN_OPEN": parts["main_open"],
        "LOBBY": clean["lobby"].strip(),
        "TEMPLATES": "\n".join(templates) + "\n" + intro_templates,
        "SLIDES_PHONE_CLASS": parts["screen_class"],
        "SLIDES_PHONE_MAIN_CLASS": phone_main.group(1),
        "SLIDES_FIRST": intro_listing[0]["name"],
        "SLIDES_FIRST_TITLE": html.escape(intro_listing[0]["title"]),
        "SLIDES_COUNT": str(len(intro_listing)),
        "SLIDES_JSON": json_for_html(intro_listing),
        "COACHING_LINE": html.escape(squash(coaching.text)),
        "SAMPLE_ANSWER": fmt_spaced(sample.answer),
        "OLD_SCALE": fmt_spaced(OLD_SAMPLE_SCALE),
        "NEW_SCALE": f"{sample.scale:g}",
        "SCORING_ROWS": scoring_rows,
        "OLD_FILE_POINTS": f"{now(sample.answer * 10, 3.0, OLD_SAMPLE_SCALE):.0f}",
        "NEW_FILE_POINTS": f"{high:.0f}",
        "EVENT_EXAMPLE": html.escape(event_example, quote=False),
        "DATA_JSON": json_for_html(data),
        "STATUS_JSON": json_for_html(status),
    }
    page = (HERE / "page.html").read_text()
    for name, value in replacements.items():
        marker = f"[[{name}]]"
        if marker not in page:
            fail(f"page.html has no {marker}")
        page = page.replace(marker, value)
    left = re.search(r"\[\[[A-Z_]+\]\]", page)
    if left:
        fail(f"page.html has a marker the build does not fill: {left.group(0)}")

    DIST.mkdir(exist_ok=True)
    for stale in DIST.iterdir():  # the folder itself stays: a server may be serving it
        if stale.is_dir():
            shutil.rmtree(stale)
        else:
            stale.unlink()
    (DIST / "index.html").write_text(page)
    (DIST / "fragment-scripts.js").write_text(scripts_js)
    (DIST / "status.json").write_text(status_text)
    (DIST / "slides-projector.html").write_text(projector_page)
    for name in (
        "crps.js",
        "app-port.js",
        "demo.js",
        "asks.js",
        "slides.js",
        "slides-projector.js",
    ):
        shutil.copyfile(HERE / name, DIST / name)
    for name in parts["static"]:
        source = app_module.STATIC_DIR / name
        shutil.copyfile(source, DIST / name)
        if (
            hashlib.sha256(source.read_bytes()).digest()
            != hashlib.sha256((DIST / name).read_bytes()).digest()
        ):
            fail(f"{name} was not copied intact")

    print(f"crps.js: {crps_report}")
    print(f"app-port.js: {port_report}")
    print("a well-informed player scores, " + "; ".join(informed))
    print(
        f"sample question, ten times out: {before(sample.answer * 10, 3.0):.1f} and "
        f"{before(sample.answer / 10, 3.0):.1f} before, {high:.1f} either way now"
    )
    size = sum(f.stat().st_size for f in DIST.iterdir())
    print(
        f"wrote {DIST.relative_to(REPO)}/ ({len(list(DIST.iterdir()))} files, {size / 1024:.0f} KB) "
        f"from commit {data['build']['commit']}"
    )


if __name__ == "__main__":
    main()

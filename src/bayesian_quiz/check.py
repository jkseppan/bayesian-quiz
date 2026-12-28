"""`bayesian-quiz-check`: read a quiz file the way the app will, and say what is wrong.

Run it before every quiz night::

    uv run bayesian-quiz-check myquiz            # quizzes/myquiz.txt
    uv run bayesian-quiz-check path/to/file.txt  # any file
    uv run bayesian-quiz-check myquiz --fetch    # also fetch today's answers
    uv run bayesian-quiz-check myquiz --fetch --update   # ... and write them to the file

Errors are things that break the night (the app cannot load the file, a score cannot be
computed). Warnings are things a player will notice. The exit status is 1 if there are
errors, or warnings with ``--strict``.

Besides the fields the app shows, a question may carry these optional fields, which the
app ignores:

``Sigma``      the 1σ uncertainty of a well-informed player; `Scale` is checked against it.
               With ``Distribution: lognormal`` it is that player's "times or divide by"
               factor instead, and must be greater than 1 (3 means: within a factor of 3);
               `Scale` is then a factor greater than 1 too
``Fetch``      path (relative to the quiz file) of a script that prints today's answer
``Tolerance``  how far today's answer may be from `Answer` before it counts as stale
``Source``, ``Id``, ``Theme``, ``Kind``, ``As-Of``, ``Checked``  notes for the organiser
"""

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from bayesian_quiz.questions import QUIZZES_DIR, QuizBlock, parse_quiz_blocks, question_from_block
from bayesian_quiz.room import BAND, simulate_room, suggest_scale
from bayesian_quiz.state import LOGNORMAL, MAX_FACTOR, Question

# The answer screen takes any decimal, but a Scale below this means typing numbers such as
# 0.05 against the clock, and score tables round guesses above 1 to one decimal.
SMALLEST_COMFORTABLE_SCALE = 0.1
LARGEST_PLAUSIBLE_FACTOR_SCALE = 1000.0
# A well-informed sigma above this fraction of a positive answer: answer - sigma to
# answer + sigma spans more than a factor of four. tools/bank.py flags the same as "wide".
WIDE_SIGMA = 0.6
APP_FIELDS = {
    "intro", "question", "answer", "unit", "scale", "factoid", "distribution", "practice",
}
NOTE_FIELDS = {"id", "theme", "kind", "source", "sigma", "tolerance", "as-of", "fetch", "checked"}
MAX_QUESTION_CHARS = 220
MAX_INTRO_CHARS = 400
FETCH_TIMEOUT_SECONDS = 120


@dataclass
class Finding:
    level: str  # "error" or "warning"
    line: int
    message: str


@dataclass
class Report:
    path: Path
    questions: int = 0
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    updates: dict[int, str] = field(default_factory=dict)  # line number -> new Answer text

    def error(self, line: int, message: str) -> None:
        self.findings.append(Finding("error", line, message))

    def warn(self, line: int, message: str) -> None:
        self.findings.append(Finding("warning", line, message))

    @property
    def errors(self) -> int:
        return sum(f.level == "error" for f in self.findings)

    @property
    def warnings(self) -> int:
        return sum(f.level == "warning" for f in self.findings)


def _number(report: Report, block: QuizBlock, name: str) -> float | None:
    """A finite float from an optional field, or None (with an error if it is malformed)."""
    if name not in block.fields:
        return None
    try:
        value = float(block.fields[name])
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        report.error(block.field_lines[name], f"{name.title()} is not a finite number")
        return None
    return value


def _unbalanced_markup(text: str) -> str | None:
    plain = text.replace("\\*", "")
    code_ticks = plain.count("`")
    if code_ticks % 2:
        return "an odd number of backticks"
    outside_code = re.sub(r"`[^`]*`", "", plain)
    if outside_code.count("*") % 2:
        return "an odd number of * (write \\* for a literal asterisk)"
    return None


def _format_number(value: float) -> str:
    return f"{value:.6g}"


def _run_fetch(script: Path, *extra: str) -> float:
    uv = shutil.which("uv")
    runner = [uv, "run", "-q", str(script)] if uv else [sys.executable, str(script)]
    result = subprocess.run(
        [*runner, *extra],
        capture_output=True,
        text=True,
        timeout=FETCH_TIMEOUT_SECONDS,
        check=False,
    )
    if result.returncode != 0:
        tail = result.stderr.strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"exit status {result.returncode}: {tail[0]}")
    try:
        return float(result.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        raise RuntimeError(f"did not print a number: {result.stdout.strip()[:80]!r}") from None


def _check_fetch(
    report: Report, block: QuizBlock, answer: float, *, fetch: bool, replay: bool
) -> None:
    line = block.field_lines["fetch"]
    script = (report.path.parent / block.fields["fetch"]).resolve()
    if not script.is_file():
        report.error(line, f"Fetch script not found: {block.fields['fetch']}")
        return
    tolerance = _number(report, block, "tolerance") or 0.0
    snapshot = script.parent / "snapshots" / f"{script.stem}.json"
    if replay:
        if not snapshot.is_file():
            report.warn(line, f"no stored snapshot for {script.name}")
        else:
            try:
                stored = json.loads(snapshot.read_text())["value"]
                replayed = _run_fetch(script, "--replay", str(snapshot))
            except (RuntimeError, subprocess.TimeoutExpired, KeyError, ValueError) as exc:
                report.error(line, f"{script.name} --replay failed: {exc}")
            else:
                if replayed != stored:
                    report.error(
                        line,
                        f"{script.name} --replay gives {_format_number(replayed)}, "
                        f"but the snapshot says {_format_number(stored)}",
                    )
    if fetch:
        try:
            today = _run_fetch(script)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            report.warn(line, f"{script.name} failed, keep the answer by hand: {exc}")
            return
        if abs(today - answer) > tolerance:
            report.warn(
                block.field_lines["answer"],
                f"Answer is {_format_number(answer)}, today's value is {_format_number(today)}"
                " (use --update to write it)",
            )
            report.updates[block.field_lines["answer"]] = _format_number(today)
        else:
            report.notes.append(f"line {block.line}: today's value {_format_number(today)} ✓")


def _check_sigma(report: Report, block: QuizBlock, question: Question) -> float | None:
    """The well-informed player's Sigma if the room can be simulated with it, else None."""
    sigma = _number(report, block, "sigma")
    if sigma is None:
        return None
    line = block.field_lines["sigma"]
    if question.distribution != LOGNORMAL:
        if sigma > 0:
            return sigma
        report.error(line, "Sigma must be positive")
    elif sigma <= 1:
        report.error(line, "Sigma of a lognormal question is a factor: it must be greater than 1")
    elif sigma > MAX_FACTOR:
        report.error(line, "Sigma of a lognormal question must be at most 1 million")
    elif math.isfinite(question.answer):  # a non-finite answer has its own error
        return sigma
    return None


def _lognormal_advice(question: Question, sigma: float) -> str | None:
    """Advice for a normal question that would be easier to answer as a lognormal one."""
    if question.distribution == LOGNORMAL or question.answer <= 0:
        return None
    if sigma <= WIDE_SIGMA * question.answer:
        return None
    return (
        f"Sigma {_format_number(sigma)} is more than {WIDE_SIGMA:.0%} of the answer, so"
        " sensible guesses differ by more than a factor of four:"
        " consider Distribution: lognormal (Sigma is then a factor, such as 3)"
    )


def _check_scale(report: Report, block: QuizBlock, question: Question, *, verbose: bool) -> None:
    scale = question.scale
    lognormal = question.distribution == LOGNORMAL
    # A lognormal Scale is a factor: it says nothing about the size of the numbers typed.
    if not lognormal and scale < SMALLEST_COMFORTABLE_SCALE:
        report.warn(
            block.field_lines.get("scale", block.line),
            f"Scale {_format_number(scale)} is small: players would have to type numbers such"
            " as 0.05 in 30 seconds, and guesses above 1 are shown with one decimal;"
            " ask in a smaller unit"
            " (percent instead of a fraction, ms instead of s)",
        )
    sigma = _check_sigma(report, block, question)
    if sigma is None:
        # Without a Sigma there is no room to simulate, but a Scale left over from
        # scoring in the question's own units still stands out: no factor is that big.
        if lognormal and scale > LARGEST_PLAUSIBLE_FACTOR_SCALE:
            report.warn(
                block.field_lines.get("scale", block.line),
                f"Scale {_format_number(scale)} is a factor on a lognormal question:"
                " a guess that many times too high or too low would still score about 37"
                " points. If it was meant in the question's own units, replace it with a"
                " factor such as 5, or add Sigma to get a suggestion",
            )
        return
    mode = {"distribution": question.distribution, "answer": question.answer}
    room = simulate_room(sigma, scale, **mode)
    advice = _lognormal_advice(question, sigma)
    scale_line = block.field_lines.get("scale", block.line)
    if not room.in_band:
        better = suggest_scale(sigma, **mode)
        if better.in_band:
            suggestion = f"try Scale {_format_number(better.scale)} ({better.informed:.0f} points)"
            if lognormal:
                suggestion += ". Scale is a factor on a lognormal question, like Sigma"
        else:  # only a factor within a fraction of a percent of 1
            suggestion = "no round factor fits so small a Sigma, use Distribution: normal"
        report.warn(
            scale_line,
            f"with Scale {_format_number(scale)} a well-informed player"
            f" ({'factor' if lognormal else 'sigma'}"
            f" {_format_number(sigma)})"
            f" gets about {room.informed:.0f} points, outside {BAND[0]:.0f} to {BAND[1]:.0f};"
            f" {suggestion}"
            + (f". Also, {advice}" if advice else ""),
        )
    elif advice:
        report.warn(block.field_lines["sigma"], advice)
    if verbose:
        medians = ", ".join(f"{name} {points:.0f}" for name, points in room.median.items())
        report.notes.append(f"line {block.line}: simulated room medians: {medians}")


def check_text(
    text: str,
    path: Path,
    *,
    fetch: bool = False,
    replay: bool = False,
    verbose: bool = False,
) -> Report:
    report = Report(path=path)
    blocks = parse_quiz_blocks(text)
    report.questions = len(blocks)
    if not blocks:
        report.error(1, "no questions in the file")
    seen: dict[str, int] = {}
    for block in blocks:
        try:
            question = question_from_block(block)
        except ValueError as exc:
            report.error(block.line, str(exc))
            continue

        for name in block.fields:
            if name not in APP_FIELDS | NOTE_FIELDS:
                report.warn(
                    block.field_lines[name], f"unknown field {name!r} is ignored (a typo?)"
                )
        if not math.isfinite(question.answer):
            report.error(block.field_lines["answer"], "Answer is not a finite number")
        if "scale" not in block.fields:
            report.warn(
                block.line,
                "no Scale: the app will use 10, a factor of ten"
                if question.distribution == LOGNORMAL
                else "no Scale: the app will use 10, which rarely fits",
            )
        elif not math.isfinite(question.scale) or question.scale <= 0:
            report.error(
                block.field_lines["scale"],
                "Scale of a lognormal question must be a finite factor, more than 1"
                if question.distribution == LOGNORMAL
                else "Scale must be a positive number",
            )
        if not question.unit:
            report.warn(block.line, "no Unit: players will not know what to answer in")
        if not question.text:
            report.error(block.field_lines["question"], "Question is empty")
        if len(question.text) > MAX_QUESTION_CHARS:
            report.warn(
                block.field_lines["question"],
                f"Question is {len(question.text)} characters; over {MAX_QUESTION_CHARS} is hard"
                " to read in 30 seconds (move background to Intro)",
            )
        if len(question.intro) > MAX_INTRO_CHARS:
            report.warn(block.field_lines["intro"], f"Intro is {len(question.intro)} characters")
        for name, value in (
            ("question", question.text),
            ("intro", question.intro),
            ("factoid", question.fun_fact),
        ):
            problem = _unbalanced_markup(value)
            if problem:
                report.warn(block.field_lines[name], f"{name.title()} has {problem}")
        key = " ".join(question.text.lower().split())
        if key in seen:
            report.warn(block.line, f"same question as the one on line {seen[key]}")
        seen.setdefault(key, block.line)

        scale_ok = math.isfinite(question.scale) and question.scale > 0
        if scale_ok:
            _check_scale(report, block, question, verbose=verbose)
        if "fetch" in block.fields and math.isfinite(question.answer):
            _check_fetch(report, block, question.answer, fetch=fetch, replay=replay)
    return report


def apply_updates(text: str, updates: dict[int, str]) -> str:
    """Rewrite the Answer on the given 1-based line numbers."""
    lines = text.splitlines(keepends=True)
    for number, value in updates.items():
        line = lines[number - 1]
        key, _, _ = line.partition(":")
        ending = "\n" if line.endswith("\n") else ""
        lines[number - 1] = f"{key}: {value}{ending}"
    return "".join(lines)


def _resolve(name: str) -> Path:
    path = Path(name)
    if path.is_file():
        return path
    by_slug = QUIZZES_DIR / f"{name}.txt"
    if by_slug.is_file():
        return by_slug
    raise FileNotFoundError(f"no such quiz file or quiz code: {name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bayesian-quiz-check",
        description="Check quiz files before a quiz night.",
    )
    parser.add_argument("quiz", nargs="+", help="a quiz file, or a quiz code in quizzes/")
    parser.add_argument(
        "--fetch", action="store_true", help="run Fetch scripts and compare with Answer"
    )
    parser.add_argument(
        "--update", action="store_true", help="with --fetch: write today's answers to the file"
    )
    parser.add_argument(
        "--replay", action="store_true", help="check Fetch scripts against stored snapshots"
    )
    parser.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    parser.add_argument("-v", "--verbose", action="store_true", help="show simulated rooms")
    args = parser.parse_args(argv)
    if args.update and not args.fetch:
        parser.error("--update needs --fetch")

    failed = False
    for name in args.quiz:
        try:
            path = _resolve(name)
        except FileNotFoundError as exc:
            print(f"{name}: {exc}")
            failed = True
            continue
        text = path.read_text()
        report = check_text(
            text, path, fetch=args.fetch, replay=args.replay, verbose=args.verbose
        )
        for finding in sorted(report.findings, key=lambda f: f.line):
            print(f"{path}:{finding.line}: {finding.level}: {finding.message}")
        for note in report.notes:
            print(f"{path}: {note}")
        if args.update and report.updates:
            path.write_text(apply_updates(text, report.updates))
            print(f"{path}: wrote {len(report.updates)} updated answer(s)")
        print(
            f"{path}: {report.questions} question(s), "
            f"{report.errors} error(s), {report.warnings} warning(s)"
        )
        if report.errors or (args.strict and report.warnings):
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

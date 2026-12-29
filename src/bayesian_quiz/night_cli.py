"""`bayesian-quiz-night`: list, export and replay recorded nights.

    bayesian-quiz-night list [slug]
    bayesian-quiz-night export <journal-or-slug> [-o night.json]
    bayesian-quiz-night replay <journal-or-slug>

A night is named by the path of its journal, by `<slug>/<night_id>`, or by the quiz code
alone, which means that quiz's latest night. Journals are looked up under `$NIGHTS_DIR`
(default: `nights/` in the repository).
"""

import argparse
import json
import sys
import time
from pathlib import Path

from . import nights


def resolve_journal(name: str) -> Path:
    """The journal a command-line argument names. Raises SystemExit when there is none."""
    path = Path(name)
    if path.is_file():
        return path
    root = nights.nights_dir()
    for candidate in (root / f"{name}.jsonl", root / name):
        if candidate.is_file():
            return candidate
    journals = nights.list_journals(name) if "/" not in name and name not in ("", ".") else []
    if journals:
        return journals[-1]
    raise SystemExit(f"No recorded night found for {name!r} (looked in {root})")


def load_night(name: str) -> dict:
    """A night file as a dict, from a night file, a journal, or a quiz code.

    This is what every command that works on a finished night should start from: a
    night file exported earlier is read as it is, a journal is exported first.
    """
    path = Path(name)
    if path.is_file():
        try:
            data = json.loads(path.read_text())
        except ValueError:
            data = None  # many lines of JSON: a journal
        if isinstance(data, dict) and data.get("format") == nights.NIGHT_FORMAT:
            return data
    night = nights.Night.load(resolve_journal(name))
    if night.night_id is None:
        raise SystemExit(f"{night.path} is not a journal of a night")
    return night.export()


def _clock(t: float | None) -> str:
    return time.strftime("%H:%M:%S", time.gmtime(t)) if t is not None else "--:--:--"


def _date(t: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(t)) if t is not None else "?"


def _number(x: float) -> str:
    return f"{x:.6g}"


# ---------------------------------------------------------------------- list


def cmd_list(args: argparse.Namespace) -> int:
    journals = nights.list_journals(args.slug)
    if not journals:
        print(f"No recorded nights in {nights.nights_dir()}")
        return 0
    rows = [("QUIZ", "NIGHT", "STARTED (UTC)", "LAST RECORD", "PHASE", "PLAYERS", "ANSWERS", "")]
    for path in journals:
        night = nights.Night.load(path)
        rows.append((
            str(night.slug or path.parent.name),
            str(night.night_id or path.stem),
            _date(night.started_at),
            _date(night.last_t),
            f"{night.phase} q{night.question_index + 1}/{len(night.questions)}",
            str(len(night.players)),
            str(sum(len(a) for a in night.answers.values())),
            "closed" if night.closed else "open",
        ))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        cells = (cell.ljust(width) for cell, width in zip(row, widths, strict=True))
        print("  ".join(cells).rstrip())
    return 0


# -------------------------------------------------------------------- export


def cmd_export(args: argparse.Namespace) -> int:
    night = load_night(args.night)
    if args.anonymised:
        from . import dataset

        if args.output in (None, "-"):
            print("--anonymised writes three files: give a directory with -o", file=sys.stderr)
            return 2
        written = dataset.write_dataset(night, args.output)
        for path in written.values():
            print(f"Wrote {path}", file=sys.stderr)
        return 0
    text = json.dumps(night, indent=2, ensure_ascii=False) + "\n"
    if args.output in (None, "-"):
        sys.stdout.write(text)
    else:
        Path(args.output).write_text(text)
        print(f"Wrote {args.output}: {len(night['players'])} players", file=sys.stderr)
    return 0


# -------------------------------------------------------------------- replay


def _describe(record: dict, night: nights.Night) -> str | None:
    kind = record.get("type")
    names = {pid: player["nickname"] for pid, player in night.players.items()}
    if kind == "night":
        return (f"night     {record.get('night_id')} of quiz {record.get('slug')!r}, "
                f"{len(record.get('questions', []))} questions")
    if kind == "join":
        return f"join      {record['nickname']} ({len(night.players)} players)"
    if kind == "estimate":
        sign = "\u00d7\u00f7" if record.get("dist") == "lognormal" else "\u00b1"
        into = record.get("open_for")
        when = f"  ({into:.1f} s in)" if into is not None else ""
        return (f"estimate  {names.get(record['id'], record['id'])}: "
                f"{_number(record['mu'])} {sign} {_number(record['sigma'])}{when}")
    if kind == "phase":
        return _describe_phase(record, night, names)
    if kind == "report":
        return f"report    room report {'shown' if record['show'] else 'hidden'}"
    if kind == "quiz":
        return "quiz      the quiz file changed while the server was down"
    if kind == "snapshot":
        return "snapshot  whole state stored (an earlier write had failed)"
    if kind == "reset":
        return "reset     night closed"
    return None


def _describe_phase(record: dict, night: nights.Night, names: dict[str, str]) -> str:
    qi = record.get("question", 0)
    phase = record["phase"]
    word = "restore   server restarted in" if record.get("cause") == "restore" else "phase    "
    text = f"{word} {phase}"
    if phase == "intro":
        text += f", slide {record.get('intro_slide', 0) + 1}"
    elif phase not in ("lobby", "end"):
        text += f", question {qi + 1}"
    if phase == "question_active":
        if record.get("cause") == "restore":
            text += f", open for {record.get('open_for') or 0:.1f} s"
        elif 0 <= qi < len(night.questions):
            text += f": {night.questions[qi].get('text', '')}"
    if phase == "show_distribution":
        answered = sum(1 for answers in night.answers.values() if qi in answers)
        text += f": {answered} of {len(night.players)} answered"
    for scored_qi, points in (record.get("points") or {}).items():
        index = int(scored_qi)
        answer = ""
        if 0 <= index < len(night.questions):
            question = night.questions[index]
            answer = f" (answer {_number(question['answer'])} {question.get('unit', '')})".rstrip()
            answer = answer.replace(" )", ")")
        ranked = sorted(points.items(), key=lambda item: -item[1])
        scores = ", ".join(f"{names.get(pid, pid)} {value:.1f}" for pid, value in ranked)
        text += f"\n{'':19}points for question {index + 1}{answer}: {scores}"
    return text


def cmd_replay(args: argparse.Namespace) -> int:
    path = resolve_journal(args.night)
    count = 0
    for record, night in nights.iter_replay(path, ticks=args.ticks):
        count += 1
        if record.get("type") == "tick":
            text = f"tick      open for {record['open_for']:.1f} s"
        else:
            text = _describe(record, night)
        if text is None:
            continue
        print(f"{_clock(record.get('t'))}  {text}")
    if not count:
        print(f"{path} holds no records")
    return 0


# -------------------------------------------------------------------- report


def cmd_report(args: argparse.Namespace) -> int:
    """One night: its report. Several nights with --json: one report per line."""
    from . import calibration

    for name in args.night:
        night = load_night(name)
        report = calibration.report_from_night(night)
        if args.json:
            if len(args.night) == 1:
                print(json.dumps(report, indent=2))
            else:
                print(json.dumps(report))
            continue
        room = report["room"]
        words = calibration.room_sentences(room)
        print(f"{night.get('slug', name)} {night.get('night_id', '')}".rstrip())
        print(f"  {room['n_answers']} answers from {room['n_players']} players "
              f"on {room['n_questions']} questions")
        print(f"  {words['headline']}")
        for sentence in words["sentences"]:
            print(f"  {sentence}")
        if words.get("footnote"):
            print(f"  {words['footnote']}")
    return 0


# ---------------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bayesian-quiz-night",
        description="List, export and replay recorded quiz nights.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    listing = commands.add_parser("list", help="the recorded nights, oldest first")
    listing.add_argument("slug", nargs="?", help="only the nights of this quiz")
    listing.set_defaults(run=cmd_list)

    export = commands.add_parser("export", help="write a night file (JSON) from a journal")
    export.add_argument("night", help="a journal, <slug>/<night_id>, or a quiz code")
    export.add_argument("-o", "--output", help="where to write it (default: standard output)")
    export.add_argument(
        "--anonymised", "--anonymized", action="store_true",
        help="write night.json, answers.csv and questions.csv without nicknames or ids "
        "into the directory given with -o",
    )
    export.set_defaults(run=cmd_export)

    replay = commands.add_parser("replay", help="a readable timeline of a night")
    replay.add_argument("night", help="a journal, <slug>/<night_id>, or a quiz code")
    replay.add_argument("--ticks", action="store_true", help="show the clock ticks too")
    replay.set_defaults(run=cmd_replay)

    report = commands.add_parser("report", help="the calibration report of a night")
    report.add_argument("night", nargs="+", help="night files, journals, or quiz codes")
    report.add_argument("--json", action="store_true", help="the full report as JSON")
    report.set_defaults(run=cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Question bank pipeline: drafts -> blind fact-check -> simulated room -> quiz files.

The bank itself (questions *with answers*) lives outside git, by default in `bank/`:

    bank/bank.json         every question with its history (source of truth)
    bank/<theme>.txt       the same questions as quiz files the app can load
    bank/fetch/            fetch scripts for answers that change over time
    bank/_work/            drafts, check packets and results while building

Steps (each is a subcommand; run `uv run tools/bank.py <step> --help`):

    ingest     add writer drafts (JSON) to bank.json
    packets    cut questions that need a check into blind packets (text only, no answers)
    grade      compare the checkers' answers with ours; mark verified / failed
    repair     apply rewritten questions from an adjudicator
    panel      cut blind packets for the simulated room / read the panel's estimates
    scale      set Sigma and Scale from the panel and the room model
    build      write the quiz files and the data file for the organiser page
    sample     draw a random sample of verified questions for a final re-check
    stats      one-screen summary
"""

import argparse
import json
import math
import random
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bayesian_quiz.questions import parse_quiz_file
from bayesian_quiz.room import (
    informed_sigma_from_panel,
    simulate_room,
    suggest_scale,
)

REQUIRED = ("id", "theme", "question", "answer", "unit", "factoid", "method", "source", "evidence")
DEFAULTS = {
    "intro": "",
    "tolerance": 0.0,
    "writer_sigma": None,
    "kind": "reasoning",
    "dynamic": False,
    "as_of": None,
    "notes": "",
}
MAX_QUESTION_CHARS = 220
MAX_INTRO_CHARS = 400
# A checker's number counts as the same answer if it is within the question's own tolerance,
# or within this fraction of a well-informed player's sigma (immaterial for scoring).
MATERIAL_FRACTION_OF_SIGMA = 0.05


class Bank:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "bank.json"
        self.questions: dict[str, dict] = {}
        if self.path.is_file():
            self.questions = {q["id"]: q for q in json.loads(self.path.read_text())}

    def save(self) -> None:
        ordered = sorted(self.questions.values(), key=lambda q: _id_key(q["id"]))
        self.path.write_text(json.dumps(ordered, indent=1, ensure_ascii=False) + "\n")

    @property
    def work(self) -> Path:
        return self.root / "_work"


def _id_key(qid: str) -> tuple[str, int]:
    prefix, _, number = qid.rpartition("-")
    return prefix, int(number) if number.isdigit() else 0


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def _fmt(value: float) -> str:
    return f"{value:.10g}"


def _load_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        print(f"!! cannot read {path}: {exc}")
        return None


def _draft_problems(q: dict) -> list[str]:
    problems = [f"missing {name}" for name in REQUIRED if q.get(name) in (None, "")]
    if problems:
        return problems
    if not isinstance(q["answer"], (int, float)) or not math.isfinite(q["answer"]):
        problems.append("answer is not a finite number")
    if len(q["question"]) > MAX_QUESTION_CHARS:
        problems.append(f"question is {len(q['question'])} characters")
    if len(q.get("intro") or "") > MAX_INTRO_CHARS:
        problems.append(f"intro is {len(q['intro'])} characters")
    sigma = q.get("writer_sigma")
    if sigma is not None and (not isinstance(sigma, (int, float)) or sigma <= 0):
        problems.append("writer_sigma is not positive")
    if q.get("dynamic") and not q.get("as_of"):
        problems.append("dynamic without as_of")
    return problems


# --- ingest ---------------------------------------------------------------------------


def cmd_validate(bank: Bank, args) -> None:
    """Dry run for writers: say what ingest would reject. Saves nothing."""
    bad = total = 0
    for path in args.drafts:
        drafts = _load_json(Path(path))
        if not isinstance(drafts, list):
            print(f"-- {path}: not a JSON array")
            bad += 1
            continue
        seen = set()
        for draft in drafts:
            total += 1
            qid = draft.get("id", "?") if isinstance(draft, dict) else "?"
            problems = _draft_problems(draft) if isinstance(draft, dict) else ["not an object"]
            if qid in seen:
                problems.append("id used twice in this file")
            seen.add(qid)
            if isinstance(draft, dict):
                if draft.get("kind") not in ("reasoning", "knowledge", "surprise"):
                    problems.append("kind must be reasoning, knowledge or surprise")
                if draft.get("dynamic"):
                    script = bank.root / "fetch" / f"{qid}.py"
                    snapshot = bank.root / "fetch" / "snapshots" / f"{qid}.json"
                    if not script.is_file():
                        problems.append(f"dynamic but {script} is missing")
                    elif not snapshot.is_file():
                        problems.append(f"no snapshot {snapshot}")
                    else:
                        stored = (_load_json(snapshot) or {}).get("value")
                        if stored != draft.get("answer"):
                            problems.append(f"snapshot value {stored} is not the answer")
                if "(no unit)" in str(draft.get("unit")):
                    problems.append("unit: name what is counted")
            if problems:
                bad += 1
                print(f"-- {qid}: {'; '.join(problems)}")
    print(f"{total} questions, {bad} with problems")



def cmd_ingest(bank: Bank, args) -> None:
    added = skipped = 0
    for path in args.drafts:
        drafts = _load_json(Path(path))
        if not isinstance(drafts, list):
            continue
        for draft in drafts:
            if not isinstance(draft, dict):
                continue
            qid = draft.get("id", "?")
            problems = _draft_problems(draft)
            if qid in bank.questions and not args.replace:
                problems.append("id already in the bank")
            if problems:
                print(f"-- skip {qid}: {'; '.join(problems)}")
                skipped += 1
                continue
            q = {**DEFAULTS, **{k: draft[k] for k in draft if k in REQUIRED or k in DEFAULTS}}
            for name in ("question", "intro", "factoid", "unit", "source", "evidence", "notes"):
                q[name] = _one_line(q[name])
            q["answer"] = float(q["answer"])
            q["tolerance"] = float(q["tolerance"] or 0.0)
            fetch = bank.root / "fetch" / f"{qid}.py"
            q["fetch"] = f"fetch/{qid}.py" if q["dynamic"] and fetch.is_file() else None
            if q["dynamic"] and not q["fetch"]:
                print(f"-- {qid}: dynamic but no fetch script; kept as a pinned-date question")
            q.update(rev=1, status="draft", checks=[], panel=[], sigma=None, scale=None, flags=[])
            bank.questions[qid] = q
            added += 1
    bank.save()
    print(f"ingested {added}, skipped {skipped}; bank has {len(bank.questions)} questions")


# --- blind packets and grading --------------------------------------------------------


def _blind(q: dict) -> dict:
    """What a checker or panelist may see: the text on the projector, nothing else."""
    seen = {"id": q["id"], "intro": q["intro"], "question": q["question"], "unit": q["unit"]}
    if q.get("dynamic") and q.get("as_of"):
        seen["today"] = q["as_of"]  # the date "today" meant when the answer was taken
    return seen


def _stale(bank: Bank, kind: str, name: str, q: dict) -> bool:
    """True when the question was repaired after this packet was cut: its answers are void."""
    path = bank.work / f"{kind}-{name}-revs.json"
    revs = (_load_json(path) or {}) if path.exists() else {}
    return revs.get(q["id"], q["rev"]) != q["rev"]


def _needs_check(q: dict) -> bool:
    if q.get("sent_rev") == q["rev"]:
        return False  # already in a packet that has not been graded yet
    return q["status"] == "draft" and not any(c["rev"] == q["rev"] for c in q["checks"])


def _write_packets(bank: Bank, kind: str, name: str, questions: list[dict], size: int, out: Path):
    rng = random.Random(name)
    rng.shuffle(questions)
    paths = []
    for start in range(0, len(questions), size):
        folder = out / f"{kind}-{name}-{start // size + 1:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "packet.json").write_text(
            json.dumps([_blind(q) for q in questions[start : start + size]], indent=1,
                       ensure_ascii=False)
        )
        paths.append(folder)
    index = bank.work / f"{kind}-{name}.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(json.dumps([str(p) for p in paths], indent=1))
    revs = bank.work / f"{kind}-{name}-revs.json"
    revs.write_text(json.dumps({q["id"]: q["rev"] for q in questions}))
    for path in paths:
        print(path)


def cmd_packets(bank: Bank, args) -> None:
    if args.ids:
        todo = [bank.questions[i] for i in args.ids]
    else:
        todo = [q for q in bank.questions.values() if _needs_check(q)]
    _write_packets(bank, "check", args.round, todo, args.size, Path(args.out))
    for q in todo:
        q["sent_rev"] = q["rev"]
    bank.save()


def _material(q: dict) -> float:
    sigma = q.get("sigma") or q.get("writer_sigma") or 0.0
    return max(q["tolerance"], MATERIAL_FRACTION_OF_SIGMA * sigma, 1e-9 * abs(q["answer"]))


def cmd_grade(bank: Bank, args) -> None:
    folders = _load_json(bank.work / f"check-{args.round}.json") or []
    tally: Counter[str] = Counter()
    for folder in folders:
        results = _load_json(Path(folder) / "result.json")
        if not isinstance(results, list):
            tally["packet without result"] += 1
            continue
        for result in results:
            q = bank.questions.get(result.get("id"))
            if q is None or any(c["round"] == args.round for c in q["checks"]):
                continue
            if _stale(bank, "check", args.round, q):
                tally["stale (repaired since)"] += 1
                continue
            value = result.get("answer")
            verdict = result.get("verdict", "cannot_determine")
            numeric = isinstance(value, (int, float)) and math.isfinite(value)
            match = numeric and abs(value - q["answer"]) <= _material(q)
            if verdict == "reproduced" and match:
                outcome = "pass"
            elif verdict == "ambiguous":
                outcome = "ambiguous-match" if match else "ambiguous"
            elif numeric and not match:
                outcome = "mismatch"
            else:
                outcome = "unverified"
            q["checks"].append({
                "round": args.round,
                "rev": q["rev"],
                "outcome": outcome,
                "answer": value if numeric else None,
                "verdict": verdict,
                "source": _one_line(result.get("source")),
                "evidence": _one_line(result.get("evidence")),
                "ambiguity": _one_line(result.get("ambiguity")),
                "wording": _one_line(result.get("wording")),
            })
            if q["status"] in ("draft", "verified"):
                q["status"] = "verified" if outcome == "pass" else "failed"
            tally[outcome] += 1
    bank.save()
    print(f"round {args.round}: " + ", ".join(f"{k} {v}" for k, v in sorted(tally.items())))


def cmd_failures(bank: Bank, args) -> None:
    """Write what an adjudicator needs: our record next to what the checkers found."""
    failed = [q for q in bank.questions.values() if q["status"] == "failed"]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for start in range(0, len(failed), args.size):
        path = out / f"failures-{args.name}-{start // args.size + 1:02d}.json"
        path.write_text(json.dumps(failed[start : start + args.size], indent=1, ensure_ascii=False))
        print(path)
    print(f"{len(failed)} failed questions")


def cmd_existing(bank: Bank, args) -> None:
    """Write _work/existing.md: every question text so far, so writers do not repeat them."""
    by_theme: dict[str, list[str]] = {}
    seen = set()
    for q in bank.questions.values():
        if q["status"] != "dropped":
            by_theme.setdefault(q["theme"], []).append(q["question"])
            seen.add(q["id"])
    for draft in sorted((bank.work / "drafts").glob("*.json")):
        try:
            items = json.loads(draft.read_text())
        except json.JSONDecodeError:
            continue  # a writer is in the middle of saving it
        for item in items:
            if isinstance(item, dict) and item.get("id") not in seen and item.get("question"):
                by_theme.setdefault(item.get("theme", "?"), []).append(item["question"])
    lines = ["# What the bank already asks (do not repeat these or close variants)", ""]
    for theme in sorted(by_theme):
        lines += [f"## {theme}", *(f"- {text}" for text in by_theme[theme]), ""]
    (bank.work / "existing.md").write_text("\n".join(lines))
    print({theme: len(texts) for theme, texts in sorted(by_theme.items())})


def cmd_remarks(bank: Bank, args) -> None:
    """Write what an editor needs: passed questions whose checker still had a remark."""
    rows = []
    for q in bank.questions.values():
        current = [c for c in q["checks"] if c["rev"] == q["rev"]]
        if q["status"] != "verified" or not current or q.get("remarks_seen") == q["rev"]:
            continue
        last = current[-1]
        if last["wording"] or last["ambiguity"]:
            rows.append({
                **{k: q[k] for k in ("id", "intro", "question", "answer", "unit", "factoid",
                                     "tolerance", "source", "evidence", "notes")},
                "checker_answer": last["answer"],
                "checker_wording": last["wording"],
                "checker_ambiguity": last["ambiguity"],
            })
            q["remarks_seen"] = q["rev"]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for start in range(0, len(rows), args.size):
        path = out / f"remarks-{args.name}-{start // args.size + 1:02d}.json"
        path.write_text(json.dumps(rows[start : start + args.size], indent=1, ensure_ascii=False))
        print(path)
    bank.save()
    print(f"{len(rows)} verified questions with checker remarks")


def cmd_repair(bank: Bank, args) -> None:
    """Apply an adjudicator's decisions: {"id", "action": "fix"|"drop"|"uphold", ...fields}."""
    tally: Counter[str] = Counter()
    for path in args.repairs:
        for item in _load_json(Path(path)) or []:
            q = bank.questions.get(item.get("id"))
            if q is None:
                continue
            action = item.get("action")
            q.setdefault("repairs", []).append(
                {"action": action, "reason": _one_line(item.get("reason")), "rev": q["rev"]}
            )
            if action == "drop":
                q["status"] = "dropped"
            elif action in ("fix", "uphold"):
                changed = {
                    k: item[k]
                    for k in (*REQUIRED, *DEFAULTS)
                    if k in item and k not in ("id", "theme") and item[k] != q.get(k)
                }
                problems = _draft_problems({**q, **changed})
                if problems:
                    print(f"-- {q['id']}: repair rejected: {'; '.join(problems)}")
                    tally["rejected"] += 1
                    continue
                for name, value in changed.items():
                    q[name] = _one_line(value) if isinstance(value, str) else value
                q["answer"] = float(q["answer"])
                shown = {"question", "intro", "unit", "answer"} & changed.keys()
                q["rev"] += 1  # a fresh checker looks at it again, upheld or fixed
                if shown:
                    q["panel"] = []  # what players see changed: the room must answer again
                    q["sigma"] = q["scale"] = None
                else:
                    for estimate in q["panel"]:
                        if estimate["rev"] == q["rev"] - 1:
                            estimate["rev"] = q["rev"]
                q["status"] = "draft"
            else:
                continue
            tally[action] += 1
    bank.save()
    print("repairs: " + ", ".join(f"{k} {v}" for k, v in sorted(tally.items())))


# --- simulated room -------------------------------------------------------------------


def cmd_panel(bank: Bank, args) -> None:
    if args.read:
        read = 0
        for folder in _load_json(bank.work / f"panel-{args.name}.json") or []:
            for path in sorted(Path(folder).glob("estimates-*.json")):
                for item in _load_json(path) or []:
                    q = bank.questions.get(item.get("id"))
                    mu, sigma = item.get("mu"), item.get("sigma")
                    ok = all(isinstance(v, (int, float)) and math.isfinite(v) for v in (mu, sigma))
                    if q is None or not ok or sigma <= 0 or _stale(bank, "panel", args.name, q):
                        continue
                    entry = {"who": path.stem, "rev": q["rev"], "mu": mu, "sigma": sigma}
                    fun = item.get("fun")
                    if isinstance(fun, (int, float)) and 1 <= fun <= 5:
                        entry["fun"] = fun
                    q["panel"].append(entry)
                    read += 1
        bank.save()
        print(f"read {read} estimates")
        return
    todo = [
        q for q in bank.questions.values()
        if q["status"] in ("draft", "verified")
        and (
            sum(p["rev"] == q["rev"] for p in q["panel"]) < args.want
            or (args.need_fun and not any("fun" in p for p in q["panel"] if p["rev"] == q["rev"]))
        )
    ]
    _write_packets(bank, "panel", args.name, todo, args.size, Path(args.out))


def cmd_scale(bank: Bank, args) -> None:
    done = 0
    for q in bank.questions.values():
        estimates = [(p["mu"], p["sigma"]) for p in q["panel"] if p["rev"] == q["rev"]]
        if len(estimates) < 2:
            continue
        panel_sigma = informed_sigma_from_panel(q["answer"], estimates)
        # Simulated players are language models: they do 30-second arithmetic too well and
        # sometimes simply recall the figure. The writer's guess errs the other way (it knows
        # the answer and how hard it was to find). Take the geometric mean of the two.
        writer_sigma = q["writer_sigma"] or panel_sigma
        sigma = math.sqrt(panel_sigma * writer_sigma)
        room = suggest_scale(sigma)
        q["sigma"] = float(f"{sigma:.3g}")
        q["scale"] = room.scale
        q["room"] = {name: round(points) for name, points in room.median.items()}
        flags = set()
        misses = sum(abs(mu - q["answer"]) > 3 * s for mu, s in estimates)
        if misses * 2 > len(estimates):
            flags.add("surprising")  # most of the panel was confidently wrong
        if q["answer"] and sigma / abs(q["answer"]) > 0.6 and min(mu for mu, _ in estimates) > 0:
            flags.add("wide")  # guesses span a wide range: a normal distribution fits poorly
        if panel_sigma < 0.25 * writer_sigma or sigma <= max(q["tolerance"], 1e-12) * 2:
            flags.add("sharp")  # the panel was far surer than the writer expected: easy to nail
        if room.scale < 0.5:
            flags.add("small")  # the app's sigma input stops at 0.1 and shows one decimal
        q["flags"] = sorted(flags)
        ratings = [p["fun"] for p in q["panel"] if p["rev"] == q["rev"] and "fun" in p]
        q["fun"] = round(sum(ratings) / len(ratings), 2) if ratings else None
        done += 1
    bank.save()
    print(f"scaled {done} questions")


# --- output ---------------------------------------------------------------------------


def quiz_block(q: dict, *, notes: bool = True) -> str:
    """One question in the quiz file format. With notes=False, only what the app shows."""
    lines = []
    if notes:
        lines += [f"Id: {q['id']}", f"Theme: {q['theme']}", f"Kind: {q['kind']}"]
    if q["intro"]:
        lines.append(f"Intro: {q['intro']}")
    lines += [f"Question: {q['question']}", f"Answer: {_fmt(q['answer'])}", f"Unit: {q['unit']}"]
    scale = q["scale"] or (2.0 * q["writer_sigma"] if q["writer_sigma"] else 10.0)
    lines.append(f"Scale: {_fmt(scale)}")
    lines.append(f"Factoid: {q['factoid']}")
    if notes:
        if q["sigma"]:
            lines.append(f"Sigma: {_fmt(q['sigma'])}")
        lines.append(f"Source: {q['source']}")
        if q["as_of"]:
            lines.append(f"As-Of: {q['as_of']}")
        if q["tolerance"]:
            lines.append(f"Tolerance: {_fmt(q['tolerance'])}")
    if q["fetch"]:
        lines.append(f"Fetch: {q['fetch']}")
    if notes:
        passed = [c for c in q["checks"] if c["rev"] == q["rev"] and c["outcome"] == "pass"]
        if q["status"] == "verified" and passed:
            rounds = ", ".join(c["round"] for c in passed)
            lines.append(f"Checked: independent check passed ({rounds}); {passed[-1]['source']}")
        else:
            lines.append(f"Checked: NOT VERIFIED ({q['status']})")
    return "\n".join(lines) + "\n"


def _slug(theme: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", theme.lower()).strip("-")


def cmd_build(bank: Bank, args) -> None:
    by_theme: dict[str, list[dict]] = {}
    for q in sorted(bank.questions.values(), key=lambda q: _id_key(q["id"])):
        if q["status"] != "dropped":
            by_theme.setdefault(q["theme"], []).append(q)
    for old in bank.root.glob("*.txt"):
        old.unlink()
    files = 0
    for theme, questions in by_theme.items():
        # verified questions first, so the top of each file is safe to use
        questions.sort(key=lambda q: q["status"] != "verified")
        text = "\n".join(quiz_block(q) for q in questions)
        path = bank.root / f"{_slug(theme)}.txt"
        path.write_text(text)
        parsed = parse_quiz_file(text)  # the app's own parser must accept every file
        assert len(parsed) == len(questions), path
        files += 1
    page = bank.root / "page"
    page.mkdir(exist_ok=True)
    picks = bank.root / "shortlist.json"
    shortlist = _load_json(picks) if picks.is_file() else []
    keep = ("id", "theme", "kind", "intro", "question", "answer", "unit", "scale", "sigma",
            "factoid", "source", "evidence", "as_of", "tolerance", "fetch", "status", "flags",
            "room", "dynamic", "notes", "fun")
    rows = []
    for q in sorted(bank.questions.values(), key=lambda q: _id_key(q["id"])):
        if q["status"] == "dropped":
            continue
        row = {k: q.get(k) for k in keep}
        row["scale"] = q["scale"] or (2.0 * q["writer_sigma"] if q["writer_sigma"] else 10.0)
        row["scaled"] = q["scale"] is not None
        row["checks"] = [
            {k: c[k] for k in ("round", "outcome", "answer", "source", "ambiguity", "wording")}
            for c in q["checks"] if c["rev"] == q["rev"]
        ]
        row["panel"] = [[p["mu"], p["sigma"]] for p in q["panel"] if p["rev"] == q["rev"]]
        script = bank.root / q["fetch"] if q["fetch"] else None
        if script and script.is_file():
            row["fetch_code"] = script.read_text()
        rows.append(row)
    data = "[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n"
    (page / "bank.json").write_text(data)
    (page / "shortlist.json").write_text(json.dumps(shortlist, indent=1, ensure_ascii=False) + "\n")
    status = {"target": 350, "summary": "", "requests": []}
    if (bank.root / "status.json").is_file():
        status.update(_load_json(bank.root / "status.json"))
    status["updated"] = f"{datetime.now(UTC):%-d %B %Y, %H:%M} UTC"
    (page / "status.json").write_text(json.dumps(status, indent=1, ensure_ascii=False) + "\n")
    for source in (Path(__file__).parent / "page").iterdir():
        shutil.copy(source, page / source.name)
    # The page is also the bank's durable private home: the container is not.
    store = page / "store"
    if store.exists():
        shutil.rmtree(store)
    store.mkdir(parents=True)
    shutil.copy(bank.path, store / "bank.json")
    for path in bank.root.glob("*.txt"):
        shutil.copy(path, store / path.name)
    # One file for all fetch scripts and snapshots, keyed by path below fetch/.
    fetch_dir = bank.root / "fetch"
    bundle = {
        str(path.relative_to(fetch_dir)): path.read_text()
        for path in sorted([*fetch_dir.glob("*.py"), *(fetch_dir / "snapshots").glob("*.json")])
    }
    (store / "fetch.json").write_text(json.dumps(bundle, indent=0, ensure_ascii=False))
    # The tooling commits too, in case the branch cannot be pushed from this session.
    repo = Path(__file__).parent.parent
    patch = subprocess.run(
        ["git", "-C", str(repo), "format-patch", "--stdout", "origin/master..HEAD"],
        capture_output=True, text=True, check=False,
    )
    if patch.returncode == 0 and patch.stdout:
        (store / "tooling.patch").write_text(patch.stdout)
    print(f"wrote {files} quiz files and page data for {len(rows)} questions")


def cmd_sample(bank: Bank, args) -> None:
    verified = sorted(q["id"] for q in bank.questions.values() if q["status"] == "verified")
    chosen = random.Random(args.seed).sample(verified, min(args.n, len(verified)))
    _write_packets(bank, "check", args.round, [bank.questions[i] for i in chosen], args.size,
                   Path(args.out))


def cmd_stats(bank: Bank, args) -> None:
    status = Counter(q["status"] for q in bank.questions.values())
    print(f"{len(bank.questions)} questions: " + ", ".join(f"{k} {v}" for k, v in status.items()))
    themes = sorted({q["theme"] for q in bank.questions.values()})
    for theme in themes:
        qs = [q for q in bank.questions.values() if q["theme"] == theme]
        c = Counter(q["status"] for q in qs)
        scaled = sum(q["scale"] is not None for q in qs)
        dynamic = sum(bool(q["fetch"]) for q in qs)
        print(f"  {theme:32} {len(qs):3}  verified {c['verified']:3}  failed {c['failed']:3}"
              f"  dropped {c['dropped']:3}  draft {c['draft']:3}  scaled {scaled:3}"
              f"  fetch {dynamic}")
    scaled = [q for q in bank.questions.values() if q["scale"] and q["status"] == "verified"]
    in_band = sum(60 <= simulate_room(q["sigma"], q["scale"]).informed <= 90 for q in scaled)
    print(f"verified and scaled: {len(scaled)}; well-informed player in 60 to 90: {in_band}")
    flags = Counter(f for q in bank.questions.values() for f in q["flags"])
    print("flags: " + (", ".join(f"{k} {v}" for k, v in flags.items()) or "none"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--bank", default="bank", help="bank folder (default: bank)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ingest", help=cmd_ingest.__doc__)
    p.add_argument("drafts", nargs="+")
    p.add_argument("--replace", action="store_true")
    p.set_defaults(run=cmd_ingest)

    p = sub.add_parser("validate", help=cmd_validate.__doc__)
    p.add_argument("drafts", nargs="+")
    p.set_defaults(run=cmd_validate)

    p = sub.add_parser("packets")
    p.add_argument("--round", required=True)
    p.add_argument("--size", type=int, default=10)
    p.add_argument("--out", required=True, help="folder outside the bank for blind packets")
    p.add_argument("--ids", nargs="*")
    p.set_defaults(run=cmd_packets)

    p = sub.add_parser("grade")
    p.add_argument("--round", required=True)
    p.set_defaults(run=cmd_grade)

    p = sub.add_parser("failures")
    p.add_argument("--name", required=True)
    p.add_argument("--size", type=int, default=12)
    p.add_argument("--out", required=True)
    p.set_defaults(run=cmd_failures)

    p = sub.add_parser("existing", help=cmd_existing.__doc__)
    p.set_defaults(run=cmd_existing)

    p = sub.add_parser("remarks", help=cmd_remarks.__doc__)
    p.add_argument("--name", required=True)
    p.add_argument("--size", type=int, default=25)
    p.add_argument("--out", required=True)
    p.set_defaults(run=cmd_remarks)

    p = sub.add_parser("repair")
    p.add_argument("repairs", nargs="+")
    p.set_defaults(run=cmd_repair)

    p = sub.add_parser("panel")
    p.add_argument("--name", required=True)
    p.add_argument("--size", type=int, default=50)
    p.add_argument("--want", type=int, default=3, help="estimates wanted per question")
    p.add_argument("--out", help="folder outside the bank for blind packets")
    p.add_argument("--read", action="store_true", help="read estimates back instead")
    p.add_argument("--need-fun", action="store_true",
                   help="also include questions whose panel gave no appeal rating")
    p.set_defaults(run=cmd_panel)

    for name, func in (("scale", cmd_scale), ("build", cmd_build), ("stats", cmd_stats)):
        sub.add_parser(name).set_defaults(run=func)

    p = sub.add_parser("sample")
    p.add_argument("--round", required=True)
    p.add_argument("-n", type=int, default=50)
    p.add_argument("--seed", type=int, default=20270119)
    p.add_argument("--size", type=int, default=10)
    p.add_argument("--out", required=True)
    p.set_defaults(run=cmd_sample)

    args = parser.parse_args()
    args.run(Bank(Path(args.bank)), args)


if __name__ == "__main__":
    main()

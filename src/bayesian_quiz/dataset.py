"""Anonymised dataset export: a night that can be shared without saying who played.

`anonymise` turns a night dict ("bayesian-quiz-night/1") into one with the same structure
and no direct identifiers; `write_dataset` writes it as `night.json`, `answers.csv` and
`questions.csv`.

What is removed, and why (think of someone who wants to know what a particular person
answered):

- **Nicknames**: dropped. They are free text and people use their real names.
- **Participant ids**: replaced by `P01`, `P02`, ... The original ids are the values of the
  players' cookies; publishing them would also let anyone holding a cookie find their row,
  and anyone holding the journal map rows back to people.
- **Join order**: players are shuffled before they are numbered, with a generator seeded from
  the operating system unless a seed is given. The first players to join are usually the
  organisers, and the last ones the people everyone saw walk in late.
- **Join times**: dropped (`joined_at` is null). A join time relative to the start of the
  night is the join order again, and "joined 70 minutes in" points at one person.
- **Absolute timestamps**: every time is in seconds since the start of the night, rounded to
  0.1 s, and the night id keeps only the date. Clock times to the millisecond can be matched
  against server logs, chat messages and photo metadata.
- **Anything else**: the output is built from a list of known fields, so a field that a later
  version of the recorder adds (an address, a user agent, an event log) is not copied. Of a
  player only numbers are copied, never text.
- **Links between nights**: ids are numbered afresh for every night, so `P07` of one night
  and `P07` of another are different people, and a regular cannot be followed from night to
  night by id.

`write_dataset` checks the first two points the hard way: it anonymises a second copy of the
night in which every nickname and id has been replaced by a random string, and refuses to
write unless the two outputs are identical. Output that does not change when the names
change cannot contain them.

What is *not* protected, on purpose or by necessity:

- **The questions, the answers to them and the date of the night** are public: the quiz was
  held in front of a room.
- **The estimates themselves.** They are the point of the dataset, and they identify people
  to anyone who already knows what somebody answered: a player recognises their own row, a
  neighbour who saw a phone recognises that one, and a player who typed a memorable number
  (a birthday, a phone number as "mu") has written it into the file.
- **Scores.** `points` and `total_score` are kept because they can be recomputed from the
  estimates anyway. The final leaderboard was shown in the room next to nicknames, so anyone
  who photographed it can match those nicknames to rows by total score. If that matters for a
  night, do not publish the per-player rows of that night.
- **Who missed which question.** A player who arrived at question 4 has no answers before
  it, and the people who were there may remember who that was.
- **Small rooms.** With five players there is little crowd to hide in.
- **Words the quiz itself uses.** A nickname that is also a word of a question ("Python"), or
  a number that is also somebody's estimate ("42"), is still in the file, as that word and
  that number. `find_leaks` lists such coincidences for a person to look at.
- A **seed** makes the shuffle repeatable, which is what tests want and what a published
  dataset must not have: with the seed and the original order the numbering can be redone.
  Leave it at None when the output is going to be shared.

The room part of the calibration report is the same before and after anonymising: it does not
depend on the ids or the order of the players (see `calibration._Room`).
"""

import csv
import json
import math
import random
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from bayesian_quiz.calibration import z_score

FORMAT = "bayesian-quiz-night/1"
_QUESTION_FIELDS = ("index", "text", "answer", "unit", "scale", "distribution", "practice")
_TIME_DECIMALS = 1

ANSWER_COLUMNS = ("night", "player", "question", "dist", "mu", "sigma", "points", "z", "hit68",
                  "seconds_into_question", "submitted_at")
QUESTION_COLUMNS = ("night", "question", "text", "answer", "unit", "scale", "distribution",
                    "practice", "n_answers")


def _number(value) -> float | int | None:
    """A JSON number, or None for anything else (strings are never copied through)."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return value


def _relative(value, start: float | None) -> float | None:
    value = _number(value)
    if value is None or start is None:
        return None
    return round(value - start, _TIME_DECIMALS)


def _night_date(night: dict) -> str:
    """The date of the night as YYYYMMDD: public, unlike the time of day."""
    match = re.match(r"(\d{8})(?:T|$|-)", str(night.get("night_id") or ""))
    if match:
        return match.group(1)
    start = _number(night.get("started_at"))
    if start is not None:
        return datetime.fromtimestamp(start, UTC).strftime("%Y%m%d")
    return "undated"


def anonymise(night: dict, seed: int | None = None) -> dict:
    """A copy of the night without identifiers; see the module docstring for the threat model.

    Player ids become P01, P02, ... in a shuffled order, nicknames and join times are dropped,
    times are relative to the start of the night. `seed` makes the shuffle repeatable: use it
    in tests only.
    """
    rng = random.Random(seed) if seed is not None else random.SystemRandom()
    order = list(range(len(night.get("players") or [])))
    rng.shuffle(order)
    return _anonymise(night, order)


def _anonymise(night: dict, order: list[int]) -> dict:
    """`anonymise` with the shuffle given: the player at position order[0] becomes P01."""
    start = _number(night.get("started_at"))
    if start is None:  # no recorded start: the earliest time in the file stands in for it
        times = [t for p in night.get("players") or []
                 for t in [_number(p.get("joined_at")),
                           *(_number(a.get("submitted_at")) for a in p.get("answers") or [])]
                 if t is not None]
        start = min(times, default=None)
    source = list(night.get("players") or [])
    players = [source[position] for position in order]
    digits = max(2, len(str(len(players))))

    questions = []
    for position, q in enumerate(night.get("questions") or []):
        index = q.get("index")
        questions.append({
            "index": index if isinstance(index, int) and not isinstance(index, bool) else position,
            "text": str(q.get("text", "")),
            "answer": _number(q.get("answer")),
            "unit": str(q.get("unit", "")),
            "scale": _number(q.get("scale")),
            "distribution": "lognormal" if q.get("distribution") == "lognormal" else "normal",
            "practice": bool(q.get("practice", False)),
        })
    known_questions = {q["index"] for q in questions}

    anonymous_players = []
    for number, player in enumerate(players, start=1):
        answers = []
        for a in player.get("answers") or []:
            if a.get("question") not in known_questions:
                continue
            seconds = _number(a.get("seconds_into_question"))
            answers.append({
                "question": a.get("question"),
                "mu": _number(a.get("mu")),
                "sigma": _number(a.get("sigma")),
                "dist": "lognormal" if a.get("dist") == "lognormal" else "normal",
                "submitted_at": _relative(a.get("submitted_at"), start),
                "seconds_into_question": (round(seconds, _TIME_DECIMALS)
                                          if seconds is not None else None),
                "points": _number(a.get("points")),
            })
        answers.sort(key=lambda a: a["question"])
        anonymous_players.append({
            "id": f"P{number:0{digits}d}",
            "joined_at": None,
            "total_score": _number(player.get("total_score")),
            "answers": answers,
        })

    phase = night.get("phase")
    return {
        "format": FORMAT,
        "anonymised": True,
        "slug": night.get("slug") if isinstance(night.get("slug"), str) else None,
        "night_id": _night_date(night),
        "started_at": 0.0,
        "phase": phase if isinstance(phase, str) else None,
        "intro_slide": _number(night.get("intro_slide")),
        "current_question_index": _number(night.get("current_question_index")),
        "question_deadline": _relative(night.get("question_deadline"), start),
        "seconds_remaining": _number(night.get("seconds_remaining")),
        "show_report": bool(night.get("show_report", False)),
        "questions": questions,
        "players": anonymous_players,
    }


def answer_rows(anonymous: dict) -> list[dict]:
    """One row per answer of an anonymised night, with z and the 68% hit worked out."""
    questions = {q["index"]: q for q in anonymous["questions"]}
    rows = []
    for player in anonymous["players"]:
        for a in player["answers"]:
            q = questions[a["question"]]
            z = z_score(a["mu"], a["sigma"], q["answer"], a["dist"])
            rows.append({
                "night": anonymous["night_id"],
                "player": player["id"],
                "question": a["question"],
                "dist": a["dist"],
                "mu": a["mu"],
                "sigma": a["sigma"],
                "points": a["points"],
                "z": z,
                "hit68": None if z is None else int(abs(z) <= 1.0),
                "seconds_into_question": a["seconds_into_question"],
                "submitted_at": a["submitted_at"],
            })
    rows.sort(key=lambda r: (r["question"], r["player"]))
    return rows


def question_rows(anonymous: dict) -> list[dict]:
    """One row per question of an anonymised night."""
    counts: dict[int, int] = {}
    for player in anonymous["players"]:
        for a in player["answers"]:
            counts[a["question"]] = counts.get(a["question"], 0) + 1
    return [{
        "night": anonymous["night_id"],
        "question": q["index"],
        "text": q["text"],
        "answer": q["answer"],
        "unit": q["unit"],
        "scale": q["scale"],
        "distribution": q["distribution"],
        "practice": int(q["practice"]),
        "n_answers": counts.get(q["index"], 0),
    } for q in anonymous["questions"]]


def _require_anonymised(night: dict) -> None:
    if night.get("anonymised") is not True:
        raise ValueError("refusing to write a night that has not been through anonymise()")


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: "" if v is None else v for k, v in row.items()})


def write_night_json(anonymous: dict, path: str | Path) -> None:
    _require_anonymised(anonymous)
    text = json.dumps(anonymous, indent=1, ensure_ascii=False, allow_nan=False)
    Path(path).write_text(text + "\n", encoding="utf-8")


def write_answers_csv(anonymous: dict, path: str | Path) -> None:
    _require_anonymised(anonymous)
    _write_csv(Path(path), ANSWER_COLUMNS, answer_rows(anonymous))


def write_questions_csv(anonymous: dict, path: str | Path) -> None:
    _require_anonymised(anonymous)
    _write_csv(Path(path), QUESTION_COLUMNS, question_rows(anonymous))


def find_leaks(night: dict, texts: dict[str, str]) -> list[str]:
    """Nicknames and participant ids of the source night that occur in the given texts.

    `texts` maps a name (a file name, say) to its content. Returns one line per find; an
    empty list means none. A nickname that is also a word of a question ("Python") is
    reported too, and so is a nickname like "42" when somebody's estimate was 42: the search
    cannot know better, and a person should look. `write_dataset` does not rely on it.
    """
    needles = []
    for player in night.get("players") or []:
        for key in ("id", "nickname"):
            value = player.get(key)
            if isinstance(value, str) and value.strip():
                needles.append((key, value))
    return [f"{name}: {key} {value!r}" for name, text in texts.items()
            for key, value in needles if value in text]


def _scrambled(night: dict) -> dict:
    """The night with every nickname and participant id replaced by a random string."""
    return {**night, "players": [
        {**player, "id": "id-" + secrets.token_hex(8), "nickname": "nick-" + secrets.token_hex(8)}
        for player in night.get("players") or []
    ]}


def depends_on_identities(night: dict) -> bool:
    """Whether the anonymised output would change if the nicknames and ids were different.

    False is the proof that neither is in the output: the same shuffle is applied to the
    night and to a copy with random nicknames and ids, and the results are compared.
    """
    order = list(range(len(night.get("players") or [])))
    random.SystemRandom().shuffle(order)
    return _anonymise(night, order) != _anonymise(_scrambled(night), order)


def write_dataset(night: dict, out_dir: str | Path, seed: int | None = None) -> dict[str, Path]:
    """Anonymise a night and write night.json, answers.csv and questions.csv into out_dir.

    Returns the paths by file name. Raises ValueError, before writing anything, if the output
    would depend on a nickname or a participant id (see `depends_on_identities`).
    """
    if depends_on_identities(night):
        raise ValueError("anonymised output depends on nicknames or participant ids")
    anonymous = anonymise(night, seed)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {
        "night.json": out / "night.json",
        "answers.csv": out / "answers.csv",
        "questions.csv": out / "questions.csv",
    }
    write_night_json(anonymous, paths["night.json"])
    write_answers_csv(anonymous, paths["answers.csv"])
    write_questions_csv(anonymous, paths["questions.csv"])
    return paths


__all__ = [
    "ANSWER_COLUMNS", "QUESTION_COLUMNS", "anonymise", "answer_rows", "depends_on_identities",
    "find_leaks", "question_rows", "write_answers_csv", "write_dataset", "write_night_json",
    "write_questions_csv",
]

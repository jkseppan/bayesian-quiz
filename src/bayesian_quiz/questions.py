"""Quiz file parser — loads questions from RFC 822-like text files."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from bayesian_quiz.state import LOGNORMAL, NORMAL, Question

QUIZZES_DIR = Path(__file__).parent.parent.parent / "quizzes"

_SAFE_SLUG = re.compile(r"^[a-z0-9_-]{1,64}$")

_DISTRIBUTION_NAMES = {"normal": NORMAL, "lognormal": LOGNORMAL}
_YES = {"yes", "true", "1"}
_NO = {"no", "false", "0"}


@dataclass(frozen=True)
class QuizBlock:
    """One question as written in the file: lower-cased field names and where they are."""

    fields: dict[str, str]
    line: int  # 1-based line number of the block's first line
    field_lines: dict[str, int]  # field name -> 1-based line number where it starts


def parse_quiz_file(text: str) -> list[Question]:
    """Parse quiz file text into Question objects.

    Format: RFC 822-like headers separated by blank lines.
    Required fields: Question, Answer
    Optional fields: Unit, Scale, Factoid, Intro, Distribution (normal or lognormal),
    Practice (yes or no). On a lognormal question Scale is a factor greater than 1. Other
    fields are ignored, so a file can carry notes such as Source next to each question.
    """
    return [question_from_block(block) for block in parse_quiz_blocks(text)]


def question_from_block(block: QuizBlock) -> Question:
    fields = block.fields
    where = f"question starting on line {block.line}"
    if "question" not in fields:
        raise ValueError(f"Missing 'Question' field in {where}")
    if "answer" not in fields:
        raise ValueError(f"Missing 'Answer' field in {where}")
    try:
        answer = float(fields["answer"])
    except ValueError:
        raise ValueError(f"Bad number for Answer: {fields['answer']!r} in {where}") from None
    scale = 10.0
    if "scale" in fields:
        try:
            scale = float(fields["scale"])
        except ValueError:
            raise ValueError(f"Bad number for Scale: {fields['scale']!r} in {where}") from None
    distribution = NORMAL
    if "distribution" in fields:
        name = re.sub(r"[\s_-]+", "", fields["distribution"].lower())
        distribution = _DISTRIBUTION_NAMES.get(name)
        if distribution is None:
            raise ValueError(
                f"Bad Distribution: {fields['distribution']!r} in {where}"
                " (use normal or lognormal)"
            )
    if distribution == LOGNORMAL and not answer > 0:
        raise ValueError(f"A lognormal question needs a positive Answer in {where}")
    if distribution == LOGNORMAL and not scale > 1:
        raise ValueError(
            f"Bad Scale: {fields['scale']!r} in {where}"
            " (on a lognormal question Scale is a factor and must be more than 1)"
        )
    practice = False
    if "practice" in fields:
        practice_word = fields["practice"].strip().lower()
        if practice_word not in _YES | _NO:
            raise ValueError(f"Bad Practice: {fields['practice']!r} in {where} (use yes or no)")
        practice = practice_word in _YES
    return Question(
        text=fields["question"],
        answer=answer,
        unit=fields.get("unit", ""),
        fun_fact=fields.get("factoid", ""),
        scale=scale,
        intro=fields.get("intro", ""),
        distribution=distribution,
        practice=practice,
    )


def parse_quiz_blocks(text: str) -> list[QuizBlock]:
    """Split quiz file text into blocks of fields, keeping line numbers."""
    blocks: list[QuizBlock] = []
    current: list[tuple[int, str]] = []
    for number, line in enumerate([*text.splitlines(), ""], start=1):
        if line.strip() == "":
            if current:
                block = _parse_block(current)
                if block.fields:
                    blocks.append(block)
                current = []
        else:
            current.append((number, line))
    return blocks


def _parse_block(lines: list[tuple[int, str]]) -> QuizBlock:
    fields: dict[str, str] = {}
    field_lines: dict[str, int] = {}
    current_key: str | None = None
    current_value_lines: list[str] = []

    for number, line in lines:
        if ":" in line and not line[0].isspace():
            if current_key is not None:
                fields[current_key] = " ".join(current_value_lines).strip()
            key, _, value = line.partition(":")
            current_key = key.strip().lower()
            field_lines[current_key] = number
            current_value_lines = [value.strip()]
        elif current_key is not None:
            current_value_lines.append(line.strip())

    if current_key is not None:
        fields[current_key] = " ".join(current_value_lines).strip()

    return QuizBlock(fields=fields, line=lines[0][0], field_lines=field_lines)


def load_quiz(slug: str) -> list[Question]:
    slug = slug.lower()
    if not _SAFE_SLUG.match(slug):
        raise FileNotFoundError(f"Quiz not found: {slug}")
    target_key = f"QUIZ_{slug}".upper()
    env_text = next(
        (val for key, val in os.environ.items() if key.upper() == target_key),
        None,
    )
    if env_text:
        return parse_quiz_file(env_text)
    path = QUIZZES_DIR / f"{slug}.txt"
    if not path.is_file():
        raise FileNotFoundError(f"Quiz not found: {slug}")
    return parse_quiz_file(path.read_text())


def list_quizzes() -> list[str]:
    from_env = {
        key[5:].lower()
        for key in os.environ
        if key.startswith("QUIZ_") and _SAFE_SLUG.match(key[5:].lower())
    }
    from_files = set()
    if QUIZZES_DIR.is_dir():
        from_files = {p.stem for p in QUIZZES_DIR.glob("*.txt")}
    return sorted(from_env | from_files)

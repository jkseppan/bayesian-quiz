"""Tiny helper for quiz fetch scripts: scripts that print today's answer to a question.

A fetch script sits next to this file and looks like this::

    # /// script
    # requires-python = ">=3.14"
    # dependencies = []
    # ///
    \"\"\"How many releases of NumPy are on PyPI today?\"\"\"
    from quizfetch import run

    URLS = {"pypi": "https://pypi.org/pypi/numpy/json"}

    def answer(get, today):
        return len(get("pypi").json()["releases"])

    if __name__ == "__main__":
        run(URLS, answer)

``get(name)`` returns the response for ``URLS[name]`` (``.text``, ``.json()``, ``.bytes``).
``today`` is a ``datetime.date``. The script prints one number.

Modes:
    script.py                   fetch live, print today's answer
    script.py --save SNAPSHOT   fetch live, print, and store responses + answer in SNAPSHOT
    script.py --replay SNAPSHOT recompute from the stored responses and stored date, print

A snapshot makes the answer reproducible offline: ``--replay`` must print the stored value.
Only the standard library is used, so the scripts run anywhere.
"""

import argparse
import base64
import datetime
import gzip
import json
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path

USER_AGENT = "bayesian-quiz-fetch/1.0 (quiz answer refresh script)"
TIMEOUT_SECONDS = 30


class Response:
    def __init__(self, body: bytes):
        self.bytes = body

    @property
    def text(self) -> str:
        return self.bytes.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.bytes)


def _download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read()


def _encode(body: bytes) -> str:
    return base64.b64encode(gzip.compress(body, mtime=0)).decode("ascii")


def _decode(stored: str) -> bytes:
    return gzip.decompress(base64.b64decode(stored))


def compute(
    urls: dict[str, str],
    answer: Callable[[Callable[[str], Response], datetime.date], float],
    *,
    replay: dict | None = None,
) -> tuple[float, dict]:
    """Run ``answer`` live or against a stored snapshot. Returns (value, snapshot)."""
    bodies: dict[str, bytes] = {}
    if replay is not None:
        today = datetime.date.fromisoformat(replay["date"])
        stored = replay["responses"]

        def get(name: str) -> Response:
            return Response(_decode(stored[name]))
    else:
        today = datetime.date.today()

        def get(name: str) -> Response:
            if name not in bodies:
                bodies[name] = _download(urls[name])
            return Response(bodies[name])

    value = float(answer(get, today))
    snapshot = {
        "date": today.isoformat(),
        "value": value,
        "urls": urls,
        "responses": replay["responses"] if replay else {k: _encode(v) for k, v in bodies.items()},
    }
    return value, snapshot


def run(urls: dict[str, str], answer) -> None:
    parser = argparse.ArgumentParser(description=sys.modules["__main__"].__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--save", metavar="SNAPSHOT", help="fetch live and store a snapshot")
    group.add_argument("--replay", metavar="SNAPSHOT", help="recompute from a stored snapshot")
    args = parser.parse_args()

    replay = json.loads(Path(args.replay).read_text()) if args.replay else None
    value, snapshot = compute(urls, answer, replay=replay)
    if args.save:
        Path(args.save).write_text(json.dumps(snapshot, indent=1) + "\n")
    print(f"{value:g}" if value == int(value) and abs(value) < 1e15 else repr(value))

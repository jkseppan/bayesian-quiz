# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""How many years old is Python today? (counted from the first public release, 0.9.0)"""
import datetime

from quizfetch import run

URLS: dict[str, str] = {}
FIRST_RELEASE = datetime.date(1991, 2, 20)  # Python 0.9.0 posted to alt.sources


def answer(get, today):
    return round((today - FIRST_RELEASE).days / 365.2425, 1)


if __name__ == "__main__":
    run(URLS, answer)

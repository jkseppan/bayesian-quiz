"""Tests for the number filters at the ends of the range: tiny and huge values."""

import pytest

from bayesian_quiz.app import _fmt_answer, _fmt_compact


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.0000075, "0.0000075"),
        (-0.0000075, "-0.0000075"),
        (0.000012345, "0.0000123"),
        (1.6e-19, "0.00000000000000000016"),
        (0.0001, "0.0001"),
        (0.00123456, "0.00123"),
        (0.5, "0.5"),
        (0.99999, "1"),
        (0, "0"),
        (35.8, "35.8"),
        (125.25, "125.25"),
        (2300.0, "2\u202f300"),
    ],
)
def test_fmt_answer(value, text):
    assert _fmt_answer(value) == text


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (999_000_000_000, "999B"),
        (999_999_999_999, "1T"),
        (1e12, "1T"),
        (3e12, "3T"),
        (-2.5e12, "-2.5T"),
        (4.5e14, "450T"),
        (2e15, "2000T"),
        (1.07e9, "1.07B"),
        (999_999, "1M"),
        (21.9, "21.9"),
    ],
)
def test_fmt_compact(value, text):
    assert _fmt_compact(value) == text

"""dist-chart.js in a real browser: ranges, ticks and drawing on linear and log axes."""

import itertools
import math
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

import bayesian_quiz

SCRIPT = (Path(bayesian_quiz.__file__).parent / "static" / "dist-chart.js").read_text()
PAGE = '<svg id="c" viewBox="0 0 800 320" style="width:1200px;height:600px"></svg>'


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(PAGE)
        page.add_script_tag(content=SCRIPT)
        yield page
        browser.close()


def est(mu, sigma, dist="lognormal"):
    return {"mu": mu, "sigma": sigma, "dist": dist}


def draw(page, estimates, answer=None, unit="", **options):
    """Render a chart and return what a viewer would see of it."""
    return page.evaluate(
        """([estimates, unit, answer, options]) => {
            const svg = document.getElementById("c");
            svg.innerHTML = "";
            svg.setAttribute("viewBox", "0 0 800 320");
            renderDistChart("c", estimates, unit, answer, true, options);
            const line = svg.querySelector('[data-role="answer"]');
            return {
                axis: svg.getAttribute("data-axis"),
                html: svg.outerHTML,
                ticks: [...svg.querySelectorAll('[data-role="tick"]')].map(t => {
                    const b = t.getBBox();
                    return {text: t.textContent, x: +t.getAttribute("x"),
                            left: b.x, right: b.x + b.width};
                }),
                texts: [...svg.querySelectorAll("text")].map(t => t.textContent),
                paths: svg.querySelectorAll("path").length,
                answerX: line ? +line.getAttribute("x1") : null,
                width: svg.viewBox.baseVal.width,
            };
        }""",
        [estimates, unit, answer, options],
    )


def labels(chart):
    return [t["text"] for t in chart["ticks"]]


def assert_sound(chart):
    assert "NaN" not in chart["html"]
    assert "Infinity" not in chart["html"]
    assert chart["ticks"]
    for a, b in itertools.pairwise(chart["ticks"]):
        assert a["right"] < b["left"], f"labels collide: {a} {b}"


class TestLogAxis:
    def test_axis_kind_follows_the_estimates(self, page):
        assert draw(page, [est(1000, 3)])["axis"] == "log"
        assert draw(page, [est(1000, 3, "normal")])["axis"] == "linear"
        assert draw(page, [{"mu": 1000, "sigma": 3}])["axis"] == "linear"
        assert draw(page, [est(1000, 3)], log=False)["axis"] == "linear"

    @pytest.mark.parametrize("fit", [False, True])
    def test_decades_and_answer_on_its_tick(self, page, fit):
        chart = draw(page, [est(100, 5), est(20000, 5)], answer=1000, fit=fit)
        assert_sound(chart)
        assert labels(chart) == ["1", "10", "100", "1k", "10k", "100k", "1M"]
        tick = next(t for t in chart["ticks"] if t["text"] == "1k")
        assert chart["answerX"] == pytest.approx(tick["x"], abs=1e-6)
        gaps = [b["x"] - a["x"] for a, b in itertools.pairwise(chart["ticks"])]
        assert max(gaps) - min(gaps) < 1e-6

    def test_curve_peaks_at_the_best_guess(self, page):
        chart = draw(page, [est(1000, 10)], answer=1000)
        # a single bell in log space is symmetric, so its centre is the plot's centre
        assert chart["answerX"] == pytest.approx(400, abs=1e-6)

    def test_narrow_ranges_get_finer_round_values(self, page):
        assert labels(draw(page, [est(100, 1.6)])) == ["50", "100", "200"]
        chart = draw(page, [est(250, 1.1)])
        assert_sound(chart)
        assert labels(chart) == ["200", "220", "240", "260", "280", "300", "320"]

    def test_wide_ranges_skip_decades(self, page):
        chart = draw(page, [est(1e6, 1000)], fontScale=1.8)
        assert_sound(chart)
        assert 3 <= len(chart["ticks"]) <= 8
        assert "1M" in labels(chart)

    def test_tiny_values_use_powers_throughout(self, page):
        chart = draw(page, [est(1e-5, 5)])
        assert_sound(chart)
        assert not any("0.0" in t for t in labels(chart))
        assert "10\u207b\u2075" in labels(chart)

    def test_answer_far_from_the_crowd_is_in_view(self, page):
        chart = draw(page, [est(100, 2), est(200, 2)], answer=8.2e9, unit="people")
        assert_sound(chart)
        assert 0 < chart["answerX"] < chart["width"]
        assert "8.2B people" in chart["texts"]


CROWDS = {
    "normal": [est(30, 5, "normal"), est(40, 10, "normal")],
    "normal identical": [est(30, 5, "normal")] * 10,
    "normal needle": [est(1e9, 1e-9, "normal")],
    "normal zero": [est(0, 1e-300, "normal")],
    "normal huge": [est(1e308, 1e308, "normal"), est(-1e308, 1e308, "normal")],
    "normal tiny": [est(2e-9, 1e-9, "normal")],
    "single": [est(5000, 3)],
    "identical": [est(5000, 3)] * 12,
    "factor near 1": [est(5000, 1.000000001)] * 3,
    "factor just above 1": [est(8e9, 1 + 2**-52)],
    "factor huge": [est(5000, 1e6)],
    "one joker": [est(5000, 2)] * 5 + [est(5000, 1e6)],
    "mixed magnitudes": [est(1e-6, 2), est(3, 10), est(1e12, 5)] * 4,
    "extreme": [est(1e-300, 1e6), est(1e300, 1e6)],
    "invalid among valid": [est(0, 3), est(-5, 3), est(10, 1), est(10, 0.5), est(100, 3)],
}


@pytest.mark.parametrize("fit", [False, True])
@pytest.mark.parametrize("answer", [None, 0, -3, 1000, 1e-7, 8.2e9])
@pytest.mark.parametrize("crowd", CROWDS)
def test_no_nan_whatever_the_input(page, crowd, answer, fit):
    estimates = CROWDS[crowd]
    chart = draw(page, estimates, answer=answer, unit="people", fit=fit,
                 own=estimates[-1], fontScale=1.8 if not fit else 1)
    assert_sound(chart)
    assert chart["paths"] >= 3


def test_nothing_drawable_leaves_an_empty_chart(page):
    chart = draw(page, [est(0, 3), est(-1, 2)], answer=5)
    assert chart["axis"] == "log"
    assert chart["paths"] == 0


def test_one_joker_does_not_flatten_a_small_room(page):
    r = page.evaluate("e => computeRobustRange(e, null)", CROWDS["one joker"])
    assert r["xMax"] - r["xMin"] < 6


class TestRangeUnits:
    def test_log_range_is_in_log10_units(self, page):
        r = page.evaluate("computeRobustRange([{mu: 100, sigma: 10, dist: 'lognormal'}], null)")
        assert (r["xMin"], r["xMax"]) == pytest.approx((-0.75, 4.75))

    def test_only_the_linear_axis_stops_at_zero(self, page):
        r = page.evaluate("computeRobustRange([{mu: 10, sigma: 10, dist: 'normal'}], null)")
        assert r["xMin"] == 0

    def test_a_range_handed_back_gives_the_same_chart(self, page):
        crowd = [est(100, 3), est(5000, 4)]
        r = page.evaluate("([e, a]) => computeRobustRange(e, a)", [crowd, 1e6])
        assert draw(page, crowd, answer=1e6, **r)["html"] == draw(page, crowd, answer=1e6)["html"]
        assert r["xMin"] < math.log10(1e6) < r["xMax"]


def test_formatting(page):
    assert page.evaluate("[1000, 0.002, 8e9, 999999, 3e12, 0].map(formatAnswer)") == [
        "1,000", "0.002", "8B", "1M", "3T", "0"]
    assert page.evaluate("formatTick(7500, 2500, 10000)") == "7.5k"

# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
# ruff: noqa: RUF001  (Greek letters, multiplication signs and dashes in slide text are meant)
"""A lightning-talk deck about what a quiz night's data shows.

    uv run --frozen --python 3.14 tools/deck.py <night-file>... -o deck.html

Reads one or more night files ("bayesian-quiz-night/1", raw or anonymised) and writes one
self-contained HTML file: no network requests, no external fonts, keyboard navigation
(arrows, space, PageUp/PageDown, Home, End; F for full screen), one slide per printed page.

Every number on a slide is computed here from those night files by
`bayesian_quiz.calibration` (`report_from_night`, `room_view`, `insights_from_night`); with
several nights they are pooled (`combine_nights`). The only figures that are not data are
the definitions: 68% for a one-sigma range and 95% for the level of the intervals. No player
is named and no player id is written: the room part of the report is embedded for
reference, the per-player part is not.
"""

import argparse
import html
import json
import math
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from bayesian_quiz.calibration import (
    P68,
    combine_nights,
    format_factor,
    format_percent,
    insights_from_night,
    report_from_night,
    room_view,
)

INDIGO = "#4f46e5"
INK = "#0f172a"
MUTED = "#64748b"
GRID = "#e2e8f0"

esc = html.escape


# ---------------------------------------------------------------- small formatters

def fmt_number(x: float | None) -> str:
    """A quantity as people write it: 178,947 or 21.9 or 125.25."""
    if x is None:
        return "–"
    if abs(x) >= 1000:
        return f"{x:,.0f}"
    text = f"{x:.3g}" if abs(x) < 100 else f"{x:.1f}"
    if "e" in text:
        text = f"{x:.4f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def shorten(text: str, limit: int = 64) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def night_date(night: dict) -> str | None:
    """The date of a night for the title slide, from its id or its start time."""
    match = re.match(r"(\d{4})(\d{2})(\d{2})", str(night.get("night_id") or ""))
    try:
        if match:
            day = datetime(int(match[1]), int(match[2]), int(match[3]), tzinfo=UTC)
        elif isinstance(night.get("started_at"), int | float) and night["started_at"] > 86400:
            day = datetime.fromtimestamp(night["started_at"], UTC)
        else:
            return None
    except ValueError:
        return None
    return f"{day.day} {day.strftime('%B %Y')}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# ---------------------------------------------------------------- charts (inline SVG)

def _tick(chart: dict, tick: dict, baseline: bool) -> str:
    """A horizontal grid line with its label on the left."""
    stroke = "#94a3b8" if baseline else GRID
    return (f'<line x1="{chart["left"]}" x2="{chart["right"]}" y1="{tick["y"]}" '
            f'y2="{tick["y"]}" stroke="{stroke}" stroke-width="1.5"/>'
            f'<text x="{chart["left"] - 10}" y="{tick["y"] + 7}" text-anchor="end" '
            f'class="mono" font-size="20" fill="{MUTED}">{tick["label"]}</text>')


def svg_coverage(chart: dict) -> str:
    parts = [f'<svg viewBox="0 0 {chart["width"]} {chart["height"]}" role="img" '
             f'aria-label="{esc(chart["title"])}">']
    for n, tick in enumerate(chart["ticks"]):
        parts.append(_tick(chart, tick, baseline=n == 0))
    for bar in chart["bars"]:
        parts.append(f'<g><title>{esc(bar["title"])}</title>'
                     f'<path d="{bar["path"]}" fill="{INDIGO}"/>')
        if bar["low_y"] is not None and bar["high_y"] is not None:
            parts.append(f'<line x1="{bar["cx"]}" x2="{bar["cx"]}" y1="{bar["low_y"]}" '
                         f'y2="{bar["high_y"]}" stroke="#1e1b4b" stroke-width="3" '
                         'stroke-linecap="round"/>')
        parts.append(f'<line x1="{bar["target_x1"]}" x2="{bar["target_x2"]}" '
                     f'y1="{bar["target_y"]}" y2="{bar["target_y"]}" stroke="{INK}" '
                     'stroke-width="4" stroke-dasharray="9 6"/>'
                     f'<text x="{bar["cx"]}" y="{bar["value_y"]}" text-anchor="middle" '
                     f'class="mono" font-size="25" font-weight="600" fill="{INK}">'
                     f'{bar["value"]}</text>'
                     f'<text x="{bar["cx"]}" y="{chart["label_y"]}" text-anchor="middle" '
                     f'class="mono" font-size="22" fill="#475569">{bar["label"]}</text></g>')
    parts.append(f'<text x="{chart["mid_x"]}" y="{chart["caption_y"]}" text-anchor="middle" '
                 f'font-size="21" fill="{MUTED}">{esc(chart["x_label"])}</text></svg>')
    return "".join(parts)


def svg_pit(chart: dict) -> str:
    parts = [f'<svg viewBox="0 0 {chart["width"]} {chart["height"]}" role="img" '
             f'aria-label="{esc(chart["title"])}">']
    for n, tick in enumerate(chart["ticks"]):
        parts.append(_tick(chart, tick, baseline=n == 0))
    for bar in chart["bars"]:
        parts.append(f'<path d="{bar["path"]}" fill="{INDIGO}">'
                     f'<title>{esc(bar["title"])}</title></path>')
    parts.append(f'<line x1="{chart["left"]}" x2="{chart["right"]}" y1="{chart["expected_y"]}" '
                 f'y2="{chart["expected_y"]}" stroke="{INK}" stroke-width="4" '
                 'stroke-dasharray="9 6"/>')
    for x, anchor, label in ((chart["left"] + 4, "start", chart["label_low"]),
                             (chart["mid_x"], "middle", chart["label_mid"]),
                             (chart["right"] - 4, "end", chart["label_high"])):
        parts.append(f'<text x="{x}" y="{chart["label_y"]}" text-anchor="{anchor}" font-size="22" '
                     f'fill="#475569">{esc(label)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_scale(rows: list[dict]) -> str:
    """Hit rates on a 0–100% scale: a dot, its 95% interval, and the 68% of calibration.

    rows: [{"label", "estimate", "low", "high"}]; one row draws no label column.
    """
    labelled = any(r.get("label") for r in rows)
    left, right, row_h, top = (250 if labelled else 30), 970, (64 if len(rows) < 3 else 50), 56
    width, height = 1000, top + row_h * len(rows) + 46

    def x(p: float) -> float:
        return round(left + p * (right - left), 1)

    base = top + row_h * len(rows)
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="hit rate with interval">']
    for p in (0, 0.25, 0.5, 0.75, 1.0):
        parts.append(f'<line x1="{x(p)}" x2="{x(p)}" y1="{top - 8}" y2="{base}" stroke="{GRID}" '
                     f'stroke-width="1.5"/><text x="{x(p)}" y="{base + 30}" text-anchor="middle" '
                     f'class="mono" font-size="22" fill="{MUTED}">{format_percent(p)}</text>')
    parts.append(f'<line x1="{x(P68)}" x2="{x(P68)}" y1="{top - 14}" y2="{base}" stroke="{INK}" '
                 f'stroke-width="4" stroke-dasharray="9 6"/><text x="{x(P68)}" y="{top - 24}" '
                 f'text-anchor="middle" font-size="24" fill="{INK}">calibrated: 68%</text>')
    for n, row in enumerate(rows):
        cy = top + row_h * (n + 0.5)
        if row.get("label"):
            parts.append(f'<text x="{left - 20}" y="{cy + 8}" text-anchor="end" font-size="24" '
                         f'fill="{INK}">{esc(row["label"])}</text>')
        if row["low"] is not None and row["high"] is not None:
            parts.append(f'<line x1="{x(row["low"])}" x2="{x(row["high"])}" y1="{cy}" y2="{cy}" '
                         f'stroke="{INDIGO}" stroke-width="10" stroke-linecap="round" '
                         'opacity="0.35"/>')
        parts.append(f'<circle cx="{x(row["estimate"])}" cy="{cy}" r="13" fill="{INDIGO}" '
                     'stroke="#fff" stroke-width="3"/>')
    parts.append("</svg>")
    return "".join(parts)


def svg_bell() -> str:
    """A normal curve with its one-sigma range shaded: the picture of an answer."""
    width, height, base = 600, 300, 240
    points = []
    for step in range(121):
        z = -3.5 + 7 * step / 120
        points.append((40 + (z + 3.5) / 7 * 520, base - 190 * math.exp(-z * z / 2)))
    curve = " ".join(f"{px:.1f},{py:.1f}" for px, py in points)
    one_sigma = (40 + 2.5 / 7 * 520 - 0.01, 40 + 4.5 / 7 * 520 + 0.01)
    inside = [(px, py) for px, py in points if one_sigma[0] <= px <= one_sigma[1]]
    band = (f"{inside[0][0]:.1f},{base} " + " ".join(f"{px:.1f},{py:.1f}" for px, py in inside)
            + f" {inside[-1][0]:.1f},{base}")
    return (f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="a best guess with its '
            'uncertainty">'
            f'<polygon points="{band}" fill="{INDIGO}" opacity="0.18"/>'
            f'<polyline points="{curve}" fill="none" stroke="{INDIGO}" stroke-width="4"/>'
            f'<line x1="40" x2="560" y1="{base}" y2="{base}" stroke="#94a3b8" stroke-width="2"/>'
            f'<line x1="300" x2="300" y1="{base}" y2="50" stroke="{INDIGO}" stroke-width="2" '
            'stroke-dasharray="6 5"/>'
            f'<text x="300" y="{base + 34}" text-anchor="middle" class="mono" font-size="24" '
            f'fill="{INK}">μ  best guess</text>'
            f'<text x="300" y="{base - 60}" text-anchor="middle" font-size="24" font-weight="600" '
            f'fill="{INDIGO}">68%</text>'
            f'<text x="300" y="{base - 30}" text-anchor="middle" class="mono" font-size="20" '
            f'fill="{INDIGO}">μ ± σ</text></svg>')


def bars_html(rows: list[dict]) -> str:
    """Horizontal bars for shares, with the 68% mark: [{"label", "share", "note"}]."""
    out = ['<div class="bars">']
    for row in rows:
        share = row["share"]
        out.append(
            f'<div class="bar-row{" strong" if row.get("strong") else ""}">'
            f'<span class="bar-label">{esc(row["label"])}</span>'
            f'<span class="bar-track"><i style="width:{100 * (share or 0):.1f}%"></i></span>'
            f'<b class="mono">{format_percent(share)}</b>'
            f'<span class="bar-note">{esc(row.get("note", ""))}</span></div>')
    out.append('<p class="bars-key"><span class="key-line"></span>dashed line: the 68% a '
               'calibrated range catches</p></div>')
    return "".join(out)


# ---------------------------------------------------------------- slides

def slide(kicker: str, title: str, body: str, kind: str = "") -> str:
    return (f'<section class="slide {kind}"><p class="kicker">{esc(kicker)}</p>'
            f'<h2>{title}</h2>{body}</section>')


def build_slides(nights: list[dict]) -> list[str]:
    night = combine_nights(nights)
    view = room_view(night)
    insights = insights_from_night(night)
    room = insights["report"]["room"]
    hit, width = room["hit68"], room["width_factor"]
    counts = (f'{plural(room["n_answers"], "answer")} from {plural(room["n_players"], "player")} '
              f'on {plural(room["n_questions"], "question")}')
    dates = [d for d in dict.fromkeys(night_date(n) for n in nights) if d]
    when = ", ".join(dates) if dates else ""
    nights_text = "one night" if len(nights) == 1 else f"{len(nights)} nights"
    bounded = view["verdict"] != "too_little"
    slides = []

    # 1. Title
    slides.append(
        '<section class="slide title"><p class="kicker">Bayesian Quiz'
        f'{" · " + esc(when) if when else ""}</p>'
        '<h1>How sure were we?</h1>'
        f'<p class="lead">What {esc(counts)} say about knowing what we do not know.</p>'
        f'<p class="small">{esc(nights_text.capitalize())} of a pub quiz where every answer '
        'comes with its own error bar.</p></section>')

    # 2. The game, with the room's typical answer to its first question as the example
    example = ""
    for q in night.get("questions") or []:
        if q.get("practice") or q.get("distribution") == "lognormal":
            continue
        given = [a for p in night.get("players") or [] for a in p.get("answers") or []
                 if a.get("question") == q.get("index") and isinstance(a.get("mu"), int | float)
                 and isinstance(a.get("sigma"), int | float)]
        if given:
            unit = f' {q["unit"]}' if q.get("unit") else ""
            example = (f'<li>“{esc(shorten(str(q.get("text", "")), 90))}” '
                       "The room's typical answer: "
                       f'<b class="mono">{esc(fmt_number(median(a["mu"] for a in given)))} ± '
                       f'{esc(fmt_number(median(a["sigma"] for a in given)))}{esc(unit)}</b>.</li>')
            break
    slides.append(slide(
        "The game", "Every answer is a best guess <em>and</em> how sure you are",
        '<div class="split"><div class="figure small-figure">' + svg_bell()
        + '</div><ul class="points">'
        '<li>You answer with a best guess μ and an uncertainty σ.</li>'
        + example +
        '<li>The score (CRPS) rewards being close <em>and</em> being honest about σ: a narrow '
        'range pays off only when it is right.</li>'
        '<li>The test of honesty: μ ± σ should catch the true answer <b>68%</b> of the time.'
        '</li>'
        '</ul></div>'))

    # 3. The headline number
    if bounded:
        interval_line = (f'95% interval {format_percent(hit["low"])} to '
                         f'{format_percent(hit["high"])}. {esc(view["sentences"][0])}')
    else:
        interval_line = esc(view["sentences"][0]) if view["sentences"] else ""
    scale_rows = [{"estimate": hit["estimate"], "low": hit["low"] if bounded else None,
                   "high": hit["high"] if bounded else None,
                   "label": "all nights" if len(nights) > 1 else ""}]
    if len(nights) > 1:  # night by night under the pooled row (the latest four)
        labels = [night_date(single) or f"night {n}" for n, single in enumerate(nights, start=1)]
        if len(set(labels)) < len(labels):
            labels = [f"night {n}" for n in range(1, len(nights) + 1)]
        for n, single in list(enumerate(nights, start=1))[-4:]:
            single_room = report_from_night(single)["room"]
            if not single_room["n_answers"]:
                continue
            h = single_room["hit68"]
            wide_open = h["low"] <= 0.0 and h["high"] >= 1.0
            scale_rows.append({"label": labels[n - 1],
                               "estimate": h["estimate"],
                               "low": None if wide_open else h["low"],
                               "high": None if wide_open else h["high"]})
    slides.append(slide(
        "How calibrated was the room?",
        'Our 68% ranges caught the answer '
        f'<span class="num">{format_percent(hit["estimate"])}</span> of the time',
        '<div class="figure wide">' + svg_scale(scale_rows)
        + f'</div><p class="lead">{interval_line}</p>'
        f'<p class="small">{esc(counts)}. The interval counts each question and each player as '
        'one cluster, not each answer as an independent draw.</p>',
        "dense" if len(scale_rows) > 1 else ""))

    # 4. Coverage at several levels
    if view["coverage_chart"]:
        levels = view["coverage_chart"]["levels"]
        top = levels[-1]
        gap_grows = (top["nominal"] - top["estimate"]
                     > levels[0]["nominal"] - levels[0]["estimate"] > 0)
        slides.append(slide(
            "Said versus done",
            "The more certain the claim, the bigger the gap" if gap_grows
            else "What the ranges claimed, and what they caught",
            '<div class="split"><div class="figure">' + svg_coverage(view["coverage_chart"])
            + '</div><ul class="points">'
            + "".join(f'<li>Ranges that claimed <b>{format_percent(lv["nominal"])}</b> caught '
                      f'<b>{format_percent(lv["estimate"])}</b> '
                      f'<span class="dim">({format_percent(lv["low"])}–'
                      f'{format_percent(lv["high"])})</span></li>'
                      for lv in (levels[0], levels[1], top))
            + '<li class="dim">Bars: caught. Thin lines: 95% intervals. Dashed: claimed.</li>'
            '</ul></div>'))

    # 5. Where the truth fell
    if view["pit_chart"]:
        pit = view["pit_chart"]
        below, above = pit["shares"][0], pit["shares"][-1]
        slides.append(slide(
            "Where the truth fell",
            "Inside each person's curve, the truth sat in the tails" if pit["tails"] > 0.3
            else "Where the truth sat inside each person's curve",
            '<div class="split"><div class="figure">' + svg_pit(pit) + '</div><ul class="points">'
            f'<li><b>{format_percent(pit["tails"])}</b> of the true answers fell in the outer '
            'tenths of the curve they were scored against. Calibrated answers put 20% there.</li>'
            f'<li>{format_percent(below)} far below the curve, {format_percent(above)} far above: '
            + ("on these questions more misses were guesses that came in too low."
               if above > below else "on these questions more misses were guesses that came in "
               "too high." if below > above else "evenly on both sides.")
            + '</li><li class="dim">A flat histogram is calibration; a U means ranges too narrow.'
            '</li></ul></div>'))

    # 6. How much wider
    if bounded:
        low_text = format_factor(width["low"]) if width["low"] is not None else "unknown"
        high_text = format_factor(width["high"]) if width["high"] is not None else "unbounded"
        slides.append(slide(
            "The fix, in one number",
            f'To catch 68%, ranges had to be <span class="num">{format_factor(width["estimate"])}'
            '</span> as wide',
            f'<p class="lead">95% interval: {low_text} to {high_text}.</p>'
            '<ul class="points"><li>The width factor is the 68th percentile of '
            '|truth − guess| / σ: 1× is calibrated, above 1× is overconfident.</li>'
            '<li>It is read off the answers themselves, without assuming they follow a bell '
            'curve; wild misses stretch the upper end of the interval.</li></ul>'))

    # 7. Questions that fooled everyone
    ranked = sorted(insights["questions"], key=lambda q: q["hit_rate"])
    shown = ranked[:8]
    hardest = insights["hardest"]
    if shown:
        rows = [{"label": shorten(q["text"], 58), "share": q["hit_rate"],
                 "note": f'{q["hits"]} of {q["n_answers"]}', "strong": q in hardest[:1]}
                for q in shown]
        detail = ""
        if hardest:
            q = hardest[0]
            unit = f' {q["unit"]}' if q["unit"] else ""
            detail = (f'<p class="lead">Hardest: the room\'s median guess was '
                      f'<b>{esc(fmt_number(q["crowd_median"]))}{esc(unit)}</b>; the answer is '
                      f'<b>{esc(fmt_number(q["answer"]))}{esc(unit)}</b>.</p>')
        title = ("Which questions fooled everyone" if len(shown) == len(ranked)
                 else f"The {len(shown)} questions that fooled the most people")
        slides.append(slide("Question by question", title, bars_html(rows) + detail, "dense"))

    # 8. The crowd
    crowd = insights["crowd"]
    if crowd:
        slides.append(slide(
            "Wisdom of the crowd",
            f'The room\'s median guess would have placed <span class="num">{ordinal(crowd["rank"])}'
            f'</span> of {crowd["of"]}',
            '<ul class="points">'
            f'<li>Take the median of everyone\'s best guess on each of the '
            f'{plural(crowd["n_questions"], "question")} and enter it as a player.</li>'
            f'<li>It was closer to the truth than <b>{format_percent(crowd["closer_than"])}</b> of '
            'the individual answers. A median always beats about half; the rest is errors '
            'cancelling out.</li>'
            + (f'<li>The best individual beat {format_percent(crowd["best_individual"])} of the '
               'room on average.</li>' if crowd["best_individual"] is not None else "")
            + '<li class="dim">Ranked by how close each best guess was, question by question; '
            'players who answered at least half the questions.</li></ul>'))

    # 9. What people did with their uncertainty
    thirds = insights["widths"]["thirds"]
    if thirds["narrow"]["n"]:
        rows = [{"label": label, "share": thirds[key]["rate"],
                 "note": f'{thirds[key]["hits"]} of {thirds[key]["n"]}'}
                for key, label in (("narrow", "narrowest third of ranges"),
                                   ("middle", "middle third"), ("wide", "widest third"))]
        extra = []
        ratio = insights["widths"]["stated_vs_spread"]
        if ratio is not None:
            extra.append(f'<li>The typical σ was <b>{format_factor(ratio)}</b> the spread of the '
                         "room's own guesses: people disagreed with each other "
                         + ("more" if ratio < 1 else "less") + ' than their ranges allowed.</li>')
        if insights["median_seconds"] is not None:
            extra.append(f'<li class="dim">The typical answer arrived '
                         f'{insights["median_seconds"]:.0f} s into the question.</li>')
        slides.append(slide(
            "What people did with their uncertainty",
            "Within each question, who caught the answer?",
            bars_html(rows) + f'<ul class="points">{"".join(extra)}</ul>', "dense"))

    # 10. One person
    players = insights["players"]
    if players["with_answers"]:
        full = players["full_night"]
        lo_k, hi_k = players["calibrated_hits"]
        r, s = players["ranks"]
        def nth(k: int) -> str:
            return "largest" if k == full else "smallest" if k == 1 else f"{ordinal(k)} smallest"

        rank_text = ("not at all" if r == 0 and s > full else
                     f"only from below, by their {nth(r)} miss" if s > full else
                     f"only from above, by their {nth(s)} miss" if r == 0 else
                     f"only between their {nth(r)} and their {nth(s)} miss")
        slides.append(slide(
            "One person, one night",
            f'{plural(full, "answer")} say little about one player',
            '<div class="tiles">'
            f'<div class="tile"><b class="num">{players["narrow"]}</b>'
            '<span>players whose ranges were probably too narrow</span></div>'
            f'<div class="tile"><b class="num">{players["wide"]}</b>'
            '<span>players whose ranges were probably wider than needed</span></div>'
            f'<div class="tile"><b class="num">{players["unclear"] + players["too_little"]}</b>'
            '<span>players the night cannot tell about</span></div></div>'
            '<ul class="points">'
            f'<li>A perfectly calibrated player catches anything from {lo_k} to {hi_k} of {full} '
            'on most nights.</li>'
            f'<li>{plural(full, "answer")} bound a player\'s width factor {rank_text}.'
            '</li><li class="dim">Each call uses a 95% interval that assumes no bell curve. Even '
            'in a perfectly calibrated room, up to 1 player in 20 would get such a call by chance. '
            'Nobody is named: the phones show each player their own.</li></ul>'))

    # 11. What one night cannot tell us
    naive = insights["naive_hit68"]
    points = []
    if naive and bounded:
        points.append(
            f'<li><b>{plural(room["n_questions"], "question")} are '
            f'{plural(room["n_questions"], "cluster")}, not {room["n_answers"]} answers.</b> '
            f'Treated as independent draws the answers would claim '
            f'{format_percent(naive["low"])}–{format_percent(naive["high"])}; counting clusters '
            f'gives {format_percent(hit["low"])}–{format_percent(hit["high"])}.</li>')
    points.append('<li><b>Shocks that did not happen.</b> A kind of question that fools the whole '
                  'room, and did not come up, is not in any interval here.</li>')
    points.append('<li><b>Who and what.</b> These players chose to come and these questions were '
                  'picked to be fun: the numbers describe rooms and questions like these.</li>')
    points.append('<li><b>Why.</b> Too-narrow ranges and a shared wrong belief look the same in a '
                  'hit rate. The histogram hints at which; it does not prove it.</li>')
    slides.append(slide("Honesty slide", f"What {nights_text} cannot tell us",
                        f'<ul class="points">{"".join(points)}</ul>'))

    # Closing
    slides.append(
        '<section class="slide title"><p class="kicker">Next time</p>'
        + ('<h1>Widen your σ.</h1><p class="lead">Or do not, and find out by how much.</p>'
           if view["verdict"] == "narrow" else
           '<h1>Bring your error bars.</h1><p class="lead">Every night adds questions, and '
           'questions are what the intervals are short of.</p>')
        + '<p class="small">Intervals: exact binomial (Blaker) and order statistics for one '
        'player; two-way clustered, skewness-corrected t for the room. Code and method: '
        'bayesian_quiz/calibration.py.</p></section>')
    return slides


# ---------------------------------------------------------------- the page

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
html{font-size:min(1vw,1.7778vh);background:#0f172a}
body{font-family:"Space Grotesk",system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,
  sans-serif;color:#0f172a;overflow:hidden;height:100vh;display:flex;align-items:center;justify-content:center}
.mono,.num{font-family:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.stage{position:relative;width:100rem;height:56.25rem;background:#fff;overflow:hidden}
.slide{position:absolute;inset:0;padding:4.2rem 6rem 4.6rem;display:none;flex-direction:column;
  justify-content:center;gap:1.5rem}
.slide.active{display:flex}
.kicker{font-family:"JetBrains Mono",ui-monospace,Menlo,Consolas,monospace;font-size:1.35rem;
  letter-spacing:.2em;text-transform:uppercase;color:#64748b}
h1{font-size:7rem;line-height:1.02;font-weight:700;letter-spacing:-.02em}
h2{font-size:3.6rem;line-height:1.12;font-weight:700;letter-spacing:-.01em;max-width:86rem}
h2 em,li em{font-style:normal;color:#4f46e5}
.num{color:#4f46e5;font-weight:600;white-space:nowrap}
.lead{font-size:2.3rem;line-height:1.3;color:#334155;max-width:84rem}
.small{font-size:1.45rem;line-height:1.4;color:#64748b;max-width:84rem}
.title{align-items:flex-start}
.title h1{margin:.5rem 0 1rem}
.split{display:flex;align-items:center;gap:4rem;margin-top:.5rem}
.split .figure{flex:0 0 50rem}
.split .figure.small-figure{flex:0 0 38rem}
.figure svg{display:block;width:100%;height:auto}
.figure.wide{width:84rem;margin:.5rem 0}
.figure.wide svg{max-height:23rem}
.points{list-style:none;display:flex;flex-direction:column;gap:1.3rem;font-size:2.05rem;
  line-height:1.3;color:#1e293b;max-width:84rem}
.points li{padding-left:1.6rem;position:relative}
.points li::before{content:"";position:absolute;left:0;top:.75em;width:.7rem;height:.7rem;
  border-radius:50%;background:#4f46e5;transform:translateY(-50%)}
.points li.dim{font-size:1.5rem;color:#64748b}
.points li.dim::before{background:#cbd5e1}
.dim{color:#64748b}
.split .points{flex:1;font-size:1.95rem}
.bars{display:flex;flex-direction:column;gap:.7rem;margin-top:.3rem}
.bar-row{display:grid;grid-template-columns:47rem 1fr 5.5rem 8rem;align-items:center;gap:1.2rem;
  font-size:1.6rem;color:#334155}
.bar-row.strong .bar-label{font-weight:700;color:#0f172a}
.bar-label{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bar-track{position:relative;height:1.7rem;background:#f1f5f9;border-radius:.4rem;overflow:hidden}
.bar-track i{position:absolute;left:0;top:0;bottom:0;background:#4f46e5;
  border-radius:0 .4rem .4rem 0}
.bar-track::after{content:"";position:absolute;left:68.27%;top:0;bottom:0;
  border-left:.22rem dashed #0f172a}
.bar-row b{font-size:1.8rem;text-align:right;color:#0f172a}
.bar-note{font-size:1.3rem;color:#64748b}
.bars-key{font-size:1.3rem;color:#64748b;display:flex;align-items:center;gap:.8rem;margin-top:.3rem}
.key-line{display:inline-block;width:0;height:1.5rem;border-left:.22rem dashed #0f172a}
.dense{gap:1.1rem}
.dense .points{font-size:1.8rem;gap:.9rem}
.dense .lead{font-size:1.9rem}
.tiles{display:flex;gap:2rem;margin:.4rem 0 .6rem}
.tile{flex:1;background:#f1f5f9;border-radius:1.2rem;padding:1.6rem 2rem;display:flex;
  flex-direction:column;gap:.3rem}
.tile b{font-size:5rem;line-height:1}
.tile span{font-size:1.6rem;color:#475569}
.footer{position:absolute;left:6rem;right:6rem;bottom:1.7rem;display:flex;
  justify-content:space-between;font-size:1.15rem;color:#94a3b8;
  font-family:"JetBrains Mono",ui-monospace,Menlo,Consolas,monospace}
@media print{
  @page{size:13.333in 7.5in;margin:0}
  html{font-size:.13333in;background:#fff}
  body{display:block;height:auto;overflow:visible}
  .stage{height:auto;overflow:visible}
  .slide{display:flex;position:relative;height:7.5in;page-break-after:always;break-after:page}
  .footer{display:none}
}
"""

JS = """
(function(){
  var slides=[].slice.call(document.querySelectorAll('section.slide'));
  var counter=document.getElementById('counter');
  var current=0;
  function show(n){
    current=Math.max(0,Math.min(slides.length-1,n));
    slides.forEach(function(s,i){s.classList.toggle('active',i===current);});
    counter.textContent=(current+1)+' / '+slides.length;
    try{history.replaceState(null,'','#'+(current+1));}catch(e){}
  }
  document.addEventListener('keydown',function(e){
    if(e.metaKey||e.ctrlKey||e.altKey)return;
    var k=e.key;
    if(k==='ArrowRight'||k==='ArrowDown'||k==='PageDown'||k===' '||k==='Enter'||k==='n'){
      show(current+1);e.preventDefault();
    }
    else if(k==='ArrowLeft'||k==='ArrowUp'||k==='PageUp'||k==='Backspace'||k==='p'){
      show(current-1);e.preventDefault();
    }
    else if(k==='Home'){show(0);e.preventDefault();}
    else if(k==='End'){show(slides.length-1);e.preventDefault();}
    else if(k==='f'&&document.documentElement.requestFullscreen){
      if(document.fullscreenElement)document.exitFullscreen();
      else document.documentElement.requestFullscreen();
    }
  });
  document.addEventListener('click',function(e){
    show(current+(e.clientX<window.innerWidth/3?-1:1));
  });
  var touchX=null;
  document.addEventListener('touchstart',function(e){touchX=e.touches[0].clientX;},{passive:true});
  document.addEventListener('touchend',function(e){
    if(touchX===null)return;var dx=e.changedTouches[0].clientX-touchX;touchX=null;
    if(Math.abs(dx)>40)show(current+(dx<0?1:-1));
  },{passive:true});
  window.addEventListener('hashchange',function(){
    var n=parseInt(location.hash.slice(1),10);if(n)show(n-1);
  });
  show((parseInt(location.hash.slice(1),10)||1)-1);
})();
"""


def build_deck(nights: list[dict], title: str | None = None) -> str:
    """The whole deck as one HTML document."""
    slides = build_slides(nights)
    combined = combine_nights(nights)
    insights = insights_from_night(combined)
    data = {  # for the curious and for checking the slides; never the per-player part
        "format": "bayesian-quiz-deck/1",
        "nights": len(nights),
        "room": insights["report"]["room"],
        "level": insights["report"]["level"],
        "questions": insights["questions"],
        "crowd": insights["crowd"],
        "widths": insights["widths"],
        "players": {k: v for k, v in insights["players"].items()},
        "naive_hit68": insights["naive_hit68"],
    }
    title = title or "How sure were we? Bayesian Quiz"
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")  # inert in a script
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{esc(title)}</title><style>{CSS}</style></head><body>'
        '<main class="stage">' + "\n".join(slides)
        + f'<div class="footer"><span>{esc(title)}</span><span id="counter"></span></div></main>'
        f'<script type="application/json" id="deck-data">{payload}</script>'
        f'<script>{JS}</script></body></html>\n')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("nights", nargs="+", type=Path, help="night files (JSON)")
    parser.add_argument("-o", "--output", type=Path, required=True, help="the HTML file to write")
    parser.add_argument("--title", help="title in the browser tab and the footer")
    args = parser.parse_args(argv)
    nights = []
    for path in args.nights:
        try:
            night = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            parser.error(f"{path}: {exc}")
        if not isinstance(night, dict) or "players" not in night or "questions" not in night:
            parser.error(f"{path}: not a night file (no players or questions)")
        nights.append(night)
    args.output.write_text(build_deck(nights, args.title), encoding="utf-8")
    print(f"{args.output}: {len(build_slides(nights))} slides from {plural(len(nights), 'night')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

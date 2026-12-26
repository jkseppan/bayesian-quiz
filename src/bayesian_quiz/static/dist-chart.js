// --- Axis units ---------------------------------------------------------
// A chart is drawn in "axis units": the plain value on a linear axis, and
// log10(value) on a log axis. A log-normal estimate {mu: best guess, sigma:
// "times or divide by" factor} is then an ordinary bell centred at log10(mu)
// with standard deviation log10(sigma), so all the drawing code is shared.

// Far beyond any quiz answer, but small enough that sums of a few of these
// (and their ratios) stay finite.
var MAX_ABS = 1e300;

// Does this crowd belong on a log axis?
function isLogChart(estimates) {
    return !!(estimates && estimates.length && estimates[0].dist === "lognormal");
}

// A value in axis units, or null when it has no place on the axis (missing,
// not finite, or not positive on a log axis).
function toAxis(value, log) {
    if (typeof value !== "number" || !isFinite(value)) return null;
    if (log) return value > 0 ? Math.log10(value) : null;
    return Math.max(-MAX_ABS, Math.min(MAX_ABS, value));
}

// An estimate as a bell in axis units, or null when it cannot be drawn.
function toBell(estimate, log) {
    var mu = toAxis(estimate.mu, log);
    var sigma = log ? toAxis(estimate.sigma, true) : estimate.sigma;
    if (mu === null || typeof sigma !== "number" || !(sigma >= 0) || !isFinite(sigma)) return null;
    return {mu: mu, sigma: Math.min(sigma, MAX_ABS)};
}

function toBells(estimates, log) {
    var bells = [];
    for (var i = 0; i < estimates.length; i++) {
        var b = toBell(estimates[i], log);
        if (b) bells.push(b);
    }
    return bells;
}

// Pure function: compute a robust x-range for the estimates so a single wild
// outlier can't stretch the axis. Returns {xMin, xMax} already 5%-padded.
// `answer` is unioned into the range when it is a finite number (pass null to
// keep the pure crowd view). No DOM access here so it is unit-testable.
//
// UNITS: estimates and answer go in as plain values, the range comes out in
// AXIS UNITS: log10(value) when the chart is logarithmic, the plain value
// otherwise. renderDistChart's options.xMin/xMax take the same units, so a
// caller may interpolate between two ranges and hand the result back without
// caring which axis it is; only to compare a value with a range must it be
// converted first, with toAxis(value, isLogChart(estimates)).
// `log` overrides the axis kind otherwise taken from the estimates.
function computeRobustRange(estimates, answer, log) {
    if (log === undefined) log = isLogChart(estimates);
    var bells = toBells(estimates, log);
    var ans = toAxis(answer, log);
    var n = bells.length;
    if (n === 0) return ans === null ? {xMin: -1, xMax: 1} : {xMin: ans - 1, xMax: ans + 1};

    function sortedNum(arr) {
        return arr.slice().sort(function (a, b) { return a - b; });
    }
    // Simple sorted-index percentile (p in [0,1]).
    function pct(sorted, p) {
        var idx = Math.round(p * (sorted.length - 1));
        if (idx < 0) idx = 0;
        if (idx > sorted.length - 1) idx = sorted.length - 1;
        return sorted[idx];
    }
    function median(arr) {
        var s = sortedNum(arr);
        var mid = Math.floor(s.length / 2);
        return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
    }

    var los = [], his = [], mus = [], sigmas = [], maxReach = 0;
    for (var i = 0; i < n; i++) sigmas.push(bells[i].sigma);
    // One huge factor ("times or divide by a million") spans many decades and
    // would squash a small room into spikes: let it widen a log axis only up
    // to three times the typical spread.
    var sigmaCap = log ? 3 * median(sigmas) : Infinity;
    for (var i = 0; i < n; i++) {
        var reach = 2.5 * Math.min(bells[i].sigma, sigmaCap);
        if (reach > maxReach) maxReach = reach;
        los.push(bells[i].mu - reach);
        his.push(bells[i].mu + reach);
        mus.push(bells[i].mu);
    }

    var xMin, xMax;
    if (n >= 8) {
        // Trim lone outliers: 10th pct of lower bounds, 90th pct of upper bounds.
        xMin = pct(sortedNum(los), 0.10);
        xMax = pct(sortedNum(his), 0.90);
    } else {
        xMin = Math.min.apply(null, los);
        xMax = Math.max.apply(null, his);
    }

    // Always widen the frame to include the median of the mu values.
    var medMu = median(mus);
    if (medMu < xMin) xMin = medMu;
    if (medMu > xMax) xMax = medMu;

    // Guard degenerate spans (e.g. all estimates identical / sigma == 0). A
    // span too small for the tick labels to tell apart, or for floating point
    // to resolve, counts as degenerate too.
    var center = (xMin + xMax) / 2;
    var minSpan = log ? 0.02 : Math.max(Math.abs(center) * 1e-6, 1e-200);
    if (!(xMax - xMin >= minSpan)) {
        var padAmt = log ? maxReach : Math.max.apply(null, sigmas);
        if (!(2 * padAmt >= minSpan)) {
            padAmt = log ? minSpan : Math.abs(center) * 0.05 || 1;
        }
        xMin = center - padAmt;
        xMax = center + padAmt;
    }

    // All guesses non-negative (and the answer too, when shown): don't let the
    // 2.5-sigma tails drag the axis below zero for an obviously positive
    // quantity (years, GWh, counts...). On a log axis zero is just the value 1.
    var minMu = Math.min.apply(null, mus);
    var nonNegAxis = !log && minMu >= 0 && (ans === null || ans >= 0);
    if (nonNegAxis && xMin < 0) xMin = 0;

    // Union the answer in (when it must be included) then re-pad below.
    if (ans !== null) {
        if (ans < xMin) xMin = ans;
        if (ans > xMax) xMax = ans;
    }

    // Keep the existing 5% padding behavior (but never pad an all-positive
    // axis below zero, even when the pre-pad bound was slightly above it).
    var xPad = (xMax - xMin) * 0.05;
    xMin -= xPad;
    xMax += xPad;
    if (nonNegAxis && xMin < 0) xMin = 0;

    return {xMin: xMin, xMax: xMax};
}

// Pick the smallest "nice" step that yields at most maxTicks ticks over the
// range (i.e. the densest axis that still fits).
function niceTickStep(range, maxTicks) {
    if (!(maxTicks >= 1)) maxTicks = 1;
    var minStep = range / maxTicks;
    var mag = Math.pow(10, Math.floor(Math.log10(minStep)));
    var mults = [1, 2, 2.5, 5, 10];
    for (var i = 0; i < mults.length; i++) {
        var s = mults[i] * mag;
        if (s >= minStep) return s;
    }
    return 10 * mag;
}

// Fewest decimals that represent x exactly (within fp noise), capped at 8.
function decimalsFor(x) {
    for (var d = 0; d <= 8; d++) {
        var scaled = x * Math.pow(10, d);
        if (Math.abs(scaled - Math.round(scaled)) < 1e-6 * Math.max(1, Math.abs(scaled))) return d;
    }
    return 8;
}

// One suffix for the whole axis, chosen from its largest magnitude, so ticks
// never mix "7,500" with "10k" or "750k" with "1.0M".
function axisSuffix(step, axisMax) {
    if (step >= 1000 && axisMax >= 10000) {
        if (axisMax >= 1e12) return {divisor: 1e12, suffix: "T"};
        if (axisMax >= 1e9) return {divisor: 1e9, suffix: "B"};
        if (axisMax >= 1e6) return {divisor: 1e6, suffix: "M"};
        return {divisor: 1e3, suffix: "k"};
    }
    return {divisor: 1, suffix: ""};
}

var SUPERSCRIPTS = {"-": "\u207b", "0": "\u2070", "1": "\u00b9", "2": "\u00b2", "3": "\u00b3",
    "4": "\u2074", "5": "\u2075", "6": "\u2076", "7": "\u2077", "8": "\u2078", "9": "\u2079"};

// "10\u2076"
function powerOfTen(exponent) {
    return "10" + String(exponent).replace(/./g, function (c) { return SUPERSCRIPTS[c] || ""; });
}

// "3\u00d710\u2076", or plain "10\u2076" when the leading factor is 1
function formatPower(value) {
    var parts = value.toExponential(9).split("e");
    var mant = parseFloat(parts[0]);
    var power = powerOfTen(parseInt(parts[1], 10));
    if (Math.abs(mant) === 1) return (mant < 0 ? "-" : "") + power;
    return mant + "\u00d7" + power;
}

// Format mantissa * 10^exponent for a log axis, where neighbouring ticks differ
// by a factor, so each picks its own suffix: 0.01, 1, 20, 500, 1k, 1M, 10\u00b2\u2070.
// `tiny` says the axis reaches below 0.0001: then every tick below 1 is written
// as a power, rather than half of them as decimals.
function formatDecade(mantissa, exponent, tiny) {
    if (exponent >= 15 || exponent < -4 || (tiny && exponent < 0)) {
        return (mantissa === 1 ? "" : mantissa + "\u00d7") + powerOfTen(exponent);
    }
    if (exponent < 0) return (mantissa * Math.pow(10, exponent)).toFixed(-exponent);
    var suffix = ["", "k", "M", "B", "T"][Math.floor(exponent / 3)];
    return mantissa * Math.pow(10, exponent % 3) + suffix;
}

// Format a tick value given the tick step: enough decimals to distinguish
// neighbouring ticks (a 2.5-step axis gets one decimal), compact SI suffixes
// for large magnitudes, and no "-0". axisMax picks the shared suffix.
function formatTick(value, step, axisMax) {
    if (axisMax === undefined) axisMax = Math.abs(value);
    if (Math.abs(value) < step * 1e-6) return "0";
    // Beyond what the suffixes, or a few decimals, can show.
    if (axisMax >= 1e15 || (step < 1e-5 && axisMax < 0.01)) return formatPower(value);
    if (step < 1e-5) return String(parseFloat(value.toPrecision(10)));
    var sfx = axisSuffix(step, axisMax);
    var v = value / sfx.divisor;
    var d = decimalsFor(step / sfx.divisor);
    if (sfx.divisor > 1) return v.toFixed(d) + sfx.suffix;
    return v.toLocaleString(undefined, {minimumFractionDigits: d, maximumFractionDigits: d});
}

// Format the revealed answer for the in-chart label: compact but precise
// enough to be meaningful at any magnitude.
function formatAnswer(value) {
    var abs = Math.abs(value);
    if (abs >= 99995) {
        // Round to 3 significant digits BEFORE picking the tier, so 999,999
        // becomes "1M", not "1000k".
        if (abs >= 9.995e14) return formatPower(parseFloat(value.toPrecision(3)));
        var tiers = [[1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "k"]];
        for (var i = 0; i < tiers.length; i++) {
            var v3 = parseFloat((value / tiers[i][0]).toPrecision(3));
            if (Math.abs(v3) >= 1 && Math.abs(v3) < 1000) return v3 + tiers[i][1];
        }
    }
    if (abs > 0 && abs < 1e-4) return formatPower(parseFloat(value.toPrecision(3)));
    if (value % 1 === 0) return value.toLocaleString();
    if (abs >= 1) return value.toFixed(1);
    return parseFloat(value.toPrecision(3)).toString();
}

// Labelled ticks for a linear axis: [{at, label}] with `at` in axis units.
function linearTicks(xMin, xMax, maxTicks) {
    var step = niceTickStep(xMax - xMin, maxTicks);
    var axisMaxAbs = Math.max(Math.abs(xMin), Math.abs(xMax));
    var ticks = [];
    var first = Math.ceil(xMin / step);
    for (var i = 0; (first + i) * step <= xMax + step * 1e-6; i++) {
        ticks.push({at: (first + i) * step, label: formatTick((first + i) * step, step, axisMaxAbs)});
    }
    return ticks;
}

// Ticks for a log axis whose range is xMin..xMax in log10 units. `fits(ticks)`
// says whether the labels have room. Returns {labelled: [{at, label}], minor:
// [at, ...]}, `at` in log10 units:
//   - decades (1, 10, 100, 1k) when at least three are in range, every 2nd or
//     3rd... when they are too many;
//   - else 1-2-5 steps (100, 200, 500, 1k) when at least three are in range;
//   - else evenly spaced round values (200, 250, 300).
// Minor marks are the unlabelled decades, or 2, 3 ... 9 within each decade.
function logTicks(xMin, xMax, fits) {
    var EPS = 1e-9;
    var MAX_LABELS = 8;

    function steps(mantissas, stride) {
        var out = [];
        for (var e = Math.floor(xMin / stride) * stride; e <= xMax + EPS; e += stride) {
            for (var m = 0; m < mantissas.length; m++) {
                var at = e + Math.log10(mantissas[m]);
                if (at < xMin - EPS || at > xMax + EPS) continue;
                out.push({at: at, label: formatDecade(mantissas[m], e, xMin < -4 - EPS)});
            }
        }
        return out;
    }
    function ok(ticks) { return ticks.length >= 1 && ticks.length <= MAX_LABELS && fits(ticks); }

    var labelled = null;
    if (steps([1], 1).length >= 3) {
        var strides = [1, 2, 3, 6, 9, 12, 15, 30, 60, 90, 150, 300];
        for (var i = 0; i < strides.length; i++) {
            labelled = steps([1], strides[i]);
            if (ok(labelled)) break;
        }
    } else {
        var sets = [[1, 2, 5], [1, 3]];
        for (var i = 0; i < sets.length && !labelled; i++) {
            var some = steps(sets[i], 1);
            if (some.length >= 3 && ok(some)) labelled = some;
        }
        var lo = Math.pow(10, xMin), hi = Math.pow(10, xMax);
        if (!labelled && lo > 0 && isFinite(hi)) {
            for (var k = 7; k >= 1; k--) {
                var even = [];
                var linear = linearTicks(lo, hi, k);
                for (var i = 0; i < linear.length; i++) {
                    if (linear[i].at > 0) even.push({at: Math.log10(linear[i].at), label: linear[i].label});
                }
                if (even.length && (!labelled || even.length >= 2)) labelled = even;
                if (labelled && ok(labelled)) break;
            }
        }
        if (!labelled) labelled = steps([1], 1);
    }

    var minor = [];
    var span = xMax - xMin;
    if (span <= 60) {
        var marks = steps(span <= 6 ? [1, 2, 3, 4, 5, 6, 7, 8, 9] : [1], 1);
        for (var i = 0; i < marks.length; i++) minor.push(marks[i].at);
    }
    return {labelled: labelled, minor: minor};
}

// renderDistChart(svgId, estimates, unit, answer, drawAnswer, options)
// Estimates are {mu, sigma, dist}. When they are lognormal the axis is
// logarithmic, each curve is the bell of the logarithm, and the svg gets
// data-axis="log" (else "linear"). Values that have no place on the axis are
// left out.
// options (all optional):
//   log: true/false overrides the axis kind taken from estimates[0].dist
//   xMin, xMax: explicit (already-padded) range override, in the axis units
//     computeRobustRange returns (log10 on a log axis), so the same renderer
//     can be driven frame-by-frame for the reveal zoom animation. When omitted
//     the robust range is derived from the estimates (and answer, when present).
//   fontScale: multiplier for axis tick / unit label sizes (small screens)
//   own: {mu, sigma, dist} — highlight one estimate as "you"
//   fit: size the drawing to the SVG element's current client box instead of
//     the fixed 800x320 viewBox (projector: fills whatever space it is given,
//     with font sizes scaled to the rendered pixels).
function renderDistChart(svgId, estimates, unit, answer, drawAnswer, options) {
    if (drawAnswer === undefined) drawAnswer = true;
    if (answer === undefined) answer = null;
    options = options || {};
    var fontScale = options.fontScale || 1;
    var fit = !!options.fit;
    var svg = document.getElementById(svgId);
    if (!svg || estimates.length === 0) return;

    var log = options.log !== undefined ? !!options.log : isLogChart(estimates);
    svg.setAttribute("data-axis", log ? "log" : "linear");
    // From here on everything horizontal is in axis units.
    var bells = toBells(estimates, log);
    var own = options.own ? toBell(options.own, log) : null;
    var ansAt = toAxis(answer, log);
    if (bells.length === 0) { svg.innerHTML = ""; return; }

    var W = 800, H = 320;
    if (fit) {
        var box = svg.getBoundingClientRect();
        if (box.width > 10 && box.height > 10) {
            W = Math.round(box.width);
            H = Math.round(box.height);
        }
        svg.setAttribute("viewBox", "0 0 " + W + " " + H);
        svg.style.overflow = "visible";
    }

    // Typography: fixed sizes for the legacy 800x320 participant chart,
    // proportional-to-pixels for fit mode (projector).
    var tickFont, unitFont, ansFont, youFont, aggStroke, indivStroke;
    if (fit) {
        tickFont = Math.max(20, Math.round(H * 0.045)) * fontScale;
        unitFont = tickFont;
        ansFont = Math.max(28, Math.round(H * 0.075)) * fontScale;
        youFont = Math.max(22, Math.round(H * 0.055)) * fontScale;
        aggStroke = Math.max(3, H * 0.008);
        indivStroke = Math.max(1.5, H * 0.0035);
    } else {
        tickFont = 13 * fontScale;
        unitFont = 13 * fontScale;
        ansFont = 32;
        youFont = 22;
        aggStroke = 3;
        indivStroke = 1.5;
    }

    var pad = fit
        ? {top: (options.hideAnswerLabel ? Math.round(tickFont * 1.6) : ansFont) + 16,
           right: 20, bottom: tickFont * 2.4, left: 20}
        : {top: 44, right: 40, bottom: 50, left: 40};
    var plotW = W - pad.left - pad.right;
    var plotH = H - pad.top - pad.bottom;

    function bell(x, mu, sigma) {
        var z = (x - mu) / sigma;
        return Math.exp(-0.5 * z * z);
    }

    var xMin, xMax;
    if (isFinite(options.xMin) && isFinite(options.xMax) && options.xMax > options.xMin) {
        // Explicit (already-padded) range override for frame-by-frame drawing.
        xMin = options.xMin;
        xMax = options.xMax;
    } else {
        var robust = computeRobustRange(estimates, answer, log);
        xMin = robust.xMin;
        xMax = robust.xMax;
    }

    var N = fit ? 400 : 200;
    var xs = [];
    var dx = (xMax - xMin) / (N - 1);
    for (var i = 0; i < N; i++) xs.push(xMin + i * dx);

    var minDisplaySigma = (xMax - xMin) / 40;
    var indivCurves = [];
    var mixture = new Array(N).fill(0);
    var indivPeak = 0;
    for (var e = 0; e < bells.length; e++) {
        var dSigma = Math.max(bells[e].sigma, minDisplaySigma);
        var curve = [];
        for (var i = 0; i < N; i++) {
            // True pdf shape (the common 1/sqrt(2*pi) factor cancels in the
            // global rescale below): narrow guesses are genuinely taller.
            var y = bell(xs[i], bells[e].mu, dSigma) / dSigma;
            curve.push(y);
            mixture[i] += y;
            if (y > indivPeak) indivPeak = y;
        }
        indivCurves.push(curve);
    }
    for (var i = 0; i < N; i++) mixture[i] /= bells.length;

    // One common scale, anchored so the aggregate peaks at 92% of the plot
    // height. Individual curves share that scale (true relative heights);
    // if the tallest one would overshoot the plot, all individuals are
    // shrunk together just enough to fit.
    var mixPeak = 0;
    for (var i = 0; i < N; i++) if (mixture[i] > mixPeak) mixPeak = mixture[i];
    if (mixPeak <= 0) mixPeak = 1;
    var mixScale = 0.92 / mixPeak;
    var indivScale = mixScale;
    if (indivPeak * mixScale > 0.98) indivScale = 0.98 / indivPeak;

    function sx(x) { return pad.left + (x - xMin) / (xMax - xMin) * plotW; }
    function sy(y) { return pad.top + plotH - Math.min(1, y) * plotH; }

    function buildPath(ys, scale) {
        var d = "M" + sx(xs[0]) + "," + sy(ys[0] * scale);
        for (var i = 1; i < N; i++) d += "L" + sx(xs[i]) + "," + sy(ys[i] * scale);
        return d;
    }

    function buildFilledPath(ys, scale) {
        var d = buildPath(ys, scale);
        d += "L" + sx(xs[N - 1]) + "," + sy(0) + "L" + sx(xs[0]) + "," + sy(0) + "Z";
        return d;
    }

    var ns = "http://www.w3.org/2000/svg";
    svg.innerHTML = "";
    svg.setAttribute("shape-rendering", "geometricPrecision");

    // White halo behind text so labels stay readable on top of curves.
    function halo(el) {
        el.setAttribute("stroke", "#ffffff");
        el.setAttribute("stroke-width", Math.max(4, tickFont * 0.28));
        el.setAttribute("paint-order", "stroke");
        el.setAttribute("stroke-linejoin", "round");
        return el;
    }

    // With many players, fade the individual curves so they read as texture
    // rather than a solid mat; the aggregate carries the signal.
    var nCurves = indivCurves.length;
    var indivOpacity = nCurves <= 25 ? 0.30 : Math.max(0.05, 7.5 / nCurves);

    for (var e = 0; e < indivCurves.length; e++) {
        var path = document.createElementNS(ns, "path");
        path.setAttribute("d", buildPath(indivCurves[e], indivScale));
        path.setAttribute("fill", "none");
        path.setAttribute("stroke", "rgba(99, 102, 241, " + indivOpacity.toFixed(3) + ")");
        path.setAttribute("stroke-width", indivStroke);
        svg.appendChild(path);
    }

    var fill = document.createElementNS(ns, "path");
    fill.setAttribute("d", buildFilledPath(mixture, mixScale));
    fill.setAttribute("fill", "rgba(99, 102, 241, 0.12)");
    fill.setAttribute("stroke", "none");
    svg.appendChild(fill);

    var line = document.createElementNS(ns, "path");
    line.setAttribute("d", buildPath(mixture, mixScale));
    line.setAttribute("fill", "none");
    line.setAttribute("stroke", "#4f46e5");
    line.setAttribute("stroke-width", aggStroke);
    svg.appendChild(line);

    if (own) {
        var ownSigma = Math.max(own.sigma, minDisplaySigma);
        var ownYs = [];
        for (var i = 0; i < N; i++) ownYs.push(bell(xs[i], own.mu, ownSigma) / ownSigma);
        var ownPath = document.createElementNS(ns, "path");
        ownPath.setAttribute("d", buildPath(ownYs, indivScale));
        ownPath.setAttribute("fill", "none");
        ownPath.setAttribute("stroke", "#7c3aed");
        ownPath.setAttribute("stroke-width", aggStroke);
        ownPath.setAttribute("stroke-dasharray", "6,4");
        svg.appendChild(ownPath);

        var ownPeakY = 0;
        for (var i = 0; i < N; i++) if (ownYs[i] > ownPeakY) ownPeakY = ownYs[i];
        var ownX = sx(own.mu);
        if (ownX >= pad.left && ownX <= W - pad.right) {
            var ownLabel = document.createElementNS(ns, "text");
            // Close to the answer line, step aside from it and stay below its
            // label; near an edge, stay inside the drawing.
            var ansX = ansAt !== null && drawAnswer ? sx(ansAt) : null;
            var ownHalfW = youFont * 0.95;
            var ownLx = ownX;
            var ownTop = tickFont;
            if (ansX !== null) {
                ownTop = pad.top + youFont;
                if (Math.abs(ownX - ansX) < ownHalfW + 8) {
                    ownLx = ownX < ansX ? ansX - ownHalfW - 8 : ansX + ownHalfW + 8;
                }
            }
            ownLx = Math.max(ownHalfW, Math.min(W - ownHalfW, ownLx));
            ownLabel.setAttribute("x", ownLx);
            ownLabel.setAttribute("y", Math.max(ownTop, sy(Math.min(1, ownPeakY * indivScale)) - 8));
            ownLabel.setAttribute("text-anchor", "middle");
            ownLabel.setAttribute("fill", "#7c3aed");
            ownLabel.setAttribute("font-size", youFont);
            ownLabel.setAttribute("font-weight", "600");
            ownLabel.setAttribute("font-family", "'Space Grotesk', sans-serif");
            ownLabel.textContent = "you";
            svg.appendChild(halo(ownLabel));
        }
    }

    var axis = document.createElementNS(ns, "line");
    axis.setAttribute("x1", pad.left);
    axis.setAttribute("y1", sy(0));
    axis.setAttribute("x2", W - pad.right);
    axis.setAttribute("y2", sy(0));
    axis.setAttribute("stroke", "#cbd5e1");
    axis.setAttribute("stroke-width", fit ? 2 : 1);
    svg.appendChild(axis);

    function labelW(text) { return text.length * tickFont * 0.62; }

    var ticks, minorTicks = [];
    if (log) {
        // Ticks are not evenly spaced here, so test each neighbouring pair.
        var logAxis = logTicks(xMin, xMax, function (candidates) {
            for (var i = 1; i < candidates.length; i++) {
                var room = sx(candidates[i].at) - sx(candidates[i - 1].at);
                var need = (labelW(candidates[i].label) + labelW(candidates[i - 1].label)) / 2;
                if (room < need + tickFont) return false;
            }
            return true;
        });
        ticks = logAxis.labelled;
        minorTicks = logAxis.minor;
    } else {
        // As many ticks as comfortably fit: estimate label width with a coarse
        // step first, then refine. Clamped to [3, 7].
        var step = niceTickStep(xMax - xMin, 5);
        var axisMaxAbs = Math.max(Math.abs(xMin), Math.abs(xMax));
        var sampleLabel = formatTick(Math.abs(xMin) > Math.abs(xMax) ? xMin : xMax, step, axisMaxAbs);
        var approxLabelW = (sampleLabel.length + 1) * tickFont * 0.62;
        var maxTicks = Math.max(3, Math.min(7, Math.floor(plotW / (approxLabelW * 1.7))));
        ticks = linearTicks(xMin, xMax, maxTicks);
    }

    function drawTickMark(tx, length) {
        var tick = document.createElementNS(ns, "line");
        tick.setAttribute("x1", tx);
        tick.setAttribute("y1", sy(0));
        tick.setAttribute("x2", tx);
        tick.setAttribute("y2", sy(0) + length);
        tick.setAttribute("stroke", "#94a3b8");
        tick.setAttribute("stroke-width", fit ? 2 : 1);
        svg.appendChild(tick);
    }
    for (var t = 0; t < minorTicks.length; t++) drawTickMark(sx(minorTicks[t]), fit ? 5 : 4);

    for (var t = 0; t < ticks.length; t++) {
        var tx = sx(ticks[t].at);
        drawTickMark(tx, fit ? (log ? 11 : 8) : (log ? 8 : 6));

        var label = document.createElementNS(ns, "text");
        label.setAttribute("data-role", "tick");
        label.setAttribute("x", tx);
        label.setAttribute("y", sy(0) + (fit ? tickFont * 1.5 : 24));
        label.setAttribute("text-anchor", "middle");
        label.setAttribute("fill", "#475569");
        label.setAttribute("font-size", tickFont);
        label.setAttribute("font-family", "'JetBrains Mono', monospace");
        var labelText = ticks[t].label;
        if (fit && unit && t === ticks.length - 1) {
            // Append the unit to the last tick ("15k countries") when the
            // merged label still fits inside the drawing, with the number (not
            // the whole label) centred on its tick; otherwise keep the
            // tick plain and give the unit its own right-aligned label above
            // the axis end so nothing is clipped at the window edge.
            var merged = labelText + "\u2009" + unit;
            var numberLeft = tx - labelText.length * tickFont * 0.3;
            if (numberLeft + labelW(merged) <= W - 4) {
                label.setAttribute("x", numberLeft);
                label.setAttribute("text-anchor", "start");
                labelText = merged;
            } else {
                var unitLabel = document.createElementNS(ns, "text");
                unitLabel.setAttribute("x", W - pad.right);
                unitLabel.setAttribute("y", sy(0) - tickFont * 0.5);
                unitLabel.setAttribute("text-anchor", "end");
                unitLabel.setAttribute("fill", "#64748b");
                unitLabel.setAttribute("font-size", tickFont);
                unitLabel.setAttribute("font-family", "'Space Grotesk', sans-serif");
                unitLabel.textContent = unit;
                svg.appendChild(halo(unitLabel));
            }
        }
        label.textContent = labelText;
        svg.appendChild(halo(label));
    }

    if (unit && !fit) {
        var unitLabel = document.createElementNS(ns, "text");
        unitLabel.setAttribute("x", W - pad.right);
        unitLabel.setAttribute("y", sy(0) - (fit ? 10 : 8));
        unitLabel.setAttribute("text-anchor", "end");
        unitLabel.setAttribute("fill", "#64748b");
        unitLabel.setAttribute("font-size", unitFont);
        unitLabel.setAttribute("font-family", "'Space Grotesk', sans-serif");
        unitLabel.textContent = unit;
        svg.appendChild(halo(unitLabel));
    }

    if (ansAt !== null && drawAnswer) {
        var ax = sx(ansAt);

        if (ax < pad.left - 2 || ax > W - pad.right + 2) {
            // The answer is outside the current view (reveal zoom-out still
            // holding on the crowd): point at it with an edge chevron instead
            // of drawing the line off-canvas (the svg overflow is visible).
            if (fit) {
                var dir = ax > W - pad.right ? 1 : -1;
                var chH = Math.max(14, tickFont * 1.1);
                var chW = chH * 0.62;
                var tipX = dir > 0 ? W - pad.right - 6 : pad.left + 6;
                var cy = pad.top + plotH * 0.45;
                for (var ch = 0; ch < 2; ch++) {
                    var bx = tipX - dir * ch * chW * 0.9;
                    var chev = document.createElementNS(ns, "polyline");
                    chev.setAttribute("points",
                        (bx - dir * chW) + "," + (cy - chH) + " " +
                        bx + "," + cy + " " +
                        (bx - dir * chW) + "," + (cy + chH));
                    chev.setAttribute("fill", "none");
                    chev.setAttribute("stroke", "#059669");
                    chev.setAttribute("stroke-width", Math.max(3, tickFont * 0.22));
                    chev.setAttribute("stroke-linecap", "round");
                    chev.setAttribute("stroke-linejoin", "round");
                    chev.setAttribute("opacity", ch === 0 ? "0.9" : "0.45");
                    svg.appendChild(chev);
                }
            }
            return;
        }

        var ansLine = document.createElementNS(ns, "line");
        ansLine.setAttribute("data-role", "answer");
        ansLine.setAttribute("x1", ax);
        ansLine.setAttribute("y1", pad.top);
        ansLine.setAttribute("x2", ax);
        ansLine.setAttribute("y2", sy(0));
        ansLine.setAttribute("stroke", "#059669");
        ansLine.setAttribute("stroke-width", fit ? 4 : 2.5);
        ansLine.setAttribute("stroke-dasharray", "8,4");
        svg.appendChild(ansLine);

        // Projector reveal shows the exact answer as a headline, so the
        // in-chart label becomes a compact tag that just marks the line.
        var compact = !!options.hideAnswerLabel;
        var tagFont = compact ? Math.round(tickFont * 1.15) : ansFont;
        var ansText = compact
            ? formatAnswer(answer)
            : formatAnswer(answer) + (unit ? " " + unit : "");
        // Clamp the label horizontally so it never runs off either edge of
        // the drawing (the answer line itself can sit right at the edge).
        var halfW = ansText.length * tagFont * 0.31;
        var lx = Math.max(halfW + 4, Math.min(W - halfW - 4, ax));

        var ansLabel = document.createElementNS(ns, "text");
        ansLabel.setAttribute("x", lx);
        ansLabel.setAttribute("y", pad.top - 8);
        ansLabel.setAttribute("text-anchor", "middle");
        ansLabel.setAttribute("fill", "#059669");
        ansLabel.setAttribute("font-size", tagFont);
        ansLabel.setAttribute("font-weight", "600");
        ansLabel.setAttribute("font-family", "'JetBrains Mono', monospace");
        ansLabel.textContent = ansText;
        svg.appendChild(halo(ansLabel));
    }
}

// Node/CommonJS export for unit testing (no-op in the browser).
if (typeof module !== "undefined" && module.exports) {
    module.exports = {
        renderDistChart: renderDistChart,
        computeRobustRange: computeRobustRange,
        isLogChart: isLogChart,
        toAxis: toAxis,
        linearTicks: linearTicks,
        logTicks: logTicks,
        niceTickStep: niceTickStep,
        decimalsFor: decimalsFor,
        formatTick: formatTick,
        formatDecade: formatDecade,
        formatAnswer: formatAnswer,
    };
}

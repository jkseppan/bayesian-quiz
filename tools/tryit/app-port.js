// The few pieces of the Python app that the try-out page has to do itself,
// because there is no server behind it: reading the two form fields, refusing
// a bad answer, and writing an estimate and its points the way the templates do.
//
// Ported from src/bayesian_quiz/app.py (_parse_number, _fmt_input, _fmt_compact,
// _fmt_estimate), src/bayesian_quiz/state.py (_validate_estimate, sigma_what_if)
// and the practice panel in templates/fragments/participant.html.
// build.py runs every function here under node against the real app and
// refuses to build when they disagree.
(function (root) {
    'use strict';

    var crps = typeof module !== 'undefined' && module.exports
        ? require('./crps.js')
        : root.TryItCrps;

    var MAX_FACTOR = 1e6;
    var NNBSP = '\u202f';   // the thousands separator _fmt_compact uses

    // ---------------------------------------------------------- reading input

    // Python's \s for str, spelled out (JavaScript's \s differs at the edges).
    var PY_SPACE = /[\t\n\v\f\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/g;
    var PLAIN_NUMBER = /^[+-]?([0-9]+([.,][0-9]*)?|[.,][0-9]+)([eE][+-]?[0-9]+)?$/;

    // _parse_number: a finite number, or null where the app answers
    // "<name> must be a number".
    function parseNumber(text) {
        var compact = String(text).replace(PY_SPACE, '').replace(/\u2212/g, '-');
        if (!PLAIN_NUMBER.test(compact)) return null;
        var value = Number(compact.replace(/,/g, '.'));
        return isFinite(value) ? value : null;
    }

    // _validate_estimate, for numbers that parsed: the name of the refusal, or
    // null when the estimate can be scored. build.py captures the app's wording
    // for each name.
    function validateEstimate(dist, mu, sigma) {
        if (dist === 'lognormal') {
            if (mu <= 0) return 'log_guess_not_positive';
            if (sigma <= 1) return 'log_factor_too_small';
            if (sigma > MAX_FACTOR) return 'log_factor_too_big';
            if (mu / sigma === 0) return 'log_guess_underflow';
            if (!isFinite(mu * sigma)) return 'log_guess_overflow';
            return null;
        }
        if (sigma <= 0) return 'normal_width_not_positive';
        return null;
    }

    // The first thing POST /api/estimate does: read the two strings.
    // {refusal: name} or {mu, sigma}.
    function parseBoth(dist, muText, sigmaText) {
        var mu = parseNumber(muText);
        if (mu === null) return {refusal: dist === 'lognormal' ? 'log_guess_not_number' : 'normal_guess_not_number'};
        var sigma = parseNumber(sigmaText);
        if (sigma === null) return {refusal: dist === 'lognormal' ? 'log_factor_not_number' : 'normal_width_not_number'};
        return {mu: mu, sigma: sigma};
    }

    // What the endpoint makes of the two strings while a question is open:
    // {refusal: name} or {mu, sigma}. (The app checks the phase and the clock
    // between reading and validating; the page's stand-in server does too.)
    function judge(dist, muText, sigmaText) {
        var read = parseBoth(dist, muText, sigmaText);
        if (read.refusal) return read;
        var refusal = validateEstimate(dist, read.mu, read.sigma);
        return refusal ? {refusal: refusal} : read;
    }

    // ------------------------------------------------- Python-style rounding

    // Python rounds an exact tie to the even digit; toFixed and toExponential
    // round it away from zero. A tie shows as "5000..." in the digits that
    // follow the kept ones (40 more are exact for any double).
    function isTie(longDigits, kept) {
        return /^50*$/.test(longDigits.slice(kept));
    }

    function stepDown(digits) {
        // Only called on an odd last digit, so there is nothing to borrow.
        return digits.slice(0, -1) + String(Number(digits.slice(-1)) - 1);
    }

    // abs(x) as text with d decimals, like format(abs(x), ".df"). For abs(x) < 1e21.
    function fixedDigits(ax, d) {
        var s = ax.toFixed(d);
        var long = ax.toFixed(d + 40);   // the same number with 40 more decimals
        if (/^50*$/.test(long.slice(-40)) && Number(s.slice(-1)) % 2 === 1) s = stepDown(s);
        return s;
    }

    // abs(x) rounded to p significant digits: {digits: "ddd", exp: power of ten
    // of the first digit}.
    function sigDigits(ax, p) {
        var parts = ax.toExponential(p - 1).split('e');
        var digits = parts[0].replace('.', '');
        var exp = parseInt(parts[1], 10);
        var long = ax.toExponential(Math.min(100, p - 1 + 40)).split('e');
        var longDigits = long[0].replace('.', '');
        if (parseInt(long[1], 10) === exp && isTie(longDigits, p) && Number(digits.slice(-1)) % 2 === 1) {
            digits = stepDown(digits);
        }
        return {digits: digits, exp: exp};
    }

    // format(x, ".pg")
    function pyG(x, p) {
        if (x === 0) return (1 / x < 0 ? '-0' : '0');
        var sign = x < 0 ? '-' : '';
        var r = sigDigits(Math.abs(x), p);
        var digits = r.digits.replace(/0+$/, '') || '0';
        if (r.exp < -4 || r.exp >= p) {
            var mantissa = digits.charAt(0) + (digits.length > 1 ? '.' + digits.slice(1) : '');
            var e = Math.abs(r.exp);
            return sign + mantissa + 'e' + (r.exp < 0 ? '-' : '+') + (e < 10 ? '0' + e : String(e));
        }
        if (r.exp < 0) return sign + '0.' + '0'.repeat(-r.exp - 1) + digits;
        if (digits.length <= r.exp + 1) return sign + digits + '0'.repeat(r.exp + 1 - digits.length);
        return sign + digits.slice(0, r.exp + 1) + '.' + digits.slice(r.exp + 1);
    }

    // float(format(x, ".3g"))
    function round3(x) {
        return Number(pyG(x, 3));
    }

    // ----------------------------------------------------------- writing out

    // _fmt_input: a number as a player would type it.
    function fmtInput(x) {
        if (x === 0) return '0';
        var s = String(x);
        var m = /^(-?)(\d)(?:\.(\d+))?e([+-]\d+)$/.exec(s);
        if (!m) return s;
        var digits = m[2] + (m[3] || '');
        var exp = parseInt(m[4], 10);
        if (exp < 0) return m[1] + '0.' + '0'.repeat(-exp - 1) + digits;
        return m[1] + digits + '0'.repeat(Math.max(0, exp - (digits.length - 1)));
    }

    // _fmt_compact
    function fmtCompact(value) {
        if (value === 0) return '0.0';
        var a = Math.abs(value);
        if (a >= 99995) {
            var tiers = [[1e12, 'T'], [1e9, 'B'], [1e6, 'M'], [1e3, 'k']];
            for (var i = 0; i < tiers.length; i++) {
                var rounded = round3(value / tiers[i][0]);
                if (Math.abs(rounded) >= 1 && Math.abs(rounded) < 1000) return pyG(rounded, 6) + tiers[i][1];
            }
            return pyG(round3(value / 1e12), 6) + 'T';   // 1000T and up
        }
        if (a >= 1) {
            var text = fixedDigits(a, 1);
            var parts = text.split('.');
            return (value < 0 ? '-' : '') + parts[0].replace(/\B(?=(\d{3})+$)/g, NNBSP) + '.' + parts[1];
        }
        return pyG(round3(value), 6);
    }

    function dropPointZero(text) {
        return text.slice(-2) === '.0' ? text.slice(0, -2) : text;
    }

    // _fmt_estimate: "35 ± 5" or "5 000 ×÷ 3"
    function fmtEstimate(est) {
        var mu = dropPointZero(fmtCompact(est.mu));
        if (est.dist !== 'lognormal') return mu + ' \u00b1 ' + dropPointZero(fmtCompact(est.sigma));
        var factor;
        if (est.sigma >= 1000) factor = dropPointZero(fmtCompact(est.sigma));
        else if (est.sigma >= 1.01) factor = pyG(est.sigma, 3);
        else factor = pyG(est.sigma, 6);
        return mu + ' \u00d7\u00f7 ' + factor;
    }

    // "%.1f" % points, then " pts"
    function fmtPoints(points) {
        if (!isFinite(points)) return (points !== points ? 'nan' : points > 0 ? 'inf' : '-inf') + ' pts';
        return (points < 0 || 1 / points < 0 ? '-' : '') + fixedDigits(Math.abs(points), 1) + ' pts';
    }

    // ------------------------------------------------------------- scoring

    // Points for an estimate, or null when it cannot be scored.
    function points(dist, mu, sigma, answer, scale) {
        var c = crps.crpsEstimate(dist, mu, sigma, answer);
        return c === null ? null : crps.crpsToPoints(c, scale);
    }

    // sigma_what_if plus the panel's own arithmetic: the estimate re-scored at
    // half, the same and twice the width, which row is ringed as best, and
    // which of the panel's four sentences applies. null when there is no panel.
    function whatIf(est, answer, scale) {
        var widths = [['Half as wide', 0.5], ['Your answer', 1], ['Twice as wide', 2]];
        var rows = [];
        for (var i = 0; i < widths.length; i++) {
            var sigma = est.dist === 'lognormal' ? Math.pow(est.sigma, widths[i][1]) : est.sigma * widths[i][1];
            var p = points(est.dist, est.mu, sigma, answer, scale);
            if (p === null) return null;
            rows.push({label: widths[i][0], sigma: sigma, points: p});
        }
        var top = Math.max(rows[0].points, rows[1].points, rows[2].points);
        var best = rows[1].points > top - 0.05 ? 1 : (rows[0].points === top ? 0 : 2);
        var verdict = top < 0.05 ? 'far' : best === 0 ? 'narrower' : best === 1 ? 'same' : 'wider';
        return {rows: rows, best: best, verdict: verdict};
    }

    var api = {
        MAX_FACTOR: MAX_FACTOR,
        parseNumber: parseNumber,
        validateEstimate: validateEstimate,
        parseBoth: parseBoth,
        judge: judge,
        pyG: pyG,
        fmtInput: fmtInput,
        fmtCompact: fmtCompact,
        fmtEstimate: fmtEstimate,
        fmtPoints: fmtPoints,
        points: points,
        whatIf: whatIf
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    else root.TryItPort = api;
})(typeof window !== 'undefined' ? window : this);

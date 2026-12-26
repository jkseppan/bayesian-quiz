// The participant's answer screen: lenient number parsing, the narrower / wider
// steppers, factor chips, sign toggle, the live preview curve, the
// "68% chance between X and Y" line, live validation, the countdown and the
// auto-submit at expiry.
//
// The fragment that holds the form is swapped in by HTMX and its inline script
// calls AnswerInput.init() on every swap, so init() must be safe to call many
// times: it tears down the previous instance (one timer) first, and every other
// listener sits on elements that the swap replaces. Nothing here keeps state
// that a reload would lose: what is drawn is a pure function of the two field
// values, the question's distribution and its unit.
(function (global) {
    'use strict';

    var THIN = '\u2009';
    var MINUS = '\u2212';
    var FACTOR_MAX = 1e6;
    var FACTOR_LADDER = [
        1.01, 1.02, 1.05, 1.1, 1.2, 1.5, 2, 3, 5, 10, 20, 50, 100, 200, 500,
        1000, 2000, 5000, 1e4, 2e4, 5e4, 1e5, 2e5, 5e5, 1e6
    ];
    var SIGMA_MIN = 1e-9;
    var SIGMA_MAX = 1e15;
    var DEFAULT_SIGMA = 1;   // submitted at expiry when the uncertainty is missing
    var DEFAULT_FACTOR = 2;
    var HOLD_MS = 700;       // how long an error waits while its value may still be growing
    var SVG_NS = 'http://www.w3.org/2000/svg';
    var NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i;
    var PARTIAL = /^[+-]?\.?$|^[+-]?(\d+\.?\d*|\.\d+)e[+-]?$/i;

    // ---------------------------------------------------------------- numbers

    // Parse what a player typed, as leniently as the server does: decimal comma
    // or point, any spaces (thousands separators), Unicode minus.
    // Returns {kind: 'empty' | 'partial' | 'bad' | 'ok', value}; 'partial' is
    // text that is on its way to being a number ("-", "1e").
    function parseNumber(text) {
        var s = String(text == null ? '' : text).replace(/\s/g, '').replace(/\u2212/g, '-').replace(/,/g, '.');
        if (s === '') return {kind: 'empty', value: NaN};
        if (NUMBER.test(s)) {
            var value = Number(s);
            if (isFinite(value)) return {kind: 'ok', value: value};
            return {kind: 'bad', value: NaN, tooBig: true};
        }
        if (PARTIAL.test(s)) return {kind: 'partial', value: NaN};
        return {kind: 'bad', value: NaN};
    }

    // A number as text for an input field: shortest exact form, no exponent.
    function formatInput(x) {
        var s = String(x);
        var m = /^(-?)(\d)(?:\.(\d+))?e([+-]\d+)$/.exec(s);
        if (!m) return s;
        var digits = m[2] + (m[3] || '');
        var exp = parseInt(m[4], 10);
        if (exp < 0) return m[1] + '0.' + '0'.repeat(-exp - 1) + digits;
        return m[1] + digits + '0'.repeat(Math.max(0, exp - (digits.length - 1)));
    }

    function pow10(e) { return Number('1e' + e); }

    // The 1-2-5 values around x, ascending.
    function ladderAround(x) {
        var e = Math.floor(Math.log10(x));
        var out = [];
        for (var k = e - 1; k <= e + 1; k++) {
            out.push(Number('1e' + k), Number('2e' + k), Number('5e' + k));
        }
        return out;
    }

    // One step along the 1-2-5 ladder from any positive value: dir +1 gives the
    // next ladder value above it, -1 the next one below.
    function ladderStep(value, dir) {
        var rungs = ladderAround(value);
        var next = value;
        var i;
        if (dir > 0) {
            for (i = 0; i < rungs.length; i++) {
                if (rungs[i] > value * (1 + 1e-9)) { next = rungs[i]; break; }
            }
        } else {
            for (i = rungs.length - 1; i >= 0; i--) {
                if (rungs[i] < value * (1 - 1e-9)) { next = rungs[i]; break; }
            }
        }
        if (next < SIGMA_MIN || next > SIGMA_MAX) return value;
        return next;
    }

    // The ladder value closest (in ratio) to x.
    function ladderNear(x) {
        var rungs = ladderAround(x);
        var best = rungs[0];
        for (var i = 1; i < rungs.length; i++) {
            if (Math.abs(Math.log(rungs[i] / x)) < Math.abs(Math.log(best / x))) best = rungs[i];
        }
        return best;
    }

    function factorStep(value, dir) {
        var i;
        if (dir > 0) {
            for (i = 0; i < FACTOR_LADDER.length; i++) {
                if (FACTOR_LADDER[i] > value * (1 + 1e-9)) return FACTOR_LADDER[i];
            }
            return Math.min(value, FACTOR_MAX);
        }
        for (i = FACTOR_LADDER.length - 1; i >= 0; i--) {
            if (FACTOR_LADDER[i] < value * (1 - 1e-9)) return FACTOR_LADDER[i];
        }
        return value;
    }

    // Where the first tap on a stepper starts when the uncertainty is empty.
    function startSigma(mu) {
        if (!isFinite(mu) || mu === 0) return 1;
        var start = ladderNear(Math.abs(mu) / 10);
        return Math.min(Math.max(start, SIGMA_MIN), SIGMA_MAX);
    }

    // ------------------------------------------------------------- formatting

    function group(digits) {
        // Thin-space thousands separators from 10 000 up (so 1991 stays a year).
        if (digits.length < 5) return digits;
        return digits.replace(/\B(?=(\d{3})+$)/g, THIN);
    }

    // x rounded to a multiple of 10^e, as plain digits.
    function fixedAt(x, e) {
        var a = Math.abs(x);
        var text;
        if (e >= 0) {
            var p = pow10(e);
            text = formatInput(Math.round(a / p) * p);
            if (text.indexOf('.') >= 0) text = text.split('.')[0];
            return {int: text, frac: ''};
        }
        text = a.toFixed(Math.min(-e, 20));
        var parts = text.split('.');
        return {int: parts[0], frac: (parts[1] || '').replace(/0+$/, '')};
    }

    var SUPERSCRIPTS = '\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079';

    // A positive number as a power of ten, with `digits` decimals at most:
    // "4.55\u00d710\u207b\u00b3\u00b9", or plain "10\u207b\u00b3\u00b9" when the leading factor is 1.
    function powerText(a, digits) {
        var m = a.toExponential(Math.min(Math.max(digits, 2), 15)).split('e');
        var power = '10' + String(parseInt(m[1], 10)).replace(/./g, function (c) {
            return c === '-' ? '\u207b' : SUPERSCRIPTS.charAt(Number(c));
        });
        return parseFloat(m[0]) === 1 ? power : parseFloat(m[0]) + '\u00d7' + power;
    }

    var WORDS = [[1e12, ' trillion', 'T'], [1e9, ' billion', 'B'], [1e6, ' million', 'M']];

    // A number for people. `e` is the power of ten of the last digit worth
    // showing. From a million up the number is given in words ("2.67 billion";
    // compact: "2.67B"); below that as digits with thin-space thousands. The very
    // large and the very small are powers of ten, as on the charts' axes.
    function humanAt(x, e, compact) {
        if (!isFinite(x)) return '';
        var a = Math.abs(x);
        if (a > 0 && a < 1e-4) {
            return (x < 0 ? MINUS : '') + powerText(a, Math.floor(Math.log10(a)) - e);
        }
        if (e >= 0) a = Math.round(a / pow10(e)) * pow10(e);
        var sign = x < 0 && a >= pow10(e) / 2 ? MINUS : '';
        if (a >= 1e15) return sign + powerText(a, 2);
        if (a >= 999999.5) {
            for (var i = 0; i < WORDS.length; i++) {
                var div = WORDS[i][0];
                var places = Math.log10(div) - e;      // decimals needed in this unit
                if (a / div < 0.9999995 && i < WORDS.length - 1) continue;
                if (places > 3) continue;              // too fine for this word: try a smaller one
                var f = fixedAt(a / div, -Math.max(0, places));
                if (f.int === '1000' && !f.frac && i > 0) { f = {int: '1', frac: ''}; i -= 1; }
                return sign + f.int + (f.frac ? '.' + f.frac : '') + (compact ? WORDS[i][2] : WORDS[i][1]);
            }
        }
        var d = fixedAt(a, e);   // digits spell it out when words would be too coarse
        if (d.int === '0' && !d.frac) return '0';
        return sign + group(d.int) + (d.frac ? '.' + d.frac : '');
    }

    // The power of ten of the last digit worth showing for x, when the numbers
    // shown together differ by about `spread`: two digits of the spread, and
    // never fewer than three significant digits of x itself.
    function resolution(x, spread) {
        var own = x === 0 ? Infinity : Math.floor(Math.log10(Math.abs(x))) - 2;
        var bySpread = spread > 0 ? Math.floor(Math.log10(spread)) - 1 : Infinity;
        var e = Math.min(own, bySpread);
        return isFinite(e) ? e : 0;
    }

    // The power of ten of the last digit of x as typed, when x is short (six
    // significant digits or fewer); otherwise Infinity.
    function typedResolution(x) {
        if (x === 0 || !isFinite(x)) return Infinity;
        var m = /^(\d)(?:\.(\d+))?e([+-]\d+)$/.exec(Math.abs(x).toExponential());
        if (!m) return Infinity;
        var decimals = (m[2] || '').length;
        return decimals + 1 <= 6 ? parseInt(m[3], 10) - decimals : Infinity;
    }

    // The three numbers under the curve and in the 68% line, formatted together
    // so they can be told apart. The guess reads as it was typed when it is
    // short (1991 stays 1991). Returns {lo, mid, hi} strings.
    function humanRange(lo, mid, hi, compact) {
        var spread = Math.min(mid - lo, hi - mid);
        return {
            lo: humanAt(lo, resolution(lo, spread), compact),
            mid: humanAt(mid, Math.min(resolution(mid, spread), typedResolution(mid)), compact),
            hi: humanAt(hi, resolution(hi, spread), compact)
        };
    }

    // -------------------------------------------------------------- the model

    // What the two fields mean right now. `focused` is the field being typed in
    // ('mu', 'sigma' or null). An error is `soft` when its value may still be
    // growing into a valid one in that field ("0" on the way to "0.5", "1" on
    // the way to "1.5"): the page then waits a moment before showing it.
    // Returns {state: 'empty' | 'ready' | 'invalid', error, soft, field, hint, mu, sigma, lo, hi}.
    function assess(dist, muText, sigmaText, focused) {
        var log = dist === 'lognormal';
        var pm = parseNumber(muText);
        var ps = parseNumber(sigmaText);
        var out = {
            state: 'empty', error: '', soft: false, field: null, hint: '',
            mu: NaN, sigma: NaN, lo: NaN, hi: NaN
        };
        var muOk = false;
        var sigmaOk = false;

        if (pm.kind === 'bad') {
            out.error = pm.tooBig ? 'That number is too big' : 'Best guess must be a number';
            out.field = 'mu';
        } else if (pm.kind === 'ok') {
            if (log && pm.value <= 0) {
                out.error = 'Best guess must be above zero';
                out.field = 'mu';
                out.soft = focused === 'mu' && pm.value === 0;
            } else {
                muOk = true;
                out.mu = pm.value;
            }
        }

        if (!out.error) {
            if (ps.kind === 'bad') {
                out.error = ps.tooBig ? 'That number is too big'
                    : (log ? 'Factor must be a number' : 'Give or take must be a number');
                out.field = 'sigma';
            } else if (ps.kind === 'ok') {
                if (log && ps.value > FACTOR_MAX) {
                    out.error = 'Factor can be at most 1' + THIN + '000' + THIN + '000';
                    out.field = 'sigma';
                } else if (log && ps.value <= 1) {
                    out.error = 'Factor must be more than 1';
                    out.field = 'sigma';
                    out.soft = focused === 'sigma' && (ps.value === 1 || ps.value === 0);
                } else if (ps.value <= 0) {
                    out.error = 'Give or take must be above zero';
                    out.field = 'sigma';
                    out.soft = focused === 'sigma' && ps.value === 0;
                } else {
                    sigmaOk = true;
                    out.sigma = ps.value;
                }
            }
        }

        if (!out.error && muOk && sigmaOk) {
            out.lo = log ? out.mu / out.sigma : out.mu - out.sigma;
            out.hi = log ? out.mu * out.sigma : out.mu + out.sigma;
            if (log && out.lo === 0) {   // too small to halve: the server refuses it too
                out.error = 'That number is too small';
                out.field = 'mu';
            } else if (isFinite(out.lo) && isFinite(out.hi)) {
                out.state = 'ready';
            } else {
                out.error = 'That number is too big';
                out.field = 'mu';
            }
        }
        if (out.error) {
            out.state = 'invalid';
        } else if (out.state !== 'ready') {
            if (!muOk) out.hint = 'Type your best guess';
            else out.hint = log
                ? 'Add how sure you are: times or divide by how much?'
                : 'Add how sure you are: give or take how much?';
        }
        return out;
    }

    // How wide the bell is drawn: the share of the half-width that one sigma
    // takes, between 1/30 (a needle) and 1/3 (the bell fills the picture). The
    // frame is half the guess either side (normal) or a factor of 100 either
    // side (log-normal) until the bell outgrows it, so "wider" looks wider.
    function bellShare(dist, mu, sigma) {
        var s = dist === 'lognormal' ? Math.log(sigma) : sigma;
        var frame = dist === 'lognormal' ? Math.log(100) : Math.abs(mu) / 2;
        var half = Math.max(3 * s, Math.min(frame, 30 * s));
        return s / half;
    }

    // ------------------------------------------------------------ the drawing

    function svgEl(name, attrs, text) {
        var el = document.createElementNS(SVG_NS, name);
        for (var key in attrs) el.setAttribute(key, attrs[key]);
        if (text != null) el.textContent = text;
        return el;
    }

    function bellPath(cx, sx, base, top, zFrom, zTo, close) {
        var steps = 48;
        var d = '';
        for (var i = 0; i <= steps; i++) {
            var z = zFrom + (zTo - zFrom) * i / steps;
            var x = cx + z * sx;
            var y = base - (base - top) * Math.exp(-z * z / 2);
            d += (i ? 'L' : 'M') + x.toFixed(1) + ' ' + y.toFixed(1);
        }
        if (close) {
            d += 'L' + (cx + zTo * sx).toFixed(1) + ' ' + base + 'L' + (cx + zFrom * sx).toFixed(1) + ' ' + base + 'Z';
        }
        return d;
    }

    function drawPreview(svg, dist, view) {
        var w = Math.max(160, Math.round(svg.clientWidth || 288));
        var h = Math.max(48, Math.round(svg.clientHeight || 60));
        var base = h - 17;
        var top = 4;
        var cx = w / 2;
        var half = w / 2 - 2;
        svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
        svg.setAttribute('data-state', view.state);
        while (svg.firstChild) svg.removeChild(svg.firstChild);

        if (view.state !== 'ready') {
            // A faint outline of where the curve will be.
            var ghost = half / 3;
            svg.appendChild(svgEl('line', {x1: cx - half, x2: cx + half, y1: base, y2: base, 'class': 'aq-axis'}));
            svg.appendChild(svgEl('path', {d: bellPath(cx, ghost, base, top + 8, -3, 3, false), 'class': 'aq-ghost'}));
            return;
        }

        var share = bellShare(dist, view.mu, view.sigma);
        var sx = share * half;
        var zEdge = Math.min(1 / share, 4.5);
        svg.appendChild(svgEl('path', {d: bellPath(cx, sx, base, top, -zEdge, zEdge, true), 'class': 'aq-tails'}));
        svg.appendChild(svgEl('path', {d: bellPath(cx, sx, base, top, -1, 1, true), 'class': 'aq-core'}));
        svg.appendChild(svgEl('line', {x1: cx - half, x2: cx + half, y1: base, y2: base, 'class': 'aq-axis'}));
        svg.appendChild(svgEl('path', {d: bellPath(cx, sx, base, top, -zEdge, zEdge, false), 'class': 'aq-line'}));
        svg.appendChild(svgEl('line', {x1: cx, x2: cx, y1: top, y2: base, 'class': 'aq-mid'}));
        [cx - sx, cx, cx + sx].forEach(function (x) {
            svg.appendChild(svgEl('line', {x1: x, x2: x, y1: base, y2: base + 4, 'class': 'aq-tick'}));
        });

        // Three labels: low, guess, high. They sit under their ticks unless the
        // bell is so narrow that they would overlap; then they stand side by side.
        var labels = humanRange(view.lo, view.mu, view.hi, true);
        var charW = 6.8;
        var gap = 10;
        var wMid = labels.mid.length * charW;
        var wLo = labels.lo.length * charW;
        var wHi = labels.hi.length * charW;
        var xLo = Math.min(cx - sx, cx - wMid / 2 - gap - wLo / 2);
        var xHi = Math.max(cx + sx, cx + wMid / 2 + gap + wHi / 2);
        xLo = Math.max(xLo, 1 + wLo / 2);
        xHi = Math.min(xHi, w - 1 - wHi / 2);
        var y = h - 2;
        svg.appendChild(svgEl('text', {x: xLo.toFixed(1), y: y, 'class': 'aq-num', 'text-anchor': 'middle', 'data-role': 'lo'}, labels.lo));
        svg.appendChild(svgEl('text', {x: cx, y: y, 'class': 'aq-num aq-num-mid', 'text-anchor': 'middle', 'data-role': 'mid'}, labels.mid));
        svg.appendChild(svgEl('text', {x: xHi.toFixed(1), y: y, 'class': 'aq-num', 'text-anchor': 'middle', 'data-role': 'hi'}, labels.hi));
    }

    // "2.67 billion" as one unbreakable piece: the digits stressed, the word plain.
    function numberNode(text) {
        var parts = text.split(' ');
        var node = document.createElement('span');
        node.className = 'aq-nowrap';
        var digits = document.createElement('b');
        digits.textContent = parts[0];
        node.appendChild(digits);
        if (parts.length > 1) node.appendChild(document.createTextNode(' ' + parts.slice(1).join(' ')));
        return node;
    }

    // ------------------------------------------------------------ one screen

    var current = null;   // the live instance; replaced on every init()
    var senders = new WeakMap();   // xhr -> the form that sent it

    function init() {
        if (current) current.destroy();
        current = null;

        var form = document.getElementById('estimate-form');
        var countdown = document.getElementById('participant-countdown');
        if (!form) return;
        var mu = document.getElementById('estimate-mu');
        var sigma = document.getElementById('estimate-sigma');
        var svg = document.getElementById('answer-preview');
        var range = document.getElementById('answer-range');
        var errorEl = document.getElementById('estimate-error');
        var btn = document.getElementById('submit-btn');
        if (!mu || !sigma || !btn) return;

        var dist = form.getAttribute('data-dist') === 'lognormal' ? 'lognormal' : 'normal';
        var log = dist === 'lognormal';
        var unit = form.getAttribute('data-unit') || '';
        var answered = form.getAttribute('data-answered') === 'true';
        var serverError = '';     // a 4xx message from the server, shown until the next edit
        var outgoing = null;      // the job a request is being built for right now
        var pending = null;       // {xhr, job}: the submit on its way to the server
        var queued = null;        // the job of a tap on Submit while another is pending
        var expired = false;
        var autoSent = false;     // the expiry auto-submit goes out once
        var destroyed = false;
        var holdTimer = null;     // an error held back while the player may still be typing
        var holdOver = false;     // ... long enough: show it
        var urgent = false;       // the last ten seconds
        var timer = null;
        var lastBlur = {el: null, at: 0};
        var listeners = [];

        // Every listener is remembered so destroy() can take it off again: a
        // second init() on the same form must not double a stepper's step.
        function on(target, type, handler) {
            target.addEventListener(type, handler);
            listeners.push([target, type, handler]);
        }

        function focusedField() {
            var active = document.activeElement;
            return active === mu ? 'mu' : active === sigma ? 'sigma' : null;
        }

        // One submit. The texts tell later whether the player has typed on since;
        // mu and sigma are what goes to the server.
        function makeJob(muValue, sigmaValue) {
            return {
                muText: mu.value, sigmaText: sigma.value,
                mu: String(muValue), sigma: String(sigmaValue)
            };
        }

        function changedSince(job) {
            return mu.value !== job.muText || sigma.value !== job.sigmaText;
        }

        function clearHold() {
            if (holdTimer !== null) { clearTimeout(holdTimer); holdTimer = null; }
            holdOver = false;
        }

        // True while a `soft` error should stay unsaid: until the player has
        // stopped typing for a moment.
        function holdBack(soft) {
            if (!soft) { clearHold(); return false; }
            if (!holdOver && holdTimer === null) {
                holdTimer = setTimeout(function () {
                    holdTimer = null;
                    holdOver = true;
                    render();
                }, HOLD_MS);
            }
            return !holdOver;
        }

        // In the last ten seconds, with fields that are not a complete answer:
        // what will happen to them when the time is up. See onExpire().
        function lastCall(view) {
            if (!urgent || view.state === 'ready') return '';
            var add = view.state === 'empty' && !isNaN(view.mu);
            if (answered || pending) {
                return (add ? 'Add how sure you are' : 'Finish your change') + ', or your saved answer stays';
            }
            if (isNaN(view.mu)) return '';
            return (add ? 'Add' : 'Correct') + ' how sure you are, or it is saved as '
                + (log ? '\u00d7\u00f7' + THIN + DEFAULT_FACTOR : '\u00b1' + THIN + DEFAULT_SIGMA);
        }

        function rangeLine(view) {
            var text = humanRange(view.lo, view.mu, view.hi, false);
            var line = document.createElement('span');
            line.appendChild(document.createTextNode('68% chance between '));
            line.appendChild(numberNode(text.lo));
            line.appendChild(document.createTextNode(' and '));
            line.appendChild(numberNode(text.hi));
            if (unit) {
                // The unit stays in one piece: it moves to the next line whole.
                var unitEl = document.createElement('span');
                unitEl.className = 'aq-range-unit';
                unitEl.textContent = unit;
                line.appendChild(document.createTextNode(' '));
                line.appendChild(unitEl);
            }
            return line;
        }

        function fitFont(input) {
            // Long numbers drop from 18 to 16 px so ten digits fit a 320 px phone.
            input.classList.remove('aq-long');
            if (input.scrollWidth > input.clientWidth) input.classList.add('aq-long');
        }

        function render() {
            var view = assess(dist, mu.value, sigma.value, focusedField());
            fitFont(mu);
            fitFont(sigma);
            if (svg) drawPreview(svg, dist, view);
            if (range) {
                var warning = lastCall(view);
                var content = document.createElement('p');
                if (view.state === 'ready') {
                    content.appendChild(rangeLine(view));
                    range.setAttribute('data-lo', String(view.lo));
                    range.setAttribute('data-hi', String(view.hi));
                } else {
                    range.removeAttribute('data-lo');
                    range.removeAttribute('data-hi');
                    if (warning || view.hint) {
                        content.appendChild(document.createElement('span')).textContent = warning || view.hint;
                    }
                }
                range.classList.toggle('aq-hint', view.state === 'empty');
                range.classList.toggle('aq-warn', !!warning);
                // A live region: touching it makes a screen reader say it again.
                if (range.innerHTML !== content.innerHTML) range.replaceChildren.apply(range, content.childNodes);
            }
            // A value that may still be on its way ("1" before "1.5") is not an
            // error yet: nothing is shown or announced until the player stops there.
            var held = holdBack(view.soft && !serverError);
            var message = held ? '' : view.error || serverError;
            if (errorEl) {
                if (errorEl.textContent !== message) errorEl.textContent = message;
                errorEl.classList.toggle('aq-soft', held);
            }
            mu.setAttribute('aria-invalid', view.field === 'mu' && !held ? 'true' : 'false');
            sigma.setAttribute('aria-invalid', view.field === 'sigma' && !held ? 'true' : 'false');
            // The guess is in and the uncertainty is still missing: point at it.
            sigma.classList.toggle('aq-next', view.state === 'empty' && !isNaN(view.mu));
            var chips = form.querySelectorAll('[data-testid="factor-chip"]');
            for (var i = 0; i < chips.length; i++) {
                var on = view.sigma === Number(chips[i].getAttribute('data-value'));
                chips[i].setAttribute('aria-pressed', on ? 'true' : 'false');
            }
            return view;
        }

        function setButton(state, label) {
            btn.setAttribute('data-state', state);
            btn.disabled = state !== 'idle';
            btn.textContent = label;
        }

        function setValue(input, text) {
            input.value = text;
            if (document.activeElement === input) {
                try { input.setSelectionRange(text.length, text.length); } catch (e) { /* not a text field */ }
            }
            input.classList.remove('aq-bump');
            void input.offsetWidth;
            input.classList.add('aq-bump');
            input.dispatchEvent(new Event('input', {bubbles: true}));
        }

        function stepSigma(dir) {
            var p = parseNumber(sigma.value);
            var next;
            if (log) {
                if (p.kind === 'ok' && p.value > FACTOR_MAX) next = FACTOR_MAX;
                else if (p.kind === 'ok' && p.value > 1) next = factorStep(p.value, dir);
                else next = DEFAULT_FACTOR;
            } else if (p.kind === 'ok' && p.value > 0) {
                next = ladderStep(p.value, dir);
            } else {
                next = startSigma(parseNumber(mu.value).value);
            }
            setValue(sigma, formatInput(next));
        }

        function toggleSign() {
            var text = mu.value.replace(/^\s+/, '');
            if (/^[-\u2212]/.test(text)) text = text.slice(1);
            else text = '-' + text.replace(/^\+/, '');
            setValue(mu, text);
        }

        // Helper buttons must not take the focus (and with it the on-screen
        // keyboard) away from the field the player is typing in.
        function keepFocus(evt) {
            if (evt.target.closest && evt.target.closest('[data-keep-focus]')) evt.preventDefault();
        }
        on(form, 'mousedown', keepFocus);
        on(form, 'focusout', function (evt) {
            if (evt.target === mu || evt.target === sigma) {
                lastBlur = {el: evt.target, at: Date.now()};
                render();   // an error held back while typing shows once the field is left
            }
        });
        on(form, 'focusin', function (evt) {
            if (evt.target === mu || evt.target === sigma) render();
        });

        on(form, 'click', function (evt) {
            var tool = evt.target.closest && evt.target.closest('[data-keep-focus]');
            if (!tool || !form.contains(tool)) return;
            evt.preventDefault();
            var id = tool.getAttribute('data-testid');
            if (id === 'sigma-narrower') stepSigma(-1);
            else if (id === 'sigma-wider') stepSigma(1);
            else if (id === 'factor-chip') setValue(sigma, tool.getAttribute('data-value'));
            else if (id === 'sign-toggle') toggleSign();
            // If the tap still stole the focus (a browser that ignores the
            // mousedown default), hand it straight back.
            var active = document.activeElement;
            if (active !== mu && active !== sigma && lastBlur.el && Date.now() - lastBlur.at < 1000) {
                lastBlur.el.focus({preventScroll: true});
            }
        });

        on(form, 'input', function () {
            serverError = '';
            clearHold();
            setButton('idle', btn.getAttribute('data-label'));
            render();
        });

        // Enter ("Next" on the keypad) in the guess moves on to the uncertainty
        // instead of submitting; Enter there submits.
        on(mu, 'keydown', function (evt) {
            if (evt.key === 'Enter') {
                evt.preventDefault();
                sigma.focus();
            }
        });

        // A tap on Submit while an earlier submit is still on its way: remember
        // what the fields say now and send it when that one is through.
        on(form, 'htmx:confirm', function (evt) {
            if (evt.target !== form || !pending) return;
            evt.preventDefault();
            var view = assess(dist, mu.value, sigma.value, null);
            if (view.state !== 'ready') { explain(view); return; }
            queued = makeJob(view.mu, view.sigma);
            showSaving();
        });

        // Check before anything is sent, and send the numbers as the page reads
        // them, so what the 68% line shows is exactly what is saved.
        on(form, 'htmx:configRequest', function (evt) {
            if (evt.target !== form) return;
            if (!outgoing) {
                var view = assess(dist, mu.value, sigma.value, null);
                if (view.state !== 'ready') {
                    evt.preventDefault();
                    explain(view);
                    return;
                }
                outgoing = makeJob(view.mu, view.sigma);
            }
            var params = evt.detail.parameters;
            ['mu', 'sigma'].forEach(function (name) {
                if (evt.detail.formData && evt.detail.formData.set) evt.detail.formData.set(name, outgoing[name]);
                else params[name] = outgoing[name];
            });
        });
        on(form, 'htmx:beforeRequest', function (evt) {
            if (evt.target !== form) return;
            pending = {xhr: evt.detail.xhr, job: outgoing};
            outgoing = null;
            queued = null;
            senders.set(evt.detail.xhr, {form: form, beforeSwap: beforeSwap});
            showSaving();
            render();
        });

        // The answer is stored, but the player has typed on meanwhile: leave the
        // fields (and the keyboard) alone and take over only what changed around
        // them. The button stays on "Update Estimate" until the rest is sent.
        function beforeSwap(detail) {
            if (!detail.shouldSwap || !pending || !changedSince(pending.job)) return;
            if (expired && assess(dist, mu.value, sigma.value, null).state !== 'ready') return;
            var page = new DOMParser().parseFromString(detail.xhr.responseText, 'text/html');
            var stored = page.getElementById('estimate-form');
            if (!stored) return;
            detail.shouldSwap = false;
            [mu, sigma].forEach(function (input) {
                var typed = input.value;
                input.defaultValue = page.getElementById(input.id).defaultValue;
                input.value = typed;
            });
            answered = true;
            form.setAttribute('data-answered', 'true');
            btn.setAttribute('data-label', page.getElementById('submit-btn').getAttribute('data-label'));
            var foot = form.parentNode.querySelector('.aq-foot');
            var newFoot = page.querySelector('.aq-foot');
            if (foot && newFoot) foot.textContent = newFoot.textContent;
        }

        // After a request, unless its response has replaced this form.
        on(form, 'htmx:afterRequest', function (evt) {
            var xhr = evt.detail && evt.detail.xhr;
            if (evt.target !== form || !pending || xhr !== pending.xhr) return;
            pending = null;
            if (!document.body.contains(form)) return;
            var ok = xhr.status >= 200 && xhr.status < 400;
            var refused = xhr.status >= 400 && xhr.status < 500;
            if (queued) {
                // htmx still holds its lock on the form here, so step out first.
                setTimeout(function () { if (queued && !pending) send(queued); }, 0);
                return;
            }
            if (ok) {
                setButton('idle', btn.getAttribute('data-label'));
                render();
                return;
            }
            if (expired && !autoSent && !refused) {
                setTimeout(onExpire, 0);   // it was on its way when the time ran out
                return;
            }
            // If the server rejects the submit (e.g. "Time expired" after clock
            // skew), htmx won't swap the 4xx body in: surface it so the answer
            // isn't silently lost.
            var msg = '';
            if (refused) {
                try {
                    var tmp = document.createElement('div');
                    tmp.innerHTML = xhr.responseText || '';
                    msg = (tmp.textContent || '').trim();
                } catch (e) { msg = ''; }
                // A validation error list from the framework is not for players.
                if (msg.charAt(0) === '{' || msg.length > 120) msg = '';
            }
            if (expired && refused && answered) {
                showSaved();
                serverError = 'Your last change was not saved' + (msg ? ': ' + msg : '');
            } else {
                serverError = msg || 'Couldn\u2019t save your answer.' + (expired ? '' : ' Try again.');
                if (expired) setButton('off', 'Time\u2019s up');
                else setButton('idle', btn.getAttribute('data-label'));
            }
            render();
        });

        // Say what is missing or wrong, and go to that field.
        function explain(view) {
            var hasGuess = parseNumber(mu.value).kind === 'ok';
            serverError = view.error || (hasGuess ? 'Add how sure you are first' : 'Type your best guess first');
            render();
            (view.field === 'sigma' || (!view.field && hasGuess) ? sigma : mu).focus();
        }

        function showSaving() {
            btn.textContent = 'Saving\u2026';
            btn.disabled = true;
        }

        // Back to the answer the server holds, as a reload would show it.
        function showSaved() {
            if (focusedField()) document.activeElement.blur();   // or the next key lands in it
            mu.value = mu.defaultValue;
            sigma.value = sigma.defaultValue;
            setButton('saved', '\u2713 Saved');
            render();
        }

        function send(job) {
            if (destroyed || !global.htmx || !document.body.contains(form)) return;
            outgoing = job;
            try {
                var done = global.htmx.ajax('POST', form.getAttribute('hx-post'), {source: form, target: '#main-content', swap: 'innerHTML'});
                if (done && done.catch) done.catch(function () { /* afterRequest has dealt with it */ });
            } finally {
                outgoing = null;
            }
        }

        // ------------------------------------------------------ the countdown
        // Correct for client clock skew: measure the remaining time against the
        // server's clock at render, then tick against the local clock.
        var deadline = countdown ? parseFloat(countdown.getAttribute('data-deadline')) : 0;
        var serverNow = countdown ? parseFloat(countdown.getAttribute('data-server-now')) : 0;
        var endLocal = Date.now() + (deadline - serverNow) * 1000;

        // Time is up. A complete answer in the fields is sent if it is not what is
        // saved already. Anything else must not replace a saved answer. Only when
        // there is none does a readable guess go out with a default uncertainty: a
        // made-up width beats no answer.
        function onExpire() {
            if (destroyed || !document.body.contains(form)) return;
            var view = assess(dist, mu.value, sigma.value, null);
            var job = view.state === 'ready' ? makeJob(view.mu, view.sigma) : queued;
            queued = null;
            if (pending) {
                if (!job || (job.mu === pending.job.mu && job.sigma === pending.job.sigma)) return;
                // Newer than what is on its way, and the server closes in seconds:
                // do not wait for the older one's response.
                var older = pending.xhr;
                pending = null;
                older.abort();
            } else if (job) {
                var dirty = mu.value !== mu.defaultValue || sigma.value !== sigma.defaultValue;
                if (answered && !dirty) return;
            } else if (answered) {
                showSaved();
                return;
            } else if (!isNaN(view.mu)) {
                job = makeJob(view.mu, log ? DEFAULT_FACTOR : DEFAULT_SIGMA);
            } else {
                setButton('off', 'Time\u2019s up');
                return;
            }
            autoSent = true;
            send(job);
        }

        function tick() {
            if (!countdown || !(deadline > 0) || !document.body.contains(countdown)) { stop(); return; }
            var seconds = Math.max(0, Math.ceil((endLocal - Date.now()) / 1000));
            var text = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
            if (countdown.textContent !== text) countdown.textContent = text;
            countdown.classList.toggle('aq-urgent', seconds <= 10);
            var nowUrgent = seconds <= 10 && seconds > 0;
            if (nowUrgent !== urgent) {
                urgent = nowUrgent;
                render();
            }
            if (seconds <= 0 && !expired) {
                expired = true;
                stop();
                onExpire();
            }
        }

        function stop() {
            if (timer !== null) { clearInterval(timer); timer = null; }
        }

        if (countdown && deadline > 0) {
            timer = setInterval(tick, 200);
            tick();
        }

        render();
        current = {
            render: render,
            tick: tick,
            destroy: function () {
                destroyed = true;
                stop();
                clearHold();
                for (var i = 0; i < listeners.length; i++) {
                    listeners[i][0].removeEventListener(listeners[i][1], listeners[i][2]);
                }
                listeners = [];
            }
        };
    }

    // Page-level listeners are added once, however often init() runs.
    function refresh() {
        if (current && document.getElementById('estimate-form')) current.render();
    }
    global.addEventListener('resize', refresh);
    global.addEventListener('pageshow', refresh);
    document.addEventListener('visibilitychange', function () {
        if (current && !document.hidden) current.tick();
    });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(refresh);
    // HTMX settles a swap about 20 ms after the inline init() has run: for
    // every element whose id was also on the old screen it writes the server's
    // attributes back, which drops the classes and states render() had set.
    // Drawing again after the settle makes a live swap end up exactly like a
    // reload.
    document.addEventListener('htmx:afterSettle', refresh);

    // What may replace the screen. A response to a submit counts only while the
    // form that sent it is still there: once the host has moved on it would put
    // the old question back. And fetching the screen that is already shown (two
    // events for one change) must not wipe what the player is typing.
    document.addEventListener('htmx:beforeSwap', function (evt) {
        var detail = evt.detail;
        if (!detail || !detail.xhr) return;
        var sender = senders.get(detail.xhr);
        if (sender) {
            if (document.body.contains(sender.form)) sender.beforeSwap(detail);
            else detail.shouldSwap = false;
            return;
        }
        var shown = document.querySelector('#main-content [data-screen]');
        if (shown && document.getElementById('estimate-form') && detail.requestConfig.verb === 'get'
            && detail.xhr.responseText.indexOf('data-screen="' + shown.getAttribute('data-screen') + '"') >= 0) {
            detail.shouldSwap = false;
        }
    });

    global.AnswerInput = {
        init: init,
        parseNumber: parseNumber,
        formatInput: formatInput,
        ladderStep: ladderStep,
        factorStep: factorStep,
        startSigma: startSigma,
        humanRange: humanRange,
        assess: assess,
        bellShare: bellShare
    };
})(window);

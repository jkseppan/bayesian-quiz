// Keeps a player's answer through a server outage.
//
// 1. What is typed into the answer form is copied to sessionStorage on every
//    keystroke. When the page comes back (it reloads itself when the server
//    process has changed, see base.html) the fields are filled in again.
// 2. A Submit that could not reach the server is remembered and sent as soon
//    as the server answers again, with no further tap.
// 3. If the event stream has given up for good (a proxy answered for the dead
//    server), the page reloads once the server is healthy.
// 4. Every time the event stream (re)connects, the page asks which screen is
//    live. A change that fell between drawing the page and connecting (all
//    pages reload at once after a restart) is fetched as if its event had come.
// 5. A phone waiting in the lobby redraws its player count when someone joins.
//
// It works on the DOM only: the form that holds inputs named "mu" and "sigma",
// the heading of the question, and htmx's events. It knows nothing about how
// the answer screen draws itself, and tells that screen about refilled values
// the way a keystroke would: with an `input` event.
(function (global) {
    'use strict';

    var doc = global.document;
    var KEY = 'bq-draft:' + global.location.pathname + global.location.search;
    var RELOAD_KEY = 'bq-sse-reload';
    var NOTE_ID = 'bq-draft-note';
    var PROBE_MS = 2000;
    var MAX_TRIES = 10;
    var memory = {};              // when sessionStorage is not available
    var sent = new WeakMap();     // xhr -> the field values it carries
    var flying = [];              // the xhrs of submits that may still be on their way
    var probing = false;
    var resendTimer = null;
    var script = doc.currentScript;
    var stamp = script ? script.getAttribute('data-stamp') : null;       // the screen shown
    var stampUrl = script ? script.getAttribute('data-stamp-url') : null;
    var catching = false;         // the phase_changed being dispatched is our own

    // ------------------------------------------------------------- storage

    function load() {
        var raw;
        try { raw = global.sessionStorage.getItem(KEY); } catch (e) { raw = memory[KEY]; }
        if (!raw) return null;
        try {
            var draft = JSON.parse(raw);
            return draft && typeof draft === 'object' ? draft : null;
        } catch (e) { return null; }
    }

    function save(draft) {
        var raw = JSON.stringify(draft);
        memory[KEY] = raw;
        try { global.sessionStorage.setItem(KEY, raw); } catch (e) { /* memory only */ }
    }

    function clear() {
        delete memory[KEY];
        try { global.sessionStorage.removeItem(KEY); } catch (e) { /* nothing stored */ }
    }

    // ------------------------------------------------------------ the form

    function find() {
        var mu = doc.querySelector('form input[name="mu"]');
        if (!mu || !mu.form) return null;
        var sigma = mu.form.querySelector('input[name="sigma"]');
        if (!sigma) return null;
        return {form: mu.form, mu: mu, sigma: sigma};
    }

    // Which question the form is for: the text of the screen's heading.
    function questionOf(form) {
        var scope = (form.closest && form.closest('#main-content')) || doc.body;
        var heading = scope.querySelector('h2');
        return heading ? heading.textContent.replace(/\s+/g, ' ').trim() : '';
    }

    function sameNumber(a, b) {
        if (a === b) return true;
        var norm = function (s) {
            return Number(String(s).replace(/\s/g, '').replace(/\u2212/g, '-').replace(/,/g, '.'));
        };
        return a !== '' && b !== '' && isFinite(norm(a)) && norm(a) === norm(b);
    }

    function fill(input, text) {
        if (input.value === text) return;
        input.value = text;
        input.dispatchEvent(new Event('input', {bubbles: true}));
    }

    function note(f, show) {
        var el = doc.getElementById(NOTE_ID);
        if (!show) {
            if (el) el.remove();
            return;
        }
        if (el && el.previousElementSibling === f.form) return;
        if (el) el.remove();
        el = doc.createElement('p');
        el.id = NOTE_ID;
        el.setAttribute('role', 'status');
        el.style.cssText = 'margin:10px 0 0;padding:8px 12px;border-radius:10px;'
            + 'background:#fef3c7;color:#78350f;font-size:14px;line-height:19px;text-align:center';
        el.textContent = 'Not sent yet: the quiz is not answering. '
            + 'Your answer is kept and will be sent by itself.';
        f.form.insertAdjacentElement('afterend', el);
    }

    function busy() {
        flying = flying.filter(function (xhr) { return xhr.readyState > 0 && xhr.readyState < 4; });
        return flying.length > 0;
    }

    // --------------------------------------------------------- what to do

    // Look at the screen that is shown now. A form that was not there before
    // gets the draft back; no form means the question is over.
    function scan() {
        var f = find();
        if (!f) {
            if (doc.getElementById('main-content')) clear();
            return;
        }
        var draft = load();
        if (!draft) return;
        if (draft.q !== questionOf(f.form)) {
            clear();
            return;
        }
        if (!f.form.bqDraftSeen) {
            f.form.bqDraftSeen = true;
            // The server already holds exactly this (the reply to the submit was lost).
            if (sameNumber(f.mu.defaultValue, draft.mu) && sameNumber(f.sigma.defaultValue, draft.sigma)
                    && f.mu.value === f.mu.defaultValue && f.sigma.value === f.sigma.defaultValue) {
                clear();
                return;
            }
            fill(f.mu, draft.mu);
            fill(f.sigma, draft.sigma);
            draft = load() || draft;
        }
        if (draft.pending) {
            note(f, true);
            resendSoon(0);
        }
    }

    function remember(f, pending) {
        var old = load();
        var q = questionOf(f.form);
        var keep = old && old.q === q;
        if (f.mu.value === '' && f.sigma.value === '' && !(keep && old.pending) && !pending) {
            clear();
            return;
        }
        save({
            q: q, mu: f.mu.value, sigma: f.sigma.value,
            pending: pending || (keep && !!old.pending),
            tries: keep && !pending ? (old.tries || 0) : 0
        });
    }

    function resendSoon(ms) {
        if (resendTimer !== null) return;
        resendTimer = setTimeout(function () {
            resendTimer = null;
            resend();
        }, ms);
    }

    // Send the remembered submit, as a tap on Submit would.
    function resend() {
        var f = find();
        var draft = load();
        if (!f || !draft || !draft.pending || draft.q !== questionOf(f.form)) return;
        if (!global.htmx || busy()) {
            resendSoon(250);   // another request is on its way: after it
            return;
        }
        if ((draft.tries || 0) >= MAX_TRIES) {
            draft.pending = false;
            save(draft);
            note(f, false);
            return;
        }
        draft.tries = (draft.tries || 0) + 1;
        save(draft);
        fill(f.mu, draft.mu);
        fill(f.sigma, draft.sigma);
        global.htmx.trigger(f.form, 'submit');
    }

    // Is the server there? Asked only while something waits for it.
    function probe() {
        var stream = global._quizSSE;
        var dead = !!stream && stream.readyState === 2;
        var f = find();
        var draft = load();
        var waiting = !!(f && draft && draft.pending);
        if ((!dead && !waiting) || probing || !global.fetch) return;
        probing = true;
        global.fetch('/healthz', {cache: 'no-store'}).then(
            function (response) { return response.ok; },
            function () { return false; }
        ).then(function (ok) {
            probing = false;
            if (!ok) return;
            if (!dead) {
                resendSoon(0);
                return;
            }
            // The stream does not come back by itself: start the page again,
            // but never in a loop.
            var last = 0;
            try { last = parseInt(global.sessionStorage.getItem(RELOAD_KEY) || '0', 10); } catch (e) { return; }
            if (Date.now() - last < 15000) return;
            try { global.sessionStorage.setItem(RELOAD_KEY, String(Date.now())); } catch (e) { return; }
            global.location.reload();
        });
    }

    // ------------------------------------------------- the screen that is live

    // Fetch the live screen, the way a phase_changed event from the server does.
    function catchUp() {
        var stream = doc.getElementById('sse');
        if (!stream) return;
        catching = true;
        try { stream.dispatchEvent(new CustomEvent('phase_changed', {bubbles: true})); }
        finally { catching = false; }
    }

    // Ask which screen is live. `redraw`: fetch it if it is not the one shown.
    function askStamp(redraw) {
        if (!stampUrl || stamp === null || !global.fetch) return;
        global.fetch(stampUrl, {cache: 'no-store'}).then(function (response) {
            return response.ok ? response.json() : null;
        }).then(function (body) {
            if (!body || typeof body.stamp !== 'string' || body.stamp === stamp) return;
            stamp = body.stamp;
            if (redraw) catchUp();
        }, function () { /* the server is away: the next connect asks again */ });
    }

    doc.addEventListener('connected', function () { askStamp(true); });
    // A change the server announced: htmx fetches the screen, we note its name.
    doc.addEventListener('phase_changed', function () { if (!catching) askStamp(false); });
    doc.addEventListener('participant_joined', function () {
        var main = doc.getElementById('main-content');
        var url = main && main.getAttribute('hx-get');
        if (stamp && stamp.indexOf('lobby-') === 0 && url && url.indexOf('/fragments/participant') === 0
                && !main.querySelector('form, input')) catchUp();
    });

    // ------------------------------------------------------------- events

    doc.addEventListener('input', function (evt) {
        var f = find();
        if (f && (evt.target === f.mu || evt.target === f.sigma)) remember(f, false);
    }, true);

    doc.addEventListener('htmx:beforeRequest', function (evt) {
        var f = find();
        var xhr = evt.detail && evt.detail.xhr;
        if (!f || !xhr || evt.target !== f.form) return;
        sent.set(xhr, {mu: f.mu.value, sigma: f.sigma.value, q: questionOf(f.form)});
        flying.push(xhr);
    });

    doc.addEventListener('htmx:afterRequest', function (evt) {
        var xhr = evt.detail && evt.detail.xhr;
        var was = xhr && sent.get(xhr);
        if (!was) return;
        var f = find();
        var draft = load();
        if (xhr.status >= 200 && xhr.status < 400) {
            // Stored. Anything typed since then stays a draft.
            if (f) note(f, false);
            if (!draft || draft.q !== was.q) return;
            if (draft.mu === was.mu && draft.sigma === was.sigma) clear();
            else save({q: draft.q, mu: draft.mu, sigma: draft.sigma, pending: false, tries: 0});
        } else if (xhr.status >= 400 && xhr.status < 500) {
            // Refused (time is up, or not a number): sending it again cannot help.
            if (f) note(f, false);
            if (draft && draft.pending) {
                draft.pending = false;
                save(draft);
                // It was kept through an outage and the question has closed since:
                // this page missed that. Fetch the screen that is live now.
                var stream = doc.getElementById('sse');
                if (stream) stream.dispatchEvent(new CustomEvent('phase_changed', {bubbles: true}));
            }
        } else if (xhr.status >= 500 && f && evt.target === f.form) {
            unsent(f);
        }
    });

    function unsent(f) {
        remember(f, true);
        note(f, true);
    }

    // The request never got an answer: the server is down or out of reach.
    ['htmx:sendError', 'htmx:timeout'].forEach(function (name) {
        doc.addEventListener(name, function (evt) {
            var f = find();
            if (f && evt.target === f.form) unsent(f);
        });
    });

    function later() { setTimeout(scan, 0); }
    if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', later);
    else later();
    doc.addEventListener('htmx:afterSettle', later);
    global.addEventListener('pageshow', later);
    global.addEventListener('online', probe);
    // The event stream is (back) on: the server is there. Give the page a moment
    // to reload or to fetch a newer screen first.
    doc.addEventListener('connected', function () { resendSoon(300); });
    setInterval(probe, PROBE_MS);

    global.DraftKeeper = {scan: scan, load: load, clear: clear};
})(window);

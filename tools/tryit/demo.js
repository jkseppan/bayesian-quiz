// The try-out page's demo: what stands in for the quiz server and the host.
//
// Real, and untouched: the fragments in the <template> elements (rendered by
// the app's own Jinja template at build time), answer-input.js, dist-chart.js
// and htmx itself. htmx issues the same requests as in the app; only the
// XMLHttpRequest underneath is answered here instead of by a server:
//
//   GET  /fragments/participant?<slug>   the screen for the game's current phase
//   POST /api/estimate?<slug>            save an answer, or refuse it
//
// A phase change reaches the page the way it does in the app: a
// "phase_changed" event on #sse, which makes #main-content fetch its fragment.
(function () {
    'use strict';

    var data = JSON.parse(document.getElementById('tryit-data').textContent);
    var port = window.TryItPort;
    var LATENCY_MS = 120;        // a pretend network, so "Saving…" shows as it does on a real one
    var REVEAL_AFTER_MS = 2000;  // after the timer ends; inside the app's 3 s grace period

    function escapeHtml(text) {
        return String(text).replace(/[&<>"']/g, function (c) {
            return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
        });
    }

    // ------------------------------------------------- the stand-in server

    // The game as the server would hold it, for one player.
    var game = {run: 'tryit0', phase: 'lobby', qi: 0, startedAt: 0, estimate: null, points: null};
    var runs = 0;

    function nowSeconds() { return Date.now() / 1000; }
    function deadlineSeconds() { return game.startedAt / 1000 + data.duration; }

    function fragment(name) {
        var holder = document.getElementById('frag-' + name);
        if (!holder) throw new Error('missing fragment: ' + name);
        return holder.content.cloneNode(true);
    }

    function toHtml(node) {
        var box = document.createElement('div');
        box.appendChild(node);
        return box.innerHTML;
    }

    // Replace an element's text, keeping the white space the template put around it.
    function setText(el, text) {
        var old = el.textContent;
        var core = /\S[\s\S]*\S|\S/.exec(old);
        el.textContent = core ? old.slice(0, core.index) + text + old.slice(core.index + core[0].length) : text;
    }

    // Each fragment names the screen it shows (GameState.screen_key in the app),
    // so the page can tell a new screen from the one it already has.
    function stampScreen(node) {
        var mark = node.querySelector('[data-screen]');
        if (mark) mark.setAttribute('data-screen', game.run + '-' + game.phase + '-' + game.qi + '-0');
    }

    function renderActive() {
        var node = fragment('q' + game.qi + (game.estimate ? '-saved' : '-active'));
        var clock = node.querySelector('#participant-countdown');
        clock.setAttribute('data-deadline', String(deadlineSeconds()));
        clock.setAttribute('data-server-now', String(nowSeconds()));
        if (game.estimate) {
            node.querySelector('#estimate-mu').setAttribute('value', port.fmtInput(game.estimate.mu));
            node.querySelector('#estimate-sigma').setAttribute('value', port.fmtInput(game.estimate.sigma));
        }
        return node;
    }

    function renderReveal() {
        var question = data.questions[game.qi];
        if (!game.estimate) return fragment('q' + game.qi + '-reveal-none');
        var node = fragment('q' + game.qi + '-reveal');
        setText(node.querySelector('[data-testid="own-estimate"]'), port.fmtEstimate(game.estimate));
        setText(node.querySelector('[data-testid="own-points"]'), port.fmtPoints(game.points));
        var panel = node.querySelector('[data-testid="practice-panel"]');
        if (panel) {
            var whatIf = port.whatIf(game.estimate, question.answer, question.scale);
            if (!whatIf) {
                panel.remove();
            } else {
                // The template words and rings the panel four ways; take the
                // rendering that matches and put this player's numbers in it.
                var fresh = fragment('practice-' + whatIf.verdict).querySelector('[data-testid="practice-panel"]');
                var rows = fresh.querySelectorAll(':scope > div');
                for (var i = 0; i < rows.length; i++) {
                    var row = whatIf.rows[i];
                    setText(rows[i].querySelector('.font-mono.text-xs'),
                        port.fmtEstimate({mu: game.estimate.mu, sigma: row.sigma, dist: game.estimate.dist}));
                    setText(rows[i].querySelector('.font-mono.font-bold'), port.fmtPoints(row.points));
                }
                panel.replaceWith(fresh);
            }
        }
        return node;
    }

    function render() {
        var node = game.phase === 'question_active' ? renderActive()
            : game.phase === 'reveal_answer' ? renderReveal()
            : fragment('lobby');
        stampScreen(node);
        return toHtml(node);
    }

    function refuse(name) {
        return {status: 400, body: '<p>' + escapeHtml(data.messages[name]) + '</p>'};
    }

    // POST /api/estimate, in the app's order: read the numbers, check the phase
    // and the clock, then check the estimate itself.
    function postEstimate(body) {
        var question = data.questions[game.qi];
        var params = new URLSearchParams(body);
        var read = port.parseBoth(question.dist, params.get('mu') || '', params.get('sigma') || '');
        if (read.refusal) return refuse(read.refusal);
        if (game.phase !== 'question_active') return refuse('not_accepting');
        if (Date.now() - game.startedAt > (data.duration + data.grace) * 1000) return refuse('expired');
        var refusal = port.validateEstimate(question.dist, read.mu, read.sigma);
        if (refusal) return refuse(refusal);
        game.estimate = {mu: read.mu, sigma: read.sigma, dist: question.dist};
        return {status: 200, body: render()};
    }

    function handle(method, url, body) {
        var path = String(url).split('?')[0];
        if (method === 'GET' && path === '/fragments/participant') return {status: 200, body: render()};
        if (method === 'POST' && path === '/api/estimate') return postEstimate(body || '');
        return {status: 404, body: ''};
    }

    // What the reveal chart draws: the simulated room, plus this player.
    function chartData() {
        var question = data.questions[game.qi];
        var own = game.estimate ? {mu: game.estimate.mu, sigma: game.estimate.sigma, dist: game.estimate.dist} : null;
        return {
            estimates: own ? question.crowd.concat([own]) : question.crowd.slice(),
            unit: question.unit,
            answer: question.answer,
            own: own
        };
    }

    // ----------------------------------------- requests that never leave the page

    var RealXHR = window.XMLHttpRequest;

    function isOurs(url) {
        return /^\/(fragments\/participant|api\/estimate)(\?|$)/.test(String(url));
    }

    function define(target, name, value) {
        Object.defineProperty(target, name, {value: value, configurable: true});
    }

    // A real XMLHttpRequest object for everything else; for the app's two
    // routes it never opens a connection and answers from handle() instead.
    class StandInXHR extends RealXHR {
        open(method, url) {
            if (!isOurs(url)) return super.open.apply(this, arguments);
            this._tryit = {method: String(method).toUpperCase(), url: String(url), timer: null, done: false};
            return undefined;
        }

        setRequestHeader() {
            if (!this._tryit) return super.setRequestHeader.apply(this, arguments);
            return undefined;
        }

        overrideMimeType() {
            if (!this._tryit) return super.overrideMimeType.apply(this, arguments);
            return undefined;
        }

        getResponseHeader(name) {
            return this._tryit ? null : super.getResponseHeader(name);
        }

        getAllResponseHeaders() {
            return this._tryit ? '' : super.getAllResponseHeaders();
        }

        send(body) {
            if (!this._tryit) return super.send(body);
            var self = this;
            var request = this._tryit;
            // The server gets the request now and acts on the game as it is now;
            // only the answer takes a moment to come back. (So an answer sent just
            // before the question changes is not mistaken for one to the next.)
            var response = handle(request.method, request.url, typeof body === 'string' ? body : '');
            request.timer = setTimeout(function () {
                if (request.done) return;
                request.done = true;
                define(self, 'readyState', 4);
                define(self, 'status', response.status);
                define(self, 'statusText', response.status === 200 ? 'OK' : 'Bad Request');
                define(self, 'response', response.body);
                define(self, 'responseText', response.body);
                define(self, 'responseURL', '');
                self.dispatchEvent(new ProgressEvent('load'));
                self.dispatchEvent(new ProgressEvent('loadend'));
            }, LATENCY_MS);
            return undefined;
        }

        abort() {
            if (!this._tryit) return super.abort();
            if (this._tryit.done) return undefined;
            this._tryit.done = true;
            clearTimeout(this._tryit.timer);
            define(this, 'status', 0);
            this.dispatchEvent(new ProgressEvent('abort'));
            this.dispatchEvent(new ProgressEvent('loadend'));
            return undefined;
        }
    }
    window.XMLHttpRequest = StandInXHR;

    // --------------------------------------------- the fragments' inline scripts

    // htmx is told not to run script tags (see the htmx-config meta tag): a
    // published page cannot count on being allowed to create inline scripts.
    // The same statements, taken from the template at build time, run here.
    function runFragmentScripts() {
        var scripts = window.TryItFragmentScripts;
        if (document.getElementById('estimate-form')) {
            scripts.question_active();
        } else if (document.getElementById('participant-reveal-chart')) {
            var chart = chartData();
            scripts.reveal_answer(chart.estimates, chart.unit, chart.answer, chart.own);
        }
    }

    document.addEventListener('htmx:afterSwap', function (evt) {
        if (evt.target && evt.target.id === 'main-content') runFragmentScripts();
    });

    // ------------------------------------------------------- playing the host

    var frame = document.getElementById('frame');
    var sse = document.getElementById('sse');
    var skipButton = document.getElementById('skip-timer');
    var anotherButton = document.getElementById('try-another');
    var reloadButton = document.getElementById('reload-screen');
    var picks = document.querySelectorAll('.pick');
    var revealTimer = null;

    function announce() {
        sse.dispatchEvent(new CustomEvent('phase_changed', {bubbles: true}));
    }

    function paintChrome() {
        frame.setAttribute('data-phase', game.phase);
        var open = game.phase === 'question_active';
        skipButton.hidden = !open;
        skipButton.disabled = open && nowSeconds() >= deadlineSeconds();
        anotherButton.hidden = game.phase !== 'reveal_answer';
        for (var i = 0; i < picks.length; i++) {
            var mine = game.phase !== 'lobby' && Number(picks[i].getAttribute('data-question')) === game.qi;
            picks[i].setAttribute('aria-pressed', mine ? 'true' : 'false');
        }
    }

    function start(qi) {
        clearTimeout(revealTimer);
        runs += 1;
        game = {run: 'tryit' + runs, phase: 'question_active', qi: qi, startedAt: Date.now(), estimate: null, points: null};
        revealTimer = setTimeout(reveal, data.duration * 1000 + REVEAL_AFTER_MS);
        announce();
        paintChrome();
        frame.scrollIntoView({block: 'start'});
    }

    // The host shows the answer. (The app shows everyone's answers first and
    // waits for the host; the demo goes straight on.)
    function reveal() {
        clearTimeout(revealTimer);
        if (game.phase !== 'question_active') return;
        if (game.estimate) {
            var question = data.questions[game.qi];
            game.points = port.points(question.dist, game.estimate.mu, game.estimate.sigma, question.answer, question.scale);
        }
        game.phase = 'reveal_answer';
        announce();
        paintChrome();
    }

    // Run the clock down now. The countdown itself is the app's: it is handed
    // the new deadline the way a fresh fragment would hand it over, and does the
    // rest (auto-submit included) as it would at the natural end.
    function skipTimer() {
        if (game.phase !== 'question_active' || nowSeconds() >= deadlineSeconds()) return;
        game.startedAt = Date.now() - data.duration * 1000;
        var clock = document.getElementById('participant-countdown');
        if (clock && window.AnswerInput) {
            clock.setAttribute('data-deadline', String(deadlineSeconds()));
            clock.setAttribute('data-server-now', String(nowSeconds()));
            window.AnswerInput.init();
        }
        clearTimeout(revealTimer);
        revealTimer = setTimeout(reveal, REVEAL_AFTER_MS);
        paintChrome();
    }

    function backToLobby() {
        clearTimeout(revealTimer);
        runs += 1;
        game = {run: 'tryit' + runs, phase: 'lobby', qi: 0, startedAt: 0, estimate: null, points: null};
        announce();
        paintChrome();
        document.getElementById('try').scrollIntoView({block: 'start'});
    }

    // What a reload of the real page does: the server renders the screen for
    // the current state into the page, and the fragment's script runs.
    function reloadScreen() {
        var main = document.getElementById('main-content');
        main.innerHTML = render();
        var scripts = main.querySelectorAll('script');
        for (var i = 0; i < scripts.length; i++) scripts[i].remove();
        if (window.htmx) window.htmx.process(main);
        runFragmentScripts();
    }

    for (var i = 0; i < picks.length; i++) {
        picks[i].addEventListener('click', function (evt) {
            start(Number(evt.currentTarget.getAttribute('data-question')));
        });
    }
    skipButton.addEventListener('click', skipTimer);
    anotherButton.addEventListener('click', backToLobby);
    reloadButton.addEventListener('click', reloadScreen);
    // The skip link goes quiet once the clock has run out by itself.
    setInterval(function () {
        var spent = game.phase === 'question_active' && nowSeconds() >= deadlineSeconds();
        if (skipButton.disabled !== spent) skipButton.disabled = spent;
    }, 500);
    paintChrome();

    // For the tests, and for anyone poking at the page from the console.
    window.TryIt = {
        handle: handle,
        state: function () { return JSON.parse(JSON.stringify(game)); },
        start: start,
        skipTimer: skipTimer,
        reveal: reveal,
        backToLobby: backToLobby,
        reloadScreen: reloadScreen,
        // Put the stand-in server's clock ahead of the page's, as a phone with
        // a slow clock would see it: the way to meet the server's "Time expired".
        serverClockAhead: function (seconds) { game.startedAt -= seconds * 1000; }
    };
})();

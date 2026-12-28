// The try-out page's own parts: the asks (kept as a draft in the browser, saved
// to the page's database when it is there), the "Decided" list whose answers
// can be reopened, "Copy my answers", and the status list drawn from status.json.
//
// Saving follows the artifact `db` capability: `await claude.use("db")`, which
// is null when this view has no database. One document per ask in the
// collection "answers". Nothing is written on load, and nothing is written
// before a read has answered, so answers saved earlier are never overwritten
// by an empty form.
(function () {
    'use strict';

    var DRAFT_KEY = 'answer-screen-tryout.draft.v1';
    var LOADING_LIMIT_MS = 10000;
    var MAX_TEXT = 4000;

    // Each ask: its document id, its heading for the copied text, and its
    // fields. A field is a radio group (by name) or one text control (by id).
    var ASKS = [
        {doc: 'phone-test', heading: 'A. After ten minutes on my iPhone', fields: [
            {key: 'oneThumb', radio: 'thumb', label: 'Answered inside 30 seconds with one thumb'},
            {key: 'keyboardHidSomething', radio: 'kb', label: 'Keyboard hid something I needed'},
            {key: 'keyboardHidWhat', id: 'kb-what', label: 'What it hid'},
            {key: 'decimalComma', radio: 'comma', label: 'Decimal comma worked'},
            {key: 'plusMinusButton', radio: 'sign', label: '+/- button worked'},
            {key: 'confusing', id: 'confusing', label: 'Anything confusing'}
        ]},
        {doc: 'lognormal-questions', heading: 'B. 19 January questions that should be log-normal', fields: [
            {key: 'questions', id: 'lognormal-list', label: 'Questions, one per line'}
        ]},
        {doc: 'practice-wording', heading: 'C. The practice question', fields: [
            {key: 'choice', radio: 'practice', label: 'Choice', describe: true},
            {key: 'ownQuestion', id: 'practice-own-text', label: 'My own question'},
            {key: 'coachingLine', id: 'coaching-reword', label: 'Coaching line reworded (empty keeps it)'}
        ]},
        {doc: 'low-guess-scoring', heading: 'D. Scoring log-normal questions', fields: [
            {key: 'choice', radio: 'lowguess', label: 'Choice', describe: true},
            {key: 'note', id: 'lowguess-note', label: 'Note'}
        ]},
        {doc: 'second-look', heading: 'E. A second look at the points', fields: [
            {key: 'pointsMakeSense', radio: 'look', label: 'Points on the two log-normal reveals make sense'},
            {key: 'note', id: 'look-note', label: 'Note'}
        ]},
        {doc: 'intro-slides', heading: 'F. The intro slides', fields: [
            {key: 'sayWhatYouWant', radio: 'slides', label: 'The slides say what I want said'},
            {key: 'whatToChange', id: 'slides-change', label: 'What to change'}
        ]}
    ];

    function byId(id) { return document.getElementById(id); }

    function radios(name) {
        return Array.prototype.slice.call(document.querySelectorAll('input[type="radio"][name="' + name + '"]'));
    }

    // ------------------------------------------------------------ the form

    function readField(field) {
        if (field.radio) {
            var checked = radios(field.radio).filter(function (r) { return r.checked; })[0];
            return checked ? checked.value : '';
        }
        return byId(field.id).value;
    }

    // Put a value in a field. A field the person is typing in is left alone.
    function writeField(field, value) {
        if (field.radio) {
            radios(field.radio).forEach(function (r) { r.checked = r.value === value; });
        } else {
            var el = byId(field.id);
            if (el !== document.activeElement && el.value !== value) el.value = value;
        }
    }

    function readAsk(ask) {
        var body = {};
        ask.fields.forEach(function (field) { body[field.key] = readField(field); });
        return body;
    }

    function fillAsk(ask, body) {
        ask.fields.forEach(function (field) { writeField(field, body[field.key]); });
    }

    // Saved data is someone's earlier input, not ours to trust: keep only the
    // fields this page knows, as bounded strings, and only known choices.
    function tidy(ask, data) {
        var body = {};
        ask.fields.forEach(function (field) {
            var value = data && typeof data[field.key] === 'string' ? data[field.key].slice(0, MAX_TEXT) : '';
            if (field.radio && !radios(field.radio).some(function (r) { return r.value === value; })) value = '';
            body[field.key] = value;
        });
        return body;
    }

    function same(a, b) {
        if (!a || !b) return false;
        return Object.keys(a).every(function (key) { return a[key] === b[key]; });
    }

    function isBlank(body) {
        return Object.keys(body).every(function (key) { return body[key] === ''; });
    }

    // The words of a chosen option, for the saved document and the copied text.
    function describeChoice(field, value) {
        if (!value) return '';
        var input = radios(field.radio).filter(function (r) { return r.value === value; })[0];
        var text = input && byId(input.id + '-text');
        return text ? text.textContent.trim() : value;
    }

    // ----------------------------------------------------- the browser draft

    var draft = {values: {}, editedAt: {}};

    function loadDraft() {
        try {
            var stored = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null');
            if (stored && typeof stored === 'object') {
                draft.values = stored.values && typeof stored.values === 'object' ? stored.values : {};
                draft.editedAt = stored.editedAt && typeof stored.editedAt === 'object' ? stored.editedAt : {};
            }
        } catch (e) { /* no storage in this view, or a broken draft: start empty */ }
    }

    function storeDraft() {
        try { localStorage.setItem(DRAFT_KEY, JSON.stringify(draft)); } catch (e) { /* no storage: fine */ }
    }

    // ------------------------------------------------------- state and paint

    var db = null;              // the database namespace, once it has answered
    var dbState = 'checking';   // checking | slow | ready | unavailable
    var readAnswered = false;   // a definitive read has come back
    var writeBlocked = false;   // a save was refused for this view: stop offering it
    var slowTimer = null;
    var notice = byId('save-notice');

    ASKS.forEach(function (ask) {
        ask.form = byId('ask-' + ask.doc);
        ask.pill = ask.form.querySelector('[data-role="state"]');
        ask.button = ask.form.querySelector('[data-role="save"]');
        ask.message = ask.form.querySelector('[data-role="message"]');
        ask.saved = null;       // the body last known to be stored
        ask.savedAt = null;
        ask.touched = false;    // edited in this visit
        ask.saving = false;
        ask.error = '';
        // A part that is already decided: its line on the page states the
        // decision, and the form behind "Change my answer" holds the answer.
        ask.row = byId('decided-' + ask.doc);
        ask.decided = null;
        if (ask.row) {
            try { ask.decided = tidy(ask, JSON.parse(ask.row.getAttribute('data-decided'))); } catch (e) { ask.decided = null; }
            ask.reopen = ask.row.querySelector('[data-role="reopen"]');
            ask.rowPill = ask.row.querySelector('[data-role="decided-state"]');
            ask.rowNote = ask.row.querySelector('[data-role="decided-note"]');
            ask.autoOpened = false;
        }
    });

    function day(iso) {
        var when = new Date(iso);
        return isNaN(when) ? '' : when.toLocaleDateString('en-GB', {day: 'numeric', month: 'long'});
    }

    function setOpen(ask, open) {
        ask.form.hidden = !open;
        ask.reopen.setAttribute('aria-expanded', open ? 'true' : 'false');
        ask.reopen.textContent = open ? 'Close' : 'Change my answer';
    }

    // The row of a decided part: say so when the stored answer is no longer the
    // one the line describes, and never keep an unsaved change out of sight.
    function paintDecided(ask) {
        var body = readAsk(ask);
        var changed = !!(ask.saved && ask.decided && !same(ask.saved, ask.decided));
        var unsaved = dbState !== 'checking' && !isBlank(body) && !same(body, ask.saved || ask.decided);
        if (unsaved && ask.form.hidden && !ask.autoOpened) {
            ask.autoOpened = true;
            setOpen(ask, true);
        }
        var state = changed ? 'changed' : 'met';
        var text = changed ? 'Changed since' : 'Decided';
        ask.rowPill.setAttribute('data-state', state);
        if (ask.rowPill.textContent !== text) ask.rowPill.textContent = text;
        var note = '';
        if (changed) {
            note = 'You changed this answer' + (ask.savedAt && day(ask.savedAt) ? ' on ' + day(ask.savedAt) : '')
                + '. The line above is the earlier decision; Claude will pick up the change.';
        } else if (unsaved && ask.form.hidden) {
            note = 'There is a change in here that is not saved.';
        }
        if (ask.rowNote.textContent !== note) ask.rowNote.textContent = note;
        ask.rowNote.hidden = !note;
    }

    function clock(iso) {
        var when = new Date(iso);
        if (isNaN(when)) return '';
        var today = new Date().toDateString() === when.toDateString();
        return today
            ? when.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})
            : when.toLocaleDateString([], {day: 'numeric', month: 'short'});
    }

    function paintAsk(ask) {
        var body = readAsk(ask);
        var canSave = dbState === 'ready' && readAnswered && !writeBlocked;
        var state, text;
        if (ask.saving) {
            state = 'saving'; text = 'Saving\u2026';
        } else if (ask.error) {
            state = 'failed'; text = 'Not saved';
        } else if (ask.saved && same(body, ask.saved)) {
            state = 'saved'; text = 'Saved' + (ask.savedAt ? ' ' + clock(ask.savedAt) : '');
        } else if (!ask.saved && ask.decided && same(body, ask.decided) && dbState !== 'ready') {
            state = 'saved'; text = 'As decided';
        } else if (dbState === 'checking') {
            state = 'checking'; text = 'Checking\u2026';
        } else if (isBlank(body) && !ask.saved) {
            state = 'empty'; text = 'Not saved yet';
        } else if (canSave) {
            state = 'unsaved'; text = ask.saved ? 'Changed, not saved' : 'Not saved yet';
        } else {
            state = 'unsaved'; text = 'Draft on this phone';
        }
        ask.pill.setAttribute('data-state', state);
        if (ask.pill.textContent !== text) ask.pill.textContent = text;
        var changed = ask.saved ? !same(body, ask.saved) : !isBlank(body);
        ask.button.disabled = !(canSave && changed && !ask.saving);
        ask.button.hidden = dbState === 'unavailable' || writeBlocked;
        if (ask.message.textContent !== ask.error) ask.message.textContent = ask.error;
        if (ask.row) paintDecided(ask);
    }

    function paintNotice() {
        var tone = '';
        var text;
        if (writeBlocked) {
            tone = 'warn';
            text = 'This view is not allowed to save. Your answers are kept on this phone as a draft: tap Copy my answers below and paste them to Claude.';
        } else if (dbState === 'ready') {
            text = 'Tap Save on a part when you are done with it. You can change it and save again.';
        } else if (dbState === 'unavailable') {
            tone = 'warn';
            text = 'Saving is not available in this view. Your answers are kept on this phone as a draft: when you are done, tap Copy my answers below and paste them to Claude.';
        } else if (dbState === 'slow') {
            tone = 'warn';
            text = 'Saved answers can\u2019t be reached yet. Carry on: your answers are kept on this phone as a draft. If saving stays unavailable, tap Copy my answers below and paste them to Claude.';
        } else {
            text = 'Checking for answers you saved earlier\u2026';
        }
        if (notice.textContent !== text) notice.textContent = text;
        if (tone) notice.setAttribute('data-tone', tone);
        else notice.removeAttribute('data-tone');
    }

    function paintAll() {
        paintNotice();
        ASKS.forEach(paintAsk);
    }

    // ------------------------------------------------------------- editing

    function onEdit(ask) {
        ask.touched = true;
        ask.error = '';
        draft.values[ask.doc] = readAsk(ask);
        draft.editedAt[ask.doc] = new Date().toISOString();
        storeDraft();
        paintAsk(ask);
    }

    // ------------------------------------------------------------- the database

    // A stored document has arrived (first read, or a later save from another
    // device). It goes into the form unless this visit or a newer draft has
    // answers of its own.
    function incoming(ask, data) {
        var body = tidy(ask, data);
        var savedAt = data && typeof data.savedAt === 'string' ? data.savedAt : null;
        var isNew = !same(body, ask.saved);
        ask.saved = body;
        ask.savedAt = savedAt;
        if (!isNew || ask.saving) return;
        var local = readAsk(ask);
        var draftAt = draft.editedAt[ask.doc];
        var localIsNewer = !isBlank(local) && (ask.touched || (draftAt && savedAt && draftAt > savedAt) || (draftAt && !savedAt));
        if (!localIsNewer) {
            fillAsk(ask, body);
            draft.values[ask.doc] = body;
            delete draft.editedAt[ask.doc];
            storeDraft();
        }
    }

    function subscribe() {
        db.collection('answers').onSnapshot(function (snap) {
            var seen = {};
            snap.docs.forEach(function (doc) {
                var ask = ASKS.filter(function (a) { return a.doc === doc.id; })[0];
                if (!ask || !doc.exists) return;
                seen[ask.doc] = true;
                incoming(ask, doc.data());
            });
            if (!snap.metadata.fromCache) {
                clearTimeout(slowTimer);
                readAnswered = true;
                dbState = 'ready';
                // A full answer from the store: what it does not list is not stored.
                ASKS.forEach(function (ask) {
                    if (!seen[ask.doc] && !ask.saving) { ask.saved = null; ask.savedAt = null; }
                });
            }
            paintAll();
        }, function () {
            // The listener is dead. Keep the draft and say so; never reload.
            clearTimeout(slowTimer);
            dbState = 'unavailable';
            paintAll();
        });
    }

    function connect() {
        var claude = window.claude;
        if (!claude || typeof claude.use !== 'function') {
            dbState = 'unavailable';
            paintAll();
            return;
        }
        slowTimer = setTimeout(function () {
            if (dbState === 'checking') { dbState = 'slow'; paintAll(); }
        }, LOADING_LIMIT_MS);
        var asked;
        try { asked = Promise.resolve(claude.use('db')); } catch (e) { asked = Promise.resolve(null); }
        asked.then(function (namespace) {
            if (!namespace) throw new Error('no database in this view');
            db = namespace;
            subscribe();
        }).catch(function () {
            clearTimeout(slowTimer);
            dbState = 'unavailable';
            paintAll();
        });
    }

    function saveFailed(ask, err) {
        var code = err && err.code;
        ask.saving = false;
        if (code === 'invalid_argument' || code === 'not_granted' || code === 'revoked') {
            writeBlocked = true;
            ask.error = 'Not saved.';
        } else if (code === 'quota_exceeded') {
            ask.error = 'Not saved: this page\u2019s storage is full. Use Copy my answers below.';
        } else {
            ask.error = 'Not saved: the page could not reach its storage. Try again in a moment, or use Copy my answers below.';
        }
        paintAll();
    }

    // One write at a time for each document, and only when something changed.
    function save(ask) {
        if (!db || !readAnswered || writeBlocked || ask.saving) return;
        var body = readAsk(ask);
        if (ask.saved ? same(body, ask.saved) : isBlank(body)) { paintAsk(ask); return; }
        var record = {schema: 1, savedAt: new Date().toISOString()};
        ask.fields.forEach(function (field) {
            record[field.key] = body[field.key];
            if (field.describe) record[field.key + 'Text'] = describeChoice(field, body[field.key]);
        });
        if (ask.doc === 'practice-wording' && body.choice === 'own') record.choiceText = body.ownQuestion;
        ask.saving = true;
        ask.error = '';
        paintAsk(ask);

        function write(attempt) {
            db.doc('answers/' + ask.doc).set(record).then(function () {
                ask.saving = false;
                ask.saved = body;
                ask.savedAt = record.savedAt;
                ask.touched = false;
                delete draft.editedAt[ask.doc];
                storeDraft();
                paintAsk(ask);
            }, function (err) {
                if (err && err.code === 'unavailable' && attempt === 1) {
                    setTimeout(function () { write(2); }, 400 + Math.random() * 800);
                } else {
                    saveFailed(ask, err);
                }
            });
        }
        write(1);
    }

    // ---------------------------------------------------------- copy as text

    function answersAsText() {
        var lines = ['Answer screen try-out: my answers', 'Copied ' + new Date().toISOString(), ''];
        ASKS.forEach(function (ask) {
            lines.push(ask.heading);
            ask.fields.forEach(function (field) {
                var value = readField(field);
                if (field.describe && value) value = describeChoice(field, value);
                value = value.trim();
                if (value.indexOf('\n') >= 0) {
                    lines.push('- ' + field.label + ':');
                    value.split('\n').forEach(function (line) { lines.push('    ' + line); });
                } else {
                    lines.push('- ' + field.label + ': ' + (value || '(no answer)'));
                }
            });
            lines.push('');
        });
        return lines.join('\n');
    }

    function showForCopying(text, message) {
        var box = byId('copy-box');
        var area = byId('copy-text');
        box.hidden = false;
        area.value = text;
        area.focus();
        area.select();
        var copied = false;
        try { copied = document.execCommand('copy'); } catch (e) { copied = false; }
        byId('copy-msg').textContent = copied
            ? 'Copied. Paste it to Claude.'
            : message;
    }

    byId('copy-answers').addEventListener('click', function () {
        var text = answersAsText();
        var fallback = 'Copying was blocked. The text is selected below: copy it from there and paste it to Claude.';
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(function () {
                byId('copy-msg').textContent = 'Copied. Paste it to Claude.';
            }, function () {
                showForCopying(text, fallback);
            });
        } else {
            showForCopying(text, fallback);
        }
    });

    // ----------------------------------------------------------------- status

    var STATE_WORDS = {'met': 'Met', 'in-progress': 'In progress', 'not-met': 'Not met'};

    function el(tag, className, text) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function paintStatus(status) {
        if (!status || typeof status !== 'object') return;
        byId('status-summary').textContent = typeof status.summary === 'string' ? status.summary : '';

        var facts = byId('status-facts');
        facts.replaceChildren();
        (Array.isArray(status.facts) ? status.facts : []).forEach(function (fact) {
            facts.appendChild(el('dt', '', String(fact.label)));
            var value = el('dd');
            if (typeof fact.url === 'string' && fact.url.indexOf('https://') === 0) {
                var link = el('a', '', String(fact.value));
                link.href = fact.url;
                value.appendChild(link);
            } else {
                value.textContent = String(fact.value);
            }
            facts.appendChild(value);
        });

        var targets = byId('status-targets');
        targets.replaceChildren();
        (Array.isArray(status.targets) ? status.targets : []).forEach(function (target) {
            var state = STATE_WORDS[target.state] ? target.state : 'in-progress';
            var item = el('li', 'target');
            var pill = el('span', 'pill', STATE_WORDS[state]);
            pill.setAttribute('data-state', state);
            item.appendChild(pill);
            item.appendChild(el('p', 'target-name', String(target.name)));
            if (target.detail) item.appendChild(el('p', 'target-detail', String(target.detail)));
            if (target.caveat) item.appendChild(el('p', 'target-caveat', String(target.caveat)));
            targets.appendChild(item);
        });

        var limits = byId('status-limits');
        limits.replaceChildren();
        (Array.isArray(status.limits) ? status.limits : []).forEach(function (limit) {
            limits.appendChild(el('li', '', String(limit)));
        });

        var updated = new Date(status.updated);
        byId('status-updated').textContent = isNaN(updated) ? '' : 'Status last updated '
            + updated.toLocaleString('en-GB', {day: 'numeric', month: 'long', year: 'numeric', hour: '2-digit', minute: '2-digit'})
            + '.';
    }

    function startStatus() {
        var embedded = byId('tryit-status').textContent;
        try { paintStatus(JSON.parse(embedded)); } catch (e) { /* a broken copy: wait for the file */ }
        // status.json sits beside the page, so it can be republished on its own.
        if (!window.fetch || location.protocol === 'file:') return;
        fetch('status.json', {cache: 'no-store'}).then(function (response) {
            return response.ok ? response.text() : null;
        }).then(function (text) {
            if (text && text.trim() !== embedded.trim()) paintStatus(JSON.parse(text));
        }).catch(function () { /* the embedded copy stays */ });
    }

    function paintBuild() {
        try {
            var build = JSON.parse(byId('tryit-data').textContent).build;
            var at = new Date(build.at);
            byId('build-info').textContent = 'Demo built from commit ' + build.commit + ' on '
                + at.toLocaleDateString('en-GB', {day: 'numeric', month: 'long', year: 'numeric'}) + '.';
        } catch (e) { /* leave it empty */ }
    }

    // ------------------------------------------------------------------ start

    loadDraft();
    ASKS.forEach(function (ask) {
        var stored = draft.values[ask.doc];
        if (stored) fillAsk(ask, tidy(ask, stored));
        if (ask.row) {
            ask.reopen.addEventListener('click', function () {
                var open = ask.form.hidden;
                // Nothing to load the answer from: start from the decision itself.
                if (open && dbState === 'unavailable' && !ask.saved && ask.decided && isBlank(readAsk(ask))) {
                    fillAsk(ask, ask.decided);
                }
                setOpen(ask, open);
                paintAsk(ask);
            });
        }
        ask.form.addEventListener('input', function () { onEdit(ask); });
        ask.form.addEventListener('change', function () { onEdit(ask); });
        ask.form.addEventListener('submit', function (evt) {
            evt.preventDefault();
            save(ask);
        });
    });
    startStatus();
    paintBuild();
    paintAll();
    connect();

    window.TryItAsks = {answersAsText: answersAsText};
})();

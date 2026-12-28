// Organiser page for the question bank: browse, pick, export, and tell Claude what you want.
// Data files beside the page: bank.json (questions), shortlist.json, status.json.
// What the organiser does is kept in the artifact's database (when available) and in this browser.

const $ = (id) => document.getElementById(id);
const VIEWS = ["shortlist", "browse", "quiz", "needs", "method"];
const NEED_FIELDS = ["n-past", "n-favour", "n-avoid", "n-host", "n-host-name", "n-home", "n-home-note", "n-log", "n-else"];
const PAGE_SIZE = 40;
const LOCAL_KEY = "quiz-bank-organiser-v1";

const state = {
  bank: [],
  byId: new Map(),
  shortlist: [],
  status: {},
  picks: [],
  feedback: {}, // id -> {verdict: "reject" | "", note: ""}
  needs: {},
  code: "pydata-2027-01",
  hideAnswers: false,
  revealed: new Set(),
  shown: PAGE_SIZE,
  filters: { search: "", theme: "all", status: "verified", kind: "all", sort: "id" },
};

// ---------- small helpers ----------

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

// The quiz's mini-markup: *italic*, `code`, <br>, \* for a literal asterisk. Built with DOM nodes only.
function markup(target, text) {
  target.textContent = "";
  const pattern = /(`[^`]*`|\*[^*]+\*|<br>|\\\*)/g;
  for (const part of String(text || "").split(pattern)) {
    if (!part) continue;
    if (part === "<br>") target.append(el("br"));
    else if (part === "\\*") target.append("*");
    else if (part.startsWith("`") && part.endsWith("`") && part.length > 1) target.append(el("code", { text: part.slice(1, -1) }));
    else if (part.startsWith("*") && part.endsWith("*") && part.length > 2) target.append(el("em", { text: part.slice(1, -1) }));
    else target.append(part);
  }
}

function fmt(value) {
  if (value === null || value === undefined || !Number.isFinite(value)) return "?";
  const abs = Math.abs(value);
  if (abs !== 0 && (abs >= 1e15 || abs < 1e-4)) return value.toExponential(3);
  const text = Number(value.toPrecision(10)).toString();
  const [whole, frac] = text.split(".");
  const grouped = abs >= 10000 ? whole.replace(/\B(?=(\d{3})+(?!\d))/g, "\u202f") : whole;
  return frac ? `${grouped}.${frac}` : grouped;
}

function plain(value) {
  return Number(value.toPrecision(10)).toString();
}

// Log-normal questions are answered with a best guess and a "times or divide by" factor. Their
// Sigma and Scale are such factors too. Data built before the field existed is all normal.
const isLog = (q) => q.distribution === "lognormal";
const estimateText = (q, mu, sigma) => `${fmt(mu)} ${isLog(q) ? "×÷" : "±"} ${fmt(sigma)}`;
const scaleText = (q) => `${isLog(q) ? "×÷ " : ""}${plain(q.scale)}`;

const FLAG_LABEL = {
  surprising: "panel was confidently wrong",
  wide: "guesses span a wide range",
  sharp: "an expert can nail it",
  small: "small numbers: check the unit",
  narrow: "factor close to 1: ± would do",
};
const FLAG_HELP = {
  wide: "A ± answer fits badly here. If the answer can only be positive, ask Claude to make it a times-or-divide-by question.",
  narrow: "A well-informed player is sure to within a factor of 1.5. Ask Claude to make it an ordinary ± question.",
};

const STATUS_LABEL = { verified: "Passed independent check", draft: "Not checked yet", failed: "Failed the check" };

// ---------- persistence ----------

const store = { db: null, loaded: false, dirty: new Set(), timers: {}, busy: {} };

function saveLocal() {
  try {
    localStorage.setItem(LOCAL_KEY, JSON.stringify({ picks: state.picks, feedback: state.feedback, needs: state.needs, code: state.code }));
  } catch { /* storage may be unavailable */ }
}

function loadLocal() {
  try {
    return JSON.parse(localStorage.getItem(LOCAL_KEY) || "null") || {};
  } catch {
    return {};
  }
}

function docBody(name) {
  if (name === "picks") return { ids: state.picks, code: state.code, updatedAt: new Date().toISOString() };
  if (name === "needs") return { ...state.needs, updatedAt: new Date().toISOString() };
  return null;
}

// One write at a time per document, a moment after the last change.
function queueSave(name, path, body) {
  saveLocal();
  if (!store.db || !store.loaded) {
    store.dirty.add(name);
    return;
  }
  clearTimeout(store.timers[name]);
  store.timers[name] = setTimeout(async () => {
    if (store.busy[name]) return queueSave(name, path, body);
    store.busy[name] = true;
    try {
      await store.db.doc(path).set(typeof body === "function" ? body() : body);
      note("");
    } catch (error) {
      note(error?.code === "quota_exceeded" ? "The page's storage is full: changes are kept in this browser only." : "Could not save to the page: changes are kept in this browser only.");
    } finally {
      store.busy[name] = false;
    }
  }, 700);
}

const savePicks = () => queueSave("picks", "organiser/picks", () => docBody("picks"));
const saveNeeds = () => queueSave("needs", "organiser/needs", () => docBody("needs"));
function saveFeedback(id) {
  const entry = state.feedback[id] || {};
  queueSave(`fb-${id}`, `feedback/${id}`, () => ({ verdict: entry.verdict || "", note: entry.note || "", question: state.byId.get(id)?.question || "", updatedAt: new Date().toISOString() }));
}

function note(text) {
  $("store-note").textContent = text;
  $("store-note").hidden = !text;
}

async function connectStore() {
  const local = { picks: [...state.picks], feedback: { ...state.feedback }, needs: { ...state.needs } };
  let timer = setTimeout(() => note("Saved picks have not loaded yet. Changes are kept in this browser for now."), 10000);
  let db = null;
  try {
    db = await window.claude?.use?.("db");
  } catch { db = null; }
  if (!db) {
    clearTimeout(timer);
    note("This view cannot save to the page. Your picks and answers are kept in this browser only.");
    return;
  }
  store.db = db;
  try {
    const [picks, needs, feedback] = await Promise.all([
      db.doc("organiser/picks").get(),
      db.doc("organiser/needs").get(),
      db.collection("feedback").get(),
    ]);
    clearTimeout(timer);
    note("");
    const editedPicks = store.dirty.has("picks");
    const editedNeeds = store.dirty.has("needs");
    if (picks.exists) {
      const remote = picks.data();
      const ids = Array.isArray(remote.ids) ? remote.ids.filter((id) => typeof id === "string") : [];
      state.picks = editedPicks ? [...new Set([...ids, ...local.picks])] : ids;
      if (typeof remote.code === "string" && remote.code) state.code = remote.code;
    }
    if (needs.exists) state.needs = editedNeeds ? { ...needs.data(), ...local.needs } : { ...needs.data() };
    for (const snap of feedback.docs) {
      const data = snap.data() || {};
      if (!store.dirty.has(`fb-${snap.id}`)) state.feedback[snap.id] = { verdict: String(data.verdict || ""), note: String(data.note || "") };
    }
    store.loaded = true;
    const pending = [...store.dirty];
    store.dirty.clear();
    if (pending.includes("picks") || (!picks.exists && state.picks.length)) savePicks();
    if (pending.includes("needs") || (!needs.exists && Object.keys(state.needs).length)) saveNeeds();
    for (const name of pending) if (name.startsWith("fb-")) saveFeedback(name.slice(3));
    saveLocal();
    fillNeeds();
    render();
  } catch {
    clearTimeout(timer);
    note("Saved picks could not be loaded. Changes are kept in this browser only.");
  }
}

// ---------- cards ----------

function roomBars(q) {
  const wrap = document.createDocumentFragment();
  if (!q.room) return wrap;
  for (const [key, label] of [["well-informed", "informed"], ["typical", "typical"], ["guessing", "guessing"]]) {
    const points = q.room[key];
    if (typeof points !== "number") continue;
    const bar = el("i");
    bar.style.width = `${Math.max(0, Math.min(100, points))}%`;
    wrap.append(el("span", { class: `who ${label}` }, el("span", { text: `${label} ${Math.round(points)}` }), el("span", { class: "track" }, bar)));
  }
  return wrap;
}

function detailRows(q) {
  const rows = [];
  const add = (term, value, mono = false) => {
    if (value === null || value === undefined || value === "") return;
    const dd = el("dd", mono ? { class: "mono" } : {});
    const text = String(value);
    const link = text.match(/^https:\/\/\S+/);
    if (link) {
      dd.append(el("a", { href: link[0], target: "_blank", rel: "noopener", text: link[0] }), text.slice(link[0].length));
    } else dd.textContent = text;
    rows.push(el("dt", { text: term }), dd);
  };
  add("Source", q.source);
  add("Evidence", q.evidence, true);
  if (q.as_of) add("Value read on", q.as_of);
  if (q.fetch) add("Fetch script", `${q.fetch} (prints today's answer)`);
  if (q.tolerance) add("Tolerance", `±${plain(q.tolerance)}`);
  for (const check of q.checks || []) {
    const got = check.answer === null || check.answer === undefined ? "no number" : fmt(check.answer);
    add(`Check ${check.round}`, `${check.outcome}: independent answer ${got}. ${check.source || ""}`);
    if (check.ambiguity) add("Ambiguity raised", check.ambiguity);
    if (check.wording) add("Wording note", check.wording);
  }
  if (q.panel?.length) add("Blind estimates", q.panel.map(([mu, sigma]) => estimateText(q, mu, sigma)).join("   "), true);
  if (q.sigma) add(...(isLog(q) ? ["Informed factor", `×÷ ${plain(q.sigma)}`] : ["Informed sigma", `${plain(q.sigma)} ${q.unit}`]));
  add("Writer's notes", q.notes);
  return rows;
}

function card(q, why) {
  const node = $("card-template").content.firstElementChild.cloneNode(true);
  const picked = state.picks.includes(q.id);
  const fb = state.feedback[q.id] || {};
  node.dataset.id = q.id;
  node.classList.toggle("picked", picked);
  node.classList.toggle("rejected", fb.verdict === "reject");
  node.querySelector(".qid").textContent = q.id;
  node.querySelector(".theme").textContent = q.theme;
  node.querySelector(".kind").textContent = q.kind;
  if (isLog(q)) node.querySelector(".kind").after(el("span", { class: "chip log", text: "×÷ times or divide by", title: "Log-normal: players answer with a best guess and a factor" }));
  const pill = node.querySelector(".pill");
  pill.textContent = STATUS_LABEL[q.status] || q.status;
  pill.classList.add(q.status);
  const flags = node.querySelector(".flags");
  if (q.fetch) flags.append(el("span", { text: "live answer", title: "The answer changes over time; a fetch script prints today's value" }));
  if (q.fun) flags.append(el("span", { text: `appeal ${q.fun.toFixed(1)} of 5`, title: "How much the simulated players said they would enjoy this question" }));
  for (const flag of q.flags || []) {
    flags.append(el("span", { text: FLAG_LABEL[flag] || flag, ...(FLAG_HELP[flag] ? { title: FLAG_HELP[flag] } : {}) }));
  }
  const intro = node.querySelector(".intro");
  if (q.intro) markup(intro, q.intro); else intro.remove();
  markup(node.querySelector(".question"), q.question);
  const whyNode = node.querySelector(".why");
  if (why) whyNode.textContent = why; else whyNode.remove();

  const answer = node.querySelector(".answer");
  answer.querySelector(".value").textContent = fmt(q.answer);
  answer.querySelector(".unit").textContent = q.unit;
  answer.classList.toggle("masked", state.hideAnswers && !state.revealed.has(q.id));
  const scale = node.querySelector(".scale");
  scale.append(isLog(q) ? "Scale factor " : "Scale ", el("b", { text: scaleText(q) }), q.scaled ? "" : " (writer's guess, room not run yet)");
  node.querySelector(".room").append(roomBars(q));
  markup(node.querySelector(".factoid"), q.factoid);
  node.querySelector("dl.detail").append(...detailRows(q));

  const pick = node.querySelector(".pick");
  pick.textContent = picked ? "In your quiz: remove" : "Add to your quiz";
  pick.classList.toggle("on", picked);
  const reject = node.querySelector(".reject");
  reject.setAttribute("aria-pressed", fb.verdict === "reject" ? "true" : "false");
  const noteInput = node.querySelector(".note");
  noteInput.id = `note-${q.id}`;
  noteInput.value = fb.note || "";
  noteInput.setAttribute("aria-label", `Note for Claude about ${q.id}`);
  return node;
}

function refreshCard(id) {
  const q = state.byId.get(id);
  if (!q) return;
  for (const old of document.querySelectorAll(`.card[data-id="${CSS.escape(id)}"]`)) {
    const why = old.querySelector(".why")?.textContent || "";
    const open = old.querySelector("details")?.open;
    const fresh = card(q, why);
    if (open) fresh.querySelector("details").open = true;
    old.replaceWith(fresh);
  }
}

// ---------- views ----------

function filtered() {
  const f = state.filters;
  const words = f.search.toLowerCase().split(/\s+/).filter(Boolean);
  const rows = state.bank.filter((q) => {
    if (f.theme !== "all" && q.theme !== f.theme) return false;
    if (f.status !== "all" && q.status !== f.status) return false;
    if (f.kind === "live" ? !q.fetch : f.kind === "lognormal" ? !isLog(q) : f.kind !== "all" && q.kind !== f.kind) return false;
    if (!words.length) return true;
    const hay = `${q.id} ${q.question} ${q.intro} ${q.factoid} ${q.source} ${q.unit}`.toLowerCase();
    return words.every((word) => hay.includes(word));
  });
  if (f.sort === "fun") rows.sort((a, b) => (b.fun || 0) - (a.fun || 0));
  if (f.sort === "short") rows.sort((a, b) => a.question.length + a.intro.length - b.question.length - b.intro.length);
  if (f.sort === "spread") {
    const spread = (q) => (q.room ? q.room["well-informed"] - q.room.guessing : -1);
    rows.sort((a, b) => spread(b) - spread(a));
  }
  return rows;
}

function renderBrowse() {
  const rows = filtered();
  const list = $("browse-list");
  list.textContent = "";
  for (const q of rows.slice(0, state.shown)) list.append(card(q));
  $("result-count").textContent = rows.length ? `${rows.length} question${rows.length === 1 ? "" : "s"}` : "No questions match. Try another status or clear the search.";
  $("more").hidden = rows.length <= state.shown;
}

function renderShortlist() {
  const list = $("shortlist-list");
  list.textContent = "";
  const items = state.shortlist.filter((item) => state.byId.has(item.id));
  $("shortlist-lede").textContent = items.length
    ? `${items.length} questions chosen for variety, fun and a clean fact-check. Pick about 10. Every one passed the independent check; the note under each question says why it is here.`
    : "The shortlist is drawn up once enough questions have passed the independent check. Until then, browse all questions.";
  for (const item of items) list.append(card(state.byId.get(item.id), item.why));
}

function quizText() {
  const notes = $("with-notes").checked;
  const blocks = [];
  for (const id of state.picks) {
    const q = state.byId.get(id);
    if (!q) continue;
    const lines = [];
    if (q.intro) lines.push(`Intro: ${q.intro}`);
    lines.push(`Question: ${q.question}`, `Answer: ${plain(q.answer)}`, `Unit: ${q.unit}`);
    if (isLog(q)) lines.push("Distribution: lognormal");
    lines.push(`Scale: ${plain(q.scale)}`, `Factoid: ${q.factoid}`);
    if (notes) {
      lines.push(`Id: ${q.id}`, `Source: ${q.source}`);
      if (q.sigma) lines.push(`Sigma: ${plain(q.sigma)}`);
      if (q.as_of) lines.push(`As-Of: ${q.as_of}`);
      if (q.tolerance) lines.push(`Tolerance: ${plain(q.tolerance)}`);
    }
    if (q.fetch) {
      if (!notes && q.tolerance) lines.push(`Tolerance: ${plain(q.tolerance)}`);
      lines.push(`Fetch: ${q.fetch}`);
    }
    blocks.push(lines.join("\n"));
  }
  return blocks.join("\n\n") + "\n";
}

function renderQuiz() {
  const list = $("quiz-list");
  list.textContent = "";
  const picks = state.picks.filter((id) => state.byId.has(id));
  $("pick-count").textContent = String(picks.length);
  $("quiz-lede").textContent = picks.length
    ? `${picks.length} question${picks.length === 1 ? "" : "s"} in running order. A night is usually about 10.`
    : "Nothing picked yet. Add questions from the shortlist or from all questions; they appear here in running order.";
  $("export").hidden = !picks.length;
  picks.forEach((id, index) => {
    const q = state.byId.get(id);
    const title = el("div", { class: "t" });
    markup(title, q.question);
    const sub = el("div", { class: "s", text: `${q.id} · ${fmt(q.answer)} ${q.unit} · Scale ${scaleText(q)}${isLog(q) ? " · times or divide by" : ""}${q.fetch ? " · live answer" : ""}${q.status === "verified" ? "" : " · NOT VERIFIED"}` });
    const ops = el("div", { class: "ops" },
      el("button", { type: "button", class: "btn", "data-op": "up", "data-id": id, "aria-label": "Move earlier", text: "↑", ...(index === 0 ? { disabled: "" } : {}) }),
      el("button", { type: "button", class: "btn", "data-op": "down", "data-id": id, "aria-label": "Move later", text: "↓", ...(index === picks.length - 1 ? { disabled: "" } : {}) }),
      el("button", { type: "button", class: "btn", "data-op": "remove", "data-id": id, "aria-label": "Remove from quiz", text: "✕" }));
    list.append(el("li", {}, el("div", {}, title, sub), ops));
  });
  $("export-text").textContent = picks.length ? quizText() : "";
  $("quiz-code").value = state.code;
  for (const span of document.querySelectorAll(".code-slug")) span.textContent = state.code;
  const live = picks.filter((id) => state.byId.get(id).fetch);
  $("live-step").hidden = !live.length;
  if (live.length) {
    $("live-text").textContent = `${live.length} of your picks (${live.join(", ")}) have answers that change over time. Save their fetch scripts into quizzes/fetch/ (next to quizfetch.py), then run just check-quiz ${state.code} --fetch --update to write today's answers into the file.`;
  }
}

function renderTally() {
  const counts = { verified: 0, draft: 0, failed: 0 };
  for (const q of state.bank) counts[q.status] = (counts[q.status] || 0) + 1;
  const target = state.status.target || 350;
  const tally = $("tally");
  tally.textContent = "";
  const bar = el("i");
  bar.style.width = `${Math.min(100, (100 * counts.verified) / target)}%`;
  tally.append(
    el("span", {}, el("b", { text: String(counts.verified) }), ` passed the independent check (target ${target})`),
    el("span", {}, el("b", { text: String(state.bank.length) }), " written"),
    el("span", {}, el("b", { text: String(counts.failed) }), " failed"),
    el("span", { class: "bar", role: "img", "aria-label": `${counts.verified} of ${target} verified` }, bar));
}

function renderMethod() {
  const body = $("method-body");
  body.textContent = "";
  const p = (text) => el("p", { text });
  body.append(
    p(state.status.summary || "The bank is being built."),
    el("h2", { text: "Three separate agents per question" }),
    el("ul", {},
      el("li", { text: "A writer drafts the question and must read the answer from a source it opens, or compute it with code it runs. Memory is not allowed as a source." }),
      el("li", { text: "A checker sees only the text that goes on the projector. It has to reproduce the number from a primary source it finds itself, and report any second reading that gives a different number. A question passes only if the two numbers agree and no ambiguity is raised." }),
      el("li", { text: "A panel of simulated players answers blind, as a well-informed person in the room would in 30 seconds: with a mean and a sigma, or on a times-or-divide-by question with a best guess and a factor. Their misses and stated uncertainty give the informed sigma, or the informed factor." })),
    el("h2", { text: "How Scale is set" }),
    p("A simulated room of well-informed, typical and guessing players plays each question. Scale is the round number that gives the median well-informed player about 75 points, inside the 60 to 90 band. The three small bars on each card show the median score of each kind of player. This is a first Scale: a real room will tell more."),
    p("Questions whose sensible guesses run from, say, thousands to millions are marked ×÷ times or divide by. They are scored on the log scale: ten times too high costs the same as ten times too low. Their Scale is a factor as well, chosen for the same 75 points."),
    el("h2", { text: "What a failed question means" }),
    p("The checker got a different number, could not find a source, or found a second defensible reading. Failed questions are reworded or corrected and checked again by a fresh checker, or dropped."));
  const themes = new Map();
  for (const q of state.bank) {
    const row = themes.get(q.theme) || { verified: 0, draft: 0, failed: 0, live: 0 };
    row[q.status] += 1;
    if (q.fetch) row.live += 1;
    themes.set(q.theme, row);
  }
  const table = el("table", {}, el("thead", {}, el("tr", {}, ...["Theme", "Passed", "Not checked", "Failed", "Live answers"].map((h) => el("th", { text: h })))));
  const tbody = el("tbody");
  for (const [theme, row] of [...themes].sort()) {
    tbody.append(el("tr", {}, el("td", { text: theme }), ...[row.verified, row.draft, row.failed, row.live].map((n) => el("td", { text: String(n) }))));
  }
  table.append(tbody);
  body.append(el("h2", { text: "By theme" }), el("div", { class: "scroll" }, table));
  if (state.status.updated) body.append(p(`Last updated ${state.status.updated}.`));
}

function renderNeedStatus() {
  const items = state.status.requests || [];
  $("need-status-box").hidden = !items.length;
  const list = el("ul");
  for (const item of items) list.append(el("li", { text: item }));
  $("need-status").replaceChildren(list);
}

function fillNeeds() {
  for (const id of NEED_FIELDS) {
    const field = $(id);
    if (document.activeElement !== field && typeof state.needs[id] === "string") field.value = state.needs[id];
  }
}

function currentView() {
  const name = location.hash.slice(1);
  if (VIEWS.includes(name)) return name;
  return state.shortlist.length ? "shortlist" : "browse";
}

function render() {
  const view = currentView();
  for (const name of VIEWS) $(`view-${name}`).hidden = name !== view;
  for (const tab of document.querySelectorAll(".tabs a")) {
    if (tab.dataset.view === view) tab.setAttribute("aria-current", "page"); else tab.removeAttribute("aria-current");
  }
  renderTally();
  $("pick-count").textContent = String(state.picks.filter((id) => state.byId.has(id)).length);
  if (view === "shortlist") renderShortlist();
  if (view === "browse") renderBrowse();
  if (view === "quiz") renderQuiz();
  if (view === "needs") renderNeedStatus();
  if (view === "method") renderMethod();
}

// ---------- events ----------

function togglePick(id) {
  state.picks = state.picks.includes(id) ? state.picks.filter((other) => other !== id) : [...state.picks, id];
  savePicks();
  refreshCard(id);
  $("pick-count").textContent = String(state.picks.length);
}

function wire() {
  addEventListener("hashchange", () => { state.shown = PAGE_SIZE; render(); scrollTo(0, 0); });

  document.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    const cardNode = button.closest(".card");
    if (cardNode) {
      const id = cardNode.dataset.id;
      if (button.classList.contains("pick")) togglePick(id);
      else if (button.classList.contains("reject")) {
        const entry = state.feedback[id] || (state.feedback[id] = { verdict: "", note: "" });
        entry.verdict = entry.verdict === "reject" ? "" : "reject";
        saveFeedback(id);
        refreshCard(id);
      } else if (button.classList.contains("answer") && state.hideAnswers) {
        if (state.revealed.has(id)) state.revealed.delete(id); else state.revealed.add(id);
        button.classList.toggle("masked", !state.revealed.has(id));
      }
      return;
    }
    const op = button.dataset.op;
    if (op) {
      const id = button.dataset.id;
      const index = state.picks.indexOf(id);
      if (op === "remove") state.picks.splice(index, 1);
      const swap = op === "up" ? index - 1 : index + 1;
      if ((op === "up" || op === "down") && swap >= 0 && swap < state.picks.length) {
        [state.picks[index], state.picks[swap]] = [state.picks[swap], state.picks[index]];
      }
      savePicks();
      renderQuiz();
    }
  });

  document.addEventListener("input", (event) => {
    const target = event.target;
    if (target.classList.contains("note")) {
      const id = target.closest(".card").dataset.id;
      const entry = state.feedback[id] || (state.feedback[id] = { verdict: "", note: "" });
      entry.note = target.value;
      saveFeedback(id);
    } else if (NEED_FIELDS.includes(target.id)) {
      state.needs[target.id] = target.value;
      saveNeeds();
      $("needs-status").textContent = store.db && store.loaded ? "Saved to this page." : "Kept in this browser.";
    }
  });

  $("needs-form").addEventListener("submit", (event) => event.preventDefault());
  $("hide-answers").addEventListener("change", (event) => { state.hideAnswers = event.target.checked; state.revealed.clear(); render(); });
  $("f-search").addEventListener("input", (event) => { state.filters.search = event.target.value; state.shown = PAGE_SIZE; renderBrowse(); });
  for (const [id, key] of [["f-theme", "theme"], ["f-status", "status"], ["f-kind", "kind"], ["f-sort", "sort"]]) {
    $(id).addEventListener("change", (event) => { state.filters[key] = event.target.value; state.shown = PAGE_SIZE; renderBrowse(); });
  }
  $("more").addEventListener("click", () => { state.shown += PAGE_SIZE; renderBrowse(); });
  $("with-notes").addEventListener("change", renderQuiz);
  $("quiz-code").addEventListener("change", (event) => {
    const code = event.target.value.trim().toLowerCase();
    if (/^[a-z0-9_-]{1,64}$/.test(code)) { state.code = code; savePicks(); }
    renderQuiz();
  });

  $("copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(quizText());
      $("export-status").textContent = "Copied.";
    } catch {
      const range = document.createRange();
      range.selectNodeContents($("export-text"));
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      $("export-status").textContent = "Copying is blocked here. The text is selected: press Ctrl+C or ⌘C.";
    }
  });

  $("save-fetch").addEventListener("click", async () => {
    const status = $("fetch-status");
    let downloads = null;
    try { downloads = await window.claude?.use?.("downloads"); } catch { downloads = null; }
    if (!downloads) { status.textContent = "Downloads are not available in this view."; return; }
    const scripts = state.picks.map((id) => state.byId.get(id)).filter((q) => q?.fetch && q.fetch_code);
    let saved = 0;
    try {
      for (const q of scripts) {
        await downloads.save({ filename: q.fetch.split("/").pop(), data: q.fetch_code });
        saved += 1;
      }
      status.textContent = `Saved ${saved} script${saved === 1 ? "" : "s"}.`;
    } catch (error) {
      status.textContent = error?.code === "declined" ? `Stopped after ${saved}.` : `Saved ${saved}; the next one did not go through.`;
    }
  });

  $("download").addEventListener("click", async () => {
    const status = $("export-status");
    let downloads = null;
    try { downloads = await window.claude?.use?.("downloads"); } catch { downloads = null; }
    if (!downloads) { status.textContent = "Downloads are not available in this view. Use Copy instead."; return; }
    try {
      await downloads.save({ filename: `${state.code}.txt`, data: quizText() });
      status.textContent = `Saved ${state.code}.txt.`;
    } catch (error) {
      status.textContent = error?.code === "declined" ? "Download cancelled." : "The download did not go through. Use Copy instead.";
    }
  });
}

// ---------- boot ----------

async function loadJson(name, fallback) {
  try {
    const response = await fetch(name, { cache: "no-store" });
    if (!response.ok) throw new Error(String(response.status));
    return await response.json();
  } catch {
    return fallback;
  }
}

async function start(saved = {}) {
  const local = loadLocal();
  state.picks = Array.isArray(local.picks) ? local.picks : [];
  state.feedback = local.feedback && typeof local.feedback === "object" ? local.feedback : {};
  state.needs = local.needs && typeof local.needs === "object" ? local.needs : {};
  if (typeof local.code === "string" && local.code) state.code = local.code;
  if (saved.filters) Object.assign(state.filters, saved.filters);
  if (typeof saved.hideAnswers === "boolean") state.hideAnswers = saved.hideAnswers;

  const [bank, shortlist, status] = await Promise.all([loadJson("bank.json", null), loadJson("shortlist.json", []), loadJson("status.json", {})]);
  if (!bank) {
    note("The question file did not load. Reload the page; if it keeps failing, tell Claude.");
    return;
  }
  state.bank = bank;
  state.byId = new Map(bank.map((q) => [q.id, q]));
  state.shortlist = Array.isArray(shortlist) ? shortlist : [];
  state.status = status || {};

  const themes = [...new Set(bank.map((q) => q.theme))].sort();
  $("f-theme").replaceChildren(el("option", { value: "all", text: "All themes" }), ...themes.map((theme) => el("option", { value: theme, text: theme })));
  $("f-search").value = state.filters.search;
  $("f-theme").value = themes.includes(state.filters.theme) ? state.filters.theme : (state.filters.theme = "all");
  $("f-status").value = state.filters.status;
  $("f-kind").value = state.filters.kind;
  $("f-sort").value = state.filters.sort;
  $("hide-answers").checked = state.hideAnswers;

  wire();
  fillNeeds();
  render();
  window.claude?.hot?.snapshot?.(() => ({ filters: state.filters, hideAnswers: state.hideAnswers }));
  connectStore();
}

if (window.claude?.hot?.ready) window.claude.hot.ready(start);
else start(window.claude?.hot?.data ?? {});

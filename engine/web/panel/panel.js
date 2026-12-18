// The control panel. Plain JavaScript, no framework, no build step.
//
// Four ideas hold it together:
// 1. h(tag, props, ...children) builds DOM nodes. Strings become TEXT nodes, so anything
//    from the API (brand names, model replies, client notes) is shown, never run. There
//    is no innerHTML anywhere in this file.
// 2. api(path, options) is the one way to talk to the server: JSON in and out, and any
//    error becomes a calm toast with the server's own message (e.g. the 403 safety rule).
// 3. Hash routing: #/ask, #/reports ... The part after # never reaches the server, so
//    /panel#/ask opens straight on Agent Zero without any server-side routes.
// 4. Every number comes from /api. When there is no data, the screen says so.
"use strict";

// ---------- DOM helpers ----------
const $ = (id) => document.getElementById(id);

function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "value") el.value = value;
    else el.setAttribute(key, value === true ? "" : String(value));
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function fill(el, ...children) {
  el.replaceChildren();
  return append(el, children);
}

// ---------- formatting ----------
const AGENT_LABELS = {
  agent_zero: "Agent Zero", content: "Content", research: "Research",
  competitor: "Competitor", seo: "SEO", crm: "CRM",
};
const label = (name) => AGENT_LABELS[name] || name;

function money(value) {
  if (value === null || value === undefined) return "—";
  return "$" + value.toFixed(value !== 0 && Math.abs(value) < 0.01 ? 4 : 2);
}

function ago(iso) {
  if (!iso) return "Never";
  const then = new Date(iso);
  const s = (Date.now() - then.getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return Math.floor(s / 60) + " min ago";
  if (s < 86400) return Math.floor(s / 3600) + " h ago";
  if (s < 172800) return "yesterday";
  return then.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

const day = (iso) =>
  iso ? new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "—";

// ---------- toast and api ----------
let toastTimer;
function toast(message, kind = "error") {
  const el = $("toast");
  el.className = "toast" + (kind === "info" ? " info" : "");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 6000);
}

function errorText(data, status) {
  const detail = data && data.detail;
  if (typeof detail === "string") return detail;
  if (detail && detail.message) {
    const errors = (detail.errors || []).slice(0, 3).join(" · ");
    return errors ? detail.message + " " + errors : detail.message;
  }
  if (Array.isArray(detail) && detail.length) {
    // FastAPI's own validation errors (422): [{loc: [...], msg: "..."}]
    return detail.map((d) => (d.loc ? d.loc[d.loc.length - 1] + ": " : "") + d.msg).join(" · ");
  }
  return status ? "Something went wrong (" + status + "). Please try again." : "The server can't be reached.";
}

async function api(path, { method = "GET", body, query, quiet = false } = {}) {
  const url = new URL(path, location.origin);
  for (const [k, v] of Object.entries(query || {})) url.searchParams.set(k, v);
  let response;
  try {
    response = await fetch(url, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
    });
  } catch {
    const msg = errorText(null, 0);
    if (!quiet) toast(msg);
    throw Object.assign(new Error(msg), { status: 0 });
  }
  let data = null;
  try { data = await response.json(); } catch { /* an empty or non-JSON body */ }
  if (!response.ok) {
    const msg = errorText(data, response.status);
    if (!quiet) toast(msg);
    throw Object.assign(new Error(msg), { status: response.status, data });
  }
  return data;
}

// ---------- state ----------
const state = {
  brands: [],
  brand: null, // the selected brand object {id, name, is_demo}
  running: new Set(), // agents with a request in flight: their card pulses
  gen: 0, // bumped on every brand or screen change, so late answers are dropped
  ask: { messages: [], last: null, prefill: "" },
  knowledge: { file: null, draft: null },
  reports: { selected: null },
  clients: { selected: null, suggestions: {} },
};
const brandQuery = () => ({ brand: state.brand.id });

function resetBrandState() {
  state.ask = { messages: [], last: null, prefill: "" };
  state.knowledge = { file: null, draft: null };
  state.reports = { selected: null };
  state.clients = { selected: null, suggestions: {} };
}

async function track(agent, work) {
  state.running.add(agent);
  try { return await work(); } finally { state.running.delete(agent); }
}

// ---------- brands ----------
async function loadBrands() {
  state.brands = await api("/api/brands");
  const saved = localStorage.getItem("panel.brand");
  state.brand =
    state.brands.find((b) => b.id === saved) ||
    state.brands.find((b) => b.is_demo) ||
    state.brands[0] || null;
  const select = $("brand");
  fill(select, state.brands.map((b) => h("option", { value: b.id }, b.name + (b.is_demo ? "" : " (private)"))));
  if (state.brand) select.value = state.brand.id;
  showBrand();
}

function showBrand() {
  const name = state.brand ? state.brand.name : "No brand yet";
  $("login-brand").textContent = name;
  $("side-brand").textContent = name;
  document.title = "Agents control panel · " + name;
  const demo = state.brand && state.brand.is_demo;
  $("login-note").textContent = !state.brand ? "Add a brand folder under brands/ to begin." :
    demo ? "Demo access · sample data" : "Private brand data";
  $("brand-note").textContent = !state.brand ? "" :
    demo ? "Sample data only" : "Private: runs on the paid provider only";
}

$("brand").addEventListener("change", (e) => {
  state.brand = state.brands.find((b) => b.id === e.target.value);
  localStorage.setItem("panel.brand", state.brand.id);
  resetBrandState();
  showBrand();
  route();
});

// ---------- routing ----------
const SCREENS = ["overview", "ask", "knowledge", "reports", "clients"];

function parseHash() {
  const [path, search] = location.hash.replace(/^#\/?/, "").split("?");
  return { screen: path || "login", params: new URLSearchParams(search || "") };
}

function route() {
  state.gen += 1;
  const { screen, params } = parseHash();
  const isLogin = screen === "login" || !state.brand;
  $("login").hidden = !isLogin;
  $("app").hidden = isLogin;
  if (isLogin) return;
  const current = SCREENS.includes(screen) ? screen : "overview";
  for (const view of document.querySelectorAll("[data-view]")) view.hidden = view.dataset.view !== current;
  for (const link of document.querySelectorAll("#nav a")) {
    if (link.dataset.screen === current) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  loadSpend();
  ({ overview: showOverview, ask: showAsk, knowledge: showKnowledge, reports: showReports, clients: showClients })[current](params);
}

window.addEventListener("hashchange", route);
$("enter").addEventListener("click", () => { location.hash = "#/overview"; });

// The answer to a request started before a brand/screen change is dropped, not drawn.
const stale = (gen) => gen !== state.gen;

// ---------- sidebar spend ----------
async function loadSpend() {
  const gen = state.gen;
  let s;
  try { s = await api("/api/usage/summary", { query: brandQuery(), quiet: true }); } catch { return; }
  if (stale(gen)) return;
  $("spend-value").textContent = s.month_spend_usd === null ? "—" : money(s.month_spend_usd);
  $("spend-budget").textContent =
    "of " + money(s.budget_usd) + " budget" + (s.month_spend_usd === null ? " · nothing logged yet" : "");
  const pct = s.month_spend_usd && s.budget_usd ? Math.min(100, (100 * s.month_spend_usd) / s.budget_usd) : 0;
  $("spend-bar").style.width = pct + "%"; // CSSOM, allowed by the CSP (unlike style="")
}

// ---------- overview ----------
const ACTIONS = {
  agent_zero: ["Ask", "#/ask"], content: ["Ask", "#/ask?route=content"],
  research: ["Open knowledge", "#/knowledge"], competitor: ["Open reports", "#/reports"],
  seo: ["Ask", "#/ask?route=seo"], crm: ["Open clients", "#/clients"],
};

async function showOverview() {
  const gen = state.gen;
  const q = brandQuery();
  let agents, summary, activity;
  try {
    [agents, summary, activity] = await Promise.all([
      api("/api/agents", { query: q }),
      api("/api/usage/summary", { query: q }),
      api("/api/activity", { query: { ...q, limit: 10 } }),
    ]);
  } catch { return; }
  if (stale(gen)) return;

  const pct = (v) => (v === null ? "—" : Math.round(v * 100) + "%");
  const kpis = [
    ["Requests this month", summary.requests ?? "—", summary.requests ? "Through the panel" : "No requests logged yet"],
    ["Brand-check pass rate", pct(summary.brand_check_pass_rate),
      summary.brand_check_pass_rate === null ? "No brand checks yet" : "Of every checked draft"],
    ["Average cost per request", money(summary.avg_cost_usd), summary.avg_cost_usd === null ? "No data yet" : "This month"],
    ["Spend this month", money(summary.month_spend_usd), "of " + money(summary.budget_usd) + " budget"],
  ];
  fill($("kpis"), kpis.map(([name, value, note], i) =>
    h("div", { class: "card kpi rise lift", "data-i": i },
      h("span", { class: "small muted" }, name),
      h("span", { class: "kpi-value" }, value),
      h("span", { class: "small muted" }, note))));

  const month = new Date().toLocaleDateString("en-GB", { month: "short" });
  fill($("agents"), agents.map((a) => {
    const running = state.running.has(a.name);
    const [action, href] = ACTIONS[a.name] || ["Ask", "#/ask"];
    return h("article", { class: "card agent rise lift" },
      h("div", { class: "agent-top" },
        h("div", {}, h("h3", {}, label(a.name)), h("p", {}, a.role)),
        h("span", { class: "badge badge-" + (running ? "running" : a.status) },
          running ? [h("span", { class: "live", "aria-hidden": "true" }), "Running"] :
            a.status === "provisional" ? "Provisional" : "Ready")),
      h("dl", { class: "facts" },
        h("div", {}, h("dt", {}, "Model"), h("dd", {}, a.model)),
        h("div", {}, h("dt", {}, "Last run"), h("dd", {}, ago(a.last_run))),
        h("div", {}, h("dt", {}, "Cost (" + month + ")"), h("dd", {}, money(a.cost_month_usd)))),
      h("div", { class: "row-wrap" }, h("a", { class: "btn btn-line btn-sm", href }, action)));
  }));

  fill($("activity"), activity.length
    ? activity.map((r) => h("li", {},
        h("span", {}, h("strong", {}, label(r.agent)), " ", r.what),
        h("span", { class: "small muted" }, ago(r.time))))
    : h("li", {}, h("p", { class: "empty" }, "No activity yet. Ask Agent Zero something and it will show here.")));
  $("activity").classList.add("activity");
}

// ---------- ask ----------
function showAsk(params) {
  const route = params.get("route");
  if (route && [...$("route").options].some((o) => o.value === route)) $("route").value = route;
  if (state.ask.prefill) { $("ask").value = state.ask.prefill; state.ask.prefill = ""; }
  drawMessages();
  drawTrace();
  $("ask").focus();
}

function drawMessages() {
  const msgs = state.ask.messages;
  fill($("messages"), msgs.length ? msgs.map((m) =>
    h("div", { class: "msg rise" + (m.me ? " me" : "") },
      h("span", { class: "small muted" }, m.who),
      m.typing && h("p", { class: "typing", "aria-label": "Thinking" },
        h("span", { class: "dot" }), h("span", { class: "dot" }), h("span", { class: "dot" })),
      h("p", { class: "pre" }, m.text)))
    : h("p", { class: "muted" }, "No messages yet. Ask about the brand, or ask for work: a caption, research on an organisation, a competitor overview, a follow-up idea."));
}

function drawTrace() {
  const r = state.ask.last;
  if (!r) {
    fill($("trace"), h("div", { class: "card stack-10" },
      h("h2", { class: "h3" }, "Route plan"),
      h("p", { class: "muted" }, "Send a message to see the route plan, every model call and the brand check here.")));
    return;
  }
  const steps = r.plan ? r.plan.steps : [];
  const plan = h("div", { class: "card stack-10" },
    h("h2", { class: "h3" }, "Route plan"),
    h("p", {}, "Kind: ", h("strong", {}, r.kind), ".", r.plan && r.plan.reasoning ? " “" + r.plan.reasoning + "”" : ""),
    steps.length
      ? h("ol", { class: "trace-steps" }, steps.map((s) => h("li", {},
          h("strong", {}, label(s.agent)), h("span", { class: "muted" }, " · " + s.goal),
          s.constraints.length ? [h("br"), h("span", { class: "small muted" }, s.constraints.join(" · "))] : null)))
      : h("p", { class: "small muted" }, r.kind === "clarify" ? "Agent Zero needs more detail first." : "No specialists: Agent Zero answered directly."));

  const calls = h("div", { class: "card stack-10" },
    h("h2", { class: "h3" }, "Model calls"),
    r.calls.length
      ? h("ol", { class: "trace-steps" }, r.calls.map((c) => h("li", {},
          h("strong", {}, label(c.agent)),
          h("br"),
          h("span", { class: "small muted" },
            c.provider + ":" + c.model + " · " + c.input_tokens.toLocaleString("en-GB") + " in / " +
            c.output_tokens.toLocaleString("en-GB") + " out · " + money(c.cost_usd)))))
      : h("p", { class: "small muted" }, "No model was called."));

  const bc = r.brand_check;
  const check = h("div", { class: "card stack-10" },
    h("div", { class: "between" },
      h("h2", { class: "h3" }, "Brand check"),
      bc && h("span", { class: "score" + (bc.passed ? "" : " flagged") }, bc.score + "/100 · " + (bc.passed ? "passed" : "flagged"))),
    bc
      ? h("ul", { class: "rules" }, bc.rules.map((u) => h("li", {},
          h("span", { class: u.passed ? "ok" : "warn", "aria-label": u.passed ? "passed" : "failed" }, u.passed ? "✓" : "!"),
          h("span", {}, u.text + (u.passed ? "" : ": " + u.note)))))
      : h("p", { class: "small muted" }, "No brand check: nothing client-facing was written."),
    h("a", { class: "btn btn-line btn-sm", href: "#/knowledge" }, "Edit brand knowledge"));

  const tokens = r.calls.reduce((n, c) => n + c.input_tokens + c.output_tokens, 0);
  const total = h("div", { class: "soft between" },
    h("span", {}, r.calls.length + " model call" + (r.calls.length === 1 ? "" : "s") + " · " + tokens.toLocaleString("en-GB") + " tokens"),
    h("strong", {}, money(r.total_cost_usd)));
  fill($("trace"), plan, calls, check, total);
}

$("ask-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = $("ask").value.trim();
  if (!message || $("send").disabled) return;
  const routeTo = $("route").value;
  const brand = state.brand.id;
  const msgs = state.ask.messages;
  msgs.push({ who: "You", text: message, me: true });
  const pending = {
    who: "Agent Zero · planning", typing: true,
    text: routeTo === "auto" ? "Choosing specialists" : "Sending straight to " + label(routeTo),
  };
  msgs.push(pending);
  $("ask").value = "";
  $("send").disabled = true;
  drawMessages();
  try {
    const r = await track(routeTo === "auto" ? "agent_zero" : routeTo, () =>
      api("/api/ask", { method: "POST", body: { brand, message, route: routeTo } }));
    const bc = r.brand_check;
    pending.who = "Agent Zero · " + (r.kind === "clarify" ? "needs detail" : r.kind === "answer" ? "answered" :
      bc ? (bc.passed ? "checked" : "flagged") : "routed");
    pending.text = r.reply || "(no reply)";
    if (brand === state.brand.id) state.ask.last = r;
  } catch (err) {
    pending.who = "Agent Zero";
    pending.text = "No answer this time. " + err.message;
  } finally {
    pending.typing = false;
    $("send").disabled = false;
  }
  if (brand === state.brand.id && parseHash().screen === "ask") { drawMessages(); drawTrace(); loadSpend(); }
});

// ---------- knowledge ----------
let knowledgeFiles = [];

async function showKnowledge() {
  const gen = state.gen;
  try { knowledgeFiles = await api("/api/knowledge", { query: brandQuery() }); } catch { return; }
  if (stale(gen)) return;
  if (!knowledgeFiles.some((f) => f.file === state.knowledge.file)) {
    state.knowledge.file = knowledgeFiles.length ? knowledgeFiles[0].file : null;
  }
  drawFiles();
  drawDraft();
  await drawFile();
}

function drawFiles() {
  fill($("files"), knowledgeFiles.length ? knowledgeFiles.map((f) =>
    h("li", {}, h("button", {
      class: "pick", type: "button", "aria-current": f.file === state.knowledge.file ? "true" : "false",
      onclick: () => { state.knowledge.file = f.file; drawFiles(); drawFile(); },
    }, h("strong", {}, f.title), h("span", {}, f.file + " · " + f.entries + " entries · " + (f.valid ? "valid" : "has problems")))))
    : h("li", {}, h("p", { class: "empty" }, "No knowledge files yet.")));
}

const contentText = (c) => (Array.isArray(c) ? c.join("\n") : c ?? "");

function entryFields(entry, onChange) {
  return h("div", { class: "entry" },
    h("span", { class: "small muted" }, entry.id),
    h("div", { class: "grid-2" },
      h("label", { class: "field" }, "Title",
        h("input", { value: entry.title || "", oninput: (e) => onChange("title", e.target.value) })),
      h("label", { class: "field" }, "Visibility",
        h("select", { onchange: (e) => onChange("visibility", e.target.value) },
          ["public", "internal"].map((v) => h("option", { value: v, selected: entry.visibility === v }, v))))),
    h("label", { class: "field" }, Array.isArray(entry.content) ? "Content (one item per line)" : "Content",
      h("textarea", { rows: 3, oninput: (e) => onChange("content", e.target.value) }, contentText(entry.content))));
}

async function drawFile() {
  const view = $("file-view");
  const file = state.knowledge.file;
  if (!file) { fill(view, h("p", { class: "muted" }, "No knowledge files yet. Add data to begin.")); return; }
  const gen = state.gen;
  let data;
  try { data = await api("/api/knowledge/" + encodeURIComponent(file), { query: brandQuery() }); } catch { return; }
  if (stale(gen) || file !== state.knowledge.file) return;
  const meta = knowledgeFiles.find((f) => f.file === file);
  const edited = structuredClone(data);
  const editable = ["entries", "usage_rules"].filter((k) => Array.isArray(edited[k]));
  const errors = h("ul", { class: "errors" });

  const setField = (entry, original) => (key, value) => {
    entry[key] = key === "content" && Array.isArray(original.content)
      ? value.split("\n").map((s) => s.trim()).filter(Boolean) : value;
  };

  const save = async (button) => {
    button.disabled = true;
    fill(errors);
    try {
      await api("/api/knowledge/" + encodeURIComponent(file), { method: "PUT", query: brandQuery(), body: edited });
      toast("Saved " + file + ".", "info");
      await showKnowledge();
    } catch (err) {
      const list = err.data && err.data.detail && err.data.detail.errors;
      if (list) fill(errors, list.map((x) => h("li", {}, x)));
    } finally { button.disabled = false; }
  };

  const firstTitle = (edited.entries && edited.entries[0] && edited.entries[0].title) || meta.title;
  fill(view,
    h("div", { class: "stack-14" },
      h("div", { class: "between" },
        h("h2", { class: "h2" }, meta.title),
        h("span", { class: "badge " + (meta.valid ? "badge-ready" : "badge-warn") }, meta.valid ? "Valid against schema" : "Has problems")),
      meta.error && h("p", { class: "small warn" }, meta.error),
      editable.length
        ? editable.map((key) => [
            key === "usage_rules" && h("h3", { class: "h3" }, "Usage rules"),
            edited[key].map((entry, i) => entryFields(entry, setField(entry, data[key][i]))),
          ])
        : h("p", { class: "muted" }, "This file holds structured records (" +
            Object.keys(edited).filter((k) => Array.isArray(edited[k])).join(", ") +
            "). Edit them in the YAML file; the panel shows simple entries only."),
      errors,
      h("div", { class: "row-wrap" },
        editable.length && h("button", { class: "btn btn-primary", type: "button", onclick: (e) => save(e.currentTarget) }, "Save"),
        h("button", { class: "btn btn-line", type: "button", onclick: () => {
          state.ask.prefill = "What do the brand materials say about: " + firstTitle + "?";
          location.hash = "#/ask?route=agent_zero";
        } }, "Test with Agent Zero"),
        h("span", { class: "small muted" }, "Saved as " + file + " · checked by the schema validator before writing"))));
}

$("toggle-add").addEventListener("click", () => {
  $("add-panel").hidden = !$("add-panel").hidden;
  if (!$("add-panel").hidden) $("paste").focus();
});

$("draft-btn").addEventListener("click", async (e) => {
  const text = $("paste").value.trim();
  if (!text) { toast("Paste some notes first.", "info"); return; }
  const button = e.currentTarget;
  const brand = state.brand.id;
  button.disabled = true;
  fill($("draft-out"), h("p", { class: "typing", "aria-label": "Drafting" },
    h("span", { class: "dot" }), h("span", { class: "dot" }), h("span", { class: "dot" })));
  try {
    const draft = await track("research", () =>
      api("/api/knowledge/draft", { method: "POST", body: { brand, text } }));
    if (brand === state.brand.id) state.knowledge.draft = draft;
  } catch { /* the toast already explained */ }
  finally { button.disabled = false; drawDraft(); }
});

function drawDraft() {
  const out = $("draft-out");
  const draft = state.knowledge.draft;
  if (!draft) { fill(out); return; }
  const entry = draft.entry;
  const errors = h("ul", { class: "errors" }, draft.errors.map((x) => h("li", {}, x)));

  const saveDraft = async (button) => {
    button.disabled = true;
    try {
      const data = await api("/api/knowledge/" + encodeURIComponent(draft.file), { query: brandQuery() });
      data.entries = [...(data.entries || []), entry];
      await api("/api/knowledge/" + encodeURIComponent(draft.file), { method: "PUT", query: brandQuery(), body: data });
      toast("Added to " + draft.file + ".", "info");
      state.knowledge.draft = null;
      state.knowledge.file = draft.file;
      $("paste").value = "";
      await showKnowledge();
    } catch (err) {
      const list = err.data && err.data.detail && err.data.detail.errors;
      if (list) fill(errors, list.map((x) => h("li", {}, x)));
    } finally { button.disabled = false; }
  };

  fill(out, h("div", { class: "stack-12" },
    h("div", { class: "between" },
      h("strong", {}, "Proposed entry for " + draft.file),
      h("span", { class: "badge " + (draft.valid ? "badge-ready" : "badge-warn") }, draft.valid ? "Valid against schema" : "Has problems")),
    entryFields(entry, (key, value) => { entry[key] = value; }),
    h("p", { class: "small muted" }, "Sources: " + (entry.sources || []).join("; ")),
    errors,
    h("div", { class: "row-wrap" },
      h("button", { class: "btn btn-primary", type: "button", onclick: (e) => saveDraft(e.currentTarget) }, "Save to " + draft.file),
      h("button", { class: "btn btn-line", type: "button", onclick: () => { state.knowledge.draft = null; drawDraft(); } }, "Discard"),
      h("span", { class: "small muted" }, "Not saved until you press Save."))));
}

// ---------- reports ----------
let reportList = [];

async function showReports() {
  const gen = state.gen;
  try { reportList = await api("/api/reports", { query: brandQuery() }); } catch { return; }
  if (stale(gen)) return;
  if (!reportList.some((r) => r.id === state.reports.selected)) {
    state.reports.selected = reportList.length ? reportList[0].id : null;
  }
  drawReportList();
  await drawReport();
}

const reportMeta = (r) => [label(r.agent) + " agent", r.status, day(r.created), r.cost_usd === null ? null : money(r.cost_usd)]
  .filter(Boolean).join(" · ");

function drawReportList() {
  fill($("reports"), reportList.length ? reportList.map((r) =>
    h("li", {}, h("button", {
      class: "pick", type: "button", "aria-current": r.id === state.reports.selected ? "true" : "false",
      onclick: () => { state.reports.selected = r.id; drawReportList(); drawReport(); },
    }, h("strong", {}, r.title), h("span", {}, reportMeta(r)))))
    : h("li", {}, h("p", { class: "empty" }, "No reports yet.")));
}

async function drawReport() {
  const view = $("report-view");
  const id = state.reports.selected;
  if (!id) {
    fill(view, h("p", { class: "muted" }, "No reports yet. They appear here when the competitor agent saves one: try “Run a new report”."));
    return;
  }
  const gen = state.gen;
  let r;
  try { r = await api("/api/reports/" + encodeURIComponent(id), { query: brandQuery() }); } catch { return; }
  if (stale(gen) || id !== state.reports.selected) return;
  const others = r.sections.filter((s) => !/implication|recommend|opportunit|next step|sources/i.test(s.title));
  const toggle = async (button) => {
    button.disabled = true;
    try {
      await api("/api/reports/" + encodeURIComponent(id), {
        method: "PATCH", query: brandQuery(), body: { status: r.status === "reviewed" ? "new" : "reviewed" },
      });
      await showReports();
    } catch { button.disabled = false; }
  };
  fill(view, h("div", { class: "stack-16" },
    h("div", {}, h("h2", { class: "h2" }, r.title), h("p", { class: "small muted" }, reportMeta(r))),
    r.summary && h("p", {}, r.summary),
    h("h3", { class: "h3" }, "Recommendations"),
    r.recommendations.length
      ? h("ol", { class: "recs" }, r.recommendations.map((c) => h("li", {}, c)))
      : h("p", { class: "muted" }, "No recommendations in this report."),
    others.map((s) => [h("h3", { class: "h3" }, s.title), h("ul", { class: "recs" }, s.items.map((x) => h("li", {}, x)))]),
    h("div", { class: "row-wrap" },
      h("button", { class: "btn btn-line btn-sm", type: "button", onclick: (e) => toggle(e.currentTarget) },
        r.status === "reviewed" ? "Mark as new" : "Mark reviewed"))));
}

// ---------- clients ----------
let clientList = [];

async function showClients() {
  const gen = state.gen;
  try { clientList = await api("/api/clients", { query: brandQuery() }); } catch { return; }
  if (stale(gen)) return;
  if (!clientList.some((c) => c.client_id === state.clients.selected)) {
    state.clients.selected = clientList.length ? clientList[0].client_id : null;
  }
  drawClientList();
  drawClient();
}

function drawClientList() {
  fill($("clients"), clientList.length ? clientList.map((c) =>
    h("tr", { "aria-current": c.client_id === state.clients.selected ? "true" : "false" },
      h("td", {}, h("button", {
        class: "linkish", type: "button",
        onclick: () => { state.clients.selected = c.client_id; drawClientList(); drawClient(); },
      }, c.name)),
      h("td", {}, c.preferred_contact || "—"),
      h("td", {}, day(c.last_interaction)),
      h("td", {}, c.consent.length ? c.consent.join(", ") : "none")))
    : h("tr", {}, h("td", { colspan: 4 }, h("p", { class: "empty" }, "No client records yet."))));
}

function drawClient() {
  const view = $("client-view");
  const c = clientList.find((x) => x.client_id === state.clients.selected);
  if (!c) { fill(view, h("p", { class: "muted" }, "No client selected.")); return; }
  const s = state.clients.suggestions[c.client_id];
  const busy = state.running.has("crm:" + c.client_id);
  const list = (xs) => (xs && xs.length ? xs.join(", ") : "None noted");

  const suggest = async () => {
    const brand = state.brand.id;
    const id = c.client_id;
    state.running.add("crm:" + id);
    drawClient();
    try {
      const out = await track("crm", () =>
        api("/api/clients/" + encodeURIComponent(id) + "/suggest", { method: "POST", query: { brand } }));
      if (brand === state.brand.id) state.clients.suggestions[id] = out;
    } catch { /* toast shown */ }
    finally {
      state.running.delete("crm:" + id);
      if (brand === state.brand.id && parseHash().screen === "clients") { drawClient(); loadSpend(); }
    }
  };

  fill(view,
    h("div", {}, h("h2", { class: "h2" }, c.name),
      h("p", { class: "small muted" }, c.client_id + " · consent: " + (c.consent.join(", ") || "none"))),
    h("dl", { class: "record" },
      h("div", {}, h("dt", {}, "Scent history"), h("dd", {}, list(c.scent_history))),
      h("div", {}, h("dt", {}, "Sensitivities"), h("dd", {}, list(c.sensitivities))),
      h("div", {}, h("dt", {}, "Last touch"), h("dd", {}, day(c.last_interaction))),
      c.notes && h("div", {}, h("dt", {}, "Notes"), h("dd", {}, c.notes))),
    h("div", { class: "suggest" },
      h("div", { class: "between" },
        h("strong", {}, "CRM agent suggests"),
        s && h("span", { class: "small " + (s.brand_passed === false ? "warn" : "ok") },
          s.brand_score === null ? "No draft to check" : "Brand check " + s.brand_score + "/100")),
      busy
        ? h("p", { class: "typing", "aria-label": "Thinking" }, h("span", { class: "dot" }), h("span", { class: "dot" }), h("span", { class: "dot" }))
        : s
          ? [
              h("p", { class: "small" }, h("strong", {}, s.next_action), s.timing ? " · " + s.timing : ""),
              s.draft_message && h("p", { class: "draft" }, s.draft_message),
              s.cautions.map((x) => h("p", { class: "small warn" }, x)),
            ]
          : h("p", { class: "small muted" }, "No suggestion yet."),
      h("div", { class: "row-wrap" },
        h("button", { class: "btn btn-primary btn-sm", type: "button", disabled: busy, onclick: suggest }, s ? "Suggest again" : "Suggest next step"),
        s && s.draft_message && h("button", {
          class: "btn btn-line btn-sm", type: "button",
          onclick: () => navigator.clipboard.writeText(s.draft_message).then(
            () => toast("Draft copied.", "info"), () => toast("Couldn't copy: select the text instead.")),
        }, "Copy draft"))),
    h("p", { class: "small muted" }, "The agent drafts, a person sends. Nothing leaves the panel on its own."));
}

// ---------- start ----------
(async function start() {
  try { await loadBrands(); } catch { /* toast shown; the login card says what to do */ }
  route();
})();

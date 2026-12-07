// Dashboard for the BD agent. The page holds no data: everything comes from the token-protected API.
// All data is written with textContent, never innerHTML.
"use strict";

const $ = (id) => document.getElementById(id);
let token = sessionStorage.getItem("ha_token") || "";
const state = { industries: [], runs: [], run: "", job: null, rows: null, filter: "", status: "all" };

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v === true ? "" : v);
  }
  kids.flat().forEach((k) => k !== null && k !== undefined && e.append(k));
  return e;
}

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { ...(opts.headers || {}), Authorization: `Bearer ${token}` } });
  if (r.status === 401) { signOut("That token was not accepted."); throw new Error("unauthorized"); }
  return r;
}

async function apiJson(path, opts) {
  const r = await api(path, opts);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error || `HTTP ${r.status}`);
  return body;
}

// helpers
// statuses look like "verified", "company verified, contact unverified", "excluded", "not researched"
const contactVerified = (s) => s === "verified" || /contact verified/.test(s);
const statusTone = (s) => /excluded|failed/.test(s) ? "bad" : contactVerified(s) ? "ok" : /unverified/.test(s) ? "warn" : "";
const PRIORITY_TONE = { High: "ok", Medium: "info", Low: "" };

function runLabel(id) {
  const m = id.match(/^(.*)_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})\d{2}$/);
  if (!m) return { title: id, meta: "" };
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const title = m[1].replace(/_/g, " ").replace(/\b(delhi ncr|hyderabad)\b/i, (c) => `· ${c.replace(/\b\w/g, (x) => x.toUpperCase())}`);
  return { title: title.charAt(0).toUpperCase() + title.slice(1), meta: `${+m[4]} ${months[+m[3] - 1]} ${m[2]}, ${m[5]}:${m[6]}` };
}

function clamp(text) {
  const p = el("div", { class: "clamp", text });
  if (text.length < 160 && text.split("\n").length <= 3) return p;
  const b = el("button", { class: "more", type: "button", text: "Show more" });
  b.addEventListener("click", () => { p.classList.toggle("open"); b.textContent = p.classList.contains("open") ? "Show less" : "Show more"; });
  return el("div", {}, p, b);
}

// sign in
function signOut(msg = "") {
  token = ""; sessionStorage.removeItem("ha_token");
  ["app", "logout", "storage"].forEach((id) => $(id).classList.add("hidden"));
  $("login").classList.remove("hidden");
  $("login-err").textContent = msg;
}

$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  token = $("token").value.trim();
  try { await loadIndex(); } catch (e) { if (e.message !== "unauthorized") $("login-err").textContent = e.message; return; }
  sessionStorage.setItem("ha_token", token);
  $("login").classList.add("hidden");
  ["app", "logout", "storage"].forEach((id) => $(id).classList.remove("hidden"));
  renderFields();
  if (!state.run && state.runs.length) selectRun(state.runs[0].id);
});
$("logout").addEventListener("click", () => signOut());
$("refresh").addEventListener("click", async () => { await loadIndex(); if (state.run) selectRun(state.run); });

// runs
async function loadIndex() {
  const d = await apiJson("/api/runs");
  state.industries = d.industries; state.runs = d.runs;
  const chip = $("storage");
  const cloud = d.storage === "supabase";
  chip.textContent = cloud ? "Storage: Supabase" : "Storage: local disk";
  chip.className = `chip ${cloud ? "ok" : "warn"}`;
  chip.title = d.storage;
  $("stat-runs").textContent = d.runs.length;
  $("runs-count").textContent = d.runs.length ? `${d.runs.length} total` : "";
  renderRuns();
  const running = d.jobs.find((j) => j.status === "running");
  if (running && !state.job) follow(running.id);
  renderFields(true);
  return d;
}

function renderRuns() {
  const ul = $("runs"); ul.replaceChildren();
  if (!state.runs.length) { ul.append(el("li", { class: "empty", text: "No runs yet. Start with Discover businesses." })); return; }
  for (const r of state.runs) {
    const { title, meta } = runLabel(r.id);
    const has = (f) => r.files.includes(f);
    const stage = has("outreach_state.json") ? ["Outreach", "ok"] : has("final.csv") ? ["Enriched", "info"] : has("discovered.csv") ? ["Discovered", ""] : ["Empty", ""];
    ul.append(el("li", {}, el("button", { class: `run-item${r.id === state.run ? " active" : ""}`, type: "button", "data-id": r.id, onclick: () => selectRun(r.id) },
      el("div", { class: "run-title" }, el("span", { text: title }), el("span", { class: `badge ${stage[1]}`, text: stage[0] })),
      el("div", { class: "run-meta", text: meta || r.id }),
    )));
  }
}

async function selectRun(id) {
  state.run = id; state.status = "all"; state.filter = ""; $("filter").value = "";
  document.querySelectorAll(".run-item").forEach((b) => b.classList.toggle("active", b.dataset.id === id));
  renderFields(true);
  const run = state.runs.find((r) => r.id === id) || { files: [] };
  const dl = $("downloads"); dl.replaceChildren();
  for (const f of run.files.filter((f) => /\.(csv|json)$/.test(f))) {
    dl.append(el("button", { class: "btn btn-secondary btn-sm", type: "button", text: f, title: `Download ${f}`, onclick: () => download(id, f) }));
  }
  setSteps(run.files, false);
  await Promise.all([loadRows(id), loadOutreach(id)]);
}

function setSteps(files, drafted) {
  const done = [files.includes("discovered.csv"), files.includes("final.csv"), drafted, files.includes("outreach_state.json")];
  document.querySelectorAll("#steps li").forEach((li, i) => li.classList.toggle("done", done[i]));
}

async function download(id, name) {
  const r = await api(`/runs/${encodeURIComponent(id)}/${name}`);
  if (!r.ok) return alert(`Download failed: HTTP ${r.status}`);
  const url = URL.createObjectURL(await r.blob());
  el("a", { href: url, download: `${id}_${name}` }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// results table
async function loadRows(id) {
  state.rows = null;
  $("rows-title").textContent = runLabel(id).title;
  try { state.rows = await apiJson(`/api/runs/${encodeURIComponent(id)}/rows`); }
  catch (e) {
    $("rows-summary").textContent = e.message;
    $("rows").replaceChildren(); $("status-filter").replaceChildren();
    ["stat-companies", "stat-verified"].forEach((s) => ($(s).textContent = "-"));
    return;
  }
  const { columns, rows, source } = state.rows;
  const col = (name) => columns.indexOf(name);
  const counts = {};
  rows.forEach((r) => { const s = r[col("Verification status")] || "unknown"; counts[s] = (counts[s] || 0) + 1; });
  $("stat-companies").textContent = rows.length;
  $("stat-verified").textContent = Object.entries(counts).reduce((n, [k, c]) => n + (contactVerified(k) ? c : 0), 0);
  $("rows-summary").textContent = `${rows.length} companies from ${source} · ${runLabel(id).meta}`;
  const drafted = rows.some((r) => String(r[col("Opening email / DM")] || "").trim());
  const run = state.runs.find((r) => r.id === id) || { files: [] };
  setSteps(run.files, drafted);

  const seg = $("status-filter"); seg.replaceChildren();
  for (const [k, n] of [["all", rows.length], ...Object.entries(counts)]) {
    const b = el("button", { type: "button", class: state.status === k ? "on" : "", text: `${k === "all" ? "All" : k} ${n}` });
    b.addEventListener("click", () => { state.status = k; [...seg.children].forEach((x) => x.classList.toggle("on", x === b)); renderRows(); });
    seg.append(b);
  }
  renderRows();
}

function renderRows() {
  const t = $("rows"); t.replaceChildren();
  if (!state.rows) return;
  const { columns, rows } = state.rows;
  const v = (r, name) => String(r[columns.indexOf(name)] ?? "");
  const q = state.filter.toLowerCase();
  const shown = rows.filter((r) => (state.status === "all" || v(r, "Verification status") === state.status) &&
    (!q || [v(r, "Company name"), v(r, "Person to contact"), v(r, "City"), v(r, "Type of business")].join(" ").toLowerCase().includes(q)));

  const heads = ["#", "Company", "Contact", "Status", "Priority", "Score", "Why this company", "Opening email and LinkedIn note", "Sources"];
  t.append(el("thead", {}, el("tr", {}, heads.map((h) => el("th", { text: h, class: ["#", "Score"].includes(h) ? "td-num" : "" })))));
  const tb = el("tbody");
  if (!shown.length) tb.append(el("tr", {}, el("td", { colspan: heads.length, class: "empty", text: "No companies match this filter." })));
  for (const r of shown) {
    const status = v(r, "Verification status");
    const sites = v(r, "Number of sites");
    tb.append(el("tr", {},
      el("td", { class: "td-num", text: v(r, "Rank") }),
      el("td", { class: "td-strong" }, el("span", { text: v(r, "Company name") }),
        el("span", { class: "sub", text: [v(r, "Type of business"), v(r, "City"), sites && `${sites} site${sites === "1" ? "" : "s"}`].filter(Boolean).join(" · ") })),
      el("td", { class: "td-wide" }, v(r, "Person to contact") ? el("span", { text: v(r, "Person to contact") }) : el("span", { class: "text-muted", text: "Not found" }),
        v(r, "Backup contact") ? el("span", { class: "sub", text: `Backup: ${v(r, "Backup contact")}` }) : null),
      el("td", { class: "td-wide" }, el("span", { class: `badge ${statusTone(status)}`, text: status || "unknown" }),
        v(r, "Verification note") ? el("span", { class: "sub", text: v(r, "Verification note") }) : null),
      el("td", {}, v(r, "Priority") ? el("span", { class: `badge ${PRIORITY_TONE[v(r, "Priority")] ?? ""}`, text: v(r, "Priority") }) : null),
      el("td", { class: "td-num", text: v(r, "Score") }),
      el("td", { class: "td-wide" }, clamp(v(r, "Why this company"))),
      el("td", { class: "td-msg" }, v(r, "Opening email / DM") ? clamp(v(r, "Opening email / DM")) : el("span", { class: "text-muted", text: "Not drafted yet" })),
      el("td", { class: "td-wide small" }, clamp(v(r, "Source").split(" | ").join("\n"))),
    ));
  }
  t.append(tb);
}
$("filter").addEventListener("input", (e) => { state.filter = e.target.value; renderRows(); });

// outreach
async function loadOutreach(id) {
  const t = $("outreach"); t.replaceChildren();
  const r = await api(`/runs/${encodeURIComponent(id)}/outreach_state.json`);
  if (!r.ok) {
    $("stat-outreach").textContent = "0";
    t.append(el("tbody", {}, el("tr", {}, el("td", { class: "empty", text: "No outreach sent from this run yet." }))));
    return;
  }
  const entries = Object.values(await r.json());
  $("stat-outreach").textContent = `${entries.filter((e) => !e.stopped).length} / ${entries.length}`;
  t.append(el("thead", {}, el("tr", {}, ["Company", "Steps sent", "Follow-ups", "State"].map((h) => el("th", { text: h })))));
  const tb = el("tbody");
  for (const e of entries) {
    const steps = (e.steps || []).map((x) => el("div", {}, el("span", { class: "badge info", text: x.step.replace(/_/g, " ") }),
      el("span", { class: "sub", text: `to ${x.to} · ${String(x.at || "").replace("T", " ").slice(0, 16)}` })));
    const sched = Object.entries(e.schedule || {}).map(([k, d]) => el("div", { class: "small", text: `${k.replace("day", "Day ")}: ${d}` }));
    tb.append(el("tr", {},
      el("td", { class: "td-strong", text: e.company || "" }),
      el("td", { class: "td-wide" }, steps),
      el("td", {}, sched),
      el("td", { class: "td-wide" }, e.stopped ? el("span", { class: "badge bad", text: "Stopped" }) : el("span", { class: "badge ok", text: "Active" }),
        e.stopped ? el("span", { class: "sub", text: e.stopped }) : null),
    ));
  }
  t.append(tb);
}

// job form
const COMMANDS = {
  discover: { fields: ["industry", "city", "max_queries"], help: "Search Google Places, group listings into companies and rank them. Creates a new run." },
  enrich: { fields: ["industry", "run", "top"], help: "Research the top companies, find a decision-maker and verify them on two independent domains." },
  draft: { fields: ["industry", "run"], help: "Write the opening email and LinkedIn note for each company from verified fields only." },
  send: { fields: ["industry", "run", "channel", "limit", "today", "dry_run"], help: "Send the opening email and/or LinkedIn invitation and schedule follow-ups on day 3 and day 7." },
  followup: { fields: ["industry", "run", "today", "dry_run"], help: "Send follow-ups due today. Bounces, unsubscribes and replies stop a sequence." },
  "mark-replied": { fields: ["run", "company"], help: "Stop a company's sequence by hand when a reply comes in." },
  sheet: { fields: ["run", "tab"], help: "Write the run's final list to a tab of the Google Sheet." },
  preflight: { fields: [], help: "Check that every env var is set and each service answers." },
};

function field(name) {
  const opts = (list) => list.map((v) => el("option", { value: v, text: v }));
  const wrap = (label, input, full) => el("label", { class: `field${full ? " full" : ""}` }, el("span", { class: "field-label", text: label }), input);
  switch (name) {
    case "industry": return wrap("Industry config", el("select", { name, class: "input" }, opts(state.industries)));
    case "run": {
      const s = el("select", { name, class: "input" }, state.runs.map((r) => el("option", { value: r.id, text: `${runLabel(r.id).title} · ${runLabel(r.id).meta}` })));
      if (state.run) s.value = state.run;
      return wrap("Run", s);
    }
    case "channel": return wrap("Channel", el("select", { name, class: "input" }, opts(["email", "linkedin", "both"])));
    case "city": return wrap("City id", el("input", { name, class: "input", value: "delhi_ncr" }));
    case "max_queries": return wrap("Max searches", el("input", { name, class: "input", type: "number", min: 1, max: 500, placeholder: "All" }));
    case "top": return wrap("Research top N", el("input", { name, class: "input", type: "number", min: 1, max: 500, placeholder: "Config default" }));
    case "limit": return wrap("Companies (1 to 5)", el("input", { name, class: "input", type: "number", min: 1, max: 5, value: 1 }));
    case "today": return wrap("Date", el("input", { name, class: "input", placeholder: "YYYY-MM-DD, blank = today" }));
    case "company": return wrap("Company name", el("input", { name, class: "input", required: true }));
    case "tab": return wrap("Sheet tab", el("input", { name, class: "input", value: "final_50" }));
    case "dry_run": return el("label", { class: "check full" }, el("input", { name, type: "checkbox", checked: true }), "Dry run: show what would be sent, send nothing");
  }
}

function renderFields(keep = false) {
  const box = $("fields");
  const cmd = $("cmd").value;
  const prev = keep ? Object.fromEntries(new FormData($("job-form"))) : {};
  box.replaceChildren(...COMMANDS[cmd].fields.map(field));
  for (const [k, v] of Object.entries(prev)) { const i = box.querySelector(`[name="${k}"]`); if (i && i.type !== "checkbox" && k !== "run") i.value = v; }
  $("cmd-help").textContent = COMMANDS[cmd].help;
  if (cmd === "send" || cmd === "followup") {
    box.append(el("div", { class: "note full", text: "Messages go only to EMAIL_TEST_RECIPIENT and LINKEDIN_TEST_RECIPIENT set on the server. Never to a business." }));
  }
}
$("cmd").addEventListener("change", () => renderFields());

$("job-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("job-err").textContent = "";
  const body = { cmd: $("cmd").value };
  for (const name of COMMANDS[body.cmd].fields) {
    const i = $("fields").querySelector(`[name="${name}"]`);
    if (name === "dry_run") body.dry_run = i.checked;
    else if (["max_queries", "top", "limit"].includes(name)) { if (i.value) body[name] = parseInt(i.value, 10); }
    else if (i.value) body[name] = i.value;
  }
  try {
    const job = await apiJson("/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    follow(job.id);
  } catch (e) { $("job-err").textContent = e.message; }
});

const STATUS_BADGE = { running: "warn", done: "ok", failed: "bad" };

async function follow(id) {
  state.job = id;
  const known = new Set(state.runs.map((r) => r.id));
  $("run-btn").disabled = true;
  while (state.job === id) {
    let j;
    try { j = await apiJson(`/jobs/${id}`); } catch (e) { $("log").textContent = e.message; break; }
    const log = $("log");
    const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    log.textContent = `$ agent ${j.args.join(" ")}\n\n${j.log.join("\n")}`;
    if (atEnd) log.scrollTop = log.scrollHeight;
    const pill = $("job-status");
    pill.textContent = j.status === "running" ? "Running" : j.status === "done" ? "Done" : "Failed";
    pill.className = `badge ${STATUS_BADGE[j.status] || ""}`;
    if (j.status !== "running") {
      state.job = null;
      await loadIndex();
      const created = state.runs.find((r) => !known.has(r.id));  // e.g. discover made a new run: show it
      if (created) await selectRun(created.id);
      else if (state.run) await selectRun(state.run);
      else if (state.runs.length) await selectRun(state.runs[0].id);
      break;
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  $("run-btn").disabled = false;
}

if (token) { $("token").value = token; $("login-form").requestSubmit(); }

// Dashboard for the BD agent. The page holds no data: everything comes from the token-protected API.
// All data is written with textContent, never innerHTML.
"use strict";

const $ = (id) => document.getElementById(id);
let token = sessionStorage.getItem("ha_token") || "";
let state = { industries: [], runs: [], run: "", job: null };

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  kids.forEach((k) => e.append(k));
  return e;
}

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { ...(opts.headers || {}), Authorization: `Bearer ${token}` } });
  if (r.status === 401) { signOut("Wrong token."); throw new Error("unauthorized"); }
  return r;
}

async function apiJson(path, opts) {
  const r = await api(path, opts);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error || `HTTP ${r.status}`);
  return body;
}

// sign in
function signOut(msg = "") {
  token = ""; sessionStorage.removeItem("ha_token");
  $("app").classList.add("hidden"); $("logout").classList.add("hidden"); $("login").classList.remove("hidden");
  $("who").textContent = ""; $("login-err").textContent = msg;
}

$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  token = $("token").value.trim();
  try { await loadIndex(); } catch (e) { if (e.message !== "unauthorized") $("login-err").textContent = e.message; return; }
  sessionStorage.setItem("ha_token", token);
  $("login").classList.add("hidden"); $("app").classList.remove("hidden"); $("logout").classList.remove("hidden");
  $("who").textContent = "Signed in";
  renderFields();
});
$("logout").addEventListener("click", () => signOut());
$("refresh").addEventListener("click", () => loadIndex());

// runs
async function loadIndex() {
  const d = await apiJson("/api/runs");
  state.industries = d.industries; state.runs = d.runs;
  $("storage").textContent = `Storage: ${d.storage}`;
  const ul = $("runs"); ul.replaceChildren();
  if (!d.runs.length) ul.append(el("li", { class: "muted", text: "No runs yet. Start with discover." }));
  for (const r of d.runs) {
    ul.append(el("li", { class: r.id === state.run ? "active" : "", onclick: () => selectRun(r.id) },
      el("div", { text: r.id }), el("div", { class: "files", text: r.files.join(", ") || "no files yet" })));
  }
  if (d.jobs.some((j) => j.status === "running") && !state.job) follow(d.jobs.find((j) => j.status === "running").id);
  renderFields(true);
  return d;
}

async function selectRun(id) {
  state.run = id;
  [...$("runs").children].forEach((li) => li.classList.toggle("active", li.firstChild && li.firstChild.textContent === id));
  renderFields(true);
  const run = state.runs.find((r) => r.id === id) || { files: [] };
  const dl = $("downloads"); dl.replaceChildren();
  for (const f of run.files) dl.append(el("button", { class: "link", text: `Download ${f}`, onclick: () => download(id, f) }));
  await Promise.all([loadRows(id), loadOutreach(id)]);
}

async function download(id, name) {
  const r = await api(`/runs/${encodeURIComponent(id)}/${name}`);
  if (!r.ok) return alert(`Download failed: HTTP ${r.status}`);
  const url = URL.createObjectURL(await r.blob());
  el("a", { href: url, download: `${id}_${name}` }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const SHOW = ["Rank", "Company name", "Type of business", "City", "Number of sites", "Person to contact",
  "Verification status", "Verification note", "Priority", "Score", "Why this company", "Opening email / DM", "Source"];

async function loadRows(id) {
  const t = $("rows"); t.replaceChildren();
  $("rows-title").textContent = `Results: ${id}`;
  let d;
  try { d = await apiJson(`/api/runs/${encodeURIComponent(id)}/rows`); }
  catch (e) { $("rows-summary").textContent = `No rows: ${e.message}`; return; }
  const idx = SHOW.map((c) => d.columns.indexOf(c)).filter((i) => i >= 0);
  const counts = {};
  d.rows.forEach((r) => { const s = r[d.columns.indexOf("Verification status")] || "?"; counts[s] = (counts[s] || 0) + 1; });
  $("rows-summary").textContent = `${d.rows.length} companies from ${d.source}. ` +
    Object.entries(counts).map(([k, v]) => `${k}: ${v}`).join(", ");
  t.append(el("thead", {}, el("tr", {}, ...idx.map((i) => el("th", { text: d.columns[i] })))));
  const tb = el("tbody");
  for (const r of d.rows) {
    tb.append(el("tr", {}, ...idx.map((i) => {
      const col = d.columns[i], v = String(r[i] ?? "");
      if (col === "Verification status") {
        return el("td", {}, el("span", { class: `badge ${["verified", "excluded"].includes(v) ? v : "other"}`, text: v }));
      }
      return el("td", { class: col === "Opening email / DM" ? "msg" : ["Why this company", "Verification note", "Source"].includes(col) ? "wide" : "", text: v });
    })));
  }
  t.append(tb);
}

async function loadOutreach(id) {
  const t = $("outreach"); t.replaceChildren();
  const r = await api(`/runs/${encodeURIComponent(id)}/outreach_state.json`);
  if (!r.ok) { t.append(el("tbody", {}, el("tr", {}, el("td", { class: "muted", text: "No outreach sent from this run yet." })))); return; }
  const s = await r.json();
  t.append(el("thead", {}, el("tr", {}, ...["Company", "Steps sent", "Follow-ups scheduled", "Stopped"].map((h) => el("th", { text: h })))));
  const tb = el("tbody");
  for (const e of Object.values(s)) {
    const steps = (e.steps || []).map((x) => `${x.step} to ${x.to} at ${x.at}`).join("\n");
    const sched = Object.entries(e.schedule || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
    tb.append(el("tr", {}, el("td", { text: e.company || "" }), el("td", { class: "msg", text: steps }),
      el("td", { class: "msg", text: sched }), el("td", { text: e.stopped || "active" })));
  }
  t.append(tb);
}

// job form
const FIELDS = {
  discover: ["industry", "city", "max_queries"],
  enrich: ["industry", "run", "top"],
  draft: ["industry", "run"],
  send: ["industry", "channel", "run", "limit", "today", "dry_run"],
  followup: ["industry", "run", "today", "dry_run"],
  "mark-replied": ["run", "company"],
  sheet: ["run", "tab"],
  preflight: [],
};

function field(name) {
  const opts = (list) => list.map((v) => el("option", { value: v, text: v }));
  switch (name) {
    case "industry": return el("label", { text: "Industry config" }, el("select", { name }, ...opts(state.industries)));
    case "run": {
      const s = el("select", { name }, ...opts(state.runs.map((r) => r.id)));
      if (state.run) s.value = state.run;
      return el("label", { text: "Run" }, s);
    }
    case "channel": return el("label", { text: "Channel" }, el("select", { name }, ...opts(["email", "linkedin", "both"])));
    case "city": return el("label", { text: "City id" }, el("input", { name, value: "delhi_ncr" }));
    case "max_queries": return el("label", { text: "Max searches (blank = all)" }, el("input", { name, type: "number", min: 1, max: 500 }));
    case "top": return el("label", { text: "Research top N (blank = config default)" }, el("input", { name, type: "number", min: 1, max: 500 }));
    case "limit": return el("label", { text: "Companies to send for (1 to 5)" }, el("input", { name, type: "number", min: 1, max: 5, value: 1 }));
    case "today": return el("label", { text: "Date (YYYY-MM-DD, blank = today)" }, el("input", { name, placeholder: "2026-12-10" }));
    case "company": return el("label", { text: "Company name" }, el("input", { name, required: "" }));
    case "tab": return el("label", { text: "Sheet tab name" }, el("input", { name, value: "final_50" }));
    case "dry_run": return el("label", { class: "check" }, el("input", { name, type: "checkbox", checked: "" }), "Dry run (send nothing)");
  }
}

function renderFields(keep = false) {
  const box = $("fields");
  const prev = keep ? Object.fromEntries(new FormData($("job-form"))) : {};
  box.replaceChildren(...FIELDS[$("cmd").value].map(field));
  for (const [k, v] of Object.entries(prev)) { const i = box.querySelector(`[name="${k}"]`); if (i && i.type !== "checkbox" && k !== "run") i.value = v; }
  if ($("cmd").value === "send" || $("cmd").value === "followup") {
    box.append(el("p", { class: "muted small", text: "Sends go only to EMAIL_TEST_RECIPIENT / LINKEDIN_TEST_RECIPIENT set on the server." }));
  }
}
$("cmd").addEventListener("change", () => renderFields());

$("job-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("job-err").textContent = "";
  const body = { cmd: $("cmd").value };
  for (const name of FIELDS[body.cmd]) {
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

async function follow(id) {
  state.job = id;
  while (state.job === id) {
    let j;
    try { j = await apiJson(`/jobs/${id}`); } catch (e) { $("log").textContent = e.message; break; }
    $("log").textContent = `$ agent ${j.args.join(" ")}\n\n${j.log.join("\n")}`;
    $("log").scrollTop = $("log").scrollHeight;
    const pill = $("job-status"); pill.textContent = j.status; pill.className = `pill ${j.status}`;
    if (j.status !== "running") {
      state.job = null;
      await loadIndex();
      if (state.run) await selectRun(state.run);
      break;
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
}

if (token) { $("token").value = token; $("login-form").requestSubmit(); }

/* J.A.R.V.I.S. — Claude agents panel.
   JARVIS runs Claude Code on the PC (on your Claude subscription): a lead agent plans the work, delegates to the
   specialist team and picks models; risky steps wait here for your OK. Uses helpers from app.js. */
"use strict";

const ag = { data: null, openRun: null, timer: null, reloadT: null };
const AG_STATUS = { queued: "Queued", starting: "Starting", running: "Working", done: "Done", failed: "Failed",
  stopped: "Stopped", limited: "Usage limit", cloud: "In cloud" };
const TRUST_TEXT = {
  careful: "Careful — every file edit and command waits for your OK",
  builder: "Builder — edits in the folder are automatic, commands wait for your OK (recommended)",
  autopilot: "Autopilot — Claude's safety checker approves routine steps, risky ones still ask",
};
const MODEL_TEXT = { "": "Let the lead decide", haiku: "Haiku — quick & cheap", sonnet: "Sonnet — most coding",
  opus: "Opus — hard problems", fable: "Fable — most capable" };
const agName = (n) => (n === "supervisor" ? "lead agent" : n);
const agActive = (s) => ["queued", "starting", "running"].includes(s);
const agClose = () => $("#projectModal").classList.add("hidden");

async function loadAgents() {
  try { ag.data = await getJSON("/api/agents"); } catch (e) { if (e.message !== "Not authenticated") $("#agentStatus").textContent = e.message; return; }
  renderAgents();
}
window.loadAgents = guard(loadAgents);
function reloadAgentsSoon() { clearTimeout(ag.reloadT); ag.reloadT = setTimeout(() => window.loadAgents(), 350); }

function renderAgents() {
  const d = ag.data; if (!d) return;
  const c = d.claude || {};
  const st = $("#agentStatus");
  const ready = c.installed && c.logged_in;
  st.className = "agent-status " + (ready ? "ok" : "bad");
  st.innerHTML = ready ? `● Claude Code ready${c.plan ? ` · ${esc(c.plan)} plan` : ""}${c.account ? ` · ${esc(c.account)}` : ""}`
    : `⚠ ${esc(c.message || "Claude Code isn't set up.")} <a href="#" id="agSetup">How to set up</a>`;
  const setup = $("#agSetup"); if (setup) setup.onclick = (e) => { e.preventDefault(); showAgentSetup(); };
  const ss = $("#agentSetupState"); if (ss) ss.textContent = ready ? "✓ Ready on this PC." : (c.message || "");

  // approvals
  const ap = d.approvals || [];
  $("#agentApprovals").innerHTML = ap.map((a) => `<div class="approval agent">
      <div class="who">${esc(a.project || "")} · ${esc(agName(a.agent))} · run #${a.run_id}</div><pre>${esc(a.summary)}</pre>
      <div class="row"><button class="btn" data-agdeny="${a.id}">Deny</button>
        <button class="btn" data-agalways="${a.id}" title="Allow now and don't ask again for this kind of step on this project">Always allow</button>
        <button class="btn primary" data-agallow="${a.id}">Allow</button></div></div>`).join("");
  const answer = (id, decision) => guard(async () => { await postJSON(`/api/agents/approvals/${id}`, { decision }); loadAgents(); })();
  $$("[data-agallow]").forEach((b) => b.onclick = () => { b.disabled = true; answer(b.dataset.agallow, "allow"); });
  $$("[data-agalways]").forEach((b) => b.onclick = () => { b.disabled = true; answer(b.dataset.agalways, "always"); });
  $$("[data-agdeny]").forEach((b) => b.onclick = () => { b.disabled = true; answer(b.dataset.agdeny, "deny"); });
  const badge = $("#agentsBadge");
  if (badge) { badge.textContent = ap.length; badge.classList.toggle("hidden", !ap.length); }

  // runs (children under their parent)
  const runs = d.runs || [];
  const kids = {}; runs.forEach((r) => { if (r.parent_id) (kids[r.parent_id] = kids[r.parent_id] || []).push(r); });
  const top = runs.filter((r) => !r.parent_id || !runs.some((p) => p.id === r.parent_id));
  const row = (r, child) => {
    const waiting = agActive(r.status) && ap.some((a) => a.run_id === r.id);
    const s = waiting ? "waiting" : r.status;
    return `<li data-run="${r.id}" class="${child ? "child" : ""}"><div class="run-top"><b>${child ? "↳ " : ""}${esc(r.project || "—")} · ${esc(agName(r.agent))}</b>
      <span class="st ${s}">${waiting ? "Needs OK" : AG_STATUS[r.status] || esc(r.status)}</span></div>
      <div class="run-act">${esc(r.activity || r.task)}</div></li>`;
  };
  const list = [];
  top.slice(0, 12).forEach((r) => { list.push(row(r, false)); (kids[r.id] || []).forEach((k) => list.push(row(k, true))); });
  $("#agentRuns").innerHTML = list.join("") || `<li class="empty" style="cursor:default">No agent work yet. Link a project to a folder, then press “+ Assign” — or tell JARVIS: “get the agents to add a contact form to my website”.</li>`;
  $$("#agentRuns li[data-run]").forEach((li) => li.onclick = () => openRun(+li.dataset.run));
}

function showAgentSetup() {
  openModal("Set up Claude agents", `
    <ol class="setup-steps">
      <li>Install <strong>Claude Code</strong> on this PC: open PowerShell and run<br><code>irm https://claude.ai/install.ps1 | iex</code><br><span class="muted"><a data-ext target="_blank" rel="noopener" href="https://git-scm.com/downloads/win">Git for Windows</a> is recommended too (needed for cloud runs).</span></li>
      <li>Sign in with your Claude account (Pro, Max or Team plan) — run <code>claude auth login</code> and pick your <strong>Claude subscription</strong>, not the Console/API option.</li>
      <li>Press <strong>Check again</strong>. Then open <strong>Projects</strong> in the Agents panel and link each project to its folder (and GitHub repo if you want cloud runs).</li>
    </ol>
    <p class="muted" style="font-size:12.5px">Agents use your Claude plan's usage limits — the same pool as Claude chat and Claude Code. JARVIS removes any ANTHROPIC_API_KEY when it starts them, so nothing is billed to the API.</p>
    <button type="button" class="btn primary wide" id="agRecheck">Check again</button>`);
  $("#projectForm").onsubmit = (e) => e.preventDefault();
  $("#agRecheck").onclick = guard(async () => { ag.data = await getJSON("/api/agents?refresh=1"); renderAgents(); toast(ag.data.claude.message); });
}

/* ── one run: live log, follow-ups, stop ── */
async function openRun(id) {
  ag.openRun = id;
  const r = await getJSON(`/api/agents/runs/${id}`);
  const logHtml = (items) => items.map((i) => `<div class="${i.k}${i.sub ? " sub" : ""}">${i.k === "tool" ? "› " : ""}${i.k === "done" ? renderMarkdown(i.t) : esc(i.t)}</div>`).join("") ||
    `<div class="sys">${agActive(r.status) ? "Waiting for the first update…" : esc(r.activity || "Nothing was logged.")}</div>`;
  const kids = (r.children || []).map((k) => `<a href="#" data-kid="${k.id}">#${k.id} ${esc(k.agent)} — ${esc(AG_STATUS[k.status] || k.status)}</a>`).join(" · ");
  const cost = r.cost_usd ? ` · ${r.turns} turns · ≈$${r.cost_usd.toFixed(2)} API-equivalent (covered by your plan)` : "";
  openModal(`Run #${r.id} — ${agName(r.agent)}`, `
    <p class="muted" style="margin:0;font-size:12.5px">${esc(r.project || "")} · ${r.where_run === "cloud" ? "cloud" : "this PC"}${r.model ? " · " + esc(r.model) : ""} · <span class="st ${r.status}">${AG_STATUS[r.status] || esc(r.status)}</span>${cost}</p>
    <details><summary class="muted" style="cursor:pointer;font-size:12.5px">Task</summary><pre style="white-space:pre-wrap;font-size:12.5px">${esc(r.task)}</pre></details>
    ${r.cloud_url ? `<a class="btn primary wide" data-ext target="_blank" rel="noopener" href="${esc(r.cloud_url)}">Open the cloud session ↗</a>` : ""}
    ${kids ? `<p style="font-size:12.5px;margin:0">Parallel runs: ${kids}</p>` : ""}
    ${r.error ? `<p class="err" style="white-space:pre-wrap">${esc(r.error.slice(0, 800))}</p>` : ""}
    <div class="agent-log" id="agLog">${logHtml(r.log || [])}</div>
    <label>Tell it something${agActive(r.status) ? " (sent when this step finishes)" : ""}<textarea id="agMsg" rows="2" placeholder="e.g. also add tests for the empty-cart case"></textarea></label>
    <div class="row"><button type="submit" class="btn primary">Send</button>
      ${agActive(r.status) ? `<button type="button" class="btn danger" id="agStop">Stop</button>` : ""}</div>`, true);
  const log = $("#agLog"); log.scrollTop = log.scrollHeight;
  $$("[data-kid]").forEach((a) => a.onclick = (e) => { e.preventDefault(); openRun(+a.dataset.kid); });
  $("#projectForm").onsubmit = guard(async (e) => {
    e.preventDefault();
    const text = $("#agMsg").value.trim(); if (!text) return;
    const res = await postJSON(`/api/agents/runs/${id}/message`, { text });
    toast(res.note || (res.sent ? "Sent to the cloud session." : `Follow-up queued as run #${res.id}.`));
    loadAgents(); if (res.id && res.id !== id) openRun(res.id);
  });
  const stop = $("#agStop");
  if (stop) stop.onclick = guard(async () => { if (!confirm("Stop this agent run?")) return; await postJSON(`/api/agents/runs/${id}/stop`); toast("Stopping…"); });
  clearInterval(ag.timer);
  if (agActive(r.status)) {
    ag.timer = setInterval(async () => {
      if ($("#projectModal").classList.contains("hidden") || ag.openRun !== id) { clearInterval(ag.timer); return; }
      try {
        const n = await getJSON(`/api/agents/runs/${id}`);
        const el = $("#agLog"); if (!el) return;
        const atEnd = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
        el.innerHTML = logHtml(n.log || []); if (atEnd) el.scrollTop = el.scrollHeight;
        if (!agActive(n.status)) { clearInterval(ag.timer); openRun(id); }
      } catch {}
    }, 2500);
  }
}

/* ── assign work ── */
function projectOptions(selected) {
  return (ag.data?.workspaces || []).map((w) => {
    const where = [w.folder ? "📁" : "", w.repo ? "☁" : ""].join("");
    return `<option value="${w.project_id}" ${String(w.project_id) === String(selected) ? "selected" : ""}>${esc(w.name)} ${where || "(not linked)"}</option>`;
  }).join("");
}
async function openAssign(projectId) {
  if (!ag.data) await loadAgents();
  const ws = ag.data.workspaces || [];
  if (!ws.length) { toast("Create a project first (Projects panel → + New)."); return; }
  const team = ag.data.team || [];
  openModal("Put agents to work", `
    <label>Project<select id="agProj">${projectOptions(projectId)}</select></label>
    <p class="muted" id="agWhere" style="margin:0;font-size:12px"></p>
    <label>What should they do?<textarea id="agTask" rows="5" required placeholder="Describe the goal and what “done” looks like, e.g. “Add a contact form to the site that emails me, with spam protection. Test it.”"></textarea></label>
    <div class="row">
      <label>Who<select id="agWho"><option value="">Lead + team (best)</option>${team.map((a) => `<option value="${esc(a.name)}">${esc(a.name)} only</option>`).join("")}</select></label>
      <label>Model<select id="agModel">${Object.entries(MODEL_TEXT).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select></label>
    </div>
    <label>Where<select id="agRunWhere"><option value="local">On this PC (in the project folder)</option><option value="cloud">In the cloud (GitHub repo — keeps going when the PC is off)</option></select></label>
    <button class="btn primary wide" type="submit">Start</button>`);
  const sync = () => {
    const w = ws.find((x) => String(x.project_id) === $("#agProj").value) || {};
    $("#agWhere").innerHTML = (w.folder ? `📁 ${esc(w.folder)}` : "📁 No folder linked") + " · " + (w.repo ? `☁ ${esc(w.repo)}` : "☁ no GitHub repo") +
      ` · ${esc((w.trust || "builder"))} mode — <a href="#" id="agEditLink">change</a>`;
    $("#agEditLink").onclick = (e) => { e.preventDefault(); openLink(w.project_id); };
    if (!w.folder && w.repo) $("#agRunWhere").value = "cloud";
  };
  $("#agProj").onchange = sync; sync();
  $("#projectForm").onsubmit = guard(async (e) => {
    e.preventDefault();
    const r = await postJSON("/api/agents/runs", { project: $("#agProj").value, task: $("#agTask").value, agent: $("#agWho").value, model: $("#agModel").value, where: $("#agRunWhere").value });
    toast(`Run #${r.id} started.`); agClose(); setTab("agents"); await loadAgents(); openRun(r.id);
  });
}
window.openAssign = guard(openAssign);

/* ── project ⇄ folder / repo ── */
async function openLinks() {
  if (!ag.data) await loadAgents();
  const ws = ag.data.workspaces || [];
  openModal("Projects & folders", `
    <p class="muted" style="margin:0;font-size:12.5px">Link each project to the folder on this PC where its files live, and optionally a GitHub repo for cloud runs.</p>
    <ul class="ws-list">${ws.map((w) => `<li><div><b>${esc(w.name)}</b><small>${w.folder ? "📁 " + esc(w.folder) : "No folder"} · ${w.repo ? "☁ " + esc(w.repo) : "no repo"} · ${esc(w.trust)}</small></div>
      <button type="button" class="mini" data-ws="${w.project_id}">Edit</button></li>`).join("") || `<li class="muted">No projects yet.</li>`}</ul>`);
  $("#projectForm").onsubmit = (e) => e.preventDefault();
  $$("[data-ws]").forEach((b) => b.onclick = () => openLink(b.dataset.ws));
}
async function openLink(projectId) {
  if (!ag.data) await loadAgents();
  const w = (ag.data.workspaces || []).find((x) => String(x.project_id) === String(projectId));
  if (!w) return;
  const rules = (w.allow_rules || []).map((r, i) => `<span class="chip-rule">${esc(r.prefix ? r.prefix + " …" : r.tool)}<button type="button" data-rule="${i}" aria-label="Forget">✕</button></span>`).join("");
  openModal(`Agents on “${w.name}”`, `
    <label>Folder on this PC<div class="row" style="flex-wrap:nowrap"><input id="wsFolder" value="${esc(w.folder)}" placeholder="C:\\Users\\you\\code\\my-project" style="flex:1">${isDesktop ? `<button type="button" class="btn" id="wsBrowse">Browse…</button>` : ""}</div></label>
    <label>GitHub repo for cloud runs (optional)<input id="wsRepo" value="${esc(w.repo)}" placeholder="owner/repo"></label>
    <label>How much freedom<select id="wsTrust">${Object.entries(TRUST_TEXT).map(([k, v]) => `<option value="${k}" ${k === w.trust ? "selected" : ""}>${v}</option>`).join("")}</select></label>
    <label>Standing instructions for every agent (optional)<textarea id="wsNotes" rows="3" placeholder="Stack, conventions, things never to touch…">${esc(w.notes || "")}</textarea></label>
    ${rules ? `<div><span class="muted" style="font-size:12px">Always allowed on this project:</span><br>${rules}</div>` : ""}
    <button class="btn primary wide" type="submit">Save</button>`);
  const br = $("#wsBrowse");
  if (br) br.onclick = guard(async () => { br.disabled = true; try { const r = await postJSON("/api/agents/pick-folder"); if (r.folder) $("#wsFolder").value = r.folder; } finally { br.disabled = false; } });
  $$("[data-rule]").forEach((b) => b.onclick = guard(async () => { await api(`/api/agents/workspace/${w.project_id}/rules/${b.dataset.rule}`, { method: "DELETE" }); b.parentElement.remove(); loadAgents(); }));
  $("#projectForm").onsubmit = guard(async (e) => {
    e.preventDefault();
    await postJSON("/api/agents/workspace", { project: String(w.project_id), folder: $("#wsFolder").value.trim() || "none",
      repo: $("#wsRepo").value.trim() || "none", trust: $("#wsTrust").value, notes: $("#wsNotes").value.trim() || "none" });
    toast("Saved."); await loadAgents(); openLinks();
  });
}

/* ── the team ── */
async function openTeam() {
  if (!ag.data) await loadAgents();
  const team = ag.data.team || [];
  const by = (a) => a.created_by === "built-in" ? "starter" : a.created_by === "you" ? "made by you" : a.created_by === "jarvis" ? "made by JARVIS" : "made by an agent";
  openModal("Agent team", `
    <p class="muted" style="margin:0;font-size:12.5px">The lead agent delegates to these specialists and picks their model per task. Agents can add new specialists themselves when a job needs one.</p>
    <ul class="team-list">${team.map((a) => `<li><div class="who"><b>${esc(a.name)}</b> <span class="tag">${esc(a.model)}</span><small>${esc(a.description)} · ${by(a)}</small></div>
      <span class="row" style="gap:4px;flex-wrap:nowrap"><button type="button" class="mini" data-edit="${esc(a.name)}">Edit</button><button type="button" class="mini" data-del="${esc(a.name)}">✕</button></span></li>`).join("")}</ul>
    <details id="agNew"><summary class="mini" style="display:inline-block">+ New specialist</summary>
      <label>Name<input id="tName" placeholder="seo-expert"></label>
      <label>When to use it<input id="tDesc" placeholder="Improves search rankings: meta tags, content, site speed."></label>
      <label>Instructions<textarea id="tPrompt" rows="5" placeholder="You are an SEO specialist. …"></textarea></label>
      <div class="row"><label>Model<select id="tModel"><option value="sonnet">sonnet</option><option value="haiku">haiku</option><option value="opus">opus</option><option value="fable">fable</option><option value="inherit">same as lead</option></select></label>
        <label>Tools (empty = all)<input id="tTools" placeholder="Read, Grep, Glob, WebSearch"></label></div>
      <button class="btn primary wide" type="submit">Save specialist</button>
    </details>`, true);
  $$("[data-edit]").forEach((b) => b.onclick = () => {
    const a = team.find((x) => x.name === b.dataset.edit); if (!a) return;
    $("#agNew").open = true; $("#tName").value = a.name; $("#tDesc").value = a.description; $("#tPrompt").value = a.prompt;
    $("#tModel").value = a.model; $("#tTools").value = a.tools; $("#tName").scrollIntoView({ block: "center" });
  });
  $$("[data-del]").forEach((b) => b.onclick = guard(async () => {
    if (!confirm(`Remove ${b.dataset.del} from the team?`)) return;
    await api(`/api/agents/team/${encodeURIComponent(b.dataset.del)}`, { method: "DELETE" }); await loadAgents(); openTeam();
  }));
  $("#projectForm").onsubmit = guard(async (e) => {
    e.preventDefault();
    await postJSON("/api/agents/team", { name: $("#tName").value, description: $("#tDesc").value, instructions: $("#tPrompt").value, tools: $("#tTools").value, model: $("#tModel").value });
    toast("Specialist saved."); await loadAgents(); openTeam();
  });
}

/* ── live events from the server ── */
function agNotify(title, body) {
  try {
    if ("Notification" in window && Notification.permission === "granted" && document.visibilityState !== "visible")
      navigator.serviceWorker?.ready.then((r) => r.showNotification(title, { body, icon: "/icons/icon-192.png", tag: "jarvis-agents" }));
  } catch {}
}
window.onAgentEvent = (ev) => {
  if (ev.type === "agent_approval") {
    chime([880, 660]); toast(`🤖 ${agName(ev.agent)} needs your OK: ${String(ev.summary || "").split("\n")[0].slice(0, 120)}`);
    agNotify("An agent needs your OK", String(ev.summary || "").slice(0, 160));
  } else if (ev.type === "agent_done") {
    const word = { done: "finished", failed: "failed", limited: "hit your usage limit", cloud: "is running in the cloud" }[ev.status] || ev.status;
    toast(`🤖 ${ev.project ? ev.project + ": " : ""}${agName(ev.agent)} ${word}.`, ev.status === "failed" ? "bad" : "");
    agNotify(`Agent ${word}`, `${ev.project || ""} — ${String(ev.summary || "").slice(0, 160)}`);
  } else if (ev.type === "agent_note") {
    toast(`🤖 ${ev.message}`); agNotify("Message from your agents", ev.message);
  }
  reloadAgentsSoon();
};

el$("#agentAssignBtn").addEventListener("click", () => window.openAssign());
el$("#agentTeamBtn").addEventListener("click", guard(openTeam));
el$("#agentLinkBtn").addEventListener("click", guard(openLinks));
setInterval(() => { if (document.visibilityState === "visible" && !state.offline && (ag.data?.runs || []).some((r) => agActive(r.status))) window.loadAgents(); }, 15000);

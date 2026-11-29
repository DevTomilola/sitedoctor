const state = {
  currentAudit: null,
  sevFilter: "all",
  view: "dashboard",
};

const $ = (id) => document.getElementById(id);

function toast(msg) {
  const el = $("toast");
  el.hidden = false;
  el.textContent = msg;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 4200);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const text = await res.text();
  let data;
  try { data = text ? JSON.parse(text) : {}; }
  catch { data = { raw: text }; }
  if (!res.ok) {
    const err = data.detail || data.error || data.message || res.statusText;
    throw new Error(typeof err === "string" ? err : JSON.stringify(err));
  }
  return data;
}

function hostOf(url) {
  try { return new URL(url).host; } catch { return url; }
}

function setView(name) {
  state.view = name;
  document.querySelectorAll(".view").forEach((el) => {
    el.hidden = el.id !== `view-${name}`;
  });
  document.querySelectorAll(".nav button").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === name);
  });
  if (name === "proof") loadProof();
  if (name === "connectors") loadConnectors();
  if (name === "watchdog") loadWatchdog();
  if (name === "chat") loadChat();
}

function normalizeInput(raw) {
  const value = raw.trim();
  if (!value) return "";
  if (/^https?:\/\//i.test(value)) return value;
  return "https://" + value;
}

async function runAudit(url) {
  const btn = $("audit-btn");
  btn.disabled = true;
  btn.textContent = "Auditing…";
  try {
    const audit = await api("/api/audit", { method: "POST", body: JSON.stringify({ url }) });
    showAudit(audit);
    await Promise.all([loadHistory(), loadDrafts(), loadConnectors()]);
    toast(`Audit complete — ${audit.score}/100`);
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Audit now";
  }
}

function showAudit(audit) {
  state.currentAudit = audit;
  $("empty-state").hidden = true;
  $("audit-workspace").hidden = false;
  $("score-mini").hidden = false;
  $("score-mini-num").textContent = audit.score ?? "—";
  $("score-value").textContent = audit.score ?? "—";
  $("audit-host").textContent = hostOf(audit.url);
  $("audit-summary").textContent = audit.summary || "";
  paintScore(audit.score ?? 0);
  const counts = { critical: 0, warn: 0, info: 0, pass: 0 };
  (audit.findings || []).forEach((f) => { counts[f.severity] = (counts[f.severity] || 0) + 1; });
  $("audit-stats").innerHTML = Object.entries(counts)
    .map(([k, v]) => `<span class="stat ${k}">${v} ${k}</span>`)
    .join("");
  const analysis = audit.meta && audit.meta.analysis;
  $("analysis-body").textContent = analysis
    || "Local checklist is ready. When Ollama Cloud has usage credits, SiteDoctor writes a full diagnosis through the Sprites gateway.";
  const provider = audit.meta && (audit.meta.analysis_model ? `${audit.meta.analysis_provider}/${audit.meta.analysis_model}` : audit.meta.analysis_provider);
  $("analysis-tag").textContent = provider || (analysis ? "agent" : "local");
  $("analysis-tag").classList.toggle("good", Boolean(analysis));
  renderDiff(audit.meta && audit.meta.diff);
  renderFindings();
}

function paintScore(score) {
  const circ = 2 * Math.PI * 52;
  const offset = circ * (1 - Math.max(0, Math.min(100, score)) / 100);
  const arc = $("score-arc");
  arc.style.strokeDasharray = String(circ);
  arc.style.strokeDashoffset = String(offset);
  arc.style.stroke = score >= 85 ? "#3ee0c5" : score >= 65 ? "#ffb020" : "#ff5d6c";
}

function renderDiff(diff) {
  const card = $("diff-card");
  if (!diff || !diff.has_previous) { card.hidden = true; return; }
  card.hidden = false;
  const delta = diff.score_delta || 0;
  const sign = delta > 0 ? "+" : "";
  $("diff-tag").textContent = `${sign}${delta} score`;
  $("diff-tag").className = "tag " + (delta >= 0 ? "good" : "bad");
  const bits = [];
  if ((diff.regressed || []).length) bits.push(`<strong>${diff.regressed.length} regression(s)</strong>`);
  if ((diff.new || []).length) bits.push(`${diff.new.length} new`);
  if ((diff.resolved || []).length) bits.push(`${diff.resolved.length} resolved`);
  $("diff-body").innerHTML = `<p>Compared with previous audit <code>${diff.previous_id || ""}</code> (score ${diff.previous_score}). ${bits.join(" · ")}</p>`;
}

function renderFindings() {
  const findings = (state.currentAudit && state.currentAudit.findings) || [];
  const filtered = state.sevFilter === "all" ? findings : findings.filter((f) => f.severity === state.sevFilter);
  $("findings").innerHTML = filtered.map((f) => `
    <div class="finding">
      <div class="row">
        <h4>${escapeHtml(f.title)}</h4>
        <span class="sev ${f.severity}">${f.severity} · ${f.category}</span>
      </div>
      <p>${escapeHtml(f.detail || "")}</p>
      ${f.remediation ? `<p><strong>Fix:</strong> ${escapeHtml(f.remediation)}</p>` : ""}
      ${f.evidence ? `<div class="evidence">${escapeHtml(String(f.evidence).slice(0, 400))}</div>` : ""}
    </div>
  `).join("") || `<p class="muted">No findings in this filter.</p>`;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function loadHistory() {
  const data = await api("/api/audits?limit=12");
  $("history").innerHTML = (data.audits || []).map((a) => `
    <button type="button" data-audit="${a.id}">
      <strong>${escapeHtml(hostOf(a.url))}</strong>
      <span class="muted"> · ${a.score ?? "—"}/100 · ${fmtTime(a.started_at)}</span>
    </button>
  `).join("") || `<p class="muted">No audits yet.</p>`;
  $("history").querySelectorAll("button[data-audit]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const audit = await api(`/api/audits/${btn.dataset.audit}`);
      showAudit(audit);
      setView("dashboard");
    });
  });
  if (!state.currentAudit && data.audits && data.audits[0] && data.audits[0].status === "complete") {
    showAudit(data.audits[0]);
  }
}

function fmtTime(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString();
}

async function loadWatchdog() {
  const data = await api("/api/sites");
  const wd = data.watchdog || {};
  $("watchdog-tag").textContent = wd.running ? `${(data.sites || []).filter((s) => s.enabled).length} watched` : "stopped";
  $("watchdog-tag").className = "tag " + (wd.running ? "good" : "");
  $("watch-list").innerHTML = (data.sites || []).map((s) => `
    <div class="watch-item">
      <div>
        <strong>${escapeHtml(s.url)}</strong>
        <div class="muted tiny">every ${s.interval_minutes} min · last ${s.last_run_at ? fmtTime(s.last_run_at) : "never"}</div>
      </div>
      <div class="hint-row">
        <button class="btn" data-run="${s.id}">Run now</button>
        <button class="btn danger" data-del="${s.id}">Remove</button>
      </div>
    </div>
  `).join("") || `<p class="muted">No sites on the watchdog yet.</p>`;
  $("watch-list").querySelectorAll("[data-run]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const audit = await api(`/api/sites/${btn.dataset.run}/run`, { method: "POST" });
        showAudit(audit);
        setView("dashboard");
        toast("Watchdog audit finished");
      } catch (err) { toast(err.message); }
      finally { btn.disabled = false; loadWatchdog(); }
    });
  });
  $("watch-list").querySelectorAll("[data-del]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/sites/${btn.dataset.del}`, { method: "DELETE" });
      loadWatchdog();
    });
  });
}

async function loadChat() {
  const data = await api("/api/chat");
  const log = $("chat-log");
  log.innerHTML = (data.messages || []).map((m) =>
    `<div class="bubble ${m.role}">${escapeHtml(m.content)}</div>`
  ).join("") || `<div class="muted">Try: audit https://example.com — or watch fly.io daily.</div>`;
  log.scrollTop = log.scrollHeight;
}

async function sendChat(message) {
  const log = $("chat-log");
  log.insertAdjacentHTML("beforeend", `<div class="bubble user">${escapeHtml(message)}</div>`);
  log.scrollTop = log.scrollHeight;
  try {
    const res = await api("/api/chat", { method: "POST", body: JSON.stringify({
      message,
      audit_id: state.currentAudit && state.currentAudit.id,
    })});
    const text = res.message && res.message.content || "";
    log.insertAdjacentHTML("beforeend", `<div class="bubble assistant">${escapeHtml(text)}</div>`);
    if (res.extras && res.extras.audit) showAudit(res.extras.audit);
    if (res.extras && res.extras.draft) loadDrafts();
    if (res.action === "watch" || res.action === "watch_fly_apps") loadWatchdog();
    if (res.extras && res.extras.fly_apps) {
      const html = renderFlyApps(res.extras.fly_apps);
      ["fly-apps", "fly-apps-conn"].forEach((id) => { const el = $(id); if (el) el.innerHTML = html; });
      bindFlyAppButtons();
    }
  } catch (err) {
    log.insertAdjacentHTML("beforeend", `<div class="bubble assistant">${escapeHtml(err.message)}</div>`);
  }
  log.scrollTop = log.scrollHeight;
}

async function loadDrafts() {
  const data = await api("/api/drafts");
  $("drafts").innerHTML = (data.drafts || []).map((d) => `
    <div class="draft">
      <div class="row">
        <strong>${escapeHtml(d.kind)}</strong>
        <span class="tag ${d.status === "executed" ? "good" : d.status === "failed" ? "bad" : ""}">${d.status}</span>
      </div>
      <p class="muted tiny">${escapeHtml((d.payload && (d.payload.title || d.payload.filename || d.payload.repo)) || d.id)}</p>
      ${d.status === "pending" ? `<div class="actions">
        <button class="btn primary" data-approve="${d.id}">Approve &amp; execute</button>
        <button class="btn danger" data-reject="${d.id}">Reject</button>
      </div>` : (d.result && d.result.html_url ? `<p class="tiny"><a href="${d.result.html_url}" target="_blank" rel="noopener">Open result</a></p>` : "")}
    </div>
  `).join("") || `<p class="muted tiny">No drafts yet.</p>`;
  $("drafts").querySelectorAll("[data-approve]").forEach((btn) => {
    btn.addEventListener("click", () => executeDraft(btn.dataset.approve, true));
  });
  $("drafts").querySelectorAll("[data-reject]").forEach((btn) => {
    btn.addEventListener("click", () => executeDraft(btn.dataset.reject, false));
  });
}

async function executeDraft(id, approved) {
  try {
    const res = await api(`/api/drafts/${id}/execute`, { method: "POST", body: JSON.stringify({ approved }) });
    toast(approved ? (res.ok ? "Executed via Sprites gateway" : res.error) : "Draft rejected");
    loadDrafts();
  } catch (err) { toast(err.message); }
}

async function draftGithub(kind) {
  if (!state.currentAudit) return toast("Run an audit first.");
  const repo = $("repo-input").value.trim();
  if (!repo) return toast("Enter a GitHub repo as owner/name.");
  try {
    await api("/api/github/draft", { method: "POST", body: JSON.stringify({ audit_id: state.currentAudit.id, repo, kind }) });
    toast("Draft ready — approve it to send through the GitHub connector.");
    loadDrafts();
  } catch (err) { toast(err.message); }
}

async function draftBox() {
  if (!state.currentAudit) return toast("Run an audit first.");
  try {
    await api("/api/box/draft", { method: "POST", body: JSON.stringify({ audit_id: state.currentAudit.id }) });
    toast("Box archive draft ready — approve to upload.");
    loadDrafts();
  } catch (err) { toast(err.message); }
}

async function loadProof() {
  const proof = await api("/api/proof");
  $("proof-tag").textContent = proof.clean ? "clean" : "attention";
  $("proof-tag").className = "tag " + (proof.clean ? "good" : "bad");
  $("proof-headline").textContent = proof.headline;
  document.querySelector(".proof-hero").classList.toggle("clean", proof.clean);
  $("proof-facts").innerHTML = `
    <dt>Runtime</dt><dd>${proof.inside_sprite ? "Inside a Fly.io Sprite" : "Local preview (not a Sprite)"}</dd>
    <dt>Gateway URL</dt><dd>${escapeHtml(proof.gateway.origin)}</dd>
    <dt>Auth</dt><dd>${escapeHtml(proof.gateway.auth_mechanism)}</dd>
    <dt>Auth header sent</dt><dd>${proof.gateway.auth_header_ever_sent ? "YES — unexpected" : "never"}</dd>
    <dt>Discover</dt><dd>${escapeHtml(proof.gateway.list_endpoint)}</dd>
  `;
  $("proof-env").innerHTML = (proof.environment_hits || []).length
    ? proof.environment_hits.map((h) => `<div class="scan-item"><strong>${escapeHtml(h.name)}</strong><div class="muted tiny">${escapeHtml(h.reason)} · value hidden</div></div>`).join("")
    : `<p class="muted">No provider API keys in the process environment.</p>`;
  $("proof-fs").innerHTML = (proof.filesystem_hits || []).length
    ? proof.filesystem_hits.map((h) => `<div class="scan-item"><strong>${escapeHtml(h.path)}</strong><div class="muted tiny">${escapeHtml(h.reason)}</div></div>`).join("")
    : `<p class="muted">No credential files found in the shallow scan.</p>`;
  renderLogs(proof.live_gateway_calls || []);
}

function renderLogs(rows) {
  $("gateway-log").innerHTML = rows.length ? rows.map((e) => `
    <div class="row">
      <span>${fmtTime(e.ts)}</span>
      <span>${escapeHtml(e.provider || "gateway")}</span>
      <span>${escapeHtml(e.method)}</span>
      <span>${escapeHtml(e.path || e.url || "")}</span>
      <span class="${e.ok ? "ok" : "bad"}">${e.status ?? e.error ?? ""}</span>
    </div>
  `).join("") : `<p class="muted">No gateway calls yet. An audit plus connector discovery will appear here.</p>`;
}



function llmDetail(cap) {
  const conn = (cap && (cap.connector || cap.ollama || cap.openrouter)) || {};
  const preferred = (cap && cap.preferred) || "";
  const model = (cap && cap.model) || "";
  const cid = conn.connection_id || "";
  let detail = preferred === "ollama"
    ? "Ollama Cloud (BYOK partner connector) — primary LLM for diagnosis and chat"
    : "OpenRouter (managed or BYOK) / Ollama Cloud (BYOK)";
  if (model) detail += " · " + model;
  if (cid) detail += " · " + cid;
  return detail;
}

function githubDetail(cap) {
  const conn = (cap && cap.connector) || {};
  const account = (cap && cap.account) || conn.account || conn.display_name || conn.username || "";
  const cid = conn.connection_id || "";
  let detail = "OAuth partner connector — issues & pull requests after your approval";
  if (account) detail += " · @" + account;
  if (cid) detail += " · " + cid;
  return detail;
}

async function loadConnectors() {
  const data = await api("/api/connectors");
  $("conn-tag").textContent = data.ok ? "discovered" : (data.inside_sprite ? "error" : "local preview");
  $("conn-tag").className = "tag " + (data.ok ? "good" : "");
  $("conn-message").textContent = data.message || "";
  $("runtime-pill").textContent = data.inside_sprite ? "Running on a Sprite" : "Local preview";
  $("runtime-pill").className = "pill " + (data.inside_sprite ? "ok" : "warn");
  const caps = data.capabilities || {};
  const fly = caps.fly_machines || {};
  const flyId = fly.connection_id || (fly.connector && fly.connector.connection_id) || "";
  const cards = [
    { key: "llm", name: "LLM", detail: llmDetail(caps.llm), cap: caps.llm },
    { key: "github", name: "GitHub", detail: githubDetail(caps.github), cap: caps.github },
    { key: "pinecone", name: "Pinecone", detail: "BYOK — semantic memory of past findings", cap: caps.pinecone },
    { key: "box", name: "Box", detail: "OAuth — archive Markdown reports after approval", cap: caps.box },
    { key: "fly_machines", name: "Fly.io Machines", detail: "custom_api gateway — list apps and watch .fly.dev URLs" + (flyId ? " · " + flyId : ""), cap: fly },
  ];
  $("conn-grid").innerHTML = cards.map((c) => {
    const on = c.cap && c.cap.available;
    const pref = c.cap && (c.cap.preferred || c.cap.style || (c.cap.connector && c.cap.connector.provider) || "");
    return `<div class="conn ${on ? "on" : ""}">
      <div class="card-head"><h3>${c.name}</h3><span class="tag ${on ? "good" : ""}">${on ? "attached" : "dark"}</span></div>
      <p class="muted tiny">${c.detail}${pref ? " · " + pref : ""}</p>
    </div>`;
  }).join("");
}

async function discoverFlyApps() {
  const targets = ["fly-apps", "fly-apps-conn"].map($).filter(Boolean);
  targets.forEach((el) => { el.innerHTML = `<p class="muted">Querying the Fly.io Machines gateway…</p>`; });
  try {
    const data = await api("/api/fly/apps");
    const html = renderFlyApps(data);
    targets.forEach((el) => { el.innerHTML = html; });
    bindFlyAppButtons();
    if (data.ok) toast(`Found ${data.count || 0} Fly.io app(s) via the gateway`);
    else toast(data.error || "Fly.io Machines discovery failed");
  } catch (err) {
    targets.forEach((el) => { el.innerHTML = `<p class="muted">${escapeHtml(err.message)}</p>`; });
    toast(err.message);
  }
}

function renderFlyApps(data) {
  if (!data.ok && !(data.apps || []).length) {
    return `<p class="muted">${escapeHtml(data.error || "Fly.io Machines connector is not available yet.")}</p>`;
  }
  const apps = data.apps || [];
  if (!apps.length) {
    return `<p class="muted">Gateway returned ${data.status || "OK"} for org <code>${escapeHtml(data.org_slug || "")}</code>, but no apps were listed.</p>`;
  }
  const rows = apps.map((a) => `
    <div class="watch-item">
      <div>
        <strong>${escapeHtml(a.name)}</strong>
        <div class="muted tiny">${escapeHtml(a.url)}${a.status ? " · " + escapeHtml(a.status) : ""}</div>
      </div>
      <button class="btn" data-watch-fly="${escapeHtml(a.url)}">Watch</button>
    </div>
  `).join("");
  return rows + `<div class="hint-row" style="margin-top:10px"><button class="btn primary" type="button" id="watch-all-fly">Watch all ${apps.length} app(s)</button></div>`;
}

function bindFlyAppButtons() {
  document.querySelectorAll("[data-watch-fly]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api("/api/fly/apps/watch", { method: "POST", body: JSON.stringify({ urls: [btn.dataset.watchFly] }) });
        toast("Added to the watchdog");
        loadWatchdog();
        setView("watchdog");
      } catch (err) { toast(err.message); }
    });
  });
  const all = $("watch-all-fly");
  if (all) {
    all.addEventListener("click", async () => {
      try {
        const res = await api("/api/fly/apps/watch", { method: "POST", body: JSON.stringify({}) });
        toast(`Watching ${res.count} Fly.io app(s)`);
        loadWatchdog();
        setView("watchdog");
      } catch (err) { toast(err.message); }
    });
  }
}

function bind() {
  document.querySelectorAll(".nav button").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  });
  $("audit-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const url = normalizeInput($("url-input").value);
    if (url) runAudit(url);
  });
  document.querySelectorAll("[data-demo]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("url-input").value = btn.dataset.demo.replace(/^https?:\/\//, "");
      runAudit(btn.dataset.demo);
    });
  });
  $("severity-filters").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-sev]");
    if (!btn) return;
    state.sevFilter = btn.dataset.sev;
    $("severity-filters").querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
    renderFindings();
  });
  $("watch-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/sites", {
        method: "POST",
        body: JSON.stringify({
          url: normalizeInput($("watch-url").value),
          interval_minutes: Number($("watch-interval").value),
        }),
      });
      $("watch-url").value = "";
      loadWatchdog();
      toast("Site added to the watchdog");
    } catch (err) { toast(err.message); }
  });
  $("chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $("chat-input");
    const msg = input.value.trim();
    if (!msg) return;
    input.value = "";
    sendChat(msg);
  });
  $("draft-issue").addEventListener("click", () => draftGithub("issue"));
  $("draft-pr").addEventListener("click", () => draftGithub("pr"));
  $("draft-box").addEventListener("click", () => draftBox());
  $("refresh-logs").addEventListener("click", async () => {
    const data = await api("/api/gateway-logs");
    renderLogs(data.live || []);
  });
  ["discover-fly-btn", "discover-fly-btn-conn"].forEach((id) => {
    const btn = $(id);
    if (btn) btn.addEventListener("click", discoverFlyApps);
  });
}

async function boot() {
  bind();
  try {
    await Promise.all([loadConnectors(), loadHistory(), loadDrafts(), loadWatchdog()]);
  } catch (err) {
    toast("Could not reach the SiteDoctor API: " + err.message);
  }
}

boot();

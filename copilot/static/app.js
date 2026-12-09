"use strict";

let token = "";
let currentRun = null;
let user = null;
let conversationId = null;

const $ = (id) => document.getElementById(id);

const escapeHTML = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const isOperator = () => user?.role === "operator";

function notify(message) {
  $("notice").textContent = message;
  $("notice").hidden = !message;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}`, ...options.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `Request failed (${response.status})`);
  }
  return response;
}

/* ---------- Connection ---------- */

$("new-conversation").addEventListener("click", () => {
  conversationId = null;
  $("conversation-label").textContent = "New conversation";
});

$("connect-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  token = $("token").value.trim();
  notify("");
  try {
    user = await (await api("/api/me")).json();
    const incidents = await (await api("/api/incidents")).json();
    $("incident").innerHTML =
      '<option value="">Resolve from question</option>' +
      incidents
        .map(
          (i) =>
            `<option value="${escapeHTML(i.id)}">${escapeHTML(i.id.split(":").pop())} · ${escapeHTML(i.title)} · ${escapeHTML(i.category)} · ` +
            `${escapeHTML(i.started_at.slice(0, 10))}</option>`,
        )
        .join("");
    $("connection").hidden = true;
    $("token").value = "";
    $("analyze").disabled = false;
    $("upload-form").hidden = !isOperator();
    $("profile-actor").textContent = `${user.actor} · ${user.role}`;
    const fallbacks = user.fallback_models?.length ? ` (fallback ${user.fallback_models.join(", ")})` : "";
    $("mode").textContent =
      user.retrieval === "gemini"
        ? `Gemini embeddings + FAISS + BM25 · ${user.generation_model}${fallbacks}`
        : "Offline BM25 · extractive mode";
    if ((user.retrieval === "gemini" || user.generation === "gemini") && !user.gemini_configured) {
      notify("Setup: fill GEMINI_API_KEY in your .env file and restart the server. Your database is already ready.");
    }
    await loadTickets();
  } catch (error) {
    token = "";
    notify(error.message);
  }
});

/* ---------- Incident investigation (SSE) ---------- */

const progressLabels = {
  started: "Resolving the incident…",
  resolve: "Planning bounded search queries…",
  decompose: "Retrieving evidence: query rewrite, cached embeddings, hybrid search and reranking…",
  retrieve: "Joining customer and subscription records…",
  synthesize: "Writing a cited answer and ticket notes…",
  generate: "Checking each claim and note against its sources…",
  verify: "Saving the proposal for your approval…",
};

$("ask-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  notify("");
  currentRun = null;
  $("analyze").disabled = true;
  $("progress").hidden = false;
  $("progress").textContent = "Starting investigation…";
  $("result").hidden = true;
  $("empty-state").hidden = true;
  try {
    const body = {
      question: $("question").value.replace(/[’]/g, "'"),
      incident_id: $("incident").value || null,
      conversation_id: conversationId,
    };
    const response = await api("/api/runs/stream", { method: "POST", body: JSON.stringify(body) });
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let received = false;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const lines = frame.split("\n");
        const type = lines.find((l) => l.startsWith("event: "))?.slice(7);
        const raw = lines.filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("\n");
        if (!raw) continue;
        const data = JSON.parse(raw);
        if (type === "progress") $("progress").textContent = progressLabels[data.stage] || data.message;
        if (type === "error") throw new Error(data.message);
        if (type === "result") {
          received = true;
          currentRun = data;
          conversationId = data.conversation_id;
          $("conversation-label").textContent = "Conversation active: follow-up questions can refer to this incident";
          renderResult(data);
        }
      }
    }
    if (!received) throw new Error("Connection ended before a result arrived. No tickets were created.");
  } catch (error) {
    notify(error.message);
  } finally {
    $("analyze").disabled = false;
    $("progress").hidden = true;
  }
});

/* ---------- Rendering ---------- */

function citations(ids, sourceMap) {
  return ids
    .map((id) => {
      const source = sourceMap.get(id);
      const label = (source?.document_id || id).split(":").pop();
      return `<a class="source-chip" href="#source-${source?.index}">${escapeHTML(label)}</a>`;
    })
    .join("");
}

function draftCard(d) {
  return `<div class="card draft"><h3>${escapeHTML(d.title)}</h3><small>ASSIGNED TO ${escapeHTML(d.assigned_to)}</small>
    <pre>${escapeHTML(d.body)}</pre></div>`;
}

const noteLabels = {
  gemini_verified: "AI-written · verified against cited sources",
  template: "Standard template",
  operator_edited: "Edited by operator",
};

function proposedDraftCard(d, editable) {
  if (d.note === undefined) return draftCard(d);
  const fallback = d.note_fallback_reason
    ? ` · AI note not used (${escapeHTML(d.note_fallback_reason.replaceAll("_", " "))})`
    : "";
  const id = escapeHTML(d.customer_id);
  return `<div class="card draft"><h3>${escapeHTML(d.title)}</h3><small>ASSIGNED TO ${escapeHTML(d.assigned_to)}</small>
    <p class="note-basis">${escapeHTML(noteLabels[d.note_basis] || d.note_basis)}${fallback}</p>
    <label class="sr-only" for="note-${id}">Note for ${escapeHTML(d.customer_name)}</label>
    <textarea class="note-editor" id="note-${id}" data-customer="${id}" rows="3" maxlength="4000" ${editable ? "" : "readonly"}>${escapeHTML(d.note)}</textarea>
    <pre class="fixed-body" title="Procedure and sources are set by policy and cannot be edited">${escapeHTML(d.body.slice(d.note.length).trimStart())}</pre></div>`;
}

const authorityLabels = {
  linked: "Linked to incident",
  record: "Structured record",
  retrieved: "Retrieved by search · supporting context",
};

function renderResult(data) {
  const map = new Map(data.sources.map((s, i) => [s.id, { ...s, index: i }]));
  const v = data.verification || {};
  const aiSummary =
    data.answer_mode === "gemini"
      ? `<p class="muted">Gemini answer · ${v.accepted || 0} claims accepted · ${v.rejected || 0} rejected by verification</p>
         <section class="result-section"><h2>AI evidence summary</h2>
         ${(data.ai_findings || []).map((f) => `<div class="finding">${escapeHTML(f.text)}<div>${citations(f.source_ids, map)}</div></div>`).join("")}
         </section>`
      : "";
  const approval = data.drafts.length
    ? `<section class="result-section"><h2>Proposed follow-ups · ${data.drafts.length}</h2>
       ${data.drafts.map((d) => proposedDraftCard(d, isOperator())).join("")}
       <div id="approval" class="approval-bar">
         <p>Review the complete tickets above.${isOperator() ? " You can edit each note; the procedure and sources stay fixed." : ""}
         Approval creates these tickets in the local action ledger. Proposal expires ${escapeHTML(new Date(data.proposal.expires_at).toLocaleTimeString())}.</p>
         <button id="approve" class="button dark" ${isOperator() ? "" : "disabled"}>Approve & create ${data.drafts.length} tickets</button>
         <button id="reject" class="button secondary" ${isOperator() ? "" : "disabled"}>Reject proposal</button>
         ${isOperator() ? "" : "<p>An operator must approve this proposal.</p>"}
       </div></section>`
    : "";
  const sources = data.sources
    .map(
      (s, i) => `<details class="source" id="source-${i}"><summary>${escapeHTML(s.title)}</summary>
        <span class="source-meta">${escapeHTML(s.id)} · ${escapeHTML(s.kind)}${s.revision ? ` · revision ${s.revision}` : ""}${s.authority ? ` · ${escapeHTML(authorityLabels[s.authority] || s.authority)}` : ""}${s.superseded_by ? ` · guidance superseded by ${escapeHTML(s.superseded_by.split(":").pop())}` : ""}</span>
        <p>${escapeHTML(s.excerpt)}</p></details>`,
    )
    .join("");

  $("result").hidden = false;
  $("result").innerHTML = `
    <div class="result-header">◈ INVESTIGATION ${v.passed ? "VERIFIED AGAINST SOURCES" : "RESULT"}</div>
    <div class="result-summary">${escapeHTML(data.summary)}</div>
    ${aiSummary}
    ${v.errors?.length ? `<div class="warning">${v.errors.map(escapeHTML).join(" ")}</div>` : ""}
    ${data.time_basis ? `<p class="muted">${escapeHTML(data.time_basis)}</p>` : ""}
    <section class="result-section">${data.findings.map((f) => `<div class="finding">${escapeHTML(f.text)}<div>${citations(f.source_ids, map)}</div></div>`).join("")}</section>
    ${data.conflicts.map((c) => `<div class="warning"><strong>Conflicting evidence</strong>${escapeHTML(c.message)}<div>${citations(c.source_ids, map)}</div></div>`).join("")}
    ${data.gaps.map((g) => `<div class="warning"><strong>Information gap</strong>${escapeHTML(g.message)}</div>`).join("")}
    ${approval}
    <section class="result-section"><h2>Evidence library · ${data.sources.length}</h2>${sources}</section>
    ${v.method ? `<p class="muted">${escapeHTML(v.method)} ${escapeHTML(v.limitations)}</p>` : ""}`;

  $("approve")?.addEventListener("click", () => decide("approve"));
  $("reject")?.addEventListener("click", () => decide("reject"));
  document.querySelectorAll(".source-chip").forEach((link) =>
    link.addEventListener("click", () => {
      const target = document.querySelector(link.getAttribute("href"));
      if (target) target.open = true;
    }),
  );
}

/* ---------- Approval ---------- */

function editedNotes() {
  const notes = {};
  document.querySelectorAll(".note-editor").forEach((editor) => {
    const draft = currentRun.drafts.find((d) => d.customer_id === editor.dataset.customer);
    const value = editor.value.trim();
    if (draft && value && value !== draft.note) notes[draft.customer_id] = value;
  });
  return notes;
}

async function decide(decision) {
  if (!currentRun?.proposal) return;
  $("approve").disabled = true;
  $("reject").disabled = true;
  notify("");
  try {
    const proposal = currentRun.proposal;
    const notes = decision === "approve" ? editedNotes() : {};
    const edits = Object.keys(notes).length;
    const body = { digest: proposal.digest, decision, ...(edits ? { notes } : {}) };
    const path = `/api/proposals/${encodeURIComponent(proposal.id)}/decision`;
    const receipt = await (await api(path, { method: "POST", body: JSON.stringify(body) })).json();
    document.querySelectorAll(".note-editor").forEach((editor) => {
      editor.readOnly = true;
    });
    $("approval").className = "receipt";
    $("approval").textContent =
      decision === "approve"
        ? `${receipt.tickets.length} follow-ups recorded${edits ? `, ${edits} with your edited note` : ""}. Existing tickets are reused to prevent duplicates.`
        : "Proposal rejected. No tickets were created by this decision.";
    await loadTickets();
  } catch (error) {
    notify(error.message);
    $("approve").disabled = false;
    $("reject").disabled = false;
  }
}

/* ---------- Other panels ---------- */

async function loadTickets() {
  const tickets = await (await api("/api/tickets")).json();
  $("ticket-count").textContent = tickets.length;
  $("tickets-list").innerHTML = tickets.length
    ? tickets.map(draftCard).join("")
    : '<div class="empty-state">No tickets yet. Review and approve a proposal to create follow-ups.</div>';
}

async function loadAudit() {
  const events = await (await api("/api/audit")).json();
  const rows = events
    .map(
      (e) => `<tr><td>${escapeHTML(new Date(e.created_at).toLocaleString())}</td><td>${escapeHTML(e.action)}</td>
        <td>${escapeHTML(e.actor)}</td><td>${escapeHTML(JSON.stringify(e.details))}</td></tr>`,
    )
    .join("");
  $("audit-list").innerHTML = events.length
    ? `<div class="table-wrap"><table class="audit-table"><thead><tr><th>TIME</th><th>ACTION</th><th>ACTOR</th><th>DETAILS</th></tr></thead><tbody>${rows}</tbody></table></div>`
    : '<div class="empty-state">No activity yet.</div>';
}

function verificationLabel(v) {
  if (v?.passed === true) return "Source checks passed";
  if (v?.passed === false) return "Needs review";
  if (v) return `${v.accepted ?? 0} accepted / ${v.rejected ?? 0} rejected`;
  return "No result";
}

async function loadMetrics() {
  const data = await (await api("/api/metrics")).json();
  const card = (label, value) => `<div class="metric-card"><small>${label}</small><strong>${value}</strong></div>`;
  const rows = data.recent
    .map((r) => {
      const notes = [...(r.degraded_stages || []).map((s) => `${s} skipped`), ...(r.model_fallbacks || []).map((f) => `fallback → ${f.to}`)];
      return `<tr><td>${escapeHTML(r.operation)}</td>
        <td><span class="status-pill ${r.status === "error" ? "error" : ""}">${escapeHTML(r.status)}</span></td>
        <td>${r.latency_ms} ms</td><td>${escapeHTML(verificationLabel(r.verification))}</td>
        <td>${escapeHTML(notes.join(", ") || "—")}</td>
        <td>${r.estimated_usd === null ? "Unknown" : r.estimated_usd.toFixed(6)}</td></tr>`;
    })
    .join("");
  $("metrics-list").innerHTML = `<div class="metric-grid">
      ${card("Operations", data.count)}
      ${card("Median latency", `${data.p50_ms ?? "—"} <span>ms</span>`)}
      ${card("95th percentile", `${data.p95_ms ?? "—"} <span>ms</span>`)}
      ${card("Error rate", data.error_rate === null ? "—" : `${(100 * data.error_rate).toFixed(1)}%`)}
    </div>
    <div class="table-wrap"><table class="audit-table"><thead><tr><th>Operation</th><th>Status</th><th>Latency</th>
      <th>Verification</th><th>Degraded</th><th>Estimated USD</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

const panelLabels = {
  workspace: "Knowledge & action",
  knowledge: "Knowledge library",
  tickets: "Follow-up tickets",
  audit: "Activity log",
  metrics: "Monitoring",
};

document.querySelectorAll(".nav").forEach((button) =>
  button.addEventListener("click", async () => {
    notify("");
    document.querySelectorAll(".nav").forEach((b) => {
      b.classList.toggle("active", b === button);
      b.setAttribute("aria-current", b === button ? "page" : "false");
    });
    document.querySelectorAll(".panel").forEach((p) => {
      p.hidden = p.id !== `${button.dataset.panel}-panel`;
    });
    $("page-label").textContent = panelLabels[button.dataset.panel];
    if (!token && button.dataset.panel !== "workspace") return notify("Connect to the workspace first.");
    try {
      if (button.dataset.panel === "tickets") await loadTickets();
      if (button.dataset.panel === "audit") await loadAudit();
      if (button.dataset.panel === "metrics") await loadMetrics();
    } catch (error) {
      notify(error.message);
    }
  }),
);

/* ---------- Knowledge library ---------- */

$("knowledge-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  notify("");
  if (!token) return notify("Connect to the workspace first.");
  $("knowledge-submit").disabled = true;
  $("knowledge-result").textContent = "Retrieving and checking source passages…";
  try {
    const body = JSON.stringify({ question: $("knowledge-question").value });
    const data = await (await api("/api/answers", { method: "POST", body })).json();
    const items = data.claims || data.quotes;
    const byId = new Map(data.sources.map((s) => [s.chunk_id, s]));
    const cards = items
      .map((q) => {
        const sources = (q.source_ids || [q.source_id])
          .map(
            (id) => `<details class="source"><summary>${escapeHTML(byId.get(id)?.title || id)}</summary>
              <small>${escapeHTML(id)}</small><p>${escapeHTML(byId.get(id)?.excerpt || "")}</p></details>`,
          )
          .join("");
        return `<div class="card draft">${q.title ? `<h3>${escapeHTML(q.title)}</h3>` : ""}<p class="finding">${escapeHTML(q.text)}</p>${sources}</div>`;
      })
      .join("");
    $("knowledge-result").innerHTML = `<section class="result-section">
      <h2>${items.length ? "Cited answer" : "Insufficient evidence"}</h2>
      <p class="muted">${escapeHTML(data.mode)} · ${data.verification.accepted} accepted · ${data.verification.rejected} rejected</p>
      ${cards}<p class="muted">${escapeHTML(data.verification.limitation)}</p></section>`;
  } catch (error) {
    notify(error.message);
    $("knowledge-result").textContent = "";
  } finally {
    $("knowledge-submit").disabled = false;
  }
});

$("upload-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  notify("");
  $("upload-submit").disabled = true;
  try {
    const body = JSON.stringify({
      id: $("upload-id").value.trim(),
      title: $("upload-title").value.trim(),
      kind: $("upload-kind").value,
      body: $("upload-body").value,
    });
    const result = await (await api("/api/documents", { method: "POST", body })).json();
    $("upload-result").textContent = result.quarantined
      ? `${result.id} saved (revision ${result.revision}) but quarantined: it contains text that looks like a prompt-injection attempt (${result.signals.join(", ")}), so search will not return it.`
      : `${result.id} saved as revision ${result.revision}. It is now searchable.`;
  } catch (error) {
    notify(error.message);
  } finally {
    $("upload-submit").disabled = false;
  }
});

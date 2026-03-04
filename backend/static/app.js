const state = {
  teams: [],
  teamId: null,
  dashboard: null,
};

const els = {
  teamSelect: document.getElementById("team-select"),
  forceRefreshBtn: document.getElementById("force-refresh-btn"),
  nightlyBackfillBtn: document.getElementById("nightly-backfill-btn"),
  overallSummary: document.getElementById("overall-summary"),
  overallNote: document.getElementById("overall-note"),
  recommendations: document.getElementById("recommendations"),
  prList: document.getElementById("pr-list"),
  reportCount: document.getElementById("report-count"),
  actionStatus: document.getElementById("action-status"),
  prdForm: document.getElementById("prd-form"),
  prdLink: document.getElementById("prd-link"),
  prdFile: document.getElementById("prd-file"),
  prdSource: document.getElementById("prd-source"),
  chatBtn: document.getElementById("chat-btn"),
  chatQuestion: document.getElementById("chat-question"),
  chatResponse: document.getElementById("chat-response"),
};

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `Request failed: ${res.status}`);
  }
  if (res.status === 204) return null;
  return res.json();
}

function readErrorMessage(error) {
  const raw = String(error?.message || "Unknown error");
  try {
    const parsed = JSON.parse(raw);
    if (parsed.detail) return parsed.detail;
  } catch (_) {}
  return raw;
}

function setStatus(message, isError = false) {
  els.actionStatus.textContent = message;
  els.actionStatus.style.color = isError ? "#b91c1c" : "#334155";
}

function scoreClass(score) {
  if (score <= 2) return "score-low";
  if (score <= 4) return "score-mid";
  return "score-high";
}

async function loadTeams() {
  state.teams = await api("/api/teams");
  els.teamSelect.innerHTML = state.teams
    .map((team) => `<option value="${team.id}">${team.name}</option>`)
    .join("");
  if (!state.teamId && state.teams.length) {
    state.teamId = state.teams[0].id;
  }
  if (state.teamId) {
    els.teamSelect.value = String(state.teamId);
  }
}

function renderReports() {
  const reports = state.dashboard?.reports || [];
  els.reportCount.textContent = `${reports.length} reports`;

  if (!reports.length) {
    els.prList.innerHTML = `<p class="muted">No PR reports yet.</p>`;
    return;
  }

  els.prList.innerHTML = reports
    .map(
      (r) => `
      <article class="pr-card ${r.visible ? "" : "pr-card-hidden"}">
        <div class="row">
          <h3>#${r.pr_number} ${r.title}</h3>
          <span class="pill ${scoreClass(r.score)}">${r.score}/6</span>
        </div>
        <div class="meta">
          <span>Author: ${r.author}</span>
          <span>Labels: ${r.labels || "none"}</span>
          <span>${new Date(r.created_at).toLocaleString()}</span>
        </div>
        <p>${r.summary}</p>
      </article>
    `
    )
    .join("");
}

function renderDashboard() {
  const d = state.dashboard;
  if (!d) return;
  const reports = d.reports || [];
  const summary = (d.overall_summary || "").trim();
  els.overallSummary.textContent =
    summary || "No summary yet. Add PRD and run Force Refresh to generate one.";
  els.overallNote.classList.remove("warning-text");
  if (!reports.length) {
    els.overallNote.textContent = "No PR reports yet for this team.";
  } else if (reports.every((r) => (r.summary || "").includes("heuristic fallback"))) {
    els.overallNote.textContent =
      "LLM output is unavailable right now, so summaries are using heuristic fallback.";
    els.overallNote.classList.add("warning-text");
  } else {
    els.overallNote.textContent = "";
  }
  els.recommendations.textContent = d.p0_p1_recommendations || "No recommendations yet.";
  const source = (d.prd_text || "").trim();
  if (source.startsWith("http://") || source.startsWith("https://")) {
    els.prdLink.value = source;
    els.prdSource.innerHTML = `<a href="${source}" target="_blank" rel="noopener noreferrer">Current PRD link</a>`;
  } else if (source) {
    els.prdLink.value = "";
    els.prdSource.textContent = "A PRD file is currently uploaded.";
  } else {
    els.prdLink.value = "";
    els.prdSource.textContent = "No PRD uploaded yet.";
  }
  renderReports();
}

async function loadDashboard() {
  if (!state.teamId) return;
  state.dashboard = await api(`/api/teams/${state.teamId}/dashboard`);
  renderDashboard();
}

els.teamSelect.addEventListener("change", async () => {
  state.teamId = Number(els.teamSelect.value);
  await loadDashboard();
});

els.forceRefreshBtn.addEventListener("click", async () => {
  if (!state.teamId) return;
  const before = (state.dashboard?.overall_summary || "").trim();
  els.forceRefreshBtn.disabled = true;
  setStatus("Running force refresh...");
  try {
    await api(`/api/teams/${state.teamId}/force-refresh`, { method: "POST" });
    await loadDashboard();
    const after = (state.dashboard?.overall_summary || "").trim();
    if (before && before === after) {
      setStatus(
        "Force refresh complete, but summary did not change. This can happen if there are no new PR updates or LLM fallback is active.",
        true
      );
    } else {
      setStatus("Force refresh complete.");
    }
  } catch (error) {
    setStatus(`Force refresh failed: ${readErrorMessage(error)}`, true);
  } finally {
    els.forceRefreshBtn.disabled = false;
  }
});

els.nightlyBackfillBtn.addEventListener("click", async () => {
  els.nightlyBackfillBtn.disabled = true;
  setStatus("Running nightly backfill...");
  try {
    const res = await api("/api/nightly-backfill", { method: "POST" });
    await loadDashboard();
    setStatus(`Nightly backfill complete for ${res.teams_refreshed || 0} team(s).`);
  } catch (error) {
    setStatus(`Nightly backfill failed: ${readErrorMessage(error)}`, true);
  } finally {
    els.nightlyBackfillBtn.disabled = false;
  }
});

els.prdForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.teamId) return;
  const prdLink = els.prdLink.value.trim();
  const file = els.prdFile.files[0];
  if ((prdLink && file) || (!prdLink && !file)) {
    setStatus("Provide exactly one PRD source: either Google Drive link or file.", true);
    return;
  }

  const formData = new FormData();
  formData.append("prd_link", prdLink);
  if (file) formData.append("file", file);
  try {
    const res = await fetch(`/api/teams/${state.teamId}/prd`, {
      method: "POST",
      body: formData,
    });
    if (!res.ok) {
      throw new Error(await res.text());
    }
    await loadDashboard();
    setStatus("PRD saved.");
  } catch (error) {
    setStatus(`Unable to save PRD: ${readErrorMessage(error)}`, true);
  }
});

els.chatBtn.addEventListener("click", async () => {
  const q = els.chatQuestion.value.trim();
  if (!q) return;
  const data = await api(`/api/teams/${state.teamId}/chat`, {
    method: "POST",
    body: JSON.stringify({ question: q }),
  });
  els.chatResponse.textContent = data.answer;
});

async function init() {
  await loadTeams();
  await loadDashboard();
  setStatus("Ready.");
}

init().catch((err) => {
  console.error(err);
  alert("Unable to load dashboard. Check backend logs.");
});

/* Strata Console & Floating Bar Client */

const state = {
  data: null,
  ws: null,
  activeStudioId: null,
  pendingToken: null,
  recognition: null,
  listening: false,
  lastEscTs: 0,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

async function api(path, opts = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!resp.ok) {
    const txt = await resp.text();
    throw new Error(`${resp.status}: ${txt}`);
  }
  return resp.json();
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function switchTab(name) {
  $$(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
}

function renderState(data) {
  state.data = data;
  const cfg = data.config;

  $("#barModeLabel").textContent = data.safety.hard_stopped
    ? "STOPPED"
    : data.safety.paused
    ? "PAUSED"
    : cfg.mode.toUpperCase();
  $("#resumeBtn").classList.toggle("hidden", !data.safety.paused && !data.safety.hard_stopped);
  $("#activeProviderReadout").textContent = cfg.active_provider;
  $("#decisionBackendReadout").textContent = cfg.decision_backend;

  // Chat history
  const stream = $("#chatStream");
  stream.innerHTML = "";
  (data.history || []).forEach((m) => appendMessage(m.role, m.content, m.route || ""));
  stream.scrollTop = stream.scrollHeight;

  // Workflows
  const wfEl = $("#workflowsList");
  if (!data.workflows.length) {
    wfEl.innerHTML = `<p class="empty-note">No saved workflows yet. Say "save this workflow as ..." after any task.</p>`;
  } else {
    wfEl.innerHTML = data.workflows
      .map(
        (w) => `
      <div class="list-row">
        <div>
          <div class="list-row-title">${escapeHtml(w.name)}</div>
          <div class="list-row-sub">${escapeHtml(w.description)} · used ${w.use_count}×</div>
        </div>
        <div class="row-actions">
          <button onclick="runCommand('run ${escapeHtml(w.name)}')">Replay</button>
          <button onclick="deleteWorkflow('${w.id}')">Delete</button>
        </div>
      </div>`
      )
      .join("");
  }

  // Memories
  const memEl = $("#memoriesList");
  if (!data.memories.length) {
    memEl.innerHTML = `<p class="empty-note">No memories or reminders stored yet.</p>`;
  } else {
    memEl.innerHTML = data.memories
      .map(
        (m) => `
      <div class="list-row">
        <div>
          <div class="list-row-title">${escapeHtml(m.content)}</div>
          <div class="list-row-sub">${escapeHtml(m.category)}${m.due_at ? ` · ${escapeHtml(m.due_at)}` : ""}</div>
        </div>
        <button onclick="deleteMemory('${m.id}')">Delete</button>
      </div>`
      )
      .join("");
  }

  // Research
  const resEl = $("#researchList");
  if (!data.research.length) {
    resEl.innerHTML = `<p class="empty-note">No research documents pulled yet.</p>`;
  } else {
    resEl.innerHTML = data.research
      .map(
        (r) => `
      <article class="research-doc">
        <h3>${escapeHtml(r.title)}</h3>
        <a href="${escapeHtml(r.url)}" target="_blank" rel="noopener">${escapeHtml(r.url)}</a>
        <span class="mono-dim"> · ${escapeHtml(r.source)}</span>
        <pre class="research-md">${escapeHtml(r.markdown)}</pre>
      </article>`
      )
      .join("");
  }

  // Studio
  if (data.studio.length) {
    renderStudioAsset(data.studio[0]);
  }

  // Providers form
  const sel = $("#cfgProvider");
  sel.innerHTML = data.providers
    .map(
      (p) =>
        `<option value="${escapeHtml(p.id)}" ${p.id === cfg.active_provider ? "selected" : ""}>${escapeHtml(p.label)} [${p.available ? "READY" : "UNSET"}]</option>`
    )
    .join("");
  $("#cfgDecision").value = cfg.decision_backend;
  $("#cfgVoice").value = cfg.voice_provider;
  $("#keyOllama").value = cfg.secrets.ollama_base_url || "http://127.0.0.1:11434";
  $("#privacyWindows").value = (cfg.privacy_excluded_windows || []).join("\n");
}

function appendMessage(role, content, route = "") {
  const stream = $("#chatStream");
  const row = document.createElement("div");
  row.className = `msg-row ${role}`;
  row.innerHTML = `
    <div class="msg-meta">
      <strong>${role === "user" ? "You" : "Strata"}</strong>
      <span>${escapeHtml(route)}</span>
    </div>
    <div class="msg-body">${escapeHtml(content)}</div>
  `;
  stream.appendChild(row);
  stream.scrollTop = stream.scrollHeight;
}

function renderTelemetry(turnResult) {
  const stepWithDecision = (turnResult.steps || []).find((s) => s.decision);
  if (!stepWithDecision) return;
  const d = stepWithDecision.decision;
  const riskClass = d.destructive_or_spend_prob >= 0.45 ? "status-warn" : "status-ok";
  const injClass = d.prompt_injection_prob >= 0.5 ? "status-fail" : "status-ok";
  $("#telemetryView").innerHTML = `
    <table class="telemetry-table">
      <thead><tr><th>Question</th><th>Score / Result</th></tr></thead>
      <tbody>
        <tr><td>Backend / Latency</td><td>${escapeHtml(d.backend)} · ${d.latency_ms} ms</td></tr>
        <tr><td>1. Target Element</td><td>${escapeHtml(d.selected_element_label || "none")}</td></tr>
        <tr><td>2. Destructive / Spend</td><td class="${riskClass}">${(d.destructive_or_spend_prob * 100).toFixed(1)}%</td></tr>
        <tr><td>3. Prompt Injection</td><td class="${injClass}">${(d.prompt_injection_prob * 100).toFixed(1)}%</td></tr>
        <tr><td>4. Prev Step Succeeded</td><td>${(d.prev_step_succeeded_prob * 100).toFixed(1)}%</td></tr>
        <tr><td>5. Target Clarity</td><td>${d.target_clarity_score} / 3</td></tr>
        <tr><td>Gate Verdict</td><td class="${d.approved ? "status-ok" : "status-fail"}">${d.approved ? "APPROVED" : escapeHtml(d.block_reason || "BLOCKED")}</td></tr>
      </tbody>
    </table>
  `;
}

function renderStudioAsset(asset) {
  state.activeStudioId = asset.id;
  $("#studioProviderLabel").textContent = asset.provider;
  $("#studioStage").innerHTML = `<img src="/api/studio/${asset.id}/image?t=${Date.now()}" alt="${escapeHtml(asset.prompt)}" />`;
  const adj = asset.adjustments || {};
  ["warmth", "exposure", "contrast", "saturation", "sharpness"].forEach((k) => {
    const val = Number(adj[k] || 0);
    const slider = document.querySelector(`input[data-adj="${k}"]`);
    if (slider) slider.value = val;
    const label = $(`#val-${k}`);
    if (label) label.textContent = val.toFixed(2);
  });
}

async function runCommand(text, isVoice = false) {
  const cleaned = text.trim();
  if (!cleaned) return;
  appendMessage("user", cleaned, isVoice ? "voice" : "text");
  const res = await api("/api/turn", {
    method: "POST",
    body: JSON.stringify({ input: cleaned, is_voice: isVoice }),
  });
  appendMessage("assistant", res.reply, `${res.route} · ${res.latency_ms}ms`);
  renderTelemetry(res);

  if (res.studio_asset) {
    renderStudioAsset(res.studio_asset);
  }
  if (res.awaiting_confirmation && res.confirmation_token) {
    state.pendingToken = res.confirmation_token;
    $("#confirmMessage").textContent = res.reply;
    $("#confirmBanner").classList.remove("hidden");
  } else {
    $("#confirmBanner").classList.add("hidden");
  }

  if (isVoice && "speechSynthesis" in window) {
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(new SpeechSynthesisUtterance(res.reply));
  }
  await refreshState();
}

window.runCommand = runCommand;

window.deleteWorkflow = async (id) => {
  await api(`/api/workflows/${id}`, { method: "DELETE" });
  await refreshState();
};

window.deleteMemory = async (id) => {
  await api(`/api/memories/${id}`, { method: "DELETE" });
  await refreshState();
};

async function refreshState() {
  const data = await api("/api/state");
  renderState(data);
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  state.ws = ws;
  ws.onopen = () => { $("#wsIndicator").textContent = "WS: live"; };
  ws.onclose = () => {
    $("#wsIndicator").textContent = "WS: reconnecting";
    setTimeout(connectWs, 2500);
  };
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "studio_updated" && msg.data) renderStudioAsset(msg.data);
      if (msg.type === "safety_state") refreshState();
    } catch (_) {}
  };
}

function toggleVoice() {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRecognition) {
    alert("Browser Web Speech API unavailable. Configure Fish Audio Live 3 or Gemini Live in Providers.");
    return;
  }
  if (state.listening && state.recognition) {
    state.recognition.stop();
    state.listening = false;
    $("#voiceBtn").classList.remove("listening");
    $("#voiceBtn").textContent = "Mic";
    return;
  }
  const rec = new SpeechRecognition();
  rec.continuous = true;
  rec.interimResults = false;
  rec.lang = "en-US";
  rec.onstart = () => {
    state.listening = true;
    $("#voiceBtn").classList.add("listening");
    $("#voiceBtn").textContent = "Listening";
  };
  rec.onresult = (ev) => {
    // Full-duplex barge-in: cancel ongoing speech the instant user speaks
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    const transcript = ev.results[ev.results.length - 1][0].transcript;
    runCommand(transcript, true);
  };
  rec.onend = () => {
    state.listening = false;
    $("#voiceBtn").classList.remove("listening");
    $("#voiceBtn").textContent = "Mic";
  };
  state.recognition = rec;
  rec.start();
}

// Event bindings
$$(".nav-tab").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));

$("#commandForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = $("#commandInput");
  const val = inp.value;
  inp.value = "";
  await runCommand(val, false);
});

$("#voiceBtn").addEventListener("click", toggleVoice);

$("#modeToggleBtn").addEventListener("click", async () => {
  const next = state.data?.config?.mode === "safety" ? "yolo" : "safety";
  await api("/api/config", { method: "PATCH", body: JSON.stringify({ mode: next }) });
  await refreshState();
});

$("#stopBtn").addEventListener("click", async () => {
  await api("/api/safety/escape", { method: "POST" });
  await api("/api/safety/escape", { method: "POST" });
  await refreshState();
});

$("#resumeBtn").addEventListener("click", async () => {
  await api("/api/safety/resume", { method: "POST" });
  await refreshState();
});

$("#confirmApproveBtn").addEventListener("click", async () => {
  if (!state.pendingToken) return;
  const res = await api("/api/confirm", {
    method: "POST",
    body: JSON.stringify({ token: state.pendingToken, approve: true }),
  });
  state.pendingToken = null;
  $("#confirmBanner").classList.add("hidden");
  appendMessage("assistant", res.reply, "confirm");
  await refreshState();
});

$("#confirmDenyBtn").addEventListener("click", async () => {
  if (!state.pendingToken) return;
  await api("/api/confirm", {
    method: "POST",
    body: JSON.stringify({ token: state.pendingToken, approve: false }),
  });
  state.pendingToken = null;
  $("#confirmBanner").classList.add("hidden");
});

// Global double-Escape keyboard shortcut
window.addEventListener("keydown", async (e) => {
  if (e.key === "Escape") {
    const now = Date.now();
    if (now - state.lastEscTs < 600) {
      await api("/api/safety/escape", { method: "POST" });
      await api("/api/safety/escape", { method: "POST" });
      await refreshState();
    }
    state.lastEscTs = now;
  }
});

// Studio controls
$("#studioGenForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const prompt = $("#studioPromptInput").value.trim();
  if (!prompt) return;
  const asset = await api("/api/studio/generate", {
    method: "POST",
    body: JSON.stringify({ prompt }),
  });
  renderStudioAsset(asset);
});

$$("#studioSliders input[type='range']").forEach((slider) => {
  slider.addEventListener("change", async () => {
    if (!state.activeStudioId) return;
    const key = slider.dataset.adj;
    const val = parseFloat(slider.value);
    $(`#val-${key}`).textContent = val.toFixed(2);
    const asset = await api(`/api/studio/${state.activeStudioId}/adjust`, {
      method: "POST",
      body: JSON.stringify({ [key]: val }),
    });
    renderStudioAsset(asset);
  });
});

$("#studioResetBtn").addEventListener("click", async () => {
  if (!state.activeStudioId) return;
  const asset = await api(`/api/studio/${state.activeStudioId}/adjust`, {
    method: "POST",
    body: JSON.stringify({ warmth: 0, exposure: 0, contrast: 0, saturation: 0, sharpness: 0 }),
  });
  renderStudioAsset(asset);
});

// Research form
$("#researchForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const raw = $("#researchQueryInput").value.trim();
  if (!raw) return;
  const body = /^https?:\/\//i.test(raw) ? { query: raw, url: raw } : { query: raw };
  await api("/api/research", { method: "POST", body: JSON.stringify(body) });
  await refreshState();
});

// Config form
$("#configForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const patch = {
    active_provider: $("#cfgProvider").value,
    decision_backend: $("#cfgDecision").value,
    voice_provider: $("#cfgVoice").value,
    secrets: {
      gemini_api_key: $("#keyGemini").value,
      fish_api_key: $("#keyFish").value,
      firecrawl_api_key: $("#keyFirecrawl").value,
      openai_api_key: $("#keyOpenai").value,
      anthropic_api_key: $("#keyAnthropic").value,
      ollama_base_url: $("#keyOllama").value,
    },
  };
  await api("/api/config", { method: "PATCH", body: JSON.stringify(patch) });
  await refreshState();
});

$("#voiceCloneForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("#cloneName").value.trim();
  const voice_id = $("#cloneId").value.trim();
  if (!name || !voice_id) return;
  await api("/api/voice/clone", { method: "POST", body: JSON.stringify({ name, voice_id }) });
  await refreshState();
});

$("#privacyForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const lines = $("#privacyWindows").value.split("\n").map((s) => s.trim()).filter(Boolean);
  await api("/api/config", { method: "PATCH", body: JSON.stringify({ privacy_excluded_windows: lines }) });
  await refreshState();
});

// Autonomous Voice Lab
$("#runVoiceLabBtn").addEventListener("click", async () => {
  const out = $("#voiceLabOutput");
  out.innerHTML = `<p class="empty-note">Running autonomous voice test scenarios...</p>`;
  const report = await api("/api/voice-lab/run", { method: "POST" });
  out.innerHTML = `
    <div class="list-row">
      <div class="list-row-title">Result: ${report.turns_passed} / ${report.turns_total} turns passed</div>
      <span class="${report.passed ? "status-ok" : "status-fail"} mono-dim">${report.passed ? "ALL PASS" : "ISSUES FOUND"}</span>
    </div>
    ${report.scenarios
      .map(
        (sc) => `
      <div class="list-row">
        <div>
          <div class="list-row-title">${escapeHtml(sc.title)}</div>
          ${sc.turns
            .map(
              (t) =>
                `<div class="list-row-sub">[${t.passed ? "PASS" : "FAIL"} · ${escapeHtml(t.route)} · ${t.latency_ms}ms] "${escapeHtml(t.utterance)}" → ${escapeHtml(t.reply)}</div>`
            )
            .join("")}
        </div>
      </div>`
      )
      .join("")}
  `;
  await refreshState();
});

// Boot
connectWs();
refreshState();

/* Strata Console & Floating Bar Client */

const state = {
  data: null,
  ws: null,
  activeStudioId: null,
  pendingToken: null,
  recognition: null,
  listening: false,
  lastEscTs: 0,
  busy: false,
  selects: {},
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function showToast(message, isError = false) {
  const region = $("#toastRegion");
  const el = document.createElement("div");
  el.className = `toast${isError ? " error" : ""}`;
  el.textContent = message;
  region.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    setTimeout(() => el.remove(), 220);
  }, 3200);
}

function setBusy(flag) {
  state.busy = flag;
  $("#barProgress").classList.toggle("active", flag);
  $("#runBtn").disabled = flag;
}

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

function positionNavIndicator() {
  const active = $(".nav-tab.active");
  const indicator = $("#navIndicator");
  if (!active || !indicator) return;
  indicator.style.width = `${active.offsetWidth}px`;
  indicator.style.transform = `translateX(${active.offsetLeft}px)`;
}

function switchTab(name) {
  $$(".nav-tab").forEach((b) => {
    const isActive = b.dataset.tab === name;
    b.classList.toggle("active", isActive);
    b.setAttribute("aria-selected", String(isActive));
  });
  $$(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
  positionNavIndicator();
}

function setInspectorOpen(open) {
  $("#inspectorDrawer").classList.toggle("open", open);
}

const CUSTOM_PROVIDER_PRESETS = {
  blank: { name: "", base_url: "", default_model: "", api_format: "openai_compatible", requires_api_key: true },
  groq: { name: "Groq", base_url: "https://api.groq.com/openai/v1", default_model: "llama-3.3-70b-versatile", api_format: "openai_compatible", requires_api_key: true },
  deepseek: { name: "DeepSeek", base_url: "https://api.deepseek.com/v1", default_model: "deepseek-chat", api_format: "openai_compatible", requires_api_key: true },
  together: { name: "Together AI", base_url: "https://api.together.xyz/v1", default_model: "meta-llama/Llama-3.3-70B-Instruct-Turbo", api_format: "openai_compatible", requires_api_key: true },
  fireworks: { name: "Fireworks AI", base_url: "https://api.fireworks.ai/inference/v1", default_model: "accounts/fireworks/models/llama-v3p3-70b-instruct", api_format: "openai_compatible", requires_api_key: true },
  cerebras: { name: "Cerebras", base_url: "https://api.cerebras.ai/v1", default_model: "llama-3.3-70b", api_format: "openai_compatible", requires_api_key: true },
  mistral: { name: "Mistral", base_url: "https://api.mistral.ai/v1", default_model: "mistral-large-latest", api_format: "openai_compatible", requires_api_key: true },
  lmstudio: { name: "LM Studio", base_url: "http://127.0.0.1:1234/v1", default_model: "local-model", api_format: "openai_compatible", requires_api_key: false },
  vllm: { name: "vLLM / llama.cpp", base_url: "http://127.0.0.1:8000/v1", default_model: "local-model", api_format: "openai_compatible", requires_api_key: false },
};

const BUILTIN_KEY_PROVIDERS = [
  { value: "gemini", label: "Google Gemini", meta: "Decision 2 / Studio" },
  { value: "fish", label: "Fish Audio", meta: "Live 3 Voice" },
  { value: "firecrawl", label: "Firecrawl", meta: "Research" },
  { value: "openai", label: "OpenAI", meta: "Chat / API" },
  { value: "anthropic", label: "Anthropic", meta: "Claude API" },
  { value: "openrouter", label: "OpenRouter", meta: "Multi-model" },
];

function initCustomSelects() {
  const { StrataSelect } = window.StrataUI;
  state.selects.provider = new StrataSelect($("#cfgProviderMount"));
  state.selects.decision = new StrataSelect($("#cfgDecisionMount"));
  state.selects.voice = new StrataSelect($("#cfgVoiceMount"));

  state.selects.decision.setOptions([
    { value: "gemini-decision-2", label: "Gemini Decision 2", meta: "v1beta" },
    { value: "openai-decision", label: "OpenAI Decision API", meta: "cloud" },
    { value: "local", label: "Local Heuristic", meta: "offline" },
  ]);

  state.selects.voice.setOptions([
    { value: "fish-live-3", label: "Fish Audio Live 3", meta: "~186ms" },
    { value: "fish-realtime", label: "Fish Realtime", meta: "s2s" },
    { value: "gemini-live", label: "Gemini Live Duplex", meta: "google" },
    { value: "browser", label: "Browser Web Speech", meta: "local" },
  ]);

  state.selects.rotation = new StrataSelect($("#cfgRotationMount"));
  state.selects.rotation.setOptions([
    { value: "round_robin", label: "Round-Robin", meta: "spread load" },
    { value: "priority_failover", label: "Priority Failover", meta: "in order" },
  ]);

  state.selects.keyProvider = new StrataSelect($("#keyProviderMount"));
  state.selects.keyProvider.setOptions(BUILTIN_KEY_PROVIDERS, "gemini");

  state.selects.cpFormat = new StrataSelect($("#cpFormatMount"));
  state.selects.cpFormat.setOptions([
    { value: "openai_compatible", label: "OpenAI-Compatible", meta: "/chat/completions" },
    { value: "anthropic_compatible", label: "Anthropic-Compatible", meta: "/v1/messages" },
  ], "openai_compatible");

  state.selects.cpPreset = new StrataSelect($("#cpPresetMount"), {
    onChange: (val) => {
      const p = CUSTOM_PROVIDER_PRESETS[val];
      if (!p) return;
      $("#cpNameInput").value = p.name;
      $("#cpBaseUrlInput").value = p.base_url;
      $("#cpModelInput").value = p.default_model;
      state.selects.cpFormat.setValue(p.api_format, true);
      $("#cpRequiresKey").checked = p.requires_api_key;
    },
  });
  state.selects.cpPreset.setOptions([
    { value: "blank", label: "Custom Endpoint", meta: "manual" },
    { value: "groq", label: "Groq", meta: "fast cloud" },
    { value: "deepseek", label: "DeepSeek", meta: "cloud" },
    { value: "together", label: "Together AI", meta: "cloud" },
    { value: "fireworks", label: "Fireworks AI", meta: "cloud" },
    { value: "cerebras", label: "Cerebras", meta: "fast cloud" },
    { value: "mistral", label: "Mistral", meta: "cloud" },
    { value: "lmstudio", label: "LM Studio", meta: "local · no key" },
    { value: "vllm", label: "vLLM / llama.cpp", meta: "local · no key" },
  ], "blank");
}

function renderState(data) {
  state.data = data;
  const cfg = data.config;

  const dot = $("#wsDot");
  dot.classList.remove("connected", "paused", "stopped");
  if (data.safety.hard_stopped) {
    dot.classList.add("stopped");
  } else if (data.safety.paused) {
    dot.classList.add("paused");
  } else if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    dot.classList.add("connected");
  }
  $("#resumeBtn").classList.toggle("hidden", !data.safety.paused && !data.safety.hard_stopped);

  const sw = $("#modeSwitch");
  sw.classList.toggle("yolo", cfg.mode === "yolo");
  $$(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === cfg.mode));

  const stream = $("#chatStream");
  stream.innerHTML = "";
  if (!(data.history || []).length) {
    stream.innerHTML = `<p class="empty-note">Type a command above or press / to start. Try "scroll down", "generate an infographic in Studio", or "save a reminder".</p>`;
  } else {
    (data.history || []).forEach((m) => appendMessage(m.role, m.content, m.route || ""));
  }

  // Workflows with custom overflow menu
  const wfEl = $("#workflowsList");
  if (!data.workflows.length) {
    wfEl.innerHTML = `<p class="empty-note">No saved workflows yet. Say "save this workflow as ..." after any task.</p>`;
  } else {
    wfEl.innerHTML = data.workflows
      .map(
        (w, i) => `
      <div class="list-row">
        <div>
          <div class="list-row-title">${escapeHtml(w.name)}</div>
          <div class="list-row-sub">${escapeHtml(w.description)} · ${w.use_count}×</div>
        </div>
        <div class="row-actions">
          <button class="btn-quiet" onclick="runCommand('run ${escapeHtml(w.name)}')">Replay</button>
          <button class="btn-kebab" data-wf-menu="${i}" data-tip="Workflow actions" aria-haspopup="menu">···</button>
        </div>
      </div>`
      )
      .join("");
    wfEl.querySelectorAll("[data-wf-menu]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const wf = data.workflows[Number(btn.dataset.wfMenu)];
        window.StrataUI.openMenu(btn, [
          { label: "Replay workflow", kbd: "Run", onSelect: () => runCommand(`run ${wf.name}`) },
          {
            label: "Copy trigger phrase",
            onSelect: () => {
              navigator.clipboard?.writeText(`run ${wf.name}`);
              showToast("Copied trigger phrase");
            },
          },
          { divider: true },
          { label: "Delete workflow", danger: true, onSelect: () => deleteWorkflow(wf.id) },
        ]);
      });
    });
  }

  // Memories with custom overflow menu
  const memEl = $("#memoriesList");
  if (!data.memories.length) {
    memEl.innerHTML = `<p class="empty-note">No memories or reminders stored yet.</p>`;
  } else {
    memEl.innerHTML = data.memories
      .map(
        (m, i) => `
      <div class="list-row">
        <div>
          <div class="list-row-title">${escapeHtml(m.content)}</div>
          <div class="list-row-sub">${escapeHtml(m.category)}${m.due_at ? ` · ${escapeHtml(m.due_at)}` : ""}</div>
        </div>
        <button class="btn-kebab" data-mem-menu="${i}" data-tip="Memory actions" aria-haspopup="menu">···</button>
      </div>`
      )
      .join("");
    memEl.querySelectorAll("[data-mem-menu]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const mem = data.memories[Number(btn.dataset.memMenu)];
        window.StrataUI.openMenu(btn, [
          {
            label: "Copy memory text",
            onSelect: () => {
              navigator.clipboard?.writeText(mem.content);
              showToast("Copied to clipboard");
            },
          },
          { divider: true },
          { label: "Delete memory", danger: true, onSelect: () => deleteMemory(mem.id) },
        ]);
      });
    });
  }

  // Research with custom overflow menu
  const resEl = $("#researchList");
  if (!data.research.length) {
    resEl.innerHTML = `<p class="empty-note">Pulled Firecrawl pages appear here without cookie banners.</p>`;
  } else {
    resEl.innerHTML = data.research
      .map(
        (r, i) => `
      <article class="research-doc">
        <div class="research-head">
          <div>
            <h3>${escapeHtml(r.title)}</h3>
            <a href="${escapeHtml(r.url)}" target="_blank" rel="noopener">${escapeHtml(r.url)}</a>
            <span class="num"> · ${escapeHtml(r.source)}</span>
          </div>
          <button class="btn-kebab" data-res-menu="${i}" data-tip="Document actions" aria-haspopup="menu">···</button>
        </div>
        <pre class="research-md">${escapeHtml(r.markdown)}</pre>
      </article>`
      )
      .join("");
    resEl.querySelectorAll("[data-res-menu]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const doc = data.research[Number(btn.dataset.resMenu)];
        window.StrataUI.openMenu(btn, [
          {
            label: "Copy Markdown",
            onSelect: () => {
              navigator.clipboard?.writeText(doc.markdown);
              showToast("Markdown copied");
            },
          },
          {
            label: "Open source URL",
            onSelect: () => window.open(doc.url, "_blank", "noopener"),
          },
        ]);
      });
    });
  }

  if (data.studio.length) renderStudioAsset(data.studio[0]);

  // Hydrate custom StrataSelect dropdowns
  state.selects.provider.setOptions(
    data.providers.map((p) => ({
      value: p.id,
      label: p.label,
      status: p.available,
      meta: p.kind === "cli_subscription" ? "CLI" : p.kind,
    })),
    cfg.active_provider
  );
  state.selects.decision.setValue(cfg.decision_backend, true);
  state.selects.voice.setValue(cfg.voice_provider, true);
  state.selects.rotation.setValue(cfg.key_rotation_strategy || "round_robin", true);
  const customList = data.custom_providers || cfg.custom_providers || [];
  const currentKeyProv = state.selects.keyProvider.getValue() || "gemini";
  const keyProvOptions = [
    ...BUILTIN_KEY_PROVIDERS,
    ...customList.map((cp) => ({
      value: `custom:${cp.id}`,
      label: cp.name,
      meta: "custom",
    })),
  ];
  const validKeyProv = keyProvOptions.some((o) => o.value === currentKeyProv) ? currentKeyProv : "gemini";
  state.selects.keyProvider.setOptions(keyProvOptions, validKeyProv);
  renderCustomProviders(customList, data.key_pools || cfg.key_pools || {}, cfg.active_provider);
  renderKeyPools(data.key_pools || cfg.key_pools || {});

  $("#keyOllama").value = cfg.secrets.ollama_base_url || "http://127.0.0.1:11434";
  $("#privacyWindows").value = (cfg.privacy_excluded_windows || []).join("\n");
}


function renderCustomProviders(list, pools, activeProvider) {
  const el = $("#customProviderList");
  if (!el) return;
  if (!list.length) {
    el.innerHTML = `<p class="empty-note">No custom providers added yet. Pick a preset above or enter any OpenAI/Anthropic-compatible endpoint.</p>`;
    return;
  }
  el.innerHTML = list
    .map((cp, i) => {
      const poolKey = `custom:${cp.id}`;
      const keyCount = (pools[poolKey] || []).filter((k) => k.enabled).length;
      const spec = `custom:${cp.id}:${cp.default_model}`;
      const isActive = activeProvider === spec;
      const ready = cp.enabled && (!cp.requires_api_key || keyCount > 0);
      const statusCls = !cp.enabled ? "disabled" : (ready ? "active" : "cooldown");
      const keySummary = cp.requires_api_key ? `${keyCount} key(s)` : "no key needed";
      return `
      <div class="list-row">
        <div>
          <div class="list-row-title">
            <span class="key-status-dot ${statusCls}"></span>
            ${escapeHtml(cp.name)} · <span class="num">${escapeHtml(cp.default_model)}</span>${isActive ? ' <span class="num status-ok">ACTIVE</span>' : ""}
          </div>
          <div class="list-row-sub">
            ${escapeHtml(cp.api_format === "anthropic_compatible" ? "Anthropic-compat" : "OpenAI-compat")} · ${escapeHtml(cp.base_url)} · ${keySummary}
          </div>
        </div>
        <button class="btn-kebab" data-cp-menu="${i}" data-tip="Provider actions" aria-haspopup="menu">···</button>
      </div>`;
    })
    .join("");

  el.querySelectorAll("[data-cp-menu]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const cp = list[Number(btn.dataset.cpMenu)];
      const spec = `custom:${cp.id}:${cp.default_model}`;
      window.StrataUI.openMenu(btn, [
        {
          label: "Set as active provider",
          onSelect: async () => {
            await api("/api/config", { method: "PATCH", body: JSON.stringify({ active_provider: spec }) });
            showToast(`Active provider: ${cp.name}`);
            await refreshState();
          },
        },
        {
          label: "Test connection",
          onSelect: async () => {
            showToast(`Testing ${cp.name}...`);
            const res = await api(`/api/custom-providers/${cp.id}/test`, { method: "POST" });
            if (res.ok) {
              showToast(`${cp.name} OK (${res.latency_ms}ms)`);
            } else {
              showToast(`${cp.name} failed: ${res.error}`, true);
            }
          },
        },
        {
          label: cp.enabled ? "Disable provider" : "Enable provider",
          onSelect: async () => {
            await api(`/api/custom-providers/${cp.id}`, {
              method: "PATCH",
              body: JSON.stringify({ enabled: !cp.enabled }),
            });
            showToast(cp.enabled ? `${cp.name} disabled` : `${cp.name} enabled`);
            await refreshState();
          },
        },
        { divider: true },
        {
          label: "Remove provider",
          danger: true,
          onSelect: async () => {
            await api(`/api/custom-providers/${cp.id}`, { method: "DELETE" });
            showToast(`${cp.name} removed`);
            await refreshState();
          },
        },
      ]);
    });
  });
}

function renderKeyPools(pools) {
  const el = $("#keyPoolList");
  if (!el) return;
  const rows = [];
  Object.entries(pools).forEach(([prov, list]) => {
    (list || []).forEach((k) => rows.push({ prov, ...k }));
  });
  if (!rows.length) {
    el.innerHTML = `<p class="empty-note">No pooled keys stored yet. Add keys above or use BYO CLI subscriptions.</p>`;
    return;
  }
  el.innerHTML = rows
    .map(
      (k, i) => `
    <div class="list-row">
      <div>
        <div class="list-row-title">
          <span class="key-status-dot ${escapeHtml(k.status)}"></span>
          ${escapeHtml(k.prov.toUpperCase())} · ${escapeHtml(k.label)}
          <span class="num">${escapeHtml(k.preview)}</span>
        </div>
        <div class="list-row-sub">
          ${escapeHtml(k.status)}${k.cooldown_remaining_s ? ` (${k.cooldown_remaining_s}s)` : ""} · ok ${k.success_count} / err ${k.failure_count}${k.last_error ? ` · ${escapeHtml(k.last_error)}` : ""}
        </div>
      </div>
      <button class="btn-kebab" data-key-menu="${i}" data-tip="Key actions" aria-haspopup="menu">···</button>
    </div>`
    )
    .join("");

  el.querySelectorAll("[data-key-menu]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const item = rows[Number(btn.dataset.keyMenu)];
      window.StrataUI.openMenu(btn, [
        {
          label: item.enabled ? "Disable key" : "Enable key",
          onSelect: async () => {
            await api(`/api/keys/${item.prov}/${item.id}`, {
              method: "PATCH",
              body: JSON.stringify({ enabled: !item.enabled }),
            });
            showToast(item.enabled ? "Key disabled" : "Key enabled");
            await refreshState();
          },
        },
        {
          label: "Reset cooldown",
          onSelect: async () => {
            await api(`/api/keys/${item.prov}/${item.id}`, {
              method: "PATCH",
              body: JSON.stringify({ reset_cooldown: true }),
            });
            showToast("Cooldown cleared");
            await refreshState();
          },
        },
        { divider: true },
        {
          label: "Remove key",
          danger: true,
          onSelect: async () => {
            await api(`/api/keys/${item.prov}/${item.id}`, { method: "DELETE" });
            showToast("Key removed");
            await refreshState();
          },
        },
      ]);
    });
  });
}

function appendMessage(role, content, route = "") {
  const stream = $("#chatStream");
  const empty = stream.querySelector(".empty-note");
  if (empty) empty.remove();
  const row = document.createElement("div");
  row.className = `msg-row ${role}`;
  row.innerHTML = `
    <div class="msg-meta">
      <span class="msg-speaker">${role === "user" ? "You" : "Strata"}</span>
      <span class="num">${escapeHtml(route)}</span>
    </div>
    <div class="msg-body">${escapeHtml(content)}</div>
  `;
  stream.appendChild(row);
  row.scrollIntoView({ behavior: "smooth", block: "end" });
}

function renderTelemetry(turnResult) {
  const stepWithDecision = (turnResult.steps || []).find((s) => s.decision);
  if (!stepWithDecision) return;
  const d = stepWithDecision.decision;
  setInspectorOpen(true);

  const riskPct = Math.round(d.destructive_or_spend_prob * 100);
  const injPct = Math.round(d.prompt_injection_prob * 100);
  const prevPct = Math.round(d.prev_step_succeeded_prob * 100);
  const clarityPct = Math.round((d.target_clarity_score / 3) * 100);

  $("#telemetryView").innerHTML = `
    <div class="metric-row">
      <div class="metric-top"><span>Backend</span><span class="num">${escapeHtml(d.backend)} · ${d.latency_ms}ms</span></div>
    </div>
    <div class="metric-row">
      <div class="metric-top"><span>1. Target Element</span><span class="num">${escapeHtml(d.selected_element_label || "none")}</span></div>
    </div>
    <div class="metric-row">
      <div class="metric-top"><span>2. Destructive / Spend</span><span class="num ${riskPct >= 45 ? "status-warn" : "status-ok"}">${riskPct}%</span></div>
      <div class="meter-track"><div class="meter-fill ${riskPct >= 45 ? "warn" : ""}" style="width:${riskPct}%"></div></div>
    </div>
    <div class="metric-row">
      <div class="metric-top"><span>3. Prompt Injection</span><span class="num ${injPct >= 50 ? "status-fail" : "status-ok"}">${injPct}%</span></div>
      <div class="meter-track"><div class="meter-fill ${injPct >= 50 ? "danger" : ""}" style="width:${injPct}%"></div></div>
    </div>
    <div class="metric-row">
      <div class="metric-top"><span>4. Previous Step OK</span><span class="num">${prevPct}%</span></div>
      <div class="meter-track"><div class="meter-fill" style="width:${prevPct}%"></div></div>
    </div>
    <div class="metric-row">
      <div class="metric-top"><span>5. Target Clarity</span><span class="num">${d.target_clarity_score} / 3</span></div>
      <div class="meter-track"><div class="meter-fill" style="width:${clarityPct}%"></div></div>
    </div>
    <div class="metric-row">
      <div class="metric-top"><span>Gate Verdict</span><span class="num ${d.approved ? "status-ok" : "status-fail"}">${d.approved ? "APPROVED" : "HELD"}</span></div>
      ${d.block_reason ? `<div class="muted-copy">${escapeHtml(d.block_reason)}</div>` : ""}
    </div>
  `;
}

function renderStudioAsset(asset) {
  state.activeStudioId = asset.id;
  $("#studioProviderLabel").textContent = `Provider: ${asset.provider}`;
  const stage = $("#studioStage");
  const nextSrc = `/api/studio/${asset.id}/image?t=${Date.now()}`;
  const existingImg = stage.querySelector("img");

  if (existingImg) {
    const pre = new Image();
    pre.onload = () => {
      existingImg.style.filter = "none";
      existingImg.src = nextSrc;
      existingImg.alt = asset.prompt;
    };
    pre.src = nextSrc;
  } else {
    stage.innerHTML = `<img src="${nextSrc}" alt="${escapeHtml(asset.prompt)}" />`;
  }

  const adj = asset.adjustments || {};
  ["warmth", "exposure", "contrast", "saturation", "sharpness"].forEach((k) => {
    const val = Number(adj[k] || 0);
    const slider = document.querySelector(`input[data-adj="${k}"]`);
    if (slider) slider.value = val;
    const label = $(`#val-${k}`);
    if (label) label.textContent = val.toFixed(2);
  });
}

function applyLiveStudioPreview() {
  const img = $("#studioStage img");
  if (!img) return;
  const val = (k) => parseFloat(document.querySelector(`input[data-adj="${k}"]`)?.value || "0");
  const w = val("warmth");
  const e = val("exposure");
  const c = val("contrast");
  const s = val("saturation");
  img.style.filter = `brightness(${1 + e * 0.45}) contrast(${1 + c * 0.45}) saturate(${1 + s * 0.55}) sepia(${Math.max(0, w * 0.35)}) hue-rotate(${w < 0 ? w * 18 : 0}deg)`;
}

async function runCommand(text, isVoice = false) {
  const cleaned = text.trim();
  if (!cleaned || state.busy) return;
  switchTab("control");
  appendMessage("user", cleaned, isVoice ? "voice" : "text");
  setBusy(true);
  try {
    const res = await api("/api/turn", {
      method: "POST",
      body: JSON.stringify({ input: cleaned, is_voice: isVoice }),
    });
    appendMessage("assistant", res.reply, `${res.route} · ${res.latency_ms}ms`);
    renderTelemetry(res);

    if (res.studio_asset) renderStudioAsset(res.studio_asset);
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
  } catch (err) {
    showToast(err.message, true);
  } finally {
    setBusy(false);
  }
}

window.runCommand = runCommand;

async function deleteWorkflow(id) {
  await api(`/api/workflows/${id}`, { method: "DELETE" });
  showToast("Workflow deleted");
  await refreshState();
}

async function deleteMemory(id) {
  await api(`/api/memories/${id}`, { method: "DELETE" });
  showToast("Memory deleted");
  await refreshState();
}

async function refreshState() {
  const data = await api("/api/state");
  renderState(data);
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  state.ws = ws;
  ws.onopen = () => $("#wsDot").classList.add("connected");
  ws.onclose = () => {
    $("#wsDot").classList.remove("connected");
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
    showToast("Browser Web Speech unavailable — configure Fish Live 3 or Gemini Live in Providers.", true);
    return;
  }
  if (state.listening && state.recognition) {
    state.recognition.stop();
    state.listening = false;
    $("#voiceBtn").classList.remove("listening");
    $("#voiceBtnLabel").textContent = "Voice";
    return;
  }
  const rec = new SpeechRecognition();
  rec.continuous = true;
  rec.interimResults = false;
  rec.lang = "en-US";
  rec.onstart = () => {
    state.listening = true;
    $("#voiceBtn").classList.add("listening");
    $("#voiceBtnLabel").textContent = "Listening";
  };
  rec.onresult = (ev) => {
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    const transcript = ev.results[ev.results.length - 1][0].transcript;
    runCommand(transcript, true);
  };
  rec.onend = () => {
    state.listening = false;
    $("#voiceBtn").classList.remove("listening");
    $("#voiceBtnLabel").textContent = "Voice";
  };
  state.recognition = rec;
  rec.start();
}

// System Menu (on STRATA wordmark)
$("#systemMenuBtn").addEventListener("click", (e) => {
  e.stopPropagation();
  window.StrataUI.openMenu($("#systemMenuBtn"), [
    {
      label: "Toggle Decision 2 Inspector",
      onSelect: () => {
        switchTab("control");
        $("#inspectorDrawer").classList.toggle("open");
      },
    },
    {
      label: "Open Providers & Privacy",
      kbd: "Alt+5",
      onSelect: () => switchTab("providers"),
    },
    {
      label: "Run Autonomous Voice Lab",
      kbd: "Alt+6",
      onSelect: () => {
        switchTab("voicelab");
        $("#runVoiceLabBtn").click();
      },
    },
    { divider: true },
    {
      label: "Pause Desktop Execution",
      onSelect: async () => {
        await api("/api/safety/pause", { method: "POST" });
        showToast("Execution paused");
        await refreshState();
      },
    },
    {
      label: "Hard Stop (Esc ×2)",
      kbd: "Esc×2",
      danger: true,
      onSelect: () => $("#stopBtn").click(),
    },
  ]);
});

// Navigation & Inspector
$$(".nav-tab").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
window.addEventListener("resize", positionNavIndicator);
$("#inspectorToggleBtn").addEventListener("click", () => {
  switchTab("control");
  $("#inspectorDrawer").classList.toggle("open");
});
$("#inspectorCloseBtn").addEventListener("click", () => setInspectorOpen(false));

// Command Bar
$("#commandForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = $("#commandInput");
  const val = inp.value;
  inp.value = "";
  await runCommand(val, false);
});

$("#voiceBtn").addEventListener("click", toggleVoice);

$$(".seg-btn").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const mode = btn.dataset.mode;
    await api("/api/config", { method: "PATCH", body: JSON.stringify({ mode }) });
    showToast(`Mode switched to ${mode.toUpperCase()}`);
    await refreshState();
  });
});

$("#stopBtn").addEventListener("click", async () => {
  await api("/api/safety/escape", { method: "POST" });
  await api("/api/safety/escape", { method: "POST" });
  showToast("Hard-stopped all execution", true);
  await refreshState();
});

$("#resumeBtn").addEventListener("click", async () => {
  await api("/api/safety/resume", { method: "POST" });
  showToast("Execution resumed");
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
  showToast("Action cancelled");
});

// Keyboard shortcuts
window.addEventListener("keydown", async (e) => {
  if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
    e.preventDefault();
    $("#commandInput").focus();
    return;
  }
  if (e.altKey && e.key >= "1" && e.key <= "6") {
    const tabs = ["control", "studio", "research", "workflows", "providers", "voicelab"];
    switchTab(tabs[Number(e.key) - 1]);
    return;
  }
  if (e.key === "Escape") {
    const now = Date.now();
    if (now - state.lastEscTs < 600) {
      await api("/api/safety/escape", { method: "POST" });
      await api("/api/safety/escape", { method: "POST" });
      showToast("Hard-stopped (Esc ×2)", true);
      await refreshState();
    }
    state.lastEscTs = now;
  }
});

// Studio controls (live CSS preview + double-click reset + lossless Pillow commit)
$("#studioGenForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const prompt = $("#studioPromptInput").value.trim();
  if (!prompt) return;
  setBusy(true);
  try {
    const asset = await api("/api/studio/generate", {
      method: "POST",
      body: JSON.stringify({ prompt }),
    });
    renderStudioAsset(asset);
    showToast("Studio image generated");
  } finally {
    setBusy(false);
  }
});

$$("#studioSliders input[type='range']").forEach((slider) => {
  slider.addEventListener("input", () => {
    const key = slider.dataset.adj;
    $(`#val-${key}`).textContent = parseFloat(slider.value).toFixed(2);
    applyLiveStudioPreview();
  });
  slider.addEventListener("dblclick", async () => {
    slider.value = "0";
    const key = slider.dataset.adj;
    $(`#val-${key}`).textContent = "0.00";
    applyLiveStudioPreview();
    if (!state.activeStudioId) return;
    const asset = await api(`/api/studio/${state.activeStudioId}/adjust`, {
      method: "POST",
      body: JSON.stringify({ [key]: 0 }),
    });
    renderStudioAsset(asset);
  });
  slider.addEventListener("change", async () => {
    if (!state.activeStudioId) return;
    const key = slider.dataset.adj;
    const val = parseFloat(slider.value);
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
  showToast("Studio adjustments reset");
});

// Research form
$("#researchForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const raw = $("#researchQueryInput").value.trim();
  if (!raw) return;
  setBusy(true);
  try {
    const body = /^https?:\/\//i.test(raw) ? { query: raw, url: raw } : { query: raw };
    await api("/api/research", { method: "POST", body: JSON.stringify(body) });
    await refreshState();
    showToast("Research pulled");
  } finally {
    setBusy(false);
  }
});

// Config form using custom StrataSelect values
$("#configForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const patch = {
    active_provider: state.selects.provider.getValue(),
    decision_backend: state.selects.decision.getValue(),
    voice_provider: state.selects.voice.getValue(),
    key_rotation_strategy: state.selects.rotation.getValue(),
    secrets: {
      ollama_base_url: $("#keyOllama").value,
    },
  };
  await api("/api/config", { method: "PATCH", body: JSON.stringify(patch) });
  showToast("Routing saved");
  await refreshState();
});

$("#customProviderForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("#cpNameInput").value.trim();
  const base_url = $("#cpBaseUrlInput").value.trim();
  const default_model = $("#cpModelInput").value.trim();
  const api_format = state.selects.cpFormat.getValue();
  const requires_api_key = $("#cpRequiresKey").checked;
  const set_active = $("#cpSetActive").checked;
  const api_keys = $("#cpKeysInput").value.trim();
  if (!name || !base_url || !default_model) return;
  try {
    await api("/api/custom-providers", {
      method: "POST",
      body: JSON.stringify({
        name,
        base_url,
        default_model,
        api_format,
        requires_api_key,
        api_keys,
        set_active,
      }),
    });
    $("#cpNameInput").value = "";
    $("#cpBaseUrlInput").value = "";
    $("#cpModelInput").value = "";
    $("#cpKeysInput").value = "";
    state.selects.cpPreset.setValue("blank", true);
    showToast(`Added custom provider "${name}"`);
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("#keyPoolForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const provider = state.selects.keyProvider.getValue();
  const keys = $("#keyValuesInput").value.trim();
  const label = $("#keyLabelInput").value.trim();
  if (!keys) return;
  try {
    const res = await api("/api/keys", {
      method: "POST",
      body: JSON.stringify({ provider, keys, label }),
    });
    $("#keyValuesInput").value = "";
    $("#keyLabelInput").value = "";
    showToast(`Added ${res.added.length} key(s) to ${provider}`);
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("#voiceCloneForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("#cloneName").value.trim();
  const voice_id = $("#cloneId").value.trim();
  if (!name || !voice_id) return;
  await api("/api/voice/clone", { method: "POST", body: JSON.stringify({ name, voice_id }) });
  showToast(`Cloned voice "${name}" activated`);
  await refreshState();
});

$("#privacyForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const lines = $("#privacyWindows").value.split("\n").map((s) => s.trim()).filter(Boolean);
  await api("/api/config", { method: "PATCH", body: JSON.stringify({ privacy_excluded_windows: lines }) });
  showToast("Privacy Shield updated");
  await refreshState();
});

// Autonomous Voice Lab
$("#runVoiceLabBtn").addEventListener("click", async () => {
  const out = $("#voiceLabOutput");
  out.innerHTML = `<p class="empty-note">Running autonomous voice scenarios...</p>`;
  setBusy(true);
  try {
    const report = await api("/api/voice-lab/run", { method: "POST" });
    out.innerHTML = `
      <div class="list-row">
        <div class="list-row-title">${report.turns_passed} / ${report.turns_total} turns passed</div>
        <span class="num ${report.passed ? "status-ok" : "status-fail"}">${report.passed ? "ALL PASS" : "ISSUES FOUND"}</span>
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
                  `<div class="list-row-sub"><span class="num ${t.passed ? "status-ok" : "status-fail"}">[${t.passed ? "PASS" : "FAIL"} · ${escapeHtml(t.route)} · ${t.latency_ms}ms]</span> "${escapeHtml(t.utterance)}" → ${escapeHtml(t.reply)}</div>`
              )
              .join("")}
          </div>
        </div>`
        )
        .join("")}
    `;
    await refreshState();
  } finally {
    setBusy(false);
  }
});

// Boot
initCustomSelects();
window.StrataUI.initSecretInputs();
connectWs();
refreshState().then(() => requestAnimationFrame(positionNavIndicator));

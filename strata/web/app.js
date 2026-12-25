/* Strata Console & Floating Bar Client */

const LEGACY_LOCAL_PREFIX = ["ol", "lama"].join("");

const ICONS = {
  moreHorizontal: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/></svg>`,
  refreshCw: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></svg>`,
  loader: `<svg class="icon-spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>`,
  trash: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/></svg>`,
  check: `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>`,
  play: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 3 20 12 6 21 6 3"/></svg>`,
  eye: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/></svg>`,
  eyeOff: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/></svg>`,
  shieldCheck: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/></svg>`,
  checkCircle: `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/></svg>`,
  sparkles: `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275L12 3Z"/></svg>`,
};

const state = {
  data: null,
  lastData: null,
  ws: null,
  wsOpen: false,
  activeStudioId: null,
  pendingToken: null,
  activeLiveConfirm: null,
  submittingLiveConfirm: false,
  brainActivity: null,
  activeBrainStreamRow: null,
  togglingScreenWatch: false,
  recognition: null,
  listening: false,
  lastEscTs: 0,
  busy: false,
  selects: {},
  editingCustomProviderId: null,
  cpModels: [],
  cpDefaultModel: "",
  cpFetchedModels: [],
  cpManualInput: false,
  cpFetchingModels: false,
  cpFetchNotice: null,
  cpTestingConnection: false,
  cpTestPendingMsg: "",
  cpTestNotice: null,
  cpTestingProviderId: null,
  cpModelSearch: "",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function showToast(message, isError = false) {
  const region = $("#toastRegion");
  if (!region) return;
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
  $("#barProgress")?.classList.toggle("active", flag);
  const runBtn = $("#runBtn");
  if (runBtn) runBtn.disabled = flag;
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

function isLegacyFilteredProvider(p) {
  if (!p) return false;
  const id = String(p.id || "").toLowerCase();
  const label = String(p.label || "").toLowerCase();
  return (
    id.startsWith(`${LEGACY_LOCAL_PREFIX}:`) ||
    id.includes(LEGACY_LOCAL_PREFIX) ||
    label.includes(LEGACY_LOCAL_PREFIX)
  );
}

function resolveActiveModelInfo(activeProviderId, visibleProviders = [], customList = []) {
  const raw = String(activeProviderId || "").trim();
  if (!raw) {
    return { displayName: "Unconfigured", modelId: "", providerName: "", tooltip: "Configure active model" };
  }
  const low = raw.toLowerCase();
  if (low.startsWith(`${LEGACY_LOCAL_PREFIX}:`) || low.includes(LEGACY_LOCAL_PREFIX)) {
    return { displayName: "Local Core", modelId: "local:heuristic", providerName: "Local", tooltip: "Local Core" };
  }
  const match = visibleProviders.find((p) => p.id === raw);
  if (match) {
    const displayName = match.display_name || match.label || raw;
    const modelId = match.model_id || "";
    const providerName = match.provider_name || "";
    const metaParts = [providerName, modelId && modelId !== displayName ? modelId : ""].filter(Boolean);
    const meta = metaParts.join(" · ");
    const tooltip = [providerName, modelId || raw].filter(Boolean).join(" · ");
    return { displayName, modelId, providerName, meta, tooltip };
  }
  if (raw.startsWith("custom:")) {
    const parts = raw.split(":");
    const cpId = parts[1] || "";
    const modelId = parts.slice(2).join(":");
    const cp = customList.find((c) => c.id === cpId);
    if (cp) {
      const m = normalizeCustomProviderModels(cp).find((item) => item.id === modelId);
      const displayName = (m && m.display_name) || modelId || cp.name;
      const meta = [cp.name, modelId && modelId !== displayName ? modelId : ""].filter(Boolean).join(" · ");
      const tooltip = `${cp.name} · ${modelId || cp.default_model}`;
      return { displayName, modelId: modelId || cp.default_model, providerName: cp.name, meta, tooltip };
    }
  }
  if (raw === "local:heuristic") {
    return { displayName: "Local Core", modelId: "heuristic", providerName: "Local", meta: "", tooltip: "Local Core (heuristic)" };
  }
  return { displayName: raw, modelId: raw, providerName: "", meta: "", tooltip: raw };
}

function normalizeCustomProviderModels(cp) {
  if (!cp) return [];
  const rawList = Array.isArray(cp.models) ? cp.models : [];
  const seen = new Set();
  const out = [];
  rawList.forEach((item) => {
    if (!item) return;
    const id = typeof item === "string" ? item.trim() : String(item.id || "").trim();
    if (!id || seen.has(id)) return;
    seen.add(id);
    const display_name = typeof item === "string" ? "" : String(item.display_name || "").trim();
    out.push({ id, display_name });
  });
  const def = String(cp.default_model || "").trim();
  if (def && !seen.has(def)) {
    out.unshift({ id: def, display_name: "" });
  }
  return out;
}

function computeSetupStatus(data) {
  if (data?.setup_status && typeof data.setup_status === "object") {
    return data.setup_status;
  }
  const cfg = data?.config || {};
  const customList = data?.custom_providers || cfg.custom_providers || [];
  const pools = data?.key_pools || cfg.key_pools || {};
  const geminiPoolReady = (pools.gemini || []).some((k) => k.enabled);
  const geminiReady = Boolean(cfg.secrets?.gemini_api_key_set || geminiPoolReady);

  const custom_endpoint_ready = customList.some((cp) => {
    if (!cp.enabled) return false;
    if (!cp.requires_api_key) return true;
    const pool = pools[`custom:${cp.id}`] || [];
    return pool.some((k) => k.enabled);
  });
  const gemini_decision_ready = cfg.decision_backend === "gemini-decision-2" && geminiReady;
  const gemini_live_ready = cfg.voice_provider === "gemini-live" && geminiReady;
  const ready_count =
    Number(custom_endpoint_ready) + Number(gemini_decision_ready) + Number(gemini_live_ready);
  const stateLabel =
    ready_count === 3 ? "ready" : ready_count > 0 ? "partial" : "needs_setup";

  return {
    custom_endpoint_ready,
    gemini_decision_ready,
    gemini_live_ready,
    ready_count,
    total_count: 3,
    state: stateLabel,
  };
}

function notifyStateListeners() {
  const wsOpen = Boolean(state.ws && state.ws.readyState === WebSocket.OPEN);
  state.wsOpen = wsOpen;
  const detail = {
    state: state.lastData,
    wsOpen,
    listening: state.listening,
  };
  window.dispatchEvent(new CustomEvent("strata:state", { detail }));
}

const VIEW_META = {
  control: { title: "Control", subtitle: "Command stream & desktop agent" },
  studio: { title: "Studio", subtitle: "Non-destructive image generation & adjustments" },
  research: { title: "Research", subtitle: "Clean Markdown extraction via Firecrawl" },
  workflows: { title: "Workflows", subtitle: "Saved skill blueprints & persistent memory" },
  providers: { title: "Providers", subtitle: "Custom endpoints, Gemini Decision, Gemini Live & privacy" },
  voicelab: { title: "Voice Lab", subtitle: "Autonomous multi-turn voice verification" },
};

function switchTab(name) {
  $$(".nav-tab").forEach((b) => {
    const isActive = b.dataset.tab === name;
    b.classList.toggle("active", isActive);
    b.setAttribute("aria-selected", String(isActive));
  });
  $$(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
  const meta = VIEW_META[name] || VIEW_META.control;
  const titleEl = $("#viewTitle");
  const subEl = $("#viewSubtitle");
  if (titleEl) titleEl.textContent = meta.title;
  if (subEl) subEl.textContent = meta.subtitle;
  closeMobileSidebar();
}

window.switchTab = switchTab;

function closeMobileSidebar() {
  $("#sidebar")?.classList.remove("mobile-open");
  $("#sidebarBackdrop")?.classList.add("hidden");
}

function toggleSidebar() {
  const sb = $("#sidebar");
  const backdrop = $("#sidebarBackdrop");
  if (!sb) return;
  if (window.innerWidth <= 960) {
    const opening = !sb.classList.contains("mobile-open");
    sb.classList.toggle("mobile-open", opening);
    backdrop?.classList.toggle("hidden", !opening);
  } else {
    sb.classList.toggle("collapsed");
  }
}

function toggleTheme() {
  const isDark = document.documentElement.classList.toggle("dark");
  try {
    localStorage.setItem("strata-theme", isDark ? "dark" : "light");
  } catch (_) {}
}

function renderEmptyStream() {
  return `
    <div class="stream-empty">
      <div class="stream-empty-icon" aria-hidden="true">
        <img src="/static/strata-icon.png" alt="" width="44" height="44" />
      </div>
      <h2>Ready for your next command</h2>
      <p>Type below, speak with full-duplex voice, or pick a starter action to test Strata.</p>
      <div class="starter-grid">
        <button type="button" class="starter-card" onclick="runStarterAction('scroll down', 'Instant scroll')">
          <span class="starter-card-title">Instant desktop control</span>
          <span class="starter-card-sub">Run “scroll down” in &lt;1 ms via local grammar</span>
        </button>
        <button type="button" class="starter-card" onclick="runStarterAction('generate a clean layered system architecture diagram in Studio', 'Generating Studio visual')">
          <span class="starter-card-title">Generate in Studio</span>
          <span class="starter-card-sub">Create a visual and fine-tune warmth &amp; exposure</span>
        </button>
        <button type="button" class="starter-card" onclick="runStarterAction('remember to review the release notes tomorrow at 9am', 'Saving memory')">
          <span class="starter-card-title">Save to memory</span>
          <span class="starter-card-sub">Store a persistent reminder in local SQLite</span>
        </button>
      </div>
    </div>`;
}

function runStarterAction(command) {
  runCommand(command, false);
}

window.runStarterAction = runStarterAction;

function setInspectorOpen(open) {
  $("#inspectorDrawer")?.classList.toggle("open", open);
}

const CUSTOM_PROVIDER_PRESETS = {
  blank: { name: "", base_url: "", default_model: "", display_name: "", api_format: "openai_compatible", requires_api_key: true },
  groq: { name: "Groq", base_url: "https://api.groq.com/openai/v1", default_model: "llama-3.3-70b-versatile", display_name: "Llama 3.3 70B Versatile", api_format: "openai_compatible", requires_api_key: true },
  deepseek: { name: "DeepSeek", base_url: "https://api.deepseek.com/v1", default_model: "deepseek-chat", display_name: "DeepSeek Chat", api_format: "openai_compatible", requires_api_key: true },
  together: { name: "Together AI", base_url: "https://api.together.xyz/v1", default_model: "meta-llama/Llama-3.3-70B-Instruct-Turbo", display_name: "Llama 3.3 70B Turbo", api_format: "openai_compatible", requires_api_key: true },
  fireworks: { name: "Fireworks AI", base_url: "https://api.fireworks.ai/inference/v1", default_model: "accounts/fireworks/models/llama-v3p3-70b-instruct", display_name: "Llama 3.3 70B Instruct", api_format: "openai_compatible", requires_api_key: true },
  cerebras: { name: "Cerebras", base_url: "https://api.cerebras.ai/v1", default_model: "llama-3.3-70b", display_name: "Llama 3.3 70B", api_format: "openai_compatible", requires_api_key: true },
  mistral: { name: "Mistral", base_url: "https://api.mistral.ai/v1", default_model: "mistral-large-latest", display_name: "Mistral Large", api_format: "openai_compatible", requires_api_key: true },
  lmstudio: { name: "LM Studio", base_url: "http://127.0.0.1:1234/v1", default_model: "local-model", display_name: "Local Model", api_format: "openai_compatible", requires_api_key: false },
  vllm: { name: "vLLM / llama.cpp", base_url: "http://127.0.0.1:8000/v1", default_model: "local-model", display_name: "Local Model", api_format: "openai_compatible", requires_api_key: false },
};

const GEMINI_LIVE_MODELS = [
  { value: "gemini-4-live", label: "Gemini 4 Live", meta: "Live API" },
  { value: "gemini-transcribe-live-1", label: "Gemini Transcribe Live 1", meta: "Live API" },
  { value: "gemini-4-live-translate", label: "Gemini 4 Live Translate", meta: "Live API" },
  { value: "gemini-3.8-live", label: "Gemini 3.8 Live", meta: "Live API" },
  { value: "gemini-3.8-live-extended-thinking", label: "Gemini 3.8 Live Extended Thinking", meta: "Live API" },
  { value: "gemini-3.5-transcribe-live", label: "Gemini 3.5 Transcribe Live", meta: "Live API" },
  { value: "gemini-3.5-live-translate-preview", label: "Gemini 3.5 Live Translate", meta: "Live API" },
  { value: "gemini-3.1-flash-live-preview", label: "Gemini 3 Flash Live", meta: "Live API" },
  { value: "gemini-2.5-flash-native-audio-preview-12-2025", label: "Gemini 2.5 Flash Native Audio Dialog", meta: "Live API" },
];

const GEMINI_LIVE_VOICES = [
  { value: "Aoede", label: "Aoede", meta: "default" },
  { value: "Puck", label: "Puck", meta: "bright" },
  { value: "Charon", label: "Charon", meta: "deep" },
  { value: "Kore", label: "Kore", meta: "warm" },
  { value: "Fenrir", label: "Fenrir", meta: "steady" },
  { value: "Zephyr", label: "Zephyr", meta: "crisp" },
];

const BUILTIN_KEY_PROVIDERS = [
  { value: "gemini", label: "Google Gemini", meta: "Decision 2 / Live" },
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
  state.selects.gdMode = new StrataSelect($("#gdModeSelectMount"));
  state.selects.voice = new StrataSelect($("#cfgVoiceMount"));
  state.selects.geminiLiveModel = new StrataSelect($("#cfgGeminiLiveModelMount"), {
    onChange: (val) => {
      if ($("#glActiveModelText")) $("#glActiveModelText").textContent = val;
      if ($("#glDescModelText")) $("#glDescModelText").textContent = val;
    },
  });
  state.selects.geminiVoice = new StrataSelect($("#cfgGeminiVoiceMount"));

  state.selects.decision.setOptions([
    { value: "gemini-decision-2", label: "Gemini Decision 2", meta: "v1beta" },
    { value: "openai-decision", label: "OpenAI Decision API", meta: "cloud" },
    { value: "local", label: "Local Heuristic", meta: "offline" },
  ]);

  state.selects.gdMode.setOptions([
    { value: "safety", label: "Safe", meta: "confirm risky" },
    { value: "yolo", label: "YOLO", meta: "auto-run" },
  ], "safety");

  state.selects.voice.setOptions([
    { value: "gemini-live", label: "Gemini Live Duplex", meta: "~210ms" },
    { value: "fish-live-3", label: "Fish Audio Live 3", meta: "~186ms" },
    { value: "fish-realtime", label: "Fish Realtime", meta: "s2s" },
    { value: "browser", label: "Browser Web Speech", meta: "local" },
  ]);

  state.selects.geminiLiveModel.setOptions(GEMINI_LIVE_MODELS, "gemini-4-live");
  state.selects.geminiVoice.setOptions(GEMINI_LIVE_VOICES, "Aoede");

  state.selects.rotation = new StrataSelect($("#cfgRotationMount"), {
    onChange: async (val) => {
      try {
        await api("/api/config", {
          method: "PATCH",
          body: JSON.stringify({ key_rotation_strategy: val }),
        });
        showToast("Key rotation strategy saved");
        await refreshState();
      } catch (err) {
        showToast(err.message, true);
      }
    },
  });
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
      state.selects.cpFormat.setValue(p.api_format, true);
      $("#cpRequiresKey").checked = p.requires_api_key;
      state.cpFetchedModels = [];
      state.cpFetchNotice = null;
      state.cpManualInput = false;
      state.cpModelSearch = "";
      if (p.default_model) {
        commitCpModels([{ id: p.default_model, display_name: p.display_name || "" }], p.default_model);
      } else {
        commitCpModels([], "");
      }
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

function commitCpModels(nextModels, preferredDefault) {
  state.cpModels = nextModels;
  state.cpTestNotice = null;
  if (preferredDefault && nextModels.some((m) => m.id === preferredDefault)) {
    state.cpDefaultModel = preferredDefault;
  } else if (nextModels.some((m) => m.id === state.cpDefaultModel)) {
    // keep current default
  } else {
    state.cpDefaultModel = nextModels[0]?.id || "";
  }
  renderCpModelsEditor();
}

function toggleCpFetchedModel(id, suggestedDisplayName = "") {
  const exists = state.cpModels.some((m) => m.id === id);
  if (exists) {
    const next = state.cpModels.filter((m) => m.id !== id);
    commitCpModels(next, state.cpDefaultModel === id ? undefined : state.cpDefaultModel);
  } else {
    const cleanName = suggestedDisplayName && suggestedDisplayName !== id ? suggestedDisplayName : "";
    const next = [...state.cpModels, { id, display_name: cleanName }];
    commitCpModels(next, state.cpDefaultModel || id);
  }
}

function addManualCpModel() {
  const inp = $("#cpManualModelInput");
  if (!inp) return;
  const id = inp.value.trim();
  if (!id) return;
  if (state.cpModels.some((m) => m.id === id)) {
    showToast(`"${id}" is already selected.`);
    inp.value = "";
    return;
  }
  inp.value = "";
  commitCpModels([...state.cpModels, { id, display_name: "" }], state.cpDefaultModel || id);
}

function removeCpModel(id) {
  const next = state.cpModels.filter((m) => m.id !== id);
  commitCpModels(next, state.cpDefaultModel === id ? undefined : state.cpDefaultModel);
}

function getFilteredFetchedModels() {
  const q = state.cpModelSearch.trim().toLowerCase();
  if (!q) return state.cpFetchedModels;
  return state.cpFetchedModels.filter(
    (m) =>
      m.id.toLowerCase().includes(q) ||
      (m.display_name && m.display_name.toLowerCase().includes(q))
  );
}

function renderCpFetchedList() {
  const listEl = $("#cpFetchedList");
  const metaEl = $("#cpFetchedMetaText");
  const selectAllBtn = $("#cpSelectAllShownBtn");
  if (!listEl) return;

  const prevScrollTop = listEl.scrollTop;
  const filtered = getFilteredFetchedModels();
  const selectedIds = new Set(state.cpModels.map((m) => m.id));

  if (metaEl) {
    metaEl.textContent = `${filtered.length} available · click to select multiple`;
  }
  if (selectAllBtn) {
    selectAllBtn.classList.toggle("hidden", filtered.length === 0);
  }

  if (!filtered.length) {
    listEl.innerHTML = `<div class="cp-fetched-item"><span class="empty-note">No matching models.</span></div>`;
    return;
  }

  listEl.innerHTML = filtered
    .map((m, idx) => {
      const checked = selectedIds.has(m.id);
      const showFriendly = m.display_name && m.display_name !== m.id;
      return `
      <label class="cp-fetched-item">
        <input type="checkbox" data-cp-fetched-idx="${idx}" ${checked ? "checked" : ""} />
        <span class="cp-fetched-item-main">
          ${showFriendly ? `<span class="cp-fetched-item-name">${escapeHtml(m.display_name)}</span>` : ""}
          <span class="cp-fetched-item-id">${escapeHtml(m.id)}</span>
        </span>
      </label>`;
    })
    .join("");

  listEl.querySelectorAll("[data-cp-fetched-idx]").forEach((cb) => {
    cb.addEventListener("change", () => {
      const m = filtered[Number(cb.dataset.cpFetchedIdx)];
      if (m) toggleCpFetchedModel(m.id, m.display_name || "");
    });
  });
  listEl.scrollTop = prevScrollTop;
}

function renderCpSelectedModels() {
  const listEl = $("#cpSelectedModelsList");
  if (!listEl) return;

  if (!state.cpModels.length) {
    listEl.innerHTML = `<p class="empty-note">No models selected yet. Fetch models from the endpoint or type a model ID above.</p>`;
    return;
  }

  listEl.innerHTML = state.cpModels
    .map((m, idx) => {
      const isDef = m.id === state.cpDefaultModel;
      return `
      <div class="cp-model-row${isDef ? " is-default" : ""}" data-cp-model-idx="${idx}">
        <div class="cp-model-row-top">
          <input
            type="radio"
            name="cp-default-model"
            class="cp-model-radio"
            data-cp-default-idx="${idx}"
            ${isDef ? "checked" : ""}
            aria-label="Set ${escapeHtml(m.id)} as default model"
            data-tip="Set as default model for this provider"
          />
          <span class="cp-model-id" data-tip="Model ID: ${escapeHtml(m.id)}">${escapeHtml(m.id)}</span>
          ${isDef ? `<span class="cp-default-badge">${ICONS.check}<span>Default</span></span>` : ""}
          <button
            type="button"
            class="cp-model-remove-btn"
            data-cp-remove-idx="${idx}"
            aria-label="Remove model ${escapeHtml(m.id)}"
            data-tip="Remove model"
          >${ICONS.trash}</button>
        </div>
        <input
          type="text"
          class="cp-model-display-input"
          data-cp-display-idx="${idx}"
          value="${escapeHtml(m.display_name || "")}"
          placeholder="Display name (e.g. Llama 3.3 70B, DeepSeek Chat)"
          aria-label="Display name for ${escapeHtml(m.id)}"
          maxlength="120"
        />
      </div>`;
    })
    .join("");

  listEl.querySelectorAll("[data-cp-default-idx]").forEach((radio) => {
    radio.addEventListener("change", () => {
      const m = state.cpModels[Number(radio.dataset.cpDefaultIdx)];
      if (m) commitCpModels(state.cpModels, m.id);
    });
  });

  listEl.querySelectorAll("[data-cp-remove-idx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const m = state.cpModels[Number(btn.dataset.cpRemoveIdx)];
      if (m) removeCpModel(m.id);
    });
  });

  listEl.querySelectorAll("[data-cp-display-idx]").forEach((inp) => {
    inp.addEventListener("input", () => {
      const idx = Number(inp.dataset.cpDisplayIdx);
      if (state.cpModels[idx]) {
        state.cpModels[idx].display_name = inp.value;
      }
    });
  });
}

function renderCpModelsEditor() {
  const countEl = $("#cpModelsCount");
  if (countEl) {
    const n = state.cpModels.length;
    countEl.textContent = `(${n} selected — pick one or more; each can have a friendly display name)`;
  }

  const toggleBtn = $("#cpToggleManualBtn");
  const hasFetched = state.cpFetchedModels.length > 0;
  if (toggleBtn) {
    toggleBtn.classList.toggle("hidden", !hasFetched);
    toggleBtn.textContent = state.cpManualInput ? "Pick from list" : "Type manually";
  }

  const fetchBtn = $("#cpFetchModelsBtn");
  const fetchIcon = $("#cpFetchModelsIcon");
  const fetchLabel = $("#cpFetchModelsLabel");
  if (fetchBtn) {
    fetchBtn.disabled = state.cpFetchingModels;
    fetchBtn.setAttribute("aria-busy", String(state.cpFetchingModels));
  }
  if (fetchIcon) {
    fetchIcon.innerHTML = state.cpFetchingModels ? ICONS.loader : ICONS.refreshCw;
  }
  if (fetchLabel) {
    fetchLabel.textContent = state.cpFetchingModels ? "Fetching..." : "Fetch Models";
  }

  const noticeEl = $("#cpFetchNotice");
  if (noticeEl) {
    if (state.cpFetchNotice) {
      noticeEl.textContent = state.cpFetchNotice.msg;
      noticeEl.classList.remove("hidden", "ok", "err");
      noticeEl.classList.add(state.cpFetchNotice.ok ? "ok" : "err");
      noticeEl.setAttribute("role", state.cpFetchNotice.ok ? "status" : "alert");
    } else {
      noticeEl.classList.add("hidden");
    }
  }

  const showFetchedPicker = hasFetched && !state.cpManualInput;
  $("#cpFetchedPanel")?.classList.toggle("hidden", !showFetchedPicker);
  $("#cpManualRow")?.classList.toggle("hidden", showFetchedPicker);

  const searchInp = $("#cpModelSearchInput");
  if (searchInp && searchInp.value !== state.cpModelSearch) {
    searchInp.value = state.cpModelSearch;
  }

  if (showFetchedPicker) {
    renderCpFetchedList();
  }
  renderCpSelectedModels();
  renderCpConnectionTest();
}

const CP_TEST_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z"/></svg>`;

function renderCpConnectionTest() {
  const btn = $("#cpTestConnectionBtn");
  const icon = $("#cpTestConnectionIcon");
  const label = $("#cpTestConnectionLabel");
  if (btn) {
    btn.disabled = state.cpTestingConnection;
    btn.classList.toggle("is-loading", state.cpTestingConnection);
    btn.setAttribute("aria-busy", String(state.cpTestingConnection));
  }
  if (icon) {
    icon.innerHTML = state.cpTestingConnection ? ICONS.loader : CP_TEST_ICON;
  }
  if (label) {
    label.textContent = state.cpTestingConnection ? "Testing..." : "Test Connection";
  }
  const noticeEl = $("#cpTestNotice");
  if (noticeEl) {
    if (state.cpTestingConnection) {
      const pendingMsg = state.cpTestPendingMsg || "Testing connection to endpoint...";
      noticeEl.innerHTML = `<span class="cp-notice-row">${ICONS.loader}<span class="cp-notice-text"></span></span><span class="cp-notice-progress" aria-hidden="true"></span>`;
      const txtEl = noticeEl.querySelector(".cp-notice-text");
      if (txtEl) txtEl.textContent = pendingMsg;
      noticeEl.classList.remove("hidden", "ok", "err");
      noticeEl.classList.add("loading");
      noticeEl.setAttribute("role", "status");
    } else if (state.cpTestNotice) {
      noticeEl.textContent = state.cpTestNotice.msg;
      noticeEl.classList.remove("hidden", "ok", "err", "loading");
      noticeEl.classList.add(state.cpTestNotice.ok ? "ok" : "err");
      noticeEl.setAttribute("role", state.cpTestNotice.ok ? "status" : "alert");
    } else {
      noticeEl.textContent = "";
      noticeEl.classList.add("hidden");
      noticeEl.classList.remove("ok", "err", "loading");
    }
  }
}

function clearCpTestNotice() {
  if (state.cpTestingConnection || !state.cpTestNotice) return;
  state.cpTestNotice = null;
  renderCpConnectionTest();
}

async function testCustomProviderConnection() {
  const base_url = $("#cpBaseUrlInput")?.value.trim() || "";
  if (!base_url) {
    state.cpTestNotice = { ok: false, msg: "Enter a Base URL before testing the connection." };
    renderCpConnectionTest();
    $("#cpBaseUrlInput")?.focus();
    return;
  }
  const pendingManual = $("#cpManualModelInput")?.value.trim() || "";
  const model = pendingManual || state.cpDefaultModel || state.cpModels[0]?.id || "";
  if (!model) {
    state.cpTestNotice = { ok: false, msg: "Add or select a model before testing the connection." };
    renderCpConnectionTest();
    $("#cpManualModelInput")?.focus();
    return;
  }
  const api_format = state.selects.cpFormat?.getValue() || "openai_compatible";
  const api_keys = $("#cpKeysInput")?.value.trim() || "";
  const requires_api_key = Boolean($("#cpRequiresKey")?.checked);
  const payload = { base_url, api_format, model, requires_api_key };
  if (api_keys) payload.api_keys = api_keys;
  if (state.editingCustomProviderId) payload.provider_id = state.editingCustomProviderId;

  state.cpTestingConnection = true;
  state.cpTestPendingMsg = `Testing connection to ${model} (${base_url})...`;
  state.cpTestNotice = null;
  renderCpConnectionTest();

  try {
    const res = await api("/api/custom-providers/test-connection", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (res && res.ok) {
      const ms = Number.isFinite(Number(res.latency_ms)) ? Math.max(0, Math.round(Number(res.latency_ms))) : 0;
      const reply = String(res.reply || "").trim();
      const replyPart = reply ? ` · reply: "${reply.slice(0, 48)}"` : "";
      state.cpTestNotice = {
        ok: true,
        msg: `Connection successful — ${res.model || model} replied in ${ms} ms${replyPart}.`,
      };
      showToast(`Connection OK (${ms}ms)`);
    } else {
      const msg = res?.error || "Connection failed.";
      state.cpTestNotice = { ok: false, msg };
      showToast(msg, true);
    }
  } catch (err) {
    const msg = err.message || "Connection test failed.";
    state.cpTestNotice = { ok: false, msg };
    showToast(msg, true);
  } finally {
    state.cpTestingConnection = false;
    state.cpTestPendingMsg = "";
    renderCpConnectionTest();
  }
}

async function fetchCustomProviderModels() {
  const base_url = $("#cpBaseUrlInput")?.value.trim() || "";
  if (!base_url) {
    state.cpFetchNotice = { ok: false, msg: "Enter a Base URL before fetching models." };
    renderCpModelsEditor();
    $("#cpBaseUrlInput")?.focus();
    return;
  }
  const api_format = state.selects.cpFormat?.getValue() || "openai_compatible";
  const api_keys = $("#cpKeysInput")?.value.trim() || "";
  const payload = { base_url, api_format };
  if (api_keys) payload.api_keys = api_keys;
  if (state.editingCustomProviderId) payload.provider_id = state.editingCustomProviderId;

  state.cpFetchingModels = true;
  state.cpFetchNotice = null;
  renderCpModelsEditor();

  try {
    const res = await api("/api/custom-providers/fetch-models", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (!res || res.ok === false) {
      const errMsg = res?.error || "Could not fetch models from endpoint.";
      state.cpFetchNotice = { ok: false, msg: errMsg };
      showToast(errMsg, true);
      return;
    }
    const rawModels = Array.isArray(res.models) ? res.models : [];
    const normalized = rawModels
      .map((item) =>
        typeof item === "string"
          ? { id: item.trim(), display_name: "" }
          : { id: String(item.id || "").trim(), display_name: String(item.display_name || "").trim() }
      )
      .filter((item) => item.id);

    state.cpFetchedModels = normalized;
    state.cpManualInput = normalized.length === 0;
    state.cpModelSearch = "";
    state.cpFetchNotice = normalized.length
      ? { ok: true, msg: `Fetched ${normalized.length} model${normalized.length === 1 ? "" : "s"} from endpoint.` }
      : { ok: false, msg: "Endpoint returned 0 models. You can type a model ID manually below." };
  } catch (err) {
    const msg = err.message || "Failed to fetch models.";
    state.cpFetchNotice = { ok: false, msg };
    showToast(msg, true);
  } finally {
    state.cpFetchingModels = false;
    renderCpModelsEditor();
  }
}

function resetCustomProviderForm() {
  state.editingCustomProviderId = null;
  $("#cpNameInput").value = "";
  $("#cpBaseUrlInput").value = "";
  $("#cpKeysInput").value = "";
  if ($("#cpManualModelInput")) $("#cpManualModelInput").value = "";
  state.selects.cpPreset?.setValue("blank", true);
  state.selects.cpFormat?.setValue("openai_compatible", true);
  $("#cpRequiresKey").checked = true;
  $("#cpSetActive").checked = true;
  $("#cpFormHeading").textContent = "Add Custom Endpoint";
  const badge = $("#cpFormModeBadge");
  if (badge) {
    badge.textContent = "Editing";
    badge.classList.add("hidden");
  }
  $("#cpSubmitBtn").textContent = "Add Custom Provider";
  $("#cpCancelEditBtn")?.classList.add("hidden");

  state.cpModels = [];
  state.cpDefaultModel = "";
  state.cpFetchedModels = [];
  state.cpManualInput = false;
  state.cpFetchingModels = false;
  state.cpFetchNotice = null;
  state.cpTestingConnection = false;
  state.cpTestPendingMsg = "";
  state.cpTestNotice = null;
  state.cpModelSearch = "";
  renderCpModelsEditor();
}

function enterEditCustomProvider(cp, isActive) {
  state.editingCustomProviderId = cp.id;
  $("#cpNameInput").value = cp.name || "";
  $("#cpBaseUrlInput").value = cp.base_url || "";
  $("#cpKeysInput").value = "";
  if ($("#cpManualModelInput")) $("#cpManualModelInput").value = "";
  state.selects.cpPreset?.setValue("blank", true);
  state.selects.cpFormat?.setValue(cp.api_format || "openai_compatible", true);
  $("#cpRequiresKey").checked = Boolean(cp.requires_api_key);
  $("#cpSetActive").checked = Boolean(isActive);
  $("#cpFormHeading").textContent = "Edit Custom Endpoint";
  const badge = $("#cpFormModeBadge");
  if (badge) {
    badge.textContent = `Editing: ${cp.name}`;
    badge.classList.remove("hidden");
  }
  $("#cpSubmitBtn").textContent = "Save Endpoint Changes";
  $("#cpCancelEditBtn")?.classList.remove("hidden");

  const models = normalizeCustomProviderModels(cp);
  state.cpFetchedModels = [];
  state.cpManualInput = false;
  state.cpFetchingModels = false;
  state.cpFetchNotice = null;
  state.cpTestingConnection = false;
  state.cpTestPendingMsg = "";
  state.cpTestNotice = null;
  state.cpModelSearch = "";
  commitCpModels(models, cp.default_model || models[0]?.id || "");

  const form = $("#customProviderForm");
  form?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  $("#cpNameInput")?.focus();
}

function renderSetupReadiness(data, customList, pools) {
  const cfg = data?.config || {};
  const setup = computeSetupStatus(data);
  const voiceSession = data?.voice_session || {};

  const geminiPoolEnabled = (pools.gemini || []).filter((k) => k.enabled).length;
  const hasGeminiKey = Boolean(cfg.secrets?.gemini_api_key_set || geminiPoolEnabled > 0);
  const keyPreview = cfg.secrets?.gemini_api_key ? ` · ${cfg.secrets.gemini_api_key}` : "";
  const geminiKeyLabel = geminiPoolEnabled > 0
    ? `Configured (${geminiPoolEnabled} pooled${keyPreview})`
    : (hasGeminiKey ? `Configured${keyPreview}` : "Not Set");

  const gdStatus = $("#gdGeminiKeyStatus");
  if (gdStatus) {
    gdStatus.textContent = geminiKeyLabel;
    gdStatus.classList.toggle("ready", hasGeminiKey);
  }
  const glStatus = $("#glGeminiKeyStatus");
  if (glStatus) {
    glStatus.textContent = geminiKeyLabel;
    glStatus.classList.toggle("ready", hasGeminiKey);
  }

  // Overall banner
  const overallBadge = $("#setupOverallBadge");
  const overallText = $("#setupOverallText");
  if (overallBadge) {
    overallBadge.classList.remove("ready", "partial");
    if (setup.ready_count === 3) {
      overallBadge.textContent = "Ready (3/3)";
      overallBadge.classList.add("ready");
    } else if (setup.ready_count > 0) {
      overallBadge.textContent = `Partial Setup (${setup.ready_count}/3)`;
      overallBadge.classList.add("partial");
    } else {
      overallBadge.textContent = "Setup Required";
    }
  }
  if (overallText) {
    overallText.textContent =
      setup.ready_count === 3
        ? "All everyday services are configured: Custom Endpoint, Gemini Decision, and Gemini Live."
        : "Click any section chip below to configure Custom Endpoint, Gemini Decision, or Gemini Live.";
  }

  // Chip 1: Custom Endpoint
  const customReady = Boolean(setup.custom_endpoint_ready);
  const customText = customReady ? "Ready" : (customList.length ? "Key / Enable Needed" : "Not Configured");
  $("#chipCustomEndpoint")?.classList.toggle("ready", customReady);
  $("#chipCustomEndpointDot")?.classList.toggle("ready", customReady);
  $("#chipCustomEndpointDot")?.classList.toggle("warn", !customReady && customList.length > 0);
  if ($("#chipCustomEndpointStatus")) $("#chipCustomEndpointStatus").textContent = customText;
  const badgeCustom = $("#badgeCustomEndpoint");
  if (badgeCustom) {
    badgeCustom.textContent = customText;
    badgeCustom.classList.toggle("ready", customReady);
    badgeCustom.classList.toggle("warn", !customReady && customList.length > 0);
  }

  // Chip 2: Gemini Decision
  const decReady = Boolean(setup.gemini_decision_ready);
  const isLocalDec = cfg.decision_backend === "local";
  const decText = decReady ? "Ready" : (isLocalDec ? "Local Fallback" : "Key Needed");
  $("#chipGeminiDecision")?.classList.toggle("ready", decReady);
  $("#chipGeminiDecisionDot")?.classList.toggle("ready", decReady);
  $("#chipGeminiDecisionDot")?.classList.toggle("warn", !decReady);
  if ($("#chipGeminiDecisionStatus")) $("#chipGeminiDecisionStatus").textContent = decText;
  const badgeDec = $("#badgeGeminiDecision");
  if (badgeDec) {
    badgeDec.textContent = decText;
    badgeDec.classList.toggle("ready", decReady);
    badgeDec.classList.toggle("warn", !decReady);
  }

  // Chip 3: Gemini Live
  const liveReady = Boolean(setup.gemini_live_ready);
  const isGeminiLiveSelected = cfg.voice_provider === "gemini-live";
  const liveText = liveReady
    ? "Live Ready"
    : (isGeminiLiveSelected ? "Key Needed" : "Standby");
  $("#chipGeminiLive")?.classList.toggle("ready", liveReady);
  $("#chipGeminiLiveDot")?.classList.toggle("ready", liveReady);
  $("#chipGeminiLiveDot")?.classList.toggle("warn", isGeminiLiveSelected && !liveReady);
  if ($("#chipGeminiLiveStatus")) $("#chipGeminiLiveStatus").textContent = liveText;
  const badgeLive = $("#badgeGeminiLive");
  if (badgeLive) {
    badgeLive.textContent = liveText;
    badgeLive.classList.toggle("ready", liveReady);
    badgeLive.classList.toggle("warn", isGeminiLiveSelected && !liveReady);
  }

  // Gemini Live session meta
  const activeLiveModel = cfg.gemini_live_model || voiceSession.model || "gemini-4-live";
  if ($("#glActiveModelText")) $("#glActiveModelText").textContent = activeLiveModel;
  if ($("#glDescModelText")) $("#glDescModelText").textContent = activeLiveModel;
  const glReadyText = $("#glSessionReadyText");
  if (glReadyText) {
    const activeVoice = state.selects.geminiVoice?.getValue() || voiceSession.voice_id || "Aoede";
    if (liveReady) {
      glReadyText.textContent = `Ready · ${activeVoice}`;
    } else if (isGeminiLiveSelected) {
      glReadyText.textContent = "Key Needed";
    } else {
      glReadyText.textContent = `Standby (${cfg.voice_provider || "browser"})`;
    }
  }
}

function updateConnectionStatusUI(data) {
  const dot = $("#wsDot");
  const statusText = $("#statusText");
  if (!dot) return;
  dot.classList.remove("connected", "paused", "stopped");
  if (data?.safety?.hard_stopped) {
    dot.classList.add("stopped");
    if (statusText) statusText.textContent = "Stopped";
  } else if (data?.safety?.paused) {
    dot.classList.add("paused");
    if (statusText) statusText.textContent = "Paused";
  } else if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    dot.classList.add("connected");
    if (statusText) statusText.textContent = "Live";
  } else {
    if (statusText) statusText.textContent = "Ready";
  }
}

function renderState(data) {
  state.data = data;
  state.lastData = data;
  const cfg = data.config;

  updateConnectionStatusUI(data);
  $("#resumeBtn")?.classList.toggle("hidden", !data.safety?.paused && !data.safety?.hard_stopped);

  // Filter legacy local engine entries before computing counts, dropdowns, and labels
  const visibleProviders = (data.providers || []).filter((p) => !isLegacyFilteredProvider(p));
  const customList = data.custom_providers || cfg.custom_providers || [];

  // Update sidebar counts & active provider summary
  const setCount = (id, n) => {
    const el = $(id);
    if (el) el.textContent = String(n);
  };
  setCount("#count-control", (data.history || []).length);
  setCount("#count-studio", (data.studio || []).length);
  setCount("#count-research", (data.research || []).length);
  setCount("#count-workflows", (data.workflows || []).length + (data.memories || []).length);
  setCount("#count-providers", visibleProviders.filter((p) => p.available).length);

  const activeInfo = resolveActiveModelInfo(cfg.active_provider, visibleProviders, customList);
  const sbProv = $("#sidebarProviderName");
  if (sbProv) sbProv.textContent = activeInfo.displayName;
  const sbMeta = $("#sidebarProviderMeta");
  if (sbMeta) {
    if (activeInfo.meta) {
      sbMeta.textContent = activeInfo.meta;
      sbMeta.classList.remove("hidden");
    } else {
      sbMeta.textContent = "";
      sbMeta.classList.add("hidden");
    }
  }
  const sbBtn = $("#sidebarProviderBtn");
  if (sbBtn && activeInfo.tooltip) {
    sbBtn.setAttribute("data-tip", `Active: ${activeInfo.tooltip}`);
  }
  const sbDec = $("#sidebarDecisionBadge");
  if (sbDec) sbDec.textContent = cfg.decision_backend === "gemini-decision-2" ? "Decision 2" : cfg.decision_backend;
  const compProv = $("#composerProviderText");
  if (compProv) compProv.textContent = activeInfo.displayName;
  const compPill = $("#composerProviderPill");
  if (compPill && activeInfo.tooltip) {
    compPill.setAttribute("data-tip", activeInfo.tooltip);
  }

  const sw = $("#modeSwitch");
  sw?.classList.toggle("yolo", cfg.mode === "yolo");
  $$(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === cfg.mode));

  syncScreenWatchUI(cfg.proactive_screen_watch !== false);

  const stream = $("#chatStream");
  if (stream) {
    stream.innerHTML = "";
    state.activeBrainStreamRow = null;
    if (!(data.history || []).length) {
      stream.innerHTML = renderEmptyStream();
    } else {
      (data.history || []).forEach((m) =>
        appendMessage(m.role, m.content, m.route || "", m.metadata || m.meta || null)
      );
    }
    if (state.brainActivity && state.brainActivity.active) {
      renderBrainActivity(state.brainActivity);
    }
  }

  // Workflows with custom overflow menu
  const wfEl = $("#workflowsList");
  if (wfEl) {
    const workflows = data.workflows || [];
    if (!workflows.length) {
      wfEl.innerHTML = `<p class="empty-note">No saved workflows yet. Say "save this workflow as ..." after any task.</p>`;
    } else {
      wfEl.innerHTML = workflows
        .map(
          (w, i) => `
        <div class="list-row">
          <div>
            <div class="list-row-title">${escapeHtml(w.name)}</div>
            <div class="list-row-sub">${escapeHtml(w.description)} · ${w.use_count}×</div>
          </div>
          <div class="row-actions">
            <button type="button" class="btn-quiet" data-workflow-run="${i}">${ICONS.play}<span>Replay</span></button>
            <button type="button" class="btn-kebab" data-wf-menu="${i}" data-tip="Workflow actions" aria-label="Workflow actions" aria-haspopup="menu">${ICONS.moreHorizontal}</button>
          </div>
        </div>`
        )
        .join("");
      wfEl.querySelectorAll("[data-workflow-run]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const wf = workflows[Number(btn.dataset.workflowRun)];
          if (wf) runCommand(`run ${wf.name}`);
        });
      });
      wfEl.querySelectorAll("[data-wf-menu]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const wf = workflows[Number(btn.dataset.wfMenu)];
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
  }

  // Memories with custom overflow menu
  const memEl = $("#memoriesList");
  if (memEl) {
    const memories = data.memories || [];
    if (!memories.length) {
      memEl.innerHTML = `<p class="empty-note">No memories or reminders stored yet.</p>`;
    } else {
      memEl.innerHTML = memories
        .map(
          (m, i) => `
        <div class="list-row">
          <div>
            <div class="list-row-title">${escapeHtml(m.content)}</div>
            <div class="list-row-sub">${escapeHtml(m.category)}${m.due_at ? ` · ${escapeHtml(m.due_at)}` : ""}</div>
          </div>
          <button type="button" class="btn-kebab" data-mem-menu="${i}" data-tip="Memory actions" aria-label="Memory actions" aria-haspopup="menu">${ICONS.moreHorizontal}</button>
        </div>`
        )
        .join("");
      memEl.querySelectorAll("[data-mem-menu]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const mem = memories[Number(btn.dataset.memMenu)];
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
  }

  // Research with custom overflow menu
  const resEl = $("#researchList");
  if (resEl) {
    const research = data.research || [];
    if (!research.length) {
      resEl.innerHTML = `<p class="empty-note">Pulled Firecrawl pages appear here without cookie banners.</p>`;
    } else {
      resEl.innerHTML = research
        .map(
          (r, i) => `
        <article class="research-doc">
          <div class="research-head">
            <div>
              <h3>${escapeHtml(r.title)}</h3>
              <a href="${escapeHtml(r.url)}" target="_blank" rel="noopener">${escapeHtml(r.url)}</a>
              <span class="num"> · ${escapeHtml(r.source)}</span>
            </div>
            <button type="button" class="btn-kebab" data-res-menu="${i}" data-tip="Document actions" aria-label="Document actions" aria-haspopup="menu">${ICONS.moreHorizontal}</button>
          </div>
          <pre class="research-md">${escapeHtml(r.markdown)}</pre>
        </article>`
        )
        .join("");
      resEl.querySelectorAll("[data-res-menu]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const doc = research[Number(btn.dataset.resMenu)];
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
  }

  if ((data.studio || []).length) renderStudioAsset(data.studio[0]);

  // Hydrate custom StrataSelect dropdowns (without legacy entries)
  const providerOptions = visibleProviders.map((p) => {
    const label = p.display_name || p.label || p.id;
    let meta = p.kind === "cli_subscription" ? "CLI" : p.kind;
    if (p.kind === "custom") {
      const parts = [p.provider_name, p.model_id && p.model_id !== label ? p.model_id : ""].filter(Boolean);
      meta = parts.join(" · ") || "custom";
    }
    return {
      value: p.id,
      label,
      status: p.available,
      meta,
    };
  });
  const selectedProvider = providerOptions.some((o) => o.value === cfg.active_provider)
    ? cfg.active_provider
    : (providerOptions.find((o) => o.value === "local:heuristic")?.value || providerOptions[0]?.value || "");

  state.selects.provider.setOptions(providerOptions, selectedProvider);
  state.selects.decision.setValue(cfg.decision_backend || "gemini-decision-2", true);
  state.selects.gdMode.setValue(cfg.mode || "safety", true);
  state.selects.voice.setValue(cfg.voice_provider || "fish-live-3", true);

  const validLiveModel = GEMINI_LIVE_MODELS.some((m) => m.value === cfg.gemini_live_model)
    ? cfg.gemini_live_model
    : "gemini-4-live";
  state.selects.geminiLiveModel.setValue(validLiveModel, true);

  const validGeminiVoice = GEMINI_LIVE_VOICES.some((v) => v.value === cfg.active_voice_id)
    ? cfg.active_voice_id
    : (GEMINI_LIVE_VOICES.some((v) => v.value === data.voice_session?.voice_id)
      ? data.voice_session.voice_id
      : "Aoede");
  state.selects.geminiVoice.setValue(validGeminiVoice, true);

  state.selects.rotation.setValue(cfg.key_rotation_strategy || "round_robin", true);

  const riskInput = $("#gdRiskThreshold");
  if (riskInput) riskInput.value = Number(cfg.decision_risk_threshold ?? 0.45).toFixed(2);
  const injInput = $("#gdInjectionThreshold");
  if (injInput) injInput.value = Number(cfg.decision_injection_threshold ?? 0.50).toFixed(2);

  const pools = data.key_pools || cfg.key_pools || {};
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

  renderSetupReadiness(data, customList, pools);
  renderCustomProviders(customList, pools, cfg.active_provider);
  renderKeyPools(pools);

  const privacyEl = $("#privacyWindows");
  if (privacyEl) privacyEl.value = (cfg.privacy_excluded_windows || []).join("\n");

  notifyStateListeners();
}

function renderCustomProviders(list, pools, activeProvider) {
  const el = $("#customProviderList");
  if (!el) return;
  if (!list.length) {
    el.innerHTML = `<p class="empty-note">No custom endpoints added yet. Pick a preset above or enter any OpenAI/Anthropic-compatible endpoint.</p>`;
    return;
  }
  el.innerHTML = list
    .map((cp, i) => {
      const poolKey = `custom:${cp.id}`;
      const keyCount = (pools[poolKey] || []).filter((k) => k.enabled).length;
      const models = normalizeCustomProviderModels(cp);
      const defModel = models.find((m) => m.id === cp.default_model) || models[0] || { id: cp.default_model, display_name: "" };
      const isAnyModelActive = models.some((m) => activeProvider === `custom:${cp.id}:${m.id}`);
      const ready = cp.enabled && (!cp.requires_api_key || keyCount > 0);
      const statusCls = !cp.enabled ? "disabled" : (ready ? "active" : "cooldown");
      const keySummary = cp.requires_api_key ? `${keyCount} key(s)` : "no key needed";
      const modelChipsHtml = models
        .map((m) => {
          const spec = `custom:${cp.id}:${m.id}`;
          const isModelActive = activeProvider === spec;
          const friendly = m.display_name || m.id;
          const isDef = m.id === defModel.id;
          const tip = isModelActive
            ? `Active · ${m.id}`
            : `Click to activate · ${m.id}`;
          return `
            <button
              type="button"
              class="cp-model-chip${isModelActive ? " active" : ""}"
              data-cp-activate-spec="${escapeHtml(spec)}"
              data-cp-activate-label="${escapeHtml(friendly)}"
              data-tip="${escapeHtml(tip)}"
            >
              ${isModelActive ? ICONS.check : ""}
              <span class="cp-model-chip-label">${escapeHtml(friendly)}</span>
              ${isDef && models.length > 1 ? `<span class="cp-model-chip-tag">default</span>` : ""}
            </button>`;
        })
        .join("");

      const isTestingRow = state.cpTestingProviderId === cp.id;
      return `
      <div class="list-row cp-provider-row${isTestingRow ? " is-testing" : ""}">
        <div class="cp-provider-info">
          <div class="list-row-title">
            <span class="key-status-dot ${statusCls}"></span>
            ${escapeHtml(cp.name)}${isAnyModelActive ? ' <span class="num status-ok">ACTIVE</span>' : ""}${isTestingRow ? ` <span class="cp-row-testing">${ICONS.loader} Testing...</span>` : ""}
          </div>
          <div class="list-row-sub">
            ${escapeHtml(cp.api_format === "anthropic_compatible" ? "Anthropic-compat" : "OpenAI-compat")} · ${escapeHtml(cp.base_url)} · ${keySummary} · ${models.length} model${models.length === 1 ? "" : "s"}
          </div>
          <div class="cp-provider-models">${modelChipsHtml}</div>
        </div>
        <button type="button" class="btn-kebab" data-cp-menu="${i}" data-tip="Endpoint actions" aria-label="Endpoint actions" aria-haspopup="menu">${ICONS.moreHorizontal}</button>
      </div>`;
    })
    .join("");

  el.querySelectorAll("[data-cp-activate-spec]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const spec = btn.dataset.cpActivateSpec;
      const label = btn.dataset.cpActivateLabel || spec;
      if (!spec || spec === activeProvider) return;
      try {
        await api("/api/config", { method: "PATCH", body: JSON.stringify({ active_provider: spec }) });
        showToast(`Active model: ${label}`);
        await refreshState();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  el.querySelectorAll("[data-cp-menu]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const cp = list[Number(btn.dataset.cpMenu)];
      const models = normalizeCustomProviderModels(cp);
      const spec = `custom:${cp.id}:${cp.default_model || models[0]?.id || ""}`;
      const isActive = models.some((m) => activeProvider === `custom:${cp.id}:${m.id}`);
      window.StrataUI.openMenu(btn, [
        {
          label: "Edit",
          onSelect: () => enterEditCustomProvider(cp, isActive),
        },
        {
          label: "Set as active provider",
          onSelect: async () => {
            try {
              await api("/api/config", { method: "PATCH", body: JSON.stringify({ active_provider: spec }) });
              showToast(`Active provider: ${cp.name}`);
              await refreshState();
            } catch (err) {
              showToast(err.message, true);
            }
          },
        },
        {
          label: "Test connection",
          onSelect: async () => {
            if (state.cpTestingProviderId) return;
            state.cpTestingProviderId = cp.id;
            renderCustomProviders(list, pools, activeProvider);
            try {
              const res = await api(`/api/custom-providers/${cp.id}/test`, { method: "POST" });
              if (res.ok) {
                const ms = Number.isFinite(Number(res.latency_ms)) ? Math.max(0, Math.round(Number(res.latency_ms))) : 0;
                showToast(`${cp.name} OK (${ms}ms)`);
              } else {
                showToast(`${cp.name} failed: ${res.error}`, true);
              }
            } catch (err) {
              showToast(err.message, true);
            } finally {
              state.cpTestingProviderId = null;
              if (state.data) {
                renderCustomProviders(
                  state.data.config?.custom_providers || [],
                  state.data.key_pools || {},
                  state.data.config?.active_provider || ""
                );
              }
            }
          },
        },
        {
          label: cp.enabled ? "Disable provider" : "Enable provider",
          onSelect: async () => {
            try {
              await api(`/api/custom-providers/${cp.id}`, {
                method: "PATCH",
                body: JSON.stringify({ enabled: !cp.enabled }),
              });
              showToast(cp.enabled ? `${cp.name} disabled` : `${cp.name} enabled`);
              await refreshState();
            } catch (err) {
              showToast(err.message, true);
            }
          },
        },
        { divider: true },
        {
          label: "Remove provider",
          danger: true,
          onSelect: async () => {
            try {
              await api(`/api/custom-providers/${cp.id}`, { method: "DELETE" });
              if (state.editingCustomProviderId === cp.id) resetCustomProviderForm();
              showToast(`${cp.name} removed`);
              await refreshState();
            } catch (err) {
              showToast(err.message, true);
            }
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
      <button type="button" class="btn-kebab" data-key-menu="${i}" data-tip="Key actions" aria-label="Key actions" aria-haspopup="menu">${ICONS.moreHorizontal}</button>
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
            try {
              await api(`/api/keys/${item.prov}/${item.id}`, {
                method: "PATCH",
                body: JSON.stringify({ enabled: !item.enabled }),
              });
              showToast(item.enabled ? "Key disabled" : "Key enabled");
              await refreshState();
            } catch (err) {
              showToast(err.message, true);
            }
          },
        },
        {
          label: "Reset cooldown",
          onSelect: async () => {
            try {
              await api(`/api/keys/${item.prov}/${item.id}`, {
                method: "PATCH",
                body: JSON.stringify({ reset_cooldown: true }),
              });
              showToast("Cooldown cleared");
              await refreshState();
            } catch (err) {
              showToast(err.message, true);
            }
          },
        },
        { divider: true },
        {
          label: "Remove key",
          danger: true,
          onSelect: async () => {
            try {
              await api(`/api/keys/${item.prov}/${item.id}`, { method: "DELETE" });
              showToast("Key removed");
              await refreshState();
            } catch (err) {
              showToast(err.message, true);
            }
          },
        },
      ]);
    });
  });
}

function sanitizeBrainModelLabel(raw, fallback = "Custom AI") {
  const txt = String(raw || "").trim();
  if (!txt || txt.toLowerCase().includes(LEGACY_LOCAL_PREFIX)) return fallback;
  return txt;
}

function buildBrainBadgeHtml(meta) {
  if (!meta || typeof meta !== "object") return "";
  const m = meta.metadata && typeof meta.metadata === "object" ? meta.metadata : meta;
  const rawModel = m.brain_model || "";
  if (!rawModel) return "";
  const model = sanitizeBrainModelLabel(rawModel, "");
  if (!model) return "";
  const verified = m.brain_verified === true;
  const lat =
    typeof m.brain_latency_ms === "number" && Number.isFinite(m.brain_latency_ms)
      ? ` ${Math.round(m.brain_latency_ms)}ms`
      : "";
  const prefix = verified ? "Verified · " : "";
  const icon = verified ? ICONS.checkCircle : ICONS.sparkles;
  return `<span class="msg-brain-tag">${icon}<span>${escapeHtml(`${prefix}${model}${lat}`)}</span></span>`;
}

function formatBrainActivityData(payload) {
  if (!payload || typeof payload !== "object") return null;
  const activeProv = $("#composerProviderText")?.textContent?.trim() || "Custom AI";
  const model = sanitizeBrainModelLabel(payload.model || activeProv, activeProv);
  const provider = sanitizeBrainModelLabel(payload.provider || "", "");
  const status = String(payload.status || "").trim();
  const active = Boolean(payload.active);
  const verified = typeof payload.verified === "boolean" ? payload.verified : null;
  const latencyMs =
    typeof payload.latency_ms === "number" && Number.isFinite(payload.latency_ms)
      ? Math.round(payload.latency_ms)
      : null;

  if (active) {
    const verb = status || "thinking...";
    const label = verb.toLowerCase().includes(model.toLowerCase()) ? verb : `${model} ${verb}`;
    return {
      active: true,
      verified: null,
      model,
      provider,
      label,
      latencyText: "",
      fullText: label,
      tooltip: provider ? `${label} (${provider})` : label,
    };
  }

  const prefix = verified === true ? "Verified · " : verified === false ? "Check · " : "";
  const latencyText = latencyMs !== null ? `${latencyMs}ms` : "";
  const core = status && verified === false ? `${model} · ${status}` : `${prefix}${model}`;
  const fullText = latencyText ? `${core} ${latencyText}` : core;
  return {
    active: false,
    verified,
    model,
    provider,
    label: core,
    latencyText,
    fullText,
    tooltip: provider ? `${fullText} (${provider})` : fullText,
  };
}

function renderBrainActivity(payload) {
  const info = formatBrainActivityData(payload);
  if (!info) return;
  state.brainActivity = payload;

  // 1. Update Control Composer live Brain telemetry pill
  const pill = $("#brainActivityPill");
  const dot = $("#brainActivityDot");
  const textEl = $("#brainActivityText");
  if (pill && textEl) {
    pill.classList.remove("hidden");
    pill.classList.toggle("active", info.active);
    pill.classList.toggle("verified", info.verified === true);
    pill.setAttribute("data-tip", info.tooltip);
    textEl.textContent = info.fullText;
    if (dot) {
      dot.classList.toggle("active", info.active);
    }
  }

  // 2. Update/insert inline Brain status card inside Control conversation feed
  const stream = $("#chatStream");
  if (!stream) return;
  const empty = stream.querySelector(".empty-note, .stream-empty");
  if (empty) empty.remove();

  let row = state.activeBrainStreamRow;
  if (!row || !stream.contains(row)) {
    row = document.createElement("div");
    row.className = "msg-brain-card";
    stream.appendChild(row);
    state.activeBrainStreamRow = row;
  }

  row.classList.toggle("done", !info.active);
  row.classList.toggle("verified", info.verified === true);
  const iconHtml = info.active
    ? '<span class="brain-activity-dot active" aria-hidden="true"></span>'
    : info.verified === true
    ? ICONS.checkCircle
    : ICONS.sparkles;

  row.innerHTML = `
    ${iconHtml}
    <span>${escapeHtml(info.label)}</span>
    ${info.latencyText ? `<span class="msg-brain-card-latency">${escapeHtml(info.latencyText)}</span>` : ""}
  `;
  row.scrollIntoView({ behavior: "smooth", block: "end" });

  if (!info.active) {
    state.activeBrainStreamRow = null;
  }
}

function syncScreenWatchUI(enabled) {
  const on = Boolean(enabled);
  const btn = $("#screenWatchBtn");
  const iconEl = $("#screenWatchIcon");
  const labelEl = $("#screenWatchLabel");
  if (btn) {
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-pressed", String(on));
    btn.disabled = state.togglingScreenWatch;
    btn.setAttribute(
      "data-tip",
      on
        ? "Proactive Screen Watch: On — Click to pause automatic screen reactions"
        : "Proactive Screen Watch: Off — Click to observe settled screen changes"
    );
  }
  if (iconEl) iconEl.innerHTML = on ? ICONS.eye : ICONS.eyeOff;
  if (labelEl) labelEl.textContent = on ? "Screen Watch" : "Watch Off";

  const chk = $("#glProactiveScreenWatch");
  if (chk) chk.checked = on;
}

async function setProactiveScreenWatch(nextVal) {
  if (state.togglingScreenWatch) return;
  state.togglingScreenWatch = true;
  syncScreenWatchUI(nextVal);
  try {
    await api("/api/config", {
      method: "PATCH",
      body: JSON.stringify({ proactive_screen_watch: Boolean(nextVal) }),
    });
    showToast(nextVal ? "Proactive Screen Watch enabled" : "Proactive Screen Watch paused");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
    syncScreenWatchUI(state.data?.config?.proactive_screen_watch !== false);
  } finally {
    state.togglingScreenWatch = false;
    syncScreenWatchUI(state.data?.config?.proactive_screen_watch !== false);
  }
}

/* --- Mirrored Live Action Confirmation Card in Web Console --- */

function setLiveConfirmDisabled(disabled) {
  ["#liveConfirmAltBtn", "#liveConfirmDenyBtn", "#liveConfirmApproveBtn"].forEach((sel) => {
    const b = $(sel);
    if (b) b.disabled = disabled;
  });
}

function hideLiveConfirmation() {
  state.activeLiveConfirm = null;
  state.submittingLiveConfirm = false;
  setLiveConfirmDisabled(false);
  const wrap = $("#liveConfirmWrap");
  const card = $("#liveConfirmCard");
  if (wrap) wrap.classList.add("hidden");
  if (card) card.setAttribute("aria-hidden", "true");
}

function showLiveConfirmation(payload) {
  if (!payload || typeof payload !== "object" || !payload.confirm_id) return;
  state.activeLiveConfirm = payload;
  state.submittingLiveConfirm = false;
  setLiveConfirmDisabled(false);

  const wrap = $("#liveConfirmWrap");
  const card = $("#liveConfirmCard");
  if (!wrap || !card) return;

  const risk = String(payload.risk_level || "high").toLowerCase();
  card.dataset.risk = risk;
  card.dataset.confirmId = String(payload.confirm_id);
  card.setAttribute("aria-hidden", "false");

  const titleEl = $("#liveConfirmTitle");
  if (titleEl) titleEl.textContent = String(payload.title || "Confirm Action?");

  const riskEl = $("#liveConfirmRisk");
  if (riskEl) {
    riskEl.textContent =
      risk === "critical"
        ? "Critical"
        : risk === "high"
        ? "High Risk"
        : risk === "medium"
        ? "Caution"
        : "Confirm";
  }

  const detailEl = $("#liveConfirmDetail");
  const detailText = String(payload.detail || "").trim();
  if (detailEl) {
    if (detailText) {
      detailEl.textContent = detailText;
      detailEl.classList.remove("hidden");
    } else {
      detailEl.textContent = "";
      detailEl.classList.add("hidden");
    }
  }

  const reasonEl = $("#liveConfirmReason");
  if (reasonEl) {
    reasonEl.textContent = String(payload.reason || "Please confirm before Strata runs this action.");
  }

  const altBtn = $("#liveConfirmAltBtn");
  const altLabel =
    payload.safer_alternative && payload.safer_alternative.label
      ? String(payload.safer_alternative.label).trim()
      : "";
  if (altBtn) {
    if (altLabel) {
      altBtn.innerHTML = `${ICONS.shieldCheck}<span>${escapeHtml(altLabel)}</span>`;
      altBtn.classList.remove("hidden");
    } else {
      altBtn.innerHTML = "";
      altBtn.classList.add("hidden");
    }
  }

  wrap.classList.remove("hidden");
}

function resolveLiveConfirmation(payload) {
  if (
    state.activeLiveConfirm &&
    payload &&
    payload.confirm_id &&
    String(payload.confirm_id) !== String(state.activeLiveConfirm.confirm_id)
  ) {
    return;
  }
  const hadActive = Boolean(state.activeLiveConfirm);
  hideLiveConfirmation();
  if (hadActive && payload && payload.message) {
    showToast(payload.message);
  }
}

async function submitLiveConfirmation(decision) {
  if (!state.activeLiveConfirm || state.submittingLiveConfirm) return;
  const confirmId = state.activeLiveConfirm.confirm_id;
  state.submittingLiveConfirm = true;
  setLiveConfirmDisabled(true);
  try {
    const res = await api(`/api/confirm/${encodeURIComponent(confirmId)}`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    });
    hideLiveConfirmation();
    if (res && res.message) {
      showToast(res.message);
    } else if (decision === "deny") {
      showToast("Action cancelled");
    }
  } catch (err) {
    showToast(err.message, true);
    state.submittingLiveConfirm = false;
    setLiveConfirmDisabled(false);
  }
}

function appendMessage(role, content, route = "", meta = null) {
  const stream = $("#chatStream");
  if (!stream) return;
  const empty = stream.querySelector(".empty-note, .stream-empty");
  if (empty) empty.remove();
  const brainBadge = buildBrainBadgeHtml(meta);
  const row = document.createElement("div");
  row.className = `msg-row ${role}`;
  row.innerHTML = `
    <div class="msg-meta">
      <span class="msg-speaker">${role === "user" ? "You" : "Strata"}</span>
      <span class="msg-meta-pills">
        ${brainBadge}
        ${route ? `<span class="msg-route-pill">${escapeHtml(route)}</span>` : ""}
      </span>
    </div>
    <div class="msg-body">${escapeHtml(content)}</div>
  `;
  stream.appendChild(row);
  row.scrollIntoView({ behavior: "smooth", block: "end" });
}

function updateLiveTranscriptMessage(role, content, route = "voice", isFinal = false, meta = null) {
  const text = String(content || "").trim();
  if (!text) return;
  const stream = $("#chatStream");
  if (!stream) return;
  const empty = stream.querySelector(".empty-note, .stream-empty");
  if (empty) empty.remove();

  const brainBadge = buildBrainBadgeHtml(meta);
  const liveAttr = `data-live-role="${role}"`;
  let row = stream.querySelector(`.msg-row.live-streaming[${liveAttr}]`);
  if (!row) {
    row = document.createElement("div");
    row.className = `msg-row ${role} live-streaming`;
    row.setAttribute("data-live-role", role);
    row.innerHTML = `
      <div class="msg-meta">
        <span class="msg-speaker">${role === "user" ? "You" : "Strata"}</span>
        <span class="msg-meta-pills">
          ${brainBadge}
          <span class="msg-route-pill">${escapeHtml(route)}</span>
        </span>
      </div>
      <div class="msg-body"></div>
    `;
    stream.appendChild(row);
  }
  const bodyEl = row.querySelector(".msg-body");
  if (bodyEl) bodyEl.textContent = text;
  const pillsEl = row.querySelector(".msg-meta-pills");
  if (pillsEl) {
    pillsEl.innerHTML = `${brainBadge}<span class="msg-route-pill">${escapeHtml(route)}</span>`;
  }

  if (isFinal) {
    row.classList.remove("live-streaming");
    row.removeAttribute("data-live-role");
    const countEl = $("#count-control");
    if (countEl) {
      const cur = parseInt(countEl.textContent || "0", 10) || 0;
      countEl.textContent = String(cur + 1);
    }
  }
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
  try {
    await api(`/api/workflows/${id}`, { method: "DELETE" });
    showToast("Workflow deleted");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function deleteMemory(id) {
  try {
    await api(`/api/memories/${id}`, { method: "DELETE" });
    showToast("Memory deleted");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function refreshState() {
  const data = await api("/api/state");
  renderState(data);
  return data;
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  state.ws = ws;
  ws.onopen = () => {
    state.wsOpen = true;
    updateConnectionStatusUI(state.lastData);
    notifyStateListeners();
  };
  ws.onclose = () => {
    state.wsOpen = false;
    updateConnectionStatusUI(state.lastData);
    notifyStateListeners();
    setTimeout(connectWs, 2500);
  };
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "studio_updated" && msg.data) {
        renderStudioAsset(msg.data);
      } else if (msg.type === "voice_transcript" && msg.data) {
        updateLiveTranscriptMessage(
          msg.data.role,
          msg.data.text,
          msg.data.route || "voice",
          Boolean(msg.data.final),
          msg.data
        );
      } else if (msg.type === "confirmation_required" && msg.data) {
        showLiveConfirmation(msg.data);
      } else if (msg.type === "confirmation_resolved" && msg.data) {
        resolveLiveConfirmation(msg.data);
      } else if (msg.type === "brain_activity" && msg.data) {
        renderBrainActivity(msg.data);
      } else if (msg.type === "workflow_saved") {
        refreshState().catch(() => {});
      } else if (msg.type === "safety_state" || msg.type === "voice_switched") {
        if (msg.type === "safety_state" && msg.data && msg.data.hard_stopped) {
          hideLiveConfirmation();
        }
        refreshState().catch((err) => showToast(err.message, true));
      } else if (msg.type === "config_updated") {
        if (state.lastData && msg.data?.config) {
          const merged = {
            ...state.lastData,
            config: msg.data.config,
            voice_session: msg.data.voice_session ?? state.lastData.voice_session,
            setup_status: msg.data.setup_status ?? state.lastData.setup_status,
          };
          renderState(merged);
        } else {
          refreshState().catch((err) => showToast(err.message, true));
        }
      }
    } catch (_) {}
  };
}

function syncVoiceButtonUI(listening, label = null) {
  state.listening = listening;
  $("#voiceBtn")?.classList.toggle("listening", listening);
  if ($("#voiceBtnLabel")) {
    $("#voiceBtnLabel").textContent = label || (listening ? "Listening" : "Voice");
  }
  notifyStateListeners();
}

if (window.StrataLiveVoice) {
  window.StrataLiveVoice.subscribe((ev) => {
    if (!ev) return;
    if (ev.type === "connecting") {
      syncVoiceButtonUI(true, "Connecting...");
    } else if (ev.type === "ready") {
      syncVoiceButtonUI(true, "Live");
      showToast(`Gemini Live connected (${ev.model || "gemini-4-live"} · ${ev.voice || "Aoede"})`);
    } else if (ev.type === "stopped") {
      syncVoiceButtonUI(false, "Voice");
    } else if (ev.type === "error") {
      showToast(ev.message || "Gemini Live error", true);
    } else if (ev.type === "tool_result") {
      appendMessage("user", ev.command, "gemini-live");
      appendMessage("assistant", ev.reply, ev.route || "instant_command");
      refreshState().catch(() => {});
    }
  });
}

async function toggleVoice() {
  const voiceProvider = state.data?.config?.voice_provider || "browser";
  if (voiceProvider === "gemini-live" && window.StrataLiveVoice) {
    if (state.listening || window.StrataLiveVoice.isActive()) {
      window.StrataLiveVoice.stop();
      api("/api/voice/stop", { method: "POST" }).catch(() => {});
      syncVoiceButtonUI(false, "Voice");
      return;
    }
    await window.StrataLiveVoice.toggle();
    return;
  }

  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRecognition) {
    showToast("Browser Web Speech unavailable — activate Gemini Live in Providers.", true);
    return;
  }
  if (state.listening && state.recognition) {
    state.recognition.stop();
    syncVoiceButtonUI(false, "Voice");
    return;
  }
  const rec = new SpeechRecognition();
  rec.continuous = true;
  rec.interimResults = false;
  rec.lang = "en-US";
  rec.onstart = () => syncVoiceButtonUI(true, "Listening");
  rec.onresult = (ev) => {
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    const transcript = ev.results[ev.results.length - 1][0].transcript;
    runCommand(transcript, true);
  };
  rec.onend = () => syncVoiceButtonUI(false, "Voice");
  state.recognition = rec;
  rec.start();
}

// System Menu (on STRATA topbar)
$("#systemMenuBtn")?.addEventListener("click", (e) => {
  e.stopPropagation();
  window.StrataUI.openMenu($("#systemMenuBtn"), [
    {
      label: "Toggle Decision 2 Inspector",
      onSelect: () => {
        switchTab("control");
        $("#inspectorDrawer")?.classList.toggle("open");
      },
    },
    {
      label: "Open Providers & Setup",
      kbd: "Alt+5",
      onSelect: () => switchTab("providers"),
    },
    {
      label: "Run Autonomous Voice Lab",
      kbd: "Alt+6",
      onSelect: () => {
        switchTab("voicelab");
        $("#runVoiceLabBtn")?.click();
      },
    },
    { divider: true },
    {
      label: "Pause Desktop Execution",
      onSelect: async () => {
        try {
          await api("/api/safety/pause", { method: "POST" });
          showToast("Execution paused");
          await refreshState();
        } catch (err) {
          showToast(err.message, true);
        }
      },
    },
    {
      label: "Hard Stop (Esc ×2)",
      kbd: "Esc×2",
      danger: true,
      onSelect: () => $("#stopBtn")?.click(),
    },
  ]);
});

// Navigation, Sidebar & Theme
$$(".nav-tab").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
$("#sidebarToggleBtn")?.addEventListener("click", toggleSidebar);
$("#sidebarCloseBtn")?.addEventListener("click", closeMobileSidebar);
$("#sidebarBackdrop")?.addEventListener("click", closeMobileSidebar);
$("#themeToggleBtn")?.addEventListener("click", toggleTheme);
$("#sidebarProviderBtn")?.addEventListener("click", () => switchTab("providers"));
$("#newCommandBtn")?.addEventListener("click", () => {
  switchTab("control");
  $("#commandInput")?.focus();
});
$("#quickFocusBtn")?.addEventListener("click", () => {
  switchTab("control");
  $("#commandInput")?.focus();
});
$("#inspectorToggleBtn")?.addEventListener("click", () => {
  switchTab("control");
  $("#inspectorDrawer")?.classList.toggle("open");
});
$("#inspectorCloseBtn")?.addEventListener("click", () => setInspectorOpen(false));
$("#overlayLaunchBtn")?.addEventListener("click", async () => {
  const btn = $("#overlayLaunchBtn");
  const label = $("#overlayLaunchLabel");
  if (btn) btn.disabled = true;
  try {
    const status = await api("/api/overlay/status");
    if (status && status.running) {
      if (label) label.textContent = "Stopping...";
      await api("/api/voice/stop", { method: "POST" }).catch(() => {});
      await api("/api/overlay/stop", { method: "POST" });
      showToast("Desktop Overlay closed");
      if (label) label.textContent = "Overlay";
    } else {
      if (label) label.textContent = "Launching...";
      const res = await api("/api/overlay/launch", { method: "POST" });
      if (res && res.running) {
        showToast("Desktop Overlay active");
        if (label) label.textContent = "Overlay On";
      } else {
        showToast("Desktop Overlay launch requested");
        if (label) label.textContent = "Overlay";
      }
    }
  } catch (err) {
    showToast(`Desktop Overlay unavailable: ${err.message}`, true);
    if (label) label.textContent = "Overlay";
  } finally {
    if (btn) btn.disabled = false;
  }
});

// Readiness chip smooth scroll & focus
$$(".readiness-chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    const target = $(chip.dataset.scrollTarget);
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "start" });
      target.focus({ preventScroll: true });
    }
  });
});

// Command Bar
$("#commandForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = $("#commandInput");
  const val = inp.value;
  inp.value = "";
  await runCommand(val, false);
});

$("#voiceBtn")?.addEventListener("click", toggleVoice);

$("#screenWatchBtn")?.addEventListener("click", () => {
  const current = state.data?.config?.proactive_screen_watch !== false;
  setProactiveScreenWatch(!current);
});

$("#glProactiveScreenWatch")?.addEventListener("change", (e) => {
  setProactiveScreenWatch(Boolean(e.target.checked));
});

$("#liveConfirmAltBtn")?.addEventListener("click", () => submitLiveConfirmation("alternative"));
$("#liveConfirmDenyBtn")?.addEventListener("click", () => submitLiveConfirmation("deny"));
$("#liveConfirmApproveBtn")?.addEventListener("click", () => submitLiveConfirmation("approve"));

$$(".seg-btn").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const mode = btn.dataset.mode;
    try {
      await api("/api/config", { method: "PATCH", body: JSON.stringify({ mode }) });
      showToast(`Mode switched to ${mode.toUpperCase()}`);
      await refreshState();
    } catch (err) {
      showToast(err.message, true);
    }
  });
});

$("#stopBtn")?.addEventListener("click", async () => {
  try {
    window.StrataLiveVoice?.stop?.();
    if (state.listening && state.recognition) {
      state.recognition.stop();
    }
    syncVoiceButtonUI(false, "Voice");
    await api("/api/voice/stop", { method: "POST" }).catch(() => {});
    await api("/api/safety/escape", { method: "POST" });
    await api("/api/safety/escape", { method: "POST" });
    showToast("Hard-stopped all execution & voice", true);
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("#resumeBtn")?.addEventListener("click", async () => {
  try {
    await api("/api/safety/resume", { method: "POST" });
    showToast("Execution resumed");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("#confirmApproveBtn")?.addEventListener("click", async () => {
  if (!state.pendingToken) return;
  try {
    const res = await api("/api/confirm", {
      method: "POST",
      body: JSON.stringify({ token: state.pendingToken, approve: true }),
    });
    state.pendingToken = null;
    $("#confirmBanner")?.classList.add("hidden");
    appendMessage("assistant", res.reply, "confirm");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("#confirmDenyBtn")?.addEventListener("click", async () => {
  if (!state.pendingToken) return;
  try {
    await api("/api/confirm", {
      method: "POST",
      body: JSON.stringify({ token: state.pendingToken, approve: false }),
    });
    state.pendingToken = null;
    $("#confirmBanner")?.classList.add("hidden");
    showToast("Action cancelled");
  } catch (err) {
    showToast(err.message, true);
  }
});

// Keyboard shortcuts
window.addEventListener("keydown", async (e) => {
  if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
    e.preventDefault();
    $("#commandInput")?.focus();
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
      try {
        await api("/api/safety/escape", { method: "POST" });
        await api("/api/safety/escape", { method: "POST" });
        showToast("Hard-stopped (Esc ×2)", true);
        await refreshState();
      } catch (err) {
        showToast(err.message, true);
      }
    }
    state.lastEscTs = now;
  }
});

// Studio controls (live CSS preview + double-click reset + lossless Pillow commit)
$("#studioGenForm")?.addEventListener("submit", async (e) => {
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
  } catch (err) {
    showToast(err.message, true);
  } finally {
    setBusy(false);
  }
});

$$("#studioSliders input[type='range']").forEach((slider) => {
  slider.addEventListener("input", () => {
    const key = slider.dataset.adj;
    const valEl = $(`#val-${key}`);
    if (valEl) valEl.textContent = parseFloat(slider.value).toFixed(2);
    applyLiveStudioPreview();
  });
  slider.addEventListener("dblclick", async () => {
    slider.value = "0";
    const key = slider.dataset.adj;
    const valEl = $(`#val-${key}`);
    if (valEl) valEl.textContent = "0.00";
    applyLiveStudioPreview();
    if (!state.activeStudioId) return;
    try {
      const asset = await api(`/api/studio/${state.activeStudioId}/adjust`, {
        method: "POST",
        body: JSON.stringify({ [key]: 0 }),
      });
      renderStudioAsset(asset);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  slider.addEventListener("change", async () => {
    if (!state.activeStudioId) return;
    const key = slider.dataset.adj;
    const val = parseFloat(slider.value);
    try {
      const asset = await api(`/api/studio/${state.activeStudioId}/adjust`, {
        method: "POST",
        body: JSON.stringify({ [key]: val }),
      });
      renderStudioAsset(asset);
    } catch (err) {
      showToast(err.message, true);
    }
  });
});

$("#studioResetBtn")?.addEventListener("click", async () => {
  if (!state.activeStudioId) return;
  try {
    const asset = await api(`/api/studio/${state.activeStudioId}/adjust`, {
      method: "POST",
      body: JSON.stringify({ warmth: 0, exposure: 0, contrast: 0, saturation: 0, sharpness: 0 }),
    });
    renderStudioAsset(asset);
    showToast("Studio adjustments reset");
  } catch (err) {
    showToast(err.message, true);
  }
});

// Workflows form
$("#workflowCreateForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = ($("#wfNameInput")?.value || "").trim();
  const description = ($("#wfDescInput")?.value || "").trim();
  const steps = ($("#wfStepsInput")?.value || "").trim();
  if (!name) return;
  try {
    await api("/api/workflows", {
      method: "POST",
      body: JSON.stringify({ name, description, steps }),
    });
    if ($("#wfNameInput")) $("#wfNameInput").value = "";
    if ($("#wfDescInput")) $("#wfDescInput").value = "";
    if ($("#wfStepsInput")) $("#wfStepsInput").value = "";
    showToast(`Workflow "${name}" saved`);
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

// Research form
$("#researchForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const raw = $("#researchQueryInput").value.trim();
  if (!raw) return;
  setBusy(true);
  try {
    const body = /^https?:\/\//i.test(raw) ? { query: raw, url: raw } : { query: raw };
    await api("/api/research", { method: "POST", body: JSON.stringify(body) });
    await refreshState();
    showToast("Research pulled");
  } catch (err) {
    showToast(err.message, true);
  } finally {
    setBusy(false);
  }
});

// Section 1: Active Endpoint & Custom Provider (Create/Edit)
$("#activeProviderForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const active_provider = state.selects.provider.getValue();
  if (!active_provider) return;
  try {
    await api("/api/config", {
      method: "PATCH",
      body: JSON.stringify({ active_provider }),
    });
    showToast("Active endpoint saved");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("#cpCancelEditBtn")?.addEventListener("click", () => {
  resetCustomProviderForm();
});

$("#cpFetchModelsBtn")?.addEventListener("click", () => {
  fetchCustomProviderModels();
});

$("#cpTestConnectionBtn")?.addEventListener("click", () => {
  testCustomProviderConnection();
});

// Clear a stale connection-test result as soon as the entered settings change
["#cpBaseUrlInput", "#cpKeysInput", "#cpNameInput", "#cpManualModelInput"].forEach((sel) => {
  $(sel)?.addEventListener("input", () => {
    clearCpTestNotice();
  });
});
$("#cpRequiresKey")?.addEventListener("change", () => {
  clearCpTestNotice();
});

$("#cpToggleManualBtn")?.addEventListener("click", () => {
  state.cpManualInput = !state.cpManualInput;
  renderCpModelsEditor();
  if (state.cpManualInput) $("#cpManualModelInput")?.focus();
});

$("#cpModelSearchInput")?.addEventListener("input", (e) => {
  state.cpModelSearch = e.target.value;
  renderCpFetchedList();
});

$("#cpSelectAllShownBtn")?.addEventListener("click", () => {
  const filtered = getFilteredFetchedModels();
  const existing = new Set(state.cpModels.map((m) => m.id));
  const additions = filtered
    .filter((m) => !existing.has(m.id))
    .map((m) => ({
      id: m.id,
      display_name: m.display_name && m.display_name !== m.id ? m.display_name : "",
    }));
  if (!additions.length) return;
  commitCpModels([...state.cpModels, ...additions], state.cpDefaultModel || additions[0].id);
});

$("#cpAddModelBtn")?.addEventListener("click", () => {
  addManualCpModel();
});

$("#cpManualModelInput")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    addManualCpModel();
  }
});

$("#customProviderForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("#cpNameInput").value.trim();
  const base_url = $("#cpBaseUrlInput").value.trim();
  const api_format = state.selects.cpFormat.getValue();
  const requires_api_key = $("#cpRequiresKey").checked;
  const set_active = $("#cpSetActive").checked;
  const api_keys = $("#cpKeysInput").value.trim();

  // If user typed a model ID in the manual input without clicking "+ Add model", include it seamlessly
  const pendingManual = $("#cpManualModelInput")?.value.trim() || "";
  if (pendingManual && !state.cpModels.some((m) => m.id === pendingManual)) {
    state.cpModels.push({ id: pendingManual, display_name: "" });
    if (!state.cpDefaultModel) state.cpDefaultModel = pendingManual;
    $("#cpManualModelInput").value = "";
  }

  if (!name || !base_url) return;
  if (!state.cpModels.length) {
    showToast("Add or fetch at least one model before saving.", true);
    $("#cpManualModelInput")?.focus();
    return;
  }

  const models = state.cpModels.map((m) => ({
    id: m.id.trim(),
    display_name: (m.display_name || "").trim(),
  })).filter((m) => m.id);

  const default_model = models.some((m) => m.id === state.cpDefaultModel)
    ? state.cpDefaultModel
    : models[0].id;

  try {
    if (state.editingCustomProviderId) {
      const id = state.editingCustomProviderId;
      await api(`/api/custom-providers/${id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name,
          base_url,
          default_model,
          models,
          api_format,
          requires_api_key,
        }),
      });
      if (api_keys) {
        await api("/api/keys", {
          method: "POST",
          body: JSON.stringify({
            provider: `custom:${id}`,
            keys: api_keys,
            label: name,
          }),
        });
      }
      if (set_active) {
        await api("/api/config", {
          method: "PATCH",
          body: JSON.stringify({ active_provider: `custom:${id}:${default_model}` }),
        });
      }
      resetCustomProviderForm();
      showToast(`Saved changes to "${name}"`);
      await refreshState();
    } else {
      await api("/api/custom-providers", {
        method: "POST",
        body: JSON.stringify({
          name,
          base_url,
          default_model,
          models,
          api_format,
          requires_api_key,
          api_keys,
          set_active,
        }),
      });
      resetCustomProviderForm();
      showToast(`Added custom provider "${name}"`);
      await refreshState();
    }
  } catch (err) {
    showToast(err.message, true);
  }
});

// Section 2: Gemini Decision
$("#geminiDecisionForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const decision_backend = state.selects.decision.getValue();
  const mode = state.selects.gdMode.getValue();
  const rawRisk = parseFloat($("#gdRiskThreshold").value);
  const rawInj = parseFloat($("#gdInjectionThreshold").value);
  const decision_risk_threshold = Number.isFinite(rawRisk) ? Math.min(1, Math.max(0, rawRisk)) : 0.45;
  const decision_injection_threshold = Number.isFinite(rawInj) ? Math.min(1, Math.max(0, rawInj)) : 0.50;
  const keyVal = $("#gdGeminiKeyInput").value.trim();

  const patch = {
    decision_backend,
    mode,
    decision_risk_threshold,
    decision_injection_threshold,
  };
  if (keyVal) {
    patch.secrets = { gemini_api_key: keyVal };
  }

  try {
    await api("/api/config", { method: "PATCH", body: JSON.stringify(patch) });
    $("#gdGeminiKeyInput").value = "";
    showToast("Gemini Decision settings saved");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

// Section 3: Gemini Live
async function saveGeminiLiveSettings(forceActivate = false) {
  const voice_provider = forceActivate ? "gemini-live" : state.selects.voice.getValue();
  const gemini_live_model = state.selects.geminiLiveModel?.getValue() || "gemini-4-live";
  const geminiVoice = state.selects.geminiVoice.getValue() || "Aoede";
  const keyVal = $("#glGeminiKeyInput").value.trim();

  const patch = {
    voice_provider,
    gemini_live_model,
    proactive_screen_watch: Boolean($("#glProactiveScreenWatch")?.checked ?? true),
  };
  if (voice_provider === "gemini-live") {
    patch.active_voice_id = geminiVoice;
  }
  if (keyVal) {
    patch.secrets = { gemini_api_key: keyVal };
  }

  try {
    await api("/api/config", { method: "PATCH", body: JSON.stringify(patch) });
    $("#glGeminiKeyInput").value = "";
    if (forceActivate) {
      state.selects.voice.setValue("gemini-live", true);
    }
    showToast(forceActivate ? `Gemini Live activated (${gemini_live_model} · ${geminiVoice})` : "Gemini Live settings saved");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
}

$("#geminiLiveForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  await saveGeminiLiveSettings(false);
});

$("#activateGeminiLiveBtn")?.addEventListener("click", async () => {
  await saveGeminiLiveSettings(true);
});

// Secondary: Multi-Key Pools, Fish Cloned Voice, Privacy Shield
$("#keyPoolForm")?.addEventListener("submit", async (e) => {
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

$("#voiceCloneForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("#cloneName").value.trim();
  const voice_id = $("#cloneId").value.trim();
  if (!name || !voice_id) return;
  try {
    await api("/api/voice/clone", { method: "POST", body: JSON.stringify({ name, voice_id }) });
    showToast(`Cloned voice "${name}" activated`);
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("#privacyForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const lines = $("#privacyWindows").value.split("\n").map((s) => s.trim()).filter(Boolean);
  try {
    await api("/api/config", { method: "PATCH", body: JSON.stringify({ privacy_excluded_windows: lines }) });
    showToast("Privacy Shield updated");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

// Autonomous Voice Lab
$("#runVoiceLabBtn")?.addEventListener("click", async () => {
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
  } catch (err) {
    out.innerHTML = `<div class="empty-card"><p class="empty-note">${escapeHtml(err.message)}</p></div>`;
    showToast(err.message, true);
  } finally {
    setBusy(false);
  }
});

// Boot
initCustomSelects();
renderCpModelsEditor();
window.StrataUI.initSecretInputs();
connectWs();
refreshState().catch((err) => showToast(err.message, true));

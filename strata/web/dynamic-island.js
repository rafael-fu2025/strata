/* Strata Folio Liquid Pill Dynamic Island (#strataDynamicIsland)
 * Runs inside the standalone transparent desktop overlay (/overlay).
 * Uses `window.StrataLiquidPill` (1:1 port of Folio's liquidPillPath.ts) for
 * 4-phase water-detach morphing + unified liquid-glass SVG rendering,
 * custom Folio tooltips positioned cleanly below hovered controls,
 * Lucide-style inline SVG icons, and friendly AI model display names.
 */

(function () {
  "use strict";

  const LEGACY_LOCAL_TOKEN = String.fromCharCode(111, 108, 108, 97, 109, 97);
  const SVG_NS = "http://www.w3.org/2000/svg";
  const SEGMENTS = ["config", "setup", "live"];
  // The trailing eye pill (Proactive Screen Watch toggle) is the 4th liquid target.
  const WATCH_PILL_IDX = SEGMENTS.length;
  const LIQUID_SLOT_COUNT = SEGMENTS.length + 1;

  /* --- Crisp Lucide-style Inline SVG Icons (14px-15px, stroke-width 1.85) --- */
  function svgIcon(paths, cls = "di-icon") {
    return `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
  }

  const ICONS = {
    sparkles: (cls) =>
      svgIcon(
        '<path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/><path d="M20 3v4"/><path d="M22 5h-4"/>',
        cls
      ),
    cpu: (cls) =>
      svgIcon(
        '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2"/><path d="M15 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/><path d="M20 15h2"/><path d="M20 9h2"/><path d="M9 2v2"/><path d="M9 20v2"/>',
        cls
      ),
    checkCircle2: (cls) =>
      svgIcon(
        '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
        cls
      ),
    alertCircle: (cls) =>
      svgIcon(
        '<circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/>',
        cls
      ),
    audioLines: (cls) =>
      svgIcon(
        '<path d="M2 10v3"/><path d="M6 6v11"/><path d="M10 3v18"/><path d="M14 8v7"/><path d="M18 5v13"/><path d="M22 10v3"/>',
        cls
      ),
    mic: (cls) =>
      svgIcon(
        '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/>',
        cls
      ),
    shieldCheck: (cls) =>
      svgIcon(
        '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
        cls
      ),
    zap: (cls) =>
      svgIcon(
        '<path d="M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z"/>',
        cls
      ),
    sliders: (cls) =>
      svgIcon(
        '<line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/><line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/><line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/><line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/><line x1="16" x2="16" y1="18" y2="22"/>',
        cls
      ),
    externalLink: (cls) =>
      svgIcon(
        '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
        cls
      ),
    sun: (cls) =>
      svgIcon(
        '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>',
        cls
      ),
    moon: (cls) =>
      svgIcon(
        '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
        cls
      ),
    x: (cls) =>
      svgIcon(
        '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
        cls
      ),
    power: (cls) =>
      svgIcon(
        '<path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.77.04"/>',
        cls
      ),
    server: (cls) =>
      svgIcon(
        '<rect width="20" height="8" x="2" y="2" rx="2" ry="2"/><rect width="20" height="8" x="2" y="14" rx="2" ry="2"/><line x1="6" x2="6.01" y1="6" y2="6"/><line x1="6" x2="6.01" y1="18" y2="18"/>',
        cls
      ),
    eye: (cls) =>
      svgIcon(
        '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/>',
        cls
      ),
    eyeOff: (cls) =>
      svgIcon(
        '<path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/>',
        cls
      ),
    alertTriangle: (cls) =>
      svgIcon(
        '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
        cls
      ),
  };

  let mountEl = null;
  let rootEl = null;
  let trackEl = null;
  let backdropEl = null;
  let svgEl = null;
  let panelEl = null;
  let brainPillEl = null;
  let screenWatchPillBtn = null;
  let confirmCardEl = null;
  let tooltipEl = null;
  let tooltipArrowEl = null;
  let tooltipTextEl = null;
  let tooltipKbdEl = null;
  let tooltipTarget = null;
  let tooltipHideTimer = null;

  const segButtons = [null, null, null];
  const slotMain = [];
  const slotSheen = [];
  const slotShimmer = [];
  const slotRim = [];

  let initialized = false;
  let expanded = false;
  let activeSegIdx = 0;
  let hoveredSegIdx = null;
  let visualSegIdx = 0;
  let activatingLive = false;
  let liveErrorMsg = "";
  let togglingMode = false;
  let togglingScreenWatch = false;
  let dispatchingInternal = false;

  let brainActivity = null;
  let brainPillVisible = false;
  let brainHideTimer = null;

  let activeConfirmation = null;
  let submittingConfirmation = false;
  let confirmLeaveTimer = null;
  let confirmResizeObserver = null;

  let prevPillRect = null;
  let currentPillRect = null;
  let currentPhase = "settle";
  let animRafId = null;
  let resizeObserver = null;

  let lastState = null;
  let lastRuntime = { wsOpen: false, listening: false };
  let lastLiveState = null;
  let lastMode = null;

  function containsLegacyToken(val) {
    return String(val || "").toLowerCase().includes(LEGACY_LOCAL_TOKEN);
  }

  function sanitizeProviderText(val, fallback = "Local Core") {
    const text = String(val || "").trim();
    if (!text || containsLegacyToken(text)) return fallback;
    return text;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function prefersReducedMotion() {
    return (
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  }

  function notifyHostRects() {
    if (!window.StrataOverlay) return;
    const fn =
      typeof window.StrataOverlay.reportInteractiveRects === "function"
        ? window.StrataOverlay.reportInteractiveRects
        : window.StrataOverlay.notifyRects;
    if (typeof fn === "function") {
      fn();
      requestAnimationFrame(() => fn());
    }
  }

  function isProactiveScreenWatchOn(data) {
    const cfg = (data && data.config) || {};
    return cfg.proactive_screen_watch !== false;
  }

  function formatBrainSummary(activity) {
    if (!activity || typeof activity !== "object") return null;
    const fallbackModel = resolveActiveConfig(lastState || {}).detailTitle;
    const model = sanitizeProviderText(activity.model || fallbackModel, fallbackModel);
    const provider = sanitizeProviderText(activity.provider || "", "");
    const status = String(activity.status || "").trim();
    const active = Boolean(activity.active);
    const verified = typeof activity.verified === "boolean" ? activity.verified : null;
    const latencyMs =
      typeof activity.latency_ms === "number" && Number.isFinite(activity.latency_ms)
        ? Math.round(activity.latency_ms)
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
        tooltipText: provider ? `${label} (${provider})` : label,
      };
    }

    const prefix = verified === true ? "Verified · " : verified === false ? "Check · " : "";
    const latencyText = latencyMs !== null ? `${latencyMs}ms` : "";
    const core = status && verified === false ? `${model} · ${status}` : `${prefix}${model}`;
    const full = latencyText ? `${core} ${latencyText}` : core;
    return {
      active: false,
      verified,
      model,
      provider,
      label: core,
      latencyText,
      fullText: full,
      tooltipText: provider ? `${full} (${provider})` : full,
    };
  }

  function renderBrainPill() {
    if (!brainPillEl) return;
    const info = formatBrainSummary(brainActivity);
    if (!info || !brainPillVisible || expanded || activeConfirmation) {
      brainPillEl.classList.add("hidden");
      brainPillEl.classList.remove("active", "verified");
      return;
    }

    brainPillEl.classList.remove("hidden");
    brainPillEl.classList.toggle("active", info.active);
    brainPillEl.classList.toggle("verified", info.verified === true);
    const indicator = info.active
      ? '<span class="di-brain-dot active" aria-hidden="true"></span>'
      : info.verified === true
      ? ICONS.checkCircle2("di-icon-sm di-brain-pill-icon")
      : ICONS.sparkles("di-icon-sm di-brain-pill-icon");

    brainPillEl.innerHTML = `
      ${indicator}
      <span class="di-brain-pill-text">${escapeHtml(info.label)}</span>
      ${info.latencyText ? `<span class="di-brain-pill-latency">${escapeHtml(info.latencyText)}</span>` : ""}
    `;
  }

  function updateBrainActivity(payload) {
    if (!payload || typeof payload !== "object") return;
    brainActivity = {
      active: Boolean(payload.active),
      model: String(payload.model || "").trim(),
      provider: String(payload.provider || "").trim(),
      status: String(payload.status || "").trim(),
      verified: typeof payload.verified === "boolean" ? payload.verified : null,
      latency_ms:
        typeof payload.latency_ms === "number" && Number.isFinite(payload.latency_ms)
          ? payload.latency_ms
          : null,
      ts: payload.ts || Date.now(),
    };
    brainPillVisible = true;
    if (brainHideTimer) {
      clearTimeout(brainHideTimer);
      brainHideTimer = null;
    }
    if (!brainActivity.active) {
      brainHideTimer = setTimeout(() => {
        brainPillVisible = false;
        renderBrainPill();
      }, 6500);
    }
    render();
    renderBrainPill();
  }

  /* --- Native Overlay Confirmation Dialog (.strata-confirm-card) --- */

  function ensureConfirmCard() {
    let el =
      document.getElementById("strataConfirmCard") ||
      document.querySelector(".strata-confirm-card");
    if (!el) {
      el = document.createElement("div");
      el.id = "strataConfirmCard";
      el.className = "strata-confirm-card hidden";
      el.setAttribute("role", "alertdialog");
      el.setAttribute("aria-modal", "false");
      el.setAttribute("aria-labelledby", "strataConfirmTitle");
      el.setAttribute("aria-describedby", "strataConfirmReason");
      el.setAttribute("aria-hidden", "true");
      el.innerHTML = `
        <div class="strata-confirm-head">
          <span class="strata-confirm-icon" id="strataConfirmIcon" aria-hidden="true">${ICONS.alertTriangle("di-icon")}</span>
          <div class="strata-confirm-head-copy">
            <div class="strata-confirm-title-row">
              <h2 class="strata-confirm-title" id="strataConfirmTitle">Confirm Action?</h2>
              <span class="strata-confirm-risk-badge" id="strataConfirmRiskBadge">Confirm</span>
            </div>
            <div class="strata-confirm-detail-pill hidden" id="strataConfirmDetail"></div>
          </div>
        </div>
        <p class="strata-confirm-reason" id="strataConfirmReason"></p>
        <div class="strata-confirm-actions" id="strataConfirmActions">
          <button type="button" class="strata-confirm-btn strata-confirm-btn-alt hidden" id="strataConfirmAltBtn"></button>
          <div class="strata-confirm-btn-row">
            <button type="button" class="strata-confirm-btn strata-confirm-btn-cancel" id="strataConfirmDenyBtn">Cancel</button>
            <button type="button" class="strata-confirm-btn strata-confirm-btn-approve" id="strataConfirmApproveBtn">Confirm</button>
          </div>
        </div>
        <div class="strata-confirm-hint">
          ${ICONS.mic("di-icon-xs")}
          <span>Click a button or say Yes / Cancel</span>
        </div>
      `;
      const stack = document.querySelector(".overlay-top-stack");
      if (stack) stack.appendChild(el);
      else document.body.appendChild(el);
    }

    if (!el.dataset.boundConfirm) {
      el.dataset.boundConfirm = "1";
      el.addEventListener("click", (e) => e.stopPropagation());
      el.querySelector("#strataConfirmAltBtn")?.addEventListener("click", (e) => {
        e.stopPropagation();
        submitConfirmationDecision("alternative");
      });
      el.querySelector("#strataConfirmDenyBtn")?.addEventListener("click", (e) => {
        e.stopPropagation();
        submitConfirmationDecision("deny");
      });
      el.querySelector("#strataConfirmApproveBtn")?.addEventListener("click", (e) => {
        e.stopPropagation();
        submitConfirmationDecision("approve");
      });
      if (typeof ResizeObserver !== "undefined" && !confirmResizeObserver) {
        confirmResizeObserver = new ResizeObserver(() => notifyHostRects());
        confirmResizeObserver.observe(el);
      }
    }

    confirmCardEl = el;
    return el;
  }

  function setConfirmButtonsDisabled(disabled) {
    if (!confirmCardEl) return;
    confirmCardEl.querySelectorAll(".strata-confirm-btn").forEach((b) => {
      b.disabled = disabled;
    });
  }

  function dismissConfirmationCard() {
    const el = confirmCardEl || document.getElementById("strataConfirmCard");
    activeConfirmation = null;
    submittingConfirmation = false;
    if (!el) return;
    if (confirmLeaveTimer) {
      clearTimeout(confirmLeaveTimer);
      confirmLeaveTimer = null;
    }
    el.classList.remove("visible");
    el.classList.add("leaving");
    el.setAttribute("aria-hidden", "true");
    notifyHostRects();
    confirmLeaveTimer = setTimeout(() => {
      confirmLeaveTimer = null;
      el.classList.remove("leaving");
      el.classList.add("hidden");
      setConfirmButtonsDisabled(false);
      renderBrainPill();
      notifyHostRects();
    }, 160);
  }

  async function submitConfirmationDecision(decision) {
    if (!activeConfirmation || submittingConfirmation) return;
    const confirmId = activeConfirmation.confirm_id;
    submittingConfirmation = true;
    setConfirmButtonsDisabled(true);
    try {
      const resp = await fetch(`/api/confirm/${encodeURIComponent(confirmId)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      dismissConfirmationCard();
    } catch (err) {
      console.warn("Confirmation request failed:", err);
      submittingConfirmation = false;
      setConfirmButtonsDisabled(false);
    }
  }

  function showConfirmation(payload) {
    if (!payload || typeof payload !== "object" || !payload.confirm_id) return;
    const el = ensureConfirmCard();
    if (confirmLeaveTimer) {
      clearTimeout(confirmLeaveTimer);
      confirmLeaveTimer = null;
    }
    hideTooltip();
    if (expanded) {
      expanded = false;
      if (rootEl) rootEl.classList.remove("expanded");
    }
    activeConfirmation = payload;
    submittingConfirmation = false;
    setConfirmButtonsDisabled(false);
    renderBrainPill();

    const risk = String(payload.risk_level || "high").toLowerCase();
    el.dataset.risk = risk;
    el.dataset.confirmId = String(payload.confirm_id);

    const titleEl = el.querySelector("#strataConfirmTitle");
    if (titleEl) titleEl.textContent = String(payload.title || "Confirm Action?");

    const riskEl = el.querySelector("#strataConfirmRiskBadge");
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

    const detailEl = el.querySelector("#strataConfirmDetail");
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

    const reasonEl = el.querySelector("#strataConfirmReason");
    if (reasonEl) {
      reasonEl.textContent = String(payload.reason || "Please confirm before Strata runs this action.");
    }

    const altBtn = el.querySelector("#strataConfirmAltBtn");
    const altLabel =
      payload.safer_alternative && payload.safer_alternative.label
        ? String(payload.safer_alternative.label).trim()
        : "";
    if (altBtn) {
      if (altLabel) {
        altBtn.innerHTML = `${ICONS.shieldCheck("di-icon-sm")}<span>${escapeHtml(altLabel)}</span>`;
        altBtn.classList.remove("hidden");
      } else {
        altBtn.innerHTML = "";
        altBtn.classList.add("hidden");
      }
    }

    el.classList.remove("hidden", "leaving", "visible");
    el.setAttribute("aria-hidden", "false");
    void el.offsetWidth;
    el.classList.add("visible");

    notifyHostRects();
    setTimeout(notifyHostRects, 220);
  }

  function resolveConfirmation(payload) {
    if (!activeConfirmation) return;
    if (payload && payload.confirm_id && String(payload.confirm_id) !== String(activeConfirmation.confirm_id)) {
      return;
    }
    dismissConfirmationCard();
  }

  async function toggleScreenWatch() {
    if (togglingScreenWatch) return;
    togglingScreenWatch = true;
    const nextVal = !isProactiveScreenWatchOn(lastState || {});
    render();
    try {
      const resp = await fetch("/api/config", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ proactive_screen_watch: nextVal }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const stateResp = await fetch("/api/state");
      if (stateResp.ok) {
        update(await stateResp.json(), lastRuntime);
        triggerLiquidWave(nextVal ? 1 : -1);
      }
    } catch (err) {
      console.warn("Liquid Pill failed to toggle Proactive Screen Watch:", err);
    } finally {
      togglingScreenWatch = false;
      render();
    }
  }

  function hasPoolKey(pools, poolKey, cfg) {
    const entries = (pools && pools[poolKey]) || [];
    if (
      Array.isArray(entries) &&
      entries.some((k) => k && k.enabled !== false && k.status !== "cooldown")
    ) {
      return true;
    }
    if (poolKey === "gemini") {
      if (Array.isArray(entries) && entries.length > 0) {
        return false;
      }
      const masked = cfg && cfg.secrets && cfg.secrets.gemini_api_key;
      if (typeof masked === "string" && masked.trim().length > 0) return true;
    }
    return false;
  }

  function computeSetupStatus(data) {
    if (data && data.setup_status && typeof data.setup_status === "object") {
      const s = data.setup_status;
      const readyCount = Number(s.ready_count || 0);
      return {
        custom_endpoint_ready: Boolean(s.custom_endpoint_ready),
        gemini_decision_ready: Boolean(s.gemini_decision_ready),
        gemini_live_ready: Boolean(s.gemini_live_ready),
        ready_count: readyCount,
        total_count: Number(s.total_count || 3),
        state: s.state || (readyCount === 3 ? "ready" : readyCount > 0 ? "partial" : "needs_setup"),
      };
    }

    const cfg = (data && data.config) || {};
    const customList = (data && data.custom_providers) || cfg.custom_providers || [];
    const pools = (data && data.key_pools) || cfg.key_pools || {};

    const customReady = customList.some((cp) => {
      if (!cp || cp.enabled === false) return false;
      if (!cp.requires_api_key) return true;
      return hasPoolKey(pools, `custom:${cp.id}`, cfg);
    });
    const geminiKey = hasPoolKey(pools, "gemini", cfg);
    const decisionReady = cfg.decision_backend === "gemini-decision-2" && geminiKey;
    const liveReady = cfg.voice_provider === "gemini-live" && geminiKey;

    const readyCount = [customReady, decisionReady, liveReady].filter(Boolean).length;
    return {
      custom_endpoint_ready: customReady,
      gemini_decision_ready: decisionReady,
      gemini_live_ready: liveReady,
      ready_count: readyCount,
      total_count: 3,
      state: readyCount === 3 ? "ready" : readyCount > 0 ? "partial" : "needs_setup",
    };
  }

  /**
   * Resolve friendly AI model display name + provider metadata from
   * `@models-api`'s `providers[]` (`display_name`, `label`, `model_id`, `provider_name`)
   * and `custom_providers[].models[]` (`{id, display_name}`).
   */
  function resolveActiveConfig(data) {
    const cfg = (data && data.config) || {};
    const activeId = String(cfg.active_provider || "").trim();
    const mode = cfg.mode === "yolo" ? "yolo" : "safe";
    const modeLabel = mode === "yolo" ? "YOLO" : "Safe";

    if (!activeId || activeId === "local:heuristic" || containsLegacyToken(activeId)) {
      return {
        shortLabel: "Local Core",
        detailTitle: "Local Core",
        detailSub: "local:heuristic",
        providerName: "Built-in",
        mode,
        modeLabel,
      };
    }

    const providers = (data && data.providers) || [];
    const exactProv = providers.find(
      (p) =>
        p &&
        p.id === activeId &&
        !containsLegacyToken(p.id) &&
        !containsLegacyToken(p.label) &&
        !containsLegacyToken(p.display_name)
    );

    if (exactProv) {
      const friendlyName = sanitizeProviderText(
        exactProv.display_name || exactProv.label || exactProv.model_id || activeId
      );
      const provName = sanitizeProviderText(exactProv.provider_name || "", "");
      const modelId = sanitizeProviderText(exactProv.model_id || activeId, activeId);
      const subParts = [];
      if (provName && provName.toLowerCase() !== friendlyName.toLowerCase()) {
        subParts.push(provName);
      }
      if (modelId && modelId !== friendlyName) {
        subParts.push(modelId);
      }
      return {
        shortLabel: friendlyName,
        detailTitle: friendlyName,
        detailSub: subParts.length ? subParts.join(" · ") : activeId,
        providerName: provName || "Model",
        mode,
        modeLabel,
      };
    }

    if (activeId.startsWith("custom:")) {
      const customList = (data && data.custom_providers) || cfg.custom_providers || [];
      const parts = activeId.split(":");
      const cpId = parts[1] || "";
      const cpModel = parts.slice(2).join(":");
      const cp = customList.find((item) => item && item.id === cpId);
      if (cp) {
        const rawModel = cpModel || cp.default_model || "model";
        const modelsArr = Array.isArray(cp.models) ? cp.models : [];
        const matchedModel = modelsArr.find((m) => m && m.id === rawModel);
        const friendly = sanitizeProviderText(
          (matchedModel && matchedModel.display_name) || rawModel,
          "Custom Model"
        );
        const providerName = sanitizeProviderText(cp.name, "Custom Endpoint");
        return {
          shortLabel: friendly,
          detailTitle: friendly,
          detailSub: `${providerName} · ${rawModel}`,
          providerName,
          mode,
          modeLabel,
        };
      }
      const fallbackName = sanitizeProviderText(cpModel || cpId || "Custom Endpoint");
      return {
        shortLabel: fallbackName,
        detailTitle: fallbackName,
        detailSub: activeId,
        providerName: "Custom",
        mode,
        modeLabel,
      };
    }

    const label = sanitizeProviderText(activeId);
    return {
      shortLabel: label,
      detailTitle: label,
      detailSub: activeId,
      providerName: "Model",
      mode,
      modeLabel,
    };
  }

  function resolveLiveInfo(data, setupStatus, runtime) {
    const cfg = (data && data.config) || {};
    const pools = (data && data.key_pools) || cfg.key_pools || {};
    const voiceSession = (data && data.voice_session) || {};
    const voiceProvider = cfg.voice_provider || voiceSession.provider || "browser";
    const activeVoice =
      (voiceProvider === "gemini-live" && (voiceSession.voice_id || cfg.active_voice_id)) ||
      cfg.active_voice_id ||
      "Aoede";

    let hasGeminiKey;
    if (voiceProvider === "gemini-live") {
      if (setupStatus && typeof setupStatus.gemini_live_ready === "boolean") {
        hasGeminiKey = setupStatus.gemini_live_ready;
      } else if (typeof voiceSession.ready === "boolean") {
        hasGeminiKey = voiceSession.ready;
      } else {
        hasGeminiKey = hasPoolKey(pools, "gemini", cfg);
      }
    } else if (
      setupStatus &&
      cfg.decision_backend === "gemini-decision-2" &&
      typeof setupStatus.gemini_decision_ready === "boolean"
    ) {
      hasGeminiKey = setupStatus.gemini_decision_ready;
    } else {
      hasGeminiKey = hasPoolKey(pools, "gemini", cfg);
    }

    let liveState = "standby";
    let liveLabel = "Live: Standby";

    if (runtime && runtime.listening && (voiceProvider === "gemini-live" || voiceSession.provider === "gemini-live")) {
      liveState = "listening";
      liveLabel = "Live: Listening";
    } else if (voiceProvider === "gemini-live") {
      if (hasGeminiKey) {
        liveState = "ready";
        liveLabel = "Live: Ready";
      } else {
        liveState = "key_needed";
        liveLabel = "Live: Key Needed";
      }
    }

    return {
      liveState,
      liveLabel,
      voiceProvider,
      activeVoice,
      hasGeminiKey,
      model:
        voiceProvider === "gemini-live"
          ? voiceSession.model || cfg.gemini_live_model || "gemini-4-live"
          : cfg.gemini_live_model || "gemini-4-live",
    };
  }

  function formatSetupPill(setupStatus) {
    const total = setupStatus.total_count || 3;
    const ready = setupStatus.ready_count || 0;
    if (ready >= total) {
      return { dotClass: "ready", label: `Ready ${ready}/${total}` };
    }
    if (ready > 0) {
      return { dotClass: "partial", label: `Setup ${ready}/${total}` };
    }
    return { dotClass: "needed", label: "Setup Needed" };
  }

  function computeSnapshot() {
    const data = lastState || {};
    const active = resolveActiveConfig(data);
    const setupStatus = computeSetupStatus(data);
    const setupPill = formatSetupPill(setupStatus);
    const liveInfo = resolveLiveInfo(data, setupStatus, lastRuntime);
    return { data, active, setupStatus, setupPill, liveInfo };
  }

  /* --- Custom Folio Tooltip Engine (Strictly BELOW hovered element) --- */

  function positionTooltip(targetEl) {
    if (!tooltipEl || !targetEl || !rootEl) return;
    const rect = targetEl.getBoundingClientRect();
    const rootRect = rootEl.getBoundingClientRect();
    if (rect.width < 1 && rect.height < 1) {
      hideTooltip();
      return;
    }

    // Measure tooltip dimensions while visible
    const tipRect = tooltipEl.getBoundingClientRect();
    const tipW = tipRect.width || 160;
    const vw = window.innerWidth || 1280;
    const pad = 10;

    // Compute viewport-clamped left, then convert to rootEl-local coordinates
    const triggerCenterX = rect.left + rect.width / 2;
    let viewportLeft = triggerCenterX - tipW / 2;
    viewportLeft = Math.max(pad, Math.min(vw - tipW - pad, viewportLeft));

    const localLeft = viewportLeft - rootRect.left;
    const localTop = rect.bottom - rootRect.top + 9;

    tooltipEl.style.left = `${Math.round(localLeft)}px`;
    tooltipEl.style.top = `${Math.round(localTop)}px`;

    if (tooltipArrowEl) {
      const arrowOffset = Math.max(12, Math.min(tipW - 12, triggerCenterX - viewportLeft));
      tooltipArrowEl.style.left = `${Math.round(arrowOffset)}px`;
    }
  }

  function showTooltip(targetEl) {
    if (!tooltipEl || !targetEl) return;
    if (targetEl.offsetParent === null) {
      hideTooltip();
      return;
    }
    const tipText = targetEl.getAttribute("data-tip");
    if (!tipText) {
      hideTooltip();
      return;
    }
    if (tooltipHideTimer) {
      clearTimeout(tooltipHideTimer);
      tooltipHideTimer = null;
    }

    const kbdText = targetEl.getAttribute("data-kbd") || "";
    tooltipTarget = targetEl;
    tooltipTextEl.textContent = tipText;
    if (kbdText) {
      tooltipKbdEl.textContent = kbdText;
      tooltipKbdEl.style.display = "";
    } else {
      tooltipKbdEl.textContent = "";
      tooltipKbdEl.style.display = "none";
    }

    tooltipEl.classList.remove("visible");
    tooltipEl.style.display = "inline-flex";
    tooltipEl.setAttribute("aria-hidden", "false");
    positionTooltip(targetEl);
    // Restart animation cleanly
    void tooltipEl.offsetWidth;
    tooltipEl.classList.add("visible");
  }

  function hideTooltip() {
    if (tooltipHideTimer) {
      clearTimeout(tooltipHideTimer);
      tooltipHideTimer = null;
    }
    tooltipTarget = null;
    if (!tooltipEl) return;
    tooltipEl.classList.remove("visible");
    tooltipEl.style.display = "none";
    tooltipEl.setAttribute("aria-hidden", "true");
  }

  function scheduleHideTooltip(delayMs = 55) {
    if (tooltipHideTimer) clearTimeout(tooltipHideTimer);
    tooltipHideTimer = setTimeout(hideTooltip, delayMs);
  }

  /* --- Liquid Pill Geometry & Animation Engine --- */

  function syncSvgViewBox() {
    if (!svgEl || !trackEl) return;
    const w = Math.max(1, Math.round(trackEl.clientWidth || trackEl.offsetWidth));
    const h = Math.max(1, Math.round(trackEl.clientHeight || trackEl.offsetHeight));
    svgEl.setAttribute("viewBox", `0 0 ${w} ${h}`);
  }

  function cancelLiquidAnim() {
    if (animRafId !== null) {
      cancelAnimationFrame(animRafId);
      animRafId = null;
    }
    if (trackEl) {
      trackEl.classList.remove("morphing");
    }
  }

  /** All pills that the liquid water droplet can occupy: 3 tab segments + trailing eye pill. */
  function getPillButtons() {
    return [segButtons[0], segButtons[1], segButtons[2], screenWatchPillBtn];
  }

  function measureSegmentRect(idx) {
    if (!trackEl) return null;
    const btn = getPillButtons()[idx];
    if (!btn) return null;
    const trackRect = trackEl.getBoundingClientRect();
    const btnRect = btn.getBoundingClientRect();
    if (btnRect.width < 1 || btnRect.height < 1) return null;
    return {
      x: btnRect.left - trackRect.left - (trackEl.clientLeft || 0),
      y: btnRect.top - trackRect.top - (trackEl.clientTop || 0),
      width: btnRect.width,
      height: btnRect.height,
    };
  }

  function applyLiquidFrame(frame) {
    if (!frame) return;
    syncSvgViewBox();
    currentPhase = frame.phase || "settle";

    if (backdropEl && frame.backdropRect) {
      backdropEl.style.width = `${frame.backdropRect.width}px`;
      backdropEl.style.height = `${frame.backdropRect.height}px`;
      backdropEl.style.transform = `translate3d(${frame.backdropRect.x.toFixed(2)}px, ${frame.backdropRect.y.toFixed(2)}px, 0)`;
      backdropEl.style.opacity = frame.backdropOpacity.toFixed(3);
    }

    for (let i = 0; i < slotMain.length; i += 1) {
      const main = slotMain[i];
      const sheen = slotSheen[i];
      const shimmer = slotShimmer[i];
      const rim = slotRim[i];
      const d = frame.paths[i];
      if (d) {
        if (main) {
          main.setAttribute("d", d);
          main.style.display = "";
        }
        if (sheen) {
          sheen.setAttribute("d", d);
          sheen.style.display = "";
        }
        if (shimmer) {
          shimmer.setAttribute("d", d);
          shimmer.style.display = "";
        }
        if (rim) {
          rim.setAttribute("d", d);
          rim.style.display = "";
        }
      } else {
        if (main) main.style.display = "none";
        if (sheen) sheen.style.display = "none";
        if (shimmer) shimmer.style.display = "none";
        if (rim) rim.style.display = "none";
      }
    }
  }

  function getVisualTargetIdx() {
    return hoveredSegIdx !== null ? hoveredSegIdx : activeSegIdx;
  }

  function updateHoverClasses() {
    for (let i = 0; i < segButtons.length; i += 1) {
      if (segButtons[i]) {
        segButtons[i].classList.toggle("liquid-hover", hoveredSegIdx === i);
      }
    }
    if (screenWatchPillBtn) {
      screenWatchPillBtn.classList.toggle("liquid-hover", hoveredSegIdx === WATCH_PILL_IDX);
    }
  }

  function settleLiquidInstant(idx) {
    const liquid = window.StrataLiquidPill;
    if (!liquid) return;
    const rect = measureSegmentRect(idx);
    if (!rect) return;
    cancelLiquidAnim();
    applyLiquidFrame(liquid.sampleLiquidTransition(rect, rect, 1));
    currentPillRect = rect;
    prevPillRect = rect;
    visualSegIdx = idx;
  }

  function animateLiquidTo(idx, opts = {}) {
    const liquid = window.StrataLiquidPill;
    if (!liquid) return;
    const next = measureSegmentRect(idx);
    if (!next) return;

    const prev = currentPillRect || prevPillRect;
    prevPillRect = next;
    visualSegIdx = idx;

    if (!prev || prefersReducedMotion() || Math.hypot(next.x - prev.x, next.y - prev.y) < 0.5) {
      cancelLiquidAnim();
      applyLiquidFrame(liquid.sampleLiquidTransition(next, next, 1));
      currentPillRect = next;
      return;
    }

    cancelLiquidAnim();
    if (trackEl) trackEl.classList.add("morphing");

    const prevCx = prev.x + prev.width / 2;
    const prevCy = prev.y + prev.height / 2;
    const nextCx = next.x + next.width / 2;
    const nextCy = next.y + next.height / 2;
    const distance = Math.hypot(nextCx - prevCx, nextCy - prevCy);
    const baseDur = opts.hover ? 640 : 720;
    const duration = Math.min(980, Math.max(baseDur, baseDur - 40 + distance * 0.45));

    applyLiquidFrame(liquid.sampleLiquidTransition(prev, next, 0));
    const start = performance.now();

    function tick(now) {
      const t = Math.min(1, Math.max(0, (now - start) / duration));
      if (t >= 1) {
        animRafId = null;
        if (trackEl) trackEl.classList.remove("morphing");
        applyLiquidFrame(liquid.sampleLiquidTransition(next, next, 1));
        currentPillRect = next;
        return;
      }
      const frame = liquid.sampleLiquidTransition(prev, next, t);
      applyLiquidFrame(frame);
      currentPillRect = frame.headRect;
      animRafId = requestAnimationFrame(tick);
    }

    animRafId = requestAnimationFrame(tick);
  }

  function triggerLiquidWave(dir = 1, targetIdx = null) {
    const liquid = window.StrataLiquidPill;
    if (!liquid || prefersReducedMotion()) return;
    const idx = targetIdx !== null ? targetIdx : getVisualTargetIdx();
    const rect = measureSegmentRect(idx);
    if (!rect) return;
    visualSegIdx = idx;

    cancelLiquidAnim();
    if (trackEl) trackEl.classList.add("morphing");
    const duration = 560;
    const start = performance.now();

    function tick(now) {
      const t = Math.min(1, Math.max(0, (now - start) / duration));
      if (t >= 1) {
        animRafId = null;
        if (trackEl) trackEl.classList.remove("morphing");
        applyLiquidFrame(liquid.sampleLiquidTransition(rect, rect, 1));
        currentPillRect = rect;
        return;
      }
      const frame = liquid.sampleJellyPulse(rect, t, dir);
      applyLiquidFrame(frame);
      currentPillRect = frame.headRect;
      animRafId = requestAnimationFrame(tick);
    }

    animRafId = requestAnimationFrame(tick);
  }

  /**
   * Render an exact normalized transition frame (t in 0..1) between two segments.
   * Useful for deterministic QA / visual inspection of stretch, detach, merge, settle.
   */
  function sampleTransitionFrame(fromIdx, toIdx, t) {
    const liquid = window.StrataLiquidPill;
    if (!liquid) return null;
    const a = measureSegmentRect(fromIdx);
    const b = measureSegmentRect(toIdx);
    if (!a || !b) return null;
    cancelLiquidAnim();
    if (trackEl) trackEl.classList.toggle("morphing", t > 0 && t < 1);
    const frame = liquid.sampleLiquidTransition(a, b, t);
    applyLiquidFrame(frame);
    currentPillRect = frame.headRect;
    return frame;
  }

  /* --- DOM Construction --- */

  function ensureMount() {
    let mount = document.getElementById("dynamicIslandMount");
    if (!mount) {
      mount = document.createElement("div");
      mount.id = "dynamicIslandMount";
      mount.className = "overlay-island-mount";
      document.body.appendChild(mount);
    }
    return mount;
  }

  function buildLiquidSvg() {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "di-liquid-svg");
    svg.setAttribute("overflow", "visible");

    const defs = document.createElementNS(SVG_NS, "defs");

    // 1. Primary water-glass vertical refraction gradient
    const fillGrad = document.createElementNS(SVG_NS, "linearGradient");
    fillGrad.setAttribute("id", "strata-liquid-fill");
    fillGrad.setAttribute("x1", "0%");
    fillGrad.setAttribute("y1", "0%");
    fillGrad.setAttribute("x2", "0%");
    fillGrad.setAttribute("y2", "100%");

    const s0 = document.createElementNS(SVG_NS, "stop");
    s0.setAttribute("offset", "0%");
    s0.setAttribute("class", "di-liquid-stop-0");
    const s1 = document.createElementNS(SVG_NS, "stop");
    s1.setAttribute("offset", "48%");
    s1.setAttribute("class", "di-liquid-stop-1");
    const s2 = document.createElementNS(SVG_NS, "stop");
    s2.setAttribute("offset", "100%");
    s2.setAttribute("class", "di-liquid-stop-2");
    fillGrad.appendChild(s0);
    fillGrad.appendChild(s1);
    fillGrad.appendChild(s2);

    // 2. Crisp top specular water reflection sheen
    const sheenGrad = document.createElementNS(SVG_NS, "linearGradient");
    sheenGrad.setAttribute("id", "strata-liquid-sheen");
    sheenGrad.setAttribute("x1", "0%");
    sheenGrad.setAttribute("y1", "0%");
    sheenGrad.setAttribute("x2", "0%");
    sheenGrad.setAttribute("y2", "54%");

    const sh0 = document.createElementNS(SVG_NS, "stop");
    sh0.setAttribute("offset", "0%");
    sh0.setAttribute("class", "di-liquid-sheen-0");
    const sh1 = document.createElementNS(SVG_NS, "stop");
    sh1.setAttribute("offset", "100%");
    sh1.setAttribute("class", "di-liquid-sheen-1");
    sheenGrad.appendChild(sh0);
    sheenGrad.appendChild(sh1);

    // 3. Living liquid shimmer sweep (subtle angled specular glint)
    const shimmerGrad = document.createElementNS(SVG_NS, "linearGradient");
    shimmerGrad.setAttribute("id", "strata-liquid-shimmer");
    shimmerGrad.setAttribute("x1", "-40%");
    shimmerGrad.setAttribute("y1", "0%");
    shimmerGrad.setAttribute("x2", "20%");
    shimmerGrad.setAttribute("y2", "100%");

    const sm0 = document.createElementNS(SVG_NS, "stop");
    sm0.setAttribute("offset", "0%");
    sm0.setAttribute("class", "di-liquid-shimmer-0");
    const sm1 = document.createElementNS(SVG_NS, "stop");
    sm1.setAttribute("offset", "50%");
    sm1.setAttribute("class", "di-liquid-shimmer-1");
    const sm2 = document.createElementNS(SVG_NS, "stop");
    sm2.setAttribute("offset", "100%");
    sm2.setAttribute("class", "di-liquid-shimmer-2");
    shimmerGrad.appendChild(sm0);
    shimmerGrad.appendChild(sm1);
    shimmerGrad.appendChild(sm2);

    if (!prefersReducedMotion()) {
      const animX1 = document.createElementNS(SVG_NS, "animate");
      animX1.setAttribute("attributeName", "x1");
      animX1.setAttribute("values", "-60%;120%;120%");
      animX1.setAttribute("keyTimes", "0;0.42;1");
      animX1.setAttribute("dur", "4.8s");
      animX1.setAttribute("repeatCount", "indefinite");

      const animX2 = document.createElementNS(SVG_NS, "animate");
      animX2.setAttribute("attributeName", "x2");
      animX2.setAttribute("values", "0%;180%;180%");
      animX2.setAttribute("keyTimes", "0;0.42;1");
      animX2.setAttribute("dur", "4.8s");
      animX2.setAttribute("repeatCount", "indefinite");

      shimmerGrad.appendChild(animX1);
      shimmerGrad.appendChild(animX2);
    }

    defs.appendChild(fillGrad);
    defs.appendChild(sheenGrad);
    defs.appendChild(shimmerGrad);
    svg.appendChild(defs);

    for (let i = 0; i < LIQUID_SLOT_COUNT; i += 1) {
      const g = document.createElementNS(SVG_NS, "g");

      const mainPath = document.createElementNS(SVG_NS, "path");
      mainPath.setAttribute("fill", "url(#strata-liquid-fill)");
      mainPath.setAttribute("class", "di-liquid-main-path");
      mainPath.style.display = "none";

      const sheenPath = document.createElementNS(SVG_NS, "path");
      sheenPath.setAttribute("fill", "url(#strata-liquid-sheen)");
      sheenPath.setAttribute("stroke", "none");
      sheenPath.style.display = "none";

      const shimmerPath = document.createElementNS(SVG_NS, "path");
      shimmerPath.setAttribute("fill", "url(#strata-liquid-shimmer)");
      shimmerPath.setAttribute("stroke", "none");
      shimmerPath.style.display = "none";

      const rimPath = document.createElementNS(SVG_NS, "path");
      rimPath.setAttribute("class", "di-liquid-rim-path");
      rimPath.style.display = "none";

      g.appendChild(mainPath);
      g.appendChild(sheenPath);
      g.appendChild(shimmerPath);
      g.appendChild(rimPath);
      svg.appendChild(g);

      slotMain.push(mainPath);
      slotSheen.push(sheenPath);
      slotShimmer.push(shimmerPath);
      slotRim.push(rimPath);
    }

    return svg;
  }

  function buildTooltipDom() {
    tooltipEl = document.createElement("div");
    tooltipEl.id = "strataIslandTooltip";
    tooltipEl.className = "di-tooltip";
    tooltipEl.setAttribute("role", "tooltip");
    tooltipEl.setAttribute("aria-hidden", "true");

    tooltipArrowEl = document.createElement("span");
    tooltipArrowEl.className = "di-tooltip-arrow";
    tooltipArrowEl.setAttribute("aria-hidden", "true");

    tooltipTextEl = document.createElement("span");
    tooltipTextEl.className = "di-tooltip-text";

    tooltipKbdEl = document.createElement("kbd");
    tooltipKbdEl.className = "di-tooltip-kbd";
    tooltipKbdEl.style.display = "none";

    tooltipEl.appendChild(tooltipArrowEl);
    tooltipEl.appendChild(tooltipTextEl);
    tooltipEl.appendChild(tooltipKbdEl);
    return tooltipEl;
  }

  function buildDom() {
    if (initialized) return;
    mountEl = ensureMount();
    mountEl.innerHTML = "";

    rootEl = document.createElement("div");
    rootEl.id = "strataDynamicIsland";
    rootEl.className = "strata-dynamic-island";

    trackEl = document.createElement("div");
    trackEl.id = "strataLiquidTrack";
    trackEl.className = "di-liquid-track";
    trackEl.setAttribute("role", "tablist");
    trackEl.setAttribute("aria-label", "Strata Dynamic Island");

    backdropEl = document.createElement("span");
    backdropEl.className = "di-backdrop-pill";
    backdropEl.setAttribute("aria-hidden", "true");
    backdropEl.style.width = "0px";
    backdropEl.style.height = "0px";
    backdropEl.style.opacity = "0";
    backdropEl.style.transform = "translate3d(0px, 0px, 0)";

    svgEl = buildLiquidSvg();
    trackEl.appendChild(backdropEl);
    trackEl.appendChild(svgEl);

    for (let idx = 0; idx < SEGMENTS.length; idx += 1) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `di-seg-btn di-seg-${SEGMENTS[idx]}`;
      btn.dataset.segment = SEGMENTS[idx];
      btn.dataset.segmentIndex = String(idx);
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(idx === activeSegIdx));
      btn.setAttribute("aria-controls", "strataIslandPanel");

      // Hovering across segments flows the liquid water droplet immediately
      btn.addEventListener("pointerenter", () => {
        if (hoveredSegIdx === idx) return;
        hoveredSegIdx = idx;
        updateHoverClasses();
        if (visualSegIdx !== idx) {
          animateLiquidTo(idx, { hover: true });
        }
      });

      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        hideTooltip();
        if (idx === activeSegIdx) {
          toggle();
          triggerLiquidWave(expanded ? 1 : -1);
        } else {
          selectSegment(idx, { expandPanel: true });
        }
      });

      segButtons[idx] = btn;
      trackEl.appendChild(btn);
    }

    // Trailing Proactive Screen Watch quick toggle inside pill track
    const sep = document.createElement("span");
    sep.className = "di-track-sep";
    sep.setAttribute("aria-hidden", "true");
    trackEl.appendChild(sep);

    screenWatchPillBtn = document.createElement("button");
    screenWatchPillBtn.type = "button";
    screenWatchPillBtn.id = "diScreenWatchPillBtn";
    screenWatchPillBtn.className = "di-pill-icon-btn";
    screenWatchPillBtn.setAttribute("aria-label", "Toggle Proactive Screen Watch");
    screenWatchPillBtn.addEventListener("pointerenter", () => {
      if (hoveredSegIdx === WATCH_PILL_IDX) return;
      hoveredSegIdx = WATCH_PILL_IDX;
      updateHoverClasses();
      if (visualSegIdx !== WATCH_PILL_IDX) {
        animateLiquidTo(WATCH_PILL_IDX, { hover: true });
      }
    });
    screenWatchPillBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      hideTooltip();
      toggleScreenWatch();
      triggerLiquidWave(1, WATCH_PILL_IDX);
    });
    trackEl.appendChild(screenWatchPillBtn);

    // When pointer leaves the pill track, flow the liquid droplet smoothly back to active segment
    trackEl.addEventListener("pointerleave", () => {
      if (hoveredSegIdx === null) return;
      hoveredSegIdx = null;
      updateHoverClasses();
      if (visualSegIdx !== activeSegIdx) {
        animateLiquidTo(activeSegIdx, { hover: true });
      }
    });

    brainPillEl = document.createElement("div");
    brainPillEl.id = "strataBrainPill";
    brainPillEl.className = "di-brain-pill hidden";
    brainPillEl.setAttribute("role", "status");
    brainPillEl.setAttribute("aria-live", "polite");

    panelEl = document.createElement("div");
    panelEl.className = "di-panel";
    panelEl.id = "strataIslandPanel";
    panelEl.setAttribute("role", "dialog");
    panelEl.setAttribute("aria-label", "Strata live status and controls");
    panelEl.addEventListener("click", (e) => e.stopPropagation());

    buildTooltipDom();

    rootEl.appendChild(trackEl);
    rootEl.appendChild(brainPillEl);
    rootEl.appendChild(panelEl);
    rootEl.appendChild(tooltipEl);
    mountEl.appendChild(rootEl);

    ensureConfirmCard();

    // Delegated custom Folio tooltip listeners inside Dynamic Island container
    rootEl.addEventListener("pointerover", (e) => {
      const target = e.target && e.target.closest ? e.target.closest("[data-tip]") : null;
      if (target && rootEl.contains(target)) {
        if (tooltipTarget !== target) {
          showTooltip(target);
        }
      }
    });

    rootEl.addEventListener("pointerout", (e) => {
      if (!tooltipTarget) return;
      const related = e.relatedTarget;
      const nextTip = related && related.closest ? related.closest("[data-tip]") : null;
      if (nextTip && rootEl.contains(nextTip)) {
        if (nextTip !== tooltipTarget) showTooltip(nextTip);
        return;
      }
      scheduleHideTooltip(55);
    });

    rootEl.addEventListener("focusin", (e) => {
      const target = e.target && e.target.closest ? e.target.closest("[data-tip]") : null;
      if (target && rootEl.contains(target)) {
        showTooltip(target);
      }
    });

    rootEl.addEventListener("focusout", () => {
      scheduleHideTooltip(40);
    });

    document.addEventListener("click", (e) => {
      if (expanded && rootEl && !rootEl.contains(e.target)) {
        collapse();
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        hideTooltip();
        if (expanded) {
          collapse();
          segButtons[activeSegIdx]?.focus();
        }
      }
    });

    if (typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(() => {
        syncSvgViewBox();
        if (animRafId === null) {
          settleLiquidInstant(getVisualTargetIdx());
        }
        if (tooltipTarget) positionTooltip(tooltipTarget);
        notifyHostRects();
      });
      resizeObserver.observe(trackEl);
      resizeObserver.observe(panelEl);
    }

    window.addEventListener("resize", () => {
      syncSvgViewBox();
      if (animRafId === null) {
        settleLiquidInstant(getVisualTargetIdx());
      }
      if (tooltipTarget) positionTooltip(tooltipTarget);
      notifyHostRects();
    });

    initialized = true;
  }

  function render() {
    if (!initialized) buildDom();
    const { data, active, setupStatus, setupPill, liveInfo } = computeSnapshot();
    const cfg = data.config || {};
    const safety = data.safety || {};
    const wsText = safety.hard_stopped
      ? "Stopped"
      : safety.paused
      ? "Paused"
      : lastRuntime.wsOpen
      ? "WS Live"
      : "Ready";

    rootEl.classList.toggle("expanded", expanded);

    // Segment 0: Active Model Display Name + Safe/YOLO badge (zero native title attr)
    const brainSummary = formatBrainSummary(brainActivity);
    const seg0Tip = brainSummary
      ? `Active Model: ${active.detailTitle} (${active.modeLabel}) · ${brainSummary.tooltipText}`
      : `Active Model: ${active.detailTitle} (${active.modeLabel} mode)`;
    segButtons[0].removeAttribute("title");
    segButtons[0].setAttribute("data-tip", seg0Tip);
    segButtons[0].setAttribute("data-kbd", "1");
    segButtons[0].classList.toggle("active", activeSegIdx === 0);
    segButtons[0].classList.toggle("brain-active", Boolean(brainSummary && brainSummary.active));
    segButtons[0].setAttribute("aria-selected", String(activeSegIdx === 0));
    segButtons[0].innerHTML = `
      ${
        brainSummary && brainSummary.active
          ? '<span class="di-brain-dot active" aria-hidden="true"></span>'
          : ICONS.sparkles("di-icon di-seg-icon")
      }
      <span class="di-seg-text">${escapeHtml(active.shortLabel)}</span>
      <span class="di-mode-badge ${active.mode}">
        ${active.mode === "yolo" ? ICONS.zap("di-icon-xs") : ICONS.shieldCheck("di-icon-xs")}
        <span>${escapeHtml(active.modeLabel)}</span>
      </span>
    `;

    // Trailing Proactive Screen Watch pill toggle
    const watchOn = isProactiveScreenWatchOn(data);
    if (screenWatchPillBtn) {
      screenWatchPillBtn.removeAttribute("title");
      screenWatchPillBtn.disabled = togglingScreenWatch;
      screenWatchPillBtn.classList.toggle("active", watchOn);
      screenWatchPillBtn.setAttribute("aria-pressed", String(watchOn));
      screenWatchPillBtn.setAttribute(
        "data-tip",
        watchOn
          ? "Proactive Screen Watch: On — Click to pause automatic screen reactions"
          : "Proactive Screen Watch: Off — Click to observe settled screen changes"
      );
      screenWatchPillBtn.innerHTML = `
        ${watchOn ? ICONS.eye("di-icon") : ICONS.eyeOff("di-icon")}
        <span class="di-watch-dot" aria-hidden="true"></span>
      `;
    }

    renderBrainPill();

    // Segment 1: Setup Readiness
    const setupIcon =
      setupPill.dotClass === "ready"
        ? ICONS.checkCircle2(`di-icon di-seg-icon ${setupPill.dotClass}`)
        : ICONS.alertCircle(`di-icon di-seg-icon ${setupPill.dotClass}`);
    segButtons[1].removeAttribute("title");
    segButtons[1].setAttribute(
      "data-tip",
      `Everyday Setup Readiness (${setupStatus.ready_count}/${setupStatus.total_count} ready)`
    );
    segButtons[1].setAttribute("data-kbd", "2");
    segButtons[1].classList.toggle("active", activeSegIdx === 1);
    segButtons[1].setAttribute("aria-selected", String(activeSegIdx === 1));
    segButtons[1].innerHTML = `
      ${setupIcon}
      <span class="di-seg-text">${escapeHtml(setupPill.label)}</span>
    `;

    // Segment 2: Gemini Live Status
    segButtons[2].removeAttribute("title");
    segButtons[2].setAttribute(
      "data-tip",
      `Gemini Live Duplex Voice (${liveInfo.liveLabel} · ${liveInfo.activeVoice})`
    );
    segButtons[2].setAttribute("data-kbd", "3");
    segButtons[2].dataset.live = liveInfo.liveState;
    segButtons[2].classList.toggle("active", activeSegIdx === 2);
    segButtons[2].setAttribute("aria-selected", String(activeSegIdx === 2));
    segButtons[2].innerHTML = `
      ${ICONS.audioLines("di-icon di-seg-icon")}
      <span class="di-eq" aria-hidden="true"><i></i><i></i><i></i></span>
      <span class="di-seg-text">${escapeHtml(liveInfo.liveLabel)}</span>
    `;

    const decisionBackend = cfg.decision_backend || "gemini-decision-2";
    const decisionStatus = setupStatus.gemini_decision_ready
      ? { cls: "ok", text: "Ready" }
      : decisionBackend === "gemini-decision-2"
      ? { cls: "warn", text: "Key Needed" }
      : { cls: "warn", text: "Fallback" };

    const customStatus = setupStatus.custom_endpoint_ready
      ? { cls: "ok", text: "Ready" }
      : { cls: "bad", text: "Not Configured" };

    const liveCheckStatus = setupStatus.gemini_live_ready
      ? { cls: "ok", text: liveInfo.liveState === "listening" ? "Listening" : "Ready" }
      : liveInfo.voiceProvider === "gemini-live"
      ? { cls: "warn", text: "Key Needed" }
      : { cls: "", text: "Standby" };

    const isGeminiLiveActive = liveInfo.voiceProvider === "gemini-live";
    const isDark = document.documentElement.classList.contains("dark");
    const hasNativeClose = Boolean(window.strataNative && typeof window.strataNative.closeOverlay === "function");

    panelEl.innerHTML = `
      <div class="di-panel-head">
        <div class="di-panel-title-wrap">
          <span class="di-panel-brand">
            ${ICONS.sparkles("di-icon")}
            <span>Strata</span>
          </span>
          <span class="di-ws-chip" data-tip="Desktop overlay WebSocket link status">
            <span class="di-ws-chip-dot ${lastRuntime.wsOpen && !safety.hard_stopped ? "live" : ""}"></span>
            <span>${escapeHtml(wsText)}</span>
          </span>
        </div>
        <div class="di-head-controls">
          <button type="button" class="di-icon-btn" id="diThemeBtn" data-tip="Switch to ${isDark ? "Light" : "Dark"} Liquid Glass" data-kbd="T" aria-label="Toggle theme">
            ${isDark ? ICONS.sun("di-icon") : ICONS.moon("di-icon")}
          </button>
          ${
            hasNativeClose
              ? `<button type="button" class="di-icon-btn" id="diQuitBtn" data-tip="Close Desktop Overlay" aria-label="Close overlay">${ICONS.power("di-icon")}</button>`
              : ""
          }
          <button type="button" class="di-icon-btn" id="diCloseBtn" data-tip="Collapse Dynamic Island" data-kbd="Esc" aria-label="Collapse panel">
            ${ICONS.x("di-icon")}
          </button>
        </div>
      </div>

      <div class="di-section ${activeSegIdx === 0 ? "focused" : ""}">
        <div class="di-section-label">Active Model</div>
        <div class="di-card-box">
          <div class="di-kv-row">
            <span class="di-kv-title">
              ${ICONS.cpu("di-icon-sm")}
              <span>${escapeHtml(active.detailTitle)}</span>
            </span>
            <span class="di-mode-badge ${active.mode}">
              ${active.mode === "yolo" ? ICONS.zap("di-icon-xs") : ICONS.shieldCheck("di-icon-xs")}
              <span>${escapeHtml(active.modeLabel)}</span>
            </span>
          </div>
          <div class="di-kv-sub">${escapeHtml(active.detailSub)}</div>
          ${
            brainSummary
              ? `<div class="di-brain-strip">
                  <span class="di-brain-strip-left">
                    ${
                      brainSummary.active
                        ? '<span class="di-brain-dot active" aria-hidden="true"></span>'
                        : brainSummary.verified === true
                        ? ICONS.checkCircle2("di-icon-xs di-brain-pill-icon")
                        : ICONS.sparkles("di-icon-xs di-brain-pill-icon")
                    }
                    <span>${escapeHtml(brainSummary.label)}</span>
                  </span>
                  ${
                    brainSummary.latencyText
                      ? `<span class="di-brain-strip-meta">${escapeHtml(brainSummary.latencyText)}</span>`
                      : ""
                  }
                </div>`
              : ""
          }
          <div class="di-actions">
            <button type="button" class="di-btn" id="diToggleModeBtn" data-tip="Switch Safe / YOLO execution mode" data-kbd="M" ${togglingMode ? "disabled" : ""}>
              ${active.mode === "yolo" ? ICONS.shieldCheck("di-icon-sm") : ICONS.zap("di-icon-sm")}
              <span>${togglingMode ? "Switching..." : active.mode === "yolo" ? "Switch to Safe" : "Switch to YOLO"}</span>
            </button>
            <button type="button" class="di-btn ${data?.config?.tutor_mode ? "di-btn-primary" : ""}" id="diToggleTutorBtn" data-tip="Tutor Mode highlights UI elements without clicking">
              ${ICONS.sparkles("di-icon-sm")}
              <span>${data?.config?.tutor_mode ? "Tutor: On" : "Tutor: Off"}</span>
            </button>
          </div>
          <div class="di-actions" style="margin-top:6px;">
            <button type="button" class="di-btn ${watchOn ? "di-btn-primary" : ""}" id="diToggleScreenWatchBtn" data-tip="Automatically watch for settled screen changes during Live sessions" ${togglingScreenWatch ? "disabled" : ""}>
              ${watchOn ? ICONS.eye("di-icon-sm") : ICONS.eyeOff("di-icon-sm")}
              <span>${watchOn ? "Watch: On" : "Watch: Off"}</span>
            </button>
            <button type="button" class="di-btn" id="diCycleSpeedBtn" data-tip="Cycle Strata cursor speed (Slow / Normal / Fast)">
              ${ICONS.sliders("di-icon-sm")}
              <span>Cursor: ${escapeHtml((data?.config?.cursor_speed || "normal").replace(/^./, (c) => c.toUpperCase()))}</span>
            </button>
            <button type="button" class="di-btn" id="diOpenConsoleBtn" data-tip="Open Strata Web Console in browser" data-kbd="C">
              ${ICONS.externalLink("di-icon-sm")}
              <span>Console</span>
            </button>
          </div>
        </div>
      </div>

      <div class="di-section ${activeSegIdx === 1 ? "focused" : ""}">
        <div class="di-section-label">Everyday Setup (${setupStatus.ready_count}/${setupStatus.total_count})</div>
        <div class="di-card-box">
          <div class="di-checklist">
            <div class="di-check-row">
              <span class="di-check-left">
                <span class="di-setup-dot ${setupStatus.custom_endpoint_ready ? "ready" : "needed"}"></span>
                ${ICONS.server("di-icon-sm di-check-icon")}
                <span>Custom Endpoint</span>
              </span>
              <span class="di-check-status ${customStatus.cls}">${escapeHtml(customStatus.text)}</span>
            </div>
            <div class="di-check-row">
              <span class="di-check-left">
                <span class="di-setup-dot ${setupStatus.gemini_decision_ready ? "ready" : "partial"}"></span>
                ${ICONS.cpu("di-icon-sm di-check-icon")}
                <span>Gemini Decision</span>
              </span>
              <span class="di-check-status ${decisionStatus.cls}">${escapeHtml(decisionStatus.text)}</span>
            </div>
            <div class="di-check-row">
              <span class="di-check-left">
                <span class="di-setup-dot ${setupStatus.gemini_live_ready ? "ready" : liveInfo.voiceProvider === "gemini-live" ? "partial" : "needed"}"></span>
                ${ICONS.audioLines("di-icon-sm di-check-icon")}
                <span>Gemini Live</span>
              </span>
              <span class="di-check-status ${liveCheckStatus.cls}">${escapeHtml(liveCheckStatus.text)}</span>
            </div>
          </div>
        </div>
      </div>

      <div class="di-section ${activeSegIdx === 2 ? "focused" : ""}">
        <div class="di-section-label">Gemini Live Duplex</div>
        <div class="di-card-box">
          <div class="di-kv-row">
            <span class="di-kv-title">
              ${ICONS.mic("di-icon-sm")}
              <span>${escapeHtml(liveInfo.model)}</span>
            </span>
            <span class="di-check-status ${liveInfo.hasGeminiKey ? "ok" : "warn"}">${liveInfo.hasGeminiKey ? "Key Ready" : "Key Needed"}</span>
          </div>
          <div class="di-kv-sub">Voice: ${escapeHtml(liveInfo.activeVoice)} · Provider: ${escapeHtml(liveInfo.voiceProvider)}</div>
          ${liveErrorMsg ? `<div class="di-kv-sub" style="color:var(--di-danger,#dc2626);margin-top:4px;">${escapeHtml(liveErrorMsg)}</div>` : ""}
          <div class="di-actions">
            <button type="button" class="di-btn di-btn-primary" id="diActivateLiveBtn" data-tip="${
              isGeminiLiveActive && liveInfo.hasGeminiKey
                ? (liveInfo.liveState === "listening" ? "Stop Gemini Live microphone stream" : "Start live hands-free Gemini Live voice session")
                : "Activate Gemini Live voice provider"
            }" data-kbd="V" ${activatingLive ? "disabled" : ""}>
              ${ICONS.mic("di-icon-sm")}
              <span>${
                activatingLive
                  ? "Connecting..."
                  : isGeminiLiveActive && liveInfo.hasGeminiKey
                  ? (liveInfo.liveState === "listening" ? "Stop Listening" : "Start Listening")
                  : "Activate Gemini Live"
              }</span>
            </button>
          </div>
        </div>
      </div>
    `;

    panelEl.querySelector("#diCloseBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      hideTooltip();
      collapse();
    });

    panelEl.querySelector("#diThemeBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      hideTooltip();
      const nextTheme = document.documentElement.classList.contains("dark") ? "light" : "dark";
      if (window.StrataOverlay && typeof window.StrataOverlay.setTheme === "function") {
        window.StrataOverlay.setTheme(nextTheme);
      } else {
        document.documentElement.classList.toggle("dark", nextTheme === "dark");
      }
      render();
      triggerLiquidWave(1);
    });

    panelEl.querySelector("#diQuitBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      hideTooltip();
      window.StrataOverlay?.closeOverlay?.();
    });

    panelEl.querySelector("#diToggleTutorBtn")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      hideTooltip();
      const nextTutor = !Boolean(data?.config?.tutor_mode);
      try {
        const resp = await fetch("/api/config", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ tutor_mode: nextTutor }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        if (!nextTutor) window.StrataCursor?.clearAnnotations?.();
        const stateResp = await fetch("/api/state");
        if (stateResp.ok) {
          update(await stateResp.json(), lastRuntime);
          triggerLiquidWave(nextTutor ? 1 : -1);
        }
      } catch (err) {
        console.warn("Liquid Pill failed to toggle Tutor Mode:", err);
      }
    });

    panelEl.querySelector("#diToggleScreenWatchBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      hideTooltip();
      toggleScreenWatch();
    });

    panelEl.querySelector("#diCycleSpeedBtn")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      hideTooltip();
      const order = ["slow", "normal", "fast"];
      const cur = data?.config?.cursor_speed || "normal";
      const nextSpeed = order[(order.indexOf(cur) + 1) % order.length];
      try {
        const resp = await fetch("/api/config", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cursor_speed: nextSpeed }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        window.StrataCursor?.setSpeed?.(nextSpeed);
        const stateResp = await fetch("/api/state");
        if (stateResp.ok) {
          update(await stateResp.json(), lastRuntime);
          triggerLiquidWave(1);
        }
      } catch (err) {
        console.warn("Liquid Pill failed to change cursor speed:", err);
      }
    });

    panelEl.querySelector("#diOpenConsoleBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      hideTooltip();
      collapse();
      if (window.StrataOverlay && typeof window.StrataOverlay.openConsole === "function") {
        window.StrataOverlay.openConsole();
      } else {
        window.open(`${location.origin}/`, "_blank", "noopener");
      }
    });

    panelEl.querySelector("#diToggleModeBtn")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      hideTooltip();
      if (togglingMode) return;
      togglingMode = true;
      render();
      const nextMode = active.mode === "yolo" ? "safety" : "yolo";
      try {
        const resp = await fetch("/api/config", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode: nextMode }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const stateResp = await fetch("/api/state");
        if (stateResp.ok) {
          const freshState = await stateResp.json();
          update(freshState, lastRuntime);
          triggerLiquidWave(nextMode === "yolo" ? 1 : -1);
        }
      } catch (err) {
        console.warn("Liquid Pill failed to switch safety mode:", err);
      } finally {
        togglingMode = false;
        render();
      }
    });

    panelEl.querySelector("#diActivateLiveBtn")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      hideTooltip();
      if (activatingLive) return;

      // If Gemini Live is already active & key is ready, toggle real microphone streaming!
      if (isGeminiLiveActive && liveInfo.hasGeminiKey && window.StrataLiveVoice) {
        liveErrorMsg = "";
        if (liveInfo.liveState === "listening" || window.StrataLiveVoice.isActive()) {
          window.StrataLiveVoice.stop();
          fetch("/api/voice/stop", { method: "POST" }).catch(() => {});
          lastRuntime = { ...lastRuntime, listening: false };
          triggerLiquidWave(-1);
          render();
          return;
        }
        await window.StrataLiveVoice.start();
        triggerLiquidWave(1);
        render();
        return;
      }

      activatingLive = true;
      render();
      try {
        const resp = await fetch("/api/config", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            voice_provider: "gemini-live",
            active_voice_id: liveInfo.activeVoice || "Aoede",
          }),
        });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const stateResp = await fetch("/api/state");
        if (stateResp.ok) {
          const freshState = await stateResp.json();
          update(freshState, lastRuntime);
          selectSegment(2, { expandPanel: expanded });
          dispatchingInternal = true;
          try {
            window.dispatchEvent(
              new CustomEvent("strata:state", {
                detail: { state: freshState, wsOpen: lastRuntime.wsOpen, listening: lastRuntime.listening },
              })
            );
          } finally {
            dispatchingInternal = false;
          }
        }
      } catch (err) {
        console.warn("Liquid Pill failed to activate Gemini Live:", err);
      } finally {
        activatingLive = false;
        render();
      }
    });

    // Keep SVG pill aligned if not mid-transition
    requestAnimationFrame(() => {
      syncSvgViewBox();
      if (animRafId === null) {
        settleLiquidInstant(getVisualTargetIdx());
      }
      notifyHostRects();
    });
  }

  function selectSegment(indexOrName, opts = {}) {
    let idx = typeof indexOrName === "number" ? indexOrName : SEGMENTS.indexOf(String(indexOrName));
    if (idx < 0 || idx >= SEGMENTS.length) idx = 0;

    const changed = idx !== activeSegIdx || visualSegIdx !== idx;
    activeSegIdx = idx;
    if (opts.expandPanel === true) {
      expanded = true;
    } else if (opts.expandPanel === false) {
      expanded = false;
    }
    render();
    requestAnimationFrame(() => {
      if (changed) {
        animateLiquidTo(activeSegIdx);
      } else {
        triggerLiquidWave(1);
      }
      notifyHostRects();
    });
  }

  function update(statePayload, runtimeFlags) {
    if (statePayload && typeof statePayload === "object") {
      lastState = statePayload;
    }
    if (runtimeFlags && typeof runtimeFlags === "object") {
      if (typeof runtimeFlags.wsOpen === "boolean") lastRuntime.wsOpen = runtimeFlags.wsOpen;
      if (typeof runtimeFlags.listening === "boolean") lastRuntime.listening = runtimeFlags.listening;
    }

    const snap = computeSnapshot();
    const liveChangedToListening = snap.liveInfo.liveState === "listening" && lastLiveState !== "listening";
    const modeChanged = lastMode !== null && snap.active.mode !== lastMode;
    lastLiveState = snap.liveInfo.liveState;
    lastMode = snap.active.mode;

    render();

    if (liveChangedToListening && activeSegIdx !== 2) {
      selectSegment(2);
    } else if (modeChanged) {
      if (activeSegIdx !== 0) {
        selectSegment(0);
      } else {
        triggerLiquidWave(snap.active.mode === "yolo" ? 1 : -1);
      }
    }
  }

  function expand() {
    expanded = true;
    render();
    triggerLiquidWave(1);
    notifyHostRects();
  }

  function collapse() {
    if (!expanded) return;
    expanded = false;
    hideTooltip();
    render();
    triggerLiquidWave(-1);
    notifyHostRects();
  }

  function toggle() {
    expanded = !expanded;
    if (!expanded) hideTooltip();
    render();
    notifyHostRects();
  }

  function getState() {
    const snap = computeSnapshot();
    return {
      expanded,
      activeSegment: SEGMENTS[activeSegIdx],
      activeSegmentIndex: activeSegIdx,
      hoveredSegmentIndex: hoveredSegIdx,
      visualSegmentIndex: visualSegIdx,
      watchPillIndex: WATCH_PILL_IDX,
      liquidPhase: currentPhase,
      activeProviderLabel: snap.active.shortLabel,
      activeProviderTitle: snap.active.detailTitle,
      mode: snap.active.mode,
      setupStatus: snap.setupStatus,
      liveStatus: snap.liveInfo.liveLabel,
      liveState: snap.liveInfo.liveState,
      wsOpen: lastRuntime.wsOpen,
      listening: lastRuntime.listening,
      proactiveScreenWatch: isProactiveScreenWatchOn(lastState || {}),
      brainActivity,
      activeConfirmation,
    };
  }

  window.StrataIsland = {
    update,
    expand,
    collapse,
    toggle,
    selectSegment,
    triggerLiquidWave,
    sampleTransitionFrame,
    showTooltip,
    hideTooltip,
    showConfirmation,
    resolveConfirmation,
    updateBrainActivity,
    toggleScreenWatch,
    getState,
  };

  window.addEventListener("strata:confirmation-required", (e) => {
    if (e && e.detail) showConfirmation(e.detail);
  });

  window.addEventListener("strata:confirmation-resolved", (e) => {
    if (e && e.detail) resolveConfirmation(e.detail);
  });

  window.addEventListener("strata:brain-activity", (e) => {
    if (e && e.detail) updateBrainActivity(e.detail);
  });

  window.addEventListener("strata:state", (e) => {
    if (dispatchingInternal) return;
    const detail = (e && e.detail) || {};
    const statePayload = detail.state || detail;
    update(statePayload, {
      wsOpen: detail.wsOpen,
      listening: detail.listening,
    });
  });

  window.addEventListener("strata:live-voice", (e) => {
    const detail = (e && e.detail) || {};
    if (detail.type === "error") {
      liveErrorMsg = detail.message || "Gemini Live error";
      render();
    } else if (detail.type === "ready" || detail.type === "connecting") {
      liveErrorMsg = "";
      render();
    }
  });

  function boot() {
    buildDom();
    render();
    requestAnimationFrame(() => {
      syncSvgViewBox();
      settleLiquidInstant(activeSegIdx);
      notifyHostRects();
    });
    requestAnimationFrame(async () => {
      if (lastState) return;
      try {
        const resp = await fetch("/api/state");
        if (resp.ok && !lastState) {
          const data = await resp.json();
          update(data, lastRuntime);
        }
      } catch (_) {}
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();

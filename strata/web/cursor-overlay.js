/* Strata Live Visual Cursor Overlay (#strataLiveCursorOverlay)
 * Visual parity & spring/Bezier physics modeled on Folio's OnboardingDemoStage.tsx.
 * Strictly visual: never invokes DOM .click() on target elements.
 */

(function () {
  "use strict";

  const CURSOR_SPRING = 210;
  const CURSOR_DAMPING = 2 * Math.sqrt(CURSOR_SPRING) * 0.84;

  let overlayEl = null;
  let cursorEl = null;
  let innerEl = null;
  let rippleLayerEl = null;
  let captionEl = null;
  let dragTetherSvg = null;
  let dragTetherGlowPath = null;
  let dragTetherPath = null;
  let dragAnchorDot = null;
  let initialized = false;

  const goal = { x: 0, y: 0 };
  const shown = { x: 0, y: 0, vx: 0, vy: 0 };

  let activeMove = null;
  let pendingClick = null;
  let pendingDragAction = null;
  let clickReleaseTimer = null;
  let dropReleaseTimer = null;
  let dragSafetyTimer = null;
  let dragFadeTimer = null;
  let autoHideTimer = null;
  let rafId = 0;
  let clock = 0;
  let lastFrameTs = 0;

  let dragAnchor = null;
  let lastReportedMonitorKey = null;

  const cursorState = {
    visible: false,
    clicking: false,
    dragging: false,
    caption: "",
    clickCount: 0,
    lastAction: null,
  };

  function prefersReducedMotion() {
    return (
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  }

  function isFiniteCoord(v) {
    if (v === null || v === undefined) return false;
    if (typeof v === "boolean" || Array.isArray(v)) return false;
    if (typeof v === "string" && v.trim() === "") return false;
    if (typeof v !== "number" && typeof v !== "string") return false;
    return Number.isFinite(Number(v));
  }

  function getViewportSize() {
    return {
      w: Math.max(24, window.innerWidth || document.documentElement.clientWidth || 1280),
      h: Math.max(24, window.innerHeight || document.documentElement.clientHeight || 720),
    };
  }

  function clampToViewport(x, y) {
    const { w, h } = getViewportSize();
    return {
      x: Math.min(Math.max(12, x), w - 12),
      y: Math.min(Math.max(12, y), h - 12),
    };
  }

  function ensureDom() {
    if (initialized) return;
    const mount = document.getElementById("liveCursorMount") || document.body;

    overlayEl = document.createElement("div");
    overlayEl.id = "strataLiveCursorOverlay";
    overlayEl.setAttribute("aria-hidden", "true");

    cursorEl = document.createElement("div");
    cursorEl.id = "strataLiveCursor";

    innerEl = document.createElement("div");
    innerEl.id = "strataCursorInner";

    rippleLayerEl = document.createElement("div");
    rippleLayerEl.id = "strataCursorRippleLayer";

    const svgNS = "http://www.w3.org/2000/svg";
    dragTetherSvg = document.createElementNS(svgNS, "svg");
    dragTetherSvg.id = "strataDragTetherSvg";
    dragTetherSvg.setAttribute("class", "strata-drag-tether-svg");
    dragTetherSvg.setAttribute("aria-hidden", "true");

    dragTetherGlowPath = document.createElementNS(svgNS, "path");
    dragTetherGlowPath.setAttribute("class", "strata-drag-tether-glow");
    dragTetherGlowPath.setAttribute("fill", "none");

    dragTetherPath = document.createElementNS(svgNS, "path");
    dragTetherPath.setAttribute("class", "strata-drag-tether-line");
    dragTetherPath.setAttribute("fill", "none");

    dragAnchorDot = document.createElementNS(svgNS, "circle");
    dragAnchorDot.setAttribute("class", "strata-drag-anchor-dot");
    dragAnchorDot.setAttribute("r", "4.5");
    dragAnchorDot.style.display = "none";

    dragTetherSvg.appendChild(dragTetherGlowPath);
    dragTetherSvg.appendChild(dragTetherPath);
    dragTetherSvg.appendChild(dragAnchorDot);

    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("class", "strata-cursor-svg");

    const haloPath = document.createElementNS(svgNS, "path");
    haloPath.setAttribute("d", "M5.5 5.5l3.9 11.7 2.2-5.6 5.6-2.2-11.7-3.9z");
    haloPath.setAttribute("class", "strata-cursor-halo");
    haloPath.setAttribute("stroke-width", "5.5");
    haloPath.setAttribute("stroke-linejoin", "round");

    const arrowPath = document.createElementNS(svgNS, "path");
    arrowPath.setAttribute("d", "M5.5 5.5l3.9 11.7 2.2-5.6 5.6-2.2-11.7-3.9z");
    arrowPath.setAttribute("class", "strata-cursor-arrow");
    arrowPath.setAttribute("stroke-width", "3");
    arrowPath.setAttribute("stroke-linejoin", "round");

    svg.appendChild(haloPath);
    svg.appendChild(arrowPath);

    captionEl = document.createElement("div");
    captionEl.id = "strataCursorCaption";
    captionEl.className = "strata-cursor-caption empty";

    innerEl.appendChild(rippleLayerEl);
    innerEl.appendChild(svg);
    innerEl.appendChild(captionEl);
    cursorEl.appendChild(innerEl);
    overlayEl.appendChild(dragTetherSvg);
    overlayEl.appendChild(cursorEl);
    mount.appendChild(overlayEl);

    syncDragTetherViewBox();
    initialized = true;
  }

  function syncDragTetherViewBox() {
    if (!dragTetherSvg) return;
    const { w, h } = getViewportSize();
    dragTetherSvg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  }

  function clearDragTether(immediate) {
    if (dragFadeTimer) {
      clearTimeout(dragFadeTimer);
      dragFadeTimer = null;
    }
    dragAnchor = null;
    if (!dragTetherSvg) return;
    if (immediate || prefersReducedMotion()) {
      dragTetherSvg.classList.remove("active", "fading");
      if (dragTetherGlowPath) dragTetherGlowPath.setAttribute("d", "");
      if (dragTetherPath) dragTetherPath.setAttribute("d", "");
      if (dragAnchorDot) dragAnchorDot.style.display = "none";
      return;
    }
    dragTetherSvg.classList.add("fading");
    dragFadeTimer = setTimeout(() => {
      dragFadeTimer = null;
      if (!dragAnchor && dragTetherSvg) {
        dragTetherSvg.classList.remove("active", "fading");
        if (dragTetherGlowPath) dragTetherGlowPath.setAttribute("d", "");
        if (dragTetherPath) dragTetherPath.setAttribute("d", "");
        if (dragAnchorDot) dragAnchorDot.style.display = "none";
      }
    }, 240);
  }

  function updateDragTether(curX, curY) {
    if (!dragTetherSvg || !dragTetherPath || !dragTetherGlowPath || !dragAnchorDot) return;
    if (!dragAnchor || !cursorState.dragging) {
      return;
    }
    syncDragTetherViewBox();
    const ax = dragAnchor.x;
    const ay = dragAnchor.y;
    const dx = curX - ax;
    const dy = curY - ay;
    const dist = Math.hypot(dx, dy);

    dragAnchorDot.setAttribute("cx", ax.toFixed(1));
    dragAnchorDot.setAttribute("cy", ay.toFixed(1));
    dragAnchorDot.style.display = "";
    dragTetherSvg.classList.remove("fading");
    dragTetherSvg.classList.add("active");

    if (dist < 6) {
      dragTetherPath.setAttribute("d", "");
      dragTetherGlowPath.setAttribute("d", "");
      return;
    }
    const bow = Math.min(28, dist * 0.14) * (dx >= 0 ? -1 : 1);
    const nx = -dy / dist;
    const ny = dx / dist;
    const cx = (ax + curX) / 2 + nx * bow;
    const cy = (ay + curY) / 2 + ny * bow;
    const d = `M ${ax.toFixed(1)} ${ay.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${curX.toFixed(1)} ${curY.toFixed(1)}`;
    dragTetherGlowPath.setAttribute("d", d);
    dragTetherPath.setAttribute("d", d);
  }

  function positionCaption(x, y) {
    if (!captionEl || captionEl.classList.contains("empty")) return;
    const { w, h } = getViewportSize();
    const pad = 12;
    const cw = captionEl.offsetWidth || 180;
    const ch = captionEl.offsetHeight || 40;

    let dx = 16;
    let dy = 24;

    // Flip to the left of the cursor when near the right viewport edge
    if (x + dx + cw > w - pad) {
      dx = -(cw + 12);
    }
    // Clamp horizontally within [pad, w - pad - cw]
    if (x + dx < pad) {
      dx = pad - x;
    } else if (x + dx + cw > w - pad) {
      dx = w - pad - cw - x;
    }

    // Flip above the cursor when near the bottom viewport edge (e.g. Taskbar)
    if (y + dy + ch > h - pad) {
      dy = -(ch + 14);
    }
    // Clamp vertically within [pad, h - pad - ch]
    if (y + dy < pad) {
      dy = pad - y;
    } else if (y + dy + ch > h - pad) {
      dy = h - pad - ch - y;
    }

    captionEl.style.transform = `translate3d(${dx.toFixed(1)}px, ${dy.toFixed(1)}px, 0)`;
  }

  function setCaption(text) {
    ensureDom();
    const cleaned = String(text || "").trim();
    cursorState.caption = cleaned;
    captionEl.textContent = cleaned;
    captionEl.classList.toggle("empty", cleaned.length === 0);
    if (cleaned.length > 0) {
      positionCaption(shown.x, shown.y);
    }
  }

  function applyTransform(x, y) {
    if (!cursorEl) return;
    cursorEl.style.transform = `translate3d(${x.toFixed(2)}px, ${y.toFixed(2)}px, 0)`;
    positionCaption(x, y);
    if (cursorState.dragging && dragAnchor) {
      updateDragTether(x, y);
    }
  }

  function spawnRippleElement(className, fallbackMs) {
    ensureDom();
    const ring = document.createElement("span");
    ring.className = className;
    let removed = false;
    const cleanup = () => {
      if (removed) return;
      removed = true;
      ring.remove();
    };
    ring.addEventListener("animationend", cleanup, { once: true });
    setTimeout(cleanup, fallbackMs);
    rippleLayerEl.appendChild(ring);
  }

  function spawnClickRing() {
    spawnRippleElement("strata-click-ring", 450);
  }

  function spawnDragGrabRing() {
    spawnRippleElement("strata-drag-grab-ring", 520);
  }

  function spawnDragDropBurst() {
    spawnRippleElement("strata-drag-drop-ring", 560);
    spawnRippleElement("strata-drag-drop-ring-outer", 680);
  }

  function refreshDragSafetyTimer() {
    if (dragSafetyTimer) {
      clearTimeout(dragSafetyTimer);
      dragSafetyTimer = null;
    }
    dragSafetyTimer = setTimeout(() => {
      dragSafetyTimer = null;
      if (cursorState.dragging) {
        cursorState.dragging = false;
        cursorEl?.classList.remove("dragging", "dropping");
        clearDragTether(false);
      }
    }, 12000);
  }

  function triggerDragGrabFeedback(anchorPt) {
    ensureDom();
    if (dragFadeTimer) {
      clearTimeout(dragFadeTimer);
      dragFadeTimer = null;
    }
    if (dropReleaseTimer) {
      clearTimeout(dropReleaseTimer);
      dropReleaseTimer = null;
    }
    cursorState.dragging = true;
    cursorEl.classList.remove("dropping");
    cursorEl.classList.add("dragging");
    spawnDragGrabRing();
    const pt = anchorPt || { x: shown.x, y: shown.y };
    dragAnchor = { x: pt.x, y: pt.y, monitorKey: lastReportedMonitorKey };
    updateDragTether(shown.x, shown.y);
    refreshDragSafetyTimer();
  }

  function triggerDragDropFeedback() {
    ensureDom();
    if (dragSafetyTimer) {
      clearTimeout(dragSafetyTimer);
      dragSafetyTimer = null;
    }
    cursorState.dragging = false;
    cursorEl.classList.remove("dragging");
    cursorEl.classList.add("dropping");
    clearDragTether(false);
    spawnDragDropBurst();

    if (dropReleaseTimer) clearTimeout(dropReleaseTimer);
    dropReleaseTimer = setTimeout(() => {
      cursorEl?.classList.remove("dropping");
      dropReleaseTimer = null;
    }, 220);
  }

  function triggerClickFeedback() {
    ensureDom();
    cursorState.clickCount += 1;
    cursorState.clicking = true;
    cursorEl.classList.add("clicking");
    spawnClickRing();

    if (clickReleaseTimer) clearTimeout(clickReleaseTimer);
    clickReleaseTimer = setTimeout(() => {
      cursorState.clicking = false;
      cursorEl?.classList.remove("clicking");
      clickReleaseTimer = null;
    }, 120);
  }

  function cancelPendingMove() {
    if (activeMove) {
      const resolvePrev = activeMove.resolve;
      activeMove = null;
      resolvePrev(false);
    }
    if (pendingClick) {
      const resolveClick = pendingClick.resolve;
      pendingClick = null;
      resolveClick(false);
    }
    if (pendingDragAction) {
      const resolveDrag = pendingDragAction.resolve;
      pendingDragAction = null;
      resolveDrag(false);
    }
  }

  function startLoop() {
    if (rafId) return;
    lastFrameTs = performance.now();
    rafId = requestAnimationFrame(stepFrame);
  }

  function stepFrame(now) {
    rafId = 0;
    const dt = Math.min(Math.max(0, now - lastFrameTs), 48);
    lastFrameTs = now;
    clock += dt;

    const reduced = prefersReducedMotion();

    if (activeMove) {
      if (reduced || activeMove.dur <= 0) {
        const to = activeMove.to();
        goal.x = to.x;
        goal.y = to.y;
        shown.x = to.x;
        shown.y = to.y;
        shown.vx = 0;
        shown.vy = 0;
        const move = activeMove;
        activeMove = null;
        move.onArrive();
        move.resolve(true);
      } else {
        const p = Math.min((clock - activeMove.t0) / activeMove.dur, 1);
        const u = Math.pow(p, 0.82);
        const e = u * u * u * (u * (u * 6 - 15) + 10);
        const to = activeMove.to();
        const side =
          3 * (1 - e) * (1 - e) * e * activeMove.b1 +
          3 * (1 - e) * e * e * activeMove.b2;
        goal.x = activeMove.from.x + (to.x - activeMove.from.x) * e + activeMove.nx * side;
        goal.y = activeMove.from.y + (to.y - activeMove.from.y) * e + activeMove.ny * side;

        if (p === 1) {
          const move = activeMove;
          activeMove = null;
          move.onArrive();
          move.resolve(true);
        }
      }
    }

    if (!reduced) {
      const hops = Math.max(1, Math.ceil(dt / 12));
      const h = dt / hops / 1000;
      for (let i = 0; i < hops; i++) {
        shown.vx += (CURSOR_SPRING * (goal.x - shown.x) - CURSOR_DAMPING * shown.vx) * h;
        shown.vy += (CURSOR_SPRING * (goal.y - shown.y) - CURSOR_DAMPING * shown.vy) * h;
        shown.x += shown.vx * h;
        shown.y += shown.vy * h;
      }
    } else {
      shown.x = goal.x;
      shown.y = goal.y;
      shown.vx = 0;
      shown.vy = 0;
    }

    if (pendingClick && !activeMove) {
      const distRemaining = Math.hypot(goal.x - shown.x, goal.y - shown.y);
      if (reduced || distRemaining < 4 || clock - pendingClick.arrivedAt >= 180) {
        const done = pendingClick;
        pendingClick = null;
        triggerClickFeedback();
        done.resolve(true);
      }
    }

    if (pendingDragAction && !activeMove) {
      const distRemaining = Math.hypot(goal.x - shown.x, goal.y - shown.y);
      if (reduced || distRemaining < 4 || clock - pendingDragAction.arrivedAt >= 180) {
        const done = pendingDragAction;
        pendingDragAction = null;
        if (done.kind === "grab") {
          triggerDragGrabFeedback({ x: goal.x, y: goal.y });
        } else if (done.kind === "drop") {
          triggerDragDropFeedback();
        }
        done.resolve(true);
      }
    }

    if (cursorState.visible) {
      const tx = reduced
        ? shown.x
        : shown.x + Math.sin(clock / 830 + 1.1) * 0.9 + Math.sin(clock / 310 + 3.8) * 0.35;
      const ty = reduced
        ? shown.y
        : shown.y + Math.cos(clock / 980 + 0.5) * 0.85 + Math.sin(clock / 370 + 2.1) * 0.35;
      applyTransform(tx, ty);
      rafId = requestAnimationFrame(stepFrame);
    } else if (activeMove) {
      rafId = requestAnimationFrame(stepFrame);
    }
  }

  function revealAtInitialPosition(target, instant) {
    ensureDom();
    if (cursorState.visible) return;

    const { w, h } = getViewportSize();
    const initPt = instant ? target : { x: w * 0.5, y: h * 0.5 };
    goal.x = initPt.x;
    goal.y = initPt.y;
    shown.x = initPt.x;
    shown.y = initPt.y;
    shown.vx = 0;
    shown.vy = 0;

    applyTransform(shown.x, shown.y);
    // Force layout flush so opacity fades in at the snapped position instead of flying from (0,0)
    void cursorEl.offsetWidth;
    cursorState.visible = true;
    cursorEl.classList.add("visible");
  }

  function scheduleAutoHide(opts) {
    if (autoHideTimer) {
      clearTimeout(autoHideTimer);
      autoHideTimer = null;
    }
    const ms = opts && Number(opts.autoHideMs);
    if (Number.isFinite(ms) && ms > 0) {
      autoHideTimer = setTimeout(() => hide(), ms);
    }
  }

  function resolveElementPoint(selector) {
    if (!selector || typeof selector !== "string") return null;
    try {
      const el = document.querySelector(selector);
      if (!el) return null;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return null;
      return clampToViewport(rect.left + rect.width / 2, rect.top + rect.height / 2);
    } catch (_) {
      return null;
    }
  }

  function resolveTabSelector(tabName) {
    if (!tabName) return "";
    const safe = typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(tabName) : String(tabName).replace(/"/g, '\\"');
    return `[data-tab="${safe}"]`;
  }

  function getScreenTransform(payload) {
    const { w, h } = getViewportSize();
    const hasOriginX = Boolean(payload && isFiniteCoord(payload.screen_origin_x));
    const hasOriginY = Boolean(payload && isFiniteCoord(payload.screen_origin_y));
    const originX = hasOriginX ? Number(payload.screen_origin_x) : 0;
    const originY = hasOriginY ? Number(payload.screen_origin_y) : 0;
    const sw = payload && isFiniteCoord(payload.screen_width) ? Number(payload.screen_width) : 0;
    const sh = payload && isFiniteCoord(payload.screen_height) ? Number(payload.screen_height) : 0;
    const hasScreenDims = sw > 0 && sh > 0;
    const sx = hasScreenDims ? w / sw : 1;
    const sy = hasScreenDims ? h / sh : 1;
    return { w, h, originX, originY, hasOriginX, hasOriginY, sw, sh, hasScreenDims, sx, sy };
  }

  function mapScreenPoint(x, y, payload, opts = {}) {
    const tf = getScreenTransform(payload);
    const lx = Number(x) - tf.originX;
    const ly = Number(y) - tf.originY;
    let vx;
    let vy;
    if (tf.hasScreenDims) {
      vx = lx * tf.sx;
      vy = ly * tf.sy;
    } else if (!tf.hasOriginX && !tf.hasOriginY && lx >= 0 && lx <= 1 && ly >= 0 && ly <= 1) {
      vx = lx * tf.w;
      vy = ly * tf.h;
    } else {
      vx = lx;
      vy = ly;
    }
    if (opts.clamp === false) {
      return { x: vx, y: vy };
    }
    const margin = isFiniteCoord(opts.margin) ? Number(opts.margin) : 12;
    return {
      x: Math.min(Math.max(margin, vx), tf.w - margin),
      y: Math.min(Math.max(margin, vy), tf.h - margin),
    };
  }

  function maybeSyncNativeMonitor(payload) {
    if (!payload || typeof payload !== "object") return false;
    const hasOrigin = isFiniteCoord(payload.screen_origin_x) || isFiniteCoord(payload.screen_origin_y);
    const hasIndex = isFiniteCoord(payload.monitor_index) && Number(payload.monitor_index) >= 1;
    if (!hasOrigin && !hasIndex) return false;

    const ox = isFiniteCoord(payload.screen_origin_x) ? Number(payload.screen_origin_x) : 0;
    const oy = isFiniteCoord(payload.screen_origin_y) ? Number(payload.screen_origin_y) : 0;
    const idx = hasIndex ? Math.round(Number(payload.monitor_index)) : 0;
    const key = `${ox},${oy},${idx}`;
    const changed = key !== lastReportedMonitorKey;
    lastReportedMonitorKey = key;

    if (changed) {
      try {
        if (window.strataNative && typeof window.strataNative.moveToMonitor === "function") {
          window.strataNative.moveToMonitor(ox, oy, idx);
        }
      } catch (_) {}
    }
    return changed;
  }

  function resolvePayloadPoint(payload) {
    if (!payload || typeof payload !== "object") return null;
    if (payload.selector) {
      const selPt = resolveElementPoint(payload.selector);
      if (selPt) return selPt;
    }
    if (payload.tab) {
      const tabPt = resolveElementPoint(resolveTabSelector(payload.tab));
      if (tabPt) return tabPt;
    }
    if (isFiniteCoord(payload.x) && isFiniteCoord(payload.y)) {
      return mapScreenPoint(payload.x, payload.y, payload);
    }
    return null;
  }

  function glideToPoint(getPoint, opts = {}) {
    ensureDom();
    const initialTarget = getPoint();
    if (!initialTarget || !isFiniteCoord(initialTarget.x) || !isFiniteCoord(initialTarget.y)) {
      return Promise.resolve(false);
    }

    cancelPendingMove();
    if (opts.caption !== undefined) {
      setCaption(opts.caption);
    } else if (opts.label !== undefined) {
      setCaption(opts.label);
    }

    const instant = Boolean(opts.instant) || prefersReducedMotion();
    revealAtInitialPosition(initialTarget, instant);
    scheduleAutoHide(opts);

    if (instant) {
      goal.x = initialTarget.x;
      goal.y = initialTarget.y;
      shown.x = initialTarget.x;
      shown.y = initialTarget.y;
      shown.vx = 0;
      shown.vy = 0;
      applyTransform(shown.x, shown.y);
      if (opts._clickOnArrival) {
        triggerClickFeedback();
      } else if (opts._dragArrivalKind === "grab") {
        triggerDragGrabFeedback(initialTarget);
      } else if (opts._dragArrivalKind === "drop") {
        triggerDragDropFeedback();
      }
      startLoop();
      return Promise.resolve(true);
    }

    const from = { x: goal.x, y: goal.y };
    const dx = initialTarget.x - from.x;
    const dy = initialTarget.y - from.y;
    const dist = Math.hypot(dx, dy) || 1;
    const arc = Math.min(dist * 0.14, 46) * (dx >= 0 ? -1 : 1);
    const speedScale = cursorSpeed === "slow" ? 1.65 : cursorSpeed === "fast" ? 0.55 : 1.0;
    const baseDur = isFiniteCoord(opts.duration)
      ? Math.max(80, Number(opts.duration))
      : Math.max(260, Math.min(720, Math.round(240 + dist * 0.65)));
    const dur = Math.max(80, Math.round(baseDur * speedScale));

    const needsArrivalWait = Boolean(opts._clickOnArrival || opts._dragArrivalKind);

    return new Promise((resolve) => {
      let arrivalPromiseResolve = null;
      const arrivalPromise = needsArrivalWait
        ? new Promise((res) => {
            arrivalPromiseResolve = res;
          })
        : null;

      activeMove = {
        from,
        to: getPoint,
        t0: clock,
        dur,
        nx: -dy / dist,
        ny: dx / dist,
        b1: arc,
        b2: arc * 0.55,
        onArrive: () => {
          if (opts._clickOnArrival) {
            pendingClick = {
              arrivedAt: clock,
              resolve: arrivalPromiseResolve || (() => {}),
            };
          } else if (opts._dragArrivalKind) {
            pendingDragAction = {
              kind: opts._dragArrivalKind,
              arrivedAt: clock,
              resolve: arrivalPromiseResolve || (() => {}),
            };
          }
        },
        resolve: (ok) => {
          if (!needsArrivalWait) {
            resolve(ok);
          } else if (!ok && arrivalPromiseResolve) {
            arrivalPromiseResolve(false);
          }
        },
      };

      if (arrivalPromise) {
        arrivalPromise.then(resolve);
      }

      startLoop();
    });
  }

  function moveTo(x, y, opts = {}) {
    if (!isFiniteCoord(x) || !isFiniteCoord(y)) {
      return Promise.resolve(false);
    }
    const clamped = clampToViewport(Number(x), Number(y));
    cursorState.lastAction = opts._actionName || "move";
    return glideToPoint(() => clamped, opts);
  }

  function clickAt(x, y, opts = {}) {
    if (!isFiniteCoord(x) || !isFiniteCoord(y)) {
      return Promise.resolve(false);
    }
    const clamped = clampToViewport(Number(x), Number(y));
    cursorState.lastAction = opts._actionName || "click";
    return glideToPoint(() => clamped, { ...opts, _clickOnArrival: true });
  }

  function moveToSelector(selector, opts = {}) {
    const pt = resolveElementPoint(selector);
    if (!pt) {
      if (isFiniteCoord(opts.x) && isFiniteCoord(opts.y)) {
        return moveTo(opts.x, opts.y, opts);
      }
      return Promise.resolve(false);
    }
    cursorState.lastAction = opts._actionName || "move";
    return glideToPoint(() => resolveElementPoint(selector) || pt, opts);
  }

  function clickSelector(selector, opts = {}) {
    const pt = resolveElementPoint(selector);
    if (!pt) {
      if (isFiniteCoord(opts.x) && isFiniteCoord(opts.y)) {
        return clickAt(opts.x, opts.y, opts);
      }
      return Promise.resolve(false);
    }
    cursorState.lastAction = opts._actionName || "click";
    return glideToPoint(() => resolveElementPoint(selector) || pt, {
      ...opts,
      _clickOnArrival: true,
    });
  }

  function navigateToTab(tabName, opts = {}) {
    if (!tabName) return Promise.resolve(false);
    if (typeof window.switchTab === "function") {
      window.switchTab(tabName);
    }
    cursorState.lastAction = "navigate";
    const selector = resolveTabSelector(tabName);
    const shouldClick = Boolean(opts && opts.click);
    const pt = resolveElementPoint(selector);
    if (!pt) {
      if (isFiniteCoord(opts.x) && isFiniteCoord(opts.y)) {
        return shouldClick
          ? clickAt(opts.x, opts.y, { ...opts, _actionName: "navigate" })
          : moveTo(opts.x, opts.y, { ...opts, _actionName: "navigate" });
      }
      return Promise.resolve(false);
    }
    return glideToPoint(() => resolveElementPoint(selector) || pt, {
      ...opts,
      _actionName: "navigate",
      _clickOnArrival: shouldClick,
    });
  }

  function hide() {
    ensureDom();
    cancelPendingMove();
    if (autoHideTimer) {
      clearTimeout(autoHideTimer);
      autoHideTimer = null;
    }
    if (clickReleaseTimer) {
      clearTimeout(clickReleaseTimer);
      clickReleaseTimer = null;
    }
    if (dropReleaseTimer) {
      clearTimeout(dropReleaseTimer);
      dropReleaseTimer = null;
    }
    if (dragSafetyTimer) {
      clearTimeout(dragSafetyTimer);
      dragSafetyTimer = null;
    }
    cursorState.visible = false;
    cursorState.clicking = false;
    cursorState.dragging = false;
    cursorState.lastAction = "hide";
    cursorEl.classList.remove("visible", "clicking", "dragging", "dropping");
    clearDragTether(true);
    setCaption("");
  }

  function handleEvent(payload) {
    if (!payload || typeof payload !== "object") return Promise.resolve(false);
    const action = String(payload.action || "move").toLowerCase();

    if (action === "hide") {
      hide();
      return Promise.resolve(true);
    }

    const monitorChanged = maybeSyncNativeMonitor(payload);

    if (action === "drag_start") {
      const pt = resolvePayloadPoint(payload);
      if (!pt) return Promise.resolve(false);
      cursorState.lastAction = "drag_start";
      return glideToPoint(() => pt, {
        ...payload,
        _actionName: "drag_start",
        _dragArrivalKind: "grab",
      });
    }

    if (action === "drag_move") {
      const pt = resolvePayloadPoint(payload);
      if (!pt) return Promise.resolve(false);
      ensureDom();
      if (monitorChanged && dragAnchor && dragAnchor.monitorKey !== lastReportedMonitorKey) {
        clearDragTether(true);
      }
      cursorState.dragging = true;
      cursorState.lastAction = "drag_move";
      cursorEl.classList.remove("dropping");
      cursorEl.classList.add("dragging");
      refreshDragSafetyTimer();
      return glideToPoint(() => pt, {
        ...payload,
        duration: isFiniteCoord(payload.duration) ? payload.duration : 180,
        _actionName: "drag_move",
      });
    }

    if (action === "drag_drop") {
      const pt = resolvePayloadPoint(payload);
      if (!pt) return Promise.resolve(false);
      ensureDom();
      if (monitorChanged && dragAnchor && dragAnchor.monitorKey !== lastReportedMonitorKey) {
        clearDragTether(true);
      }
      cursorState.lastAction = "drag_drop";
      if (!cursorState.dragging) {
        cursorState.dragging = true;
        cursorEl.classList.add("dragging");
      }
      return glideToPoint(() => pt, {
        ...payload,
        _actionName: "drag_drop",
        _dragArrivalKind: "drop",
      });
    }

    if (action === "speak") {
      ensureDom();
      const text = String(payload.caption || payload.text || "").trim();
      if (!text) return Promise.resolve(false);
      if (!cursorState.visible) {
        const { w } = getViewportSize();
        const anchor = clampToViewport(w * 0.5, 118);
        shown.x = anchor.x;
        shown.y = anchor.y;
        goal.x = anchor.x;
        goal.y = anchor.y;
        shown.vx = 0;
        shown.vy = 0;
        cursorState.visible = true;
        cursorEl.classList.add("visible");
        applyTransform(shown.x, shown.y);
      }
      cursorState.lastAction = "speak";
      setCaption(text);
      if (autoHideTimer) {
        clearTimeout(autoHideTimer);
        autoHideTimer = null;
      }
      if (!payload.persist) {
        autoHideTimer = setTimeout(() => {
          if (!activeMove && !pendingClick) hide();
        }, 6500);
      }
      startLoop();
      return Promise.resolve(true);
    }

    if (action === "navigate") {
      if (payload.tab) {
        return navigateToTab(payload.tab, payload);
      }
      const pt = resolvePayloadPoint(payload);
      if (!pt) return Promise.resolve(false);
      cursorState.lastAction = "navigate";
      return glideToPoint(() => resolvePayloadPoint(payload) || pt, {
        ...payload,
        _clickOnArrival: Boolean(payload.click),
      });
    }

    if (action === "click") {
      if (payload.tab && !payload.selector && typeof window.switchTab === "function") {
        window.switchTab(payload.tab);
      }
      if (payload.selector) {
        return clickSelector(payload.selector, payload);
      }
      if (payload.tab) {
        return navigateToTab(payload.tab, { ...payload, click: true });
      }
      const pt = resolvePayloadPoint(payload);
      if (!pt) return Promise.resolve(false);
      return clickAt(pt.x, pt.y, payload);
    }

    // Default: "move"
    if (payload.selector) {
      return moveToSelector(payload.selector, payload);
    }
    if (payload.tab) {
      return moveToSelector(resolveTabSelector(payload.tab), payload);
    }
    const pt = resolvePayloadPoint(payload);
    if (!pt) return Promise.resolve(false);
    return moveTo(pt.x, pt.y, payload);
  }

  let cursorSpeed = "normal";
  let annoLayerEl = null;
  let annoSvgEl = null;
  // Track active annotations for deduplication and label collision avoidance
  const activeAnnotations = [];

  const ANNO_COLORS = {
    coral: "#E8603C",
    pine: "#2F5D50",
    emerald: "#10B981",
    amber: "#D97706",
    sky: "#0284C7",
  };

  function syncAnnoViewBox() {
    if (!annoSvgEl) return;
    const { w, h } = getViewportSize();
    annoSvgEl.setAttribute("viewBox", `0 0 ${w} ${h}`);
  }

  function ensureAnnoLayer() {
    if (annoLayerEl && document.body.contains(annoLayerEl)) {
      syncAnnoViewBox();
      return annoLayerEl;
    }
    annoLayerEl = document.getElementById("strataAnnotationLayer");
    if (!annoLayerEl) {
      annoLayerEl = document.createElement("div");
      annoLayerEl.id = "strataAnnotationLayer";
      annoLayerEl.className = "strata-anno-layer";
      annoLayerEl.setAttribute("aria-hidden", "true");
      document.body.appendChild(annoLayerEl);
    }
    if (!annoSvgEl || !annoLayerEl.contains(annoSvgEl)) {
      annoSvgEl = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      annoSvgEl.id = "strataAnnoSvg";
      annoSvgEl.setAttribute("class", "strata-anno-svg");
      annoLayerEl.appendChild(annoSvgEl);
    }
    syncAnnoViewBox();
    return annoLayerEl;
  }

  function cancelRecordTimers(rec) {
    if (!rec || !Array.isArray(rec.timers)) return;
    for (const id of rec.timers) {
      clearTimeout(id);
    }
    rec.timers.length = 0;
  }

  function clearAnnotations() {
    for (const rec of activeAnnotations) {
      cancelRecordTimers(rec);
    }
    activeAnnotations.length = 0;
    if (annoSvgEl) {
      while (annoSvgEl.firstChild) {
        annoSvgEl.removeChild(annoSvgEl.firstChild);
      }
    }
    if (annoLayerEl) {
      Array.from(annoLayerEl.children).forEach((ch) => {
        if (ch !== annoSvgEl) ch.remove();
      });
    }
  }

  function clampPoint(x, y, margin, vw, vh) {
    return [
      Math.max(margin, Math.min(vw - margin, x)),
      Math.max(margin, Math.min(vh - margin, y)),
    ];
  }

  function rectsOverlap(a, b, pad = 8) {
    return !(
      a.x + a.w + pad < b.x ||
      b.x + b.w + pad < a.x ||
      a.y + a.h + pad < b.y ||
      b.y + b.h + pad < a.y
    );
  }

  function overlapArea(a, b, pad = 4) {
    const ox = Math.min(a.x + a.w + pad, b.x + b.w + pad) - Math.max(a.x - pad, b.x - pad);
    if (ox <= 0) return 0;
    const oy = Math.min(a.y + a.h + pad, b.y + b.h + pad) - Math.max(a.y - pad, b.y - pad);
    if (oy <= 0) return 0;
    return ox * oy;
  }

  function pickBestLabelCandidate(candidates, estW, estH, vw, vh, primaryObstacles, secondaryObstacles) {
    const pad = 16;
    const topSafe = pad + 52; // keep clear of Dynamic Island top bar
    const maxW = Math.max(64, vw - pad * 2);
    const maxH = Math.max(28, vh - topSafe - pad);
    const boxW = Math.min(estW, maxW);
    const boxH = Math.min(estH, maxH);

    let bestBox = null;
    let bestScore = Infinity;

    for (const c of candidates) {
      const clampedX = Math.max(pad, Math.min(vw - pad - boxW, c.x));
      const clampedY = Math.max(topSafe, Math.min(vh - pad - boxH, c.y));
      const box = { x: clampedX, y: clampedY, w: boxW, h: boxH };

      let score = 0;
      for (const obs of primaryObstacles) {
        if (rectsOverlap(box, obs, 6)) {
          score += overlapArea(box, obs, 6) * 4 + 500;
        }
      }
      for (const obs of secondaryObstacles) {
        if (rectsOverlap(box, obs, 8)) {
          score += overlapArea(box, obs, 8) + 120;
        }
      }

      if (score === 0) {
        return box;
      }
      if (score < bestScore) {
        bestScore = score;
        bestBox = box;
      }
    }
    return bestBox || { x: pad, y: topSafe, w: boxW, h: boxH };
  }

  function getExistingObstacles() {
    const labels = [];
    const anchors = [];
    for (const a of activeAnnotations) {
      if (a.labelRect) labels.push(a.labelRect);
      if (Array.isArray(a.obstacleRects)) {
        for (const r of a.obstacleRects) anchors.push(r);
      }
    }
    return { labels, anchors };
  }

  function findFreeLabelSpot(anchorX, anchorY, anchorW, anchorH, estW, estH, vw, vh) {
    const cx = anchorX + anchorW / 2;
    const cy = anchorY + anchorH / 2;
    const candidates = [
      { x: anchorX + anchorW + 52, y: cy - estH / 2 },                // right
      { x: anchorX - estW - 52, y: cy - estH / 2 },                   // left
      { x: cx - estW / 2, y: anchorY + anchorH + 54 },                // below
      { x: cx - estW / 2, y: anchorY - estH - 54 },                   // above
      { x: anchorX + anchorW + 44, y: anchorY + anchorH + 44 },       // bottom-right
      { x: anchorX - estW - 44, y: anchorY + anchorH + 44 },          // bottom-left
      { x: anchorX + anchorW + 44, y: anchorY - estH - 44 },          // top-right
      { x: anchorX - estW - 44, y: anchorY - estH - 44 },             // top-left
      { x: anchorX + anchorW + 96, y: cy - estH / 2 + 48 },           // far right-down
      { x: anchorX - estW - 96, y: cy - estH / 2 + 48 },              // far left-down
    ];

    const { labels, anchors } = getExistingObstacles();
    const targetRect = { x: anchorX, y: anchorY, w: anchorW, h: anchorH };
    return pickBestLabelCandidate(candidates, estW, estH, vw, vh, [targetRect], [...labels, ...anchors]);
  }

  function findDirectionalLabelSpot(midX, midY, nx, ny, side, fromZone, toZone, estW, estH, vw, vh) {
    const ox = nx * side;
    const oy = ny * side;
    const pushOuterX = ox * (estW * 0.42 + 24);
    const pushOuterY = oy * (estH * 0.55 + 22);
    const pushFarX = ox * (estW * 0.48 + 56);
    const pushFarY = oy * (estH * 0.6 + 52);

    const candidates = [
      { x: midX + pushOuterX - estW / 2, y: midY + pushOuterY - estH / 2 }, // outer belly of curve
      { x: midX - pushOuterX - estW / 2, y: midY - pushOuterY - estH / 2 }, // inner side of curve
      { x: midX - estW / 2, y: midY - estH - 22 },                          // directly above midpoint
      { x: midX - estW / 2, y: midY + 24 },                                 // directly below midpoint
      { x: midX + 26, y: midY - estH / 2 },                                 // right of midpoint
      { x: midX - estW - 26, y: midY - estH / 2 },                          // left of midpoint
      { x: midX + pushFarX - estW / 2, y: midY + pushFarY - estH / 2 },     // farther along outer normal
      { x: midX + 34, y: midY - estH - 26 },                                // top-right of midpoint
      { x: midX - estW - 34, y: midY - estH - 26 },                         // top-left of midpoint
      { x: midX + 34, y: midY + 28 },                                       // bottom-right of midpoint
      { x: midX - estW - 34, y: midY + 28 },                                // bottom-left of midpoint
    ];

    const { labels, anchors } = getExistingObstacles();
    return pickBestLabelCandidate(
      candidates,
      estW,
      estH,
      vw,
      vh,
      [fromZone, toZone],
      [...labels, ...anchors]
    );
  }

  function pointOnRectEdge(rx, ry, rw, rh, fromX, fromY) {
    // Computes the exact point on the bounding box edge facing (fromX, fromY) (4px outside the edge)
    const cx = rx + rw / 2;
    const cy = ry + rh / 2;
    const dx = fromX - cx;
    const dy = fromY - cy;
    if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) {
      return { x: cx, y: ry - 4 };
    }
    const hw = rw / 2 + 5;
    const hh = rh / 2 + 5;
    const scaleX = Math.abs(dx) > 0.01 ? hw / Math.abs(dx) : Infinity;
    const scaleY = Math.abs(dy) > 0.01 ? hh / Math.abs(dy) : Infinity;
    const t = Math.min(scaleX, scaleY);
    return { x: cx + dx * t, y: cy + dy * t };
  }

  function buildSketchCirclePath(cx, cy, rx, ry) {
    const pts = [];
    const steps = 28;
    for (let i = 0; i <= steps + 3; i++) {
      const a = (i / steps) * Math.PI * 2 - Math.PI * 0.4;
      const wobble = 1 + 0.045 * Math.sin(a * 3.1 + 0.7) + 0.025 * Math.cos(a * 5.2);
      const px = cx + Math.cos(a) * rx * wobble;
      const py = cy + Math.sin(a) * ry * wobble;
      pts.push([px, py]);
    }
    return smoothSvgPath(pts);
  }

  function smoothSvgPath(pts) {
    if (!pts || pts.length < 2) return "";
    let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
    for (let i = 1; i < pts.length - 1; i++) {
      const mx = (pts[i][0] + pts[i + 1][0]) / 2;
      const my = (pts[i][1] + pts[i + 1][1]) / 2;
      d += ` Q ${pts[i][0].toFixed(1)} ${pts[i][1].toFixed(1)} ${mx.toFixed(1)} ${my.toFixed(1)}`;
    }
    const last = pts[pts.length - 1];
    d += ` L ${last[0].toFixed(1)} ${last[1].toFixed(1)}`;
    return d;
  }

  function buildArrowHeadPath(tipX, tipY, angle, headLen) {
    const wingAngle = 0.46;
    const notchLen = headLen * 0.72;
    const wx1 = tipX - headLen * Math.cos(angle - wingAngle);
    const wy1 = tipY - headLen * Math.sin(angle - wingAngle);
    const wx2 = tipX - headLen * Math.cos(angle + wingAngle);
    const wy2 = tipY - headLen * Math.sin(angle + wingAngle);
    const nx = tipX - notchLen * Math.cos(angle);
    const ny = tipY - notchLen * Math.sin(angle);
    return (
      `M ${tipX.toFixed(1)} ${tipY.toFixed(1)} ` +
      `L ${wx1.toFixed(1)} ${wy1.toFixed(1)} ` +
      `L ${nx.toFixed(1)} ${ny.toFixed(1)} ` +
      `L ${wx2.toFixed(1)} ${wy2.toFixed(1)} Z`
    );
  }

  function computeDirectionalCurve(x1, y1, x2, y2, vw, vh) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const dist = Math.hypot(dx, dy);
    if (dist < 1) {
      return {
        dist: 0,
        nx: 0,
        ny: -1,
        side: 1,
        cx: x1,
        cy: y1,
        midX: x1,
        midY: y1,
        endAng: 0,
      };
    }
    const nx = -dy / dist;
    const ny = dx / dist;
    const mx0 = (x1 + x2) / 2;
    const my0 = (y1 + y2) / 2;
    const bow = Math.max(18, Math.min(54, dist * 0.22));

    const edgeMargin = (px, py) => Math.min(px, vw - px, py - 56, vh - py);
    const mPos = edgeMargin(mx0 + nx * bow, my0 + ny * bow);
    const mNeg = edgeMargin(mx0 - nx * bow, my0 - ny * bow);

    let side = 1;
    if (mPos > 72 && mNeg > 72) {
      // Both sides have generous room: gently arch upward for a natural hand-drawn feel
      side = ny <= 0 ? 1 : -1;
    } else {
      side = mPos >= mNeg ? 1 : -1;
    }

    const cx = mx0 + nx * bow * side;
    const cy = my0 + ny * bow * side;
    const midX = 0.25 * x1 + 0.5 * cx + 0.25 * x2;
    const midY = 0.25 * y1 + 0.5 * cy + 0.25 * y2;
    const endAng = Math.atan2(y2 - cy, x2 - cx);

    return { dist, nx, ny, side, cx, cy, midX, midY, endAng };
  }

  function buildTaperedQuadRibbon(x1, y1, cx, cy, x2, y2, tStart, tEnd, startHalfW, endHalfW) {
    const steps = 20;
    const leftPts = [];
    const rightPts = [];
    for (let i = 0; i <= steps; i++) {
      const u = i / steps;
      const t = tStart + (tEnd - tStart) * u;
      const mt = 1 - t;
      const px = mt * mt * x1 + 2 * mt * t * cx + t * t * x2;
      const py = mt * mt * y1 + 2 * mt * t * cy + t * t * y2;
      const tx = 2 * mt * (cx - x1) + 2 * t * (x2 - cx);
      const ty = 2 * mt * (cy - y1) + 2 * t * (y2 - cy);
      const tLen = Math.hypot(tx, ty) || 1;
      const pnx = -ty / tLen;
      const pny = tx / tLen;
      // Smooth ease-out taper from slim origin to confident neck at arrowhead
      const ease = u * (2 - u);
      const hw = startHalfW + (endHalfW - startHalfW) * ease;
      leftPts.push([px + pnx * hw, py + pny * hw]);
      rightPts.push([px - pnx * hw, py - pny * hw]);
    }
    let d = `M ${leftPts[0][0].toFixed(1)} ${leftPts[0][1].toFixed(1)}`;
    for (let i = 1; i < leftPts.length; i++) {
      d += ` L ${leftPts[i][0].toFixed(1)} ${leftPts[i][1].toFixed(1)}`;
    }
    for (let i = rightPts.length - 1; i >= 0; i--) {
      d += ` L ${rightPts[i][0].toFixed(1)} ${rightPts[i][1].toFixed(1)}`;
    }
    d += " Z";
    return d;
  }

  function buildSubQuadPath(x1, y1, cx, cy, x2, y2, tStart, tEnd) {
    const evalPt = (t) => {
      const mt = 1 - t;
      return [
        mt * mt * x1 + 2 * mt * t * cx + t * t * x2,
        mt * mt * y1 + 2 * mt * t * cy + t * t * y2,
      ];
    };
    const [sx, sy] = evalPt(tStart);
    const [ex, ey] = evalPt(tEnd);
    const [mx, my] = evalPt((tStart + tEnd) / 2);
    const scx = 2 * mx - 0.5 * (sx + ex);
    const scy = 2 * my - 0.5 * (sy + ey);
    return `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${scx.toFixed(1)} ${scy.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`;
  }

  function animateStrokeDraw(pathEl) {
    if (prefersReducedMotion()) return;
    try {
      const totalLen = pathEl.getTotalLength();
      pathEl.style.strokeDasharray = `${totalLen}`;
      pathEl.style.strokeDashoffset = `${totalLen}`;
      requestAnimationFrame(() => {
        pathEl.style.strokeDashoffset = "0";
      });
    } catch (_) {}
  }

  function buildArrowPath(x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const len = Math.hypot(dx, dy) || 1;
    const mx = (x1 + x2) / 2 - (dy / len) * Math.min(28, len * 0.14);
    const my = (y1 + y2) / 2 + (dx / len) * Math.min(28, len * 0.14);
    const ang = Math.atan2(y2 - my, x2 - mx);
    const headLen = Math.max(12, Math.min(16, len * 0.22));
    const tEnd = Math.max(0.55, 1 - (headLen * 0.65) / len);
    return {
      shaftD: buildSubQuadPath(x1, y1, mx, my, x2, y2, 0, tEnd),
      headD: buildArrowHeadPath(x2, y2, ang, headLen),
      tipX: x2,
      tipY: y2,
    };
  }

  function renderDirectionalArrow(svgGroup, x1, y1, x2, y2, curve, strokeColor) {
    const svgNS = "http://www.w3.org/2000/svg";
    svgGroup.setAttribute("class", "strata-anno-stroke-group strata-anno-directional");

    if (curve.dist < 10) {
      const ring = document.createElementNS(svgNS, "circle");
      ring.setAttribute("cx", x2.toFixed(1));
      ring.setAttribute("cy", y2.toFixed(1));
      ring.setAttribute("r", "14");
      ring.setAttribute("fill", strokeColor);
      ring.setAttribute("fill-opacity", "0.18");
      ring.setAttribute("stroke", strokeColor);
      ring.setAttribute("stroke-width", "3");
      ring.setAttribute("class", "strata-anno-origin-ring");
      svgGroup.appendChild(ring);
      return;
    }

    const headLen = Math.max(15, Math.min(21, curve.dist * 0.18));
    const tStart = Math.min(0.18, 6 / curve.dist);
    const tEnd = Math.max(tStart + 0.12, 1 - (headLen * 0.72) / curve.dist);
    const subCurveD = buildSubQuadPath(x1, y1, curve.cx, curve.cy, x2, y2, tStart, tEnd);

    // 1. Subtle glowing under-stroke along the curve
    const glowEl = document.createElementNS(svgNS, "path");
    glowEl.setAttribute("d", subCurveD);
    glowEl.setAttribute("fill", "none");
    glowEl.setAttribute("stroke", strokeColor);
    glowEl.setAttribute("stroke-width", "12");
    glowEl.setAttribute("stroke-opacity", "0.22");
    glowEl.setAttribute("stroke-linecap", "round");
    glowEl.setAttribute("class", "strata-anno-arrow-glow");
    svgGroup.appendChild(glowEl);

    // 2. Origin anchor halo ring & crisp center dot at `from`
    const originRing = document.createElementNS(svgNS, "circle");
    originRing.setAttribute("cx", x1.toFixed(1));
    originRing.setAttribute("cy", y1.toFixed(1));
    originRing.setAttribute("r", "11");
    originRing.setAttribute("fill", strokeColor);
    originRing.setAttribute("fill-opacity", "0.15");
    originRing.setAttribute("stroke", strokeColor);
    originRing.setAttribute("stroke-width", "2");
    originRing.setAttribute("stroke-opacity", "0.85");
    originRing.setAttribute("class", "strata-anno-origin-ring");
    originRing.style.transformOrigin = `${x1.toFixed(1)}px ${y1.toFixed(1)}px`;
    svgGroup.appendChild(originRing);

    const originDot = document.createElementNS(svgNS, "circle");
    originDot.setAttribute("cx", x1.toFixed(1));
    originDot.setAttribute("cy", y1.toFixed(1));
    originDot.setAttribute("r", "4.4");
    originDot.setAttribute("fill", strokeColor);
    originDot.setAttribute("stroke", "rgba(17, 17, 16, 0.76)");
    originDot.setAttribute("stroke-width", "1.6");
    originDot.setAttribute("class", "strata-anno-origin-dot");
    originDot.style.transformOrigin = `${x1.toFixed(1)}px ${y1.toFixed(1)}px`;
    svgGroup.appendChild(originDot);

    // 3. Smooth tapered curved ribbon shaft
    const ribbonD = buildTaperedQuadRibbon(
      x1,
      y1,
      curve.cx,
      curve.cy,
      x2,
      y2,
      tStart,
      tEnd,
      1.8,
      3.7
    );
    const ribbonEl = document.createElementNS(svgNS, "path");
    ribbonEl.setAttribute("d", ribbonD);
    ribbonEl.setAttribute("fill", strokeColor);
    ribbonEl.setAttribute("stroke", "rgba(17, 17, 16, 0.68)");
    ribbonEl.setAttribute("stroke-width", "1.6");
    ribbonEl.setAttribute("stroke-linejoin", "round");
    ribbonEl.setAttribute("paint-order", "stroke fill");
    ribbonEl.setAttribute("class", "strata-anno-tapered-shaft");
    svgGroup.appendChild(ribbonEl);

    // 4. Luminous inner sheen highlight stroke
    const sheenEl = document.createElementNS(svgNS, "path");
    sheenEl.setAttribute("d", subCurveD);
    sheenEl.setAttribute("fill", "none");
    sheenEl.setAttribute("stroke", "#FFFFFF");
    sheenEl.setAttribute("stroke-opacity", "0.42");
    sheenEl.setAttribute("stroke-width", "1.35");
    sheenEl.setAttribute("stroke-linecap", "round");
    sheenEl.setAttribute("class", "strata-anno-arrow-sheen");
    svgGroup.appendChild(sheenEl);

    // 5. Subtle landing ring at `to`
    const destRing = document.createElementNS(svgNS, "circle");
    destRing.setAttribute("cx", x2.toFixed(1));
    destRing.setAttribute("cy", y2.toFixed(1));
    destRing.setAttribute("r", "9.5");
    destRing.setAttribute("fill", "none");
    destRing.setAttribute("stroke", strokeColor);
    destRing.setAttribute("stroke-width", "1.7");
    destRing.setAttribute("stroke-opacity", "0.52");
    destRing.setAttribute("class", "strata-anno-dest-ring");
    destRing.style.transformOrigin = `${x2.toFixed(1)}px ${y2.toFixed(1)}px`;
    svgGroup.appendChild(destRing);

    // 6. Crisp solid swept arrowhead landing cleanly at `to`
    const headEl = document.createElementNS(svgNS, "path");
    headEl.setAttribute("d", buildArrowHeadPath(x2, y2, curve.endAng, headLen));
    headEl.setAttribute("fill", strokeColor);
    headEl.setAttribute("stroke", "rgba(17, 17, 16, 0.76)");
    headEl.setAttribute("stroke-width", "1.8");
    headEl.setAttribute("stroke-linejoin", "round");
    headEl.setAttribute("paint-order", "stroke fill");
    headEl.setAttribute("class", "strata-anno-arrowhead");
    headEl.style.transformOrigin = `${x2.toFixed(1)}px ${y2.toFixed(1)}px`;
    svgGroup.appendChild(headEl);

    animateStrokeDraw(glowEl);
    animateStrokeDraw(sheenEl);
  }

  function handleAnnotation(payload) {
    if (!payload || typeof payload !== "object") return;
    const action = String(payload.action || "draw").toLowerCase();
    if (action === "clear") {
      clearAnnotations();
      return;
    }
    if (payload.clear_first === true) {
      clearAnnotations();
    }
    maybeSyncNativeMonitor(payload);
    const layer = ensureAnnoLayer();
    const { w, h } = getViewportSize();
    const originX = isFiniteCoord(payload.screen_origin_x) ? Number(payload.screen_origin_x) : 0;
    const originY = isFiniteCoord(payload.screen_origin_y) ? Number(payload.screen_origin_y) : 0;
    const sw = isFiniteCoord(payload.screen_width) && Number(payload.screen_width) > 0
      ? Number(payload.screen_width)
      : w;
    const sh = isFiniteCoord(payload.screen_height) && Number(payload.screen_height) > 0
      ? Number(payload.screen_height)
      : h;
    const sx = sw > 0 ? w / sw : 1;
    const sy = sh > 0 ? h / sh : 1;

    const shape = String(payload.shape || (action === "add" ? "arrow" : "box")).toLowerCase();
    const strokeColor = ANNO_COLORS[payload.color] || (document.documentElement.classList.contains("dark") ? "#34D399" : "#E8603C");
    const r = payload.rect;
    let rawPts = Array.isArray(payload.points) ? payload.points : null;
    if (
      !rawPts &&
      isFiniteCoord(payload.from_x) &&
      isFiniteCoord(payload.from_y) &&
      isFiniteCoord(payload.to_x) &&
      isFiniteCoord(payload.to_y)
    ) {
      rawPts = [
        [Number(payload.from_x), Number(payload.from_y)],
        [Number(payload.to_x), Number(payload.to_y)],
      ];
    }
    const pts = rawPts
      ? rawPts
          .filter((p) => Array.isArray(p) && p.length >= 2 && isFiniteCoord(p[0]) && isFiniteCoord(p[1]))
          .map((p) => clampPoint((Number(p[0]) - originX) * sx, (Number(p[1]) - originY) * sy, 10, w, h))
      : null;

    const isDirectionalArrow = shape === "arrow" && pts && pts.length >= 2;
    const fromPt = isDirectionalArrow ? pts[0] : null;
    const toPt = isDirectionalArrow ? pts[pts.length - 1] : null;
    const directionalCurve = isDirectionalArrow
      ? computeDirectionalCurve(fromPt[0], fromPt[1], toPt[0], toPt[1], w, h)
      : null;

    const hasValidRect = Boolean(
      r && isFiniteCoord(r.x) && isFiniteCoord(r.y) && isFiniteCoord(r.width) && isFiniteCoord(r.height)
    );
    const hasValidPts = Boolean(pts && pts.length > 0);
    if (!hasValidRect && !hasValidPts) {
      return;
    }

    let anchorX = w * 0.5;
    let anchorY = h * 0.5;
    let anchorW = 48;
    let anchorH = 32;

    if (hasValidRect) {
      anchorW = Math.max(16, Math.min(w - 16, Math.round(Number(r.width) * sx)));
      anchorH = Math.max(16, Math.min(h - 16, Math.round(Number(r.height) * sy)));
      anchorX = Math.max(4, Math.min(w - 4 - anchorW, Math.round((Number(r.x) - originX) * sx)));
      anchorY = Math.max(4, Math.min(h - 4 - anchorH, Math.round((Number(r.y) - originY) * sy)));
    } else if (hasValidPts) {
      const xs = pts.map((p) => p[0]);
      const ys = pts.map((p) => p[1]);
      anchorX = Math.min(...xs);
      anchorY = Math.min(...ys);
      anchorW = Math.max(24, Math.max(...xs) - anchorX);
      anchorH = Math.max(24, Math.max(...ys) - anchorY);
    }

    const targetCenterX = isDirectionalArrow ? directionalCurve.midX : anchorX + anchorW / 2;
    const targetCenterY = isDirectionalArrow ? directionalCurve.midY : anchorY + anchorH / 2;
    const normLabel = String(payload.label || payload.note || "").trim().toLowerCase();

    // Deduplicate: replace any existing annotation targeting the same element or same from->to arrow
    for (let i = activeAnnotations.length - 1; i >= 0; i--) {
      const existing = activeAnnotations[i];
      const sameLabel = Boolean(normLabel && existing.key && existing.key === normLabel);
      const sameDirectional =
        isDirectionalArrow &&
        existing.isDirectional &&
        Math.hypot(existing.fromPt[0] - fromPt[0], existing.fromPt[1] - fromPt[1]) < 28 &&
        Math.hypot(existing.toPt[0] - toPt[0], existing.toPt[1] - toPt[1]) < 28;
      const veryClose =
        !isDirectionalArrow &&
        !existing.isDirectional &&
        Math.hypot(existing.cx - targetCenterX, existing.cy - targetCenterY) < 24;
      if (sameLabel || sameDirectional || veryClose) {
        cancelRecordTimers(existing);
        existing.nodes.forEach((n) => n.remove());
        activeAnnotations.splice(i, 1);
      }
    }

    // Word-wrap note text cleanly & compute a non-overlapping label spot FIRST
    const noteText = String(payload.note || "").trim();
    const hasStep = payload.step !== undefined && payload.step !== null;
    const words = noteText ? noteText.split(/\s+/) : [];
    const lines = [];
    let curLine = "";
    for (const word of words) {
      if ((curLine + " " + word).trim().length > 24 && curLine) {
        lines.push(curLine);
        curLine = word;
      } else {
        curLine = curLine ? `${curLine} ${word}` : word;
      }
    }
    if (curLine) lines.push(curLine);

    const maxChars = lines.reduce((m, l) => Math.max(m, l.length), 0);
    const estW = Math.min(280, Math.max(96, maxChars * 11.2 + (hasStep ? 38 : 16)));
    const estH = Math.max(30, lines.length * 25 + 8);

    const fromZone = isDirectionalArrow ? { x: fromPt[0] - 32, y: fromPt[1] - 32, w: 64, h: 64 } : null;
    const toZone = isDirectionalArrow ? { x: toPt[0] - 32, y: toPt[1] - 32, w: 64, h: 64 } : null;

    let labelSpot = null;
    if (noteText || hasStep) {
      if (isDirectionalArrow) {
        labelSpot = findDirectionalLabelSpot(
          directionalCurve.midX,
          directionalCurve.midY,
          directionalCurve.nx,
          directionalCurve.ny,
          directionalCurve.side,
          fromZone,
          toZone,
          estW,
          estH,
          w,
          h
        );
      } else {
        labelSpot = findFreeLabelSpot(anchorX, anchorY, anchorW, anchorH, estW, estH, w, h);
      }
    }

    const svgNS = "http://www.w3.org/2000/svg";
    const svgGroup = document.createElementNS(svgNS, "g");
    svgGroup.setAttribute("class", "strata-anno-stroke-group");
    let pathD = "";
    let singleArrowData = null;
    let strokeWidth = 3.2;

    const createdNodes = [];
    if (isDirectionalArrow) {
      renderDirectionalArrow(svgGroup, fromPt[0], fromPt[1], toPt[0], toPt[1], directionalCurve, strokeColor);
      annoSvgEl.appendChild(svgGroup);
      createdNodes.push(svgGroup);
    } else {
      if (shape === "freehand" && pts && pts.length >= 2) {
        pathD = smoothSvgPath(pts);
      } else if (shape === "arrow") {
        // Connect directly from the collision-free label edge to the exact edge of the UI element's rect
        const fromX = labelSpot ? labelSpot.x + labelSpot.w / 2 : targetCenterX + (targetCenterX > w * 0.5 ? -90 : 90);
        const fromY = labelSpot ? labelSpot.y + labelSpot.h / 2 : targetCenterY + (targetCenterY > h * 0.5 ? -60 : 60);
        const tailPt = labelSpot
          ? pointOnRectEdge(labelSpot.x, labelSpot.y, labelSpot.w, labelSpot.h, targetCenterX, targetCenterY)
          : { x: fromX, y: fromY };
        const tipPt = pointOnRectEdge(anchorX, anchorY, anchorW, anchorH, tailPt.x, tailPt.y);
        singleArrowData = buildArrowPath(tailPt.x, tailPt.y, tipPt.x, tipPt.y);
        strokeWidth = 3.4;
      } else if (shape === "underline") {
        const yLine = anchorY + anchorH + 4;
        const x1 = anchorX - 4;
        const x2 = anchorX + anchorW + 4;
        const midY = yLine + 3;
        pathD = `M ${x1.toFixed(1)} ${yLine.toFixed(1)} Q ${((x1 + x2) / 2).toFixed(1)} ${midY.toFixed(1)} ${x2.toFixed(1)} ${(yLine - 1).toFixed(1)}`;
        strokeWidth = 4.2;
      } else if (shape === "circle" || shape === "ellipse") {
        const rx = Math.max(20, anchorW / 2 + 9);
        const ry = Math.max(16, anchorH / 2 + 7);
        pathD = buildSketchCirclePath(targetCenterX, targetCenterY, rx, ry);
      }

      if (singleArrowData) {
        const shaftEl = document.createElementNS(svgNS, "path");
        shaftEl.setAttribute("d", singleArrowData.shaftD);
        shaftEl.setAttribute("fill", "none");
        shaftEl.setAttribute("stroke", strokeColor);
        shaftEl.setAttribute("stroke-width", String(strokeWidth));
        shaftEl.setAttribute("stroke-linecap", "round");
        shaftEl.setAttribute("stroke-linejoin", "round");
        shaftEl.setAttribute("class", "strata-anno-path");
        svgGroup.appendChild(shaftEl);

        const headEl = document.createElementNS(svgNS, "path");
        headEl.setAttribute("d", singleArrowData.headD);
        headEl.setAttribute("fill", strokeColor);
        headEl.setAttribute("stroke", "rgba(17, 17, 16, 0.72)");
        headEl.setAttribute("stroke-width", "1.5");
        headEl.setAttribute("stroke-linejoin", "round");
        headEl.setAttribute("paint-order", "stroke fill");
        headEl.setAttribute("class", "strata-anno-arrowhead");
        headEl.style.transformOrigin = `${singleArrowData.tipX.toFixed(1)}px ${singleArrowData.tipY.toFixed(1)}px`;
        svgGroup.appendChild(headEl);

        annoSvgEl.appendChild(svgGroup);
        animateStrokeDraw(shaftEl);
        createdNodes.push(svgGroup);
      } else if (pathD) {
        const pathEl = document.createElementNS(svgNS, "path");
        pathEl.setAttribute("d", pathD);
        pathEl.setAttribute("fill", "none");
        pathEl.setAttribute("stroke", strokeColor);
        pathEl.setAttribute("stroke-width", String(strokeWidth));
        pathEl.setAttribute("stroke-linecap", "round");
        pathEl.setAttribute("stroke-linejoin", "round");
        pathEl.setAttribute("class", "strata-anno-path");
        svgGroup.appendChild(pathEl);
        annoSvgEl.appendChild(svgGroup);
        animateStrokeDraw(pathEl);
        createdNodes.push(svgGroup);
      } else {
        const box = document.createElement("div");
        box.className = "strata-anno-box";
        box.style.left = `${anchorX - 4}px`;
        box.style.top = `${anchorY - 4}px`;
        box.style.width = `${anchorW + 8}px`;
        box.style.height = `${anchorH + 8}px`;
        box.style.borderColor = strokeColor;
        layer.appendChild(box);
        createdNodes.push(box);
      }
    }

    if (labelSpot && (lines.length || hasStep)) {
      const textGroup = document.createElementNS(svgNS, "g");
      textGroup.setAttribute("class", "strata-anno-text-group");

      const tx = labelSpot.x;
      const ty = labelSpot.y + 21;
      let textStartX = tx;

      if (hasStep) {
        const badgeR = 13;
        const bcx = tx + badgeR;
        const bcy = ty - 7;
        const ringPath = document.createElementNS(svgNS, "path");
        ringPath.setAttribute("d", buildSketchCirclePath(bcx, bcy, badgeR, badgeR));
        ringPath.setAttribute("fill", "rgba(17, 17, 16, 0.72)");
        ringPath.setAttribute("stroke", strokeColor);
        ringPath.setAttribute("stroke-width", "2.2");
        ringPath.setAttribute("stroke-linecap", "round");
        textGroup.appendChild(ringPath);

        const numEl = document.createElementNS(svgNS, "text");
        numEl.setAttribute("x", bcx.toFixed(1));
        numEl.setAttribute("y", (bcy + 5).toFixed(1));
        numEl.setAttribute("text-anchor", "middle");
        numEl.setAttribute("fill", strokeColor);
        numEl.setAttribute("class", "strata-anno-svg-step");
        numEl.textContent = String(payload.step);
        textGroup.appendChild(numEl);
        textStartX = tx + badgeR * 2 + 10;
      }

      if (lines.length) {
        const svgText = document.createElementNS(svgNS, "text");
        svgText.setAttribute("x", textStartX.toFixed(1));
        svgText.setAttribute("y", ty.toFixed(1));
        svgText.setAttribute("fill", strokeColor);
        svgText.setAttribute("class", "strata-anno-svg-text");
        const tilt = activeAnnotations.length % 2 === 0 ? -1.2 : 1.1;
        svgText.setAttribute("transform", `rotate(${tilt} ${textStartX.toFixed(1)} ${ty.toFixed(1)})`);

        lines.forEach((line, idx) => {
          const tspan = document.createElementNS(svgNS, "tspan");
          tspan.setAttribute("x", textStartX.toFixed(1));
          if (idx > 0) tspan.setAttribute("dy", "25");
          tspan.textContent = line;
          svgText.appendChild(tspan);
        });
        textGroup.appendChild(svgText);
      }

      annoSvgEl.appendChild(textGroup);
      createdNodes.push(textGroup);
    }

    const obstacleRects = isDirectionalArrow
      ? [fromZone, toZone]
      : [{ x: anchorX, y: anchorY, w: anchorW, h: anchorH }];

    const record = {
      key: normLabel,
      isDirectional: isDirectionalArrow,
      fromPt,
      toPt,
      cx: targetCenterX,
      cy: targetCenterY,
      labelRect: labelSpot,
      obstacleRects,
      nodes: createdNodes,
      timers: [],
    };
    activeAnnotations.push(record);

    // Persistent by default (duration_ms === 0 stays until user clears!)
    const durMs = Number(payload.duration_ms || 0);
    if (durMs > 0) {
      const leaveTimer = setTimeout(() => {
        createdNodes.forEach((n) => n.classList.add("leaving"));
        const removeTimer = setTimeout(() => {
          createdNodes.forEach((n) => n.remove());
          const idx = activeAnnotations.indexOf(record);
          if (idx >= 0) activeAnnotations.splice(idx, 1);
        }, 240);
        record.timers.push(removeTimer);
      }, durMs);
      record.timers.push(leaveTimer);
    }
  }

  function setSpeed(speed) {
    if (speed === "slow" || speed === "normal" || speed === "fast") {
      cursorSpeed = speed;
    }
  }

  function getState() {
    return {
      visible: cursorState.visible,
      x: Math.round(shown.x * 100) / 100,
      y: Math.round(shown.y * 100) / 100,
      targetX: Math.round(goal.x * 100) / 100,
      targetY: Math.round(goal.y * 100) / 100,
      clicking: cursorState.clicking,
      dragging: cursorState.dragging,
      caption: cursorState.caption,
      clickCount: cursorState.clickCount,
      lastAction: cursorState.lastAction,
      speed: cursorSpeed,
    };
  }

  window.StrataCursor = {
    moveTo,
    clickAt,
    moveToSelector,
    clickSelector,
    navigateToTab,
    mapScreenPoint,
    resolvePayloadPoint,
    handleEvent,
    handleAnnotation,
    clearAnnotations,
    setSpeed,
    hide,
    getState,
  };

  window.addEventListener("strata:cursor", (e) => {
    handleEvent(e && e.detail);
  });

  window.addEventListener("resize", () => {
    syncAnnoViewBox();
    syncDragTetherViewBox();
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ensureDom, { once: true });
  } else {
    ensureDom();
  }
})();

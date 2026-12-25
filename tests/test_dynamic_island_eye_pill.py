"""Regression tests for the Dynamic Island eye pill (Proactive Screen Watch toggle).

Root cause guarded here: the liquid-glass water droplet (StrataLiquidPill SVG layer)
previously had only 3 path slots and only measured the 3 tab segments, so the trailing
eye pill (#diScreenWatchPillBtn) never received the water fill/sheen/shimmer/rim or the
morph animation and instead fell back to a flat CSS background.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_eye_pill_is_fourth_liquid_target_via_node() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not installed in environment")

    liquid_js = (REPO_ROOT / "strata" / "web" / "liquid-pill.js").as_posix()
    island_js = (REPO_ROOT / "strata" / "web" / "dynamic-island.js").as_posix()
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function makeEl(tag) {
  const attrs = {};
  const classes = new Set();
  const children = [];
  const listeners = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: "",
    style: {},
    dataset: {},
    children,
    innerHTML: "",
    textContent: "",
    disabled: false,
    offsetParent: null,
    clientLeft: 0,
    clientTop: 0,
    get offsetWidth() { return el.id === "strataLiquidTrack" ? 500 : 120; },
    get offsetHeight() { return el.id === "strataLiquidTrack" ? 44 : 34; },
    get clientWidth() { return el.id === "strataLiquidTrack" ? 500 : 0; },
    get clientHeight() { return el.id === "strataLiquidTrack" ? 44 : 0; },
    setAttribute(k, v) {
      attrs[k] = String(v);
      if (k === "class") {
        classes.clear();
        String(v).split(/\s+/).filter(Boolean).forEach((c) => classes.add(c));
      }
      if (k === "id") el.id = String(v);
    },
    getAttribute(k) { return attrs[k]; },
    removeAttribute(k) { delete attrs[k]; },
    appendChild(ch) { children.push(ch); ch.parentNode = el; return ch; },
    removeChild(ch) { const i = children.indexOf(ch); if (i >= 0) children.splice(i, 1); },
    remove() { if (el.parentNode) el.parentNode.removeChild(el); },
    contains(node) { return node === el || children.some((c) => c === node || (c.contains && c.contains(node))); },
    get firstChild() { return children[0] || null; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener() {},
    dispatch(type, ev) { (listeners[type] || []).forEach((fn) => fn(ev || { stopPropagation() {}, target: el })); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    closest() { return null; },
    getBoundingClientRect() {
      if (el.id === "strataLiquidTrack") return { left: 0, top: 0, width: 500, height: 44 };
      if (el.id === "diScreenWatchPillBtn") return { left: 387, top: 5, width: 34, height: 34 };
      if (el.dataset && el.dataset.segmentIndex !== undefined) {
        const i = Number(el.dataset.segmentIndex);
        return { left: 5 + i * 126, top: 5, width: 120, height: 34 };
      }
      return { left: 0, top: 0, width: 0, height: 0 };
    },
    classList: {
      add(...xs) { xs.forEach((x) => classes.add(x)); },
      remove(...xs) { xs.forEach((x) => classes.delete(x)); },
      toggle(x, f) {
        if (f === undefined) { classes.has(x) ? classes.delete(x) : classes.add(x); }
        else if (f) classes.add(x);
        else classes.delete(x);
      },
      contains(x) { return classes.has(x); },
    },
    set className(v) { el.setAttribute("class", v); },
    get className() { return Array.from(classes).join(" "); },
  };
  return el;
}

const body = makeEl("body");
const perf = { now: () => 1000 };
const sandbox = {
  console, Math, Number, String, Boolean, Array, Object, Promise, JSON, Date,
  setTimeout: () => 1,
  clearTimeout: () => {},
  requestAnimationFrame: (fn) => { fn(perf.now()); return 1; },
  cancelAnimationFrame: () => {},
  performance: perf,
  fetch: () => Promise.resolve({ ok: false, status: 500, json: async () => ({}) }),
  document: {
    readyState: "complete",
    body,
    documentElement: { clientWidth: 1920, clientHeight: 1080, classList: { contains: () => false } },
    getElementById: (id) => {
      function find(node) {
        if (node.id === id) return node;
        for (const ch of node.children || []) { const r = find(ch); if (r) return r; }
        return null;
      }
      return find(body);
    },
    querySelector: () => null,
    createElement: (tag) => makeEl(tag),
    createElementNS: (_ns, tag) => makeEl(tag),
    addEventListener: () => {},
  },
  window: null,
};
sandbox.window = {
  innerWidth: 1920,
  innerHeight: 1080,
  matchMedia: () => ({ matches: true }), // reduced motion => deterministic synchronous settle
  addEventListener: () => {},
};
sandbox.globalThis = sandbox;

vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox, { filename: "liquid-pill.js" });
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), sandbox, { filename: "dynamic-island.js" });

const island = sandbox.window.StrataIsland;
const liquid = sandbox.window.StrataLiquidPill;
assert(island && typeof island.getState === "function", "StrataIsland API missing");
assert(liquid && typeof liquid.capsulePath === "function", "StrataLiquidPill missing");

const track = sandbox.document.getElementById("strataLiquidTrack");
assert(track, "liquid track missing");
const svg = track.children.find((c) => c.classList.contains("di-liquid-svg"));
assert(svg, "liquid SVG missing");
const slotGroups = svg.children.filter((c) => c.tagName === "G");
assert.strictEqual(slotGroups.length, 4, "Expected 4 liquid path slots (3 segments + eye pill), got " + slotGroups.length);
slotGroups.forEach((g, i) => {
  assert.strictEqual(g.children.length, 4, "Slot " + i + " must contain main/sheen/shimmer/rim paths");
});

const eyeBtn = sandbox.document.getElementById("diScreenWatchPillBtn");
assert(eyeBtn, "eye pill button missing");
const seg0 = track.children.find((c) => c.dataset && c.dataset.segmentIndex === "0");
assert(seg0, "segment 0 missing");

function visibleMainPaths() {
  const out = [];
  function walk(node) {
    if (node.classList && node.classList.contains("di-liquid-main-path") && node.style.display !== "none") out.push(node);
    for (const ch of node.children || []) walk(ch);
  }
  walk(svg);
  return out;
}

const seg0Rect = { x: 5, y: 5, width: 120, height: 34 };
const eyeRect = { x: 387, y: 5, width: 34, height: 34 };

// 1. Boot settles the droplet on the active segment (segment 0)
let mains = visibleMainPaths();
assert.strictEqual(mains.length, 1, "Expected exactly one visible liquid droplet at rest");
assert.strictEqual(mains[0].getAttribute("d"), liquid.capsulePath(seg0Rect));

// 2. Hovering the eye pill flows the water droplet onto it (4th liquid target)
eyeBtn.dispatch("pointerenter");
let st = island.getState();
assert.strictEqual(st.watchPillIndex, 3);
assert.strictEqual(st.hoveredSegmentIndex, 3, "Eye pill hover must register as liquid target 3");
assert.strictEqual(st.visualSegmentIndex, 3, "Droplet must flow onto the eye pill");
assert(eyeBtn.classList.contains("liquid-hover"), "Eye pill must receive liquid-hover styling");
mains = visibleMainPaths();
assert.strictEqual(mains.length, 1);
assert.strictEqual(mains[0].getAttribute("d"), liquid.capsulePath(eyeRect), "Droplet path must match the eye pill capsule");
const backdrop = track.children.find((c) => c.classList.contains("di-backdrop-pill"));
assert(backdrop && backdrop.style.width === "34px", "Backdrop blur capsule must follow the eye pill");
assert(String(backdrop.style.transform).includes("translate3d(387.00px, 5.00px, 0)"), "Backdrop must sit on the eye pill: " + backdrop.style.transform);

// 3. Water morph transition frames between a tab segment and the eye pill are valid
const midFrame = island.sampleTransitionFrame(0, 3, 0.5);
assert(midFrame && Array.isArray(midFrame.paths) && midFrame.paths.length >= 1, "Mid-transition frame must contain liquid paths");
assert(midFrame.paths.every((p) => typeof p === "string" && p.length > 0), "Mid-transition paths must be non-empty SVG data");
const endFrame = island.sampleTransitionFrame(0, 3, 1);
assert.strictEqual(endFrame.paths[0], liquid.capsulePath(eyeRect), "Transition end frame must settle on the eye pill");
const backFrame = island.sampleTransitionFrame(3, 0, 1);
assert.strictEqual(backFrame.paths[0], liquid.capsulePath(seg0Rect), "Transition back to segment 0 must settle correctly");

// 4. Leaving the track returns the droplet to the active segment
island.sampleTransitionFrame(0, 3, 1); // leave droplet on eye pill
track.dispatch("pointerleave");
st = island.getState();
assert.strictEqual(st.hoveredSegmentIndex, null, "pointerleave must clear hover");
assert.strictEqual(st.visualSegmentIndex, 0, "Droplet must flow back to active segment");
assert(!eyeBtn.classList.contains("liquid-hover"), "Eye pill liquid-hover must clear");
mains = visibleMainPaths();
assert.strictEqual(mains[0].getAttribute("d"), liquid.capsulePath(seg0Rect));

console.log("NODE_DYNAMIC_ISLAND_EYE_PILL_LIQUID_OK");
"""
    proc = subprocess.run(
        [node_bin, "-e", script, liquid_js, island_js],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "NODE_DYNAMIC_ISLAND_EYE_PILL_LIQUID_OK" in proc.stdout


def _css_rule(css: str, selector: str) -> str:
    start = css.index(selector + " {")
    end = css.index("}", start)
    return css[start : end + 1]


def test_eye_pill_css_uses_liquid_surface_not_flat_background() -> None:
    overlay_css = (REPO_ROOT / "strata" / "web" / "overlay.css").read_text(encoding="utf-8")

    # Eye pill must not paint its own flat background/border states that would sit on top of the liquid SVG
    assert ".di-pill-icon-btn.active {\n  background:" not in overlay_css
    assert ".di-pill-icon-btn:hover:not(:disabled) {\n  background:" not in overlay_css
    assert ".di-pill-icon-btn.liquid-hover" in overlay_css
    # Same capsule thickness as .di-seg-btn so the shared water capsule matches
    seg_block = _css_rule(overlay_css, ".di-seg-btn")
    pill_block = _css_rule(overlay_css, ".di-pill-icon-btn")
    assert "height: 34px;" in seg_block
    assert "height: 34px;" in pill_block and "width: 34px;" in pill_block
    assert "background: transparent;" in pill_block
    # Reduced-motion contract includes the eye pill
    reduced = overlay_css[overlay_css.index("@media (prefers-reduced-motion: reduce)") :]
    assert ".di-pill-icon-btn," in reduced

    island_js = (REPO_ROOT / "strata" / "web" / "dynamic-island.js").read_text(encoding="utf-8")
    assert "LIQUID_SLOT_COUNT = SEGMENTS.length + 1" in island_js
    assert "WATCH_PILL_IDX" in island_js
    assert "getPillButtons" in island_js

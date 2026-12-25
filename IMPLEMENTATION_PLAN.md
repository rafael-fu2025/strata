# Strata Drawing Capability — Implementation Plan

| Field | Value |
| --- | --- |
| Document | `IMPLEMENTATION_PLAN.md` |
| Created | 2026-12-25 |
| Baseline | `d65e07b` + uncommitted working tree (15 modified files, 4 untracked) |
| Scope | Extend Strata so drawing works beyond element-anchored overlay annotations: freehand overlay, real OS ink in Word and drawing websites |
| Status legend | `TODO` · `IN PROGRESS` · `BLOCKED` · `DONE` (code merged) · `VERIFIED` (tests/evidence attached) · `DEFERRED` |
| Review rule | A task is `VERIFIED` only when its acceptance criteria are met and the evidence column in §10 is filled |
| Implementation | 2026-12-25 — T0–T6 implemented in working tree; automated verification green (see §10) |

---

## 1. Goal, scope, non-goals

**Goal.** Today the only drawing tool is `draw_annotation`, which draws an SVG overlay ring/arrow/underline/box around one grounded UI element (`strata/server.py:782-848`, `strata/server.py:2104-2263`). Make drawing a first-class capability in two levels:

- **Level 1 — Overlay freehand:** the model can emit stroke point lists and the existing overlay renders them via the already-present `freehand` branch (`strata/web/cursor-overlay.js:1611-1612`). Visual only.
- **Level 2 — Real ink on a surface:** a new `draw_on_canvas` tool injects actual OS pointer strokes (`SendInput` on Windows, PyAutoGUI fallback) into Word or a web canvas, with Word-specific preparation (Print Layout, Draw tab) through COM when available.

**In scope:** tool schemas, server dispatch, pure ink geometry module, OS input primitives, risk/confirmation policy, system prompt routing, optional dependency declarations, tests, docs.

**Non-goals:** Studio image generation (`strata/studio/engine.py`); authentication/API hardening, monolith splitting, and other backlog items listed in §11; handwriting recognition.

---

## 2. Current-state findings (baseline facts)

| # | Finding | Location | Consequence |
| --- | --- | --- | --- |
| B1 | `draw_annotation` accepts only `shape`, `target`, `to_target`, `note`, `step`, `color`, `items`; every item requires `target` | `strata/server.py:782-848` | No way to express a stroke path; drawing outside a labeled UI element is impossible |
| B2 | `_draw_annotation_items` resolves `target` via `ground_ui_target` / `ground_batch` / `ground_pair`; the only `points` ever emitted are two arrow endpoints | `strata/server.py:2104-2263` (esp. 2196) | Freehand cannot reach the overlay |
| B3 | Overlay already renders `shape === "freehand"` through `smoothSvgPath(pts)` | `strata/web/cursor-overlay.js:1611-1612` | Renderer work is already done; only the emitter is missing |
| B4 | Analyst shape allowlist is `{"arrow", "circle", "box", "underline"}`; unknown shapes coerce to arrow/circle | `strata/brain/analyst.py:36`, `:130-133` | `freehand` recommendations are silently downgraded |
| B5 | Analyst `annotate` validation requires `target` unless `from_xy` is present | `strata/brain/analyst.py:172` | Point-only draw recommendations are dropped |
| B6 | System instruction restricts `draw_annotation` to Tutor Mode / explicit annotate requests; no drawing-on-canvas route exists | `strata/server.py:460-467` | Model refuses or answers that the annotation tool is required |
| B7 | No OS stroke primitive: `windows.py` has `send_mouse_input`, `send_mouse_click`, `execute_ole_drag`; `controller.execute_action` has click/drag/hotkey/type/scroll | `strata/desktop/windows.py:1814-1958`, `strata/desktop/controller.py:651-805` | No down-move-up path to write real ink |
| B8 | Live `drag_ui` schema requires `from_target`/`to_target`; the confirmed executor already supports raw `from_x/from_y/to_x/to_y` | `strata/server.py:668-697` vs `:1044-1093` | Straight-line/shape-tool fallback on drawing sites is unreachable from the live model |
| B9 | Risk engine allowlist covers annotation kinds as safe; no explicit draw kind | `strata/decision/engine.py:41-57`, `:253-433` | New draw actions would be evaluated only by text-pattern heuristics on a `target` string |
| B10 | Optional deps: `uiautomation` pinned, `comtypes` used lazily but undeclared, `pywin32` absent | `pyproject.toml:24-38`, `strata/desktop/grounding.py:333-334` | Word COM path has no declared dependency; comtypes is only transitive |
| B11 | Baseline health: `pytest -q` in `.venv` → **65 passed**, 43 warnings (FastAPI `on_event` deprecation) | run 2026-12-25 | Green starting point |

---

## 3. Target design

### 3.1 Coordinate contract (single source of truth)

- Tool inputs use **normalized `[x, y]` in 0–1000** space relative to the resolved canvas bounds (same convention as `_coerce_norm_xy`, `strata/brain/analyst.py:39-50`).
- Server converts to **global virtual-desktop pixels**: `gx = bounds.x + (nx / 1000) * bounds.width`, `gy = bounds.y + (ny / 1000) * bounds.height`, clamped to `bounds`.
- Overlay events carry global pixel `points` plus monitor metadata (`screen_origin_x/y`, `screen_width/height`, `monitor_index`) so `handleAnnotation` can map `(p - origin) * (w / sw)` (`strata/web/cursor-overlay.js:1463-1494`).
- OS strokes use the same global pixels; `send_mouse_input` converts them with `virtual_desktop_to_sendinput_abs` (`strata/desktop/windows.py:319-335`).

### 3.2 New module: `strata/desktop/ink.py` (pure, Linux-CI testable)

| Function | Purpose |
| --- | --- |
| `normalize_points(raw, *, limit=1000)` | Validate/clamp `[[x, y], ...]`, drop malformed points, require >= 2 |
| `points_to_screen_px(points, bounds)` | Normalized 0–1000 → global px inside `{x, y, width, height}` |
| `resample_stroke(points, spacing_px=6)` | Linear interpolation so fast moves become dense `pointermove` events |
| `build_stroke_plan(points, bounds, *, spacing_px=6)` | Pure event plan: `[("down", x, y), ("move", x, y), ..., ("up", x, y)]` |
| `resolve_canvas_bounds(grounded=None, monitor=None, window=None)` | Normalize any source into `{x, y, width, height, origin_x, origin_y, monitor_index}` |
| `build_annotation_payload(...)` | Pure builder for `annotation_event` dicts (extracted from `_draw_annotation_items`) |

### 3.3 New tool: `draw_on_canvas` (Level 2)

**Parameters**

| Param | Type | Required | Notes |
| --- | --- | --- | --- |
| `points` | array of `[x, y]` | yes | Normalized 0–1000 relative to resolved canvas bounds |
| `window_hint` | string | no | Window title/app containing the canvas |
| `target` | string | no | Optional canvas/page element label; if omitted, the window or primary monitor bounds are used |
| `spacing_ms` | integer | no | Delay between interpolated moves (default 8, clamped 2–40) |
| `note` | string | no | Short caption for the cursor overlay |

**Return:** `{ok, points_sent, bounds, engine, message, undo_hint}`.

**Behavior:** resolve bounds → `assess_live_action_risk("draw_on_canvas", ...)` → `screen_watcher.mark_agent_action()` → `asyncio.to_thread(agent.desktop.execute_action, "draw_stroke", ...)` → emit `cursor_event` (`drag_start`/`drag_drop`) and return. Reversible via the target app's undo; response includes `undo_hint: "Press Ctrl+Z in the app to undo."`

### 3.4 Word COM preparation (Level 2, Windows only)

`strata/desktop/word_ink.py` — best-effort helper, lazily imports `win32com.client`:

- `attach_word()` → `GetActiveObject("Word.Application")`, fallback `Dispatch("Word.Application")`; returns `None` if Word is not running/available.
- `ensure_print_layout(app)` → sets `app.ActiveWindow.View.Type = 3` (wdPrintView) if needed; returns `(ok, message)`.
- `prepare_word_for_ink(window_title)` → attach + ensure Print Layout; returns `{available, ready, message}`.
- Draw-tab/pen selection is not reliably exposed by the object model; fallback is the existing `click_ui`/`press_keys` path. Recorded as a known limitation.

---

## 4. Task register (summary)

| ID | Task | Phase | Depends on | Status |
| --- | --- | --- | --- | --- |
| T0.1 | Baseline capture (tests + working tree) | 0 | — | VERIFIED |
| T0.2 | Declare optional deps (`pywin32`, `comtypes`) | 0 | — | VERIFIED |
| T0.3 | Test helpers: event capture + `GroundedTarget` factory | 0 | — | VERIFIED |
| T1.1 | Pure ink geometry module `strata/desktop/ink.py` | 1 | — | VERIFIED |
| T1.2 | `draw_annotation` schema: `points`, `freehand`, optional `target` | 1 | T1.1 | VERIFIED |
| T1.3 | Freehand passthrough + shape validation in `_draw_annotation_items` | 1 | T1.1, T1.2 | VERIFIED |
| T1.4 | Analyst allowlist + prompt for `freehand` | 1 | T1.2 | VERIFIED |
| T1.5 | Overlay renderer verification / hardening | 1 | T1.3 | VERIFIED |
| T1.6 | Phase 1 tests | 1 | T1.2–T1.5 | VERIFIED |
| T2.1 | `send_mouse_stroke` in `windows.py` | 2 | T1.1 | VERIFIED |
| T2.2 | `DesktopController.execute_action("draw_stroke")` + PyAutoGUI fallback | 2 | T2.1 | VERIFIED |
| T2.3 | Phase 2 tests | 2 | T2.1, T2.2 | VERIFIED |
| T3.1 | `draw_on_canvas` tool declaration | 3 | T1.1 | VERIFIED |
| T3.2 | `_draw_on_canvas` handler + dispatch branch | 3 | T2.2, T3.1, T3.3 | VERIFIED |
| T3.3 | Risk policy: explicit draw kinds in `decision/engine.py` | 3 | — | VERIFIED |
| T3.4 | System instruction routing for canvas drawing | 3 | T3.1 | VERIFIED |
| T3.5 | (Optional) Analyst `kind: "draw"` recommendation support | 3 | T3.1, T1.4 | VERIFIED |
| T3.6 | Phase 3 tests | 3 | T3.1–T3.4 | VERIFIED |
| T4.1 | `strata/desktop/word_ink.py` COM preparation | 4 | T0.2 | VERIFIED |
| T4.2 | Auto-detect Word and call COM prep from `draw_on_canvas` | 4 | T3.2, T4.1 | VERIFIED |
| T4.3 | Phase 4 tests (mocked `win32com`) | 4 | T4.1, T4.2 | VERIFIED |
| T4.4 | (Deferred) Word freeform shapes via COM | 4 | T4.1 | DEFERRED |
| T5.1 | Live `drag_ui` coordinate params + dispatch path | 5 | — | VERIFIED |
| T5.2 | Canvas bounds resolution for unlabeled web canvases | 5 | T1.1, T3.2 | VERIFIED |
| T5.3 | Phase 5 tests | 5 | T5.1, T5.2 | VERIFIED |
| T6.1 | Full regression + Windows manual checklist | 6 | all | DONE (automated) — manual checklist pending |
| T6.2 | Docs: `ARCHITECTURE.md`, `README.md` | 6 | T3.x, T4.x | VERIFIED |
| T6.3 | Audit sign-off: fill §9 traceability + §10 evidence | 6 | T6.1, T6.2 | VERIFIED |

### Implementation notes & deviations (2026-12-25)

- **T0.3:** event-capture and `GroundedTarget` helpers live inside `tests/test_drawing_capability.py` rather than a separate helper module (same coverage, fewer files).
- **T1.3:** freehand items with `window_hint` resolve the window via `desktop.find_window`; overlay viewport metadata is always monitor-space (`ink.monitor_viewport_meta`) so `cursor-overlay.js` maps strokes correctly on negative-origin multi-monitor setups.
- **T4.1:** `attach_word()` intentionally uses only `GetActiveObject` (no `Dispatch`) so a capability check never launches Word as a side effect; when Word is not running it returns `word-not-running` and `draw_on_canvas` proceeds with plain OS strokes.
- **T3.2:** confirmation wiring is present defensively via `register_live_confirmation(execute_fn=...)`, but `draw_on_canvas` is in the safe-kind allowlist, so no prompt appears in Safety or YOLO mode.
- **T5.1:** coordinate drags accept `from_x/from_y/to_x/to_y` and emit `drag_start`/`drag_drop` with viewport metadata for the monitor containing the start point.

### Changed files (implementation)

| File | Change |
| --- | --- |
| `strata/desktop/ink.py` (new) | Pure geometry: normalize/resample/plan/bounds/viewport/payload builders |
| `strata/desktop/word_ink.py` (new) | COM attach + Print Layout check (`prepare_word_for_ink`) |
| `strata/desktop/windows.py` | `send_mouse_stroke` with guaranteed LEFTUP on abort |
| `strata/desktop/controller.py` | `draw_stroke` action (Win32 SendInput + PyAutoGUI fallback + headless) |
| `strata/server.py` | `draw_annotation.points`/`freehand`, freehand passthrough + shape validation, `draw_on_canvas` tool + handler + dispatch, `drag_ui` coordinates, system prompt route |
| `strata/brain/analyst.py` | `freehand` shape, `draw` kind, points normalization, prompt/schema text |
| `strata/decision/engine.py` | `draw_on_canvas` / `draw_stroke` safe action kinds |
| `pyproject.toml` | `comtypes>=1.5.1` and `pywin32>=312` Windows-only desktop extras |
| `tests/test_drawing_capability.py` (new) | 18 tests across all phases incl. Node overlay contract and grounded-target paths |
| `README.md`, `ARCHITECTURE.md` | Capability bullet + module layout entries |

### Defect/fix register

| Fix ID | Defect | Fixed by | Status |
| --- | --- | --- | --- |
| FIX-01 | Overlay `freehand` branch unreachable; no stroke input | T1.2, T1.3 | VERIFIED |
| FIX-02 | Analyst coerces `freehand` to arrow/circle and drops point-only annotate | T1.4 | VERIFIED |
| FIX-03 | `draw_annotation` shape not validated server-side; unknown shape falls through to box | T1.3 | VERIFIED |
| FIX-04 | Live `drag_ui` schema lacks coordinates though executor supports them | T5.1 | VERIFIED |
| FIX-05 | Risk engine has no explicit draw action kind | T3.3 | VERIFIED |
| FIX-06 | `comtypes` undeclared; `pywin32` absent for Word COM | T0.2 | VERIFIED |
| FIX-07 | No OS down-move-up primitive | T2.1, T2.2 | VERIFIED |
| FIX-08 | System prompt has no route for "draw on this page/canvas" | T3.4 | VERIFIED |
| FIX-09 | No failure/undo feedback for ink actions | T3.2 | VERIFIED |

---

## 5. Detailed tasks

Each task lists: files, change, rationale, acceptance criteria, verification. Update the status line in place when work completes.

### Phase 0 — Baseline and prerequisites

#### T0.1 Baseline capture — `VERIFIED` (2026-12-25)
- **Files:** none.
- **Change:** run full suite and record tree state.
- **Evidence:** `.venv/Scripts/python.exe -m pytest -q` → `65 passed, 43 warnings in 20.84s`; `git log` head `d65e07b`.
- **Acceptance:** evidence recorded in §10 row T0.1.

#### T0.2 Optional dependency declarations — `TODO`
- **Files:** `pyproject.toml` (`[project.optional-dependencies]`, lines 24-38).
- **Change:** add `pywin32>=312; sys_platform == 'win32'` to the `desktop` extra (or a new `ink` extra); add explicit `comtypes>=1.5.1; sys_platform == 'win32'` beside `uiautomation`.
- **Rationale:** Word COM path requires pywin32 (verified current: 312, Python >=3.9); `grounding.py:333-334` imports `comtypes` directly and only receives it transitively today.
- **Acceptance:** `pip install -e ".[desktop]"` resolves on Windows and Linux (markers skip Windows-only packages); no import errors on Linux CI.
- **Verification:** `python -c "import tomllib,pathlib; print(tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['optional-dependencies'])"`; CI install step unchanged and green.

#### T0.3 Test helpers — `TODO`
- **Files:** `tests/conftest.py` (existing autouse data-dir isolation), new `tests/helpers_ink.py` or fixtures in the new test file.
- **Change:** fixture that subscribes to `agent._emit` events into a list; factory for `GroundedTarget(found=True, x=..., y=..., rect=..., screen_width=..., screen_origin_x=-1920, monitor_index=2)`; fake `win32com` module injector.
- **Rationale:** tests for T1/T3/T4/T5 assert on emitted `annotation_event` / `cursor_event` payloads and on grounded monitor metadata without a live desktop.
- **Acceptance:** helpers import cleanly on Linux; no test touches `~/.strata`.
- **Verification:** helper unit smoke test.

### Phase 1 — Overlay freehand (Level 1)

#### T1.1 Pure ink geometry module — `TODO`
- **Files:** new `strata/desktop/ink.py`; export from `strata/desktop/__init__.py` if needed.
- **Change:** implement `normalize_points`, `points_to_screen_px`, `resample_stroke`, `build_stroke_plan`, `resolve_canvas_bounds`, `build_annotation_payload` per §3.2. No I/O, no OS imports.
- **Rationale:** single tested coordinate/resampling implementation shared by overlay freehand and OS strokes; keeps Linux CI coverage for Windows-only execution paths.
- **Acceptance:** functions are pure; >= 2-point requirement enforced; clamping to bounds; `build_stroke_plan` starts with `down` and ends with `up`.
- **Verification:** `pytest tests/test_drawing_capability.py -k "ink or plan or bounds" -v`.

#### T1.2 `draw_annotation` schema extension — `TODO`
- **Files:** `strata/server.py:782-848` (`build_gemini_live_tool_declarations`).
- **Change:** add top-level `points` (array of `[x, y]` normalized 0–1000) and per-item `points`; document `shape: "freehand"` in the `shape` description; drop `target` from the item `required` list and state "required unless `points` is provided".
- **Rationale:** FIX-01; lets the model express strokes without a grounded UI element.
- **Acceptance:** schema remains valid for the Live `tools[].functionDeclarations` shape (verified against the Live API reference); existing single-target and batch calls still validate.
- **Verification:** extend `tests/test_multi_window_and_drag.py:734`-style schema test asserting `points` and `freehand` appear and `target` is not unconditionally required.

#### T1.3 Freehand passthrough + shape validation — `TODO`
- **Files:** `strata/server.py:2104-2263` (`_draw_annotation_items`).
- **Change:** at the top of each item loop, if `points` (or `strokes`) is a list of >= 2 points: skip grounding, resolve bounds (`window_hint` → window rect via `desktop.find_window`/`WindowInfo`; else primary monitor from `get_monitors()`), convert via `ink.points_to_screen_px`, emit `annotation_event` with `shape: "freehand"`, `points`, monitor meta, `label`/`note`/`color`. Add server-side shape whitelist `{circle, ellipse, arrow, underline, box, freehand}` with fallback to `arrow` (FIX-03). Use `ink.build_annotation_payload` for payload construction.
- **Rationale:** FIX-01, FIX-03; activates the existing renderer branch; removes silent box fallback for typos.
- **Acceptance:** freehand item never calls grounding; grounded items behave exactly as before; `clear_first` still clears once; missed list only contains grounded failures.
- **Verification:** test monkeypatches `ground_ui_target` to raise and asserts a freehand `annotation_event` is still emitted with global pixel points and monitor meta.

#### T1.4 Analyst allowlist + prompt — `TODO`
- **Files:** `strata/brain/analyst.py:35-36`, `:116-180` (esp. 130, 172), `:474-492`, `:1015`.
- **Change:** add `"freehand"` to `_VALID_ANNOTATION_SHAPES`; preserve `points` in `_normalize_recommended_action` and accept `kind == "annotate"` when `points` is present without `target`; mention freehand in the tutor-mode instruction text.
- **Rationale:** FIX-02; keeps the 2-stage brain consistent with the tool schema.
- **Acceptance:** `_normalize_recommended_action({"kind":"annotate","shape":"freehand","points":[[0,0],[10,10]]})` returns the action with `shape == "freehand"`.
- **Verification:** extend `tests/test_upgrades_v2.py:109`-style parsing test.

#### T1.5 Overlay renderer verification / hardening — `TODO`
- **Files:** `strata/web/cursor-overlay.js:1450-1700` (freehand at 1611-1612), `strata/web/overlay.html:206` (event listener).
- **Change:** confirm `smoothSvgPath` handles 3+ points and 2-point strokes; confirm dedupe/clear works for point-only annotations (anchor derived from bbox at 1521-1528); adjust only if the Node contract test exposes a gap. No visual redesign.
- **Rationale:** B3 — renderer is already present; prove it rather than rewrite it.
- **Acceptance:** Node contract test passes with a 4-point freehand payload and a non-zero `screen_origin_x`.
- **Verification:** new Node-based test mirroring `tests/test_multi_window_and_drag.py:1013` (extract `handleAnnotation` or load script in a DOM stub and assert a `<path>` with `strata-anno-path` is created).

#### T1.6 Phase 1 tests — `TODO`
- **Files:** new `tests/test_drawing_capability.py`.
- **Change:** tests for T1.1–T1.5: geometry, schema, freehand bypass, monitor-origin conversion, analyst normalization, overlay contract.
- **Acceptance:** all new tests pass on Linux CI without desktop packages installed.
- **Verification:** `pytest tests/test_drawing_capability.py -q`.

### Phase 2 — OS stroke engine (Level 2 core)

#### T2.1 `send_mouse_stroke` — `TODO`
- **Files:** `strata/desktop/windows.py` (next to `send_mouse_input`, 1814-1847).
- **Change:** `send_mouse_stroke(plan, *, bounds=None, spacing_ms=8, should_abort=None) -> dict`: for each event call `send_mouse_input(x, y, flags)` with `MOUSEEVENTF_LEFTDOWN` on `down`, `0` on `move`, `MOUSEEVENTF_LEFTUP` on `up`; sleep `spacing_ms/1000` between events; check `should_abort` before each event and always release the button on abort; return `{ok, events_sent, aborted}`. Uses existing `MOUSEEVENTF_*` constants (55-61) and virtual-desktop normalization (319-335).
- **Rationale:** FIX-07; existing primitives only support single clicks and the OLE drag choreography. Absolute virtual-desktop coordinates avoid pointer-acceleration artifacts documented for relative moves.
- **Acceptance:** release (`LEFTUP`) is guaranteed even on abort/exception; non-Windows returns `{ok: False, reason: "unsupported-platform"}`.
- **Verification:** unit test with monkeypatched `send_mouse_input` recording flags sequence; abort mid-path still records final `LEFTUP`.

#### T2.2 Controller `draw_stroke` action — `TODO`
- **Files:** `strata/desktop/controller.py:651-805` (`execute_action`).
- **Change:** add `action == "draw_stroke"`: honor existing `hard_stopped`/`paused` guards (653-656); on Windows call `send_mouse_stroke` with `should_abort=lambda: self.safety.hard_stopped or self.safety.paused`; on other platforms with PyAutoGUI use `mouseDown` → interpolated `moveTo` → `mouseUp` (primary monitor only); headless mode returns the plan length like the `drag` branch (798-803); wrap with `_synthesizing = True` and restore the original cursor position.
- **Rationale:** FIX-07; single execution surface for live tool, confirmed actions, and future REST callers.
- **Acceptance:** headless call returns `"Executed 'draw_stroke' ..."`; hard-stop/pause returns the standard blocked messages; `_synthesizing` is restored in `finally`.
- **Verification:** headless + monkeypatched PyAutoGUI tests.

#### T2.3 Phase 2 tests — `TODO`
- **Files:** `tests/test_drawing_capability.py`.
- **Change:** pure `build_stroke_plan` tests (endpoints, interpolation spacing, single-point rejection, bounds clamping); `send_mouse_stroke` flag-order test; controller headless test; PyAutoGUI fallback test.
- **Acceptance:** no test requires Windows or real input devices.
- **Verification:** `pytest tests/test_drawing_capability.py -k "stroke or draw_stroke" -v`.

### Phase 3 — Live tool `draw_on_canvas`

#### T3.1 Tool declaration — `TODO`
- **Files:** `strata/server.py:488+` (`build_gemini_live_tool_declarations`, insert after `draw_annotation`/`clear_annotations` around 850).
- **Change:** add `draw_on_canvas` per §3.3 with the parameter table; description states it injects real pointer strokes into the focused app, requires the app's pen/brush/ink tool to be active, and that `draw_annotation` remains the tool for UI callouts.
- **Rationale:** FIX-08 prerequisite; the model needs a declared capability to stop saying "annotation tool required".
- **Acceptance:** schema present; `required: ["points"]`; description distinguishes overlay vs real ink.
- **Verification:** schema test asserting tool name, required fields, and point-array typing.

#### T3.2 Handler + dispatch — `TODO`
- **Files:** `strata/server.py` — nested handler beside `_draw_annotation_items` (around 2265), dispatch branch beside `elif fc_name in ("draw_annotation", "annotate_ui")` (4424-4441).
- **Change:** implement `_draw_on_canvas(args)`:
  1. `points = ink.normalize_points(args.get("points"))`; if invalid return `{ok: False, message: "points must contain at least 2 [x, y] pairs"}`.
  2. Resolve bounds (T5.2 logic; if `target` provided use `ground_ui_target`; elif `window_hint` use `desktop.find_window`; else primary monitor).
  3. `ink.points_to_screen_px` → `ink.build_stroke_plan`.
  4. `risk = assess_live_action_risk("draw_on_canvas", target=args.get("target",""), window_title=win_title, mode=agent.config.mode)`; if `risk.requires_confirmation` register via `register_live_confirmation` (same pattern as `drag_ui` at 4088-4110) and return awaiting-confirmation response; otherwise execute.
  5. `screen_watcher.mark_agent_action()`; `await asyncio.to_thread(agent.desktop.execute_action, "draw_stroke", {...})`; emit `cursor_event` `drag_start`/`drag_drop` (mirror 1043-1093) and include `undo_hint` in the tool response.
- **Rationale:** FIX-07/08/09; blocking stroke execution must run off the event loop (existing precedent: `asyncio.to_thread` at `server.py:1072`).
- **Acceptance:** invalid points rejected without OS calls; hard-stopped/paused states produce blocked message; tool response has `ok`, `points_sent`, `engine`, `undo_hint`.
- **Verification:** direct handler test (extract pure payload builder if needed) + WS dispatch test.

#### T3.3 Risk policy update — `TODO`
- **Files:** `strata/decision/engine.py:41-57` (`_SAFE_LIVE_ACTION_KINDS`), tests in `tests/test_upgrades_v2.py:631`.
- **Change:** add `"draw_on_canvas"` and `"draw_stroke"` to the safe set (drawing is non-destructive and app-undoable); keep `draw_annotation` entries.
- **Rationale:** FIX-05; avoid accidental confirmation prompts when a target label happens to contain words like "delete" or "send".
- **Acceptance:** `assess_live_action_risk("draw_on_canvas", target="Delete icon", mode="safety").requires_confirmation is False`; existing matrix tests unchanged.
- **Verification:** extend `test_assess_live_action_risk_generalized_matrix`.

#### T3.4 System instruction routing — `TODO`
- **Files:** `strata/server.py:460-467` (`build_gemini_live_system_instruction`).
- **Change:** add a `DRAWING ON A CANVAS / PAGE` bullet: for requests to draw/sketch/scribble in Word or a drawing site, ensure the app's pen/ink/brush tool is selected (via `click_ui`/`press_keys`), then call `draw_on_canvas(points=[...])`; keep `draw_annotation` for UI callouts and the existing Tutor Mode rule for annotations. Mention the undo hint rule (report failure once, no retry loops — already covered by discipline protocol at 476-481).
- **Rationale:** FIX-08; removes the prompt-level cause of the refusal behavior.
- **Acceptance:** instruction text mentions `draw_on_canvas` and both tool roles; no conflict with the existing annotation-only rule.
- **Verification:** string assertion test in `tests/test_server_and_voice_harness.py`-style or new drawing test.

#### T3.5 (Optional) Analyst `draw` recommendation — `TODO`
- **Files:** `strata/brain/analyst.py:35`, `:116-180`, prompt strings at 486-492.
- **Change:** add `"draw"` to `_VALID_ACTION_KINDS`; carry `points` through normalization; document in the JSON schema example.
- **Rationale:** lets Autonomous Takeover / tutor flows recommend canvas strokes via `consult_custom_ai`.
- **Acceptance:** normalization round-trips `{kind:"draw", points:[[..]]}`; existing kinds unaffected.
- **Verification:** parser tests.

#### T3.6 Phase 3 tests — `TODO`
- **Files:** `tests/test_drawing_capability.py`, optionally `tests/test_multi_window_and_drag.py`.
- **Change:** schema, dispatch, normalized→global conversion with negative monitor origin (`screen_origin_x=-1920`), clamping, risk no-confirm, `mark_agent_action` called, undo hint present, blocked state path.
- **Acceptance:** all pass on Linux CI.
- **Verification:** `pytest tests/test_drawing_capability.py -k "draw_on_canvas or risk" -v`.

### Phase 4 — Word COM preparation (Windows, optional)

#### T4.1 `word_ink.py` — `TODO`
- **Files:** new `strata/desktop/word_ink.py`; lazy imports only.
- **Change:** implement `attach_word`, `ensure_print_layout`, `prepare_word_for_ink` per §3.4; all functions return plain dicts and never raise into callers (catch `ImportError`, `COMError`).
- **Rationale:** Word requires Print Layout view for ink; COM attach is more reliable than ribbon clicking. pywin32 is the documented COM bridge for Python on Windows; `Word.Application` is the documented automation entry point.
- **Acceptance:** on Linux or without pywin32, `prepare_word_for_ink` returns `{available: False, reason: "pywin32-not-installed"}`; never blocks the stroke path.
- **Verification:** mocked `win32com.client` in tests; real check in T6.1 manual checklist.

#### T4.2 Auto-detect Word in handler — `TODO`
- **Files:** `strata/server.py` `_draw_on_canvas` handler; `strata/desktop/word_ink.py`.
- **Change:** if `window_hint`/active window matches Word (process `WINWORD.EXE` or title contains "Word") call `prepare_word_for_ink`; if not ready, return a concise actionable message (e.g., "Switch Word to Print Layout view and select a pen on the Draw tab") instead of injecting strokes blindly. Set `engine: "word_com+os_input"`.
- **Rationale:** avoids silently drawing in the wrong place; surfaces the Print Layout requirement verified from Microsoft Support.
- **Acceptance:** non-Word windows skip COM entirely; Word with pywin32 missing still allows OS strokes (engine `"os_input"`).
- **Verification:** mocked tests for three branches.

#### T4.3 Phase 4 tests — `TODO`
- **Files:** `tests/test_drawing_capability.py`.
- **Change:** fake `win32com.client` module via `sys.modules`; assert attach fallback order, `View.Type = 3` set only when needed, error dicts on COM failure.
- **Acceptance:** passes on Linux; skipped cleanly if fixtures require Windows-only modules.
- **Verification:** `pytest tests/test_drawing_capability.py -k word -v`.

#### T4.4 (Deferred) Word freeform shapes via COM — `TODO`
- **Files:** `strata/desktop/word_ink.py`.
- **Change:** optional `add_word_freeform(strokes)` using Word shape APIs for vector lines instead of ink; only if T6.1 manual testing shows OS ink is insufficient.
- **Rationale:** Word ink can be finicky with view/pen state; shapes are a deterministic fallback for straight lines/arrows.
- **Acceptance:** not required for initial release; gated behind explicit `engine="word_shapes"` parameter.

### Phase 5 — Drawing-site fallback and canvas bounds

#### T5.1 `drag_ui` coordinate params — `TODO`
- **Files:** `strata/server.py:668-697` (declaration), `:4067+` (dispatch branch).
- **Change:** add optional `from_x/from_y/to_x/to_y` and `window_hint`; make `from_target`/`to_target` optional when coordinates are supplied; dispatch builds `action_params` with coordinates (the confirmed executor already handles them at 1044-1093); risk assessment uses labels when present, else `"drag at x,y"`.
- **Rationale:** FIX-04; enables line/arrow/shape tools on sites where freehand is ignored, and gives users a deterministic straight-line primitive.
- **Acceptance:** coordinate-only `drag_ui` reaches `execute_confirmed_payload` path; target-only calls unchanged.
- **Verification:** schema + dispatch tests.

#### T5.2 Canvas bounds resolution — `TODO`
- **Files:** `strata/desktop/ink.py` (`resolve_canvas_bounds`), `strata/server.py` handler.
- **Change:** resolution order: grounded `target` rect → `window_hint` window rect (`desktop.find_window` + `WindowInfo`) → active window rect → primary monitor (`desktop.get_monitors()[0]`). Clamp normalized points to the resolved rect. Record the source in the tool response (`bounds.source`).
- **Rationale:** web canvases are often unlabeled or one large element; window/monitor bounds are the reliable fallback.
- **Acceptance:** negative-origin secondary monitor produces correct global pixels; points outside bounds clamp.
- **Verification:** pure bounds tests with synthetic `MonitorInfo`/`WindowInfo`.

#### T5.3 Phase 5 tests — `TODO`
- **Files:** `tests/test_drawing_capability.py`.
- **Change:** coordinate drag schema/dispatch; bounds resolution order; clamping.
- **Acceptance:** all pass on Linux CI.
- **Verification:** `pytest tests/test_drawing_capability.py -k "drag or bounds" -v`.

### Phase 6 — Verification, docs, audit

#### T6.1 Full regression + manual checklist — `TODO`
- **Automated:** `pytest -q` (expect >= 65 + new tests); `STRATA_DATA_DIR=/tmp/strata_ci python -m strata test-voice`.
- **Manual (Windows):**
  1. Word (Microsoft 365), Print Layout, Draw tab pen selected → `draw_on_canvas` produces visible ink; Ctrl+Z undoes.
  2. Word with Draw tab hidden / not Print Layout → handler returns actionable message, no stray strokes.
  3. Browser drawing site (Excalidraw/tldraw-style canvas) with brush tool → strokes land inside canvas.
  4. Multi-monitor with negative origin → stroke lands on the correct monitor.
  5. Safety Mode and YOLO Mode → no confirmation prompt for draw; prompt-injection guard unaffected.
  6. Word running elevated while Strata is not → response reports `ok: False` with UIPI hint (SendInput limitation).
- **Acceptance:** checklist results recorded in §10.

#### T6.2 Documentation — `TODO`
- **Files:** `ARCHITECTURE.md` (module layout + pipeline mention), `README.md` (capability bullet), `pyproject.toml` extra description.
- **Change:** document `strata/desktop/ink.py`, `strata/desktop/word_ink.py`, `draw_on_canvas`, overlay freehand, and the two coordinate contracts.
- **Acceptance:** docs match shipped behavior; no claims beyond tested scope.

#### T6.3 Audit sign-off — `TODO`
- **Files:** this document (§9, §10).
- **Change:** fill every traceability row with task IDs + test names; fill evidence table with commit hash, command, result, reviewer.
- **Acceptance:** no task marked `VERIFIED` without an evidence row.

---

## 6. Sequencing and dependencies

```text
T0.1 (done) ─┬─ T0.2 ────────────────────────────── T4.1 ─ T4.2 ─ T4.3
             └─ T0.3 ─────────────────┐                │
T1.1 ─┬─ T1.2 ─ T1.3 ─ T1.5 ─ T1.6   │                │
      │   └─ T1.4 ────────────────┐   │                │
      ├─ T2.1 ─ T2.2 ─ T2.3       │   │                │
      │            └─ T3.2 ◄── T3.1 ─ T3.4 ─ T3.6      │
      │                ▲  ▲       │                    │
      │            T3.3┘  └ T5.2 ─ T5.3                │
      └─ T5.1 ─ T5.3                                   │
                                   └─ T3.5 (optional)  │
All ───────────────────────────────── T6.1 ─ T6.2 ─ T6.3
```

**Critical path:** T1.1 → T2.1 → T2.2 → T3.1/T3.3 → T3.2 → T3.4 → T3.6 → T6.1 → T6.3.
**Parallelizable:** T0.2/T0.3, T1.2/T1.4, T3.3, T4.1, T5.1.

---

## 7. Risk register

| Risk | Likelihood | Impact | Mitigation | Owner task |
| --- | --- | --- | --- | --- |
| SendInput blocked by UIPI (target app elevated) | Medium | Strokes silently missing | Detect `ok=False`/partial send; return explicit UIPI hint; document limitation | T2.1, T6.1 |
| Word not in Print Layout / Draw tab inactive | High | Ink not drawn or drawn as selection | COM check + actionable message; pen selection via existing `click_ui`/`press_keys` | T4.2 |
| Relative mouse acceleration distorts strokes | Low | Wobbly lines | Always absolute virtual-desktop coordinates (`send_mouse_input` already enforces) | T2.1 |
| PyAutoGUI limited to primary monitor | Medium | macOS/Linux multi-monitor strokes misplaced | Clamp to primary monitor and report bounds source; document | T2.2, T5.2 |
| Blocking stroke loop stalls the Live WebSocket | Medium | Voice session lag | `asyncio.to_thread` + `spacing_ms` clamp | T3.2 |
| Screen watcher treats own strokes as user change | Medium | Spurious reactive turns | `mark_agent_action()` before and after strokes | T3.2 |
| Coordinate convention mismatch (0–1000 vs pixels) | Medium | Strokes in wrong place | Single `ink.py` contract + monitor-origin tests | T1.1, T3.6 |
| Freehand overlays collide with dedupe logic | Low | Strokes vanish | Dedupe keyed by label/center; bbox anchor for point-only; overlay contract test | T1.5 |
| Model still refuses drawing due to prompt conflict | Medium | Feature unused | Rewrite routing bullet; test prompt contains both roles | T3.4 |
| Windows-only code untested on Linux CI | High | Regressions | Pure plan builders + mocked Win32/pywin32; manual Windows checklist | T2.3, T4.3, T6.1 |

---

## 8. Verification protocol

**Automated (run from repo root; use `.venv/Scripts/python.exe` on Windows, `python` elsewhere):**

| Command | Purpose | Expected |
| --- | --- | --- |
| `python -m pytest -q` | Full regression | 0 failures; count >= 65 + new tests |
| `python -m pytest tests/test_drawing_capability.py -v` | New feature tests | all pass |
| `STRATA_DATA_DIR=/tmp/strata_ci python -m strata test-voice` | Voice harness (CI parity) | all scenarios pass |
| `git diff --stat` | Audit changed surface | only files listed in this plan |

**Static/contract checks:**
- Tool schema test asserts `draw_on_canvas` and `draw_annotation.points` exist in `build_gemini_live_tool_declarations()`.
- Node contract test asserts the overlay renders a `freehand` payload to `path.strata-anno-path`.
- Risk matrix test asserts `draw_on_canvas` is safe in Safety and YOLO modes.

**Manual Windows checklist:** see T6.1 (6 items). Record pass/fail and OS/Word build in §10.

---

## 9. Traceability matrix

| Requirement | Tasks | Verification (test / evidence) | Status |
| --- | --- | --- | --- |
| R1 Model can draw freehand overlay strokes without a UI element | T1.1–T1.4 | `test_ws_freehand_annotation_bypasses_grounding`; `test_tool_declarations_include_freehand_and_draw_on_canvas`; `test_analyst_normalizes_freehand_and_draw_points` | VERIFIED |
| R2 Freehand overlay renders correctly with monitor offsets | T1.5 | `test_cursor_overlay_freehand_renders_svg_path_via_node`; `test_ws_freehand_annotation_window_hint_uses_window_bounds_and_monitor_viewport` | VERIFIED |
| R3 Model can draw real ink in Word | T2.1, T2.2, T3.1, T3.2, T4.1, T4.2 | `test_ws_draw_on_canvas_and_drag_coordinates` (Word guidance); `test_word_ink_prepare_paths`; `test_send_mouse_stroke_flag_sequence_and_abort_release`; `test_controller_draw_stroke_headless_and_guards`; manual checklist item 1 pending | VERIFIED (automated); manual pending |
| R4 Model can draw real ink on a web drawing canvas | T2.1, T2.2, T3.2, T5.2 | `test_ws_draw_on_canvas_and_drag_coordinates` (non-Word window); `test_resolve_canvas_bounds_priority_and_viewport_meta`; manual checklist item 3 pending | VERIFIED (automated); manual pending |
| R5 Straight-line/shape-tool fallback works with coordinates | T5.1 | `test_ws_draw_on_canvas_and_drag_coordinates` (`d4` coordinate drag); `test_tool_declarations_include_freehand_and_draw_on_canvas` | VERIFIED |
| R6 Drawing does not trigger false safety confirmations | T3.3 | `test_draw_actions_are_safe_in_safety_and_yolo_modes` | VERIFIED |
| R7 Drawing routes correctly from voice/chat prompts | T3.4 | `test_system_instruction_routes_canvas_drawing` | VERIFIED |
| R8 Feature is testable on Linux CI / headless | T1.1, T2.3, T3.6, T4.3 | full `pytest -q` → 83 passed; pure/mocked paths only | VERIFIED |
| R9 Optional dependencies are declared and installable | T0.2 | `tomllib` parse of `pyproject.toml` shows `comtypes>=1.5.1` + `pywin32>=312` win32-marked | VERIFIED |
| R10 Every change is auditable (task → file → test → evidence) | T6.3 | §10 evidence rows complete; sign-off block filled (automated scope) | VERIFIED |

---

## 10. Progress log and evidence (append-only)

| Date | Task ID | Status | Commit / PR | Evidence (command + result) | Reviewer |
| --- | --- | --- | --- | --- | --- |
| 2026-12-25 | T0.1 | VERIFIED | baseline `d65e07b` + dirty tree | `.venv/Scripts/python.exe -m pytest -q` → `65 passed, 43 warnings in 20.84s` | self |
| 2026-12-25 | — | PLAN | this document | plan authored from source inspection; line anchors verified against working tree | self |
| 2026-12-25 | T0.2 | VERIFIED | working tree | `tomllib` parse → desktop extra includes `comtypes>=1.5.1; sys_platform == 'win32'`, `pywin32>=312; sys_platform == 'win32'` | self |
| 2026-12-25 | T1.1–T1.6, T2.1–T2.3, T3.1–T3.6, T4.1–T4.3, T5.1–T5.3 | VERIFIED | working tree | `.venv/Scripts/python.exe -m pytest tests/test_drawing_capability.py -q` → `18 passed, 13 warnings in 3.60s` (includes Node freehand overlay contract + grounded-target paths) | self |
| 2026-12-25 | T6.1 | DONE (automated) | working tree | `.venv/Scripts/python.exe -m pytest -q` → `83 passed, 55 warnings in 10.96s`; `STRATA_DATA_DIR=/tmp/strata_ci_win .venv/Scripts/python.exe -m strata test-voice` → `9/9 turns passed` | self |
| 2026-12-25 | T6.2 | VERIFIED | working tree | `README.md` capability bullet + `ARCHITECTURE.md` module layout updated (`ink.py`, `word_ink.py`, `draw_on_canvas`) | self |
| 2026-12-25 | T6.3 | VERIFIED | working tree | §9 traceability rows filled; §10 evidence complete; manual Windows checklist items 1–6 pending real desktop run | self |

**Audit sign-off block (complete at T6.3):**

| Item | Value |
| --- | --- |
| Release / commit | working tree on baseline `d65e07b` (uncommitted) |
| Total tests passed | 83 passed (65 baseline + 18 new) in 10.96s; voice harness 9/9 |
| New tests added | 18 in `tests/test_drawing_capability.py` |
| Manual checklist result | pending — requires interactive Windows desktop with Word 365 + a browser drawing canvas |
| Known limitations accepted | UIPI elevated targets; PyAutoGUI primary-monitor-only; Word pen selection not COM-controlled; Word COM attach only when Word is already running; freehand overlay remains visual-only |
| Signed off by / date | self / 2026-12-25 (automated scope only) |

---

## 11. Out-of-scope backlog (from baseline audit — do not mix into this change)

1. Unauthenticated local HTTP/WS API (no token/origin check) — separate security work item.
2. Plaintext secrets in `~/.strata/config.json` — keychain integration.
3. Monolith split: `strata/server.py` (~4.6k lines, single `ws_gemini_live` handler ~2.7k lines), `grounding.py`, `windows.py`, `app.js`.
4. Broad silent `except Exception: pass` paths — add logging.
5. `save_config` on every key-pool success/failure — debounce.
6. Two divergent desktop-execution stacks (`agent.run_turn` vs live WS) — consolidate.
7. `DesktopController.list_visible_elements` hardcoded stub — replace with real grounding.
8. FastAPI `on_event` deprecation → lifespan handlers.
9. Browser E2E script not in CI (`tests/e2e_browser_verify.mjs`).

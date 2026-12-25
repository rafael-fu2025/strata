import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const BASE_URL = process.env.STRATA_BASE_URL || "http://127.0.0.1:7742";
const CHROME_PATH =
  process.env.CHROME_PATH || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const FOLIO_CURSOR_PATH = "M5.5 5.5l3.9 11.7 2.2-5.6 5.6-2.2-11.7-3.9z";

function logStep(label, detail = "") {
  const suffix = detail ? ` — ${detail}` : "";
  console.log(`[E2E] ${label}${suffix}`);
}

function rectsOverlap(a, b, tolerance = 1) {
  return !(
    a.right <= b.left + tolerance ||
    a.left >= b.right - tolerance ||
    a.bottom <= b.top + tolerance ||
    a.top >= b.bottom - tolerance
  );
}

async function apiJson(page, pathOrUrl, options = {}) {
  return page.evaluate(
    async ({ url, opts }) => {
      const resp = await fetch(url, {
        headers: { "Content-Type": "application/json" },
        ...opts,
      });
      const text = await resp.text();
      let body = null;
      try {
        body = JSON.parse(text);
      } catch {
        body = text;
      }
      return { status: resp.status, ok: resp.ok, body };
    },
    { url: pathOrUrl, opts: options }
  );
}

async function selectStrataOption(page, mountSelector, matchText) {
  const trigger = page.locator(`${mountSelector} .st-select-trigger`);
  await trigger.waitFor({ state: "visible", timeout: 8000 });
  await trigger.click();

  const popover = page.locator(`${mountSelector} .st-select-popover`);
  await popover.waitFor({ state: "visible", timeout: 5000 });

  const options = popover.locator(".st-select-option");
  const count = await options.count();
  assert(count > 0, `No options found in ${mountSelector}`);

  const needle = matchText.toLowerCase();
  for (let i = 0; i < count; i++) {
    const opt = options.nth(i);
    const txt = (await opt.innerText()).trim().toLowerCase();
    if (txt.includes(needle)) {
      await opt.click();
      return;
    }
  }
  throw new Error(`Option matching "${matchText}" not found in ${mountSelector}`);
}

async function getStrataSelectLabels(page, mountSelector) {
  return page.evaluate((sel) => {
    const mount = document.querySelector(sel);
    if (!mount) return [];
    return Array.from(mount.querySelectorAll(".st-select-option")).map((el) =>
      (el.innerText || "").trim()
    );
  }, mountSelector);
}

async function setInputValue(page, selector, value) {
  const loc = page.locator(selector);
  await loc.waitFor({ state: "visible", timeout: 8000 });
  await loc.evaluate((el, val) => {
    el.value = String(val);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }, value);
}

async function getTopbarGeometry(page) {
  return page.evaluate(() => {
    const getRect = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {
        left: r.left,
        top: r.top,
        right: r.right,
        bottom: r.bottom,
        width: r.width,
        height: r.height,
      };
    };
    return {
      innerWidth: window.innerWidth,
      innerHeight: window.innerHeight,
      topbar: getRect(".topbar"),
      left: getRect(".topbar-left"),
      right: getRect(".topbar-right"),
      island: getRect("#strataDynamicIsland"),
      mount: getRect("#dynamicIslandMount"),
    };
  });
}

async function assertDynamicIslandLayout(page, width, height) {
  await page.setViewportSize({ width, height });
  await page.waitForTimeout(180);
  const geo = await getTopbarGeometry(page);
  assert(geo.topbar, ".topbar must exist");
  assert(geo.left && geo.right, ".topbar-left and .topbar-right must exist");
  assert(geo.island && geo.island.width > 0 && geo.island.height > 0, "#strataDynamicIsland must be visible");
  assert(
    !rectsOverlap(geo.island, geo.left),
    `Dynamic Island (${JSON.stringify(geo.island)}) overlaps .topbar-left (${JSON.stringify(geo.left)}) at ${width}x${height}`
  );
  assert(
    !rectsOverlap(geo.island, geo.right),
    `Dynamic Island (${JSON.stringify(geo.island)}) overlaps .topbar-right (${JSON.stringify(geo.right)}) at ${width}x${height}`
  );
  assert(
    geo.island.left >= 0 && geo.island.right <= geo.innerWidth,
    `Dynamic Island clipped horizontally at ${width}x${height}: ${JSON.stringify(geo.island)}`
  );
  return geo;
}

async function assertNoOllamaInUi(page) {
  const findings = await page.evaluate(() => {
    const hits = [];
    const bodyText = document.body?.innerText || "";
    if (/ollama/i.test(bodyText)) {
      const m = bodyText.match(/.{0,30}ollama.{0,30}/gi) || [];
      hits.push(`body.innerText: ${m.join(" | ")}`);
    }
    const elements = Array.from(
      document.querySelectorAll("input, textarea, select, option, button, label, .st-select-option")
    );
    for (const el of elements) {
      const attrs = [
        el.id,
        el.getAttribute("placeholder"),
        el.getAttribute("aria-label"),
        el.getAttribute("data-tip"),
        el.value,
        el.textContent,
      ]
        .filter(Boolean)
        .join(" ");
      if (/ollama/i.test(attrs)) {
        hits.push(`DOM(${el.tagName}#${el.id}): ${attrs.slice(0, 80)}`);
      }
    }
    return hits;
  });
  assert.equal(
    findings.length,
    0,
    `Found forbidden "ollama" references in UI: ${findings.join("; ")}`
  );
}

async function runCursorObservation(page, triggerFn) {
  await page.evaluate(() => {
    window.StrataCursor?.hide?.();
    const cursor = document.getElementById("strataLiveCursor");
    const captionEl = document.getElementById("strataCursorCaption");
    const rippleLayer = document.getElementById("strataCursorRippleLayer") || cursor;
    let ringCount = 0;
    let sawClicking = false;
    const samples = [];

    const obs = new MutationObserver((mutations) => {
      for (const m of mutations) {
        for (const node of m.addedNodes) {
          if (node.nodeType === 1 && node.classList?.contains("strata-click-ring")) {
            ringCount += 1;
          }
        }
      }
    });
    if (rippleLayer) {
      obs.observe(rippleLayer, { childList: true, subtree: true });
    }

    let running = true;
    function sampleLoop() {
      if (!cursor) return;
      const rect = cursor.getBoundingClientRect();
      const style = getComputedStyle(cursor);
      const visible = cursor.classList.contains("visible") && parseFloat(style.opacity || "0") > 0.05;
      const clicking =
        cursor.classList.contains("clicking") ||
        Boolean(cursor.querySelector(".clicking"));
      if (clicking) sawClicking = true;
      const ringNow = document.querySelectorAll(".strata-click-ring").length;
      if (ringNow > 0) ringCount = Math.max(ringCount, ringNow);
      const cap = (captionEl?.textContent || cursor.innerText || "").trim();
      samples.push({
        t: performance.now(),
        x: rect.left,
        y: rect.top,
        visible,
        clicking,
        cap,
      });
      if (running) requestAnimationFrame(sampleLoop);
    }
    requestAnimationFrame(sampleLoop);

    window.__cursorTestHarness = {
      stop() {
        running = false;
        obs.disconnect();
        return {
          samples,
          sawClicking,
          ringCount,
          remainingRings: document.querySelectorAll(".strata-click-ring").length,
          state: window.StrataCursor?.getState?.() || null,
        };
      },
    };
  });

  await triggerFn();
  await page.waitForTimeout(1400);
  await page
    .waitForFunction(
      () => document.querySelectorAll(".strata-click-ring").length === 0,
      null,
      { timeout: 1500 }
    )
    .catch(() => {});
  return page.evaluate(() => window.__cursorTestHarness.stop());
}

async function main() {
  const browser = await chromium.launch({
    executablePath: CHROME_PATH,
    headless: true,
    args: ["--no-sandbox", "--disable-gpu"],
  });

  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();

  const pageErrors = [];
  const consoleErrors = [];
  const httpErrors = [];
  const failedRequests = [];

  page.on("pageerror", (err) => pageErrors.push(err.message || String(err)));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("response", (res) => {
    if (res.status() >= 400) {
      httpErrors.push(`${res.status()} ${res.request().method()} ${res.url()}`);
    }
  });
  page.on("requestfailed", (req) => {
    const errText = req.failure()?.errorText || "failed";
    if (!errText.includes("ERR_ABORTED")) {
      failedRequests.push(`${req.method()} ${req.url()} (${errText})`);
    }
  });

  let initialSnapshot = null;
  let initialThemeDark = false;
  const createdProviderIds = [];

  try {
    logStep("1. Load Strata Web UI", BASE_URL);
    await page.goto(BASE_URL, { waitUntil: "networkidle", timeout: 20000 });
    await page.waitForSelector("#strataDynamicIsland", { state: "visible", timeout: 10000 });
    await page.waitForSelector("#strataLiveCursor", { state: "attached", timeout: 10000 });

    initialThemeDark = await page.evaluate(() =>
      document.documentElement.classList.contains("dark")
    );

    const initRes = await apiJson(page, "/api/state");
    assert.equal(initRes.status, 200, "GET /api/state should return 200");
    initialSnapshot = initRes.body;
    const initialCustomIds = new Set((initialSnapshot.custom_providers || []).map((c) => c.id));

    // Wait briefly for /ws connection
    await page.waitForTimeout(350);

    // ------------------------------------------------------------------
    // R1. Setup & Providers (#tab-providers)
    // ------------------------------------------------------------------
    logStep("2. Verify R1 Setup & Providers layout and Ollama purge");
    await page.click('[data-tab="providers"]');
    await page.waitForSelector("#tab-providers.active", { timeout: 5000 });

    await page.waitForSelector("#sectionCustomEndpoint", { state: "visible" });
    await page.waitForSelector("#sectionGeminiDecision", { state: "visible" });
    await page.waitForSelector("#sectionGeminiLive", { state: "visible" });
    await page.waitForSelector("#setupReadinessCard", { state: "visible" });

    const providersText = await page.locator("#tab-providers").innerText();
    assert(/Custom Endpoint/i.test(providersText), "Providers tab must display Custom Endpoint section");
    assert(/Gemini Decision/i.test(providersText), "Providers tab must display Gemini Decision section");
    assert(/Gemini Live/i.test(providersText), "Providers tab must display Gemini Live section");

    await assertNoOllamaInUi(page);
    const providerSelectLabels = await getStrataSelectLabels(page, "#cfgProviderMount");
    const presetLabels = await getStrataSelectLabels(page, "#cpPresetMount");
    for (const label of [...providerSelectLabels, ...presetLabels]) {
      assert(!/ollama/i.test(label), `Dropdown option must not mention Ollama: ${label}`);
    }

    // Create + Edit Custom Endpoint and verify persistence across reload
    logStep("3. Verify Custom Endpoint create, edit (PATCH), and reload persistence");
    const testEpName = "E2E Acme Endpoint";
    const testEpEditedName = "E2E Acme Edited";
    const testEpModel = "e2e-model-v1";
    const testEpEditedModel = "e2e-model-v2";
    const testEpUrl = "https://api.example.invalid/v1";

    await selectStrataOption(page, "#cpPresetMount", "Custom Endpoint");
    await selectStrataOption(page, "#cpFormatMount", "OpenAI-Compatible");
    await page.fill("#cpNameInput", testEpName);
    await page.fill("#cpModelInput", testEpModel);
    await page.fill("#cpBaseUrlInput", testEpUrl);
    await page.fill("#cpKeysInput", "");
    if (await page.locator("#cpRequiresKey").isChecked()) {
      await page.uncheck("#cpRequiresKey");
    }
    if (!(await page.locator("#cpSetActive").isChecked())) {
      await page.check("#cpSetActive");
    }
    await page.click('#customProviderForm button[type="submit"], #customProviderForm button:not([type="button"])');

    await page.waitForFunction(
      (name) => (document.getElementById("customProviderList")?.innerText || "").includes(name),
      testEpName,
      { timeout: 8000 }
    );

    // Track created custom provider ID for cleanup
    const afterCreateState = (await apiJson(page, "/api/state")).body;
    const createdCp = (afterCreateState.custom_providers || []).find(
      (c) => !initialCustomIds.has(c.id) && c.name === testEpName
    );
    assert(createdCp, "Created custom provider must exist in /api/state");
    createdProviderIds.push(createdCp.id);

    // Open kebab menu on newly created custom provider and click "Edit"
    const cpRowMenuBtn = page
      .locator("#customProviderList .list-row", { hasText: testEpName })
      .locator("[data-cp-menu]");
    await cpRowMenuBtn.click();
    await page.locator(".st-menu .st-menu-item", { hasText: /^\s*Edit\s*$/i }).click();

    // Verify edit mode populated form and edit fields
    assert.equal(await page.inputValue("#cpNameInput"), testEpName);
    await page.fill("#cpNameInput", testEpEditedName);
    await page.fill("#cpModelInput", testEpEditedModel);
    await page.click('#customProviderForm button[type="submit"], #customProviderForm button:not([type="button"])');

    await page.waitForFunction(
      (name) => (document.getElementById("customProviderList")?.innerText || "").includes(name),
      testEpEditedName,
      { timeout: 8000 }
    );

    await page.reload({ waitUntil: "networkidle" });
    await page.click('[data-tab="providers"]');
    await page.waitForSelector("#tab-providers.active");

    const postEditText = await page.locator("#customProviderList").innerText();
    assert(postEditText.includes(testEpEditedName), "Edited custom endpoint name must persist across reload");
    assert(postEditText.includes(testEpEditedModel), "Edited custom endpoint model must persist across reload");

    const stateAfterCpEdit = (await apiJson(page, "/api/state")).body;
    const persistedCp = (stateAfterCpEdit.custom_providers || []).find((c) => c.id === createdCp.id);
    assert(persistedCp, "Edited custom provider must persist in /api/state");
    assert.equal(persistedCp.name, testEpEditedName);
    assert.equal(persistedCp.default_model, testEpEditedModel);

    // Update & Save Gemini Decision settings
    logStep("4. Verify Gemini Decision settings persistence across reload");
    const targetBackend =
      initialSnapshot.config.decision_backend === "openai-decision"
        ? "gemini-decision-2"
        : "openai-decision";
    const targetBackendLabel =
      targetBackend === "gemini-decision-2" ? "Gemini Decision 2" : "OpenAI Decision API";
    const targetMode = initialSnapshot.config.mode === "yolo" ? "safety" : "yolo";
    const targetRisk = 0.35;
    const targetInj = 0.65;

    await selectStrataOption(page, "#cfgDecisionMount", targetBackendLabel);
    if (await page.locator("#gdModeSelectMount .st-select-trigger").count()) {
      await selectStrataOption(
        page,
        "#gdModeSelectMount",
        targetMode === "yolo" ? "YOLO" : "Safe"
      );
    } else if (await page.locator(`#sectionGeminiDecision [data-mode="${targetMode}"]`).count()) {
      await page.click(`#sectionGeminiDecision [data-mode="${targetMode}"]`);
    } else {
      await page.click(`#modeSwitch .seg-btn[data-mode="${targetMode}"]`);
    }
    await setInputValue(page, "#gdRiskThreshold", targetRisk);
    await setInputValue(page, "#gdInjectionThreshold", targetInj);
    await page.click('#geminiDecisionForm button[type="submit"], #geminiDecisionForm button:not([type="button"])');
    await page.waitForTimeout(350);

    await page.reload({ waitUntil: "networkidle" });
    await page.click('[data-tab="providers"]');
    const stateAfterGd = (await apiJson(page, "/api/state")).body;
    assert.equal(stateAfterGd.config.decision_backend, targetBackend);
    assert.equal(stateAfterGd.config.mode, targetMode);
    assert(Math.abs(stateAfterGd.config.decision_risk_threshold - targetRisk) < 0.001);
    assert(Math.abs(stateAfterGd.config.decision_injection_threshold - targetInj) < 0.001);

    // Update & Save Gemini Live settings
    logStep("5. Verify Gemini Live settings persistence across reload");
    const targetVoiceId =
      initialSnapshot.config.active_voice_id === "Puck" ? "Aoede" : "Puck";
    await selectStrataOption(page, "#cfgVoiceMount", "Gemini Live Duplex");
    await selectStrataOption(page, "#cfgGeminiVoiceMount", targetVoiceId);
    await page.click('#geminiLiveForm button[type="submit"], #geminiLiveForm button:not([type="button"])');
    await page.waitForTimeout(350);

    await page.reload({ waitUntil: "networkidle" });
    await page.click('[data-tab="providers"]');
    const stateAfterGl = (await apiJson(page, "/api/state")).body;
    assert.equal(stateAfterGl.config.voice_provider, "gemini-live");
    assert.equal(stateAfterGl.config.active_voice_id, targetVoiceId);
    assert.equal(stateAfterGl.voice_session.provider, "gemini-live");
    assert.equal(stateAfterGl.voice_session.voice_id, targetVoiceId);

    // ------------------------------------------------------------------
    // R2. Floating Dynamic Island (#strataDynamicIsland)
    // ------------------------------------------------------------------
    logStep("6. Verify R2 Floating Dynamic Island layout, dynamic updates, and expand/collapse");
    await assertDynamicIslandLayout(page, 1440, 900);
    await assertDynamicIslandLayout(page, 1280, 800);
    await assertDynamicIslandLayout(page, 1100, 800);
    await assertDynamicIslandLayout(page, 720, 800);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.waitForTimeout(150);

    // Verify Safe/YOLO toggle updates Dynamic Island immediately
    await page.click('#modeSwitch .seg-btn[data-mode="yolo"]');
    await page.waitForFunction(
      () => /yolo/i.test(document.getElementById("strataDynamicIsland")?.innerText || ""),
      null,
      { timeout: 5000 }
    );
    await page.click('#modeSwitch .seg-btn[data-mode="safety"]');
    await page.waitForFunction(
      () => /safe/i.test(document.getElementById("strataDynamicIsland")?.innerText || ""),
      null,
      { timeout: 5000 }
    );

    // Verify active provider change updates Dynamic Island immediately
    await selectStrataOption(page, "#cfgProviderMount", testEpEditedName);
    await page.click('#activeProviderForm button[type="submit"], #activeProviderForm button:not([type="button"])');
    await page.waitForFunction(
      (needle) =>
        (document.getElementById("strataDynamicIsland")?.innerText || "").includes(needle),
      testEpEditedName,
      { timeout: 5000 }
    );

    // Verify Gemini Live status update reflects in Dynamic Island
    await selectStrataOption(page, "#cfgVoiceMount", "Browser Web Speech");
    await page.click('#geminiLiveForm button[type="submit"], #geminiLiveForm button:not([type="button"])');
    await page.waitForFunction(
      () => /standby|browser|gemini live/i.test(document.getElementById("strataDynamicIsland")?.innerText || ""),
      null,
      { timeout: 5000 }
    );
    await selectStrataOption(page, "#cfgVoiceMount", "Gemini Live Duplex");
    await page.click('#geminiLiveForm button[type="submit"], #geminiLiveForm button:not([type="button"])');
    await page.waitForFunction(
      () => /gemini live/i.test(document.getElementById("strataDynamicIsland")?.innerText || ""),
      null,
      { timeout: 5000 }
    );

    // Click to expand Dynamic Island card, verify content & bounds, then Escape / outside click
    const collapsedBox = await page.locator("#strataDynamicIsland").boundingBox();
    await page.click("#strataDynamicIsland");
    await page.waitForTimeout(220);

    const expandedInfo = await page.evaluate(() => {
      const el = document.getElementById("strataDynamicIsland");
      const panel = document.getElementById("strataIslandPanel");
      const panelOpen = panel && getComputedStyle(panel).display !== "none";
      const target = panelOpen ? panel : el;
      const r = target.getBoundingClientRect();
      return {
        text: target.innerText,
        rect: { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height },
        innerWidth: window.innerWidth,
        innerHeight: window.innerHeight,
        expanded: el.classList.contains("expanded") && panelOpen,
      };
    });
    assert(expandedInfo.expanded, "Dynamic Island must expand on click");
    assert(
      expandedInfo.rect.height > collapsedBox.height + 20,
      "Expanded Dynamic Island card must grow vertically"
    );
    assert(
      expandedInfo.rect.left >= 0 &&
        expandedInfo.rect.right <= expandedInfo.innerWidth &&
        expandedInfo.rect.bottom <= expandedInfo.innerHeight,
      `Expanded Dynamic Island clipped: ${JSON.stringify(expandedInfo.rect)}`
    );
    assert(/Custom Endpoint/i.test(expandedInfo.text), "Expanded island must show Custom Endpoint setup state");
    assert(/Gemini Decision/i.test(expandedInfo.text), "Expanded island must show Gemini Decision setup state");
    assert(/Gemini Live/i.test(expandedInfo.text), "Expanded island must show Gemini Live status");

    // Collapse with Escape
    await page.keyboard.press("Escape");
    await page.waitForTimeout(220);
    const collapsedAfterEsc = await page.evaluate(() => {
      const el = document.getElementById("strataDynamicIsland");
      const panel = document.getElementById("strataIslandPanel");
      return !el.classList.contains("expanded") && (!panel || getComputedStyle(panel).display === "none");
    });
    assert(collapsedAfterEsc, "Dynamic Island must collapse cleanly on Escape");

    // Re-expand and collapse on outside click
    await page.click("#strataDynamicIsland");
    await page.waitForTimeout(200);
    await page.mouse.click(40, 450);
    await page.waitForTimeout(220);
    const collapsedAfterOutside = await page.evaluate(() => {
      const el = document.getElementById("strataDynamicIsland");
      const panel = document.getElementById("strataIslandPanel");
      return !el.classList.contains("expanded") && (!panel || getComputedStyle(panel).display === "none");
    });
    assert(collapsedAfterOutside, "Dynamic Island must collapse cleanly on outside click");

    // ------------------------------------------------------------------
    // R3. Live Visual Cursor Overlay (#strataLiveCursor)
    // ------------------------------------------------------------------
    logStep("7. Verify R3 Live Visual Cursor SVG, tip offset, WS delivery, and clickSelector");
    const cursorMeta = await page.evaluate((expectedPath) => {
      const overlay = document.getElementById("strataLiveCursorOverlay");
      const cursor = document.getElementById("strataLiveCursor");
      const svg = cursor?.querySelector("svg");
      const paths = svg ? Array.from(svg.querySelectorAll("path")) : [];
      const svgStyle = svg ? getComputedStyle(svg) : null;
      return {
        overlayPointerEvents: overlay ? getComputedStyle(overlay).pointerEvents : null,
        viewBox: svg?.getAttribute("viewBox"),
        width: svgStyle?.width,
        height: svgStyle?.height,
        transform: svgStyle?.transform,
        inlineStyle: svg?.getAttribute("style") || "",
        paths: paths.map((p) => p.getAttribute("d")),
        matchesExpected: paths.length === 2 && paths.every((p) => p.getAttribute("d") === expectedPath),
      };
    }, FOLIO_CURSOR_PATH);

    assert.equal(cursorMeta.overlayPointerEvents, "none", "Cursor overlay must not block pointer events");
    assert.equal(cursorMeta.viewBox, "0 0 24 24", "Cursor SVG viewBox must be 0 0 24 24");
    assert(cursorMeta.matchesExpected, "Cursor SVG must contain exact two Folio paths");
    assert(
      cursorMeta.transform?.includes("-4.5") || cursorMeta.inlineStyle.includes("-4.5"),
      `Cursor SVG must have -4.5px tip offset, got transform=${cursorMeta.transform}`
    );

    // Trigger POST /api/cursor/event over real /ws -> UI delivery
    const studioBtnBox = await page.locator('[data-tab="studio"]').boundingBox();
    const wsCursorRun = await runCursorObservation(page, async () => {
      const res = await apiJson(page, "/api/cursor/event", {
        method: "POST",
        body: JSON.stringify({
          action: "click",
          selector: '[data-tab="studio"]',
          label: "Studio",
          caption: "WS Cursor Target",
        }),
      });
      assert.equal(res.status, 200, "POST /api/cursor/event should return 200");
    });

    const visibleWsSamples = wsCursorRun.samples.filter((s) => s.visible);
    assert(visibleWsSamples.length >= 5, "Cursor must become visible and sample multiple rAF frames on /ws event");
    const firstWsSample = visibleWsSamples[0];
    assert(
      Math.hypot(firstWsSample.x, firstWsSample.y) > 20,
      `Cursor must snap away from (0, 0) on initial reveal; first visible=(${firstWsSample.x}, ${firstWsSample.y})`
    );
    const lastWsSample = visibleWsSamples[visibleWsSamples.length - 1];
    const studioCenter = {
      x: studioBtnBox.x + studioBtnBox.width / 2,
      y: studioBtnBox.y + studioBtnBox.height / 2,
    };
    const finalDistWs = Math.hypot(lastWsSample.x - studioCenter.x, lastWsSample.y - studioCenter.y);
    assert(
      finalDistWs < 18,
      `Cursor must arrive near target center (${studioCenter.x}, ${studioCenter.y}); final=(${lastWsSample.x}, ${lastWsSample.y})`
    );
    assert(wsCursorRun.sawClicking, "Cursor must trigger .clicking press state on arrival");
    assert(wsCursorRun.ringCount >= 1, "Cursor must spawn .strata-click-ring ripple on arrival");
    assert.equal(wsCursorRun.remainingRings, 0, "Ripple nodes must clean up after animation");
    assert(
      visibleWsSamples.some((s) => s.cap === "WS Cursor Target"),
      "Cursor caption pill must render WS event caption"
    );

    // Trigger window.StrataCursor.clickSelector('[data-tab="providers"]', { caption: 'Opening Setup' })
    const provBtnBox = await page.locator('[data-tab="providers"]').boundingBox();
    await page.evaluate(() => {
      window.__provBtnNativeClicks = 0;
      const btn = document.querySelector('[data-tab="providers"]');
      window.__provClickCounter = () => {
        window.__provBtnNativeClicks += 1;
      };
      btn.addEventListener("click", window.__provClickCounter);
    });

    const apiCursorRun = await runCursorObservation(page, async () => {
      await page.evaluate(() => {
        window.StrataCursor.clickSelector('[data-tab="providers"]', { caption: "Opening Setup" });
      });
    });

    const nativeClicks = await page.evaluate(() => {
      const btn = document.querySelector('[data-tab="providers"]');
      btn.removeEventListener("click", window.__provClickCounter);
      return window.__provBtnNativeClicks;
    });
    assert.equal(nativeClicks, 0, "StrataCursor must remain strictly visual with zero DOM .click() loops");

    const visibleApiSamples = apiCursorRun.samples.filter((s) => s.visible);
    assert(visibleApiSamples.length >= 5, "clickSelector must animate cursor across multiple frames");
    assert(
      Math.hypot(visibleApiSamples[0].x, visibleApiSamples[0].y) > 20,
      "clickSelector initial reveal must not start at (0, 0)"
    );
    const provCenter = {
      x: provBtnBox.x + provBtnBox.width / 2,
      y: provBtnBox.y + provBtnBox.height / 2,
    };
    const lastApiSample = visibleApiSamples[visibleApiSamples.length - 1];
    assert(
      Math.hypot(lastApiSample.x - provCenter.x, lastApiSample.y - provCenter.y) < 18,
      `clickSelector must glide to [data-tab="providers"] center; final=(${lastApiSample.x}, ${lastApiSample.y})`
    );
    assert(apiCursorRun.sawClicking, "clickSelector must trigger .clicking state upon arrival");
    assert(apiCursorRun.ringCount >= 1, "clickSelector must trigger .strata-click-ring upon arrival");
    assert.equal(apiCursorRun.remainingRings, 0, "clickSelector must clean up ripple nodes");
    assert(
      visibleApiSamples.some((s) => s.cap === "Opening Setup"),
      'Cursor caption pill must display "Opening Setup"'
    );

    // ------------------------------------------------------------------
    // UI & Regression Check
    // ------------------------------------------------------------------
    logStep("8. Verify all 6 tabs, theme cursor adaptation, Decision 2 Inspector, and Safe/YOLO");
    const tabs = [
      ["control", "Control"],
      ["studio", "Studio"],
      ["research", "Research"],
      ["workflows", "Workflows"],
      ["providers", "Providers"],
      ["voicelab", "Voice Lab"],
    ];
    for (const [tabId, expectedTitle] of tabs) {
      await page.click(`[data-tab="${tabId}"]`);
      await page.waitForSelector(`#tab-${tabId}.active`, { timeout: 5000 });
      const titleText = (await page.locator("#viewTitle").innerText()).trim();
      assert.equal(titleText, expectedTitle, `Tab ${tabId} should update #viewTitle`);
    }

    // Theme toggle & cursor color adaptation
    const getCursorColors = () =>
      page.evaluate(() => {
        const paths = Array.from(document.querySelectorAll("#strataLiveCursor svg path"));
        const halo = getComputedStyle(paths[0]);
        const inner = getComputedStyle(paths[1]);
        return {
          dark: document.documentElement.classList.contains("dark"),
          haloStroke: halo.stroke,
          innerFill: inner.fill,
          innerStroke: inner.stroke,
        };
      });

    const themeBefore = await getCursorColors();
    await page.click("#themeToggleBtn, #themeToggle");
    await page.waitForTimeout(120);
    const themeAfter = await getCursorColors();
    assert.notEqual(themeBefore.dark, themeAfter.dark, "Theme toggle must flip dark class");
    assert.notEqual(themeBefore.haloStroke, themeAfter.haloStroke, "Cursor halo stroke must adapt to theme");
    assert.notEqual(themeBefore.innerFill, themeAfter.innerFill, "Cursor inner fill must adapt to theme");

    // Toggle back to initial theme
    await page.click("#themeToggleBtn, #themeToggle");
    await page.waitForTimeout(100);

    // Decision 2 Inspector open/close
    await page.click('[data-tab="control"]');
    await page.click("#inspectorToggleBtn, #inspectorBtn");
    await page.waitForSelector("#inspectorDrawer.open", { timeout: 5000 });
    await page.click("#inspectorCloseBtn");
    await page.waitForFunction(
      () => !document.getElementById("inspectorDrawer")?.classList.contains("open"),
      null,
      { timeout: 5000 }
    );

    // Safe / YOLO toggle
    await page.click('#modeSwitch .seg-btn[data-mode="yolo"]');
    await page.waitForSelector("#modeSwitch.yolo", { timeout: 5000 });
    await page.click('#modeSwitch .seg-btn[data-mode="safety"]');
    await page.waitForFunction(
      () => !document.getElementById("modeSwitch")?.classList.contains("yolo"),
      null,
      { timeout: 5000 }
    );

    // Final error checks
    assert.deepEqual(pageErrors, [], `Uncaught pageerrors detected: ${pageErrors.join(" | ")}`);
    assert.deepEqual(consoleErrors, [], `Console errors detected: ${consoleErrors.join(" | ")}`);
    assert.deepEqual(httpErrors, [], `HTTP >= 400 responses detected: ${httpErrors.join(" | ")}`);
    assert.deepEqual(failedRequests, [], `Failed network requests detected: ${failedRequests.join(" | ")}`);

    logStep("PASS", "All R1, R2, R3, and regression checks passed with zero errors.");
  } finally {
    if (initialSnapshot) {
      try {
        logStep("Cleanup", "Restoring initial workspace configuration");
        const curr = await apiJson(page, "/api/state");
        const currCustom = curr.body?.custom_providers || [];
        const initIds = new Set((initialSnapshot.custom_providers || []).map((c) => c.id));
        for (const cp of currCustom) {
          if (!initIds.has(cp.id) || createdProviderIds.includes(cp.id)) {
            await apiJson(page, `/api/custom-providers/${cp.id}`, { method: "DELETE" });
          }
        }
        const cfg = initialSnapshot.config || {};
        await apiJson(page, "/api/config", {
          method: "PATCH",
          body: JSON.stringify({
            active_provider: cfg.active_provider,
            decision_backend: cfg.decision_backend,
            decision_risk_threshold: cfg.decision_risk_threshold,
            decision_injection_threshold: cfg.decision_injection_threshold,
            mode: cfg.mode,
            voice_provider: cfg.voice_provider,
            active_voice_id: cfg.active_voice_id,
            key_rotation_strategy: cfg.key_rotation_strategy,
          }),
        });
        await page.evaluate((dark) => {
          localStorage.setItem("strata-theme", dark ? "dark" : "light");
          document.documentElement.classList.toggle("dark", dark);
        }, initialThemeDark);
      } catch (cleanupErr) {
        console.error("[E2E Cleanup Warning]", cleanupErr);
      }
    }
    await browser.close();
  }
}

main().catch((err) => {
  console.error("[E2E FAIL]", err);
  process.exit(1);
});

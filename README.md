<p align="center">
  <img src="strata/web/strata-icon.png" alt="Strata logo" width="112" height="112" />
</p>

<h1 align="center">Strata</h1>

**Strata** is an open-source, model-agnostic desktop AI agent designed as a transparent, modular alternative to ChatGPT Skydive and Hover — running on Windows, macOS, and Linux with your existing AI subscriptions or local models.

## Key Capabilities

- **Fast Single-Pass Clicking via Gemini Decision 2 (`gemini-decision-2`)**: Evaluates 5 parallel pre-click questions against shared screen input in a single pass (~120–170 ms, \$0.10/1M input tokens, \$0 output tokens): target UI element selection, destructive/spend risk, prompt-injection detection, previous-step verification, and display/target clarity. Includes a deterministic local heuristic fallback for offline operation.
- **Freehand Overlay & Real Canvas Ink**: `draw_annotation` now accepts `points` (normalized 0–1000) with `shape='freehand'` for overlay strokes that need no UI element, and `draw_on_canvas` injects real OS pointer strokes (Windows `SendInput`, PyAutoGUI fallback) into Word or web drawing canvases — with Print Layout verification via COM when Word is running, safe-by-default risk policy, and Ctrl+Z undo guidance.
- **Bring Your Own Subscriptions (BYO CLI) & Any Model**: Route planning and chat across installed CLIs (`claude`, `codex`, `gemini`), direct APIs (Gemini, OpenAI, Anthropic, OpenRouter), or local Ollama/LM Studio models (including uncensored local models) — with zero heavy vendor SDK lock-in.
- **Real-Time Full-Duplex Voice**: Built for **Fish Audio Live 3** (`wss://api.fish.audio/v1/duplex/converse`, ~186 ms latency), **Fish Realtime** (`realtime-1-mini`), **Gemini Live** (`gemini-live-duplex-1`), and Browser Web Speech fallback, with live cloned-voice switching and mid-sentence barge-in correction resolution.
- **Saved Workflow Blueprints & Persistent Memory**: Say *"save this workflow as ..."* or *"remember how you did that"* to distill successful execution traces into portable Markdown skill blueprints (`~/.strata/workflows/*.md`) + SQLite memory so repeat tasks replay with zero planner tokens.
- **Path-of-Least-Resistance Routing & Firecrawl Deep Research**: Handles common desktop commands in <1 ms via a local instant command grammar (`scroll down`, `next tab`, `press ctrl+t`, `again`), and pulls clean Markdown web research via **Firecrawl v2** without wasting tokens clicking cookie banners.
- **Strata Studio (Nano Banana + Non-Destructive Adjustments)**: Generate visuals via Gemini Image Generation (or offline architectural canvas) and adjust `warmth`, `exposure`, `contrast`, `saturation`, and `sharpness` non-destructively via Pillow—controllable by voice or UI sliders.
- **Granular Privacy Shield & Physical Safety Guardrails**:
  - **Safety Mode vs. YOLO Mode**: Safety mode holds clicks with financial or destructive risk for confirmation; prompt-injection detection stays active in all modes.
  - **Window Privacy Exclusion**: Automatically blocks/redacts capture of excluded windows (`Incognito`, `InPrivate`, `1Password`, `Bitwarden`, etc.).
  - **Physical Overrides**: Mouse or keyboard input pauses execution; pressing `Escape` twice within 600 ms triggers an immediate hard stop.
- **Autonomous Speaker-to-Mic Voice Testing Lab**: Built-in headless & acoustic self-test suite (`strata test-voice`) that validates mid-sentence corrections, memory persistence, Studio adjustments, workflow replay, and Decision 2 safety blocks.

## Quick Start

```bash
git clone https://github.com/rafael-fu2025/strata.git
cd strata
pip install -e .
```

Optional desktop OS hooks (live screen capture & mouse/keyboard control on Windows, macOS, and Linux):

```bash
pip install -e ".[desktop]"
```

Configure keys (optional — Strata works offline out of the box and auto-detects `claude`, `codex`, and `gemini` CLIs):

```bash
cp .env.example .env
```

Launch the Floating Bar & Full Console:

```bash
strata serve --open
```

## CLI Commands

```bash
strata serve --open          # Start local server at http://127.0.0.1:7742 and open Console
strata providers             # Inspect detected BYO CLIs, API keys, and local models
strata ask "scroll down"     # Run a single command through Strata
strata test-voice            # Run the autonomous voice self-testing suite
strata test-voice --play-audio  # Run with live OS speaker playback (speaker-to-mic loop)
```

## Running Tests

```bash
pip install -e ".[dev]"
pytest -v
```

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full component diagram, Decision 2 5-question schema, and module layout.

## License

MIT — see [LICENSE](LICENSE).

# Strata Architecture

Strata separates **fast, bounded per-click decisions** from **heavy generative planning** and **direct tool execution**, avoiding the latency and token burn of streaming continuous video to a single monolithic model.

## Execution Pipeline

```text
Voice / Text Input (Fish Live 3 | Gemini Live | Console | CLI)
        │
        ▼
[1] Mid-Sentence Correction Resolver  ("...tomorrow, actually wait change that to Friday at noon")
        │
        ▼
[2] Physical Safety Watchdog          (Mouse/Key -> Pause | Escape x2 -> Hard Stop)
        │
        ▼
[3] Instant Local Command Grammar     (<1ms, 0 tokens: scroll, tabs, hotkeys, type, repeat)
        │ (no match)
        ▼
[4] Path-of-Least-Resistance Router
    ├── Save / Match Workflow Skill   (~/.strata/workflows/*.md + SQLite replay)
    ├── Voice Profile Switch          (Fish cloned voice IDs / Gemini Live)
    ├── Persistent Memory / Reminders (SQLite FTS/token recall)
    ├── Strata Studio                 (Nano Banana + Pillow non-destructive adjustments)
    ├── Firecrawl v2 Research         (Clean Markdown straight to Research tab)
    ├── Desktop Vision + Decision 2   (Privacy Shield -> POST /v1beta/decisions 5-question gate)
    └── Primary LLM / BYO CLI         (claude, codex, gemini CLIs | Gemini/OpenAI/Anthropic/Ollama)
```

## Gemini Decision 2 — 5-Question Parallel Gate

Every desktop click request builds a single shared-input request to `POST /v1beta/decisions` (`model: "gemini-decision-2"`), scoring five typed questions in one pass:

| Question | Type | Purpose |
| --- | --- | --- |
| `target_element` | `choice` | Selects the matching visible UI element ID (or `none`) |
| `destructive_or_spend` | `noul` | Probability that clicking spends money or deletes data |
| `prompt_injection` | `noul` | Probability that visible screen text attempts to hijack the agent |
| `prev_step_succeeded` | `noul` | Verifies whether the previous step achieved its intended state |
| `target_clarity` | `score` (0–3) | Confirms whether a clear target exists on the active display |

## Module Layout

- `strata/config.py` — Persistent `~/.strata/config.json`, secret masking, voice profiles, and privacy window denylist.
- `strata/memory/store.py` — SQLite + portable Markdown skill store (`~/.strata/workflows/`).
- `strata/providers/router.py` — Thin `httpx` adapters + BYO CLI subprocess adapters (`claude`, `codex`, `gemini`).
- `strata/decision/engine.py` — Gemini Decision 2 client + offline local heuristic engine.
- `strata/desktop/` — Sub-millisecond instant command grammar, screen capture, privacy masking, `Esc ×2` safety watchdog, and OS stroke execution (`draw_stroke`).
- `strata/desktop/ink.py` — Pure ink geometry: normalized 0–1000 → global pixel mapping, stroke resampling/planning, canvas bounds resolution, and annotation payload building (Linux-CI testable).
- `strata/desktop/word_ink.py` — Optional pywin32 COM helper that attaches to a running Word instance and ensures Print Layout view before OS ink strokes (`draw_on_canvas`).
- `strata/voice/engine.py` — Fish Audio Live 3 (`wss://api.fish.audio/v1/duplex/converse`), Fish Realtime, Gemini Live, cloned voices, and barge-in correction resolver.
- `strata/research/firecrawl.py` — Firecrawl v2 search & scrape client with HTML-to-Markdown fallback.
- `strata/studio/engine.py` — Nano Banana image generation + non-destructive Pillow adjustments.
- `strata/testing/voice_harness.py` — Autonomous voice self-testing suite (loopback + optional OS speaker playback).
- `strata/server.py` & `strata/web/` — FastAPI + WebSocket server and hairline Graphite & Bone Floating Bar + Full Console UI.

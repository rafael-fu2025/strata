"""Strata CLI — serve, overlay, ask, providers, and autonomous voice testing."""

from __future__ import annotations

import argparse
import asyncio
import json
import webbrowser

import uvicorn

from strata.agent import StrataAgent
from strata.config import load_config
from strata.desktop_overlay import (
    OverlayProcessManager,
    build_overlay_url,
    is_overlay_backend_available,
    run_desktop_overlay,
)
from strata.server import create_app
from strata.testing import run_voice_test_suite


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="strata",
        description="Strata — Open-source, model-agnostic desktop AI agent.",
    )
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Start the Strata local server (+ Native Desktop Overlay)")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--open", action="store_true", help="Open Strata Console in default browser")
    p_serve.add_argument(
        "--no-overlay",
        action="store_true",
        help="Disable auto-launching the native desktop overlay (for headless/CI)",
    )

    p_overlay = sub.add_parser("overlay", help="Launch the standalone native Desktop Overlay (Dynamic Island + Cursor)")
    p_overlay.add_argument("--host", default=None)
    p_overlay.add_argument("--port", type=int, default=None)
    p_overlay.add_argument("--url", default=None, help="Override overlay URL (default: http://<host>:<port>/overlay)")
    p_overlay.add_argument("--debug-border", action="store_true", help="Outline the overlay viewport for debugging")

    p_ask = sub.add_parser("ask", help="Run a single command or prompt through Strata")
    p_ask.add_argument("prompt", nargs="+", help="Instruction to execute")

    sub.add_parser("providers", help="List detected BYO CLI subscriptions, API keys, and local models")

    p_voice = sub.add_parser("test-voice", help="Run the autonomous speaker-to-mic / loopback voice self-test suite")
    p_voice.add_argument("--play-audio", action="store_true", help="Play simulated user utterances via OS speakers")
    p_voice.add_argument("--json", action="store_true", help="Output raw JSON report")

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config()

    if args.command in (None, "serve"):
        host = getattr(args, "host", None) or cfg.host
        port = getattr(args, "port", None) or cfg.port
        url = f"http://{host}:{port}"
        no_overlay = bool(getattr(args, "no_overlay", False))
        print(f"Strata running at {url}  (mode={cfg.mode}, decision={cfg.decision_backend}, voice={cfg.voice_provider})")

        app = create_app()
        overlay_mgr: OverlayProcessManager = app.state.overlay_manager
        overlay_mgr.host = host
        overlay_mgr.port = port

        if not no_overlay:
            available, reason = is_overlay_backend_available()
            if available:
                res = overlay_mgr.launch(host=host, port=port)
                if res.get("ok"):
                    print(f"Strata Native Desktop Overlay launched (pid={res.get('pid')}) -> {res.get('overlay_url')}")
            else:
                print(f"Strata Native Desktop Overlay skipped ({reason}); run with --no-overlay to silence.")

        if getattr(args, "open", False):
            webbrowser.open(url)
        try:
            uvicorn.run(app, host=host, port=port, log_level="warning")
        finally:
            overlay_mgr.stop()
        return

    if args.command == "overlay":
        host = getattr(args, "host", None) or cfg.host
        port = getattr(args, "port", None) or cfg.port
        overlay_url = getattr(args, "url", None) or build_overlay_url(host, port)
        print(f"Strata Native Desktop Overlay connecting to {overlay_url}")
        exit_code = run_desktop_overlay(
            host=host,
            port=port,
            overlay_url=overlay_url,
            debug_border=bool(getattr(args, "debug_border", False)),
        )
        if exit_code:
            raise SystemExit(exit_code)
        return

    if args.command == "ask":
        agent = StrataAgent(config=cfg)
        prompt = " ".join(args.prompt)
        res = asyncio.run(agent.run_turn(prompt))
        print(f"[{res.route} | {res.latency_ms:.1f}ms] {res.reply}")
        return

    if args.command == "providers":
        agent = StrataAgent(config=cfg)
        for p in agent.providers.detect_providers():
            mark = "READY" if p["available"] else "UNSET"
            print(f"  [{mark:5s}] {p['id']:28s} — {p['label']}")
        return

    if args.command == "test-voice":
        agent = StrataAgent(config=cfg, headless=True)
        report = asyncio.run(run_voice_test_suite(agent, play_audio=args.play_audio))
        if args.json:
            print(json.dumps(report, indent=2))
            return
        print(f"Strata Voice Lab: {report['turns_passed']}/{report['turns_total']} turns passed")
        for sc in report["scenarios"]:
            status = "PASS" if sc["passed"] else "FAIL"
            print(f"  [{status}] {sc['title']}")
            for t in sc["turns"]:
                t_mark = "ok" if t["passed"] else "FAIL"
                print(f"      - ({t_mark}) [{t['route']}] {t['utterance'][:64]} -> {t['reply'][:72]}")
        if not report["passed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()

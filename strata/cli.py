"""Strata CLI — serve, bar, ask, providers, and autonomous voice testing."""

from __future__ import annotations

import argparse
import asyncio
import json
import webbrowser

import uvicorn

from strata.agent import StrataAgent
from strata.config import load_config
from strata.server import create_app
from strata.testing import run_voice_test_suite


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="strata",
        description="Strata — Open-source, model-agnostic desktop AI agent.",
    )
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Start the Strata local server (Floating Bar + Full Console)")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--open", action="store_true", help="Open Strata Console in default browser")

    p_ask = sub.add_parser("ask", help="Run a single command or prompt through Strata")
    p_ask.add_argument("prompt", nargs="+", help="Instruction to execute")

    sub.add_parser("providers", help="List detected BYO CLI subscriptions, API keys, and local models")

    p_voice = sub.add_parser("test-voice", help="Run the autonomous speaker-to-mic / loopback voice self-test suite")
    p_voice.add_argument("--play-audio", action="store_true", help="Play simulated user utterances via OS speakers")
    p_voice.add_argument("--json", action="store_true", help="Output raw JSON report")

    args = parser.parse_args(argv)
    cfg = load_config()

    if args.command in (None, "serve"):
        host = getattr(args, "host", None) or cfg.host
        port = getattr(args, "port", None) or cfg.port
        url = f"http://{host}:{port}"
        print(f"Strata running at {url}  (mode={cfg.mode}, decision={cfg.decision_backend}, voice={cfg.voice_provider})")
        if getattr(args, "open", False):
            webbrowser.open(url)
        uvicorn.run(create_app(), host=host, port=port, log_level="warning")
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

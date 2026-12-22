"""Run the desk companion.

    python -m monika.desk            voice mode on the Pi
    python -m monika.desk --text     typed REPL (type /button to press the button)
    python -m monika.desk --pc       Monika's desktop app on your PC
    python -m monika.desk --pc --demo  the app with scripted replies, no keys needed
    python -m monika.desk --pc --claw  also show OpenClaw's proposals for approval
    python -m monika.desk --text --backend ollama --sentry
                                     local model, every ask traced in Sentry
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from monika.desk.config import (
    ConfigError,
    load_config,
    load_env_file,
    require_secret,
    validate_config,
)

log = logging.getLogger("monika.desk")


def build_tracer(sentry: bool, provider: str):
    """Plain local tracer, or one that also sends spans to Sentry (SENTRY_DSN)."""
    from monika.core.tracing import Tracer

    if not sentry:
        return Tracer(enabled=False)
    from monika.core import sentry_tracing

    if not sentry_tracing.init_sentry():
        raise ConfigError("--sentry needs SENTRY_DSN in the environment or the secrets file")
    return sentry_tracing.SentryTracer(provider=provider,
                                       record_content=sentry_tracing.content_enabled())


def build_agent(cfg, backend: str = "anthropic", ollama_url: str = "http://localhost:11434/v1",
                sentry: bool = False):
    from monika.desk.agent import DeskAgent
    from monika.desk.tools import build_desk_agent
    from monika.desk.tools.github import GitHubTools
    from monika.desk.tools.google import GoogleTools, build_google_services

    calendar, gmail, tasks = build_google_services(cfg.google_token_path)
    google = GoogleTools(calendar, gmail, tasks, timezone=cfg.timezone)
    github = GitHubTools(cfg.github_repo, os.environ.get("GITHUB_TOKEN", ""))
    tracer = build_tracer(sentry, "ollama" if backend == "ollama" else "anthropic")
    if backend == "ollama":
        from monika.core.local_swarm import AsyncLocalDeskSwarm

        swarm = AsyncLocalDeskSwarm(base_url=ollama_url, tracer=tracer,
                                    max_tokens=int(cfg.max_tokens),
                                    max_tool_calls=int(cfg.max_tool_calls))
    else:
        from anthropic import AsyncAnthropic

        from monika.core.swarm import AsyncAnthropicSwarm

        swarm = AsyncAnthropicSwarm(
            AsyncAnthropic(api_key=require_secret("ANTHROPIC_API_KEY")),
            tracer=tracer,
            max_tokens=int(cfg.max_tokens),
            effort=cfg.effort or None,
            max_tool_calls=int(cfg.max_tool_calls),
        )
    agent = build_desk_agent(cfg.model, google, github)
    return DeskAgent(swarm, agent, timezone=cfg.timezone, idle_seconds=int(cfg.session_idle_seconds))


async def text_loop(desk) -> None:
    print("Monika desk (text mode). Type /button to press the button, /quit to exit.")
    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if line in ("/quit", "/exit"):
            return
        reply = await desk.handle("", button=True) if line == "/button" else await desk.handle(line)
        if reply.text:
            print(f"Monika: {reply.text}")


async def voice_loop(desk, cfg) -> None:
    from monika.desk.audio import AlsaMic, OpenWakeWordDetector, play_wav
    from monika.desk.hardware import ButtonEventDetector, GpioButton, StatusLEDs, StatusOLED
    from monika.desk.runner import DeskRunner
    from monika.voice.stt import WhisperSTT
    from monika.voice.tts import PiperTTS

    mic = AlsaMic(cfg.mic_device)
    wake = OpenWakeWordDetector(cfg.wake_word, float(cfg.wake_threshold))
    stt = WhisperSTT(cfg.stt_model, language=cfg.stt_language)
    tts = PiperTTS(model_path=str(cfg.piper_voice))

    def say(text: str) -> None:
        path = tts.speak(text)
        if path:
            try:
                play_wav(path, cfg.speaker_device)
            finally:
                Path(path).unlink(missing_ok=True)

    def after_speaking() -> None:
        mic.flush()
        wake.reset()  # so Monika's own voice does not wake her

    runner = DeskRunner(
        desk, read_frame=mic.read_frame, is_wake=wake.is_wake, transcribe=stt.transcribe_bytes,
        say=say, oled=StatusOLED(cfg.oled_i2c_port, int(cfg.oled_i2c_address)),
        leds=StatusLEDs(int(cfg.led_count), int(cfg.led_spi_bus), int(cfg.led_spi_device)),
        confirm_window_seconds=float(cfg.confirm_window_seconds), after_speaking=after_speaking,
    )
    button = GpioButton(cfg.button_chip, int(cfg.button_line),
                        ButtonEventDetector(float(cfg.long_press_seconds)), runner.press)
    if not button.start():
        log.warning("No button. Wake word only, and writes need a spoken yes.")
    log.info("Monika desk ready")
    try:
        await runner.run_forever()
    finally:
        button.stop()
        runner.leds.off()


def _claw_bridge(args, demo: bool):
    from monika.claw.bridge import ClawBridge
    from monika.claw.queue import ProposalQueue
    from monika.claw.services import demo_tools, real_tools

    queue = ProposalQueue(args.claw_home)
    if demo:
        return ClawBridge(queue, lambda: demo_tools(queue.home))
    return ClawBridge(queue, lambda: real_tools(args.config))


def main(argv: list[str] | None = None) -> int:
    from monika.desk.logsafe import setup_logging

    parser = argparse.ArgumentParser(prog="monika-desk", description="Monika desk companion v1")
    parser.add_argument("--text", action="store_true", help="typed REPL instead of voice")
    parser.add_argument("--pc", action="store_true", help="desktop app instead of Pi hardware")
    parser.add_argument("--demo", action="store_true", help="with --pc: scripted replies, no keys")
    parser.add_argument("--port", type=int, default=0, help="with --pc: local port (default: any free one)")
    parser.add_argument("--no-window", action="store_true", help="with --pc: don't open a window")
    parser.add_argument("--claw", action="store_true",
                        help="with --pc: show OpenClaw's proposals (python -m monika.claw) for approval")
    parser.add_argument("--claw-home", default=None, help="with --claw: queue folder (~/.monika/claw)")
    parser.add_argument("--backend", choices=["anthropic", "ollama"], default="anthropic",
                        help="model backend: Claude API, or a local model on Ollama")
    parser.add_argument("--ollama-url", default="http://localhost:11434/v1",
                        help="with --backend ollama: OpenAI-compatible endpoint")
    parser.add_argument("--sentry", action="store_true",
                        help="send agent traces to Sentry (needs SENTRY_DSN)")
    parser.add_argument("--config", help="path to desk.toml")
    parser.add_argument("--secrets", default="/etc/monika/secrets.env", help="env file with API keys")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    if args.pc and args.demo:
        from monika.desk.pc_app import DemoDesk, run_app

        logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
        claw = _claw_bridge(args, demo=True) if args.claw else None
        run_app(DemoDesk(), model="demo", port=args.port, open_window=not args.no_window, claw=claw)
        return 0

    load_env_file(args.secrets)  # systemd already sets these. Manual runs read the file.
    setup_logging(logging.DEBUG if args.verbose else logging.INFO)
    try:
        cfg = load_config(args.config)
        validate_config(cfg)
        desk = build_agent(cfg, backend=args.backend, ollama_url=args.ollama_url, sentry=args.sentry)
    except (ConfigError, FileNotFoundError, RuntimeError) as e:
        print(f"monika-desk: {e}", file=sys.stderr)
        return 2
    except ImportError as e:
        print(f"monika-desk: missing package {e.name}. Run: pip install -e '.[desk]'", file=sys.stderr)
        return 2
    if args.pc:
        from monika.desk.pc_app import load_stt, run_app

        stt = load_stt(cfg.stt_model, cfg.stt_language)
        claw = _claw_bridge(args, demo=False) if args.claw else None
        run_app(desk, stt=stt, confirm_window_seconds=float(cfg.confirm_window_seconds),
                model=cfg.model, port=args.port, open_window=not args.no_window, claw=claw)
        return 0
    try:
        asyncio.run(text_loop(desk) if args.text else voice_loop(desk, cfg))
    finally:
        if args.sentry:
            from monika.core.sentry_tracing import flush

            flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

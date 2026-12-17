from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

import uvicorn

from .auth import MideaAuth
from .config import ALLOWED_REASONING_EFFORTS, ConfigError, load_config
from .server import create_app
from .upstream import MideaUpstream, UpstreamError

logger = logging.getLogger("midea_api_router")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Expose Midea AIMP DeepSeek through Codex Responses and Claude Code Messages APIs."
    )
    parser.add_argument(
        "--config",
        help="Path to router YAML config (default: router-config.yml)",
    )
    parser.add_argument("--host", help="Listen address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Listen port (default: 8787)")
    parser.add_argument("--api-url", help="Full Midea /chat/completions URL")
    parser.add_argument("--model", help="Default upstream Midea model id")
    parser.add_argument("--aigc-user", help="Midea account for the AIGC-USER header")
    parser.add_argument(
        "--api-key",
        help="Midea API key (prefer router-config.yml, env, or key file)",
    )
    parser.add_argument(
        "--api-key-file", help="File containing the Midea API key or credential JSON"
    )
    parser.add_argument(
        "--gateway-key", help="Local key required from Codex/Claude Code"
    )
    parser.add_argument(
        "--model-map", help="JSON object mapping client model ids to Midea model ids"
    )
    parser.add_argument(
        "--header",
        dest="headers",
        action="append",
        help="Additional upstream header in 'Name: Value' format (repeatable)",
    )
    parser.add_argument(
        "--reasoning-effort",
        choices=sorted(ALLOWED_REASONING_EFFORTS),
        help="Default reasoning effort when the client does not supply one",
    )
    parser.add_argument(
        "--max-tokens", type=int, help="Default max_tokens sent upstream"
    )
    parser.add_argument(
        "--expose-reasoning",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Stream Midea reasoning_content as Codex reasoning summaries",
    )
    parser.add_argument(
        "--timeout", type=float, help="Upstream read timeout in seconds"
    )
    parser.add_argument(
        "--connect-timeout", type=float, help="Upstream connect timeout in seconds"
    )
    parser.add_argument(
        "--trust-env",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Honor HTTP(S)_PROXY/NO_PROXY environment variables",
    )
    parser.add_argument(
        "--verify-tls",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Verify Midea upstream TLS certificates",
    )
    parser.add_argument("--tls-ca-file", help="Custom CA bundle for Midea upstream TLS")
    parser.add_argument("--log-level", help="Logging level (default: INFO)")
    parser.add_argument(
        "--check", action="store_true", help="Validate configuration and exit"
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help="Send a small live request to Midea and exit",
    )
    return parser


async def _probe(config) -> dict[str, Any]:
    auth = MideaAuth(config)
    upstream = MideaUpstream(config, auth)
    try:
        completion = await upstream.post_chat(
            {
                "model": config.model,
                "messages": [{"role": "user", "content": "只回复 OK"}],
                "stream": False,
                "max_tokens": 8,
                "reasoning_effort": "none",
            }
        )
    finally:
        await upstream.close()
    choices = completion.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        message = choices[0].get("message") or {}
        if isinstance(message, dict):
            content = str(message.get("content") or "")
    return {
        "status": "ok",
        "model": completion.get("model") or config.model,
        "content": content[:200],
        "usage": completion.get("usage"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    values = {key: value for key, value in vars(args).items() if value is not None}
    try:
        config = load_config(values)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.check:
        print(json.dumps(config.safe_summary(), ensure_ascii=False, indent=2))
        return 0

    if args.probe:
        try:
            result = asyncio.run(_probe(config))
        except UpstreamError as exc:
            print(f"Probe failed: {exc.message}", file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    logger.info(
        "Starting Midea router on http://%s:%s model=%s api=%s",
        config.host,
        config.port,
        config.model,
        config.api_url,
    )
    app = create_app(config)
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        log_level=config.log_level.lower(),
        access_log=False,
    )
    return 0

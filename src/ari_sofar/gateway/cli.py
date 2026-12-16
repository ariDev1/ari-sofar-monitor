"""Independent console entry point for the dedicated ARI RS485 gateway."""
from __future__ import annotations

import argparse
import os
import sys

from .config import GatewayConfigurationError, load_gateway_config
from .server import build_ssl_context, create_gateway_app, load_gateway_token


def parser():
    root = argparse.ArgumentParser(prog="ari-sofar-gateway")
    root.add_argument("--config", required=True,
                      help="Path to the local gateway configuration TOML file")
    root.add_argument("--check", action="store_true",
                      help="Validate configuration and exit without binding a socket")
    root.add_argument("--version", action="version",
                      version=_version())
    return root


def _version() -> str:
    try:
        from ari_sofar import __version__
        return __version__
    except Exception:
        return "0.0.0+unknown"


def _configure_logging():
    from ..observability import configure_logging
    return configure_logging()


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        config = load_gateway_config(args.config)
        token = load_gateway_token(config.server.token_file)
        ssl_context = build_ssl_context(config)
        app = create_gateway_app(config, token=token)
        if args.check:
            print(
                f"Gateway configuration valid: {len(config.channels)} channel(s), "
                f"bind {config.server.bind_address}:{config.server.port}, "
                f"TLS={'yes' if ssl_context is not None else 'no (loopback/SSH tunnel)'}",
                flush=True)
            return 0
        logger = _configure_logging()
        from aiohttp import web
        logger.info(
            "event=gateway_start channels=%d bind=%s port=%d tls=%s",
            len(config.channels), config.server.bind_address,
            config.server.port, ssl_context is not None)
        web.run_app(
            app, host=config.server.bind_address, port=config.server.port,
            ssl_context=ssl_context, handle_signals=True, access_log=None,
            print=lambda _banner: print(
                f"ARI SOFAR gateway {_version()}: "
                f"{'https' if ssl_context else 'http'}://{config.server.bind_address}:"
                f"{config.server.port}/ ({len(config.channels)} configured serial channel(s))",
                flush=True))
        return 0
    except (OSError, ValueError, GatewayConfigurationError) as exc:
        print(f"ari-sofar-gateway: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

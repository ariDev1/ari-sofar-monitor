"""Console entry point for the isolated bench restricted-command gateway."""
from __future__ import annotations

import argparse
import sys


def parser():
    root = argparse.ArgumentParser(prog="ari-sofar-command-gateway")
    root.add_argument("--config", required=True,
                      help="Path to the isolated bench command gateway TOML configuration")
    root.add_argument("--check", action="store_true",
                      help="Validate configuration/isolation/token and exit without binding")
    root.add_argument("--version", action="version", version=_version())
    return root


def _version() -> str:
    try:
        from ari_sofar import __version__
        return __version__
    except Exception:
        return "0.0.0+unknown"


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        from .config import load_command_gateway_config
        from .gateway import create_command_gateway_app, load_command_token
        config = load_command_gateway_config(args.config)
        token = load_command_token(config.server.command_token_file)
        app = create_command_gateway_app(config, token=token)
        if args.check:
            print(
                f"Bench command gateway configuration valid: isolated virtual "
                f"serial {config.bench.serial_path}, bind "
                f"{config.server.bind_address}:{config.server.port}, "
                f"device={config.policy.device_id}, "
                f"physical_inverter_connected=no",
                flush=True)
            return 0
        from aiohttp import web
        from ..observability import configure_logging
        logger = configure_logging()
        logger.info(
            "event=bench_command_gateway_start bind=%s port=%d serial=%s "
            "device=%s execution_classification=virtual_serial_bench",
            config.server.bind_address, config.server.port,
            config.bench.serial_path, config.policy.device_id)
        web.run_app(
            app, host=config.server.bind_address, port=config.server.port,
            handle_signals=True, access_log=None,
            print=lambda _banner: print(
                f"ARI SOFAR isolated bench command gateway {_version()}: "
                f"http://{config.server.bind_address}:{config.server.port}/ "
                f"(virtual serial {config.bench.serial_path}; bench only, "
                "not for production inverters)", flush=True))
        return 0
    except (OSError, ValueError) as exc:
        print(f"ari-sofar-command-gateway: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

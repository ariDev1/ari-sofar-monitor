"""Independent console entry point for the shadow ARI EMS controller."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import signal
import sys
import threading
import time

from . import SERVICE_NAME, VERSION
from .api import StatusApi, load_api_token
from .config import ControllerConfigError, load_controller_config
from .controller import ShadowController


def parser():
    root = argparse.ArgumentParser(prog=SERVICE_NAME)
    root.add_argument("--config", required=True,
                      help="Path to the shadow controller TOML configuration")
    root.add_argument("--check", action="store_true",
                      help="Validate configuration, credential files and paths without network")
    root.add_argument("--once", action="store_true",
                      help="Run one read-only shadow read/compare cycle and print status")
    root.add_argument("--version", action="version", version=VERSION)
    return root


def _check_config(config) -> None:
    if config.source == "snapshot":
        from ..gateway.security import load_owner_only_token
        if config.snapshot is None:
            raise ControllerConfigError("source='snapshot' requires snapshot settings")
        load_owner_only_token(config.snapshot.token_file)
    else:
        from ..transport.remote_rtu import load_token_file
        load_token_file(config.gateway.token_file)
    if config.api.enabled:
        load_api_token(config.resolved_api_token_file)
        if config.resolved_configuration_token_file:
            from ..gateway.security import load_owner_only_token
            load_owner_only_token(config.resolved_configuration_token_file)
    if config.execution.enabled:
        from .execution import load_autonomous_authorization
        from ..gateway.security import load_owner_only_token
        load_autonomous_authorization(config)
        if config.resolved_write_token_file:
            load_owner_only_token(config.resolved_write_token_file)
        if config.resolved_ownership_token_file:
            load_owner_only_token(config.resolved_ownership_token_file)
    # Parent of state/events must be creatable or already exist; do not create
    # or write anything during --check.
    state = Path(config.state_dir).expanduser()
    if state.exists() and not state.is_dir():
        raise ControllerConfigError(
            f"state_dir exists and is not a directory: {state}")


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        config = load_controller_config(args.config)
        if args.check:
            _check_config(config)
            public = config.public_dict()
            print(json.dumps({
                "configuration": "valid",
                "shadow_only": public["shadow_only"],
                "physical_write_capability": public["physical_write_capability"],
                "command_credentials_configured": public[
                    "command_credentials_configured"],
                "execution": public["execution"],
                "profile": config.profile,
                "desired": config.desired,
                "source": config.source,
                "gateway": config.gateway.public_dict(),
                "snapshot": (config.snapshot.public_dict()
                             if config.snapshot is not None else None),
                "api": config.api.public_dict(),
                "configuration_endpoint_authentication": (
                    "separate_owner_only_token"
                    if config.api.configuration_token_file else
                    "not_configured"),
                "enabled": config.enabled,
            }, sort_keys=True, indent=2))
            return 0
        if args.once:
            controller = ShadowController(config)
            try:
                report = controller.run_cycle()
                print(json.dumps(report, sort_keys=True, indent=2))
                return 0
            finally:
                controller.close()
        if not config.enabled:
            print(f"{SERVICE_NAME}: disabled by configuration (enabled=false)",
                  file=sys.stderr)
            return 0
        controller = ShadowController(config)
        api = None
        try:
            if config.api.enabled:
                token = load_api_token(config.resolved_api_token_file)
                api = StatusApi(config.api, controller, token=token)
                api.start()
            stop = threading.Event()

            def request_stop(signum, frame):  # noqa: ARG001
                stop.set()

            signal.signal(signal.SIGTERM, request_stop)
            signal.signal(signal.SIGINT, request_stop)
            print(f"{SERVICE_NAME} {VERSION} shadow active: device="
                  f"{config.device_id} profile={config.profile} "
                  f"poll={config.poll_interval_s:g}s "
                  f"physical_write_capability=false", flush=True)
            controller.run_forever(stop_event=stop)
        finally:
            if api is not None:
                api.stop()
            controller.close()
        return 0
    except (OSError, ValueError, ControllerConfigError) as exc:
        print(f"{SERVICE_NAME}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

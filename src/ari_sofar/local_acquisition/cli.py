"""Independent console entry point for the Phase 3B local acquisition owner."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import signal
import sys
import threading

from . import SERVICE_NAME, VERSION
from .api import LocalAcquisitionApi, load_local_api_token
from .config import load_local_acquisition_config
from .owner import LocalAcquisitionOwner


def parser():
    root = argparse.ArgumentParser(prog=SERVICE_NAME)
    root.add_argument("--config", required=True,
                      help="Path to local acquisition owner TOML configuration")
    root.add_argument("--check", action="store_true",
                      help="Validate configuration and credentials without network")
    root.add_argument("--once", action="store_true",
                      help="Run one scheduled local acquisition cycle and print snapshot")
    root.add_argument("--version", action="version", version=VERSION)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        config = load_local_acquisition_config(args.config)
        if args.check:
            from ..transport.remote_rtu import load_token_file
            load_token_file(config.gateway.token_file)
            read_api_token = None
            if config.api.enabled:
                read_api_token = load_local_api_token(
                    config.resolved_api_token_file)
            if config.pcu_commissioning.enabled:
                if not config.api.enabled:
                    raise ValueError(
                        "pcu_commissioning.enabled requires the loopback API")
                commission_token = load_local_api_token(
                    str(Path(config.pcu_commissioning.token_file).expanduser()))
                if read_api_token is not None and \
                        read_api_token == commission_token:
                    raise ValueError(
                        "pcu_commissioning.token_file must be distinct from "
                        "api.token_file")
                if not Path(config.pcu_commissioning.controller_config_token_file
                            ).expanduser().is_file():
                    raise ValueError(
                        "pcu_commissioning.controller_config_token_file is missing")
            if config.pcu_dual.enabled:
                auto_select_token = load_local_api_token(
                    str(Path(config.pcu_dual.command_token_file).expanduser()))
                if read_api_token is not None and \
                        auto_select_token == read_api_token:
                    raise ValueError(
                        "pcu_dual.command_token_file must be distinct from "
                        "api.token_file")
                from .ems_readiness import (
                    EmsExecutionReadinessClient, EmsReadinessError,
                )
                try:
                    EmsExecutionReadinessClient(
                        address=config.pcu_dual.controller_address,
                        port=config.pcu_dual.controller_port,
                        token_file=config.pcu_dual.controller_status_token_file,
                        use_tls=config.pcu_dual.controller_use_tls,
                        ca_file=config.pcu_dual.controller_ca_file,
                        network_timeout_s=config.pcu_dual.readiness_timeout_s,
                        max_age_s=config.pcu_dual.readiness_max_age_s)
                except EmsReadinessError as exc:
                    raise ValueError(
                        "pcu_dual execution readiness configuration invalid: "
                        f"{exc}") from exc
            state = Path(config.state_dir).expanduser()
            if state.exists() and not state.is_dir():
                raise ValueError(f"state_dir is not a directory: {state}")
            print(json.dumps({
                "configuration": "valid",
                "read_only": True,
                "physical_write_capability": False,
                "command_credentials_configured": False,
                "device_id": config.device_id,
                "gateway": config.gateway.public_dict(),
                "api": config.api.public_dict(),
                "recording": config.recording.public_dict(),
                "pcu_enabled": config.pcu_enabled,
                "pcu_commissioning": config.pcu_commissioning.public_dict(),
                "pcu_dual": config.pcu_dual.public_dict(),
                "scheduling": {
                    "poll_interval_s": config.poll_interval_s,
                    "cycle_budget_s": config.cycle_budget_s,
                    "state_interval_s": config.state_interval_s,
                    "dc_bus_interval_s": config.dc_bus_interval_s,
                    "mode_interval_s": config.mode_interval_s,
                    "battery_limits_interval_s": config.battery_limits_interval_s,
                    "passive_fault_bms_interval_s": config.passive_fault_bms_interval_s,
                    "pcu_interval_s": config.pcu_interval_s,
                    "pcu_enabled": config.pcu_enabled,
                    "mask_refresh_s": config.mask_refresh_s,
                },
            }, sort_keys=True, indent=2))
            return 0
        selector_authority = None
        ems_readiness_client = None
        if config.pcu_dual.enabled:
            from .pcu_dual import PcuAutomaticSelectorClient
            selector_authority = PcuAutomaticSelectorClient(
                address=config.gateway.address, port=config.gateway.port,
                gateway_channel=config.gateway.channel,
                slave_id=config.gateway.slave_id,
                device_id=config.device_id,
                firmware="V120005", protocol_version="01.36",
                token_file=config.pcu_dual.command_token_file,
                use_tls=config.gateway.use_tls, ca_file=config.gateway.ca_file,
                network_timeout_s=config.gateway.network_timeout_s,
                owner_id=f"pcu-dual:{config.owner_id}")
            from .ems_readiness import EmsExecutionReadinessClient
            ems_readiness_client = EmsExecutionReadinessClient(
                address=config.pcu_dual.controller_address,
                port=config.pcu_dual.controller_port,
                token_file=config.pcu_dual.controller_status_token_file,
                use_tls=config.pcu_dual.controller_use_tls,
                ca_file=config.pcu_dual.controller_ca_file,
                network_timeout_s=config.pcu_dual.readiness_timeout_s,
                max_age_s=config.pcu_dual.readiness_max_age_s)
        owner = LocalAcquisitionOwner(
            config, pcu_selector_authority=selector_authority,
            ems_readiness_client=ems_readiness_client)
        if args.once:
            try:
                print(json.dumps(owner.run_cycle(), sort_keys=True, indent=2))
                return 0
            finally:
                owner.close()
        if not config.enabled:
            print(f"{SERVICE_NAME}: disabled by configuration (enabled=false)",
                  file=sys.stderr)
            return 0
        api = None
        try:
            if config.api.enabled:
                token = load_local_api_token(config.resolved_api_token_file)
                api = LocalAcquisitionApi(config.api, owner, token=token)
                api.start()
            stop = threading.Event()

            def request_stop(signum, frame):  # noqa: ARG001
                stop.set()

            signal.signal(signal.SIGTERM, request_stop)
            signal.signal(signal.SIGINT, request_stop)
            print(f"{SERVICE_NAME} {VERSION} local acquisition active: "
                  f"device={config.device_id} poll={config.poll_interval_s:g}s "
                  f"read_only=true write_capability=false", flush=True)
            owner.run_forever(stop_event=stop)
        finally:
            if api is not None:
                api.stop()
            owner.close()
        return 0
    except (OSError, ValueError) as exc:
        print(f"{SERVICE_NAME}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

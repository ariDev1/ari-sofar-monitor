#!/usr/bin/env python3
"""Provision one owner-only workstation-local authorization template.

Dry-run by default.  ``--write`` creates/updates only the workstation-local
device-specific template file; it never creates an active physical
authorization, never transmits Modbus commands and never prints or copies
credential contents.  The referenced command token file must already exist
separately with owner-only permissions.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from ari_sofar.command.authorization_template import (
    AUTHORIZATION_TEMPLATE_DIR_ENV,
    default_authorization_template_path,
    provision_authorization_template,
    read_authorization_template,
    validate_authorization_template,
)
from ari_sofar.command.unbalanced_support import (
    PhysicalCommandError,
    validate_command_token_file,
)
from ari_sofar.devices import get_device, load_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True,
                        help="Configured selected inverter device_id")
    parser.add_argument("--gateway-channel", required=True)
    parser.add_argument("--gateway-address", required=True,
                        help="Workstation-accessible gateway address/tunnel endpoint")
    parser.add_argument("--gateway-port", required=True, type=int)
    parser.add_argument("--expected-serial-path", required=True,
                        help="Exact /dev/serial/by-id/... path bound by gateway")
    parser.add_argument("--command-token-file", required=True,
                        help="Existing owner-only command token file path (not value)")
    parser.add_argument("--config",
                        help="Optional monitor config.toml to verify device identity")
    parser.add_argument("--firmware")
    parser.add_argument("--protocol-version")
    parser.add_argument(
        "--template-dir",
        help=("Workstation-local template directory (default: "
              f"${AUTHORIZATION_TEMPLATE_DIR_ENV} or authorization directory)"))
    parser.add_argument("--write", action="store_true",
                        help="Create the owner-only template; default is dry-run")
    parser.add_argument("--replace", action="store_true",
                        help="Explicitly replace an existing template file")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        device = None
        if args.config:
            device = get_device(load_settings(args.config), args.device)
        payload = {
            "device_id": args.device,
            "gateway_channel": args.gateway_channel,
            "gateway_address": args.gateway_address,
            "gateway_port": args.gateway_port,
            "expected_serial_path": args.expected_serial_path,
            "command_token_file": args.command_token_file,
        }
        if args.firmware is not None:
            payload["firmware"] = args.firmware
        elif device is not None and getattr(device, "firmware", ""):
            payload["firmware"] = device.firmware
        if args.protocol_version is not None:
            payload["protocol_version"] = args.protocol_version
        elif device is not None and getattr(device, "protocol_version", ""):
            payload["protocol_version"] = device.protocol_version
        validated = validate_authorization_template(
            payload, device=device, expected_device_id=args.device)
        validate_command_token_file(validated["command_token_file"])
        if args.write:
            result = provision_authorization_template(
                validated, device=device, device_id=args.device,
                template_dir=args.template_dir, replace=args.replace)
        else:
            target = default_authorization_template_path(
                args.device, template_dir=args.template_dir)
            result = {
                "template_path": str(target),
                "device_id": args.device,
                "fields": sorted(validated),
                "owner_only": True,
                "dry_run": True,
                "active_authorization_created": False,
                "physical_transmission": False,
            }
            if target.exists():
                read_authorization_template(
                    target, device=device, expected_device_id=args.device)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (PhysicalCommandError, ValueError, OSError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

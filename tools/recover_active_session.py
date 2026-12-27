#!/usr/bin/env python3
"""Explicit two-step recovery of an unresolved inverter session; no default writes.

Run only under direct on-site operator authorization. Never run this concurrently
with another control process. All actions require the immutable captured
session file; preparation never transmits commands.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from ari_sofar.command.recovery import (
    RecoveryRefused, load_capture, prepare_authorization,
    production_local_ownership, production_preflight, recover,
)
from ari_sofar.ems.config import load_ems_config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", required=True, type=Path)
    parser.add_argument("--template", required=True, type=Path)
    parser.add_argument("--authorization", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--ems-config", required=True, type=Path)
    parser.add_argument("--base", default="http://127.0.0.1:8788")
    parser.add_argument("--operator", required=True)
    parser.add_argument("--on-site", action="store_true")
    parser.add_argument("--independent-shutdown-ready", action="store_true")
    parser.add_argument("--explicit-write-authorization", action="store_true")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--confirm-exact-restoration", action="store_true")
    args = parser.parse_args()
    if args.prepare == args.execute:
        parser.error("Choose exactly one of --prepare or --execute")
    capture = load_capture(args.capture)
    if not (args.on_site and args.independent_shutdown_ready and
            args.explicit_write_authorization):
        parser.error("All three explicit on-site safety confirmations are required")
    if args.prepare:
        prepared = prepare_authorization(
            capture, template_path=args.template,
            authorization_path=args.authorization, operator=args.operator,
            operator_on_site=True, independent_shutdown_ready=True,
            explicit_write_authorization=True)
        print("Restoration-only grant prepared (NO physical transmission):",
              prepared.authorization_id)
        return
    if not args.confirm_exact_restoration:
        parser.error("--execute additionally requires --confirm-exact-restoration")
    audit = Path(load_ems_config(args.ems_config).database).with_name(
        "ari-sofar-control-audit.sqlite")
    journal = args.journal or args.capture.with_name("restoration-attempt.json")
    if recover(
        capture, base=args.base, authorization_path=args.authorization,
        audit_path=audit,
        journal_path=journal,
        preflight_check=production_preflight(
            args.base, config_path=args.config, ems_config_path=args.ems_config,
            device_id=capture["device_id"]),
        local_ownership=production_local_ownership(
            args.config, device_id=capture["device_id"]),
    ):
        print("Physical original verified; preserve audit and reconcile/end session.")


if __name__ == "__main__":
    try:
        main()
    except RecoveryRefused as exc:
        raise SystemExit(f"RECOVERY REFUSED: {exc}") from exc

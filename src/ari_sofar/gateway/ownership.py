"""Gateway-enforced per-channel command ownership leases.

The gateway command endpoints require a live, matching exclusive lease before
any physical command readback or write is dispatched.  Normal FC03 monitoring
and shared acquisition remain independent of this command-only lease and are
never blocked merely because a command lease is active.

Leases are transient in-memory state: a gateway restart clears them and every
subsequent command fails closed as missing until clients explicitly reacquire
after fresh preflight.  Expired, released and revoked lease identities are
remembered in a bounded tombstone table so stale commands fail with explicit
expired/revoked categories instead of silently matching a later lease.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import socket
import ssl
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from .protocol import (
    COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT,
    COMMAND_OWNERSHIP_DEFAULT_TTL_S,
    COMMAND_OWNERSHIP_MAX_TTL_S,
    COMMAND_OWNERSHIP_MIN_TTL_S,
    COMMAND_OWNERSHIP_MODES,
    COMMAND_OWNERSHIP_RELEASE_ENDPOINT,
    COMMAND_OWNERSHIP_REVOKE_ENDPOINT,
    COMMAND_OWNERSHIP_STATUS_ENDPOINT,
    PROTOCOL_VERSION,
)
from .security import TokenFileError, load_owner_only_token

MAX_RESPONSE_BYTES = 65536
MAX_TOMBSTONES = 512


class CommandOwnershipError(RuntimeError):
    """Gateway command ownership refusal, never a device communication failure."""

    def __init__(self, message: str, *, category: str):
        super().__init__(message)
        self.category = category


def _iso_now(wall_clock: Callable[[], datetime]) -> str:
    value = wall_clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


@dataclass
class CommandOwnershipLease:
    lease_id: str
    channel: str
    slave_id: int
    device_id: str
    firmware: str
    protocol_version: str
    mode: str
    owner_id: str
    ttl_s: float
    acquired_mono: float
    expires_mono: float
    acquired_at: str
    renewed_at: str
    reason: str | None = None
    commissioning_selector_write_count: int = 0

    def matches_identity(self, *, channel: str, slave_id: int,
                         device_id: str, firmware: str,
                         protocol_version: str) -> bool:
        return (
            self.channel == channel and self.slave_id == slave_id and
            self.device_id == device_id and self.firmware == firmware and
            self.protocol_version == protocol_version
        )

    def to_public_dict(self, now: float) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "channel": self.channel,
            "slave_id": self.slave_id,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "mode": self.mode,
            "owner_id": self.owner_id,
            "ttl_s": self.ttl_s,
            "acquired_at": self.acquired_at,
            "renewed_at": self.renewed_at,
            "remaining_s": round(max(0.0, self.expires_mono - now), 3),
            "expired": now >= self.expires_mono,
            "released": False,
            "revoked": False,
            "active": now < self.expires_mono,
            "write_authority": True,
            "commissioning_selector_write_count":
                self.commissioning_selector_write_count,
        }


class CommandOwnershipStore:
    """Thread-safe exclusive per-channel command ownership store."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], datetime] | None = None,
                 max_tombstones: int = MAX_TOMBSTONES):
        self.clock = clock
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.max_tombstones = max(1, int(max_tombstones))
        self._lock = threading.RLock()
        self._active: dict[str, CommandOwnershipLease] = {}
        self._pcu_telemetry_leases: dict[str, CommandOwnershipLease] = {}
        self._tombstones: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.statistics = {
            "leases_acquired": 0,
            "leases_renewed": 0,
            "leases_released": 0,
            "leases_revoked": 0,
            "leases_expired": 0,
            "commands_validated": 0,
            "commands_rejected": 0,
            "commissioning_selector_writes": 0,
            "commissioning_write_limit_rejections": 0,
            "pcu_telemetry_leases_acquired": 0,
            "pcu_telemetry_leases_renewed": 0,
            "pcu_telemetry_leases_released": 0,
            "pcu_telemetry_leases_expired": 0,
            "pcu_telemetry_selector_writes": 0,
            "pcu_telemetry_write_limit_rejections": 0,
        }

    def _tombstone(self, lease: CommandOwnershipLease, *, status: str,
                   detail: str | None = None) -> None:
        record = {
            "lease_id": lease.lease_id,
            "channel": lease.channel,
            "mode": lease.mode,
            "owner_id": lease.owner_id,
            "status": status,
            "at": _iso_now(self.wall_clock),
        }
        if detail:
            record["detail"] = detail
        self._tombstones[lease.lease_id] = record
        self._tombstones.move_to_end(lease.lease_id)
        while len(self._tombstones) > self.max_tombstones:
            self._tombstones.popitem(last=False)

    def _prune_locked(self, now: float) -> None:
        for channel, lease in list(self._active.items()):
            if now >= lease.expires_mono:
                self._active.pop(channel, None)
                self.statistics["leases_expired"] += 1
                self._tombstone(lease, status="expired",
                                detail="lease TTL elapsed before validation")

    def _prune_pcu_telemetry_locked(self, now: float) -> None:
        for channel, lease in list(self._pcu_telemetry_leases.items()):
            if now >= lease.expires_mono:
                self._pcu_telemetry_leases.pop(channel, None)
                self.statistics["pcu_telemetry_leases_expired"] += 1
                self._tombstone(lease, status="expired",
                                detail="PCU telemetry lease TTL elapsed")

    def _pcu_telemetry_primary_active_locked(
            self, channel: str, now: float) -> CommandOwnershipLease | None:
        primary = self._active.get(channel)
        if primary is None or now >= primary.expires_mono or \
                primary.mode != "autonomous_control":
            return None
        return primary

    def _acquire_pcu_telemetry_locked(
            self, *, channel: str, slave_id: int, device_id: str,
            firmware: str, protocol_version: str, owner_id: str,
            ttl_s: float, reason: str | None) -> tuple[dict[str, Any], bool]:
        now = self.clock()
        self._prune_locked(now)
        self._prune_pcu_telemetry_locked(now)
        if self._pcu_telemetry_primary_active_locked(channel, now) is None:
            raise CommandOwnershipError(
                "PCU telemetry selector authority requires an active "
                "autonomous_control lease on the same channel",
                category="pcu_telemetry_requires_autonomous_control")
        existing = self._pcu_telemetry_leases.get(channel)
        if existing is not None:
            same = (
                existing.owner_id == owner_id and
                existing.mode == "pcu_telemetry_control" and
                existing.matches_identity(
                    channel=channel, slave_id=slave_id,
                    device_id=device_id, firmware=firmware,
                    protocol_version=protocol_version)
            )
            if not same:
                raise CommandOwnershipError(
                    f"Channel {channel} PCU telemetry selector authority is already "
                    f"held by {existing.owner_id}",
                    category="command_ownership_conflict")
            existing.ttl_s = float(ttl_s)
            existing.expires_mono = now + float(ttl_s)
            existing.renewed_at = _iso_now(self.wall_clock)
            if reason:
                existing.reason = reason
            self.statistics["pcu_telemetry_leases_renewed"] += 1
            return existing.to_public_dict(now), True
        lease = CommandOwnershipLease(
            lease_id=uuid.uuid4().hex,
            channel=channel, slave_id=slave_id, device_id=device_id,
            firmware=firmware, protocol_version=protocol_version,
            mode="pcu_telemetry_control", owner_id=owner_id, ttl_s=float(ttl_s),
            acquired_mono=now, expires_mono=now + float(ttl_s),
            acquired_at=_iso_now(self.wall_clock),
            renewed_at=_iso_now(self.wall_clock), reason=reason)
        self._pcu_telemetry_leases[channel] = lease
        self.statistics["pcu_telemetry_leases_acquired"] += 1
        return lease.to_public_dict(now), False

    def acquire(self, *, channel: str, slave_id: int, device_id: str,
                firmware: str, protocol_version: str, mode: str,
                owner_id: str, ttl_s: float = COMMAND_OWNERSHIP_DEFAULT_TTL_S,
                reason: str | None = None) -> tuple[dict[str, Any], bool]:
        if mode not in COMMAND_OWNERSHIP_MODES:
            raise CommandOwnershipError(
                "Unsupported command ownership mode",
                category="command_ownership_mismatch")
        ttl = float(ttl_s)
        if not (COMMAND_OWNERSHIP_MIN_TTL_S <= ttl <=
                COMMAND_OWNERSHIP_MAX_TTL_S):
            raise CommandOwnershipError(
                "Command ownership ttl_s is outside the bounded range",
                category="command_ownership_invalid")
        with self._lock:
            if mode == "pcu_telemetry_control":
                return self._acquire_pcu_telemetry_locked(
                    channel=channel, slave_id=slave_id,
                    device_id=device_id, firmware=firmware,
                    protocol_version=protocol_version, owner_id=owner_id,
                    ttl_s=ttl, reason=reason)
            now = self.clock()
            self._prune_locked(now)
            existing = self._active.get(channel)
            if existing is not None:
                same = (
                    existing.owner_id == owner_id and
                    existing.mode == mode and
                    existing.matches_identity(
                        channel=channel, slave_id=slave_id,
                        device_id=device_id, firmware=firmware,
                        protocol_version=protocol_version)
                )
                if not same:
                    raise CommandOwnershipError(
                        f"Channel {channel} command ownership is already held "
                        f"by {existing.mode}:{existing.owner_id}",
                        category="command_ownership_conflict")
                existing.ttl_s = ttl
                existing.expires_mono = now + ttl
                existing.renewed_at = _iso_now(self.wall_clock)
                if reason:
                    existing.reason = reason
                self.statistics["leases_renewed"] += 1
                return existing.to_public_dict(now), True
            lease = CommandOwnershipLease(
                lease_id=uuid.uuid4().hex,
                channel=channel, slave_id=slave_id, device_id=device_id,
                firmware=firmware, protocol_version=protocol_version,
                mode=mode, owner_id=owner_id, ttl_s=ttl,
                acquired_mono=now, expires_mono=now + ttl,
                acquired_at=_iso_now(self.wall_clock),
                renewed_at=_iso_now(self.wall_clock), reason=reason)
            self._active[channel] = lease
            self.statistics["leases_acquired"] += 1
            return lease.to_public_dict(now), False

    def validate(self, *, ownership: Mapping[str, Any] | None,
                 channel: str, slave_id: int, device_id: str,
                 firmware: str, protocol_version: str
                 ) -> tuple[str, str] | None:
        with self._lock:
            now = self.clock()
            self._prune_locked(now)
            self._prune_pcu_telemetry_locked(now)
            if not isinstance(ownership, Mapping):
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_required",
                        "Command ownership lease is required")
            lease_id = ownership.get("lease_id")
            owner_id = ownership.get("owner_id")
            mode = ownership.get("mode")
            if not all(isinstance(item, str) and item for item in (
                    lease_id, owner_id, mode)):
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_required",
                        "Command ownership lease identity is incomplete")
            if mode == "pcu_telemetry_control":
                if self._pcu_telemetry_primary_active_locked(channel, now) is None:
                    self.statistics["commands_rejected"] += 1
                    return ("pcu_telemetry_requires_autonomous_control",
                            "PCU telemetry selector authority requires an active "
                            "autonomous_control lease on the same channel")
                active = self._pcu_telemetry_leases.get(channel)
                if active is None:
                    tomb = self._tombstones.get(lease_id)
                    self.statistics["commands_rejected"] += 1
                    if tomb is not None:
                        if tomb.get("status") == "expired":
                            return ("command_ownership_expired",
                                    "PCU telemetry selector lease has expired")
                        return ("command_ownership_revoked",
                                "PCU telemetry selector lease was released or revoked")
                    return ("command_ownership_missing",
                            "No active PCU telemetry selector lease for channel")
                if active.lease_id != lease_id:
                    self.statistics["commands_rejected"] += 1
                    return ("command_ownership_mismatch",
                            "PCU telemetry selector lease_id does not match")
                if active.owner_id != owner_id or active.mode != mode:
                    self.statistics["commands_rejected"] += 1
                    return ("command_ownership_mismatch",
                            "PCU telemetry selector lease owner/mode mismatch")
                if not active.matches_identity(
                        channel=channel, slave_id=slave_id, device_id=device_id,
                        firmware=firmware, protocol_version=protocol_version):
                    self.statistics["commands_rejected"] += 1
                    return ("command_ownership_mismatch",
                            "PCU telemetry selector lease identity mismatch")
                if now >= active.expires_mono:
                    self._prune_pcu_telemetry_locked(now)
                    self.statistics["commands_rejected"] += 1
                    return ("command_ownership_expired",
                            "PCU telemetry selector lease has expired")
                self.statistics["commands_validated"] += 1
                return None
            active = self._active.get(channel)
            if active is None:
                tomb = self._tombstones.get(lease_id)
                if tomb is not None:
                    self.statistics["commands_rejected"] += 1
                    if tomb.get("status") == "expired":
                        return ("command_ownership_expired",
                                "Command ownership lease has expired")
                    return ("command_ownership_revoked",
                            "Command ownership lease was released or revoked")
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_missing",
                        f"No active command ownership lease for channel {channel}")
            if active.lease_id != lease_id:
                tomb = self._tombstones.get(lease_id)
                if tomb is not None:
                    self.statistics["commands_rejected"] += 1
                    if tomb.get("status") == "expired":
                        return ("command_ownership_expired",
                                "Command ownership lease has expired")
                    return ("command_ownership_revoked",
                            "Command ownership lease was released or revoked")
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_mismatch",
                        "Command ownership lease_id does not match the active lease")
            if active.owner_id != owner_id or active.mode != mode:
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_mismatch",
                        "Command ownership owner_id/mode does not match the active lease")
            if not active.matches_identity(
                    channel=channel, slave_id=slave_id, device_id=device_id,
                    firmware=firmware, protocol_version=protocol_version):
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_mismatch",
                        "Command ownership lease identity/channel/slave does not match")
            if now >= active.expires_mono:
                self._prune_locked(now)
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_expired",
                        "Command ownership lease has expired")
            self.statistics["commands_validated"] += 1
            return None

    def consume_commissioning_selector_write(
            self, *, channel: str, lease_id: str, owner_id: str,
            mode: str, max_writes: int = 2) -> tuple[str, str] | None:
        """Atomically consume one bounded selector write on the active lease.

        Called under the serial channel lock immediately before physical FC16
        dispatch, after normal ownership validation.  Failed/uncertain
        transmissions still consume the bounded budget; no request is retried.
        """
        with self._lock:
            now = self.clock()
            self._prune_locked(now)
            active = self._active.get(channel)
            if active is None:
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_missing",
                        f"No active command ownership lease for channel {channel}")
            if (active.lease_id != lease_id or active.owner_id != owner_id or
                    active.mode != mode):
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_mismatch",
                        "Command ownership lease does not match for commissioning write")
            if mode != "commissioning_control":
                self.statistics["commands_rejected"] += 1
                return ("command_credential_scope_mismatch",
                        "Only the dedicated commissioning credential may write 0x6044")
            if now >= active.expires_mono:
                self._prune_locked(now)
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_expired",
                        "Command ownership lease has expired")
            if active.commissioning_selector_write_count >= int(max_writes):
                self.statistics["commissioning_write_limit_rejections"] += 1
                self.statistics["commands_rejected"] += 1
                return ("commissioning_write_limit_exceeded",
                        "At most two selector writes are permitted per "
                        "commissioning ownership transaction")
            active.commissioning_selector_write_count += 1
            self.statistics["commissioning_selector_writes"] += 1
            self.statistics["commands_validated"] += 1
            return None

    def consume_pcu_telemetry_selector_write(
            self, *, channel: str, lease_id: str, owner_id: str,
            mode: str, max_writes: int = 2) -> tuple[str, str] | None:
        """Consume one bounded selector write under dedicated telemetry authority."""
        with self._lock:
            now = self.clock()
            self._prune_locked(now)
            self._prune_pcu_telemetry_locked(now)
            if self._pcu_telemetry_primary_active_locked(channel, now) is None:
                self.statistics["commands_rejected"] += 1
                return ("pcu_telemetry_requires_autonomous_control",
                        "PCU telemetry selector authority requires an active "
                        "autonomous_control lease on the same channel")
            active = self._pcu_telemetry_leases.get(channel)
            if active is None or active.lease_id != lease_id or \
                    active.owner_id != owner_id or active.mode != mode or \
                    mode != "pcu_telemetry_control":
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_mismatch",
                        "PCU telemetry selector lease does not match for write")
            if now >= active.expires_mono:
                self._prune_pcu_telemetry_locked(now)
                self.statistics["commands_rejected"] += 1
                return ("command_ownership_expired",
                        "PCU telemetry selector lease has expired")
            if active.commissioning_selector_write_count >= int(max_writes):
                self.statistics["pcu_telemetry_write_limit_rejections"] += 1
                self.statistics["commands_rejected"] += 1
                return ("pcu_telemetry_write_limit_exceeded",
                        "At most two selector writes are permitted per "
                        "PCU telemetry authority lease")
            active.commissioning_selector_write_count += 1
            self.statistics["pcu_telemetry_selector_writes"] += 1
            self.statistics["commands_validated"] += 1
            return None

    def release(self, *, channel: str, lease_id: str, owner_id: str,
                mode: str, reason: str | None = None) -> dict[str, Any]:
        with self._lock:
            now = self.clock()
            self._prune_locked(now)
            self._prune_pcu_telemetry_locked(now)
            if mode == "pcu_telemetry_control":
                active = self._pcu_telemetry_leases.get(channel)
                if active is None:
                    tomb = self._tombstones.get(lease_id)
                    if tomb is not None and tomb.get("owner_id") == owner_id and \
                            tomb.get("mode") == mode:
                        return {
                            "lease_id": lease_id, "channel": channel,
                            "mode": mode, "owner_id": owner_id,
                            "released": True, "already_inactive": True,
                            "active": False, "remaining_s": 0.0,
                        }
                    raise CommandOwnershipError(
                        "No active PCU telemetry selector lease to release",
                        category="command_ownership_missing")
                if active.lease_id != lease_id or active.owner_id != owner_id:
                    raise CommandOwnershipError(
                        "PCU telemetry selector release does not match the active lease",
                        category="command_ownership_mismatch")
                self._pcu_telemetry_leases.pop(channel, None)
                self.statistics["pcu_telemetry_leases_released"] += 1
                self._tombstone(active, status="released", detail=reason)
                return {
                    **active.to_public_dict(now),
                    "released": True, "revoked": False, "active": False,
                    "remaining_s": 0.0,
                }
            active = self._active.get(channel)
            if active is None:
                tomb = self._tombstones.get(lease_id)
                if tomb is not None and tomb.get("owner_id") == owner_id and \
                        tomb.get("mode") == mode:
                    return {
                        "lease_id": lease_id, "channel": channel,
                        "mode": mode, "owner_id": owner_id,
                        "released": True, "already_inactive": True,
                        "active": False, "remaining_s": 0.0,
                    }
                raise CommandOwnershipError(
                    "No active command ownership lease to release",
                    category="command_ownership_missing")
            if (active.lease_id != lease_id or active.owner_id != owner_id or
                    active.mode != mode):
                raise CommandOwnershipError(
                    "Command ownership release does not match the active lease",
                    category="command_ownership_mismatch")
            self._active.pop(channel, None)
            self.statistics["leases_released"] += 1
            self._tombstone(active, status="released", detail=reason)
            return {
                **active.to_public_dict(now),
                "released": True, "revoked": False, "active": False,
                "remaining_s": 0.0,
            }

    def revoke(self, *, channel: str, lease_id: str,
               reason: str | None = None,
               mode: str | None = None) -> dict[str, Any]:
        with self._lock:
            now = self.clock()
            self._prune_locked(now)
            active = self._active.get(channel)
            if active is None:
                tomb = self._tombstones.get(lease_id)
                if tomb is not None:
                    if mode is not None and tomb.get("mode") != mode:
                        raise CommandOwnershipError(
                            "Command credential scope does not match lease mode",
                            category="command_credential_scope_mismatch")
                    return {
                        "lease_id": lease_id, "channel": channel,
                        "mode": tomb.get("mode"), "owner_id": tomb.get("owner_id"),
                        "revoked": True, "already_inactive": True,
                        "active": False, "remaining_s": 0.0,
                    }
                raise CommandOwnershipError(
                    "No active command ownership lease to revoke",
                    category="command_ownership_missing")
            if mode is not None and active.mode != mode:
                raise CommandOwnershipError(
                    "Command credential scope does not match active lease mode",
                    category="command_credential_scope_mismatch")
            if active.lease_id != lease_id:
                raise CommandOwnershipError(
                    "Command ownership revoke does not match the active lease",
                    category="command_ownership_mismatch")
            self._active.pop(channel, None)
            self.statistics["leases_revoked"] += 1
            self._tombstone(active, status="revoked", detail=reason)
            return {
                **active.to_public_dict(now),
                "revoked": True, "released": False, "active": False,
                "remaining_s": 0.0,
            }

    def status(self, *, now: float | None = None) -> dict[str, Any]:
        with self._lock:
            current = self.clock() if now is None else float(now)
            self._prune_locked(current)
            self._prune_pcu_telemetry_locked(current)
            active = [lease.to_public_dict(current)
                      for lease in self._active.values()]
            pcu_telemetry = [lease.to_public_dict(current)
                             for lease in self._pcu_telemetry_leases.values()]
            return {
                "ownership_enforced": True,
                "normal_reads_require_ownership": False,
                "missing_lease_fails_closed": True,
                "active_leases": active,
                "active": {lease.channel: lease.to_public_dict(current)
                           for lease in self._active.values()},
                "pcu_telemetry_leases": pcu_telemetry,
                "pcu_telemetry_active": {
                    lease.channel: lease.to_public_dict(current)
                    for lease in self._pcu_telemetry_leases.values()},
                "statistics": dict(self.statistics),
                "tombstone_count": len(self._tombstones),
                "physical_transmission": False,
            }


class CommandOwnershipClientError(RuntimeError):
    """HTTP/schema failure from the gateway command ownership endpoints."""

    def __init__(self, message: str, *, category: str = "ownership_error",
                 status: int | None = None,
                 envelope: Mapping[str, Any] | None = None,
                 outcome_unknown: bool = False):
        super().__init__(message)
        self.category = category
        self.status = status
        self.envelope = dict(envelope or {})
        self.outcome_unknown = bool(outcome_unknown)


class CommandOwnershipClient:
    """Blocking client for explicit gateway command ownership leases."""

    def __init__(self, *, address: str, port: int, device_id: str,
                 firmware: str, protocol_version: str,
                 gateway_channel: str, slave_id: int,
                 token_file: str | Path | None = None,
                 token: str | None = None,
                 use_tls: bool = False, ca_file: str | None = None,
                 network_timeout_s: float = 4.0):
        if token is None:
            if token_file is None:
                raise CommandOwnershipClientError(
                    "Command ownership token_file is required",
                    category="configuration_error")
            try:
                token = load_owner_only_token(token_file)
            except TokenFileError as exc:
                raise CommandOwnershipClientError(
                    f"Command ownership token invalid: {exc}",
                    category="configuration_error") from exc
        if not isinstance(token, str) or not token:
            raise CommandOwnershipClientError(
                "Command ownership token must be non-empty",
                category="configuration_error")
        if not use_tls and address not in ("127.0.0.1", "::1", "localhost"):
            raise CommandOwnershipClientError(
                "Plaintext command ownership endpoint must be loopback",
                category="configuration_error")
        self.address = str(address)
        self.port = int(port)
        self.device_id = device_id
        self.firmware = firmware
        self.protocol_version = protocol_version
        self.gateway_channel = gateway_channel
        self.slave_id = int(slave_id)
        self.use_tls = bool(use_tls)
        self.ca_file = ca_file
        self.network_timeout_s = max(0.1, float(network_timeout_s))
        self._token = token
        self._ssl_context = None
        if self.use_tls:
            try:
                self._ssl_context = ssl.create_default_context(cafile=ca_file)
                self._ssl_context.check_hostname = True
                self._ssl_context.verify_mode = ssl.CERT_REQUIRED
            except (OSError, ssl.SSLError) as exc:
                raise CommandOwnershipClientError(
                    f"Command ownership TLS configuration invalid: {exc}",
                    category="configuration_error") from exc

    def _identity(self) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "device_id": self.device_id,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "channel": self.gateway_channel,
            "slave_id": self.slave_id,
        }

    def _request(self, method: str, path: str,
                 payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        body = None if payload is None else json.dumps(
            dict(payload), separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
            "Connection": "close",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection = None
        sent = False
        try:
            if self.use_tls:
                connection = http.client.HTTPSConnection(
                    self.address, self.port,
                    timeout=self.network_timeout_s,
                    context=self._ssl_context)
            else:
                connection = http.client.HTTPConnection(
                    self.address, self.port,
                    timeout=self.network_timeout_s)
            connection.request(method, path, body=body, headers=headers)
            sent = True
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            status = response.status
        except (socket.timeout, TimeoutError) as exc:
            raise CommandOwnershipClientError(
                f"Command ownership network timeout: {exc}",
                category="network_timeout", outcome_unknown=bool(sent)) from exc
        except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
            raise CommandOwnershipClientError(
                f"Command ownership transport failure: "
                f"{type(exc).__name__}: {exc}",
                category="transport_error",
                outcome_unknown=bool(sent)) from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        if len(raw) > MAX_RESPONSE_BYTES:
            raise CommandOwnershipClientError(
                "Command ownership response exceeded bound",
                category="invalid_response", status=status,
                outcome_unknown=True)
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise CommandOwnershipClientError(
                "Command ownership response is not valid JSON",
                category="invalid_response", status=status,
                outcome_unknown=bool(sent)) from exc
        if not isinstance(envelope, dict):
            raise CommandOwnershipClientError(
                "Command ownership response must be a JSON object",
                category="invalid_response", status=status,
                outcome_unknown=True)
        if envelope.get("request_status") != "success":
            category = str(envelope.get("error_category") or "ownership_error")
            raise CommandOwnershipClientError(
                str(envelope.get("error_message") or category),
                category=category, status=status, envelope=envelope)
        return envelope

    def _validate_common_response(self, envelope: Mapping[str, Any], *,
                                  request_id: str, operation: str) -> None:
        if (envelope.get("protocol") != PROTOCOL_VERSION or
                envelope.get("request_id") != request_id or
                envelope.get("operation") != operation or
                envelope.get("device_id") != self.device_id or
                envelope.get("firmware") != self.firmware or
                envelope.get("protocol_version") != self.protocol_version or
                envelope.get("channel") != self.gateway_channel or
                envelope.get("slave_id") != self.slave_id):
            raise CommandOwnershipClientError(
                "Command ownership response identity/operation mismatch",
                category="invalid_response", envelope=envelope)

    @staticmethod
    def _validate_lease_record(record: Any, *, owner_id: str | None = None,
                               mode: str | None = None,
                               channel: str, slave_id: int,
                               device_id: str, firmware: str,
                               protocol_version: str) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise CommandOwnershipClientError(
                "Command ownership response lacks lease object",
                category="invalid_response")
        required = (
            "lease_id", "channel", "slave_id", "device_id", "firmware",
            "protocol_version", "mode", "owner_id",
        )
        if any(key not in record for key in required):
            raise CommandOwnershipClientError(
                "Command ownership lease response is incomplete",
                category="invalid_response")
        if (record.get("channel") != channel or
                record.get("slave_id") != slave_id or
                record.get("device_id") != device_id or
                record.get("firmware") != firmware or
                record.get("protocol_version") != protocol_version):
            raise CommandOwnershipClientError(
                "Command ownership lease identity mismatch",
                category="invalid_response")
        if owner_id is not None and record.get("owner_id") != owner_id:
            raise CommandOwnershipClientError(
                "Command ownership lease owner mismatch",
                category="invalid_response")
        if mode is not None and record.get("mode") != mode:
            raise CommandOwnershipClientError(
                "Command ownership lease mode mismatch",
                category="invalid_response")
        if not isinstance(record.get("lease_id"), str) or not record["lease_id"]:
            raise CommandOwnershipClientError(
                "Command ownership lease_id is invalid",
                category="invalid_response")
        return dict(record)

    def acquire(self, *, mode: str, owner_id: str, ttl_s: float,
                reason: str | None = None,
                request_id: str | None = None) -> dict[str, Any]:
        request_id = request_id or str(uuid.uuid4())
        payload = {**self._identity(), "request_id": request_id,
                   "mode": mode, "owner_id": owner_id, "ttl_s": float(ttl_s)}
        if reason is not None:
            payload["reason"] = str(reason)
        envelope = self._request(
            "POST", COMMAND_OWNERSHIP_ACQUIRE_ENDPOINT, payload)
        self._validate_common_response(
            envelope, request_id=request_id, operation="ownership_acquire")
        lease = self._validate_lease_record(
            envelope.get("ownership"), owner_id=owner_id, mode=mode,
            channel=self.gateway_channel, slave_id=self.slave_id,
            device_id=self.device_id, firmware=self.firmware,
            protocol_version=self.protocol_version)
        if lease.get("active") is not True:
            raise CommandOwnershipClientError(
                "Command ownership acquire response is not active",
                category="invalid_response", envelope=envelope)
        return {**envelope, "ownership": lease}

    def release(self, *, lease_id: str, owner_id: str, mode: str,
                reason: str | None = None,
                request_id: str | None = None) -> dict[str, Any]:
        request_id = request_id or str(uuid.uuid4())
        payload = {**self._identity(), "request_id": request_id,
                   "lease_id": lease_id, "owner_id": owner_id, "mode": mode}
        if reason is not None:
            payload["reason"] = str(reason)
        envelope = self._request(
            "POST", COMMAND_OWNERSHIP_RELEASE_ENDPOINT, payload)
        self._validate_common_response(
            envelope, request_id=request_id, operation="ownership_release")
        ownership = envelope.get("ownership")
        if not isinstance(ownership, dict) or \
                ownership.get("lease_id") != lease_id or \
                ownership.get("released") is not True:
            raise CommandOwnershipClientError(
                "Command ownership release response is invalid",
                category="invalid_response", envelope=envelope)
        return envelope

    def revoke(self, *, lease_id: str, reason: str | None = None,
               request_id: str | None = None) -> dict[str, Any]:
        request_id = request_id or str(uuid.uuid4())
        payload = {**self._identity(), "request_id": request_id,
                   "lease_id": lease_id}
        if reason is not None:
            payload["reason"] = str(reason)
        envelope = self._request(
            "POST", COMMAND_OWNERSHIP_REVOKE_ENDPOINT, payload)
        self._validate_common_response(
            envelope, request_id=request_id, operation="ownership_revoke")
        ownership = envelope.get("ownership")
        if not isinstance(ownership, dict) or \
                ownership.get("lease_id") != lease_id or \
                ownership.get("revoked") is not True:
            raise CommandOwnershipClientError(
                "Command ownership revoke response is invalid",
                category="invalid_response", envelope=envelope)
        return envelope

    def status(self) -> dict[str, Any]:
        envelope = self._request("GET", COMMAND_OWNERSHIP_STATUS_ENDPOINT)
        if (envelope.get("protocol") != PROTOCOL_VERSION or
                envelope.get("request_status") != "success" or
                envelope.get("operation") != "ownership_status" or
                not isinstance(envelope.get("ownership"), dict)):
            raise CommandOwnershipClientError(
                "Command ownership status response is invalid",
                category="invalid_response", envelope=envelope)
        return envelope

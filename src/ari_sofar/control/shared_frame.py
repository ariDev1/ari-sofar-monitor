"""One owner publication for a Viewer control evaluation. No Viewer history writes."""
from collections.abc import Mapping
from datetime import datetime, timezone

from ..ems.adapter import ProductionMeasurementAdapter
from ..ems.models import iso_now, parse_timestamp
from ..ems_controller.config import SnapshotSourceConfig
from ..ems_controller.plan import (
    BLOCK_SPECS, MASK_SPECS, PARTIAL_FAULT_1_18_SPEC,
    mask_self_bits_set, supported_runs,
)
from ..ems_controller.snapshot_client import SnapshotReadClient
from ..ems_controller.timestamp_integrity import check_evidence_timestamps
from ..faults import decode_fault_words
from ..device_ids import ARI_DEVICE_ID, LABOR_DEVICE_ID

OWNER_CONFIG_KEYS = (
    "energy_management_mode", "passive_manual_gdes", "passive_battery_min",
    "passive_battery_max", "passive_timeout", "passive_timeout_action",
)
MASK_ALIASES = {"remote_control_mask": "remote1_mask"}
_VERIFIED_READBACK_KINDS = frozenset({
    "physical_command_verified_readback", "physical_command_readback",
})


def shared(device):
    return getattr(device, "transport", None) == "shared_snapshot"


def _record(block, words, value):
    return dict(raw_words=words, value=value, raw_address=block["address"],
                observed_at=block["response_received_at"], kind="owner_snapshot",
                source="local_acquisition_snapshot")


def _record_time(record):
    if not isinstance(record, Mapping):
        return None
    return parse_timestamp(record.get("observed_at"))


class OwnerFrame(ProductionMeasurementAdapter):
    """Reuse the production normalization, BMS semantics and validation."""
    name = "shared_snapshot"

    def __init__(self, runtime, device, *, partial=False):
        self.queries = self
        queries_source = getattr(runtime, "queries", None)
        if queries_source is not None:
            queries_source = getattr(queries_source, "path", queries_source)
        try:
            self.static = ProductionMeasurementAdapter(queries_source)
        except Exception:
            self.static = ProductionMeasurementAdapter(None)
        self.latest_data = {"cycle": None}
        self.records = {}
        self.config = {}
        self.error = None
        self.session = None
        self.sequence = None
        self.generated_at = None
        from ..web import snapshot_views
        try:
            client = snapshot_views.snapshot_client_for_device(device)
            try:
                reader = SnapshotReadClient(SnapshotSourceConfig(
                    network_timeout_s=getattr(device, "network_timeout_s", None) or 4),
                    client=client)
                with reader.stable_snapshot():
                    snap = reader.pinned_publication()
                    self._project(snap, device, runtime.catalogues[device.id],
                                  reader, partial)
            finally:
                client.close()
        except Exception as exc:  # fail closed on any snapshot/projection error
            self.latest_data = {"cycle": None}
            self.records.clear()
            self.config.clear()
            self.sequence = None
            self.session = None
            self.generated_at = None
            self.error = type(exc).__name__

    def latest(self, device_id):
        return self.latest_data

    def latest_internal(self, device_id):
        return {}

    def _latest_auxiliary(self, device_id, parameter_ids):
        return {k: self.records[k] for k in parameter_ids if k in self.records}

    def _latest_diagnostic(self, device_id, kind, parameter_ids):
        # Only static commissioned limits may come from the Viewer.
        if kind in ("device_metadata", "diagnostics_battery_configured_limits"):
            return self.static._latest_diagnostic(device_id, kind, parameter_ids)
        return self._latest_auxiliary(device_id, parameter_ids)

    def _project(self, snap, device, catalogue, reader, partial):
        from ..web.snapshot_views import snapshot_to_latest
        gateway = snap["gateway"]
        session = gateway["gateway_session_id"]
        now = datetime.now(timezone.utc)
        generated = parse_timestamp(snap["generated_at"])
        if (snap["device_id"] != device.id or not isinstance(session, str)
                or not session.strip() or generated is None
                or not 0 <= (now - generated).total_seconds() <= 5):
            raise ValueError("invalid publication")
        self.sequence = snap["sequence"]
        self.session = session
        self.generated_at = snap["generated_at"]
        blocks = snap["blocks"]
        projected = snapshot_to_latest(snap, device, catalogue)
        if projected["snapshot"]["decode_withheld"]:
            raise ValueError("invalid source")
        for key, block in blocks.items():
            if key.startswith("pcu_") or block.get("outcome") != "success":
                continue
            prov = block.get("provenance") or {}
            if (prov.get("device_id") != device.id or
                    prov.get("gateway_session_id") != session or
                    prov.get("gateway_channel") != gateway["channel"] or
                    prov.get("gateway_slave_id") != gateway["slave_id"]):
                raise ValueError("inconsistent block provenance")
        self.latest_data = projected
        self.latest_data["measurements"] = [
            m for m in projected["measurements"] if m.get("fresh") is True
            and not m.get("stale") and parse_timestamp(m.get("response_received_at"))
            and parse_timestamp(m["response_received_at"]) <= generated]
        from ..derived import derived
        self.latest_data["derived"] = derived(self.latest_data["measurements"],
                                               reference_time=generated.isoformat())
        masks = {}
        for key, spec in MASK_SPECS.items():
            b = blocks.get(key, {})
            if self._valid(b, spec, now, generated, 360) and mask_self_bits_set(
                    b["raw_words"], spec.address):
                masks[key] = b["raw_words"]
                self.records[key] = _record(b, b["raw_words"], b["raw_words"])
        partial_fault_present = False
        partial_spec = PARTIAL_FAULT_1_18_SPEC
        partial_block = blocks.get(partial_spec.name, {})
        partial_mask = masks.get(partial_spec.mask_name)
        if isinstance(partial_block, Mapping) and partial_mask and \
                partial_block.get("address") == partial_spec.address and \
                partial_block.get("count") == partial_spec.count and \
                supported_runs(
                    partial_spec, partial_mask,
                    MASK_SPECS[partial_spec.mask_name].address) == (
                        (partial_spec.address, partial_spec.count),) and \
                self._valid(partial_block, partial_spec, now, generated, 15):
            self._add(partial_spec.name, partial_block,
                      partial_block["raw_words"])
            partial_fault_present = True
        for key in ("energy_storage_mode", "passive_schedule", "passive_timeout_action",
                    "battery_current_limits", "bms_realtime", "bms_alarms", "bms_version",
                    "fault_words_19_30", "fault_words_1_18"):
            spec = BLOCK_SPECS[key]
            block = blocks.get(key, {})
            mask = masks.get(spec.mask_name)
            if not mask or block.get("address") != spec.address or block.get("count") != spec.count:
                continue
            runs = supported_runs(spec, mask, MASK_SPECS[spec.mask_name].address)
            if runs == ((spec.address, spec.count),):
                if not self._valid(block, spec, now, generated, 360 if key == "bms_version" else 15):
                    continue
                words = block["raw_words"]
            elif (partial and key == "fault_words_1_18" and
                  not partial_fault_present and runs == ((0x0405, 12),)
                  and block.get("outcome") == "unsupported_by_mask"
                  and reader._partial_supported(block, 0x0405, 12)):
                response = reader.read(0x0405, 12)
                if (not response.ok or response.source != "local_acquisition_on_demand"
                        or type(response.snapshot_sequence) is not int
                        or response.snapshot_sequence < self.sequence
                        or (response.provenance or {}).get("gateway_session_id") != session):
                    continue
                words = response.raw_words
                block = dict(block, response_received_at=response.response_received_at)
                key = "fault_words_1_18_0405"
            else:
                continue
            self._add(key, block, words)

    @staticmethod
    def _valid(block, spec, now, generated, limit):
        raw = block.get("raw_words")
        if (block.get("outcome") != "success" or block.get("fresh") is not True
                or block.get("address") != spec.address or block.get("count") != spec.count
                or not isinstance(raw, list) or len(raw) != spec.count
                or any(type(w) is not int or not 0 <= w <= 65535 for w in raw)):
            return False
        check = check_evidence_timestamps(
            block.get("response_received_at"), block.get("request_started_at"),
            now=now, max_age_s=limit, label=spec.name, invalid_category="invalid")
        return check.ok and check.parsed <= generated

    def _add(self, key, block, words):
        fields = {}
        value = words[0]
        if key.startswith("fault_words_"):
            value = {"faults": decode_fault_words(dict(enumerate(words, block["address"])))}
        elif key == "bms_realtime":
            for j in (0, 1):
                word = words[6 + j]
                fields[f"bms_protection_{j}"] = {
                    "parameter_id": f"bms_protection_{j}",
                    "address": block["address"] + 6 + j,
                    "raw_words": [word], "value": word, "unit": "flags"}
        elif key == "bms_alarms":
            combined = ((words[0] << 16) | words[1]) if len(words) >= 2 else words[0]
            fields["bms_alarms"] = {
                "parameter_id": "bms_alarms",
                "address": block["address"],
                "raw_words": list(words), "value": combined,
                "unit": "flags", "scale": 1, "data_type": "U32",
                "word_order": "high_first"}
        elif key == "battery_current_limits":
            for j, direction in enumerate(("charge", "discharge")):
                field_name = f"battery_{direction}_current_limit"
                scaled = words[j] / 100.0
                fields[field_name] = {
                    "parameter_id": field_name,
                    "address": block["address"] + j,
                    "raw_words": [words[j]], "value": scaled,
                    "decoded_candidate": scaled, "unit": "A", "scale": 0.01,
                    "data_type": "U16", "semantic_status": "documented_unverified",
                    "sign_status": "not_applicable"}
        self.records[key] = _record(block, words, {"fields": fields} if fields else value)
        settings = {
            "energy_storage_mode": (("energy_management_mode", 1),),
            "passive_schedule": (("passive_manual_gdes", 2), ("passive_battery_min", 2),
                                 ("passive_battery_max", 2)),
            "passive_timeout_action": (("passive_timeout", 1), ("passive_timeout_action", 1)),
        }
        for j, (name, width) in enumerate(settings.get(key, ())):
            raw = words[j*width:(j+1)*width]
            val = raw[0] if width == 1 else int.from_bytes(
                b"".join(w.to_bytes(2, "big") for w in raw), "big", signed=True)
            self.config[name] = dict(_record(block, raw, val),
                                     raw_address=block["address"] + j*width)

    def frame_for_device(self, device, **kwargs):
        kwargs["now"] = iso_now()
        frame = super().frame_for_device(device, **kwargs)
        for measurement in frame.measurements.values():
            if measurement.source in ("production_measurement",
                                        "production_diagnostic_evidence",
                                        "production_auxiliary_evidence",
                                        "production_derived"):
                if not measurement.name.startswith("battery_configured_"):
                    measurement.source = "local_acquisition_snapshot"
                    measurement.provenance.update(owner_sequence=self.sequence,
                                                  gateway_session_id=self.session)
        mask_provenance = {}
        for key in MASK_SPECS:
            record = self.records.get(key)
            if isinstance(record, Mapping):
                mask_provenance[key] = {
                    name: record.get(name) for name in (
                        "observed_at", "kind", "raw_address", "raw_words",
                        "source")}
        frame.metadata.update(
            owner_sequence=self.sequence, owner_session=self.session,
            owner_error=self.error,
            owner_generated_at=self.generated_at,
            owner_configuration=self.config,
            owner_derived=(self.latest_data.get("derived") or {}),
            owner_masks={k: self.records.get(k, {}).get("raw_words")
                         for k in MASK_SPECS},
            owner_mask_provenance=mask_provenance)
        return frame


def adapter_for(runtime, device, *, partial=False):
    if shared(device):
        return OwnerFrame(runtime, device, partial=partial)
    return ProductionMeasurementAdapter(runtime.queries)


def overlay(evidence, frame):
    """Apply one owner publication while keeping newer verified readbacks."""
    metadata = getattr(frame, "metadata", None)
    if not isinstance(metadata, Mapping) or "owner_configuration" not in metadata:
        return evidence
    owner_error = bool(metadata.get("owner_error"))
    owner_generated = metadata.get("owner_generated_at")

    config = dict(evidence.get("configuration_readback") or {})
    if owner_error:
        for key in OWNER_CONFIG_KEYS:
            config.pop(key, None)
    else:
        owner_config = metadata.get("owner_configuration") or {}
        for key in OWNER_CONFIG_KEYS:
            owner_record = owner_config.get(key)
            persisted = config.get(key)
            keep_persisted = False
            if (isinstance(persisted, Mapping) and
                    str(persisted.get("kind") or "") in
                    _VERIFIED_READBACK_KINDS):
                persisted_ts = _record_time(persisted)
                owner_ts = _record_time(owner_record)
                if persisted_ts is not None:
                    if owner_ts is not None:
                        keep_persisted = persisted_ts > owner_ts
                    else:
                        generated_ts = parse_timestamp(owner_generated)
                        keep_persisted = bool(
                            generated_ts is not None and
                            persisted_ts > generated_ts)
            if keep_persisted:
                continue
            if owner_record is not None:
                config[key] = owner_record
            else:
                config.pop(key, None)

    masks = dict(evidence.get("capability_evidence") or {})
    provenance = dict(masks.get("provenance") or {})
    owner_masks = metadata.get("owner_masks")
    owner_mask_provenance = metadata.get("owner_mask_provenance") or {}
    if isinstance(owner_masks, Mapping):
        for key, words in owner_masks.items():
            names = [key]
            alias = MASK_ALIASES.get(key)
            if alias:
                names.append(alias)
            for name in names:
                if owner_error or words is None:
                    masks[name] = None
                    provenance.pop(name, None)
                else:
                    masks[name] = words
                    source = owner_mask_provenance.get(key)
                    if isinstance(source, Mapping):
                        provenance[name] = dict(source)
    if provenance:
        masks["provenance"] = provenance
    elif "provenance" in masks:
        masks["provenance"] = provenance
    return dict(evidence, configuration_readback=config,
                capability_evidence=masks)


def manual_guard(runtime, device):
    """Status only. Never invoke a handover action from a readiness check."""
    if not shared(device) or device.id not in (
            ARI_DEVICE_ID, LABOR_DEVICE_ID):
        return {}
    unavailable = dict(blocked=True, state="unknown",
                       reason="Fresh EMS ownership status required before manual control.")
    from ..web.ems_controller import ems_controller_proxy_for_device
    proxy = ems_controller_proxy_for_device(runtime, device.id)
    if not proxy:
        return unavailable
    try:
        if not proxy.config.enabled:
            return unavailable
        execution = proxy.client.request("GET", "/v1/execution",
                                         token_file=proxy.config.status_token_file)
        if not isinstance(execution, Mapping):
            return unavailable
        reported_device_id = execution.get("device_id")
        if isinstance(reported_device_id, str) and reported_device_id and \
                reported_device_id != device.id:
            return unavailable
        publication = execution.get("status_publication")
        if not isinstance(publication, Mapping):
            return unavailable
        if (publication.get("fresh") is not True or
                publication.get("execution_status_fresh") is not True):
            return unavailable
        ownership = execution.get("ownership")
        held = ownership.get("held") if isinstance(ownership, Mapping) else None
        released = (
            execution.get("state") == "manual_ownership" and held is False
            and execution.get("active_regulation") is False
            and "unresolved_write" in execution
            and execution["unresolved_write"] is None
            and execution.get("restoration_failed") is False
            and execution.get("state_persistence_failed") is not True
            and execution.get("execution_state_corrupt") is not True
            and execution.get("recovery_required") is not True)
        return dict(blocked=not released, state=execution.get("state"), held=held,
                    used=execution.get("write_count_boot"),
                    limit=execution.get("max_writes_per_boot"),
                    reserve=execution.get("restoration_write_reserve"),
                    restoration_required=execution.get("restoration_required"),
                    reason="" if released else
                    "EMS handover required. Use EMS Controller → Manual Control and verify release.")
    except Exception:  # fail closed on any proxy/transport/response failure
        return unavailable

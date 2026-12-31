"""Control-readiness and restricted interactive control API.

Physical read-only readiness routes remain GET-only.  The interactive routes
expose session request, proposal editing, command review, apply/restore
preparation and event markers; they never transmit a physical Modbus command
while the execution prerequisites remain unresolved.
"""
from __future__ import annotations

import json

import asyncio
from pathlib import Path
import time
from collections.abc import Mapping

from aiohttp import web

from ari_sofar.control.shared_frame import adapter_for, overlay
from ari_sofar.ems.config import default_disabled_config
from ari_sofar.ems.models import iso_now, parse_timestamp
from ari_sofar.web.keys import RUNTIME
from ari_sofar.control.evidence import read_persisted_control_evidence
from ari_sofar.control.freshness import DEFAULT_FRESHNESS_POLICY
from ari_sofar.control.readiness import evaluate_control_readiness
from ari_sofar.control.interactive import control_events as _control_events
from ari_sofar.control.interactive import activity_log as _activity_log
from ari_sofar.control.profiles import (
    ControlProfileRepository, build_control_profile,
    build_reproduction_plan, compare_profiles,
    eligible_profile_propose_values)
from ari_sofar.control import system_log as _system_log
from ari_sofar.control.progress import Operation


def _runtime(request):
    return request.app[RUNTIME]


def _device(request):
    device_id = request.match_info.get("device_id", request.query.get("device"))
    device = next((d for d in _runtime(request).settings.devices
                   if d.id == device_id), None)
    if device is None:
        raise web.HTTPNotFound(text="Unknown device")
    return device


def _manager(request):
    return _runtime(request).interactive_control


async def _run_control_operation(runtime, fn, *args):
    """Run a mutating control operation outside the shared default API pool."""
    executor = getattr(runtime, "control_executor", None)
    if executor is not None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(executor, fn, *args)
    return await asyncio.to_thread(fn, *args)


def _device_control_lock(runtime, device_id: str) -> asyncio.Lock:
    """One async admission lock per device so queued requests hold no worker."""
    locks = getattr(runtime, "_control_device_locks", None)
    if locks is None:
        locks = {}
        runtime._control_device_locks = locks
    lock = locks.get(device_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[device_id] = lock
    return lock


async def _acquire_device_control_slot(runtime, device_id: str):
    """Acquire a per-device slot while remaining responsive to shutdown."""
    if getattr(runtime, "_shutdown_started", False):
        return None
    lock = _device_control_lock(runtime, device_id)
    while True:
        if getattr(runtime, "_shutdown_started", False):
            return None
        try:
            await asyncio.wait_for(lock.acquire(), timeout=0.05)
            break
        except asyncio.TimeoutError:
            continue
    if getattr(runtime, "_shutdown_started", False):
        lock.release()
        return None
    return lock


async def _json_object(request):
    if not request.can_read_body:
        return {}
    try:
        body = await request.json()
    except Exception as exc:
        raise web.HTTPBadRequest(text="Invalid JSON request body") from exc
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="Request body must be a JSON object")
    return body


def _readiness_payload(runtime, device) -> dict:
    config = getattr(runtime, "ems_config", None) or default_disabled_config()
    options = config.validation.validation_options()
    options["freshness_policy"] = DEFAULT_FRESHNESS_POLICY
    adapter = adapter_for(runtime, device)
    frame = adapter.frame_for_device(device, now=iso_now(),
                                     validation_options=options)
    evidence = read_persisted_control_evidence(runtime.queries.path, device.id)
    evidence = overlay(evidence, frame)
    ownership_status = ("monitoring_acquisition_active"
                        if getattr(runtime, "ownership", None) is not None
                        else "not_established")
    report = evaluate_control_readiness(
        frame,
        policy=DEFAULT_FRESHNESS_POLICY,
        device=device, transport=getattr(device, "transport", None),
        firmware=getattr(device, "firmware", None),
        capability_evidence=evidence.get("capability_evidence") or {},
        operator_authorization=None,
        ownership_status=ownership_status,
        configuration_readback=evidence.get("configuration_readback") or {},
        watchdog_status={"status": "unverified",
                         "physical_verification": False},
        restoration_plan_status={
            "status": "not_prepared",
            "note": "read-only readiness endpoint does not capture a live snapshot"},
        required_measurements=(
            "pcc_active_power_total_w", "battery_power_w",
            "battery_voltage_v", "battery_current_a", "battery_soc_pct",
            "battery_temperature_c", "dc_bus_voltage_v",
            "inverter_operating_state", "energy_management_mode",
            "fault_indicators"))
    payload = report.to_dict()
    payload.update({
        "contract": "ems_control_readiness_v1",
        "configuration_readback_evidence": evidence.get("configuration_readback") or {},
        "capability_evidence_provenance": evidence.get("provenance") or {},
        "persisted_evidence_read_only": True,
    })
    return payload


def _record_authorization_outcome(runtime, device, result, *, kind):
    try:
        success = isinstance(result, Mapping) and \
            result.get("request_status") == "success"
        categories = {
            "grant": ("authorization_granted", "authorization_refused"),
            "restoration_grant": ("restoration_authorization_granted",
                                  "restoration_authorization_refused"),
            "revoke": ("authorization_revoked", "authorization_revoke_failed"),
        }[kind]
        event_type = categories[0] if success else categories[1]
        message = (f"Control {kind.replace('_', ' ')} "
                   f"{'granted' if success else 'refused'}")
        if not success and isinstance(result, Mapping):
            detail = result.get("error_message") or result.get("error_category")
            if detail:
                message += f": {detail}"
        runtime.record_system_event(
            event_type=event_type, message=message,
            category="control",
            severity="SUCCESS" if success and kind != "revoke" else (
                "INFO" if success else "WARNING"),
            source="Control", provenance="operator_action",
            device_id=device.id,
            verification_status="granted" if success else "refused",
            metadata={
                "authorization_kind": kind,
                "request_status": (result.get("request_status")
                                   if isinstance(result, Mapping) else None),
                "error_category": (result.get("error_category")
                                   if isinstance(result, Mapping) else None),
            })
    except Exception:
        pass


def _ems_controller_proxy(runtime, device_id=None):
    try:
        from ari_sofar.web.ems_controller import (
            ems_controller_proxy_for_device)
        proxy = ems_controller_proxy_for_device(runtime, device_id)
        if proxy is not None:
            return proxy
    except Exception:
        pass
    proxy = getattr(runtime, "ems_controller_proxy", None)
    if proxy is not None:
        return proxy
    try:
        from ari_sofar.web.ems_controller import (
            EmsControllerProxy, EmsControllerViewConfig)
        proxy = EmsControllerProxy(EmsControllerViewConfig())
    except Exception:
        proxy = None
    return proxy


def _ems_transfer_preview(runtime, device) -> dict:
    from ari_sofar.control.ems_transfer import capture_candidate_from_runtime
    candidate = capture_candidate_from_runtime(runtime, device)
    ems = {
        "configured": False,
        "online": False,
        "status": "unavailable",
        "device_id": None,
        "device_match": False,
        "configuration_authorization_available": None,
        "configuration_authorization_reason": None,
        "existing_profile": None,
        "previous_profile": None,
        "rollback_available": False,
        "error": None,
    }
    proxy = _ems_controller_proxy(runtime, getattr(device, "id", None))
    if proxy is None:
        ems["error"] = {
            "category": "controller_proxy_unavailable",
            "message": "EMS controller proxy is not available",
        }
    else:
        auth_check = getattr(
            proxy, "configuration_authorization_status", None)
        if callable(auth_check):
            try:
                auth_available, auth_reason = auth_check()
                ems["configuration_authorization_available"] = bool(
                    auth_available)
                ems["configuration_authorization_reason"] = auth_reason
            except Exception as exc:
                ems["configuration_authorization_available"] = False
                ems["configuration_authorization_reason"] = type(exc).__name__
        try:
            config_payload = proxy.configuration_payload()
            ems["configured"] = bool(config_payload.get("configured"))
            ems["online"] = bool(config_payload.get("online"))
            ems["status"] = ("online" if ems["online"] else
                             config_payload.get("service_status") or "offline")
            ems["error"] = config_payload.get("error")
            configuration = config_payload.get("configuration") or {}
            if not isinstance(configuration, Mapping):
                configuration = {}
            ems["device_id"] = configuration.get("device_id")
            ems["device_match"] = bool(
                ems["device_id"] == device.id)
            ems["existing_profile"] = configuration.get("desired")
            ems["previous_profile"] = configuration.get("previous_profile")
            ems["rollback_available"] = bool(
                configuration.get("rollback_available"))
            ems["profile"] = configuration.get("profile")
            ems["storage"] = configuration.get("storage")
        except Exception as exc:
            ems["error"] = {"category": "controller_proxy_error",
                            "message": str(exc)}
    blockers = list(candidate.get("blockers") or [])
    if not ems["configured"]:
        blockers.append("ems_controller_not_configured")
    elif not ems["online"]:
        blockers.append("ems_controller_offline")
    else:
        if not ems["device_match"]:
            blockers.append("ems_controller_device_mismatch")
        if ems.get("profile") != "fixed_passive":
            blockers.append("ems_controller_profile_mismatch")
    if ems.get("configuration_authorization_available") is False:
        blockers.append("ems_controller_configuration_auth_unavailable")
    blockers = list(dict.fromkeys(blockers))
    existing_profile = ems["existing_profile"]
    proposed_profile = candidate.get("values")
    no_change = bool(
        existing_profile is not None and proposed_profile is not None and
        dict(existing_profile) == dict(proposed_profile))
    from ari_sofar.control.ems_transfer import blocker_message
    ready = bool(candidate.get("ready") and ems["configured"] and
                 ems["online"] and not blockers)
    return {
        "contract": "ems_transfer_preview_v1",
        "device_id": device.id,
        "profile": "fixed_passive",
        "candidate": candidate,
        "ems": ems,
        "existing_profile": existing_profile,
        "proposed_profile": proposed_profile,
        "no_change": no_change,
        "will_change": bool(
            existing_profile is not None and proposed_profile is not None and
            not no_change),
        "rollback_available": ems["rollback_available"],
        "previous_profile": ems["previous_profile"],
        "ready": ready,
        "blockers": blockers,
        "blocker_messages": [blocker_message(item) for item in blockers],
        "source": "persisted_verified_fc03_readback",
        "shadow_reference_only": True,
        "physical_write_capability": False,
        "physical_transmission": False,
        "restoration_obligations_unchanged": True,
        "note": ("Preview only: no inverter command or EMS change is made "
                 "until explicit confirmation of the verified digest."),
    }


async def control_ems_transfer_preview(request):
    runtime = _runtime(request)
    device = _device(request)
    payload = await asyncio.to_thread(_ems_transfer_preview, runtime, device)
    return web.json_response(payload)


async def control_ems_transfer_confirm(request):
    runtime = _runtime(request)
    device = _device(request)
    body = await _json_object(request)
    if body.get("confirm") is not True:
        raise web.HTTPBadRequest(text="confirm=true is required")
    supplied_digest = body.get("digest")
    if not isinstance(supplied_digest, str) or len(supplied_digest) < 32:
        raise web.HTTPBadRequest(text="verified candidate digest is required")
    preview = await asyncio.to_thread(_ems_transfer_preview, runtime, device)
    candidate = preview["candidate"]
    from ari_sofar.control.ems_transfer import blocker_message
    if not candidate.get("ready"):
        messages = preview.get("blocker_messages") or [
            blocker_message(item) for item in preview.get("blockers") or []]
        message = (messages[0] if messages else
                   "Current settings are stale, unverified, or unsupported. "
                   "Review the refreshed settings.")
        return web.json_response({
            "contract": "ems_transfer_result_v1",
            "transferred": False,
            "confirmation_required": False,
            "error": {
                "category": "stale_unverified_or_unsupported_settings",
                "message": message,
            },
            "blockers": preview["blockers"],
            "blocker_messages": messages,
            "candidate": candidate,
            "physical_transmission": False,
            "shadow_reference_only": True,
        }, status=409)
    if candidate.get("digest") != supplied_digest:
        return web.json_response({
            "contract": "ems_transfer_result_v1",
            "transferred": False,
            "confirmation_required": True,
            "error": {
                "category": "candidate_changed_or_stale",
                "message": ("Settings changed after this preview. Review the "
                            "refreshed settings before confirming."),
            },
            "current_digest": candidate.get("digest"),
            "blockers": ["candidate_changed_or_stale"],
            "blocker_messages": [blocker_message("candidate_changed_or_stale")],
            "physical_transmission": False,
            "shadow_reference_only": True,
        }, status=409)
    if not preview["ready"]:
        messages = preview.get("blocker_messages") or [
            "EMS Controller is offline. No profile change was made."]
        return web.json_response({
            "contract": "ems_transfer_result_v1",
            "transferred": False,
            "error": {
                "category": "ems_controller_unavailable",
                "message": messages[0],
            },
            "blockers": preview["blockers"],
            "blocker_messages": messages,
            "physical_transmission": False,
            "shadow_reference_only": True,
        }, status=503)
    manager = getattr(runtime, "interactive_control", None)
    before = (manager.session_transfer_state(device.id)
              if manager is not None and
              hasattr(manager, "session_transfer_state") else None)
    proxy = _ems_controller_proxy(runtime, getattr(device, "id", None))
    try:
        if proxy is None:
            raise RuntimeError("EMS controller proxy is not available")
        result = await asyncio.to_thread(
            proxy.transfer_verified_profile, {
                "contract": candidate.get("contract"),
                "device_id": candidate.get("device_id"),
                "profile": "fixed_passive",
                "desired": candidate.get("values"),
                "evidence": candidate.get("evidence"),
                "digest": candidate.get("digest"),
                "source": candidate.get("source"),
                "active_manual_session": candidate.get(
                    "active_manual_session"),
                "uncertain_physical_writes": candidate.get(
                    "uncertain_physical_writes"),
            })
    except Exception as exc:
        category = getattr(exc, "category", "transfer_failed")
        status = (400 if category == "configuration_rejected" or
                  getattr(exc, "status", None) == 400 else 503)
        if status == 400:
            message = str(exc) or "Settings were rejected by the EMS Controller."
        elif category in ("controller_unavailable", "timeout",
                          "authentication_error", "configuration_error"):
            message = ("EMS Controller is unavailable or could not authenticate. "
                       "No profile change was confirmed.")
        elif category in ("controller_rejected", "readback_verification_failed"):
            message = ("EMS Controller could not verify the stored profile. "
                       "Review its status before retrying.")
        else:
            message = "Transfer could not be completed. Please try again."
        if "{" in message or "}" in message:
            message = ("Transfer could not be completed. Please review the "
                       "settings and try again.")
        return web.json_response({
            "contract": "ems_transfer_result_v1",
            "transferred": False,
            "error": {"category": category, "message": message},
            "physical_transmission": False,
            "shadow_reference_only": True,
        }, status=status)
    after = (manager.session_transfer_state(device.id)
             if manager is not None and
             hasattr(manager, "session_transfer_state") else None)
    returned_configuration = result.get("configuration")
    if not isinstance(returned_configuration, Mapping) or \
            returned_configuration.get("device_id") != device.id or \
            returned_configuration.get("profile") != "fixed_passive":
        return web.json_response({
            "contract": "ems_transfer_result_v1",
            "transferred": False,
            "error": {
                "category": "ems_controller_device_mismatch",
                "message": (
                    "EMS Controller returned configuration for a different "
                    "inverter or profile; no profile change was confirmed."),
            },
            "configuration": result.get("configuration"),
            "physical_transmission": False,
            "shadow_reference_only": True,
        }, status=503)
    if not result.get("readback", {}).get("verified"):
        return web.json_response({
            "contract": "ems_transfer_result_v1",
            "transferred": False,
            "error": {
                "category": "readback_verification_failed",
                "message": ("Stored profile could not be verified after the "
                            "request. Review EMS Controller status before retrying."),
            },
            "configuration": result.get("configuration"),
            "physical_transmission": False,
            "shadow_reference_only": True,
        }, status=503)
    no_change = bool(result.get("no_change") or
                     (result.get("transfer") or {}).get("no_change"))
    changed = bool(result.get("changed") or
                   (result.get("transfer") or {}).get("changed"))
    return web.json_response({
        "contract": "ems_transfer_result_v1",
        "transferred": True,
        "changed": changed and not no_change,
        "no_change": no_change,
        "candidate": candidate,
        "existing_profile_before": preview["existing_profile"],
        "proposed_profile": candidate.get("values"),
        "configuration": result.get("configuration"),
        "readback": result.get("readback"),
        "previous_profile": result.get("previous_profile"),
        "rollback_available": bool(result.get("rollback_available")),
        "transfer": result.get("transfer"),
        "manual_session_before": before,
        "manual_session_after": after,
        "restoration_obligations_unchanged": before == after,
        "shadow_reference_only": True,
        "physical_write_capability": False,
        "physical_transmission": False,
        "no_inverter_command_transmitted": True,
        "message": (
            "Already matches the stored EMS profile; verified with no change made."
            if no_change else
            "Stored EMS profile updated and verified."),
    })


async def control_readiness(request):
    return web.json_response(await asyncio.to_thread(
        _readiness_payload, _runtime(request), _device(request)))


async def control_state(request):
    device = _device(request)
    view = (request.query.get("view") or "full").strip().lower()
    if view not in ("full", "summary"):
        raise web.HTTPBadRequest(text="view must be full or summary")
    summary = view == "summary"
    payload = await asyncio.to_thread(
        _manager(request).state, device.id, summary=summary)
    import gzip as _gzip
    import hashlib as _hashlib
    body = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    etag = '"' + _hashlib.sha256(body).hexdigest() + '"'
    headers = {
        "ETag": etag,
        "Cache-Control": "private, no-cache",
        "Vary": "Accept-Encoding",
    }
    if_none_match = request.headers.get("If-None-Match") or ""
    if any(item.strip() == etag for item in if_none_match.split(",")):
        return web.Response(status=304, headers=headers)
    encoded = body
    accept = request.headers.get("Accept-Encoding") or ""
    if len(body) > 1024 and "gzip" in accept.lower():
        encoded = _gzip.compress(body, compresslevel=6)
        headers["Content-Encoding"] = "gzip"
    return web.Response(
        body=encoded, status=200, content_type="application/json",
        charset="utf-8", headers=headers)


def _profile_repository(runtime) -> ControlProfileRepository:
    path = Path(runtime.queries.path).with_name("ari-sofar-control-profiles")
    return ControlProfileRepository(path)


def _profile_device(runtime, device_id):
    device = next((item for item in runtime.settings.devices
                   if item.id == device_id), None)
    if device is None:
        raise web.HTTPNotFound(text="Unknown device")
    return device


async def control_profiles_list(request):
    runtime = _runtime(request)
    profiles = await asyncio.to_thread(
        _profile_repository(runtime).list)
    return web.json_response({
        "contract": "control_configuration_profile_list_v1",
        "research_only": True,
        "physical_transmission": False,
        "profiles": profiles,
    })


async def control_profile_save(request):
    runtime = _runtime(request)
    body = await _json_object(request)
    name = body.get("name")
    device_id = body.get("device_id") or request.query.get("device_id")
    if not isinstance(device_id, str) or not device_id:
        raise web.HTTPBadRequest(text="device_id is required")
    _profile_device(runtime, device_id)
    state = await asyncio.to_thread(
        _manager(request).state, device_id)
    try:
        profile = await asyncio.to_thread(
            build_control_profile, state, name=name,
            label=body.get("label"), notes=body.get("notes"),
            tags=body.get("tags") or (),
            use_active_session_verified=bool(
                body.get("use_active_session_verified", False)))
        saved = await asyncio.to_thread(
            _profile_repository(runtime).save, profile,
            overwrite=bool(body.get("overwrite", False)))
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response({
        "contract": "control_configuration_profile_save_v1",
        "device_id": device_id,
        "profile": profile,
        "saved": saved,
        "physical_transmission": False,
        "physical_write_capability": False,
    })


async def control_profile_get(request):
    runtime = _runtime(request)
    name = request.match_info.get("profile_name")
    try:
        profile = await asyncio.to_thread(
            _profile_repository(runtime).load, name)
    except FileNotFoundError as exc:
        raise web.HTTPNotFound(text=str(exc)) from exc
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response({
        "contract": "control_configuration_profile_get_v1",
        "profile": profile,
        "physical_transmission": False,
    })


async def control_profile_compare(request):
    runtime = _runtime(request)
    body = await _json_object(request)
    left_name = body.get("left")
    right_name = body.get("right")
    device_id = body.get("device_id")
    repo = _profile_repository(runtime)
    try:
        left = await asyncio.to_thread(repo.load, left_name)
        if right_name:
            right = await asyncio.to_thread(repo.load, right_name)
        elif isinstance(device_id, str) and device_id:
            _profile_device(runtime, device_id)
            state = await asyncio.to_thread(
                _manager(request).state, device_id)
            right = await asyncio.to_thread(
                build_control_profile, state, name="current",
                label="Current persisted/verified state")
        else:
            raise web.HTTPBadRequest(
                text="right profile name or device_id is required")
        comparison = await asyncio.to_thread(
            compare_profiles, left, right)
    except FileNotFoundError as exc:
        raise web.HTTPNotFound(text=str(exc)) from exc
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response({
        "contract": "control_configuration_profile_compare_v1",
        "comparison": comparison,
        "physical_transmission": False,
        "physical_write_capability": False,
    })


async def control_profile_reproduce(request):
    runtime = _runtime(request)
    body = await _json_object(request)
    device_id = body.get("device_id") or request.query.get("device_id")
    if not isinstance(device_id, str) or not device_id:
        raise web.HTTPBadRequest(text="device_id is required")
    _profile_device(runtime, device_id)
    name = request.match_info.get("profile_name")
    try:
        target = await asyncio.to_thread(
            _profile_repository(runtime).load, name)
        state = await asyncio.to_thread(
            _manager(request).state, device_id)
        current = await asyncio.to_thread(
            build_control_profile, state, name="current",
            label="Current persisted/verified state")
        plan = await asyncio.to_thread(
            build_reproduction_plan, target, current)
    except FileNotFoundError as exc:
        raise web.HTTPNotFound(text=str(exc)) from exc
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return web.json_response({
        "contract": "control_configuration_profile_reproduce_v1",
        "device_id": device_id,
        "target_profile": target.get("name"),
        "plan": plan,
        "physical_transmission": False,
        "physical_write_capability": False,
    })


async def control_profile_reproduce_transfer(request):
    runtime = _runtime(request)
    body = await _json_object(request)
    if body:
        raise web.HTTPBadRequest(
            text="Profile reproduction transfer accepts an empty JSON object only")
    device_id = request.match_info.get("device_id") or request.query.get("device_id")
    if not isinstance(device_id, str) or not device_id:
        raise web.HTTPBadRequest(text="device_id is required")
    _profile_device(runtime, device_id)
    name = request.match_info.get("profile_name")
    try:
        target = await asyncio.to_thread(
            _profile_repository(runtime).load, name)
        state = await asyncio.to_thread(
            _manager(request).state, device_id)
        current = await asyncio.to_thread(
            build_control_profile, state, name="current",
            label="Current persisted/verified state")
        plan = await asyncio.to_thread(
            build_reproduction_plan, target, current)
    except FileNotFoundError as exc:
        raise web.HTTPNotFound(text=str(exc)) from exc
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    values, errors = await asyncio.to_thread(
        eligible_profile_propose_values, target, current, plan=plan)
    if errors or values is None:
        return web.json_response({
            "contract": "control_configuration_profile_transfer_v1",
            "request_status": "failure",
            "error_category": "profile_not_transferable",
            "error_message": "; ".join(errors),
            "blockers": errors,
            "transferred": False,
            "physical_transmission": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
        }, status=409)
    result = await asyncio.to_thread(
        _manager(request).propose, device_id, {"values": values})
    if result.get("request_status") != "success":
        return web.json_response({
            "contract": "control_configuration_profile_transfer_v1",
            "request_status": "failure",
            "error_category": result.get("error_category") or "proposal_refused",
            "error_message": result.get("error_message") or
                "Existing guarded control workflow refused the profile proposal",
            "blockers": list(result.get("errors") or []),
            "transferred": False,
            "physical_transmission": False,
            "physical_write_capability": False,
            "requires_existing_control_authorization": True,
        }, status=409)
    return web.json_response({
        "contract": "control_configuration_profile_transfer_v1",
        "request_status": "success",
        "transferred": True,
        "target_profile": target.get("name"),
        "physical_transmission": False,
        "physical_write_capability": False,
        "automatic_physical_execution": False,
        "requires_existing_control_authorization": True,
        "requires_review_apply": True,
        "eligible_values": values,
        "changed_values": result.get("changed_values") or {},
        "proposed_values": result.get("proposed_values") or {},
        "note": ("Eligible saved profile values were copied into the existing "
                 "guarded control session proposed values only. No review, apply "
                 "or transmission occurred."),
    })


async def control_inventory(request):
    """Read-only audit inventory of reviewed control functions and blockers."""
    device = _device(request)
    state = await asyncio.to_thread(_manager(request).state, device.id)
    return web.json_response({
        "contract": "control_function_inventory_response_v1",
        "device_id": device.id,
        "inventory": state.get("control_function_inventory"),
        "firmware_semantics": state.get("firmware_semantics"),
        "physical_transmission": False,
    })


async def _control_response(request, method, *, body=True, authorization=None,
                            progress=False):
    device = _device(request)
    runtime = _runtime(request)
    args = (device.id, await _json_object(request)) if body else (device.id,)
    start_at = iso_now()
    fn = getattr(_manager(request), method)
    op = None
    if progress:
        try:
            op = Operation(runtime.control_progress, device.id, method,
                           request.headers.get("X-Control-Trace", ""))
        except Exception:
            pass
    slot = await _acquire_device_control_slot(runtime, device.id)
    try:
        if op is None:
            result = await _run_control_operation(runtime, fn, *args)
        else:
            result = await _run_control_operation(runtime, op.run, fn, *args)
    finally:
        if slot is not None:
            slot.release()
    if authorization:
        _record_authorization_outcome(runtime, device, result, kind=authorization)
    # Audit is already durable. Only live followers need the derived display
    # rows; historical queries and reconnect catch-up read the original store.
    if getattr(runtime, "system_log_subscribers", None):
        try:
            runtime.schedule_control_audit_projection(
                device.id, start_at, iso_now())
        except Exception:
            pass
    started = time.monotonic()
    response = web.json_response(result)
    if op:
        op.timings["json"] = time.monotonic() - started
        op.timings["backend"] = time.monotonic() - op.started
        response.headers["Server-Timing"] = ", ".join(
            f"{key};dur={seconds * 1000:.2f}" for key, seconds in op.timings.items())
        response.headers["X-Control-Operation"] = op.event["operation_id"]
    return response


async def control_session_start(request):
    return await _control_response(request, "request_session")


async def control_propose(request):
    return await _control_response(request, "propose", progress=True)


async def control_review(request):
    return await _control_response(request, "review", progress=True)


async def control_apply(request):
    return await _control_response(request, "apply", progress=True)


async def control_restore(request):
    return await _control_response(request, "restore", progress=True)


async def control_session_end(request):
    return await _control_response(request, "end_session", progress=True)


async def control_authorization_create(request):
    return await _control_response(request, "create_physical_authorization", authorization="grant")


async def control_authorization_revoke(request):
    return await _control_response(request, "revoke_physical_authorization",
                                   body=False, authorization="revoke")


async def control_restoration_authorization(request):
    """Explicit on-site renewal bound to the active immutable restoration snapshot."""
    return await _control_response(request, "create_restoration_authorization",
                                   authorization="restoration_grant")


async def control_reconcile_restoration(request):
    return await _control_response(request, "reconcile_restored_session",
                                   body=False, progress=True)


async def control_preflight_verification(request):
    """Read-only: acquire fresh telemetry and evaluate preflight, never write."""
    device = _device(request)
    body = await _json_object(request)
    result = await asyncio.to_thread(
        _manager(request).verify_control_preflight, device.id, body)
    return web.json_response(result)


async def control_observation_acquisition(request):
    """Read-only: start/stop bounded sustained control acquisition, never write."""
    return await _control_response(request, "observation_acquisition")


async def control_research_envelope(request):
    """Update bounded experimental grid-import criteria inside an active session."""
    return await _control_response(request, "update_research_envelope")


def _events_payload(runtime, device_id, *, start, end, limit):
    return _control_events(runtime, device_id, start=start, end=end,
                           limit=limit)


def _activity_arguments(request, *, fixed_device_id: str | None = None,
                        device_ids: list[str] | None = None) -> dict:
    start = request.query.get("start")
    end = request.query.get("end")
    parsed_start = parsed_end = None
    for value, label in ((start, "start"), (end, "end")):
        if value is not None:
            parsed = parse_timestamp(value)
            if parsed is None:
                raise web.HTTPBadRequest(
                    text=f"{label} requires timezone-qualified ISO-8601")
            if label == "start":
                parsed_start = parsed
            else:
                parsed_end = parsed
    if parsed_start and parsed_end and parsed_start > parsed_end:
        raise web.HTTPBadRequest(text="start must not exceed end")
    try:
        page = max(1, int(request.query.get("page", 1)))
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid page") from exc
    try:
        page_size = int(request.query.get("page_size", 25))
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid page_size") from exc
    page_size = max(1, min(page_size, 200))
    order = (request.query.get("order") or "desc").lower()
    if order not in ("asc", "desc"):
        raise web.HTTPBadRequest(text="order must be asc or desc")
    format_name = (request.query.get("format") or "").lower() or None
    if format_name not in (None, "csv", "jsonl"):
        raise web.HTTPBadRequest(text="format must be csv or jsonl")
    category_values = request.query.getall("category", [])
    categories = request.query.getall("categories", [])
    category = ",".join([*category_values, *categories]) or None
    result = ",".join(request.query.getall("result", [])) or None
    event_class = ",".join([
        *request.query.getall("event_class", []),
        *request.query.getall("kind", []),
    ]) or None
    session_id = (request.query.get("session_id") or
                  request.query.get("session") or None)
    device_values = []
    for key in ("device", "device_id"):
        for value in request.query.getall(key, []):
            device_values.extend(part.strip() for part in value.split(",")
                                 if part.strip())
    if fixed_device_id is not None:
        selected = [fixed_device_id]
    elif device_ids is not None:
        selected = list(device_ids)
    elif device_values and not any(
            value.lower() in ("all", "*") for value in device_values):
        selected = device_values
    else:
        selected = None
    return {
        "device_ids": selected,
        "start": parsed_start.isoformat() if parsed_start else None,
        "end": parsed_end.isoformat() if parsed_end else None,
        "session_id": session_id,
        "category": category,
        "result": result,
        "event_class": event_class,
        "search": request.query.get("search"),
        "page": page,
        "page_size": page_size,
        "order": order,
        "format": format_name,
        "format_device_hint": fixed_device_id or (
            selected[0] if selected and len(selected) == 1 else "all"),
    }


def _response_for_activity(result):
    if isinstance(result, tuple):
        body, content_type, extension = result
        stamp = iso_now().replace(":", "").replace("-", "")[:15]
        filename = f"ari-sofar-activity-{stamp}.{extension}"
        return web.Response(
            text=body,
            headers={"Content-Type": content_type,
                     "Content-Disposition": f'attachment; filename="{filename}"'})
    return web.json_response(result)


def _system_log_arguments(request) -> dict:
    def timestamp(name):
        value = request.query.get(name)
        if value in (None, ""):
            return None
        parsed = parse_timestamp(value)
        if parsed is None:
            raise web.HTTPBadRequest(
                text=f"{name} requires timezone-qualified ISO-8601")
        return parsed.isoformat()

    start = timestamp("start")
    end = timestamp("end")
    if start and end and parse_timestamp(start) > parse_timestamp(end):
        raise web.HTTPBadRequest(text="start must not exceed end")
    before = timestamp("before")
    after = timestamp("after")
    try:
        page = max(1, int(request.query.get("page", 1)))
        page_size = int(request.query.get("page_size", 200))
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid page or page_size") from exc
    page_size = max(1, min(page_size, _system_log.MAX_PAGE_SIZE))
    order = (request.query.get("order") or "desc").lower()
    if order not in ("asc", "desc"):
        raise web.HTTPBadRequest(text="order must be asc or desc")
    format_name = (request.query.get("format") or "").lower() or None
    if format_name not in (None, "txt", "csv", "jsonl"):
        raise web.HTTPBadRequest(text="format must be txt, csv or jsonl")
    device_values = []
    for key in ("device", "device_id"):
        for value in request.query.getall(key, []):
            device_values.extend(part.strip() for part in value.split(",")
                                 if part.strip())
    return {
        "device_ids": device_values or None,
        "start": start,
        "end": end,
        "severity": ",".join(request.query.getall("severity", [])) or None,
        "min_severity": request.query.get("min_severity") or None,
        "category": ",".join([*request.query.getall("category", []),
                              *request.query.getall("categories", [])]) or None,
        "source": ",".join(request.query.getall("source", [])) or None,
        "search": request.query.get("search"),
        "session_id": request.query.get("session_id") or None,
        "before": before,
        "before_event_id": request.query.get("before_event_id") or None,
        "after": after,
        "after_event_id": request.query.get("after_event_id") or None,
        "order": order,
        "page": page,
        "page_size": page_size,
        "format": format_name,
    }


def _system_log_payload(runtime, args: dict, *, allowed_devices=None):
    device_ids = None if allowed_devices is not None else args["device_ids"]
    format_name = args["format"]
    payload = _system_log.collect_events(
        runtime, device_ids=device_ids,
        start=args["start"], end=args["end"],
        severity=args["severity"], min_severity=args["min_severity"],
        category=args["category"], source=args["source"],
        search=args["search"], session_id=args["session_id"],
        before=args["before"], before_event_id=args["before_event_id"],
        after=args["after"], after_event_id=args["after_event_id"],
        order=args["order"], page=args["page"],
        page_size=args["page_size"], allowed_devices=allowed_devices,
        export_all=format_name is not None)
    if format_name:
        return _system_log.export_events(payload["events"], format_name)
    return payload


async def system_log(request):
    runtime = _runtime(request)
    args = _system_log_arguments(request)
    if args["device_ids"]:
        try:
            _system_log._normalize_device_filter(runtime, args["device_ids"])
        except KeyError as exc:
            raise web.HTTPNotFound(text=str(exc)) from exc
    try:
        result = await asyncio.to_thread(_system_log_payload, runtime, args)
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    if isinstance(result, tuple):
        body, content_type, extension = result
        stamp = iso_now().replace(":", "").replace("-", "")[:15]
        filename = f"ari-sofar-system-log-{stamp}.{extension}"
        return web.Response(
            text=body,
            headers={"Content-Type": content_type,
                     "Content-Disposition": f'attachment; filename="{filename}"'})
    return web.json_response(result)


async def device_system_log(request):
    runtime = _runtime(request)
    device = _device(request)
    args = _system_log_arguments(request)
    try:
        result = await asyncio.to_thread(
            _system_log_payload, runtime, args,
            allowed_devices=[device.id])
    except (KeyError, ValueError) as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    if isinstance(result, tuple):
        body, content_type, extension = result
        stamp = iso_now().replace(":", "").replace("-", "")[:15]
        filename = f"ari-sofar-system-log-{device.id}-{stamp}.{extension}"
        return web.Response(
            text=body,
            headers={"Content-Type": content_type,
                     "Content-Disposition": f'attachment; filename="{filename}"'})
    return web.json_response(result)


async def system_log_health(request):
    runtime = _runtime(request)
    health = await asyncio.to_thread(runtime.system_log.health)
    return web.json_response({
        "contract": "system_log_health_v1",
        "read_only": True,
        "generated_at": iso_now(),
        "health": health,
        "stream": {
            "dropped_messages": runtime.system_log_stream_dropped,
            "subscribers": len(runtime.system_log_subscribers),
        },
    })


async def storage_overview(request):
    runtime = _runtime(request)
    payload = await asyncio.to_thread(_system_log.storage_overview, runtime)
    return web.json_response(payload)


async def device_control_events(request):
    runtime = _runtime(request)
    device = _device(request)
    view = (request.query.get("view") or "").lower()
    if view not in ("", "activity"):
        raise web.HTTPBadRequest(text="Unknown view")
    if view == "activity":
        args = _activity_arguments(request, fixed_device_id=device.id)
        try:
            result = await asyncio.to_thread(
                _activity_log, runtime, args["device_ids"],
                start=args["start"], end=args["end"],
                session_id=args["session_id"], category=args["category"],
                result=args["result"], event_class=args["event_class"],
                search=args["search"], page=args["page"],
                page_size=args["page_size"], order=args["order"],
                format=args["format"])
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        return _response_for_activity(result)
    start = request.query.get("start")
    end = request.query.get("end")
    for value, label in ((start, "start"), (end, "end")):
        if value is not None and parse_timestamp(value) is None:
            raise web.HTTPBadRequest(
                text=f"{label} requires timezone-qualified ISO-8601")
    if start and end and parse_timestamp(start) > parse_timestamp(end):
        raise web.HTTPBadRequest(text="start must not exceed end")
    try:
        limit = max(1, min(int(request.query.get("limit", 500)), 1000))
    except (TypeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="Invalid limit") from exc
    return web.json_response(await asyncio.to_thread(
        _events_payload, runtime, device.id, start=start, end=end, limit=limit))


async def activity(request):
    runtime = _runtime(request)
    args = _activity_arguments(request)
    device_ids = args["device_ids"]
    if device_ids:
        known = {item.id for item in runtime.settings.devices}
        missing = [item for item in device_ids if item not in known]
        if missing:
            raise web.HTTPNotFound(text="Unknown device")
    try:
        result = await asyncio.to_thread(
            _activity_log, runtime, device_ids,
            start=args["start"], end=args["end"],
            session_id=args["session_id"], category=args["category"],
            result=args["result"], event_class=args["event_class"],
            search=args["search"], page=args["page"],
            page_size=args["page_size"], order=args["order"],
            format=args["format"])
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return _response_for_activity(result)


async def device_activity(request):
    device = _device(request)
    runtime = _runtime(request)
    args = _activity_arguments(request, fixed_device_id=device.id)
    try:
        result = await asyncio.to_thread(
            _activity_log, runtime, args["device_ids"],
            start=args["start"], end=args["end"],
            session_id=args["session_id"], category=args["category"],
            result=args["result"], event_class=args["event_class"],
            search=args["search"], page=args["page"],
            page_size=args["page_size"], order=args["order"],
            format=args["format"])
    except ValueError as exc:
        raise web.HTTPBadRequest(text=str(exc)) from exc
    return _response_for_activity(result)


def register_control_routes(app):
    app.router.add_get("/api/v1/ems/devices/{device_id}/control-readiness",
                       control_readiness)
    app.router.add_get("/api/v1/control/readiness/{device_id}",
                       control_readiness)
    app.router.add_get("/api/v1/ems/devices/{device_id}/control",
                       control_state)
    app.router.add_get("/api/v1/control/inventory/{device_id}",
                       control_inventory)
    app.router.add_get("/api/v1/ems/devices/{device_id}/control-inventory",
                       control_inventory)
    app.router.add_get("/api/v1/control/profiles", control_profiles_list)
    app.router.add_post("/api/v1/control/profiles", control_profile_save)
    app.router.add_post("/api/v1/control/profiles/compare",
                        control_profile_compare)
    app.router.add_get("/api/v1/control/profiles/{profile_name}",
                       control_profile_get)
    app.router.add_post(
        "/api/v1/control/profiles/{profile_name}/reproduce",
        control_profile_reproduce)
    app.router.add_post(
        "/api/v1/control/profiles/{profile_name}/reproduce/transfer",
        control_profile_reproduce_transfer)
    app.router.add_get(
        "/api/v1/ems/devices/{device_id}/control/ems-transfer",
        control_ems_transfer_preview)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/ems-transfer",
        control_ems_transfer_confirm)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/session",
                        control_session_start)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/propose",
                        control_propose)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/review",
                        control_review)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/apply",
                        control_apply)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/restore",
                        control_restore)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/session/end",
                        control_session_end)
    app.router.add_post("/api/v1/ems/devices/{device_id}/control/authorization",
                        control_authorization_create)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/authorization/revoke",
        control_authorization_revoke)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/authorization/restore",
        control_restoration_authorization)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/reconcile",
        control_reconcile_restoration)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/preflight-verification",
        control_preflight_verification)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/observation-acquisition",
        control_observation_acquisition)
    app.router.add_post(
        "/api/v1/ems/devices/{device_id}/control/research-envelope",
        control_research_envelope)
    app.router.add_get("/api/v1/devices/{device_id}/control-events",
                       device_control_events)
    app.router.add_get("/api/v1/activity", activity)
    app.router.add_get("/api/v1/devices/{device_id}/activity", device_activity)
    app.router.add_get("/api/v1/system-log", system_log)
    app.router.add_get("/api/v1/system-log/health", system_log_health)
    app.router.add_get("/api/v1/system-log/storage", storage_overview)
    app.router.add_get("/api/v1/storage/overview", storage_overview)
    app.router.add_get("/api/v1/devices/{device_id}/system-log",
                       device_system_log)

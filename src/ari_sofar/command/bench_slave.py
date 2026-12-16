"""Virtual serial bench: PTY pair + isolated Modbus RTU slave emulator.

The emulator receives real Modbus RTU bytes over a Linux PTY master/slave pair,
validates CRC/function/address/quantity, applies reviewed writes only to the
existing SimulatedRegisterBank, and returns real framed responses.  All
transactions are labelled virtual_serial_bench; none can reach production
hardware.
"""
from __future__ import annotations

import os
from pathlib import Path
import select
import threading
import time
from typing import Any

from ari_sofar.control.simulated_transport import SimulatedRegisterBank
from ari_sofar.transport.modbus_rtu import (
    EXCEPTION_NAMES, FUNCTION_READ_HOLDING_REGISTERS,
    FUNCTION_WRITE_MULTIPLE_REGISTERS, FUNCTION_WRITE_SINGLE_REGISTER,
    MAX_READ_QUANTITY, MAX_WRITE_QUANTITY, crc16_modbus,
)

from .isolation import BenchIsolationError, validate_bench_isolation


def _with_crc(body: bytes) -> bytes:
    return body + crc16_modbus(body).to_bytes(2, "little")


def _exception_frame(slave_id: int, function_code: int, code: int) -> bytes:
    return _with_crc(bytes((slave_id, function_code | 0x80, code & 0xFF)))


class ModbusRtuSlaveEmulator:
    """Byte-accurate Modbus RTU slave over a PTY master file descriptor."""

    def __init__(self, master_fd: int | None, *, slave_id: int = 1,
                 register_bank: SimulatedRegisterBank | None = None,
                 allow_fc06: bool = False,
                 response_delay_s: float = 0.0,
                 clock=time.monotonic):
        if isinstance(slave_id, bool) or not isinstance(slave_id, int) or \
                not 1 <= slave_id <= 247:
            raise ValueError("slave_id must be 1..247")
        self.master_fd = master_fd
        self.slave_id = slave_id
        self.bank = register_bank or SimulatedRegisterBank()
        self.allow_fc06 = bool(allow_fc06)
        self.response_delay_s = float(response_delay_s)
        self.clock = clock
        self.fault_mode: str | None = None
        self.exception_code = 2
        self._fault_queue: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.response_frames: list[dict[str, Any]] = []
        self.emulated_watchdog_events: list[dict[str, Any]] = []
        self._watchdog_last_control: float | None = None
        self._watchdog_previous_mode: int = int(
            self.bank.physical_state.get("energy_storage_mode", 0))
        self._watchdog_fired = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    def queue_fault(self, mode: str) -> None:
        with self._lock:
            self._fault_queue.append(mode)

    def _next_fault(self) -> str | None:
        if self._fault_queue:
            return self._fault_queue.pop(0)
        return self.fault_mode

    @property
    def slave_path(self) -> str | None:
        if self.master_fd is None:
            return None
        try:
            return os.ttyname(self.master_fd)
        except OSError:
            return None

    def start(self) -> None:
        if self.master_fd is None:
            raise RuntimeError("Slave emulator has no master file descriptor")
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="bench-modbus-slave")
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, timeout))
            self._thread = None

    def _loop(self) -> None:
        buffer = bytearray()
        while not self._stop.is_set():
            self.emulated_watchdog_tick()
            if self.master_fd is None:
                break
            try:
                ready, _, _ = select.select([self.master_fd], [], [], 0.05)
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                chunk = os.read(self.master_fd, 512)
            except OSError:
                break
            if not chunk:
                continue
            buffer.extend(chunk)
            while True:
                frame_len = self._frame_length(buffer)
                if frame_len is None:
                    break
                if frame_len <= 0:
                    # Malformed/unknown length: discard one byte and resync.
                    del buffer[:1]
                    continue
                if len(buffer) < frame_len:
                    break
                request = bytes(buffer[:frame_len])
                del buffer[:frame_len]
                self._handle_request(request)

    def _frame_length(self, buffer: bytearray) -> int | None:
        if len(buffer) < 2:
            return None
        function = buffer[1]
        if function in (FUNCTION_READ_HOLDING_REGISTERS,
                        FUNCTION_WRITE_SINGLE_REGISTER):
            return 8
        if function == FUNCTION_WRITE_MULTIPLE_REGISTERS:
            if len(buffer) < 7:
                return None
            byte_count = buffer[6]
            if byte_count < 2 or byte_count % 2 or byte_count > 2 * MAX_WRITE_QUANTITY:
                return -1
            return 9 + byte_count
        return -1

    def _record(self, request: bytes, parsed: dict[str, Any], *,
                response: bytes | None, note: str | None = None) -> None:
        entry = {
            "timestamp_monotonic_s": self.clock(),
            "raw_request_hex": request.hex(" ").upper(),
            "raw_request_bytes": list(request),
            "parsed_request": parsed,
            "raw_response_hex": (response.hex(" ").upper()
                                 if response is not None else None),
            "response_sent": response is not None,
            "execution_classification": "virtual_serial_bench",
            "physical_transmission": False,
            "emulated_slave": True,
        }
        if note:
            entry["note"] = note
        with self._lock:
            self.requests.append(entry)
            if response is not None:
                self.response_frames.append({
                    "timestamp_monotonic_s": entry["timestamp_monotonic_s"],
                    "raw_response_hex": entry["raw_response_hex"],
                    "execution_classification": "virtual_serial_bench",
                    "physical_transmission": False,
                })

    def _send(self, response: bytes | None) -> None:
        if response is None or self.master_fd is None:
            return
        try:
            os.write(self.master_fd, response)
        except OSError:
            pass

    def _handle_request(self, request: bytes) -> None:
        if len(request) < 4:
            self._record(request, {}, response=None, note="too_short_ignored")
            return
        received_crc = int.from_bytes(request[-2:], "little")
        expected_crc = crc16_modbus(request[:-2])
        function = request[1]
        parsed: dict[str, Any] = {
            "slave_id": request[0], "function_code": function,
            "raw_length": len(request),
        }
        if function == FUNCTION_READ_HOLDING_REGISTERS:
            parsed.update(
                register_address=int.from_bytes(request[2:4], "big"),
                quantity=int.from_bytes(request[4:6], "big"))
        elif function == FUNCTION_WRITE_MULTIPLE_REGISTERS:
            parsed.update(
                register_address=int.from_bytes(request[2:4], "big"),
                quantity=int.from_bytes(request[4:6], "big"),
                byte_count=request[6],
                words=[int.from_bytes(request[offset:offset + 2], "big")
                       for offset in range(7, len(request) - 2, 2)])
        elif function == FUNCTION_WRITE_SINGLE_REGISTER:
            parsed.update(
                register_address=int.from_bytes(request[2:4], "big"),
                value=int.from_bytes(request[4:6], "big"))
        if received_crc != expected_crc:
            parsed["crc_valid"] = False
            self._record(request, parsed, response=None,
                         note="request_crc_invalid_ignored")
            return
        parsed["crc_valid"] = True
        if request[0] != self.slave_id:
            self._record(request, parsed, response=None,
                         note="slave_id_mismatch_ignored")
            return
        fault = self._next_fault()
        if fault == "drop_request":
            self._record(request, parsed, response=None,
                         note="fault_drop_request_no_apply_no_response")
            return
        if function == FUNCTION_READ_HOLDING_REGISTERS:
            self._handle_read(request, parsed, fault)
        elif function == FUNCTION_WRITE_MULTIPLE_REGISTERS:
            self._handle_write_multiple(request, parsed, fault)
        elif function == FUNCTION_WRITE_SINGLE_REGISTER:
            self._handle_write_single(request, parsed, fault)
        else:
            response = _exception_frame(self.slave_id, function, 1)
            self._record(request, parsed, response=response,
                         note="unsupported_function_illegal_function")
            self._write_with_delay(response)

    def _write_with_delay(self, response: bytes, delay_s: float | None = None) -> None:
        delay = self.response_delay_s if delay_s is None else float(delay_s)
        if delay > 0:
            time.sleep(min(max(delay, 0.0), 5.0))
        self._send(response)

    def _handle_read(self, request: bytes, parsed: dict[str, Any],
                     fault: str | None) -> None:
        address = parsed["register_address"]
        quantity = parsed["quantity"]
        if not 1 <= quantity <= MAX_READ_QUANTITY or address + quantity > 0x10000:
            response = _exception_frame(self.slave_id, FUNCTION_READ_HOLDING_REGISTERS, 2)
            self._record(request, parsed, response=response, note="invalid_read_range")
            self._write_with_delay(response)
            return
        if fault == "read_timeout":
            self._record(request, parsed, response=None, note="fault_read_timeout")
            return
        if fault == "read_exception":
            response = _exception_frame(
                self.slave_id, FUNCTION_READ_HOLDING_REGISTERS,
                self.exception_code)
            self._record(request, parsed, response=response,
                         note="fault_read_exception")
            self._write_with_delay(response)
            return
        try:
            words = self.bank.read_words(address, quantity)
        except Exception as exc:
            response = _exception_frame(
                self.slave_id, FUNCTION_READ_HOLDING_REGISTERS, 4)
            self._record(request, parsed, response=response,
                         note=f"read_exception:{type(exc).__name__}")
            self._write_with_delay(response)
            return
        body = (bytes((self.slave_id, FUNCTION_READ_HOLDING_REGISTERS,
                       2 * quantity)) +
                b"".join(word.to_bytes(2, "big") for word in words))
        response = _with_crc(body)
        if fault == "corrupt_crc":
            response = response[:-1] + bytes((response[-1] ^ 0xFF,))
        elif fault == "wrong_slave":
            response = bytes(((self.slave_id % 247) + 1,)) + response[1:]
            response = _with_crc(response[:-2])
        elif fault == "wrong_function":
            response = bytes((self.slave_id, 0x04, 2 * quantity)) + response[3:-2]
            response = _with_crc(response)
        elif fault == "truncated_response":
            response = response[:-2]
        elif fault == "oversized_response":
            response = response + b"\x00"
        self._record(request, parsed, response=response,
                     note=(f"fault_{fault}" if fault else None))
        self._write_with_delay(response)

    def _record_write_watchdog_activity(self, *, address: int, words: list[int]) -> None:
        now = self.clock()
        if address == 0x1110 and len(words) == 1:
            if words[0] == 3:
                self._watchdog_last_control = now
                self._watchdog_fired = False
            elif words[0] != 3:
                self._watchdog_previous_mode = int(words[0])
                self._watchdog_last_control = None
                self._watchdog_fired = False
        elif address in (0x1184, 0x1187, 0x1189):
            if int(self.bank.get_u16(0x1110)) == 3:
                self._watchdog_last_control = now
                self._watchdog_fired = False

    def _handle_write_multiple(self, request: bytes, parsed: dict[str, Any],
                               fault: str | None) -> None:
        address = parsed["register_address"]
        quantity = parsed["quantity"]
        byte_count = parsed["byte_count"]
        words = parsed["words"]
        if (not 1 <= quantity <= MAX_WRITE_QUANTITY or
                byte_count != 2 * quantity or
                len(request) != 9 + byte_count or
                len(words) != quantity or address + quantity > 0x10000):
            response = _exception_frame(
                self.slave_id, FUNCTION_WRITE_MULTIPLE_REGISTERS, 3)
            self._record(request, parsed, response=response,
                         note="invalid_fc16_quantity_bytecount_or_length")
            self._write_with_delay(response)
            return
        if fault in ("modbus_exception", "write_exception"):
            response = _exception_frame(
                self.slave_id, FUNCTION_WRITE_MULTIPLE_REGISTERS,
                self.exception_code)
            self._record(request, parsed, response=response,
                         note="fault_modbus_exception_no_apply")
            self._write_with_delay(response)
            return
        try:
            result = self.bank.apply_bench_write(
                address=address, words=words, function_code=16)
        except Exception as exc:
            response = _exception_frame(
                self.slave_id, FUNCTION_WRITE_MULTIPLE_REGISTERS, 4)
            self._record(request, parsed, response=response,
                         note=f"write_rejected:{type(exc).__name__}:{exc}")
            self._write_with_delay(response)
            return
        if not result.get("applied"):
            response = _exception_frame(
                self.slave_id, FUNCTION_WRITE_MULTIPLE_REGISTERS, 4)
            self._record(request, parsed, response=response,
                         note=f"write_not_applied:{result.get('reason')}")
            self._write_with_delay(response)
            return
        self._record_write_watchdog_activity(address=address, words=words)
        response = _with_crc(request[:6])
        if fault == "apply_then_drop_response":
            self._record(request, parsed, response=None,
                         note="fault_apply_then_drop_response")
            return
        if fault == "corrupt_crc":
            response = response[:-1] + bytes((response[-1] ^ 0xFF,))
        elif fault == "wrong_slave":
            response = _with_crc(bytes(((self.slave_id % 247) + 1,)) + response[1:-2])
        elif fault == "wrong_function":
            response = _with_crc(bytes((self.slave_id, 0x03)) + response[2:-2])
        elif fault == "echo_mismatch":
            response = _with_crc(
                response[:2] + bytes((response[2] ^ 1,)) + response[3:-2])
        elif fault == "truncated_response":
            response = response[:-2]
        elif fault == "oversized_response":
            response = response + b"\x00"
        self._record(request, parsed, response=response,
                     note=(f"fault_{fault}" if fault else "write_applied"))
        delay = self.response_delay_s
        if fault == "delay_response":
            delay = self.response_delay_s or 0.5
        self._write_with_delay(response, delay)

    def _handle_write_single(self, request: bytes, parsed: dict[str, Any],
                             fault: str | None) -> None:
        if not self.allow_fc06:
            response = _exception_frame(
                self.slave_id, FUNCTION_WRITE_SINGLE_REGISTER, 1)
            self._record(request, parsed, response=response,
                         note="fc06_not_enabled_on_bench_slave")
            self._write_with_delay(response)
            return
        address = parsed["register_address"]
        value = parsed["value"]
        if fault in ("modbus_exception", "write_exception"):
            response = _exception_frame(
                self.slave_id, FUNCTION_WRITE_SINGLE_REGISTER,
                self.exception_code)
            self._record(request, parsed, response=response,
                         note="fault_modbus_exception_no_apply")
            self._write_with_delay(response)
            return
        try:
            result = self.bank.apply_bench_write(
                address=address, words=[value], function_code=6)
        except Exception as exc:
            response = _exception_frame(
                self.slave_id, FUNCTION_WRITE_SINGLE_REGISTER, 4)
            self._record(request, parsed, response=response,
                         note=f"write_rejected:{type(exc).__name__}:{exc}")
            self._write_with_delay(response)
            return
        if not result.get("applied"):
            response = _exception_frame(
                self.slave_id, FUNCTION_WRITE_SINGLE_REGISTER, 4)
            self._record(request, parsed, response=response,
                         note=f"write_not_applied:{result.get('reason')}")
            self._write_with_delay(response)
            return
        self._record_write_watchdog_activity(address=address, words=[value])
        response = request
        if fault == "apply_then_drop_response":
            self._record(request, parsed, response=None,
                         note="fault_apply_then_drop_response")
            return
        if fault == "corrupt_crc":
            response = response[:-1] + bytes((response[-1] ^ 0xFF,))
        elif fault == "wrong_slave":
            response = _with_crc(bytes(((self.slave_id % 247) + 1,)) + response[1:-2])
        elif fault == "wrong_function":
            response = _with_crc(bytes((self.slave_id, 0x03)) + response[2:-2])
        elif fault == "echo_mismatch":
            response = _with_crc(response[:2] + response[2:-2] + bytes((0,)))[:-2]
            response = _with_crc(bytes((self.slave_id, FUNCTION_WRITE_SINGLE_REGISTER))
                                 + request[2:4]
                                 + ((value ^ 1).to_bytes(2, "big")))
        self._record(request, parsed, response=response,
                     note=(f"fault_{fault}" if fault else "write_applied"))
        self._write_with_delay(response)

    def emulated_watchdog_tick(self, now: float | None = None) -> dict[str, Any] | None:
        """Emulate documented timeout/fallback possibility for bench tests only."""
        with self._lock:
            timeout_s = int(self.bank.get_u16(0x1184))
            action = int(self.bank.get_u16(0x1185))
            mode = int(self.bank.get_u16(0x1110))
            if timeout_s <= 0 or mode != 3 or self._watchdog_last_control is None:
                return None
            if self._watchdog_fired:
                return None
            current = self.clock() if now is None else float(now)
            elapsed = current - self._watchdog_last_control
            if elapsed < timeout_s:
                return None
            self._watchdog_fired = True
            if action == 1:
                destination = "previous_energy_storage_mode"
                resulting_mode = self._watchdog_previous_mode
                self.bank.set_u16(0x1110, resulting_mode)
                self.bank.physical_state["energy_storage_mode"] = resulting_mode
            else:
                destination = "standby_emulated"
                resulting_mode = None
                self.bank.physical_state["emulated_standby"] = True
                self.bank.physical_state["operating_state"] = 0
            event = {
                "event": "emulated_inverter_watchdog_timeout",
                "elapsed_s": round(elapsed, 3),
                "timeout_s": timeout_s,
                "fallback_action": action,
                "destination": destination,
                "resulting_storage_mode": resulting_mode,
                "emulated_inverter_watchdog": True,
                "physical_behaviour_unverified": True,
                "note": ("Synthetic bench-slave emulation only; not proof of "
                         "SOFAR physical watchdog/fallback behavior"),
                "execution_classification": "virtual_serial_bench",
                "physical_transmission": False,
            }
            self.emulated_watchdog_events.append(event)
            return event

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "slave_id": self.slave_id,
                "slave_path": self.slave_path,
                "allow_fc06": self.allow_fc06,
                "requests": [dict(item) for item in self.requests],
                "response_frames": [dict(item) for item in self.response_frames],
                "emulated_watchdog_events": [
                    dict(item) for item in self.emulated_watchdog_events],
                "register_bank": self.bank.snapshot(),
                "fault_mode": self.fault_mode,
                "execution_classification": "virtual_serial_bench",
                "physical_inverter_connected": False,
                "physical_transmission": False,
            }


class VirtualSerialBench:
    """Context manager owning a PTY pair and an isolated Modbus RTU slave."""

    def __init__(self, *, slave_id: int = 1,
                 register_bank: SimulatedRegisterBank | None = None,
                 allow_fc06: bool = False,
                 response_delay_s: float = 0.0,
                 production_paths=(), clock=time.monotonic):
        self.master_fd = None
        self.slave_fd = None
        self.slave_path = None
        self.slave = None
        self.isolation_evidence = None
        self._config = {
            "slave_id": slave_id, "register_bank": register_bank,
            "allow_fc06": allow_fc06, "response_delay_s": response_delay_s,
            "production_paths": tuple(production_paths), "clock": clock,
        }
        self.bank = register_bank or SimulatedRegisterBank()

    def __enter__(self):
        master_fd, slave_fd = os.openpty()
        self.master_fd, self.slave_fd = master_fd, slave_fd
        self.slave_path = os.ttyname(slave_fd)
        try:
            self.isolation_evidence = validate_bench_isolation(
                self.slave_path,
                production_paths=self._config["production_paths"])
        except BaseException:
            self._close_fds()
            raise
        self.slave = ModbusRtuSlaveEmulator(
            master_fd, slave_id=self._config["slave_id"],
            register_bank=self.bank,
            allow_fc06=self._config["allow_fc06"],
            response_delay_s=self._config["response_delay_s"],
            clock=self._config["clock"])
        self.slave.start()
        return self

    def __exit__(self, _type, _value, _traceback):
        try:
            if self.slave is not None:
                self.slave.stop()
        finally:
            self._close_fds()

    def _close_fds(self):
        for attr in ("master_fd", "slave_fd"):
            fd = getattr(self, attr)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, None)

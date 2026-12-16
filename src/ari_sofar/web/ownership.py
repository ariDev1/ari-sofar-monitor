"""Local service ownership; cannot coordinate loggers across workstations."""
import fcntl
import hashlib
import os
from pathlib import Path
import tempfile

from ari_sofar.transport.channel import device_channel_key


class ServiceOwnershipError(RuntimeError):
    """Another local acquisition owner holds the physical logger."""


def _lock_path(device):
    channel = device_channel_key(device)
    if channel is None:
        raise ServiceOwnershipError(
            f"{getattr(device, 'id', 'device')}: no active communication interface")
    name = hashlib.sha256(repr(channel).encode()).hexdigest()
    directory = Path(tempfile.gettempdir()) / "ari-sofar-monitor-service"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory / (name + ".lock")


def _lock_file(device):
    return os.open(_lock_path(device), os.O_CREAT | os.O_RDWR, 0o600)


def owning_process(device):
    """Best-effort *possible* local owner from /proc file descriptors.

    An open descriptor is evidence that the process uses the lock file, not
    proof that it holds the exclusive lock. This names a process on the same
    host only, is not cross-workstation ownership, and never terminates or
    unlocks anything.
    """
    try:
        target = str(_lock_path(device))
    except ServiceOwnershipError:
        return None
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            descriptors = list((entry / "fd").iterdir())
        except OSError:
            continue
        for descriptor in descriptors:
            try:
                if os.readlink(descriptor) != target:
                    continue
            except OSError:
                continue
            try:
                command = (entry / "cmdline").read_bytes().replace(
                    b"\0", b" ").decode("utf-8", "replace").strip()
            except OSError:
                command = ""
            return {"pid": int(entry.name), "command": command[:300]}
    return None


def service_active(device):
    if device_channel_key(device) is None:
        return False
    fd = _lock_file(device)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


class ServiceOwnership:
    def __init__(self, devices):
        self.fds = []
        try:
            for device in devices:
                if device_channel_key(device) is None:
                    continue
                fd = _lock_file(device)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    os.close(fd)
                    owner = owning_process(device)
                    detail = (f"{device.id}: local acquisition service or CLI "
                              "already owns this channel")
                    if owner:
                        detail += (f" (possible local owner: pid {owner['pid']}: "
                                   f"{owner['command']})")
                    raise ServiceOwnershipError(detail) from exc
                except BaseException:
                    os.close(fd)
                    raise
                self.fds.append(fd)
        except BaseException:
            self.close()
            raise

    def close(self):
        while self.fds:
            fd = self.fds.pop()
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, _type, _value, _traceback):
        self.close()

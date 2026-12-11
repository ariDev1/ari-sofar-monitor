"""Local service ownership; cannot coordinate loggers across workstations."""
import fcntl
import hashlib
import os
from pathlib import Path
import tempfile


class ServiceOwnershipError(RuntimeError):
    """Another local acquisition owner holds the physical logger."""


def _lock_file(device):
    channel = (device.address, device.port, device.logger_serial)
    name = hashlib.sha256(repr(channel).encode()).hexdigest()
    directory = Path(tempfile.gettempdir()) / "ari-sofar-monitor-service"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return os.open(directory / (name + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)


def service_active(device):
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
                fd = _lock_file(device)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    os.close(fd)
                    raise ServiceOwnershipError(
                        f"{device.id}: local acquisition service or CLI already owns this channel") from exc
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

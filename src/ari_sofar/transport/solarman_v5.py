"""SOLARMAN LSW transport using pysolarmanv5; function code 03 only."""
from .base import RegisterTransport


class SolarmanV5Transport(RegisterTransport):
    def __init__(self, address: str, serial: int, port: int = 8899,
                 slave_id: int = 1, socket_timeout: float = 5):
        try:
            from pysolarmanv5 import PySolarmanV5
        except ImportError as exc:
            raise RuntimeError("Install the optional dependency: pip install '.[solarman]'") from exc
        self._logger = PySolarmanV5(address=address, serial=serial, port=port,
                                    mb_slave_id=slave_id, socket_timeout=socket_timeout,
                                    verbose=False)

    def read_holding_registers(self, register_addr: int, quantity: int) -> list[int]:
        result = self._logger.read_holding_registers(register_addr=register_addr, quantity=quantity)
        if len(result) != quantity:
            raise IOError(f"Expected {quantity} registers at 0x{register_addr:04X}, received {len(result)}")
        return list(result)

    def disconnect(self) -> None:
        self._logger.disconnect()

from abc import ABC, abstractmethod


class RegisterTransport(ABC):
    """Transport contract intentionally exposes reads only."""

    @abstractmethod
    def read_holding_registers(self, register_addr: int, quantity: int) -> list[int]:
        raise NotImplementedError

    @abstractmethod
    def disconnect(self) -> None:
        raise NotImplementedError

"""Dedicated lightweight ARI RS485 gateway package.

This package is intentionally independent of the viewer, SQLite storage,
acquisition scheduler, decoder and electrical calculations. It reuses the
accepted native ModbusRtuTransport implementation directly.
"""

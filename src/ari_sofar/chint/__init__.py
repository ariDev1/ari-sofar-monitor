"""CHINT DTSU666 meter-side evidence: catalogue, passive RTU, decoder, store.

This package is deliberately independent of the inverter acquisition path. It
contains no transport write API, no register scanner and no request scheduler.
Passive traffic is accepted only through :class:`PassiveRtuReceiver`, which
parses bytes supplied by an external receive-only tap.
"""

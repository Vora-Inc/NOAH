"""Packed emission-share forecast reveal and its commit envelope.

``noah-fct-v1`` is a 30-byte header plus 3 bytes of little-endian ppm per
subnet, in the signed eligible-list order. Netuids are not on the wire.
More than 160 subnets fails closed: one ``Data::BigRaw`` field holds 512
bytes, and 161 subnets need 513.

``noah-fct-c1`` is 79 bytes, the same widths as ``noah-rpt-c1``:

    domain 11 | mining netuid u16 | reserved u16 = 0 | round id 32 | payload hash 32

There is no reported-subnet field. The payload hash is SHA-256 of the 47-byte
header concatenated with the reveal, matching the report envelope. This module
does not edit the report preimage, the report decoder, or the quota allowlist.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

FORECAST_DOMAIN = b"noah-fct-v1"
COMMIT_DOMAIN = b"noah-fct-c1"
VERSION = 1
MAX_SUBNETS = 160
PPM_MAX = 1_000_000
SALT_LEN = 16
BIGRAW_MAX = 512
HEADER = struct.Struct("<11sBH16s")
COMMIT_HEADER = struct.Struct("<11sHH32s")
COMMIT_ENVELOPE = struct.Struct("<11sHH32s32s")
assert len(FORECAST_DOMAIN) == len(COMMIT_DOMAIN) == 11
assert HEADER.size == 30
assert COMMIT_HEADER.size == 47 and COMMIT_ENVELOPE.size == 79
assert HEADER.size + 3 * MAX_SUBNETS <= BIGRAW_MAX
assert HEADER.size + 3 * (MAX_SUBNETS + 1) > BIGRAW_MAX


@dataclass(frozen=True)
class ForecastReveal:
    version: int
    salt: bytes
    ppm: tuple[int, ...]


@dataclass(frozen=True)
class ForecastCommitment:
    mining_netuid: int
    round_id: bytes
    payload_hash: bytes

    def header(self) -> bytes:
        return COMMIT_HEADER.pack(COMMIT_DOMAIN, self.mining_netuid, 0, self.round_id)


def _netuids(netuids) -> tuple[int, ...]:
    if isinstance(netuids, (str, bytes)) or not isinstance(netuids, (list, tuple)):
        raise ValueError("subnet list")
    previous = 0
    checked = []
    for netuid in netuids:
        if type(netuid) is not int or not 1 <= netuid <= 65535 or netuid <= previous:
            raise ValueError("subnet list must be strictly increasing nonzero u16 ids")
        previous = netuid
        checked.append(netuid)
    if len(checked) > MAX_SUBNETS:
        raise ValueError("more than 160 subnets fails closed")
    return tuple(checked)


def _ppm(value: int) -> int:
    if type(value) is not int or not 0 <= value <= PPM_MAX:
        raise ValueError("ppm must be an integer from 0 through 1000000")
    return value


def encode_forecast(netuids, ppm, salt: bytes) -> bytes:
    """Pack ppm values in ``netuids`` order. The netuids themselves are not encoded."""
    ids = _netuids(netuids)
    if isinstance(ppm, (str, bytes)) or not isinstance(ppm, (list, tuple)) or len(ppm) != len(ids):
        raise ValueError("ppm list")
    if not isinstance(salt, (bytes, bytearray)) or len(salt) != SALT_LEN:
        raise ValueError("salt must be 16 bytes")
    body = HEADER.pack(FORECAST_DOMAIN, VERSION, len(ids), bytes(salt))
    return body + b"".join(_ppm(value).to_bytes(3, "little") for value in ppm)


def decode_forecast(raw: bytes) -> ForecastReveal:
    """Decode a reveal. Binding the signed netuid list is :func:`bind_netuids`."""
    if type(raw) is not bytes or len(raw) < HEADER.size or not raw.startswith(FORECAST_DOMAIN):
        raise ValueError("forecast reveal length or domain")
    domain, version, count, salt = HEADER.unpack(raw[: HEADER.size])
    if domain != FORECAST_DOMAIN or version != VERSION or not 0 <= count <= MAX_SUBNETS:
        raise ValueError("forecast reveal header")
    expected = HEADER.size + 3 * count
    if len(raw) != expected:
        raise ValueError("forecast reveal length")
    ppm = []
    offset = HEADER.size
    for _ in range(count):
        value = int.from_bytes(raw[offset : offset + 3], "little")
        offset += 3
        if value > PPM_MAX:
            raise ValueError("ppm out of range")
        ppm.append(value)
    return ForecastReveal(version, salt, tuple(ppm))


def bind_netuids(reveal: ForecastReveal, netuids) -> tuple[int, ...]:
    """Require ``netuids`` to be sorted and unique and the same length as the reveal."""
    ids = _netuids(netuids)
    if len(ids) != len(reveal.ppm):
        raise ValueError("subnet list does not match the reveal")
    return ids


def decode_commitment(raw: bytes) -> ForecastCommitment:
    """Decode a 79-byte ``noah-fct-c1`` envelope. The reserved u16 must be 0."""
    if type(raw) is not bytes or len(raw) != COMMIT_ENVELOPE.size:
        raise ValueError("forecast commitment length")
    domain, mining, reserved, identity, payload_hash = COMMIT_ENVELOPE.unpack(raw)
    if domain != COMMIT_DOMAIN or not mining or reserved:
        raise ValueError("forecast commitment domain or reserved field")
    return ForecastCommitment(mining, identity, payload_hash)


def build_commitment(mining_netuid: int, round_id: bytes, preimage: bytes) -> bytes:
    """Hash ``header || reveal``. The reveal must already be a valid ``noah-fct-v1`` payload."""
    if type(mining_netuid) is not int or not 1 <= mining_netuid <= 65535:
        raise ValueError("mining subnet")
    if type(round_id) is not bytes or len(round_id) != 32:
        raise ValueError("round id")
    if type(preimage) is not bytes:
        raise ValueError("preimage")
    decode_forecast(preimage)
    header = COMMIT_HEADER.pack(COMMIT_DOMAIN, mining_netuid, 0, round_id)
    return header + hashlib.sha256(header + preimage).digest()


def commitment_matches(raw: bytes, preimage: bytes) -> bool:
    value = decode_commitment(raw)
    if type(preimage) is not bytes:
        raise ValueError("preimage")
    return hashlib.sha256(value.header() + preimage).digest() == value.payload_hash


def payload_space(payload: bytes) -> int:
    """Tempo charge for one forecast field: ``max(100, len)``.

    Accepts a 79-byte forecast commit or a ``30 + 3N`` reveal. This is not
    wired into ``commitment_quota.required_space_for_payload``.
    """
    if type(payload) is not bytes:
        raise ValueError("forecast payload")
    if len(payload) == COMMIT_ENVELOPE.size and payload.startswith(COMMIT_DOMAIN):
        decode_commitment(payload)
        return max(100, len(payload))
    reveal = decode_forecast(payload)
    size = HEADER.size + 3 * len(reveal.ppm)
    if size != len(payload) or size > BIGRAW_MAX:
        raise ValueError("forecast reveal does not fit one BigRaw field")
    return max(100, size)

"""SS58 address checking, standard library only.

Every address a proposal or an exclusion list names must be a well-formed
SS58 address with a correct checksum and the generic Substrate prefix (42),
the format Bittensor uses. A mistyped address fails here, instead of being
silently matched to nothing and leaving the wallet it meant with full weight.

Format: base58 of prefix (1 byte, < 64) ++ 32-byte public key ++ checksum,
where the checksum is the first 2 bytes of blake2b-512 of b"SS58PRE" ++
prefix ++ key.
"""

from __future__ import annotations

import hashlib

SS58_PREFIX = 42
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class AddressError(ValueError):
    pass


def _b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        i = _B58.find(ch)
        if i < 0:
            raise AddressError(f"not base58: {text!r}")
        n = n * 58 + i
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\0" * pad + body


def check_address(address: object, prefix: int = SS58_PREFIX) -> str:
    """The address unchanged if it is a valid prefix-``prefix`` SS58 address
    of a 32-byte key; AddressError otherwise (the message says why)."""
    if not isinstance(address, str) or not address:
        raise AddressError(f"not an address: {address!r}")
    raw = _b58decode(address)
    if len(raw) != 35:
        raise AddressError(f"not a 32-byte SS58 address: {address!r}")
    if raw[0] != prefix:
        raise AddressError(f"address {address!r} has prefix {raw[0]}, not {prefix}")
    payload, checksum = raw[:33], raw[33:]
    if hashlib.blake2b(b"SS58PRE" + payload, digest_size=64).digest()[:2] != checksum:
        raise AddressError(f"bad SS58 checksum (a typo?): {address!r}")
    return address

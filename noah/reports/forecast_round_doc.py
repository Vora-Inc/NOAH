"""Build and verify the published forecast round document. No key is read here.

``forecast_round`` defines the bare round document and its id. This module adds
the two steps the validator needs around it:

* ``build_round`` turns the full subnet list observed at the snapshot block
  into the ordered eligible list. More than 160 eligible subnets fails closed:
  no document is built and nothing is truncated (S0 B12).
* A publication envelope that carries the round, its id and one SR25519
  signature, verified against an independently configured public key. This is
  the same custody interface as the weekly assignment document
  (``assignments.verify_week``): the caller supplies the trusted public key.

This module never loads private keys. The opted-in validator publisher uses
the existing assignment signer. ``signature_payload`` supplies the bytes for
that signer, and ``attach_signature`` accepts the result only if it verifies.

Shipping default: the forecast lane is off. Nothing here publishes.
"""

from __future__ import annotations

import json
import re

from .forecast_round import EXCLUDED_NETUIDS, MAX_SUBNETS, make_round, round_id, validate_round

PUBLICATION_SCHEMA = "noah.forecast.round-publication.v1"
# Distinct from the weekly assignment signature domain, so a signature over one
# kind of document can never be replayed as the other.
SIGNATURE_DOMAIN = b"noah-forecast-round-signature-v1\x00"
UNSIGNED_KEYS = frozenset({"schema", "round", "round_id", "signer_public_key"})
PUBLISHED_KEYS = UNSIGNED_KEYS | {"signature"}
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_HEX128 = re.compile(r"[0-9a-f]{128}\Z")


class ForecastRoundRefused(ValueError):
    """The round cannot be opened or its publication cannot be trusted."""


def _require(condition, message):
    if not condition:
        raise ForecastRoundRefused("forecast round: " + message)


def eligible_subnets(netuids, *, mining_netuid: int) -> list[int]:
    """Ordered eligible list from every subnet seen at the snapshot block.

    Root (0), subnet 82 and the mining subnet are removed. A duplicate or
    malformed id is refused. More than 160 eligible subnets fails closed.
    """
    _require(not isinstance(netuids, (str, bytes)) and isinstance(netuids, (list, tuple, set, frozenset)),
             "subnet list")
    _require(type(mining_netuid) is int and 1 <= mining_netuid <= 65535, "mining subnet")
    seen = set()
    for netuid in netuids:
        _require(type(netuid) is int and 0 <= netuid <= 65535, "subnet id")
        _require(netuid not in seen, "duplicate subnet id")
        seen.add(netuid)
    eligible = sorted(n for n in seen if n not in EXCLUDED_NETUIDS and n != mining_netuid)
    _require(len(eligible) <= MAX_SUBNETS,
             f"{len(eligible)} eligible subnets exceed {MAX_SUBNETS}; the round is not opened")
    return eligible


def build_round(*, genesis_hash, mining_netuid, round_date, block_number, block_hash,
                block_timestamp_ms, subnet_netuids) -> dict:
    """The v1 round document for one snapshot block, or a refusal."""
    eligible = eligible_subnets(subnet_netuids, mining_netuid=mining_netuid)
    try:
        return make_round(genesis_hash=genesis_hash, mining_netuid=mining_netuid, round_date=round_date,
                          block_number=block_number, block_hash=block_hash,
                          block_timestamp_ms=block_timestamp_ms, eligible_netuids=eligible)
    except ValueError as error:
        raise ForecastRoundRefused(f"forecast round: {error}") from None


def _canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def unsigned_publication(document, *, trusted_public_key) -> dict:
    """The envelope a custody process signs. Holds no secret."""
    _require(type(trusted_public_key) is str and _HEX64.fullmatch(trusted_public_key),
             "independently configured round signer required")
    try:
        identity = round_id(document)
    except ValueError as error:
        raise ForecastRoundRefused(f"forecast round: {error}") from None
    return {"schema": PUBLICATION_SCHEMA, "round": dict(document), "round_id": identity.hex(),
            "signer_public_key": trusted_public_key}


def _validate_unsigned(unsigned, trusted_public_key):
    _require(type(unsigned) is dict and set(unsigned) == UNSIGNED_KEYS, "publication fields")
    _require(unsigned["schema"] == PUBLICATION_SCHEMA, "publication schema")
    _require(type(trusted_public_key) is str and _HEX64.fullmatch(trusted_public_key),
             "independently configured round signer required")
    _require(unsigned["signer_public_key"] == trusted_public_key, "round signer differs from the trusted key")
    try:
        validate_round(unsigned["round"])
        identity = round_id(unsigned["round"])
    except ValueError as error:
        raise ForecastRoundRefused(f"forecast round: {error}") from None
    _require(unsigned["round_id"] == identity.hex(), "round id does not match the document")


def signature_payload(publication) -> bytes:
    """Domain-separated bytes covered by the signature."""
    _require(type(publication) is dict, "publication fields")
    unsigned = {key: value for key, value in publication.items() if key != "signature"}
    _require(set(unsigned) == UNSIGNED_KEYS, "publication fields")
    return SIGNATURE_DOMAIN + _canonical(unsigned)


def publication_shape(publication) -> dict:
    """Shape and round-id check of a signed envelope, without the signature.

    For storage checks that hold no public key (backup, restore). It proves the
    file is a well-formed publication of the round it names. It does not prove
    who signed it; ``verify_publication`` does.
    """
    _require(type(publication) is dict and set(publication) == PUBLISHED_KEYS, "publication fields")
    unsigned = {key: value for key, value in publication.items() if key != "signature"}
    _require(type(unsigned["signer_public_key"]) is str and _HEX64.fullmatch(unsigned["signer_public_key"]),
             "round signer")
    _validate_unsigned(unsigned, unsigned["signer_public_key"])
    _require(type(publication["signature"]) is str and _HEX128.fullmatch(publication["signature"]),
             "round signature")
    return publication["round"]


def verify_publication(publication, *, trusted_public_key) -> dict:
    """Return the round document only when the envelope and signature verify."""
    _require(type(publication) is dict and set(publication) == PUBLISHED_KEYS, "publication fields")
    unsigned = {key: value for key, value in publication.items() if key != "signature"}
    _validate_unsigned(unsigned, trusted_public_key)
    signature = publication["signature"]
    _require(type(signature) is str and _HEX128.fullmatch(signature), "round signature")
    import sr25519
    try:
        accepted = sr25519.verify(bytes.fromhex(signature), signature_payload(publication),
                                  bytes.fromhex(trusted_public_key))
    except (ValueError, TypeError):
        accepted = False
    _require(accepted is True, "round signature")
    return publication["round"]


def attach_signature(unsigned, signature_hex, *, trusted_public_key) -> dict:
    """Join a signature made elsewhere to its envelope. Refused unless it verifies."""
    _validate_unsigned(unsigned, trusted_public_key)
    published = {**unsigned, "signature": signature_hex}
    verify_publication(published, trusted_public_key=trusted_public_key)
    return published

"""Forecast round document, its id, and the Day-7 reveal window.

The reveal window opens when the finalized head is at or past the target
block. It closes 7,200 blocks later. Inclusion is judged by block number,
not by a clock. 7,200 blocks is 24 hours at a 12-second block time.

Shipping default: the forecast lane is off. This module does not collect,
score a live round, or submit anything.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone

SCHEMA = "noah.forecast.round.v1"
TRUTH_VERSION = "noah-emission-share-v1"
LEGACY_BASELINE_VERSION = "spot-only-integer-v1"
BASELINE_VERSION = "spot-only-no-burn-integer-v2"
ELIGIBILITY_POLICY = "noah-forecast-eligible-v1"
HORIZON_BLOCKS = 50_400
REVEAL_WINDOW_BLOCKS = 7_200
MAX_SUBNETS = 160
EXCLUDED_NETUIDS = frozenset({0, 82})
FORECAST_LANE_ENABLED = False
U32_MAX = 2**32 - 1

_FIELDS = frozenset({
    "schema",
    "genesis_hash",
    "mining_netuid",
    "round_date",
    "block_number",
    "block_hash",
    "block_timestamp_ms",
    "target_block",
    "horizon_blocks",
    "reveal_open_block",
    "reveal_close_block",
    "truth_version",
    "baseline_version",
    "eligibility_policy_version",
    "eligible_netuids",
})
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


def _u32(value, label: str) -> int:
    if type(value) is not int or not 0 <= value <= U32_MAX:
        raise ValueError(label)
    return value


def validate_round(document) -> None:
    """Reject a document that is not the v1 forecast round, field for field."""
    if not isinstance(document, dict) or set(document) != _FIELDS:
        raise ValueError("forecast round fields")
    if document["schema"] != SCHEMA:
        raise ValueError("forecast round schema")
    if type(document["mining_netuid"]) is not int or not 1 <= document["mining_netuid"] <= 65535:
        raise ValueError("mining subnet")
    if not _HEX64.fullmatch(document["genesis_hash"] or "") or not _HEX64.fullmatch(document["block_hash"] or ""):
        raise ValueError("round hash")
    block_number = _u32(document["block_number"], "snapshot block")
    if block_number < 1:
        raise ValueError("snapshot block")
    target = _u32(document["target_block"], "target block")
    if document["horizon_blocks"] != HORIZON_BLOCKS or target != block_number + HORIZON_BLOCKS:
        raise ValueError("target block")
    open_block = _u32(document["reveal_open_block"], "reveal open")
    close_block = _u32(document["reveal_close_block"], "reveal close")
    if open_block != target or close_block != target + REVEAL_WINDOW_BLOCKS:
        raise ValueError("reveal window")
    if (
        document["truth_version"] != TRUTH_VERSION
        or document["baseline_version"] not in (LEGACY_BASELINE_VERSION, BASELINE_VERSION)
        or document["eligibility_policy_version"] != ELIGIBILITY_POLICY
    ):
        raise ValueError("forecast version")
    try:
        day = date.fromisoformat(document["round_date"])
        if day.isoformat() != document["round_date"]:
            raise ValueError("noncanonical date")
    except (TypeError, ValueError):
        raise ValueError("round date must be YYYY-MM-DD") from None
    timestamp = document["block_timestamp_ms"]
    if type(timestamp) is not int or not 1 <= timestamp <= 2**53 - 1:
        raise ValueError("snapshot timestamp")
    if datetime.fromtimestamp(timestamp / 1000, timezone.utc).date() != day:
        raise ValueError("snapshot block must belong to the round UTC date")
    netuids = document["eligible_netuids"]
    if not isinstance(netuids, list) or len(netuids) > MAX_SUBNETS:
        raise ValueError("eligible list")
    previous = 0
    mining = document["mining_netuid"]
    for netuid in netuids:
        if type(netuid) is not int or not 1 <= netuid <= 65535 or netuid <= previous:
            raise ValueError("eligible list must be strictly increasing")
        if netuid in EXCLUDED_NETUIDS or netuid == mining:
            raise ValueError("eligible list contains an excluded subnet")
        previous = netuid


def make_round(
    *,
    genesis_hash: str,
    mining_netuid: int,
    round_date: str,
    block_number: int,
    block_hash: str,
    block_timestamp_ms: int,
    eligible_netuids,
) -> dict:
    """Fill the derived target and reveal bounds, then validate."""
    if type(block_number) is int:
        target = block_number + HORIZON_BLOCKS
        reveal_open = target
        reveal_close = target + REVEAL_WINDOW_BLOCKS
    else:
        target = reveal_open = reveal_close = block_number
    document = {
        "schema": SCHEMA,
        "genesis_hash": genesis_hash,
        "mining_netuid": mining_netuid,
        "round_date": round_date,
        "block_number": block_number,
        "block_hash": block_hash,
        "block_timestamp_ms": block_timestamp_ms,
        "target_block": target,
        "horizon_blocks": HORIZON_BLOCKS,
        "reveal_open_block": reveal_open,
        "reveal_close_block": reveal_close,
        "truth_version": TRUTH_VERSION,
        "baseline_version": BASELINE_VERSION,
        "eligibility_policy_version": ELIGIBILITY_POLICY,
        "eligible_netuids": list(eligible_netuids) if isinstance(eligible_netuids, list) else eligible_netuids,
    }
    validate_round(document)
    return document


def round_id(document: dict) -> bytes:
    """SHA-256 of the canonical JSON document. Key order does not matter."""
    validate_round(document)
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).digest()


def window_state(finalized_head: int, document: dict) -> str:
    """``not_open``, ``open``, or ``closed``, from the finalized head alone."""
    validate_round(document)
    if type(finalized_head) is not int or finalized_head < 0:
        raise ValueError("finalized head")
    if finalized_head < document["reveal_open_block"]:
        return "not_open"
    if finalized_head >= document["reveal_close_block"]:
        return "closed"
    return "open"


def inclusion_status(inclusion_block: int, document: dict) -> str:
    """``early``, ``on_time``, or ``late``. The close block itself is late."""
    validate_round(document)
    if type(inclusion_block) is not int or inclusion_block < 0:
        raise ValueError("inclusion block")
    if inclusion_block < document["reveal_open_block"]:
        return "early"
    if inclusion_block >= document["reveal_close_block"]:
        return "late"
    return "on_time"

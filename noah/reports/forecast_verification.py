"""Verification of one ``noah-fct-v1`` reveal against its ``noah-fct-c1`` commit.

Pure data in, a verdict out. No chain read, no key, no clock.

A reveal is accepted only when every one of these holds:

* Domain separation. The commit is a 79-byte ``noah-fct-c1`` envelope and the
  reveal starts with ``noah-fct-v1``. A report payload (``noah-rpt-v1``) or a
  report context envelope (``noah-rpt-c1``, also 79 bytes) is never read as a
  forecast, whatever its length.
* Round binding. The commit names this mining subnet and this round id.
* Signer binding. Commit and reveal are successful, finalized
  ``Commitments.set_commitment`` calls on the mining subnet from one signer.
* Hash binding. The commit's payload hash covers the exact reveal bytes.
* Structure and range. Version 1, ``30 + 3N`` bytes, N equal to the signed
  eligible list (at most 160), every value from 0 through 1,000,000 ppm.
* Timing by inclusion block number. The commit lies in the commit window; the
  reveal lies in ``[T, T + 7200)``. The close block itself is late.

Any failure counts as a missing reveal for the 7-round rule (S0 B5).
"""

from __future__ import annotations

import re

from .backing.protocol.forecast_preimage import (
    COMMIT_DOMAIN, COMMIT_ENVELOPE, FORECAST_DOMAIN, bind_netuids, commitment_matches,
    decode_commitment, decode_forecast,
)
from .forecast_round import inclusion_status, round_id, validate_round

# Not fixed by the S0 note. A commit is accepted when its inclusion block lies
# in ``[B, B + COMMIT_WINDOW_BLOCKS)``, where B is the snapshot block: one day
# of blocks, the same length as the reveal window. Changing it changes which
# commits count, so it is a named constant and a listed review item.
COMMIT_WINDOW_BLOCKS = 7_200
REPORT_DOMAINS = (b"noah-rpt-v1", b"noah-rpt-c1")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


def commit_window(document) -> tuple[int, int]:
    """``(open, close)`` inclusion blocks. The close block is outside."""
    validate_round(document)
    return document["block_number"], document["block_number"] + COMMIT_WINDOW_BLOCKS


def commit_status(inclusion_block, document) -> str:
    opened, closed = commit_window(document)
    if type(inclusion_block) is not int or inclusion_block < 0:
        raise ValueError("inclusion block")
    if inclusion_block < opened:
        return "early"
    return "on_time" if inclusion_block < closed else "late"


def _bytes(call):
    raw = call.get("data_hex") if isinstance(call, dict) else None
    if type(raw) is not str or len(raw) % 2 or re.fullmatch(r"(?:[0-9a-f]{2})*", raw) is None:
        return None
    return bytes.fromhex(raw)


def call_problem(call, document) -> str | None:
    """Why a decoded call cannot be used at all, or ``None``.

    The collector's ``structurally_valid`` flag is not consulted: it describes
    report payload shapes and is false for every forecast field. Forecast
    structure is checked here and in ``verify_reveal`` instead.
    """
    if not isinstance(call, dict) or call.get("call") != "Commitments.set_commitment":
        return "not_a_commitment_call"
    if call.get("target_netuid") != document["mining_netuid"]:
        return "wrong_subnet"
    if call.get("successful") is not True:
        return "call_failed"
    if call.get("finalized") is not True:
        return "not_finalized"
    signer = call.get("signer")
    if type(signer) is not str or _HEX64.fullmatch(signer) is None:
        return "signer_unknown"
    if type(call.get("block_number")) is not int or type(call.get("extrinsic_index")) is not int:
        return "position_unknown"
    if _bytes(call) is None:
        return "payload_unknown"
    return None


def is_round_commit(call, document) -> bool:
    """A usable ``noah-fct-c1`` envelope for exactly this round and subnet."""
    if call_problem(call, document) is not None:
        return False
    raw = _bytes(call)
    if len(raw) != COMMIT_ENVELOPE.size or raw[:len(COMMIT_DOMAIN)] != COMMIT_DOMAIN:
        return False
    try:
        commitment = decode_commitment(raw)
    except ValueError:
        return False
    return (commitment.mining_netuid == document["mining_netuid"]
            and commitment.round_id == round_id(document))


def _verdict(status, reason, ppm=None):
    return {"schema": "noah.forecast.reveal-verdict.v1", "status": status, "reason": reason, "ppm": ppm}


def verify_reveal(document, commit_call, reveal_call) -> dict:
    """``VERIFIED`` with the per-subnet ppm, or ``INVALID`` with one reason."""
    validate_round(document)
    for call, leg in ((commit_call, "commit"), (reveal_call, "reveal")):
        problem = call_problem(call, document)
        if problem is not None:
            return _verdict("INVALID", f"{leg}_{problem}")
    if commit_call["signer"] != reveal_call["signer"]:
        return _verdict("INVALID", "signer_differs")
    commit_raw, reveal_raw = _bytes(commit_call), _bytes(reveal_call)
    if commit_raw[:len(COMMIT_DOMAIN)] != COMMIT_DOMAIN or len(commit_raw) != COMMIT_ENVELOPE.size:
        return _verdict("INVALID", "commit_wrong_domain")
    try:
        commitment = decode_commitment(commit_raw)
    except ValueError:
        return _verdict("INVALID", "commit_malformed")
    if commitment.mining_netuid != document["mining_netuid"]:
        return _verdict("INVALID", "commit_wrong_subnet")
    if commitment.round_id != round_id(document):
        return _verdict("INVALID", "commit_wrong_round")
    if commit_status(commit_call["block_number"], document) != "on_time":
        return _verdict("INVALID", "commit_outside_window")
    if any(reveal_raw.startswith(domain) for domain in REPORT_DOMAINS) or not reveal_raw.startswith(FORECAST_DOMAIN):
        return _verdict("INVALID", "reveal_wrong_domain")
    try:
        if not commitment_matches(commit_raw, reveal_raw):
            return _verdict("INVALID", "commitment_mismatch")
    except ValueError:
        return _verdict("INVALID", "commitment_mismatch")
    timing = inclusion_status(reveal_call["block_number"], document)
    if timing != "on_time":
        return _verdict("INVALID", f"reveal_{timing}")
    try:
        reveal = decode_forecast(reveal_raw)
    except ValueError:
        return _verdict("INVALID", "reveal_malformed")
    try:
        netuids = bind_netuids(reveal, document["eligible_netuids"])
    except ValueError:
        return _verdict("INVALID", "subnet_list_mismatch")
    return _verdict("VERIFIED", "exact_match", {str(netuid): value for netuid, value in zip(netuids, reveal.ppm)})

"""Vote parser and counter for the NOAH (SN82) holder vote (slice 3).

Turns a list of remark records for a voting window into valid votes, the
one current vote per wallet, and rejected records with reasons. Records are
written by the chain scanner (noah_chain.scan) or by hand for fixtures; this
module reads files only and makes no network calls.

A record exists only for a System.remark_with_event call whose Remarked
event matched it (see README, "Vote remarks on chain"). The voter is the
record's ``sender`` (Remarked.sender). Records are ordered by
(block_number, event_index), and several may come from one extrinsic.

The remark text format is PROPOSED, NOT YET AGREED. See README.md.

    NOAHV1:<proposal_id>:option:<option_id>
    NOAHV1:<proposal_id>:number:<number>
    NOAHV1:<proposal_id>:abstain
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from .proposal import (
    ABSTAIN,
    CHOICE,
    NUMBER,
    PROPOSAL_ID_RE,
    Proposal,
    ProposalError,
    parse_number,
    strict_key,
)
from .snapshot import SnapshotError, _block_number, _require, read_json

REMARKS_FORMAT = "noah-holder-vote/remarks/v2"
VIA = ("direct", "batch", "proxy", "multisig", "derivative", "unknown")
_HASH_RE = re.compile(r"0x[0-9a-f]{64}", re.ASCII)
_HEX_RE = re.compile(r"0x(?:[0-9a-f]{2})*", re.ASCII)
PREFIX = "NOAHV1:"
# Applied with fullmatch(): printable ASCII, no spaces, no controls, no "\n".
_PRINTABLE_ASCII_RE = re.compile(r"[!-~]*", re.ASCII)

# Choice kinds of a valid vote.
KIND_OPTION = "option"
KIND_NUMBER = "number"
KIND_ABSTAIN = "abstain"

# Rejection reasons, in the order they are checked. A record gets the first
# reason that applies.
WRONG_PREFIX = "wrong_prefix"
BAD_PROPOSAL_ID = "bad_proposal_id"
NOT_FINALIZED = "not_finalized"
OUTSIDE_WINDOW = "outside_window"
MALFORMED = "malformed"
REJECTION_REASONS = (WRONG_PREFIX, BAD_PROPOSAL_ID, NOT_FINALIZED, OUTSIDE_WINDOW, MALFORMED)


class RemarkFileError(ValueError):
    """A remark-records file is malformed (bad data, not a bad vote)."""


@dataclass(frozen=True)
class RemarkRecord:
    block_number: int
    block_hash: str
    event_index: int  # index of the Remarked event in the block's events
    extrinsic_index: int
    sender: str  # Remarked.sender: the voter
    signer: str | None  # the extrinsic's signer (may differ: proxy, multisig)
    via: str  # one of VIA
    finalized: bool
    remark: str | None  # the bytes as UTF-8, or None if they are not UTF-8
    remark_hex: str  # the raw remark bytes, 0x-prefixed

    @property
    def order_key(self) -> tuple[int, int]:
        return (self.block_number, self.event_index)

    @property
    def raw(self) -> bytes:
        return bytes.fromhex(self.remark_hex[2:])


@dataclass(frozen=True)
class Vote:
    coldkey: str  # the record's sender
    kind: str  # "option", "number" or "abstain"
    option: str | None
    number: Decimal | None
    block_number: int
    event_index: int
    finalized: bool
    excluded: bool  # sender is on the proposal's exclusion list

    @property
    def order_key(self) -> tuple[int, int]:
        return (self.block_number, self.event_index)

    @property
    def value_text(self) -> str:
        if self.kind == KIND_OPTION:
            return f"option:{self.option}"
        if self.kind == KIND_NUMBER:
            return f"number:{self.number}"
        return KIND_ABSTAIN


@dataclass(frozen=True)
class Rejection:
    record: RemarkRecord
    reason: str
    detail: str


@dataclass(frozen=True)
class VoteCount:
    proposal_id: str
    valid_votes: tuple[Vote, ...]  # in chain order
    current_votes: Mapping[str, Vote]  # coldkey -> last valid vote in the window
    rejected: tuple[Rejection, ...]  # in chain order


# --------------------------------------------------------------------------
# records file


def parse_remark_records(raw: Any, where: str = "remarks") -> tuple[RemarkRecord, ...]:
    fields = ("block_number", "block_hash", "event_index", "extrinsic_index", "sender",
              "signer", "via", "finalized", "remark", "remark_hex")
    try:
        _require(raw, ("format", "records"), where)
        if raw["format"] != REMARKS_FORMAT:
            raise RemarkFileError(f"{where}: format must be {REMARKS_FORMAT!r}")
        if not isinstance(raw["records"], list):
            raise RemarkFileError(f"{where}: records must be a list")
        out = []
        seen: set[tuple[int, int]] = set()
        for i, r in enumerate(raw["records"]):
            w = f"{where}.records[{i}]"
            _require(r, fields, w)
            if not isinstance(r["finalized"], bool):
                raise RemarkFileError(f"{w}.finalized must be true or false")
            if not isinstance(r["block_hash"], str) or not _HASH_RE.fullmatch(r["block_hash"]):
                raise RemarkFileError(f"{w}.block_hash must be 0x and 64 lower-case hex")
            if r["via"] not in VIA:
                raise RemarkFileError(f"{w}.via must be one of {VIA}")
            hx = r["remark_hex"]
            if not isinstance(hx, str) or not _HEX_RE.fullmatch(hx):
                raise RemarkFileError(f"{w}.remark_hex must be 0x and lower-case hex byte pairs")
            data = bytes.fromhex(hx[2:])
            try:
                as_text = data.decode("utf-8")
            except UnicodeDecodeError:
                as_text = None
            if r["remark"] != as_text:
                raise RemarkFileError(f"{w}.remark must be remark_hex decoded as UTF-8"
                                      " (or null if it is not UTF-8)")
            rec = RemarkRecord(
                block_number=_block_number(r["block_number"], w),
                block_hash=r["block_hash"],
                event_index=_block_number(r["event_index"], f"{w}.event_index"),
                extrinsic_index=_block_number(r["extrinsic_index"], f"{w}.extrinsic_index"),
                sender=strict_key(r["sender"], f"{w}.sender"),
                signer=None if r["signer"] is None else strict_key(r["signer"], f"{w}.signer"),
                via=r["via"],
                finalized=r["finalized"],
                remark=r["remark"],
                remark_hex=hx,
            )
            if rec.order_key in seen:
                raise RemarkFileError(
                    f"{w}: two records at block {rec.block_number} event index {rec.event_index}"
                )
            seen.add(rec.order_key)
            out.append(rec)
    except (SnapshotError, ProposalError) as err:
        raise RemarkFileError(str(err)) from None
    return tuple(sorted(out, key=lambda r: r.order_key))


def load_remark_records(path: str | Path) -> tuple[RemarkRecord, ...]:
    try:
        raw = read_json(path)
    except (SnapshotError, ValueError) as err:  # includes bad JSON and bad UTF-8
        raise RemarkFileError(f"{path}: {err}") from None
    return parse_remark_records(raw, where=str(path))


# --------------------------------------------------------------------------
# parsing one remark


class _Reject(Exception):
    def __init__(self, reason: str, detail: str):
        self.reason, self.detail = reason, detail


def _decode(proposal: Proposal, rec: RemarkRecord) -> Vote:
    # One character per byte, so any byte outside printable ASCII fails the
    # printable check below (MALFORMED) rather than being re-encoded.
    text = rec.raw.decode("latin-1")
    if not text.startswith(PREFIX):
        raise _Reject(WRONG_PREFIX, f"does not start with {PREFIX!r}")
    pid, sep, payload = text[len(PREFIX):].partition(":")
    if not PROPOSAL_ID_RE.fullmatch(pid) or not sep:
        raise _Reject(BAD_PROPOSAL_ID, f"malformed proposal id {pid!r}")
    if pid != proposal.proposal_id:
        raise _Reject(BAD_PROPOSAL_ID, f"for proposal {pid!r}, not {proposal.proposal_id!r}")
    if not rec.finalized:
        raise _Reject(NOT_FINALIZED, "block is not finalized")
    if not proposal.in_window(rec.block_number):
        raise _Reject(
            OUTSIDE_WINDOW,
            f"block {rec.block_number} outside window"
            f" {proposal.open_block}..{proposal.close_block}",
        )
    # The grammar bounds a valid remark at 111 characters (7 + 64 + 8 + 32),
    # so no separate length limit is needed.
    if not _PRINTABLE_ASCII_RE.fullmatch(text):
        raise _Reject(MALFORMED, "must be printable ASCII with no spaces or newlines")

    parts = payload.split(":")
    kind = parts[0]
    option = number = None
    if parts == [ABSTAIN]:
        kind = KIND_ABSTAIN
    elif kind == KIND_OPTION and len(parts) == 2:
        if proposal.type != CHOICE:
            raise _Reject(MALFORMED, "option vote on a number proposal")
        option = parts[1]
        if option not in proposal.option_ids:
            raise _Reject(MALFORMED, f"unknown option {option!r}")
    elif kind == KIND_NUMBER and len(parts) == 2:
        if proposal.type != NUMBER:
            raise _Reject(MALFORMED, "number vote on a choice proposal")
        rng = proposal.number_range
        try:
            number = parse_number(parts[1], rng.decimal_places)
        except ValueError as err:
            raise _Reject(MALFORMED, str(err)) from None
        if not rng.min <= number <= rng.max:
            raise _Reject(MALFORMED, f"{parts[1]} outside range {rng.min}..{rng.max}")
    else:
        raise _Reject(MALFORMED, f"payload must be option:<id>, number:<n> or abstain,"
                                 f" got {payload!r}")

    return Vote(
        coldkey=rec.sender,
        kind=kind,
        option=option,
        number=number,
        block_number=rec.block_number,
        event_index=rec.event_index,
        finalized=rec.finalized,
        excluded=rec.sender in proposal.excluded_coldkeys,
    )


def count_votes(proposal: Proposal, records: Iterable[RemarkRecord]) -> VoteCount:
    """Valid votes, the current vote per wallet, and rejected records.

    The current vote is the last valid vote in the window: later block wins,
    and within a block the later Remarked event wins. Invalid records never
    replace or erase an earlier valid vote."""
    ordered = sorted(records, key=lambda r: r.order_key)
    keys = [r.order_key for r in ordered]
    if len(set(keys)) != len(keys):
        raise RemarkFileError("two records share the same block and event index")

    valid: list[Vote] = []
    rejected: list[Rejection] = []
    current: dict[str, Vote] = {}
    for rec in ordered:
        try:
            vote = _decode(proposal, rec)
        except _Reject as r:
            rejected.append(Rejection(rec, r.reason, r.detail))
            continue
        valid.append(vote)
        current[vote.coldkey] = vote  # records are in chain order
    return VoteCount(
        proposal_id=proposal.proposal_id,
        valid_votes=tuple(valid),
        current_votes=MappingProxyType(dict(sorted(current.items()))),
        rejected=tuple(rejected),
    )

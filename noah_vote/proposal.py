"""Proposal file for the NOAH (SN82) holder vote.

PROPOSED FORMAT, NOT YET AGREED. See README.md ("Proposal file").

Pure parsing and validation; no I/O beyond reading the file.
"""

from __future__ import annotations

from .address import AddressError, check_address

import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from .snapshot import (
    Exclusion,
    SnapshotError,
    _amount,
    _block_number,
    _require,
    read_json,
)

PROPOSAL_FORMAT = "noah-holder-vote/proposal/v1"

CHOICE = "choice"
NUMBER = "number"
PROPOSAL_TYPES = (CHOICE, NUMBER)

EXTEND = "extend"
CLOSE = "close"
MISSED_TURNOUT_RULES = (EXTEND, CLOSE)

ABSTAIN = "abstain"  # reserved: never an option id

MAX_DECIMAL_PLACES = 9
# PROPOSED: a vote window is at least 48 hours: 14,400 blocks at 12 seconds.
MIN_WINDOW_BLOCKS = 14_400
MAX_BLOCK = 2 ** 32 - 1  # a Subtensor block number is a u32

PROPOSAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", re.ASCII)
OPTION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$", re.ASCII)
# Signed plain decimal: no "+", no leading zeros, no exponent. "-0" is
# rejected separately.
NUMBER_RE = re.compile(r"^-?(0|[1-9][0-9]{0,14})(\.([0-9]{1,9}))?$", re.ASCII)
# All patterns in this module and votes.py are applied with fullmatch():
# a "$" with match() would also accept a trailing "\n".
_PRINTABLE_ASCII_RE = re.compile(r"[!-~]+", re.ASCII)
AMOUNT_RE = re.compile(r"[0-9]{1,15}(\.[0-9]{1,9})?", re.ASCII)


def strict_key(value: Any, where: str) -> str:
    """A coldkey: printable ASCII, no whitespace (including no trailing
    newline). Raises ProposalError, where slice 1's _key raises SnapshotError."""
    if not isinstance(value, str) or not _PRINTABLE_ASCII_RE.fullmatch(value):
        raise ProposalError(f"{where}: key must be printable ASCII with no whitespace,"
                            f" got {value!r}")
    return value


class ProposalError(ValueError):
    """A proposal file is malformed."""


@dataclass(frozen=True)
class Option:
    id: str
    label: str


@dataclass(frozen=True)
class NumberRange:
    min: Decimal
    max: Decimal
    decimal_places: int


@dataclass(frozen=True)
class Proposal:
    proposal_id: str
    question: str
    type: str
    options: tuple[Option, ...]  # empty for a number proposal
    number_range: NumberRange | None  # None for a choice proposal
    open_block: int  # inclusive
    close_block: int  # inclusive
    missed_turnout_rule: str
    exclusions: tuple[Exclusion, ...]
    min_base_weight: Decimal | None
    raw: Mapping[str, Any] = field(compare=False, repr=False)

    @property
    def option_ids(self) -> tuple[str, ...]:
        return tuple(o.id for o in self.options)

    @property
    def excluded_coldkeys(self) -> frozenset[str]:
        return frozenset(e.coldkey for e in self.exclusions)

    def in_window(self, block_number: int) -> bool:
        return self.open_block <= block_number <= self.close_block


def parse_number(text: str, decimal_places: int) -> Decimal:
    """Parse a number in the strict vote/proposal form, or raise ValueError.

    Accepts e.g. "12", "-3", "0.25". Rejects "+1", "01", "1.", ".5", "1e2",
    "-0", "1_000", whitespace, and more fraction digits than
    ``decimal_places`` (trailing zeros count: "1.50" has 2 places).
    """
    if not isinstance(text, str):
        raise ValueError(f"number must be a string, got {text!r}")
    m = NUMBER_RE.fullmatch(text)
    if not m:
        raise ValueError(f"not a plain decimal number: {text!r}")
    frac = m.group(3) or ""
    if len(frac) > decimal_places:
        raise ValueError(
            f"{text!r} has {len(frac)} decimal places; at most {decimal_places} allowed"
        )
    value = Decimal(text)
    if text.startswith("-") and value == 0:
        raise ValueError(f"negative zero not allowed: {text!r}")
    return value


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProposalError(f"{where}: must be a non-empty string")
    return value


def parse_proposal(raw: Any, where: str = "proposal") -> Proposal:
    try:
        return _parse_proposal(raw, where)
    except SnapshotError as err:
        raise ProposalError(str(err)) from None


def _parse_proposal(raw: Any, where: str) -> Proposal:
    _require(
        raw,
        ("format", "proposal_id", "question", "type", "open_block", "close_block",
         "missed_turnout_rule", "exclusions"),
        where,
        optional=("options", "number", "min_base_weight"),
    )
    if raw["format"] != PROPOSAL_FORMAT:
        raise ProposalError(f"{where}: format must be {PROPOSAL_FORMAT!r}")

    pid = raw["proposal_id"]
    if not isinstance(pid, str) or not PROPOSAL_ID_RE.fullmatch(pid):
        raise ProposalError(
            f"{where}: proposal_id must be 1-64 chars of A-Z a-z 0-9 _ -, starting"
            f" with a letter or digit, got {pid!r}"
        )
    question = _text(raw["question"], f"{where}.question")

    ptype = raw["type"]
    if ptype not in PROPOSAL_TYPES:
        raise ProposalError(f"{where}: type must be one of {PROPOSAL_TYPES}")

    options: tuple[Option, ...] = ()
    number_range: NumberRange | None = None
    if ptype == CHOICE:
        if "number" in raw:
            raise ProposalError(f"{where}: a choice proposal must not have 'number'")
        if "options" not in raw or not isinstance(raw["options"], list):
            raise ProposalError(f"{where}: a choice proposal needs an 'options' list")
        opts = []
        seen: set[str] = set()
        for i, o in enumerate(raw["options"]):
            w = f"{where}.options[{i}]"
            _require(o, ("id", "label"), w)
            oid = o["id"]
            if not isinstance(oid, str) or not OPTION_ID_RE.fullmatch(oid):
                raise ProposalError(
                    f"{w}: option id must be 1-32 chars of a-z 0-9 _ -, starting with"
                    f" a letter or digit, got {oid!r}"
                )
            if oid == ABSTAIN:
                raise ProposalError(f"{w}: 'abstain' is reserved and cannot be an option")
            if oid in seen:
                raise ProposalError(f"{w}: duplicate option id {oid!r}")
            seen.add(oid)
            opts.append(Option(oid, _text(o["label"], f"{w}.label")))
        if len(opts) < 2:
            raise ProposalError(f"{where}: a choice proposal needs at least 2 options")
        options = tuple(opts)
    else:
        if "options" in raw:
            raise ProposalError(f"{where}: a number proposal must not have 'options'")
        if "number" not in raw:
            raise ProposalError(f"{where}: a number proposal needs a 'number' range")
        nr = raw["number"]
        w = f"{where}.number"
        _require(nr, ("min", "max", "decimal_places"), w)
        dp = nr["decimal_places"]
        if isinstance(dp, bool) or not isinstance(dp, int) or not 0 <= dp <= MAX_DECIMAL_PLACES:
            raise ProposalError(f"{w}.decimal_places must be an integer 0-{MAX_DECIMAL_PLACES}")
        try:
            lo = parse_number(nr["min"], dp)
            hi = parse_number(nr["max"], dp)
        except ValueError as err:
            raise ProposalError(f"{w}: {err}") from None
        if not lo < hi:
            raise ProposalError(f"{w}: min must be less than max")
        number_range = NumberRange(lo, hi, dp)

    open_block = _block_number(raw["open_block"], f"{where}.open_block")
    close_block = _block_number(raw["close_block"], f"{where}.close_block")
    if not open_block <= close_block:
        raise ProposalError(f"{where}: open_block must not be after close_block")
    if close_block > MAX_BLOCK:  # Subtensor block numbers are u32
        raise ProposalError(f"{where}: block numbers must fit in 32 bits (at most {MAX_BLOCK})")
    if close_block - open_block < MIN_WINDOW_BLOCKS:
        raise ProposalError(f"{where}: the window must be at least {MIN_WINDOW_BLOCKS} blocks"
                            f" (48 hours) from open to close, got {close_block - open_block}")

    rule = raw["missed_turnout_rule"]
    if rule not in MISSED_TURNOUT_RULES:
        raise ProposalError(f"{where}: missed_turnout_rule must be one of {MISSED_TURNOUT_RULES}")

    if not isinstance(raw["exclusions"], list):
        raise ProposalError(f"{where}: exclusions must be a list")
    exclusions = []
    seen_ck: set[str] = set()
    for i, item in enumerate(raw["exclusions"]):
        w = f"{where}.exclusions[{i}]"
        _require(item, ("coldkey", "reason"), w, optional=("allow_empty",))
        ck = strict_key(item["coldkey"], w)
        try:
            check_address(ck)
        except AddressError as err:
            raise ProposalError(f"{w}.coldkey: {err}") from None
        allow_empty = item.get("allow_empty", False)
        if not isinstance(allow_empty, bool):
            raise ProposalError(f"{w}.allow_empty: must be true or false")
        if ck in seen_ck:
            raise ProposalError(f"{w}: coldkey {ck} listed twice")
        seen_ck.add(ck)
        exclusions.append(Exclusion(ck, _text(item["reason"], f"{w}.reason"), allow_empty))

    min_base = raw.get("min_base_weight")
    min_base_weight = None
    if min_base is not None:
        if isinstance(min_base, str) and not AMOUNT_RE.fullmatch(min_base):
            raise ProposalError(f"{where}.min_base_weight: not a plain amount: {min_base!r}")
        min_base_weight = _amount(min_base, f"{where}.min_base_weight")

    return Proposal(
        proposal_id=pid,
        question=question,
        type=ptype,
        options=options,
        number_range=number_range,
        open_block=open_block,
        close_block=close_block,
        missed_turnout_rule=rule,
        exclusions=tuple(exclusions),
        min_base_weight=min_base_weight,
        raw=raw,
    )


def load_proposal(path: str | Path) -> Proposal:
    try:
        raw = read_json(path)
    except (SnapshotError, ValueError) as err:  # includes bad JSON and bad UTF-8
        raise ProposalError(f"{path}: {err}") from None
    return parse_proposal(raw, where=str(path))


def proposal_sha256(raw: Any) -> str:
    """SHA-256 of a proposal file's canonical source JSON: sorted keys, no
    insignificant whitespace, non-ASCII written as \\u escapes. Key order and
    whitespace do not change it; any change to any value does, including writing
    out a default explicitly (for example "allow_empty": false), since that
    changes the source. The
    bundle publishes it from the moment a proposal appears, and the refresh
    freezes it once voting opens (review fix 2)."""
    import hashlib
    import json
    text = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()

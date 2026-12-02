"""Snapshot file format for the NOAH (SN82) holder vote.

See README.md for the documented format. This module only parses and
validates files; it never talks to a chain node.

All amounts are SN82 alpha in whole-token units, held as ``Decimal``.
Amounts in files must be JSON strings (preferred) or JSON integers.
JSON floats are rejected so that no binary rounding can creep in.
"""

from __future__ import annotations

from .address import AddressError, check_address

import datetime as dt
import json
import re
from dataclasses import dataclass
from decimal import Decimal, localcontext
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping

SNAPSHOT_FORMAT = "noah-holder-vote/snapshot/v1"
CLOSE_LOCKS_FORMAT = "noah-holder-vote/close-locks/v1"
EXCLUSIONS_FORMAT = "noah-holder-vote/exclusions/v1"
NETUID = 82

UNLOCKED = "unlocked"
DECAYING = "decaying"
PERPETUAL = "perpetual"
LOCK_STATES = (UNLOCKED, DECAYING, PERPETUAL)

ZERO = Decimal(0)
_BLOCK_HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
# Plain decimal: ASCII digits, optional fraction of at most 9 places (1 rao).
_AMOUNT_RE = re.compile(r"^[0-9]{1,15}(\.[0-9]{1,9})?$", re.ASCII)
_PRINTABLE_ASCII_RE = re.compile(r"^[!-~]+$", re.ASCII)  # no spaces
MAX_DECIMAL_PLACES = 9
MAX_INTEGER_DIGITS = 15
# Pinned precision for parsing-time sums; amounts are capped at 24
# significant digits, so sums are exact at 28.
PRECISION = 28


class SnapshotError(ValueError):
    """A snapshot, close-locks or exclusions file is malformed."""


@dataclass(frozen=True)
class Lock:
    state: str
    amount: Decimal


NO_LOCK = Lock(UNLOCKED, ZERO)


@dataclass(frozen=True)
class Holding:
    coldkey: str
    hotkeys: Mapping[str, Decimal]
    lock: Lock
    alpha: Decimal  # total SN82 alpha for the coldkey, summed across hotkeys


@dataclass(frozen=True)
class Snapshot:
    day: dt.date
    block_number: int
    block_hash: str
    holdings: Mapping[str, Holding]

    def alpha(self, coldkey: str) -> Decimal:
        h = self.holdings.get(coldkey)
        return h.alpha if h is not None else ZERO

    def lock(self, coldkey: str) -> Lock:
        h = self.holdings.get(coldkey)
        return h.lock if h is not None else NO_LOCK


@dataclass(frozen=True)
class CloseLocks:
    """Lock state of each coldkey at the close of the vote window."""

    day: dt.date
    block_number: int
    block_hash: str
    locks: Mapping[str, Lock]

    def lock(self, coldkey: str) -> Lock:
        return self.locks.get(coldkey, NO_LOCK)


@dataclass(frozen=True)
class Exclusion:
    coldkey: str
    reason: str
    # True only when the list says this account may hold nothing in the vote's
    # 30-day window (for example an escrow that is empty at the time). Without
    # it, an excluded account that holds nothing there stops the weights: it is
    # most likely a typo, and a typo would leave the real wallet with full weight.
    allow_empty: bool = False


# --------------------------------------------------------------------------
# field helpers


def _amount(value: Any, where: str) -> Decimal:
    """Parse an amount: a string like "100" or "12.345678901", or a JSON integer.

    Strict on purpose: ASCII digits only, no sign, no exponent, no
    underscores or whitespace, at most 9 decimal places and 15 integer digits."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise SnapshotError(
            f"{where}: amount must be a decimal string or integer, got {value!r}"
        )
    text = str(value)
    if not _AMOUNT_RE.fullmatch(text):
        raise SnapshotError(
            f"{where}: amount must be a plain non-negative decimal with at most"
            f" {MAX_INTEGER_DIGITS} integer digits and {MAX_DECIMAL_PLACES}"
            f" decimal places, got {value!r}"
        )
    return Decimal(text)


def _day(value: Any, where: str) -> dt.date:
    if not isinstance(value, str):
        raise SnapshotError(f"{where}: day must be a YYYY-MM-DD string")
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise SnapshotError(f"{where}: bad day {value!r}") from None


def _block_number(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SnapshotError(f"{where}: block_number must be a non-negative integer")
    return value


def _block_hash(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _BLOCK_HASH_RE.fullmatch(value):
        raise SnapshotError(f"{where}: block_hash must be 0x followed by 64 hex digits")
    return value.lower()


def _key(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _PRINTABLE_ASCII_RE.fullmatch(value):
        raise SnapshotError(
            f"{where}: key must be a non-empty printable ASCII string with no"
            f" whitespace, got {value!r}"
        )
    return value


def _require(obj: Any, fields: Iterable[str], where: str,
             optional: Iterable[str] = ()) -> None:
    """Object must have exactly ``fields`` plus any of ``optional``."""
    if not isinstance(obj, dict):
        raise SnapshotError(f"{where}: expected a JSON object")
    fields = tuple(fields)
    missing = [f for f in fields if f not in obj]
    if missing:
        raise SnapshotError(f"{where}: missing field(s) {', '.join(missing)}")
    unknown = sorted(set(obj) - set(fields) - set(optional))
    if unknown:
        raise SnapshotError(f"{where}: unknown field(s) {', '.join(unknown)}")


def _check_format(obj: dict, expected: str, where: str) -> None:
    if obj.get("format") != expected:
        raise SnapshotError(
            f"{where}: format must be {expected!r}, got {obj.get('format')!r}"
        )


def _lock(raw: Any, where: str) -> Lock:
    _require(raw, ("state", "amount"), where)
    state = raw["state"]
    if state not in LOCK_STATES:
        raise SnapshotError(f"{where}: lock state must be one of {LOCK_STATES}")
    amount = _amount(raw["amount"], f"{where}.amount")
    if state == UNLOCKED and amount != 0:
        raise SnapshotError(f"{where}: unlocked lock must have amount 0")
    return Lock(state, amount)


# --------------------------------------------------------------------------
# parsers (dict -> object)


def parse_snapshot(raw: Any, where: str = "snapshot") -> Snapshot:
    _require(raw, ("format", "netuid", "day", "block_number", "block_hash", "coldkeys"), where)
    _check_format(raw, SNAPSHOT_FORMAT, where)
    if raw["netuid"] != NETUID:
        raise SnapshotError(f"{where}: netuid must be {NETUID}")
    day = _day(raw["day"], where)
    block_number = _block_number(raw["block_number"], where)
    block_hash = _block_hash(raw["block_hash"], where)
    if not isinstance(raw["coldkeys"], dict):
        raise SnapshotError(f"{where}: coldkeys must be an object")

    holdings: dict[str, Holding] = {}
    for ck, entry in raw["coldkeys"].items():
        w = f"{where}.coldkeys[{ck}]"
        _key(ck, w)
        _require(entry, ("hotkeys",), w, optional=("lock",))
        if not isinstance(entry["hotkeys"], dict):
            raise SnapshotError(f"{w}.hotkeys must be an object")
        hotkeys = {
            _key(hk, f"{w}.hotkeys"): _amount(amt, f"{w}.hotkeys[{hk}]")
            for hk, amt in entry["hotkeys"].items()
        }
        lock = _lock(entry["lock"], f"{w}.lock") if "lock" in entry else NO_LOCK
        with localcontext() as ctx:
            ctx.prec = PRECISION
            alpha = sum(hotkeys.values(), ZERO)
        if lock.amount > alpha:
            raise SnapshotError(
                f"{w}: locked amount {lock.amount} exceeds the coldkey's alpha {alpha}"
            )
        holdings[ck] = Holding(ck, MappingProxyType(hotkeys), lock, alpha)
    return Snapshot(day, block_number, block_hash, MappingProxyType(holdings))


def parse_close_locks(raw: Any, where: str = "close_locks") -> CloseLocks:
    _require(raw, ("format", "netuid", "day", "block_number", "block_hash", "locks"), where)
    _check_format(raw, CLOSE_LOCKS_FORMAT, where)
    if raw["netuid"] != NETUID:
        raise SnapshotError(f"{where}: netuid must be {NETUID}")
    if not isinstance(raw["locks"], dict):
        raise SnapshotError(f"{where}: locks must be an object")
    locks = {
        _key(ck, where): _lock(lk, f"{where}.locks[{ck}]")
        for ck, lk in raw["locks"].items()
    }
    return CloseLocks(
        _day(raw["day"], where),
        _block_number(raw["block_number"], where),
        _block_hash(raw["block_hash"], where),
        MappingProxyType(locks),
    )


def parse_exclusions(raw: Any, where: str = "exclusions") -> tuple[Exclusion, ...]:
    _require(raw, ("format", "coldkeys"), where)
    _check_format(raw, EXCLUSIONS_FORMAT, where)
    if not isinstance(raw["coldkeys"], list):
        raise SnapshotError(f"{where}: coldkeys must be a list")
    out = []
    seen: set[str] = set()
    for i, item in enumerate(raw["coldkeys"]):
        w = f"{where}.coldkeys[{i}]"
        _require(item, ("coldkey", "reason"), w, optional=("allow_empty",))
        ck = _key(item["coldkey"], w)
        try:
            check_address(ck)
        except AddressError as err:
            raise SnapshotError(f"{w}.coldkey: {err}") from None
        reason = item["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise SnapshotError(f"{w}: reason must be a non-empty string")
        allow_empty = item.get("allow_empty", False)
        if not isinstance(allow_empty, bool):
            raise SnapshotError(f"{w}.allow_empty: must be true or false")
        if ck in seen:
            raise SnapshotError(f"{w}: coldkey {ck} listed twice")
        seen.add(ck)
        out.append(Exclusion(ck, reason, allow_empty))
    return tuple(out)


# --------------------------------------------------------------------------
# file loaders


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    out: dict = {}
    for k, v in pairs:
        if k in out:
            raise SnapshotError(f"duplicate JSON key {k!r}")
        out[k] = v
    return out


def _reject_float(text: str) -> Decimal:
    raise SnapshotError(f"JSON float {text} not allowed; write amounts as strings")


def read_json_text(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_no_duplicates, parse_float=_reject_float)


def read_json(path: str | Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return read_json_text(fh.read())


def load_snapshot(path: str | Path) -> Snapshot:
    return parse_snapshot(read_json(path), where=str(path))


def load_snapshot_dir(directory: str | Path) -> list[Snapshot]:
    """Load every ``*.json`` snapshot in a directory, oldest day first."""
    snaps = [load_snapshot(p) for p in sorted(Path(directory).glob("*.json"))]
    return sorted(snaps, key=lambda s: s.day)


def load_close_locks(path: str | Path) -> CloseLocks:
    return parse_close_locks(read_json(path), where=str(path))


def load_exclusions(path: str | Path) -> tuple[Exclusion, ...]:
    return parse_exclusions(read_json(path), where=str(path))

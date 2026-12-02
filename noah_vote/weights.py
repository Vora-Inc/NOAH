"""Voting-weight calculator for the NOAH (SN82) holder vote.

Pure functions over parsed snapshots. No I/O, no chain access.

Holding age is layered: each layer of the balance is aged separately. The
lowest balance over the most recent N daily snapshots is the amount that is
at least N days old, and each layer earns the bonus for its own age::

    H(N)        = 1 + 0.10 * min(N, 365) / 365
    base        = min(open snapshot, average of 30 daily snapshots)  # PROPOSED
    m(N)        = min(base, lowest balance in the most recent N snapshots)
    aged weight = sum_{N=1..364} (m(N) - m(N+1)) * H(N)  +  m(365) * H(365)
    weight      = aged weight + min(locked, base) * L

N counts daily snapshots back from and including the open snapshot. Days
before the supplied history count as a balance of 0.

L is 0 (unlocked), 0.15 (decaying / conviction lock) or 0.30 (perpetual
lock). The 0.30 rate is kept only for locked mass that is perpetual at vote
open and still perpetual and in place at the close of the window; any
other locked mass counted at open earns the decaying rate.

All results are exact ``Decimal`` values. Rounding is for display only
(see ``round2`` / ``round4``).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from types import MappingProxyType
from typing import Iterable, Mapping, Sequence

from .snapshot import (
    DECAYING,
    PERPETUAL,
    UNLOCKED,
    ZERO,
    CloseLocks,
    Exclusion,
    Snapshot,
    SnapshotError,
    _key,
)

# PROPOSED: the averaging window is 30 daily snapshots.
WINDOW_DAYS = 30
# PROPOSED: holding-age bonus is 10% after 365 days.
AGE_CAP_DAYS = 365
AGE_BONUS = Decimal("0.10")
# PROPOSED: lock bonus rates are 0.15 (decaying) and 0.30 (perpetual).
LOCK_RATES: Mapping[str, Decimal] = MappingProxyType(
    {UNLOCKED: Decimal("0"), DECAYING: Decimal("0.15"), PERPETUAL: Decimal("0.30")}
)

# Working precision, pinned so results never depend on the caller's decimal
# context. 28 significant digits (Python's default) is far beyond 9-decimal
# (rao) balances; only non-terminating quotients (e.g. sum/30, N/365) are
# rounded, and at the 28th digit.
_PRECISION = 28


class WeightInputError(ValueError):
    """The inputs to compute_weights are inconsistent."""


class ExclusionHoldsNothing(WeightInputError):
    """An exclusion holds nothing in the 30-day window and is not marked
    allow_empty: a fact about the proposal's terms, not about the inputs."""


@dataclass(frozen=True)
class WalletWeight:
    coldkey: str
    excluded: bool
    exclusion_reason: str | None
    open_alpha: Decimal
    window_average: Decimal
    base: Decimal
    aged_weight: Decimal  # sum of layer amount * H(layer age)
    effective_multiplier: Decimal  # aged_weight / base (1 when base is 0)
    oldest_layer_days: int  # age of the oldest layer, capped at 365; 0 if none
    # (age in days, amount) per layer, oldest first; age 365 means 365 or more.
    layers: tuple[tuple[int, Decimal], ...]
    # True when the oldest layer runs back to the earliest snapshot supplied
    # and fewer than 365 days were supplied: its age may be understated.
    age_reaches_history_start: bool
    lock_state_at_open: str
    locked_at_open: Decimal
    locked_used: Decimal  # min(locked, base)
    perpetual_used: Decimal  # part of locked_used earning 0.30
    decaying_used: Decimal  # part of locked_used earning 0.15
    lock_rate: Decimal  # L (effective, = lock_extra / locked_used)
    lock_extra: Decimal  # min(locked, base) * L
    total_weight: Decimal
    breakdown: str


@dataclass(frozen=True)
class WeightResult:
    open_day: dt.date
    open_block_number: int
    open_block_hash: str
    wallets: Mapping[str, WalletWeight]
    eligible_weight_total: Decimal  # excluded wallets omitted
    # Exclusion-list coldkeys that hold nothing in the 30-day window. Either
    # an empty wallet or a typo in the list; a caller should check this.
    exclusions_not_in_window: tuple[str, ...]


def holding_multiplier(days: int) -> Decimal:
    """H(N) = 1 + 0.10 * min(N, 365) / 365, for a layer aged N days."""
    if days < 0:
        raise ValueError("holding age cannot be negative")
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        return 1 + AGE_BONUS * min(days, AGE_CAP_DAYS) / AGE_CAP_DAYS


def round2(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def round4(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def select_vote_inputs(
    snapshots: Iterable[Snapshot], open_day: dt.date
) -> tuple[Snapshot, list[Snapshot], list[Snapshot]]:
    """Split daily snapshots into (open, 30-day window, earlier history) for
    an explicitly named open day. Snapshots after ``open_day`` are ignored,
    so a stray later file cannot silently become the open."""
    ordered = sorted((s for s in snapshots if s.day <= open_day), key=lambda s: s.day)
    if not ordered or ordered[-1].day != open_day:
        raise WeightInputError(f"no snapshot for open day {open_day}")
    if len(ordered) < WINDOW_DAYS:
        raise WeightInputError(
            f"need at least {WINDOW_DAYS} daily snapshots ending {open_day}"
        )
    return ordered[-1], ordered[-WINDOW_DAYS:], ordered[:-WINDOW_DAYS]


def _exclusion_map(exclusions: Iterable[Exclusion | str]) -> dict[str, str]:
    return {ck: reason for ck, (reason, _) in _exclusion_entries(exclusions).items()}


def _exclusion_entries(exclusions: Iterable[Exclusion | str]) -> dict[str, tuple[str, bool]]:
    if isinstance(exclusions, (str, bytes, Mapping)):
        raise WeightInputError("exclusions must be a list of Exclusion or coldkey strings")
    out: dict[str, tuple[str, bool]] = {}
    for e in exclusions:
        if isinstance(e, Exclusion):
            ck, reason, allow = e.coldkey, e.reason, e.allow_empty
            if not isinstance(allow, bool):
                raise WeightInputError(f"exclusion {ck}: allow_empty must be True or False")
        elif isinstance(e, str):
            ck, reason, allow = e, "excluded", False
        else:
            raise WeightInputError(f"bad exclusion entry {e!r}")
        try:
            _key(ck, "exclusion")
        except SnapshotError as err:
            raise WeightInputError(str(err)) from None
        if ck in out:
            raise WeightInputError(f"coldkey {ck} excluded twice")
        out[ck] = (reason, allow)
    return out


def _check_series(series: Sequence[Snapshot]) -> None:
    hashes = [s.block_hash for s in series]
    if len(set(hashes)) != len(hashes):
        raise WeightInputError("the same block hash appears on more than one day")
    for prev, cur in zip(series, series[1:]):
        if cur.day != prev.day + dt.timedelta(days=1):
            raise WeightInputError(
                f"daily snapshots must be consecutive days: {prev.day} then {cur.day}"
            )
        if cur.block_number <= prev.block_number:
            raise WeightInputError(
                f"block numbers must increase day to day: {prev.day} #{prev.block_number}"
                f" then {cur.day} #{cur.block_number}"
            )


def compute_weights(
    open_snapshot: Snapshot,
    window: Sequence[Snapshot],
    *,
    history: Sequence[Snapshot] = (),
    exclusions: Iterable[Exclusion | str] = (),
    close_locks: CloseLocks | None = None,
) -> WeightResult:
    """Compute voting weight for every coldkey present in the 30-day window.

    ``window`` is the 30 daily snapshots ending at (and including)
    ``open_snapshot``. ``history`` is any earlier daily snapshots, oldest
    first, ending the day before ``window[0]``; supply it whenever holding
    age may exceed 30 days (up to 365 days are ever counted).

    ``close_locks`` is required when any eligible wallet holds a perpetual
    lock at vote open.
    """
    window = list(window)
    history = list(history)
    if len(window) != WINDOW_DAYS:
        raise WeightInputError(f"window must hold exactly {WINDOW_DAYS} daily snapshots")
    if window[-1] != open_snapshot:
        raise WeightInputError("the window's last snapshot must be the open snapshot")
    series = history + window
    _check_series(series)
    if close_locks is not None and (
        close_locks.block_number <= open_snapshot.block_number
        or close_locks.day < open_snapshot.day
    ):
        raise WeightInputError(
            "close-of-window locks must be read at a block after the open snapshot"
        )

    entries = _exclusion_entries(exclusions)
    excluded = {ck: reason for ck, (reason, _) in entries.items()}

    coldkeys = sorted({ck for snap in window for ck in snap.holdings})
    # An excluded account that holds nothing in the window is most likely a
    # typo, which would leave the wallet it meant with full weight: refused,
    # unless the list marks that entry allow_empty.
    # presence is a positive holding somewhere in the window, not a zero row
    held = {ck for snap in window for ck, h in snap.holdings.items() if h.alpha > 0}
    absent = sorted(ck for ck, (_, allow) in entries.items() if ck not in held and not allow)
    if absent:
        raise ExclusionHoldsNothing(
            f"{len(absent)} excluded account(s) hold nothing in the 30-day window: "
            + ", ".join(absent) + ". Check each address; mark an entry \"allow_empty\": true"
            " only if that account is meant to hold nothing")

    wallets: dict[str, WalletWeight] = {}
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        for ck in coldkeys:
            if ck in excluded:
                wallets[ck] = _excluded_wallet(ck, excluded[ck], open_snapshot)
            else:
                wallets[ck] = _wallet_weight(ck, open_snapshot, window, series, close_locks)
        eligible_total = sum(
            (w.total_weight for w in wallets.values() if not w.excluded), ZERO
        )

    return WeightResult(
        open_day=open_snapshot.day,
        open_block_number=open_snapshot.block_number,
        open_block_hash=open_snapshot.block_hash,
        wallets=MappingProxyType(wallets),
        eligible_weight_total=eligible_total,
        exclusions_not_in_window=tuple(sorted(set(excluded) - set(coldkeys))),
    )


def _excluded_wallet(ck: str, reason: str, open_snapshot: Snapshot) -> WalletWeight:
    lock = open_snapshot.lock(ck)
    return WalletWeight(
        coldkey=ck,
        excluded=True,
        exclusion_reason=reason,
        open_alpha=open_snapshot.alpha(ck),
        window_average=ZERO,
        base=ZERO,
        aged_weight=ZERO,
        effective_multiplier=Decimal(1),
        oldest_layer_days=0,
        layers=(),
        age_reaches_history_start=False,
        lock_state_at_open=lock.state,
        locked_at_open=lock.amount,
        locked_used=ZERO,
        perpetual_used=ZERO,
        decaying_used=ZERO,
        lock_rate=ZERO,
        lock_extra=ZERO,
        total_weight=ZERO,
        breakdown=f"excluded ({reason}): no voting weight",
    )


def _age_layers(
    ck: str, base: Decimal, series: Sequence[Snapshot]
) -> tuple[tuple[tuple[int, Decimal], ...], bool]:
    """Layered rule: ((age, amount) oldest first, reaches-history-start)."""
    if base <= 0:
        return (), False
    m: list[Decimal] = []  # m[N-1] = m(N)
    running = base
    for n in range(1, AGE_CAP_DAYS + 1):
        running = min(running, series[-n].alpha(ck)) if n <= len(series) else ZERO
        m.append(running)
    layers = [(n, m[n - 1] - m[n]) for n in range(1, AGE_CAP_DAYS) if m[n - 1] != m[n]]
    if m[-1] > 0:
        layers.append((AGE_CAP_DAYS, m[-1]))
    reaches_start = len(series) < AGE_CAP_DAYS and m[len(series) - 1] > 0
    return tuple(reversed(layers)), reaches_start


def _layer_summary(layers: Sequence[tuple[int, Decimal]]) -> str:
    full = sum((a for d, a in layers if d >= AGE_CAP_DAYS), ZERO)
    mid = sum((a for d, a in layers if WINDOW_DAYS <= d < AGE_CAP_DAYS), ZERO)
    young = sum((a for d, a in layers if d < WINDOW_DAYS), ZERO)
    return (
        f"layers: {round2(full)} at 365+d, {round2(mid)} at 30-364d,"
        f" {round2(young)} under 30d ({len(layers)} layer{'s' if len(layers) != 1 else ''})"
    )


def _wallet_weight(
    ck: str,
    open_snapshot: Snapshot,
    window: Sequence[Snapshot],
    series: Sequence[Snapshot],
    close_locks: CloseLocks | None,
) -> WalletWeight:
    open_alpha = open_snapshot.alpha(ck)
    window_sum = sum((s.alpha(ck) for s in window), ZERO)
    window_avg = window_sum / WINDOW_DAYS

    # base = min(open, average). The comparison is done as open * 30 <= sum
    # so it stays exact even when sum/30 does not terminate.
    base_is_open = open_alpha * WINDOW_DAYS <= window_sum
    base = open_alpha if base_is_open else window_avg

    # Lock extra.
    lock = open_snapshot.lock(ck)
    locked_used = ZERO if lock.state == UNLOCKED else min(lock.amount, base)
    perpetual_used = ZERO
    if lock.state == PERPETUAL and locked_used > 0:
        if close_locks is None:
            raise WeightInputError(
                f"{ck} holds a perpetual lock at vote open; close-of-window lock"
                " flags are required"
            )
        close = close_locks.lock(ck)
        if close.state == PERPETUAL:
            perpetual_used = min(lock.amount, close.amount, locked_used)
    decaying_used = locked_used - perpetual_used
    lock_extra = perpetual_used * LOCK_RATES[PERPETUAL] + decaying_used * LOCK_RATES[DECAYING]
    lock_rate = lock_extra / locked_used if locked_used > 0 else ZERO

    # Layered holding age.
    layers, reaches_start = _age_layers(ck, base, series)
    aged = sum((amt * holding_multiplier(age) for age, amt in layers), ZERO)
    effective = aged / base if base > 0 else Decimal(1)
    oldest = layers[0][0] if layers else 0
    age_txt = (
        f"{_layer_summary(layers)}; oldest {oldest}d"
        f"{' (may be understated)' if reaches_start else ''}"
        f" -> aged {round2(aged)}, multiplier {round4(effective)}"
    )
    total = aged + lock_extra

    parts = [
        f"base {round2(base)} = min(open {round2(open_alpha)}, 30d avg {round2(window_avg)})",
        age_txt,
    ]
    if lock.state == UNLOCKED:
        parts.append("unlocked")
    else:
        lock_txt = f"{lock.state} lock {round2(lock.amount)}, used {round2(locked_used)}"
        if perpetual_used:
            lock_txt += f"; {round2(perpetual_used)} x 0.30"
        if decaying_used:
            lock_txt += f"; {round2(decaying_used)} x 0.15"
        parts.append(f"{lock_txt} = +{round2(lock_extra)}")
    parts.append(f"weight {round2(total)}")

    return WalletWeight(
        coldkey=ck,
        excluded=False,
        exclusion_reason=None,
        open_alpha=open_alpha,
        window_average=window_avg,
        base=base,
        aged_weight=aged,
        effective_multiplier=effective,
        oldest_layer_days=oldest,
        layers=layers,
        age_reaches_history_start=reaches_start,
        lock_state_at_open=lock.state,
        locked_at_open=lock.amount,
        locked_used=locked_used,
        perpetual_used=perpetual_used,
        decaying_used=decaying_used,
        lock_rate=lock_rate,
        lock_extra=lock_extra,
        total_weight=total,
        breakdown="; ".join(parts),
    )

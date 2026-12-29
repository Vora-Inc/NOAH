"""Validate collateral observations before using them as spendable-pay evidence.

Check storage-map key arity against metadata and compare the coldkey aggregate
with its individual positions. A decoded default zero alone does not prove that
an otherwise malformed query read the intended key. Manual collateral changes
and registration principal require separate classification from earnings."""

import hashlib
import logging
from collections import Counter
from dataclasses import dataclass

from .deposit_batches import _args, _name, _require, _unit_success
from .sources import Refusal
from .ss58 import NotAnAddress, address_of, public_key_of

_logger = logging.getLogger(__name__)


class QuestionNotWellFormed(Refusal):
    """The query has not been shown to match the storage map's declared key shape."""


class LockDesynced(Refusal):
    """A wallet's aggregate lock disagreeing with the positions under it."""


class NotACollateralEntry(Refusal):
    """A collateral position that is not the struct the chain stores."""


@dataclass(frozen=True)
class SettleEffect:
    """What an epoch did to one lock: pay captured, or pay released."""

    paid_locked_arrival_rao: int
    pay_unlocked_rao: int


def well_formed(field, block, *, keys_given, keys_declared):
    """Whether the question asked has the shape the chain says the map takes.

    The check that survives an empty map, which is the case the control-key
    idiom cannot serve and the case that matters most at launch.
    """
    if keys_given != keys_declared:
        raise QuestionNotWellFormed(
            f"reading {field} at block {block}: the question supplied {keys_given} key(s) "
            f"and the chain declares this map takes {keys_declared}. A question with too "
            f"few keys is accepted and answers 'not there' without complaining, so a "
            f"malformed question and a real absence are the same bytes and nothing this "
            f"read said can be used."
        )
    return True


# The four fields the chain stores per position (`lib.rs:420-436`). Only the
# first is a balance held today.
LOCKED, DRAIN_RATIO, MIN_LOCKED, EARNED = "locked", "drain_ratio", "min_locked", "earned"


def locked_of(entry, *, hotkey, block):
    """What this position holds locked right now, or nothing.

    **`MinerCollateral` does not map to a balance.** It maps to a four-field
    struct, and only `locked` is alpha held today. The other three are each a
    plausible wrong answer:

    - `min_locked` is a floor on FUTURE drain, not a balance now. The drain
      never releases below it, so a reader summing it overstates what is
      locked. It sits next to `locked` in the same struct and is the mistake
      most likely to look right.
    - `drain_ratio` is `U64F64` fixed point. In a rao field it is wrong by
      about eighteen quintillion rather than wrong by a little, which at least
      fails loudly.
    - `earned` is lifetime observability, not a position.

    Absence stays absence. This map is `OptionQuery` (`lib.rs:3265-3281`, spec 450,
    was `:3092-3101` at spec 447), so a missing row genuinely means no collateral,
    unlike the per-wallet aggregate, which is `ValueQuery` and cannot report its
    own absence at all. That
    asymmetry runs against the intuition: the aggregate is the cheaper read and
    the one a reader trusts more, and it is the one that cannot say it found
    nothing.
    """
    if entry is None:
        return 0
    if not isinstance(entry, dict):
        raise NotACollateralEntry(
            f"the collateral for {hotkey} at block {block} came back as {entry!r}. This map "
            f"holds a four-field struct, not a balance, so a reader taking it as a number "
            f"has picked one of the four by accident. Absence is passed as None."
        )
    if LOCKED not in entry:
        raise NotACollateralEntry(
            f"the collateral for {hotkey} at block {block} has no {LOCKED!r} field, only "
            f"{sorted(entry)}. Nothing else in this struct is alpha held today: "
            f"{MIN_LOCKED!r} is a floor on future drain, {DRAIN_RATIO!r} is fixed point, and "
            f"{EARNED!r} is lifetime observability."
        )
    value = entry[LOCKED]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise NotACollateralEntry(
            f"the locked alpha for {hotkey} at block {block} is {value!r}, which is not a "
            f"decoded whole number."
        )
    return value


def lock_total_rao(*, coldkey, block, aggregate_rao, positions):
    """A wallet's locked alpha, from two maps that must agree.

    ``aggregate_rao`` is ``ColdkeyMinerCollateral`` for the wallet.
    ``positions`` is ``MinerCollateral``'s locked figure per hotkey. The runtime
    keeps the first as the sum of the second, so disagreement means one of the
    two readings is wrong and neither may be used.
    """
    summed = sum(positions.values())
    if summed != aggregate_rao:
        shown = ", ".join(f"{hotkey}={amount}" for hotkey, amount in sorted(positions.items()))
        raise LockDesynced(
            f"for {coldkey} at block {block} the wallet's total locked collateral reads "
            f"{aggregate_rao}, and its positions sum to {summed} ({shown or 'no positions'}). "
            f"Three causes, which need chasing differently, which is why both readings are "
            f"printed rather than summarised. The position read may have its hotkey and "
            f"coldkey the wrong way round, which is well formed and returns absent. The "
            f"chain's own bookkeeping may have desynced, because the aggregate is maintained "
            f"incrementally rather than recomputed. Or a desync that would have gone negative "
            f"was floored at zero by that subtraction's saturation, in which case the "
            f"aggregate is not merely wrong but wrong DOWNWARD, understating what is locked. "
            f"That third one is the dangerous direction for anyone using this figure as a "
            f"ceiling: it reads lower than truth, so it permits more than the chain will."
        )
    return aggregate_rao


# Events that move a lock by a miner's own hand rather than by the epoch. There
# is no removal event because there is no manual removal: a lock only drains
# through earned emission.
BY_HAND = ("CollateralLocked", "MinCollateralSet")


class CollateralEventUnreadable(Refusal):
    """A relevant event cannot be assigned to a definite subnet."""


def _in_subnet(event, netuid):
    module = event.get("module_id")
    if not isinstance(module, str) or not module:
        raise CollateralEventUnreadable("collateral event has no valid pallet identity")
    if module != "SubtensorModule":
        return False
    attributes = event.get("attributes")
    if isinstance(attributes, dict):
        observed = attributes.get("netuid")
    elif isinstance(attributes, (tuple, list)) and attributes:
        observed = attributes[0]
    else:
        observed = None
    if type(netuid) is not int or not 0 <= netuid < 2**16:
        raise CollateralEventUnreadable("collateral reader needs a valid subnet number")
    if type(observed) is not int or not 0 <= observed < 2**16:
        raise CollateralEventUnreadable(
            f"{event.get('event_id')} has no valid subnet number; collateral is unreadable"
        )
    if observed != netuid:
        return False
    if event.get("event_id") == "NeuronRegistered":
        if not isinstance(attributes, (tuple, list)) or len(attributes) != 3:
            raise CollateralEventUnreadable("registration event has an unsupported shape")
        if not isinstance(attributes[2], str) or not attributes[2]:
            raise CollateralEventUnreadable("registration event has no hotkey")
    elif not isinstance(attributes, dict):
        raise CollateralEventUnreadable("collateral event has an unsupported shape")
    elif not isinstance(attributes.get("hotkey"), str) or not attributes["hotkey"]:
        raise CollateralEventUnreadable("collateral event has no valid hotkey")
    return True


def collateral_moved_by_hand(events, *, netuid):
    """The hotkeys whose collateral a miner changed by hand in this block.

    Only events belonging to ``netuid`` participate. A foreign subnet cannot
    change this subnet's collateral maps. Missing/malformed subnet identity
    refuses instead of silently treating a relevant movement as absent.

    Returned as hotkeys rather than wallets, because **the event does not carry
    the coldkey** (`macros/events.rs:773-782`) and the lock is keyed by one. Nor
    can the coldkey be recovered from the hotkey's owner: `add_collateral` locks
    against the *signer*, and a nominator staking to somebody else's hotkey is a
    different coldkey from that hotkey's owner.

    `collateral_hand_moves` finds the coldkey from the signed calls where they
    prove it. A movement it cannot place still makes every wallet paid in the
    same EPOCH block unreadable: hold out, mark not-read, and name it.
    """
    moved = set()
    for event in events:
        if event.get("event_id") in BY_HAND and _in_subnet(event, netuid):
            attributes = event.get("attributes") or {}
            hotkey = attributes.get("hotkey")
            if hotkey is not None:
                moved.add(hotkey)
            else:
                # A movement we cannot even name is still a movement, and
                # treating it as absent is the failure this module exists for.
                moved.add(f"<unnamed hotkey in {event.get('event_id')}>")
    return moved


def collateral_locked_at_registration(events, *, netuid):
    """Identify miner hotkeys whose registration locked collateral in this block.

    Both the registration and lock must belong to ``netuid``.
    Match the chain event shape; unrelated balance or collateral changes are not
    registration evidence."""
    registered = set()
    for event in events:
        if event.get("event_id") != "NeuronRegistered" or not _in_subnet(event, netuid):
            continue
        attributes = event.get("attributes")
        if isinstance(attributes, (tuple, list)) and len(attributes) == 3:
            registered.add(attributes[2])
    if not registered:
        return set()
    locked = set()
    for event in events:
        if event.get("event_id") != "CollateralLocked" or not _in_subnet(event, netuid):
            continue
        attributes = event.get("attributes")
        hotkey = attributes.get("hotkey") if isinstance(attributes, dict) else None
        if hotkey in registered:
            locked.add(hotkey)
    return locked


# ---- whose collateral an ``add_collateral`` call locked --------------------
#
# The event names no coldkey, so it is read from the signed call. Inside a
# wrapper the coldkey charged is the origin the wrapper dispatches with, and an
# inner call can fail while the extrinsic succeeds.
#
# The runtime deposits a wrapper's own event after everything its inner calls
# deposited, and rolls back the events of a call that failed. So the events of
# one extrinsic, read backwards beside its call tree, say exactly which inner
# calls ran: each wrapper's closing event is always the last one not yet
# explained. Anything left over, missing or out of place leaves that whole
# extrinsic unattributed.

#: How many wrappers may stand between the signature and ``add_collateral``.
MAX_WRAPPER_DEPTH = 5

_ADD_COLLATERAL = ("SubtensorModule", "add_collateral")
_LOCKED = ("SubtensorModule", "CollateralLocked")
_BATCHES = {("Utility", "batch"), ("Utility", "batch_all"), ("Utility", "force_batch")}
_PROXIES = {("Proxy", "proxy"), ("Proxy", "proxy_announced")}
_MULTISIGS = {("Multisig", "as_multi"), ("Multisig", "as_multi_threshold_1")}
_ITEM_COMPLETED, _ITEM_FAILED = ("Utility", "ItemCompleted"), ("Utility", "ItemFailed")
_BATCH_COMPLETED = ("Utility", "BatchCompleted")
_BATCH_WITH_ERRORS = ("Utility", "BatchCompletedWithErrors")
_BATCH_INTERRUPTED = ("Utility", "BatchInterrupted")
_PROXY_EXECUTED = ("Proxy", "ProxyExecuted")
_MULTISIG_EXECUTED = ("Multisig", "MultisigExecuted")
_TRACED = {
    _LOCKED, _ITEM_COMPLETED, _ITEM_FAILED, _BATCH_COMPLETED, _BATCH_WITH_ERRORS,
    _BATCH_INTERRUPTED, _PROXY_EXECUTED, _MULTISIG_EXECUTED,
}


@dataclass(frozen=True)
class AddedLock:
    """One ``add_collateral`` that ran, and the coldkey it charged."""

    coldkey: str
    rao: int
    event_ordinal: int


@dataclass(frozen=True)
class HandMoves:
    """A block's collateral moved by hand: what has a coldkey, and what has none.

    ``unattributed`` holds hotkeys. Registration's own locks, one for each
    ``NeuronRegistered``, are in neither:
    `collateral_locked_at_registration` reports those."""

    added: tuple = ()
    unattributed: tuple = ()


def _event_name(event):
    return event.get("module_id"), event.get("event_id")


def _account(value):
    """The public key of an AccountId or a MultiAddress ``Id``, or a refusal."""
    if isinstance(value, dict) and set(value) == {"Id"}:
        value = value["Id"]
    if isinstance(value, str) and value.startswith("0x"):
        raw = bytes.fromhex(value[2:])
        _require(len(raw) == 32)
        return raw
    return public_key_of(value)


def multisig_account(signatories, threshold):
    """The account pallet-multisig derives for these public keys and threshold."""
    keys = sorted(signatories)
    _require(0 < len(keys) == len(set(keys)) < 2**14 and 0 < threshold < 2**16)
    # SCALE compact length: one byte below 64, two bytes below 2**14.
    count = len(keys)
    length = bytes([count << 2]) if count < 64 else (count << 2 | 1).to_bytes(2, "little")
    entropy = b"modlpy/utilisuba" + length + b"".join(keys) + threshold.to_bytes(2, "little")
    return hashlib.blake2b(entropy, digest_size=32).digest()


def _carries_a_call(value):
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if "call_function" in item:
                return True
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)
    return False


def _take(events, *names):
    _require(events and _event_name(events[-1]) in names)
    return events.pop()


def _succeeded(event):
    result = event["attributes"]["result"]
    if isinstance(result, dict) and set(result) == {"Err"}:
        return False
    _require(_unit_success(result))
    return True


def _trace(call, origin, events, depth, locks):
    """Explain one completed call from the end of ``events``, consuming its own.

    Appends ``(event, public key or None)`` to ``locks``. None is a lock made by
    some call other than ``add_collateral``."""
    name = _name(call)
    args = _args(call)
    if name == _ADD_COLLATERAL:
        event = _take(events, _LOCKED)
        observed = event["attributes"]
        _require(type(args["netuid"]) is int and args["netuid"] == observed["netuid"])
        _require(_account(args["hotkey"]) == _account(observed["hotkey"]))
        _require(type(observed["locked"]) is int and observed["locked"] > 0)
        locks.append((event, origin))
        return
    if name not in _BATCHES | _PROXIES | _MULTISIGS:
        _require(not _carries_a_call(args))  # a wrapper this reader does not know
        while events and _event_name(events[-1]) == _LOCKED:
            locks.append((events.pop(), None))
        return

    _require(depth < MAX_WRAPPER_DEPTH)
    if name in _BATCHES:
        calls = args["calls"]
        _require(isinstance(calls, (list, tuple)))
        forced = name == ("Utility", "force_batch")
        closings = [_BATCH_COMPLETED]
        if forced:
            closings.append(_BATCH_WITH_ERRORS)
        elif name == ("Utility", "batch"):
            closings.append(_BATCH_INTERRUPTED)
        closing = _take(events, *closings)
        if _event_name(closing) == _BATCH_INTERRUPTED:
            index = closing["attributes"]["index"]
            _require(type(index) is int and 0 <= index < len(calls))
            calls = calls[:index]
        failed = 0
        for inner in reversed(calls):
            item = _take(events, _ITEM_COMPLETED, *([_ITEM_FAILED] if forced else []))
            if _event_name(item) == _ITEM_FAILED:
                failed += 1
            else:
                _trace(inner, origin, events, depth + 1, locks)
        _require(not forced or bool(failed) == (_event_name(closing) == _BATCH_WITH_ERRORS))
    elif name in _PROXIES:
        if _succeeded(_take(events, _PROXY_EXECUTED)):
            _trace(args["call"], _account(args["real"]), events, depth + 1, locks)
    else:
        if not events or _event_name(events[-1]) != _MULTISIG_EXECUTED:
            return  # an approval short of the threshold: the inner call has not run
        executed = events.pop()
        if not _succeeded(executed):
            return
        threshold = 1 if name[1] == "as_multi_threshold_1" else args["threshold"]
        _require(type(threshold) is int)
        others = [_account(other) for other in args["other_signatories"]]
        account = multisig_account([origin, *others], threshold)
        observed, inner = executed["attributes"], args["call"]
        # The execution event must name the derived account. Missing identity
        # is unreadable evidence, not permission to assume it matched.
        _require(_account(observed["multisig"]) == account)
        if observed.get("call_hash") is not None and inner.get("call_hash") is not None:
            _require(observed["call_hash"] == inner["call_hash"])
        _trace(inner, account, events, depth + 1, locks)


def _locks_of_extrinsic(events, extrinsics, index):
    """Every ``CollateralLocked`` of one extrinsic with the public key it charged."""
    _require(extrinsics is not None and 0 <= index < len(extrinsics))
    own = [e for e in events if type(e.get("extrinsic_idx")) is int and e["extrinsic_idx"] == index]
    outcomes = [e["event_id"] for e in own if e.get("module_id") == "System"]
    _require("ExtrinsicFailed" not in outcomes)
    record = extrinsics[index]
    if _name(record["call"]) in _BATCHES | _PROXIES | _MULTISIGS:
        _require(outcomes.count("ExtrinsicSuccess") == 1)
    traced, locks = [e for e in own if _event_name(e) in _TRACED], []
    _trace(record["call"], _account(record["address"]), traced, 0, locks)
    _require(not traced)
    return locks


def collateral_hand_moves(events, extrinsics, *, netuid, block):
    """Sort this block's hand-made collateral changes by whether a coldkey is proved.

    ``add_collateral`` locks against the coldkey it is dispatched for: the
    signer, a proxy's ``real``, or the multisig account. The amount is the
    event's ``locked``: what this call added, never the running
    ``total_locked`` and never an epoch's pay.

    A lock whose coldkey cannot be established is logged and named, not guessed
    and not refused: a refusal would let any one miner's unusual transaction
    stop the day for everybody. ``extrinsics`` is None when this run did not
    read them, and then no lock can be placed. `MinCollateralSet` is never
    placed. Only an event with no readable subnet or hotkey refuses."""
    ours = [e for e in events if e.get("event_id") in BY_HAND and _in_subnet(e, netuid)]
    # A registration makes at most one lock, so each accounts for one and no
    # more. Any further lock on the same hotkey was made by some other call.
    registrations = Counter(
        (e.get("extrinsic_idx"), e["attributes"][2])
        for e in events
        if e.get("event_id") == "NeuronRegistered" and _in_subnet(e, netuid)
    )

    def lock_key(event):
        return event.get("extrinsic_idx"), event["attributes"]["hotkey"]

    charged = {}
    for index in {e.get("extrinsic_idx") for e in ours if _event_name(e) == _LOCKED}:
        if type(index) is not int:
            continue
        try:
            locks = [
                (event, address_of(key) if key is not None else None)
                for event, key in _locks_of_extrinsic(events, extrinsics, index)
                if event["attributes"]["netuid"] == netuid
            ]
            by_other_calls = Counter(lock_key(event) for event, coldkey in locks if not coldkey)
            _require(all(n <= registrations[key] for key, n in by_other_calls.items()))
            _require(all(type(event.get("ordinal_in_block")) is int for event, _ in locks))
        except (NotAnAddress, KeyError, IndexError, TypeError, ValueError, AttributeError):
            continue
        charged.update((id(event), coldkey) for event, coldkey in locks if coldkey)

    added, unattributed = [], []
    for event in ours:
        hotkey = event["attributes"]["hotkey"]
        if id(event) in charged:
            added.append(
                AddedLock(
                    charged[id(event)], event["attributes"]["locked"], event["ordinal_in_block"]
                )
            )
        elif _event_name(event) != _LOCKED:
            unattributed.append(hotkey)
        elif registrations[lock_key(event)] > 0:
            registrations[lock_key(event)] -= 1
        else:
            unattributed.append(hotkey)
            _logger.warning(
                "collateral locked on hotkey %s in block %s (extrinsic %s) was not recorded as "
                "a locked arrival: its calls and events do not prove which coldkey an "
                "add_collateral call charged",
                hotkey,
                block,
                event.get("extrinsic_idx"),
            )
    return HandMoves(tuple(added), tuple(unattributed))


def collateral_added_by_signer(events, extrinsics, *, netuid, block):
    """Principal each coldkey locked with ``add_collateral``: ``{coldkey: rao}``."""
    moves = collateral_hand_moves(events, extrinsics, netuid=netuid, block=block)
    return held_after_swaps(moves.added, ())


def held_after_swaps(added, swaps):
    """The added principal by the coldkey holding it when the block ended.

    A coldkey swap moves the collateral with it, and the lineage counts the old
    coldkey's rows only for blocks before the swap's. Principal added earlier in
    the swap's own block therefore belongs to the new coldkey's row, or neither
    coldkey's history would contain it. Added after the swap, it stays put."""
    held = {}
    ordered = sorted(swaps, key=lambda swap: swap.event_ordinal)
    for lock in added:
        holder = lock.coldkey
        for swap in ordered:
            if swap.event_ordinal > lock.event_ordinal and swap.old_coldkey == holder:
                holder = swap.new_coldkey
        held[holder] = held.get(holder, 0) + lock.rao
    return held


def settle_effect(*, before_rao, after_rao, announced_rao):
    """What the epoch's settle did, with what the miner did taken out.

    ``announced_rao`` is the net change the block's own collateral events
    account for. Subtracted rather than ignored: a miner topping up in the same
    block otherwise reads as pay captured, and that wallet is held out of a day
    it earned normally.
    """
    moved = after_rao - before_rao - announced_rao
    if moved > 0:
        return SettleEffect(paid_locked_arrival_rao=moved, pay_unlocked_rao=0)
    if moved < 0:
        return SettleEffect(paid_locked_arrival_rao=0, pay_unlocked_rao=-moved)
    return SettleEffect(paid_locked_arrival_rao=0, pay_unlocked_rao=0)

"""Collateral a miner locks with its own ``add_collateral`` call is an arrival.

The chain later releases that principal through the drain, exactly as it does a
lock made by registration. Recorded only when registration locked it, the first
release exceeds everything that arrived and the wallet is withheld.
"""

import hashlib
import logging

import pytest

from noah.chain import coldkey_lineage as cl
from noah.chain.collateral import (
    MAX_WRAPPER_DEPTH,
    CollateralEventUnreadable,
    collateral_added_by_signer,
    collateral_hand_moves,
    multisig_account,
)
from noah.chain.fixture_build import _rows_for_coldkey
from noah.chain.runner import run_day
from noah.chain.ss58 import address_of, public_key_of
from noah.chain.store import Store

NETUID = 82
ANCHOR = 1767571200
FIRST, LOCK, LAST = 100, 103, 109
MINER, OTHER, HOTKEY, HOTKEY2, ARK, VALIDATOR, NEW, THIRD = (
    address_of(bytes([n]) * 32) for n in range(1, 9)
)


def locked(hotkey=HOTKEY, amount=1000, *, netuid=NETUID, extrinsic=1, total=None):
    return {
        "module_id": "SubtensorModule",
        "event_id": "CollateralLocked",
        "extrinsic_idx": extrinsic,
        "ordinal_in_block": 5,
        "attributes": {
            "netuid": netuid,
            "hotkey": hotkey,
            "locked": amount,
            "total_locked": amount if total is None else total,
        },
    }


def registered(hotkey=HOTKEY, *, netuid=NETUID, extrinsic=1):
    return {
        "module_id": "SubtensorModule",
        "event_id": "NeuronRegistered",
        "extrinsic_idx": extrinsic,
        "ordinal_in_block": 4,
        "attributes": (netuid, 1, hotkey),
    }


def paid(amounts):
    return {
        "module_id": "SubtensorModule",
        "event_id": "IncentiveAlphaEmittedToMiners",
        "ordinal_in_block": 1,
        "attributes": {"netuid": NETUID, "emissions": amounts},
    }


def call(function="add_collateral", module="SubtensorModule", **args):
    return {
        "call_module": module,
        "call_function": function,
        "call_args": [{"name": name, "value": value} for name, value in args.items()],
    }


def add_call(hotkey=HOTKEY, amount=1000, netuid=NETUID):
    return call(netuid=netuid, hotkey=hotkey, alpha=amount, limit_price=1)


INHERENT = {"call": call("set", "Timestamp", now=1)}


def signed(body, signer=MINER):
    return [INHERENT, {"address": signer, "call": body}]


def added(events, extrinsics):
    return collateral_added_by_signer(events, extrinsics, netuid=NETUID, block=LOCK)


# ---------------------------------------------------------- attribution ----


def test_the_signer_is_credited_with_what_the_call_added_not_the_running_total():
    assert added([locked(amount=300, total=900)], signed(add_call(amount=300))) == {MINER: 300}


def test_two_calls_by_one_signer_in_a_block_are_summed():
    events = [locked(amount=300), locked(HOTKEY2, 50, extrinsic=2)]
    extrinsics = signed(add_call()) + [{"address": MINER, "call": add_call(HOTKEY2)}]
    assert added(events, extrinsics) == {MINER: 350}


def test_a_signer_written_for_another_network_is_the_same_wallet():
    from noah.chain import ss58

    body = bytes([0]) + public_key_of(MINER)
    checksum = ss58.hashlib.blake2b(b"SS58PRE" + body, digest_size=64).digest()[:2]
    other_form = ss58._base58_text(body + checksum)
    assert other_form != MINER
    assert added([locked()], signed(add_call(), other_form)) == {MINER: 1000}


def test_another_subnets_lock_is_ignored():
    assert added([locked(netuid=7)], signed(add_call(netuid=7))) == {}
    # Even when the call claims ours: the event decides which map moved.
    assert added([locked(netuid=7)], signed(add_call())) == {}


@pytest.mark.parametrize("netuid", [None, True, "82", -1, 65536])
def test_an_unreadable_subnet_refuses_like_the_registration_reader(netuid):
    with pytest.raises(CollateralEventUnreadable):
        added([locked(netuid=netuid)], signed(add_call()))


@pytest.mark.parametrize(
    "event, extrinsics",
    [
        (locked(), signed(call("batch_all", "Utility", calls=[add_call()]))),
        (locked(), signed(call("proxy", "Proxy", real=OTHER, call=add_call()))),
        (locked(), signed(call("add_stake", hotkey=HOTKEY, netuid=NETUID))),
        (locked(), signed(add_call(HOTKEY2))),
        (locked(), signed(add_call(netuid=7))),
        (locked(), signed(add_call(), None)),
        (locked(), signed(add_call(), "not an address")),
        (locked(extrinsic=None), signed(add_call())),
        (locked(extrinsic=9), signed(add_call())),
        (locked(extrinsic=-1), signed(add_call())),
        (locked(amount=None), signed(add_call())),
        (locked(amount=True), signed(add_call())),
        (locked(), [INHERENT, {}]),
        (locked(), [INHERENT, {"address": MINER, "call": {
            "call_module": "SubtensorModule", "call_function": "add_collateral"}}]),
    ],
)
def test_a_lock_with_no_certain_coldkey_is_named_and_never_guessed(event, extrinsics, caplog):
    with caplog.at_level(logging.WARNING, logger="noah.chain.collateral"):
        assert added([event], extrinsics) == {}
    assert HOTKEY in caplog.text and str(LOCK) in caplog.text


def test_registrations_own_lock_is_left_to_the_registration_reader(caplog):
    events = [registered(), locked()]
    assert added(events, signed(call("register_limit", hotkey=HOTKEY, netuid=NETUID))) == {}
    assert caplog.text == ""


# -------------------------------------------------------------- wrappers ----

OK, ERR = {"Ok": []}, {"Err": {"Module": {"index": 7, "error": "0x01000000"}}}
OTHER_CALL = call("remark", "System", remark="0x00")


def happened(module, name, **attributes):
    return {"module_id": module, "event_id": name, "attributes": attributes or None}


ITEM, DONE = happened("Utility", "ItemCompleted"), happened("Utility", "BatchCompleted")
ITEM_FAILED = happened("Utility", "ItemFailed", error="Token")
DONE_WITH_ERRORS = happened("Utility", "BatchCompletedWithErrors")
SUCCESS, FAILED = happened("System", "ExtrinsicSuccess"), happened("System", "ExtrinsicFailed")


def interrupted(index):
    return happened("Utility", "BatchInterrupted", index=index, error="Token")


def proxied(result=OK):
    return happened("Proxy", "ProxyExecuted", result=result)


def executed(account, result=OK, **more):
    return happened("Multisig", "MultisigExecuted", multisig=account, result=result, **more)


def trail(*events, extrinsic=1, first=10):
    """These events, in this order, as one extrinsic left them."""
    return [
        {**event, "extrinsic_idx": extrinsic, "ordinal_in_block": first + n}
        for n, event in enumerate(events)
    ]


def batch(*calls, kind="batch"):
    return call(kind, "Utility", calls=list(calls))


def proxy(inner, real=OTHER, kind="proxy", **more):
    return call(kind, "Proxy", **more, real=real, force_proxy_type=None, call=inner)


def multisig(inner, others=(OTHER, NEW), threshold=2):
    return call("as_multi", "Multisig", threshold=threshold, other_signatories=list(others),
                maybe_timepoint=None, call=inner, max_weight={"ref_time": 1, "proof_size": 1})


def shared_account(*members, threshold=2):
    return address_of(multisig_account([public_key_of(m) for m in members], threshold))


SHARED = shared_account(MINER, OTHER, NEW)


def test_the_multisig_account_hashes_the_layout_the_runtime_hashes():
    # Prefix, SCALE length of three (0x0c), sorted keys, threshold as a little-endian u16.
    layout = b"modlpy/utilisuba\x0c" + b"\x01" * 32 + b"\x02" * 32 + b"\x07" * 32 + b"\x02\x00"
    assert SHARED == address_of(hashlib.blake2b(layout, digest_size=32).digest())


def test_a_multisig_account_does_not_depend_on_signatory_order_but_does_on_threshold():
    assert shared_account(NEW, MINER, OTHER) == SHARED
    assert shared_account(MINER, OTHER, NEW, threshold=3) != SHARED
    # 64 signatories is where the SCALE length prefix grows to two bytes.
    assert len(multisig_account([bytes([n]) * 32 for n in range(100)], 2)) == 32


def test_a_multisig_execution_without_its_account_is_not_attributed(caplog):
    event = executed(SHARED)
    del event["attributes"]["multisig"]
    moves = collateral_hand_moves(
        trail(locked(), event, SUCCESS), signed(multisig(add_call())),
        netuid=NETUID, block=LOCK,
    )
    assert moves.added == ()
    assert moves.unattributed == (HOTKEY,)
    assert "was not recorded as a locked arrival" in caplog.text


@pytest.mark.parametrize(
    "body, events, expected",
    [
        pytest.param(
            batch(add_call(), OTHER_CALL, add_call(HOTKEY2, 50)),
            [locked(), ITEM, ITEM, locked(HOTKEY2, 50), ITEM, DONE],
            {MINER: 1050}, id="batch",
        ),
        pytest.param(
            batch(add_call(amount=5), add_call(HOTKEY2), add_call(amount=7)),
            [locked(amount=5), ITEM, interrupted(1)],
            {MINER: 5}, id="batch interrupted at 1: calls 1 and 2 did not happen",
        ),
        pytest.param(
            batch(add_call(amount=5), add_call(amount=5), add_call(amount=5)),
            [locked(amount=5), ITEM, locked(amount=5), ITEM, interrupted(2)],
            {MINER: 10}, id="identical calls around an interruption",
        ),
        pytest.param(
            batch(add_call(), add_call(HOTKEY2, 50), kind="batch_all"),
            [locked(), ITEM, locked(HOTKEY2, 50), ITEM, DONE],
            {MINER: 1050}, id="batch_all",
        ),
        pytest.param(
            batch(add_call(amount=1), add_call(amount=2), kind="force_batch"),
            [locked(amount=1), ITEM, locked(amount=2), ITEM, DONE],
            {MINER: 3}, id="force_batch",
        ),
        pytest.param(
            batch(add_call(amount=1), add_call(amount=2), add_call(amount=4), kind="force_batch"),
            [locked(amount=1), ITEM, ITEM_FAILED, locked(amount=4), ITEM, DONE_WITH_ERRORS],
            {MINER: 5}, id="force_batch skips only the failed item",
        ),
        pytest.param(proxy(add_call()), [locked(), proxied()], {OTHER: 1000}, id="proxy"),
        pytest.param(
            proxy(add_call(), real={"Id": OTHER}), [locked(), proxied({"Ok": None})],
            {OTHER: 1000}, id="proxy naming real as a MultiAddress",
        ),
        pytest.param(
            proxy(add_call(), real={"Id": "0x" + public_key_of(OTHER).hex()}),
            [locked(), proxied()], {OTHER: 1000}, id="proxy naming real in hex",
        ),
        pytest.param(
            proxy(add_call(), kind="proxy_announced", delegate=NEW), [locked(), proxied()],
            {OTHER: 1000}, id="proxy_announced",
        ),
        pytest.param(
            multisig(add_call()), [locked(), executed(SHARED, approving=MINER)],
            {SHARED: 1000}, id="multisig",
        ),
        pytest.param(
            call("as_multi_threshold_1", "Multisig", other_signatories=[OTHER], call=add_call()),
            [locked(), executed(shared_account(MINER, OTHER, threshold=1))],
            {shared_account(MINER, OTHER, threshold=1): 1000}, id="multisig of threshold one",
        ),
        pytest.param(
            proxy(batch(add_call(), add_call(HOTKEY2, 50), kind="batch_all")),
            [locked(), ITEM, locked(HOTKEY2, 50), ITEM, DONE, proxied()],
            {OTHER: 1050}, id="proxy around batch_all",
        ),
        pytest.param(
            multisig(batch(add_call(), OTHER_CALL, kind="batch_all")),
            [locked(), ITEM, ITEM, DONE, executed(SHARED)],
            {SHARED: 1000}, id="multisig around batch_all",
        ),
        pytest.param(
            # The signatory is the proxied account, not the delegate that signed.
            proxy(multisig(add_call(), others=(MINER, NEW))),
            [locked(), executed(SHARED), proxied()],
            {SHARED: 1000}, id="proxy around multisig",
        ),
        pytest.param(
            batch(proxy(add_call(amount=1)), proxy(add_call(amount=2), real=NEW), add_call(amount=4)),
            [proxied(ERR), ITEM, locked(amount=2), proxied(), ITEM, locked(amount=4), ITEM, DONE],
            {NEW: 2, MINER: 4}, id="a failed proxy beside two calls that ran",
        ),
        pytest.param(
            batch(multisig(add_call(amount=1)), add_call(amount=2)),
            [happened("Multisig", "NewMultisig", multisig=SHARED), ITEM, locked(amount=2), ITEM, DONE],
            {MINER: 2}, id="a multisig still short of approvals beside a call that ran",
        ),
        pytest.param(
            batch(batch(add_call(amount=1), add_call(amount=2)), add_call(amount=4)),
            [locked(amount=1), ITEM, interrupted(1), ITEM, locked(amount=4), ITEM, DONE],
            {MINER: 5}, id="an interrupted batch inside a completed one",
        ),
        pytest.param(
            batch(add_call(netuid=7), add_call(amount=4)),
            [locked(netuid=7), ITEM, locked(amount=4), ITEM, DONE],
            {MINER: 4}, id="another subnet's lock in the same batch",
        ),
    ],
)
def test_a_wrapped_lock_belongs_to_the_account_the_call_ran_as(body, events, expected, caplog):
    assert added(trail(*events, SUCCESS), signed(body)) == expected
    assert caplog.text == ""


def nested(depth):
    """``add_collateral`` inside this many proxies, with the events of success."""
    body, events = add_call(), [locked()]
    for _ in range(depth):
        body = proxy(body)
        events.append(proxied())
    return body, events


def test_wrappers_are_followed_only_to_the_stated_depth(caplog):
    body, events = nested(MAX_WRAPPER_DEPTH)
    assert added(trail(*events, SUCCESS), signed(body)) == {OTHER: 1000}
    assert caplog.text == ""
    for depth in (MAX_WRAPPER_DEPTH + 1, 3000):
        caplog.clear()
        body, events = nested(depth)
        assert added(trail(*events, SUCCESS), signed(body)) == {}
        assert HOTKEY in caplog.text


@pytest.mark.parametrize(
    "body, events",
    [
        pytest.param(batch(add_call(), kind="batch_all"), [locked(), ITEM, DONE, FAILED],
                     id="failed extrinsic"),
        pytest.param(batch(add_call()), [locked(), ITEM, DONE], id="no outcome recorded"),
        pytest.param(batch(add_call()), [locked(), ITEM, SUCCESS], id="no batch outcome"),
        pytest.param(batch(add_call()), [locked(), DONE, SUCCESS], id="item not completed"),
        pytest.param(batch(add_call()), [locked(), locked(), ITEM, DONE, SUCCESS],
                     id="more locks than calls"),
        pytest.param(batch(add_call(), add_call()), [locked(), ITEM, ITEM, DONE, SUCCESS],
                     id="fewer locks than calls"),
        pytest.param(batch(add_call(), add_call(HOTKEY2)),
                     [locked(HOTKEY2), ITEM, locked(), ITEM, DONE, SUCCESS], id="wrong order"),
        pytest.param(batch(add_call(), add_call()), [locked(), ITEM, interrupted(5), SUCCESS],
                     id="interrupted outside the batch"),
        pytest.param(batch(add_call(), add_call()), [locked(), ITEM, interrupted(0), SUCCESS],
                     id="interrupted before the call that ran"),
        pytest.param(batch(add_call(), kind="batch_all"), [locked(), ITEM, interrupted(1), SUCCESS],
                     id="batch_all cannot be interrupted"),
        pytest.param(batch(add_call(), add_call(), kind="force_batch"),
                     [locked(), ITEM, ITEM_FAILED, DONE, SUCCESS], id="failure not in the summary"),
        pytest.param(proxy(add_call()), [locked(), proxied(ERR), SUCCESS], id="proxy failed"),
        pytest.param(proxy(add_call()), [locked(), SUCCESS], id="proxy without its event"),
        pytest.param(proxy(add_call()), [locked(), proxied("Ok?"), SUCCESS], id="unknown result"),
        pytest.param(proxy(add_call(), real={"Index": 4}), [locked(), proxied(), SUCCESS],
                     id="proxy for an account that is not named"),
        pytest.param(multisig(add_call()), [locked(), executed(SHARED, ERR), SUCCESS],
                     id="multisig failed"),
        pytest.param(multisig(add_call()),
                     [locked(), happened("Multisig", "MultisigApproval", multisig=SHARED), SUCCESS],
                     id="multisig not executed"),
        pytest.param(multisig(add_call()), [locked(), executed(OTHER), SUCCESS],
                     id="multisig of another account"),
        pytest.param(multisig({**add_call(), "call_hash": "0x01"}),
                     [locked(), executed(SHARED, call_hash="0x02"), SUCCESS],
                     id="multisig ran another call"),
        pytest.param(multisig(add_call(), others=(MINER, OTHER)), [locked(), executed(SHARED), SUCCESS],
                     id="a signatory named twice"),
        pytest.param(call("as_derivative", "Utility", index=0, call=add_call()), [locked(), SUCCESS],
                     id="unknown wrapper"),
        pytest.param(batch(add_call(), call("with_weight", "Utility", call=add_call(), weight=1)),
                     [locked(), ITEM, locked(), ITEM, DONE, SUCCESS], id="unknown wrapper in a batch"),
        pytest.param(batch(add_call(), OTHER_CALL), [locked(), ITEM, locked(), ITEM, DONE, SUCCESS],
                     id="a lock made by some other call"),
        pytest.param(call("batch", "Utility", calls=None), [locked(), DONE, SUCCESS],
                     id="malformed batch"),
        pytest.param(add_call(), [locked(), locked(), SUCCESS], id="two locks, one direct call"),
        pytest.param(add_call(), [locked(), FAILED], id="direct call that failed"),
    ],
)
def test_calls_and_events_that_do_not_agree_are_named_and_skipped(body, events, caplog):
    events = trail(*events)
    other = [{**locked(HOTKEY2, 9), "extrinsic_idx": 2}]
    extrinsics = signed(body) + [{"address": THIRD, "call": add_call(HOTKEY2)}]
    moves = collateral_hand_moves(events + other, extrinsics, netuid=NETUID, block=LOCK)
    # Nothing of that extrinsic is credited, every lock of it is reported, and
    # the next extrinsic in the block is unaffected.
    assert [(lock.coldkey, lock.rao) for lock in moves.added] == [(THIRD, 9)]
    named = [e["attributes"]["hotkey"] for e in events if e["event_id"] == "CollateralLocked"]
    assert list(moves.unattributed) == named
    assert HOTKEY in caplog.text and str(LOCK) in caplog.text


def test_a_registration_and_a_top_up_in_one_batch_are_told_apart(caplog):
    body = batch(call("register_limit", hotkey=HOTKEY, netuid=NETUID), add_call(amount=30))
    events = trail(registered(), locked(amount=700), ITEM, locked(amount=30), ITEM, DONE, SUCCESS)
    moves = collateral_hand_moves(events, signed(body), netuid=NETUID, block=LOCK)
    assert [(lock.coldkey, lock.rao) for lock in moves.added] == [(MINER, 30)]
    assert moves.unattributed == () and caplog.text == ""


REGISTER = call("register_limit", hotkey=HOTKEY, netuid=NETUID)


@pytest.mark.parametrize(
    "body, events, unattributed",
    [
        pytest.param(
            batch(REGISTER, call("as_derivative", "Utility", index=0, call=add_call(amount=30))),
            [registered(), locked(amount=700), ITEM, locked(amount=30), ITEM, DONE],
            (HOTKEY,), id="one registration, one lock in an unknown wrapper",
        ),
        pytest.param(
            REGISTER, [registered(), locked(amount=700), locked(amount=30)],
            (HOTKEY,), id="two locks from the registration call itself",
        ),
        pytest.param(
            batch(REGISTER, REGISTER),
            [registered(), locked(amount=700), ITEM, registered(), locked(amount=30), ITEM, DONE],
            (), id="two registrations, two locks",
        ),
    ],
)
def test_a_registration_accounts_for_one_lock_and_no_more(body, events, unattributed, caplog):
    moves = collateral_hand_moves(trail(*events, SUCCESS), signed(body), netuid=NETUID, block=LOCK)
    assert (moves.added, moves.unattributed) == ((), unattributed)
    assert caplog.text.count(f"collateral locked on hotkey {HOTKEY} in block {LOCK}") == len(
        unattributed
    )


def test_a_floor_change_is_never_attributed():
    floor = {**locked(), "event_id": "MinCollateralSet"}
    moves = collateral_hand_moves([floor], signed(add_call()), netuid=NETUID, block=LOCK)
    assert (moves.added, moves.unattributed) == ((), (HOTKEY,))


# ------------------------------------------------------- through run_day ----


class Chain:
    """One wallet's lock history, answered as storage would answer it."""

    def __init__(self, events, extrinsics, locks=(), owner=MINER, seats=()):
        self._events, self._extrinsics = events, extrinsics
        self.locks, self.owner, self.seats = dict(locks), owner, dict(seats)
        self.hashes = {}
        self.asked = []

    def head_block(self):
        return 10_000

    def block_hash(self, block):
        answers = self.hashes.get(block)
        return answers.pop(0) if answers else f"0x{block:x}"

    def block_timestamp(self, block):
        return ANCHOR + (block - FIRST) * 12

    def events(self, block):
        return self._events.get(block, [])

    def extrinsics(self, block):
        self.asked.append(("extrinsics", block))
        return self._extrinsics.get(block, [INHERENT])

    def hotkey_owners(self, hotkeys, block):
        owner = self.owner if isinstance(self.owner, dict) else dict.fromkeys(hotkeys, self.owner)
        return {hotkey: owner[hotkey] for hotkey in hotkeys}

    def collateral_arity(self, block):
        return {"ColdkeyMinerCollateral": 2, "MinerCollateral": 3, "ColdkeyCollateralHotkeys": 2}

    def coldkey_collateral(self, coldkey, block):
        self.asked.append(("collateral", block))
        return sum(rao for (who, since), rao in self.locks.items() if who == coldkey and since <= block)

    def collateral_hotkeys(self, coldkey, block):
        return (HOTKEY,) if self.coldkey_collateral(coldkey, block) else ()

    def miner_collateral(self, hotkey, coldkey, block):
        return {"locked": self.coldkey_collateral(coldkey, block)}

    def seat_hotkeys(self, block):
        return dict(self.seats)

    def subnetwork_n(self, block):
        return len(self.seats)

    def mechanism_count(self, block):
        return 1

    def registration_blocks(self, block):
        return dict.fromkeys(self.seats, 1)

    def subnet_owner(self, block):
        return ARK, VALIDATOR


def scan(store, chain, **changes):
    settings = dict(
        day=0, from_block=FIRST, to_block=LAST, ark_coldkey=ARK,
        designated_validator_hotkey=VALIDATOR, sources={"archive": "wss://archive.example"},
        netuid=NETUID, holding_stride=None, read_collateral=True, attribute_deposits=True,
    )
    return run_day(store, chain, **{**settings, **changes})


def rows(store):
    return store._conn.execute(
        "SELECT coldkey, block, locked_arrival_rao, unlocked_rao FROM locked_pay ORDER BY coldkey, block"
    ).fetchall()


@pytest.fixture
def store(tmp_path):
    store = Store.create(tmp_path / "noah.db", day_anchor_ts=ANCHOR)
    yield store
    store.close()


def test_a_lock_outside_registration_is_an_arrival_and_not_pay(store):
    chain = Chain({LOCK: [locked()]}, {LOCK: signed(add_call())}, {(MINER, LOCK): 1000})
    scan(store, chain)
    assert rows(store) == [(MINER, LOCK, 1000, 0)]
    # Principal only: nobody earned anything and nobody contributed anything.
    assert store.attributed_pay(MINER, 0) == 0
    assert store.wallets_seen() == []
    assert store.first_activity_day(MINER) is None


def test_the_signer_is_recorded_even_when_somebody_else_owns_the_hotkey(store):
    scan(store, Chain({LOCK: [locked()]}, {LOCK: signed(add_call())}, owner=OTHER))
    assert rows(store) == [(MINER, LOCK, 1000, 0)]


def test_another_subnets_lock_records_nothing(store):
    scan(store, Chain({LOCK: [locked(netuid=7)]}, {LOCK: signed(add_call(netuid=7))}))
    assert rows(store) == []


def test_a_lock_made_by_registration_is_recorded_once(store):
    events = {LOCK: [registered(), locked()]}
    body = signed(call("register_limit", netuid=NETUID, hotkey=HOTKEY))
    scan(store, Chain(events, {LOCK: body}, {(MINER, LOCK): 1000}))
    assert rows(store) == [(MINER, LOCK, 1000, 0)]


def test_add_collateral_beside_registration_in_one_block_is_not_counted_twice(store):
    # The registration row is the wallet's whole aggregate change in the block.
    events = {LOCK: [locked(amount=300), registered(extrinsic=2), locked(amount=700, extrinsic=2)]}
    extrinsics = signed(add_call(amount=300)) + [{"address": MINER, "call": call("register_limit")}]
    scan(store, Chain(events, {LOCK: extrinsics}, {(MINER, LOCK): 1000}))
    assert rows(store) == [(MINER, LOCK, 1000, 0)]


def test_a_different_signer_beside_a_registration_keeps_its_own_principal(store):
    events = {LOCK: [locked(amount=300), registered(extrinsic=2), locked(amount=700, extrinsic=2)]}
    extrinsics = signed(add_call(amount=300), OTHER) + [
        {"address": MINER, "call": call("register_limit")}
    ]
    locks = {(MINER, LOCK): 700, (OTHER, LOCK): 300}
    scan(store, Chain(events, {LOCK: extrinsics}, locks))
    assert sorted(rows(store)) == sorted([(MINER, LOCK, 700, 0), (OTHER, LOCK, 300, 0)])


def test_registration_and_add_collateral_in_neighbouring_blocks_are_two_arrivals(store):
    events = {LOCK: [locked()], LOCK + 1: [registered(), locked(amount=50)]}
    extrinsics = {LOCK: signed(add_call()), LOCK + 1: signed(call("register_limit"))}
    scan(store, Chain(events, extrinsics, {(MINER, LOCK): 1000, (MINER, LOCK + 1): 50}))
    assert rows(store) == [(MINER, LOCK, 1000, 0), (MINER, LOCK + 1, 50, 0)]


# -------------------------------------------------- in an epoch's own block ----

SEATS, OWNERS = {0: HOTKEY, 1: HOTKEY2}, {HOTKEY: MINER, HOTKEY2: OTHER}


def held_out(store):
    return {c for c in (MINER, OTHER, NEW, THIRD) if store.locked_pay_unreadable(c, 0)}


def epoch(events, extrinsics, locks, owner=OWNERS):
    return Chain({LOCK: [paid([10, 10]), *events]}, {LOCK: extrinsics}, locks, owner, SEATS)


@pytest.mark.parametrize(
    "body, events, payer",
    [
        (add_call(), [locked()], THIRD),
        (proxy(add_call(), real=THIRD), [locked(), proxied()], THIRD),
        (multisig(batch(add_call())), [locked(), ITEM, DONE, executed(SHARED)], SHARED),
    ],
)
def test_a_placed_lock_holds_out_nobody_the_epoch_paid(store, body, events, payer):
    signer = THIRD if payer == THIRD else MINER
    locks = {(payer, LOCK): 1000, (MINER, 1): 500, (MINER, LOCK): -10}
    scan(store, epoch(trail(*events, SUCCESS), signed(body, signer), locks))
    assert held_out(store) == set()
    assert dict((c, (a, u)) for c, _b, a, u in rows(store)) == {
        payer: (1000, 0), MINER: (0, 10), OTHER: (0, 0)
    }


@pytest.mark.parametrize(
    "epoch_effect, arrived, unlocked",
    [(0, 1000, 0), (25, 1025, 0), (-10, 990, 0), (-1400, 0, 400)],
)
@pytest.mark.parametrize("wrapped", [False, True])
def test_a_wallet_paid_and_topped_up_in_one_block_keeps_both(
    store, caplog, epoch_effect, arrived, unlocked, wrapped
):
    """One row per block holds the net: arrivals less unlocks still equals the lock."""
    body, events = (proxy(add_call(), real=MINER), [locked(), proxied()]) if wrapped else (
        add_call(), [locked()])
    locks = {(MINER, 1): 5000, (MINER, LOCK): 1000 + epoch_effect}
    with caplog.at_level(logging.INFO, logger="noah.chain.runner"):
        scan(store, epoch(trail(*events, SUCCESS), signed(body, OTHER if wrapped else MINER), locks))
    assert held_out(store) == set()
    assert rows(store) == sorted([(MINER, LOCK, arrived, unlocked), (OTHER, LOCK, 0, 0)])
    assert arrived - unlocked == 1000 + epoch_effect
    # Where the row cannot show both parts, the log does.
    assert (f"added 1000 rao of collateral by hand and the epoch released {-epoch_effect}"
            in caplog.text) == (epoch_effect < 0)


@pytest.mark.parametrize(
    "events, extrinsics",
    [
        ([{**locked(), "event_id": "MinCollateralSet"}], signed(OTHER_CALL)),
        (trail(locked(), SUCCESS), signed(call("as_derivative", "Utility", index=0, call=add_call()))),
        (trail(locked(), proxied(ERR), SUCCESS), signed(proxy(add_call()))),
        ([locked(extrinsic=None)], signed(add_call())),
        # One lock is placed and one is not: the one that is not decides.
        ([locked(), {**locked(extrinsic=2), "event_id": "MinCollateralSet"}], signed(add_call())),
    ],
)
def test_a_movement_nobody_can_place_still_holds_out_every_paid_wallet(store, events, extrinsics):
    scan(store, epoch(events, extrinsics, {}))
    assert held_out(store) == {MINER, OTHER}
    reason = store.locked_pay_unreadable(MINER, 0)
    assert "by hand" in reason and HOTKEY in reason and str(LOCK) in reason
    assert rows(store) == []


def test_a_placed_lock_beside_an_unplaced_one_is_still_an_arrival(store):
    floor = {**locked(HOTKEY2, extrinsic=2), "event_id": "MinCollateralSet"}
    scan(store, epoch([locked(), floor], signed(add_call(), THIRD), {}))
    assert held_out(store) == {MINER, OTHER}
    assert rows(store) == [(THIRD, LOCK, 1000, 0)]


def test_an_epoch_read_without_extrinsics_cannot_place_a_lock(store):
    scan(store, epoch([locked()], signed(add_call()), {}), attribute_deposits=False)
    assert held_out(store) == {MINER, OTHER} and rows(store) == []


def test_a_registration_in_an_epoch_block_holds_out_nobody(store):
    events = trail(registered(THIRD), locked(THIRD, 700), SUCCESS)
    owners = {**OWNERS, THIRD: NEW}
    locks = {(NEW, LOCK): 700, (MINER, 1): 500, (MINER, LOCK): -10}
    scan(store, epoch(events, signed(call("register_limit"), NEW), locks, owners))
    assert held_out(store) == set()
    assert dict((c, (a, u)) for c, _b, a, u in rows(store)) == {
        NEW: (700, 0), MINER: (0, 10), OTHER: (0, 0)
    }


def test_registering_does_not_undo_a_hold_out(store):
    events = [*trail(registered(THIRD), locked(THIRD, 700), SUCCESS),
              {**locked(HOTKEY2, extrinsic=2), "event_id": "MinCollateralSet"}]
    scan(store, epoch(events, signed(call("register_limit")), {(MINER, LOCK): 700},
                      {**OWNERS, THIRD: MINER}))
    assert held_out(store) == {MINER, OTHER} and rows(store) == []


# ------------------------------------------- beside a coldkey swap ----


def swap(old, new, *, ordinal, extrinsic=2):
    return {
        "module_id": "SubtensorModule", "event_id": "ColdkeySwapped", "extrinsic_idx": extrinsic,
        "ordinal_in_block": ordinal, "attributes": {"old_coldkey": old, "new_coldkey": new},
    }


BEFORE_SWAP, AFTER_SWAP = 9, 1  # swap ordinals either side of `locked`'s 5


class SwappedChain(Chain):
    """MINER swapped to NEW in block LOCK, and storage says so."""

    def coldkey_lineage(self, coldkeys, block):
        after = {MINER: (None, NEW), NEW: (MINER, None)} if block >= LOCK else {}
        return {c: after.get(c, (None, None)) for c in coldkeys}


def folded(store, chain):
    lineage = cl.resolve(chain, store, seat_coldkeys=[NEW], eval_day=0, to_block=LAST, from_day=0)
    assert [(m.coldkey, m.from_block) for m in lineage.chains[NEW]] == [(MINER, 0), (NEW, LOCK)]
    return cl.LineageStore(store, lineage)


@pytest.mark.parametrize(
    "signer, ordinal, holder, carried",
    [
        (MINER, BEFORE_SWAP, NEW, 1000),  # the swap took the new collateral along
        (NEW, AFTER_SWAP, NEW, 1000),
        (NEW, BEFORE_SWAP, NEW, 1000),
        (MINER, AFTER_SWAP, MINER, 0),  # the old coldkey acting for itself again
        (THIRD, BEFORE_SWAP, THIRD, 0),
    ],
)
def test_a_lock_beside_a_swap_is_recorded_where_the_collateral_ended(
    store, signer, ordinal, holder, carried
):
    events = sorted([locked(), swap(MINER, NEW, ordinal=ordinal)], key=lambda e: e["ordinal_in_block"])
    chain = SwappedChain({LOCK: events}, {LOCK: signed(add_call(), signer)})
    scan(store, chain, coldkey_lineage_from_day=0)
    assert rows(store) == [(holder, LOCK, 1000, 0)]
    # The lineage counts the old coldkey only up to the block before the swap,
    # so a row left on it would reach neither history.
    view = folded(store, chain)
    assert view._conn.execute(
        "SELECT COALESCE(SUM(locked_arrival_rao), 0) FROM locked_pay WHERE coldkey = ?", (NEW,)
    ).fetchone()[0] == carried
    view.close()


def test_collateral_is_followed_through_every_later_swap_of_the_block(store):
    events = [swap(MINER, THIRD, ordinal=1), locked(), swap(MINER, OTHER, ordinal=6),
              swap(OTHER, NEW, ordinal=7)]
    scan(store, Chain({LOCK: events}, {LOCK: signed(add_call())}), coldkey_lineage_from_day=0)
    assert rows(store) == [(NEW, LOCK, 1000, 0)]


@pytest.mark.parametrize(
    "signer, ordinal, own_row",
    [(MINER, BEFORE_SWAP, None), (NEW, AFTER_SWAP, None), (MINER, AFTER_SWAP, (MINER, LOCK, 1000, 0))],
)
def test_an_epoch_beside_a_lock_and_a_swap_records_the_paid_wallets_own_change(
    store, signer, ordinal, own_row
):
    events = sorted([locked(), swap(MINER, NEW, ordinal=ordinal)], key=lambda e: e["ordinal_in_block"])
    kept = 1000 if own_row else 0
    # MINER held 5000. The epoch released 10, 1000 was added, and the swap moved the lock.
    locks = {(MINER, 1): 5000, (MINER, LOCK): kept - 5000, (NEW, LOCK): 5990 - kept}
    chain = SwappedChain({LOCK: [paid([10, 10]), *events]}, {LOCK: signed(add_call(), signer)},
                         locks, {HOTKEY: NEW, HOTKEY2: OTHER}, SEATS)
    scan(store, chain, coldkey_lineage_from_day=0)
    assert held_out(store) == set()
    paid_row = (NEW, LOCK, 5990 - kept, 0)
    assert rows(store) == sorted(filter(None, [paid_row, own_row, (OTHER, LOCK, 0, 0)]))


class MergedChain(Chain):
    """Storage names none of these swaps as a lineage step."""

    def coldkey_lineage(self, coldkeys, block):
        return {c: (None, None) for c in coldkeys}


@pytest.mark.parametrize(
    "swaps, repeats",
    [
        pytest.param([swap(THIRD, MINER, ordinal=9)], (), id="merge into a used coldkey"),
        pytest.param([swap(THIRD, NEW, ordinal=8), swap(THIRD, MINER, ordinal=9)], (THIRD,),
                     id="repeat swap"),
    ],
)
def test_collateral_an_unconfirmed_swap_brought_can_be_released_later(store, swaps, repeats):
    """The lineage carries nothing for these swaps, so the epoch's row must hold it."""
    start, release = FIRST + 1, LOCK + 4
    # MINER locks 500. At LOCK a stranger's 300 arrives and the epoch releases
    # 10. A later epoch releases 600, more than MINER itself ever locked.
    locks = {(THIRD, 1): 300, (THIRD, LOCK): -300,
             (MINER, start): 500, (MINER, LOCK): 290, (MINER, release): -600}
    pay = paid([10, 10])
    chain = MergedChain(
        {start: [locked(amount=500)], LOCK: [pay, *swaps], release: [pay]},
        {start: signed(add_call(amount=500)), LOCK: signed(OTHER_CALL)}, locks, OWNERS, SEATS,
    )
    scan(store, chain, coldkey_lineage_from_day=0)
    lineage = cl.resolve(
        chain, store, seat_coldkeys=[MINER, OTHER], eval_day=0, to_block=LAST, from_day=0
    )
    assert not lineage.chains and len(lineage.unconfirmed) == len(swaps)
    assert lineage.repeats == repeats

    mine = [row for row in rows(store) if row[0] == MINER]
    assert mine == [(MINER, start, 500, 0), (MINER, LOCK, 290, 0), (MINER, release, 0, 600)]
    held = 0
    for _coldkey, _block, arrived, unlocked in mine:
        held += arrived - unlocked
        assert held >= 0
    assert held == chain.coldkey_collateral(MINER, LAST) == 190
    assert held_out(store) == set()
    # The fixture's own cumulative rule, which refuses the whole build when it fails.
    store.record_emission_start(block=FIRST, block_timestamp=ANCHOR, block_hash="0xs")
    (row,) = _rows_for_coldkey(
        store, MINER, 0, 0, {MINER: {HOTKEY: 0}}, None, {}, {}, lineage_only=True
    )
    assert row["days"]["0"]["paidLockedArrivalRao"] == "790"


def test_a_stranger_swapping_in_and_registering_cannot_hold_out_a_paid_wallet(store):
    # A swap into a coldkey needs no consent from its owner.
    hotkey = address_of(bytes([9]) * 32)
    events = [swap(THIRD, MINER, ordinal=3),
              *trail(registered(hotkey), locked(hotkey, 700), SUCCESS)]
    locks = {(THIRD, 1): 300, (THIRD, LOCK): 400, (MINER, 1): 500, (MINER, LOCK): 290}
    scan(store, epoch(events, signed(call("register_limit"), THIRD), locks,
                      {**OWNERS, hotkey: THIRD}), coldkey_lineage_from_day=0)
    assert held_out(store) == set()
    assert rows(store) == sorted(
        [(MINER, LOCK, 290, 0), (OTHER, LOCK, 0, 0), (THIRD, LOCK, 400, 0)]
    )


def test_two_paid_wallets_linked_by_a_swap_each_record_their_own_change(store):
    locks = {(MINER, 1): 500, (MINER, LOCK): -500, (OTHER, 1): 50, (OTHER, LOCK): 490}
    scan(store, epoch([swap(MINER, OTHER, ordinal=9)], signed(OTHER_CALL), locks),
         coldkey_lineage_from_day=0)
    assert held_out(store) == set()
    assert rows(store) == sorted([(MINER, LOCK, 0, 500), (OTHER, LOCK, 490, 0)])


def test_without_lineage_the_new_coldkey_keeps_the_whole_lock_it_received(store):
    # Nothing would carry the old coldkey's arrivals across, so the block's own
    # change is the only record of what the new coldkey can later release.
    locks = {(MINER, 1): 5000, (MINER, LOCK): -5000, (NEW, LOCK): 4990}
    scan(store, epoch([swap(MINER, NEW, ordinal=9)], signed(OTHER_CALL), locks,
                      {HOTKEY: NEW, HOTKEY2: OTHER}))
    assert rows(store) == sorted([(NEW, LOCK, 4990, 0), (OTHER, LOCK, 0, 0)])


def test_reading_the_day_again_changes_nothing(store):
    chain = Chain({LOCK: [locked()]}, {LOCK: signed(add_call())})
    scan(store, chain)
    before = list(store._conn.iterdump())
    scan(store, chain, may_resume=False)
    assert list(store._conn.iterdump()) == before


@pytest.mark.parametrize("off", ["read_collateral", "attribute_deposits"])
def test_a_run_not_reading_collateral_or_extrinsics_behaves_as_before(store, off):
    chain = Chain({LOCK: [locked()]}, {LOCK: signed(add_call())})
    scan(store, chain, **{off: False})
    assert rows(store) == []
    assert store.day_was_scanned(0)
    if off == "attribute_deposits":
        assert chain.asked == []


def test_a_block_that_changes_under_the_read_records_nothing(store):
    from noah.chain.runner import EpochBlockReorged

    chain = Chain({LOCK: [locked()]}, {LOCK: signed(add_call())})
    chain.hashes[LOCK] = ["0xstale"]
    with pytest.raises(EpochBlockReorged):
        scan(store, chain)
    assert rows(store) == []
    assert not store.day_was_scanned(0)

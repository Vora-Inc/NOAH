"""Coldkey-swap lineage: collection, agreement rules, the folded store view.

A Bittensor coldkey swap keeps the UID and hotkey and changes the owner. These
tests pin how a swap is learned from agreeing chain facts, where history is
cut, and that the folded store reproduces an unswapped miner's fixture exactly
except for the current-owner field.
"""

import json
import sqlite3

import pytest

from noah.chain import coldkey_lineage as cl
from noah.chain.agreeing import AgreeingChain
from noah.chain.fixture_build import build_fixture
from noah.chain.holdings import Share
from noah.chain.runner import run_day
from noah.chain.sources import SourceDisagreement
from noah.chain.ss58 import address_of
from noah.chain.store import NOT_READ, Store
from noah.chain.tests._agreeing_helpers import (
    ARK,
    NETUID,
    VALIDATOR_HOTKEY,
    FullSource,
    a_gated_chain,
)

ANCHOR = 1767571200
DAY = 86_400
OLD = address_of(bytes([1]) * 32)
MID = address_of(bytes([2]) * 32)
NEW = address_of(bytes([3]) * 32)
OTHER = address_of(bytes([4]) * 32)
STRANGER = address_of(bytes([5]) * 32)
HOTKEY = address_of(bytes([9]) * 32)
HOTKEY2 = address_of(bytes([10]) * 32)
DIALS = {
    "targetFp": "500000000",
    "harshness": 1,
    "capFp": "1000000000",
    "halfLifeDays": "182",
    "streakCeilingFp": "2000000000",
    "streakRampDays": "365",
    "ongoingHoldRao": "400000000000",
}


def swap_event(old, new, ordinal=3, named=True):
    return {
        "ordinal_in_block": ordinal,
        "extrinsic_idx": 2,
        "module_id": "SubtensorModule",
        "event_id": "ColdkeySwapped",
        "attributes": {"old_coldkey": old, "new_coldkey": new} if named else [old, new],
    }


# ------------------------------------------------------------ decoding ----


def test_decoder_reads_named_and_positional_swaps_and_ignores_other_events():
    events = [
        {"module_id": "Balances", "event_id": "Transfer", "attributes": {}},
        swap_event(OLD, NEW, ordinal=4),
        swap_event(MID, OTHER, ordinal=7, named=False),
    ]
    swaps = cl.coldkey_swaps_in_block(events, block=50, block_hash="0xab")
    assert [(s.block, s.event_ordinal, s.old_coldkey, s.new_coldkey) for s in swaps] == [
        (50, 4, OLD, NEW),
        (50, 7, MID, OTHER),
    ]


@pytest.mark.parametrize(
    "attributes",
    [{"old_coldkey": OLD}, [OLD], {"old_coldkey": OLD, "new_coldkey": "nope"}, "x"],
)
def test_decoder_refuses_an_undeclared_shape(attributes):
    event = dict(swap_event(OLD, NEW), attributes=attributes)
    with pytest.raises(cl.NotAColdkeySwapEvent):
        cl.coldkey_swaps_in_block([event], block=50, block_hash="0xab")


def test_decoder_normalises_a_hex_account_to_the_seat_address_form():
    event = swap_event("0x" + "01" * 32, "0x" + "03" * 32)
    (swap,) = cl.coldkey_swaps_in_block([event], block=5, block_hash="0x1")
    assert (swap.old_coldkey, swap.new_coldkey) == (OLD, NEW)


def mainnet_shaped_swap_record(old, new, ordinal):
    """The record envelope async_substrate_interface returns for a Mainnet
    SubtensorModule event (copied from the committed Mainnet capture in
    fixtures/multisig_transfer_arrivals_mainnet.json, a StakeRemoved record),
    carrying ColdkeySwapped's declared named fields: a named struct decodes as
    a dict of SS58 strings, both at the top level and under ``event``. The
    event index is the pallet byte (7) and the ColdkeySwapped variant (72)."""
    attributes = {"old_coldkey": old, "new_coldkey": new}
    return {
        "attributes": attributes,
        "event": {
            "attributes": dict(attributes),
            "event_id": "ColdkeySwapped",
            "event_index": "0748",
            "module_id": "SubtensorModule",
        },
        "event_id": "ColdkeySwapped",
        "event_index": 7,
        "extrinsic_idx": 9,
        "module_id": "SubtensorModule",
        "ordinal_in_block": ordinal,
        "phase": "ApplyExtrinsic",
        "topics": [],
    }


def test_decoder_reads_the_mainnet_named_struct_record_shape():
    from noah.chain.live import _event_dict

    record = mainnet_shaped_swap_record(OLD, NEW, 165)
    # The live reader's own record guard accepts it unchanged.
    assert _event_dict({k: v for k, v in record.items() if k != "ordinal_in_block"}) == {
        k: v for k, v in record.items() if k != "ordinal_in_block"
    }
    (swap,) = cl.coldkey_swaps_in_block([record], block=7_000_001, block_hash="0x" + "ab" * 32)
    assert swap == cl.ColdkeySwap(7_000_001, 165, OLD, NEW, "0x" + "ab" * 32)


# --------------------------------------------------------------- store ----


def a_store(tmp_path, name="noah.db"):
    store = Store.create(tmp_path / name, day_anchor_ts=ANCHOR)
    store.record_emission_start(block=100, block_timestamp=ANCHOR, block_hash="0xstart")
    return store


def test_swaps_are_recorded_once_and_a_changed_answer_refuses(tmp_path):
    store = a_store(tmp_path)
    swap = cl.ColdkeySwap(500, 3, OLD, NEW, "0xh")
    cl.record_swaps(store, [swap], day=2)
    cl.record_swaps(store, [swap], day=2)
    assert cl.stored_swaps(store, through_block=500) == [(500, 3, 2, OLD, NEW)]
    assert cl.stored_swaps(store, through_block=499) == []
    with pytest.raises(cl.ColdkeySwapChanged):
        cl.record_swaps(store, [cl.ColdkeySwap(500, 3, OLD, OTHER, "0xh")], day=2)


def test_a_store_with_the_optional_swap_tables_reopens_and_a_wrong_shape_refuses(tmp_path):
    store = a_store(tmp_path)
    cl.record_swaps(store, [cl.ColdkeySwap(500, 3, OLD, NEW, "0xh")], day=2)
    store.close()
    Store.open(tmp_path / "noah.db", day_anchor_ts=ANCHOR).close()
    Store.open(tmp_path / "noah.db", day_anchor_ts=ANCHOR, read_only=True).close()
    conn = sqlite3.connect(tmp_path / "noah.db")
    conn.execute("DROP TABLE coldkey_swap_scan")
    conn.execute("CREATE TABLE coldkey_swap_scan (day INTEGER)")
    conn.commit()
    conn.close()
    from noah.chain.store import SchemaTooOld

    with pytest.raises(SchemaTooOld):
        Store.open(tmp_path / "noah.db", day_anchor_ts=ANCHOR)


def test_a_store_without_swap_tables_reads_as_no_swaps(tmp_path):
    store = a_store(tmp_path)
    assert cl.stored_swaps(store, through_block=10**9) == []
    assert not cl.swap_scan_complete(store, 0)
    names = {r[0] for r in store._conn.execute("SELECT name FROM sqlite_master")}
    assert not names & set(cl.TABLES)


def test_scan_coverage_grows_only_contiguously_from_the_first_block(tmp_path):
    store = a_store(tmp_path)
    store.mark_day_scanned(1, from_block=100, to_block=199)
    cl.record_scan(store, day=1, day_from_block=100, started_at=150, through_block=199)
    assert not cl.swap_scan_complete(store, 1)  # a gap from 100 to 149
    cl.record_scan(store, day=1, day_from_block=100, started_at=100, through_block=150)
    assert not cl.swap_scan_complete(store, 1)
    cl.record_scan(store, day=1, day_from_block=100, started_at=151, through_block=199)
    assert cl.swap_scan_complete(store, 1)


# ------------------------------------------------------ run_day records ----


def run_one_day(store, reader, *, from_block=898, to_block=902, lineage_from_day=0):
    run_day(
        store,
        reader,
        day=0,
        from_block=from_block,
        to_block=to_block,
        ark_coldkey=ARK,
        designated_validator_hotkey=VALIDATOR_HOTKEY,
        sources={"archive": "wss://archive.example", "latent": "wss://latent.example"},
        netuid=NETUID,
        holding_stride=None,
        read_collateral=True,
        coldkey_lineage_from_day=lineage_from_day,
    )


def test_with_lineage_unset_collection_writes_no_lineage_tables(tmp_path):
    from noah.chain.tests._agreeing_helpers import ANCHOR as GATED_ANCHOR

    store = Store.create(tmp_path / "gated.db", day_anchor_ts=GATED_ANCHOR)
    run_one_day(store, a_gated_chain(events={900: [swap_event(OLD, NEW)]}, head=1000),
                lineage_from_day=None)
    assert store.day_was_scanned(0)
    names = {r[0] for r in store._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not names & set(cl.TABLES)
    store.close()
    # The schema a store without lineage support expects: no extra tables.
    Store.open(tmp_path / "gated.db", day_anchor_ts=GATED_ANCHOR).close()


def test_activation_on_a_day_collected_without_swaps_refuses(tmp_path):
    from noah.chain.tests._agreeing_helpers import ANCHOR as GATED_ANCHOR

    store = Store.create(tmp_path / "gated.db", day_anchor_ts=GATED_ANCHOR)
    run_one_day(store, a_gated_chain(head=1000), lineage_from_day=None)
    with pytest.raises(cl.ColdkeyLineageActivationUncovered, match="NOAH_COLDKEY_LINEAGE_FROM_DAY is 0"):
        cl.require_activation_coverage(store, 0)
    with pytest.raises(cl.ColdkeyLineageActivationUncovered):
        run_one_day(store, a_gated_chain(head=1000), lineage_from_day=0)
    # A day not collected yet is a valid activation day.
    cl.require_activation_coverage(store, 1)
    # A day collected with lineage configured is covered.
    covered = Store.create(tmp_path / "covered.db", day_anchor_ts=GATED_ANCHOR)
    run_one_day(covered, a_gated_chain(head=1000), lineage_from_day=0)
    cl.require_activation_coverage(covered, 0)


def test_activation_on_a_partly_collected_day_without_swaps_refuses(tmp_path):
    store = a_store(tmp_path)
    store._conn.execute(
        "CREATE TABLE IF NOT EXISTS epoch_collection (day INTEGER PRIMARY KEY, body TEXT NOT NULL)"
    )
    store._conn.execute(
        "INSERT INTO epoch_collection VALUES (4, ?)", (json.dumps({"first": 1400, "last": 1420}),)
    )
    store._conn.commit()
    with pytest.raises(cl.ColdkeyLineageActivationUncovered):
        cl.require_activation_coverage(store, 4)
    cl.record_scan(store, day=4, day_from_block=1400, started_at=1400, through_block=1420)
    cl.require_activation_coverage(store, 4)


def test_run_day_records_swaps_from_the_agreed_event_lists(tmp_path):
    from noah.chain.tests._agreeing_helpers import ANCHOR as GATED_ANCHOR

    store = Store.create(tmp_path / "gated.db", day_anchor_ts=GATED_ANCHOR)
    reader = a_gated_chain(events={900: [swap_event(OLD, NEW)]}, head=1000)
    run_one_day(store, reader)
    assert cl.stored_swaps(store, through_block=902) == [(900, 3, 0, OLD, NEW)]
    assert cl.swap_scan_complete(store, 0)


def test_run_day_with_no_swap_records_coverage_only(tmp_path):
    from noah.chain.tests._agreeing_helpers import ANCHOR as GATED_ANCHOR

    store = Store.create(tmp_path / "gated.db", day_anchor_ts=GATED_ANCHOR)
    run_one_day(store, a_gated_chain(head=1000))
    assert cl.stored_swaps(store, through_block=902) == []
    assert cl.swap_scan_complete(store, 0)


def test_an_unreadable_swap_event_does_not_stop_collection_but_leaves_no_coverage(tmp_path):
    from noah.chain.tests._agreeing_helpers import ANCHOR as GATED_ANCHOR

    store = Store.create(tmp_path / "gated.db", day_anchor_ts=GATED_ANCHOR)
    bad = dict(swap_event(OLD, NEW), attributes=[OLD])
    run_one_day(store, a_gated_chain(events={900: [bad]}, head=1000))
    assert store.day_was_scanned(0)
    assert not cl.swap_scan_complete(store, 0)


def test_sources_that_disagree_about_a_swap_event_refuse_the_day(tmp_path):
    from noah.chain.runner import RunRefused
    from noah.chain.tests._agreeing_helpers import ANCHOR as GATED_ANCHOR

    store = Store.create(tmp_path / "gated.db", day_anchor_ts=GATED_ANCHOR)
    reader = AgreeingChain(
        sources={
            "archive": FullSource(events={900: [swap_event(OLD, NEW)]}, head=1000),
            "latent": FullSource(events={900: [swap_event(OLD, OTHER)]}, head=1000),
        },
        endpoints={"archive": "wss://archive.example", "latent": "wss://latent.example"},
    )
    with pytest.raises((SourceDisagreement, RunRefused)):
        run_one_day(store, reader)
    assert cl.stored_swaps(store, through_block=902) == []


# ----------------------------------------------------------- resolution ----


class LineageChain:
    """Answers ``coldkey_lineage`` like AgreeingChain, from one storage map.

    ``resolve`` reads the scored block first. ``storage`` answers that block;
    ``before`` (empty unless given) answers any earlier block, which is how
    lineage storage looks before the recorded swaps wrote it."""

    def __init__(self, storage, before=None):
        self.storage = storage
        self.before = before or {}
        self.asked = []

    def coldkey_lineage(self, coldkeys, block):
        self.asked.append((tuple(coldkeys), block))
        source = self.storage if block >= self.asked[0][1] else self.before
        return {c: source.get(c, (None, None)) for c in coldkeys}


def scanned_store(tmp_path, days, swaps=(), covered=True):
    store = a_store(tmp_path)
    for day in days:
        first, last = 1000 + day * 100, 1000 + day * 100 + 99
        store.mark_day_scanned(day, from_block=first, to_block=last)
        if covered:
            cl.record_scan(store, day=day, day_from_block=first, started_at=first, through_block=last)
    for block, old, new in swaps:
        cl.record_swaps(store, [cl.ColdkeySwap(block, 1, old, new, "0xh")], day=(block - 1000) // 100)
    return store


STORAGE = {OLD: (None, NEW), NEW: (OLD, None)}


def resolve(store, storage=STORAGE, seats=(NEW,), day=5, from_day=3):
    return cl.resolve(
        LineageChain(storage), store, seat_coldkeys=seats, eval_day=day,
        to_block=1000 + day * 100 + 99, from_day=from_day,
    )


def test_lineage_is_inactive_without_an_activation_day_or_before_it(tmp_path):
    store = scanned_store(tmp_path, range(0, 6), swaps=[(1450, OLD, NEW)])
    chain = LineageChain(STORAGE)
    assert cl.resolve(chain, store, seat_coldkeys=[NEW], eval_day=5, to_block=1599, from_day=None) is None
    assert cl.resolve(chain, store, seat_coldkeys=[NEW], eval_day=2, to_block=1299, from_day=3) is None
    assert chain.asked == []


def test_storage_and_event_agree_so_the_step_is_accepted_at_the_swap_block(tmp_path):
    store = scanned_store(tmp_path, range(0, 6), swaps=[(1450, OLD, NEW)])
    lineage = resolve(store)
    assert lineage.chains == {
        NEW: (cl.Member(OLD, 0, 1450), cl.Member(NEW, 1450, cl._FOREVER))
    }
    assert lineage.owner_at(OLD, 1449) == NEW
    # Outside its tenure a coldkey's rows are its own.
    assert lineage.owner_at(OLD, 1450) == OLD
    assert lineage.owner_at(NEW, 1449) == NEW
    assert lineage.owner_at(NEW, 1450) == NEW
    assert lineage.owner_at(OTHER, 1) == OTHER
    assert lineage.member_at(NEW, 1449) == OLD and lineage.member_at(NEW, 1450) == NEW
    assert lineage.unconfirmed == () and lineage.pre_activation == ()


def test_a_multi_step_lineage_folds_every_member_in_order(tmp_path):
    store = scanned_store(tmp_path, range(0, 6), swaps=[(1350, OLD, MID), (1450, MID, NEW)])
    storage = {OLD: (None, MID), MID: (OLD, NEW), NEW: (OLD, None)}
    lineage = resolve(store, storage)
    assert lineage.chains[NEW] == (
        cl.Member(OLD, 0, 1350), cl.Member(MID, 1350, 1450), cl.Member(NEW, 1450, cl._FOREVER)
    )
    round_trip = cl.Lineage.from_evidence(json.loads(json.dumps(lineage.evidence())))
    assert round_trip.chains == lineage.chains


def test_storage_without_an_event_is_a_named_refusal_when_coverage_is_incomplete(tmp_path):
    store = scanned_store(tmp_path, range(0, 6), covered=False)
    with pytest.raises(cl.ColdkeySwapEventMissing):
        resolve(store)


def test_storage_without_an_in_window_event_under_full_coverage_is_pre_activation(tmp_path):
    # The swap happened before day 3; the event (if any) is outside the window.
    store = scanned_store(tmp_path, range(0, 6), swaps=[(1150, OLD, NEW)])
    lineage = resolve(store)
    assert not lineage
    assert lineage.pre_activation == ((OLD, NEW),)
    assert lineage.evidence()["preActivationSwaps"] == [{"oldColdkey": OLD, "newColdkey": NEW}]


def test_a_missing_event_after_a_recorded_one_refuses(tmp_path):
    store = scanned_store(tmp_path, range(0, 6), swaps=[(1350, OLD, MID)])
    storage = {OLD: (None, MID), MID: (OLD, NEW), NEW: (OLD, None)}
    with pytest.raises(cl.ColdkeySwapEventMissing):
        resolve(store, storage)


def test_an_event_storage_does_not_confirm_transfers_nothing_and_is_recorded(tmp_path):
    # A swap into an already-used coldkey merges without lineage storage.
    store = scanned_store(tmp_path, range(0, 6), swaps=[(1450, OLD, NEW)])
    lineage = resolve(store, storage={})
    assert not lineage
    assert lineage.unconfirmed == ((1450, 1, 4, OLD, NEW),)
    assert lineage.evidence()["unconfirmedSwaps"] == [
        {"block": 1450, "eventOrdinal": 1, "oldColdkey": OLD, "newColdkey": NEW}
    ]


@pytest.mark.parametrize(
    "storage",
    [
        {OLD: (None, OTHER), NEW: (OLD, None)},  # successor walk never reaches NEW
        {OLD: (None, NEW), NEW: (OTHER, None), OTHER: (None, NEW)},  # wrong root
        {OLD: (None, NEW), NEW: (OLD, OLD)},  # successor cycle
    ],
)
def test_storage_that_is_not_one_lineage_refuses(tmp_path, storage):
    store = scanned_store(tmp_path, range(0, 6), swaps=[(1450, OLD, NEW)])
    with pytest.raises(cl.ColdkeyLineageRefused):
        resolve(store, storage)


def test_the_lineage_read_goes_through_both_readers(tmp_path):
    store = scanned_store(tmp_path, range(0, 6), swaps=[(1450, OLD, NEW)])
    agreeing = AgreeingChain(
        sources={"archive": FullSource(lineage=STORAGE), "latent": FullSource(lineage=STORAGE)},
        endpoints={"archive": "wss://archive.example", "latent": "wss://latent.example"},
    )
    lineage = cl.resolve(agreeing, store, seat_coldkeys=[NEW], eval_day=5, to_block=1599, from_day=3)
    assert set(lineage.chains) == {NEW}
    disagreeing = AgreeingChain(
        sources={"archive": FullSource(lineage=STORAGE), "latent": FullSource(lineage={})},
        endpoints={"archive": "wss://archive.example", "latent": "wss://latent.example"},
    )
    with pytest.raises(SourceDisagreement):
        cl.resolve(disagreeing, store, seat_coldkeys=[NEW], eval_day=5, to_block=1599, from_day=3)


# ----------------------------------------------------- folded store view ----

# Rows are written with explicit blocks so the swap block can fall inside a day.


def _paid(store, coldkey, day, block, amount, uid=140, hotkey=HOTKEY):
    ts = ANCHOR + day * DAY + (block % 1000)
    store.record_attributed_pay(
        coldkey=coldkey, hotkey=hotkey, uid=uid, block_timestamp=ts, amount_rao=amount,
        block=block, block_hash=f"0xp{block:x}",
    )
    store.record_locked_pay(
        coldkey=coldkey, block=block, block_timestamp=ts, locked_arrival_rao=0,
        unlocked_rao=0, block_hash=f"0xp{block:x}",
    )


def _deposited(store, coldkey, day, block, amount, origin=HOTKEY, owner=None, reason=None):
    store.record_noah_deposit(
        coldkey=coldkey, block_timestamp=ANCHOR + day * DAY + (block % 1000), amount_rao=amount,
        block=block, event_ordinal=1, extrinsic_index=3, block_hash=f"0xd{block:x}",
        carried_by="StakeTransferred", hotkey=VALIDATOR_HOTKEY, origin_hotkey=origin,
        owner_at_deposit=owner, unattributed_reason=reason,
    )


def _held(store, coldkey, day, block, amount=400_000_000_000, hotkey=HOTKEY):
    store.record_holding_sample(
        coldkey=coldkey, block_timestamp=ANCHOR + day * DAY + (block % 1000), block=block,
        block_hash=f"0xh{block:x}", total_rao=amount, locked_rao=NOT_READ, available_rao=NOT_READ,
        positions=[{
            "hotkey": hotkey,
            "shares": Share(encoding="u64f64", raw=1, exponent=0, source="v1"),
            "denominator": Share(encoding="u64f64", raw=1, exponent=0, source="v1"),
            "total_hotkey_alpha_rao": amount,
        }],
    )


SWAP_DAY, SWAP_BLOCK, LAST_DAY = 3, 1350, 5


def history(store, owner):
    """Six days of one miner: pay, deposits and holdings, owner chosen per block."""
    for day in range(0, LAST_DAY + 1):
        base = 1000 + day * 100
        store.mark_day_scanned(day, from_block=base, to_block=base + 99)
        store.mark_day_sampled(day, stride=10, from_block=base, to_block=base + 99)
        _held(store, owner(base + 10), day, base + 10)
        _deposited(store, owner(base + 40), day, base + 40, 1_000_000_000 * (day + 1))
        _paid(store, owner(base + 50), day, base + 50, 5_000_000_000)
        _held(store, owner(base + 60), day, base + 60)
        _paid(store, owner(base + 70), day, base + 70, 3_000_000_000)
    return store


def swapped(block):
    return OLD if block < SWAP_BLOCK else NEW


def fixture(store, seats):
    return build_fixture(
        store, name="day", eval_day=LAST_DAY, day_epoch_ts=ANCHOR, dials=DIALS, seats=seats
    )


def folded_lineage():
    return cl.Lineage(
        from_day=0, read_block=1599, unconfirmed=(), pre_activation=(),
        chains={NEW: (cl.Member(OLD, 0, SWAP_BLOCK), cl.Member(NEW, SWAP_BLOCK, cl._FOREVER))},
    )


@pytest.fixture(autouse=True)
def _no_whole_history_gate(monkeypatch):
    # These synthetic stores record emission on day 0 and scan every day, but
    # their block numbering is not a real chain's; the fold is what is tested.
    monkeypatch.setattr("noah.chain.fixture_build.require_whole_history", lambda *a, **k: None)


def test_folded_fixture_equals_the_unswapped_fixture_except_the_owner(tmp_path):
    original = history(a_store(tmp_path, "original.db"), lambda block: OLD)
    swapped_store = history(a_store(tmp_path, "swapped.db"), swapped)
    want = fixture(original, {OLD: {HOTKEY: 140}})
    view = cl.LineageStore(swapped_store, folded_lineage())
    got = fixture(view, {NEW: {HOTKEY: 140}})
    assert json.dumps(got, sort_keys=True).replace(NEW, OLD) == json.dumps(want, sort_keys=True)
    assert [m["coldkey"] for m in got["miners"]] == [NEW]


def test_without_the_fold_the_old_coldkey_is_a_vacated_row_and_history_restarts(tmp_path):
    swapped_store = history(a_store(tmp_path), swapped)
    raw = fixture(swapped_store, {NEW: {HOTKEY: 140}})
    rows = {(m["coldkey"], m["uid"]): m for m in raw["miners"]}
    assert rows[(OLD, None)]["firstActivityDay"] == "0"
    assert rows[(NEW, 140)]["firstActivityDay"] == str(SWAP_DAY)


def test_the_view_cuts_the_swap_day_at_the_swap_block(tmp_path):
    swapped_store = history(a_store(tmp_path), swapped)
    view = cl.LineageStore(swapped_store, folded_lineage())
    # Day 3 (blocks 1300-1399): deposit at 1340 by OLD, pay at 1350 and 1370 by NEW.
    assert swapped_store.noah_deposits(OLD, SWAP_DAY) == 4_000_000_000
    assert swapped_store.noah_deposits(NEW, SWAP_DAY) == 0
    assert view.noah_deposits(NEW, SWAP_DAY) == 4_000_000_000
    assert view.attributed_pay(NEW, SWAP_DAY) == 8_000_000_000
    assert view.wallets_seen() == [NEW]
    assert view.first_activity_day(NEW) == 0
    assert view.noah_deposits(OLD, SWAP_DAY) == 0  # not a wallet in the folded view
    # the raw store is untouched
    assert set(swapped_store.wallets_seen()) == {OLD, NEW}


def test_an_old_coldkey_deposit_after_the_swap_stays_its_own_and_uncredited(tmp_path):
    store = history(a_store(tmp_path), swapped)
    # OLD deposits after it swapped away: the signer no longer owns the miner.
    _deposited(store, OLD, 4, 1445, 7, owner=NEW, reason="unentitled signer")
    view = cl.LineageStore(store, folded_lineage())
    assert view.noah_deposits(NEW, 4) == store.noah_deposits(NEW, 4)
    assert view.noah_deposits(OLD, 4) == 0
    rows = view._conn.execute(
        "SELECT coldkey, owner_at_deposit FROM noah_deposit WHERE block = 1445"
    ).fetchall()
    assert rows == [(OLD, NEW)]


def test_owner_at_deposit_is_folded_with_its_row(tmp_path):
    store = a_store(tmp_path)
    store.mark_day_scanned(0, from_block=1000, to_block=1099)
    _deposited(store, OLD, 0, 1040, 9, owner=OLD)
    lineage = cl.Lineage(
        from_day=0, read_block=1099, unconfirmed=(), pre_activation=(),
        chains={NEW: (cl.Member(OLD, 0, 1050), cl.Member(NEW, 1050, cl._FOREVER))},
    )
    view = cl.LineageStore(store, lineage)
    (row,) = view._conn.execute("SELECT coldkey, owner_at_deposit FROM noah_deposit").fetchall()
    assert row == (NEW, NEW)


def test_an_in_memory_store_is_viewed_through_a_copy(tmp_path):
    conn = sqlite3.connect(":memory:")
    disk = a_store(tmp_path)
    disk._conn.backup(conn)
    memory = Store(conn, ANCHOR)
    memory.mark_day_scanned(0, from_block=1000, to_block=1099)
    _deposited(memory, OLD, 0, 1040, 9)
    view = cl.LineageStore(memory, cl.Lineage(
        from_day=0, read_block=1099, unconfirmed=(), pre_activation=(),
        chains={NEW: (cl.Member(OLD, 0, 1050), cl.Member(NEW, 1050, cl._FOREVER))},
    ))
    assert view.noah_deposits(NEW, 0) == 9
    assert memory.noah_deposits(OLD, 0) == 9


def test_a_store_with_an_open_write_is_refused_rather_than_copied(tmp_path):
    store = a_store(tmp_path)
    store._conn.execute("BEGIN")
    store._conn.execute("INSERT INTO block_seen (block, block_hash) VALUES (7, '0x7')")
    with pytest.raises(cl.ColdkeyLineageRefused):
        cl.LineageStore(store, folded_lineage())
    store._conn.execute("ROLLBACK")


def test_file_lineage_view_releases_setup_transaction_before_raw_store_writes(tmp_path):
    store = history(a_store(tmp_path), swapped)
    store._conn.execute("PRAGMA busy_timeout=50")
    view = cl.LineageStore(store, folded_lineage())
    try:
        assert view.noah_deposits(NEW, SWAP_DAY) == 4_000_000_000
        # A long-lived scoring view must not pin the main database while the
        # same validator records the following day's already-collected samples.
        day = LAST_DAY + 1
        store.mark_day_sampled(day, 300, 2000, 2099)
        assert view.sampling_of_day(day) == {
            "day": day, "stride": 300, "from_block": 2000, "to_block": 2099,
        }
        assert not view._conn.in_transaction
        assert view.noah_deposits(NEW, SWAP_DAY) == 4_000_000_000
    finally:
        view.close()
        store.close()


def test_seat_lineage_coldkeys_keeps_only_swaps_connected_to_a_paid_seat(tmp_path):
    store = a_store(tmp_path)
    assert cl.seat_lineage_coldkeys(store._conn) == set()
    store.mark_day_scanned(0, from_block=1000, to_block=1099)
    _paid(store, NEW, 0, 1050, 5)
    cl.record_swaps(store, [cl.ColdkeySwap(1010, 3, OLD, MID, "0xh")], day=0)
    cl.record_swaps(store, [cl.ColdkeySwap(1020, 3, MID, NEW, "0xh")], day=0)
    cl.record_swaps(store, [cl.ColdkeySwap(1030, 3, OTHER, STRANGER, "0xh")], day=0)
    assert cl.seat_lineage_coldkeys(store._conn) == {OLD, MID, NEW}


# ------------------------------------------- seat-scoped resolution (#1) ----


def third_party_store(tmp_path, swaps):
    store = scanned_store(tmp_path, range(0, 6))
    for block, ordinal, old, new in swaps:
        cl.record_swaps(store, [cl.ColdkeySwap(block, ordinal, old, new, "0xh")],
                        day=(block - 1000) // 100)
    return store


def test_a_third_party_reverse_swap_never_refuses_and_is_not_read(tmp_path):
    store = third_party_store(tmp_path, [(1350, 1, OTHER, STRANGER), (1450, 1, STRANGER, OTHER)])
    storage = {STRANGER: (OTHER, OTHER), OTHER: (OTHER, None)}  # v501 reverse-swap shape
    chain = LineageChain(storage)
    lineage = cl.resolve(chain, store, seat_coldkeys=[NEW], eval_day=5, to_block=1599, from_day=3)
    assert not lineage
    assert [event[3:] for event in lineage.unconfirmed] == [(OTHER, STRANGER), (STRANGER, OTHER)]
    assert chain.asked == [((NEW,), 1599)]


def test_third_party_chained_swaps_in_one_block_never_refuse(tmp_path):
    store = third_party_store(tmp_path, [(1450, 2, OTHER, STRANGER), (1450, 5, STRANGER, MID)])
    chain = LineageChain({})  # storage that agrees with nothing
    lineage = cl.resolve(chain, store, seat_coldkeys=[NEW], eval_day=5, to_block=1599, from_day=3)
    assert not lineage and len(lineage.unconfirmed) == 2


def test_a_long_one_way_chain_never_refuses_and_carries_to_a_seat_at_its_end(tmp_path):
    keys = [address_of(bytes([100 + i]) * 32) for i in range(66)]
    swaps = [(1400 + i, 1, keys[i], keys[i + 1]) for i in range(65)]
    store = third_party_store(tmp_path, swaps)
    storage = {k: (keys[0], keys[i + 1] if i + 1 < len(keys) else None) for i, k in enumerate(keys)}
    chain = LineageChain(storage)
    lineage = cl.resolve(chain, store, seat_coldkeys=[NEW], eval_day=5, to_block=1599, from_day=3)
    assert not lineage and len(lineage.unconfirmed) == 65
    # The same one-way chain ending at a seat carries along all 66 coldkeys.
    seat = cl.resolve(chain, store, seat_coldkeys=[keys[-1]], eval_day=5, to_block=1599, from_day=3)
    assert seat.chains == {
        keys[-1]: tuple(
            cl.Member(k, 0 if i == 0 else 1400 + i - 1, 1400 + i if i < 65 else cl._FOREVER)
            for i, k in enumerate(keys)
        )
    }
    assert seat.unconfirmed == ()


def test_a_seats_chained_swaps_in_one_block_are_accepted_in_event_order(tmp_path):
    store = third_party_store(tmp_path, [(1450, 2, OLD, MID), (1450, 5, MID, NEW)])
    storage = {OLD: (None, MID), MID: (OLD, NEW), NEW: (OLD, None)}
    lineage = resolve(store, storage)
    # MID held nothing between the two events: its empty tenure is dropped.
    assert lineage.chains == {NEW: (cl.Member(OLD, 0, 1450), cl.Member(NEW, 1450, cl._FOREVER))}
    assert lineage.unconfirmed == ()


def test_a_seat_storage_and_event_mismatch_still_refuses(tmp_path):
    store = third_party_store(tmp_path, [(1450, 2, OLD, NEW)])
    with pytest.raises(cl.ColdkeyLineageInconsistent):
        resolve(store, {OLD: (None, MID), NEW: (OLD, None)})


REVERSE_STORAGE = {NEW: (OLD, OLD), OLD: (OLD, None)}  # v501: Succ[B]=A, Succ[A]=None, Root=A
NOTHING = {}


def test_a_seats_reverse_swap_carries_nothing_and_never_refuses(tmp_path):
    # NEW swaps back into OLD, which had already swapped out: NEW is a repeat,
    # so both swaps are unconfirmed.
    store = third_party_store(tmp_path, [(1350, 1, OLD, NEW), (1450, 1, NEW, OLD)])
    lineage = resolve(store, REVERSE_STORAGE, seats=(OLD,))
    assert lineage.chains == NOTHING
    assert lineage.unconfirmed == ((1350, 1, 3, OLD, NEW), (1450, 1, 4, NEW, OLD))
    assert lineage.pre_activation == ()
    assert lineage.owner_at(NEW, 1400) == NEW and lineage.owner_at(OLD, 1300) == OLD


def test_a_seats_reverse_swap_leaves_each_coldkeys_rows_its_own(tmp_path):
    reverse_at = 1450

    def reversed_owner(block):
        return NEW if SWAP_BLOCK <= block < reverse_at else OLD

    swapped_store = history(a_store(tmp_path, "swapped.db"), reversed_owner)
    cl.record_swaps(swapped_store, [cl.ColdkeySwap(SWAP_BLOCK, 1, OLD, NEW, "0xh")], day=SWAP_DAY)
    cl.record_swaps(swapped_store, [cl.ColdkeySwap(reverse_at, 1, NEW, OLD, "0xh")], day=4)
    lineage = cl.resolve(
        LineageChain(REVERSE_STORAGE), swapped_store, seat_coldkeys=[OLD], eval_day=LAST_DAY,
        to_block=1599, from_day=0,
    )
    assert lineage.chains == NOTHING
    view = cl.LineageStore(swapped_store, lineage)
    seats = {OLD: {HOTKEY: 140}}
    assert fixture(view, seats) == fixture(swapped_store, seats)
    assert view.attributed_pay(NEW, 3) == swapped_store.attributed_pay(NEW, 3) == 8_000_000_000


# ------------------------------------- an old coldkey registers again (#4) ----


def test_an_old_coldkey_that_registers_again_is_scored_as_itself(tmp_path):
    original = history(a_store(tmp_path, "original.db"), lambda block: OLD)
    swapped_store = history(a_store(tmp_path, "swapped.db"), swapped)
    # After swapping away, OLD registers HOTKEY2 and earns on it.
    for day in (4, 5):
        base = 1000 + day * 100
        _held(swapped_store, OLD, day, base + 15, amount=300_000_000_000, hotkey=HOTKEY2)
        _paid(swapped_store, OLD, day, base + 55, 2_000_000_000, uid=141, hotkey=HOTKEY2)
    cl.record_swaps(swapped_store, [cl.ColdkeySwap(SWAP_BLOCK, 1, OLD, NEW, "0xh")], day=SWAP_DAY)
    seats = {NEW: {HOTKEY: 140}, OLD: {HOTKEY2: 141}}
    lineage = cl.resolve(
        LineageChain(STORAGE), swapped_store, seat_coldkeys=list(seats), eval_day=LAST_DAY,
        to_block=1599, from_day=0,
    )
    assert lineage.chains == {NEW: (cl.Member(OLD, 0, SWAP_BLOCK), cl.Member(NEW, SWAP_BLOCK, cl._FOREVER))}
    view = cl.LineageStore(swapped_store, lineage)
    got = {(m["coldkey"], m["uid"]): m for m in fixture(view, seats)["miners"]}
    assert set(got) == {(NEW, 140), (OLD, 141)}
    # The swapped seat carries the whole original history under NEW.
    want = fixture(original, {OLD: {HOTKEY: 140}})["miners"][0]
    assert json.dumps(got[NEW, 140], sort_keys=True) == json.dumps(want, sort_keys=True).replace(OLD, NEW)
    # OLD's own new seat has only its own post-swap pay, not the folded history.
    assert view.attributed_pay(OLD, 4) == 2_000_000_000
    assert view.attributed_pay(OLD, 2) == 0
    assert view.attributed_pay(NEW, 2) == 8_000_000_000
    assert got[OLD, 141]["firstActivityDay"] == "4"


# ----------------------------- merges into a lineage coldkey (v501 shape) ----
# A swap into an already-used coldkey merges: subtensor writes no ColdkeyRoot
# or ColdkeySuccessor for it, so a merging coldkey's storage stays absent.

MERGED_STORAGE = {OLD: (None, NEW), NEW: (OLD, None), STRANGER: (None, None)}
KEPT = {NEW: (cl.Member(OLD, 0, 1350), cl.Member(NEW, 1350, cl._FOREVER))}


def test_a_merge_into_a_seat_after_its_swap_keeps_the_lineage(tmp_path):
    store = third_party_store(tmp_path, [(1350, 1, OLD, NEW), (1450, 1, STRANGER, NEW)])
    lineage = resolve(store, MERGED_STORAGE)
    assert lineage.chains == KEPT
    assert [event[3:] for event in lineage.unconfirmed] == [(STRANGER, NEW)]
    assert lineage.pre_activation == ()


def test_a_merge_into_a_pre_activation_lineage_seat_never_refuses(tmp_path):
    # OLD -> NEW happened before activation (no recorded event); every day
    # from activation is covered, so storage alone describes that step.
    store = third_party_store(tmp_path, [(1450, 1, STRANGER, NEW)])
    lineage = resolve(store, MERGED_STORAGE)
    assert not lineage
    assert lineage.pre_activation == ((OLD, NEW),)
    assert [event[3:] for event in lineage.unconfirmed] == [(STRANGER, NEW)]


@pytest.mark.parametrize("seats", [(NEW,), (NEW, OTHER)])
def test_a_seat_coldkey_merging_into_another_seat_keeps_its_lineage(tmp_path, seats):
    store = third_party_store(tmp_path, [(1350, 1, OLD, NEW), (1450, 1, OTHER, NEW)])
    storage = {OLD: (None, NEW), NEW: (OLD, None), OTHER: (None, None)}
    lineage = resolve(store, storage, seats=seats)
    assert lineage.chains == KEPT
    assert [event[3:] for event in lineage.unconfirmed] == [(OTHER, NEW)]


def test_a_merge_after_a_reverse_swap_changes_nothing(tmp_path):
    swaps = [(1350, 1, OLD, NEW), (1420, 1, NEW, OLD)]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    without = resolve(third_party_store(tmp_path / "a", swaps), REVERSE_STORAGE, seats=(OLD,))
    merged = third_party_store(tmp_path / "b", swaps + [(1460, 1, STRANGER, OLD)])
    storage = dict(REVERSE_STORAGE, **{STRANGER: (None, None)})
    lineage = resolve(merged, storage, seats=(OLD,))
    assert lineage.chains == without.chains == NOTHING
    assert [event[3:] for event in lineage.unconfirmed] == [(OLD, NEW), (NEW, OLD), (STRANGER, OLD)]


def test_a_successor_that_storage_contradicts_for_a_seat_still_refuses(tmp_path):
    # ColdkeySuccessor[OLD] names NEW but NEW names another origin: storage
    # contradicts itself, which is not a merge.
    store = third_party_store(tmp_path, [(1350, 1, OLD, NEW)])
    with pytest.raises(cl.ColdkeyLineageInconsistent, match="names origin"):
        resolve(store, {OLD: (None, NEW), NEW: (OTHER, None), OTHER: (None, NEW)})


# ------------------------------------------------ the one-way rule ----
# A coldkey that swaps out more than once, or swaps out into a coldkey that had
# already swapped out, is a repeat. Every recorded swap involving a repeat is
# unconfirmed: nothing carries, each coldkey keeps its own rows, and the day
# is never refused, whatever lineage storage those swaps left behind.


def assert_nothing_carries(lineage, swaps):
    assert lineage.chains == NOTHING
    assert [(e[0], e[3], e[4]) for e in lineage.unconfirmed] == [(b, o, n) for b, _, o, n in swaps]
    assert lineage.pre_activation == ()


def test_q1_a_coldkey_that_swaps_out_twice_carries_nothing(tmp_path):
    swaps = [(1350, 1, OLD, NEW), (1450, 1, OLD, NEW)]
    store = third_party_store(tmp_path, swaps)
    _paid(store, OLD, 3, 1340, 1_000_000_000)
    _paid(store, OLD, 4, 1420, 7_000_000_000, uid=141, hotkey=HOTKEY2)
    _paid(store, NEW, 4, 1430, 5_000_000_000)
    lineage = resolve(store, {OLD: (None, NEW), NEW: (OLD, None)})
    assert_nothing_carries(lineage, swaps)
    view = cl.LineageStore(store, lineage)
    assert view.attributed_pay(NEW, 3) == 0
    assert view.attributed_pay(OLD, 3) == 1_000_000_000
    assert view.attributed_pay(OLD, 4) == 7_000_000_000
    assert view.attributed_pay(NEW, 4) == 5_000_000_000


def test_q2_a_reverse_swap_then_a_repeat_carries_nothing(tmp_path):
    swaps = [(1350, 1, OLD, NEW), (1400, 1, NEW, OLD), (1460, 1, NEW, OLD)]
    store = third_party_store(tmp_path, swaps)
    _paid(store, OLD, 3, 1340, 1_000_000_000)
    _paid(store, NEW, 3, 1370, 2_000_000_000)
    _paid(store, OLD, 4, 1410, 3_000_000_000)
    lineage = resolve(store, REVERSE_STORAGE, seats=(OLD,))
    assert_nothing_carries(lineage, swaps)
    view = cl.LineageStore(store, lineage)
    assert view.attributed_pay(OLD, 3) == 1_000_000_000
    assert view.attributed_pay(NEW, 3) == 2_000_000_000


def test_a_third_swap_out_of_the_same_coldkey_carries_nothing(tmp_path):
    swaps = [(1350, 1, OLD, NEW), (1420, 1, OLD, NEW), (1450, 1, OLD, NEW)]
    lineage = resolve(third_party_store(tmp_path, swaps), {OLD: (None, NEW), NEW: (OLD, None)})
    assert_nothing_carries(lineage, swaps)


def test_the_formerly_undecided_sequence_carries_nothing_and_never_refuses(tmp_path):
    swaps = [(1350, 1, OLD, NEW), (1380, 1, MID, OLD), (1420, 1, OTHER, MID), (1450, 1, OLD, NEW)]
    storage = {OLD: (OLD, NEW), NEW: (OLD, None), MID: (OLD, None), OTHER: (OLD, None)}
    lineage = resolve(third_party_store(tmp_path, swaps), storage)
    assert_nothing_carries(lineage, swaps)


def test_r4_a_stranger_swap_between_two_swaps_out_carries_nothing(tmp_path):
    swaps = [(1350, 1, OLD, NEW), (1380, 1, STRANGER, OLD), (1450, 1, OLD, NEW)]
    storage = {OLD: (None, NEW), NEW: (OLD, None), STRANGER: (None, None)}
    lineage = resolve(third_party_store(tmp_path, swaps), storage)
    assert_nothing_carries(lineage, swaps)


def test_r6_ping_pong_ending_on_the_new_coldkey_carries_nothing(tmp_path):
    swaps = [(1350, 1, OLD, NEW), (1400, 1, NEW, OLD), (1450, 1, OLD, NEW)]
    storage = {OLD: (OLD, NEW), NEW: (OLD, None)}
    lineage = resolve(third_party_store(tmp_path, swaps), storage)
    assert_nothing_carries(lineage, swaps)


def test_r7_ping_pong_ending_on_the_old_coldkey_carries_nothing(tmp_path):
    swaps = [(1350, 1, OLD, NEW), (1400, 1, NEW, OLD), (1450, 1, OLD, NEW), (1500, 1, NEW, OLD)]
    storage = {OLD: (OLD, None), NEW: (OLD, OLD)}
    lineage = resolve(third_party_store(tmp_path, swaps), storage, seats=(OLD,))
    assert_nothing_carries(lineage, swaps)


@pytest.mark.parametrize("seats", [(NEW,), (OLD,), (OLD, NEW)])
def test_repeats_never_refuse_even_with_incomplete_collection(tmp_path, seats):
    # The recorded swaps explain the storage they left, so no event is missing.
    store = scanned_store(
        tmp_path, range(0, 6), swaps=[(1350, OLD, NEW), (1450, OLD, NEW)], covered=False
    )
    lineage = resolve(store, {OLD: (None, NEW), NEW: (OLD, None)}, seats=seats)
    assert lineage.chains == NOTHING and len(lineage.unconfirmed) == 2


ONE_WAY = [(1350, 1, OLD, MID), (1450, 1, MID, NEW)]
ONE_WAY_STORAGE = {OLD: (None, MID), MID: (OLD, NEW), NEW: (OLD, None), STRANGER: (None, None)}
ONE_WAY_CHAIN = {
    NEW: (cl.Member(OLD, 0, 1350), cl.Member(MID, 1350, 1450), cl.Member(NEW, 1450, cl._FOREVER))
}


def test_one_way_a_to_b_carries(tmp_path):
    lineage = resolve(third_party_store(tmp_path, [(1350, 1, OLD, NEW)]))
    assert lineage.chains == {NEW: (cl.Member(OLD, 0, 1350), cl.Member(NEW, 1350, cl._FOREVER))}
    assert lineage.unconfirmed == () and lineage.pre_activation == ()


def test_one_way_a_to_b_to_c_carries(tmp_path):
    lineage = resolve(third_party_store(tmp_path, ONE_WAY), ONE_WAY_STORAGE)
    assert lineage.chains == ONE_WAY_CHAIN
    assert lineage.unconfirmed == () and lineage.pre_activation == ()


@pytest.mark.parametrize(
    "stranger",
    [
        (1300, 1, STRANGER, OLD),  # into the first member before it swaps out
        (1400, 1, STRANGER, MID),  # into the middle member during its tenure
        (1420, 1, STRANGER, OLD),  # into the first member after it swapped out
        (1500, 1, STRANGER, MID),  # into the middle member after it swapped out
        (1500, 1, STRANGER, NEW),  # into the seat's current coldkey
    ],
)
def test_a_stranger_swapping_into_a_one_way_chain_changes_nothing(tmp_path, stranger):
    lineage = resolve(third_party_store(tmp_path, ONE_WAY + [stranger]), ONE_WAY_STORAGE)
    assert lineage.chains == ONE_WAY_CHAIN
    assert [(e[0], e[3], e[4]) for e in lineage.unconfirmed] == [(stranger[0], STRANGER, stranger[3])]
    assert lineage.pre_activation == ()


def test_a_stranger_whose_write_storage_shows_still_cannot_take_over_a_chain(tmp_path):
    # Even if the runtime had written the stranger's swap into the seat's
    # coldkey, the earliest step into it is the one the chain made.
    storage = dict(ONE_WAY_STORAGE, **{STRANGER: (None, NEW), NEW: (STRANGER, None)})
    lineage = resolve(third_party_store(tmp_path, ONE_WAY + [(1500, 1, STRANGER, NEW)]), storage)
    assert lineage.chains == ONE_WAY_CHAIN
    assert [e[3] for e in lineage.unconfirmed] == [STRANGER]


def test_a_long_one_way_chain_a_to_e_carries_fully(tmp_path):
    a, b, c, d, e = OLD, MID, OTHER, STRANGER, NEW
    swaps = [(1310, 1, a, b), (1340, 1, b, c), (1380, 1, c, d), (1420, 1, d, e)]
    storage = {a: (None, b), b: (a, c), c: (a, d), d: (a, e), e: (a, None)}
    lineage = resolve(third_party_store(tmp_path, swaps), storage)
    assert lineage.chains == {
        e: (
            cl.Member(a, 0, 1310),
            cl.Member(b, 1310, 1340),
            cl.Member(c, 1340, 1380),
            cl.Member(d, 1380, 1420),
            cl.Member(e, 1420, cl._FOREVER),
        )
    }
    assert lineage.unconfirmed == () and lineage.pre_activation == ()


# ------------ a swap before activation, then a merge of the same pair (N4) ----
# The real OLD -> NEW swap happened before the activation day, so no event was
# recorded for it. OLD registers again and merges into NEW after activation.
# Storage read at the block before recorded collection already names NEW as
# OLD's successor, so the recorded swap is a merge, not the lineage step.


def test_n4_a_merge_after_a_pre_activation_swap_of_the_same_pair_moves_nothing(tmp_path):
    store = third_party_store(tmp_path, [(1450, 1, OLD, NEW)])
    _paid(store, OLD, 4, 1420, 7_000_000_000, uid=141, hotkey=HOTKEY2)  # re-registered
    _paid(store, NEW, 4, 1430, 5_000_000_000)
    storage = {OLD: (None, NEW), NEW: (OLD, None)}
    chain = LineageChain(storage, before=storage)
    lineage = cl.resolve(chain, store, seat_coldkeys=[NEW], eval_day=5, to_block=1599, from_day=3)
    assert lineage.chains == {}
    assert lineage.pre_activation == ((OLD, NEW),)
    assert lineage.unconfirmed == ((1450, 1, 4, OLD, NEW),)
    # Read at the last block before day 3, the first day collected.
    assert ((OLD,), 1299) in chain.asked
    view = cl.LineageStore(store, lineage)
    assert view.attributed_pay(OLD, 4) == 7_000_000_000  # not folded into NEW
    assert view.attributed_pay(NEW, 4) == 5_000_000_000
    # With no successor before collection, the same swap is the lineage step.
    # (A separate store: the first store keeps the answer it already read.)
    (tmp_path / "fresh").mkdir()
    fresh = resolve(third_party_store(tmp_path / "fresh", [(1450, 1, OLD, NEW)]), storage)
    assert fresh.chains == {NEW: (cl.Member(OLD, 0, 1450), cl.Member(NEW, 1450, cl._FOREVER))}

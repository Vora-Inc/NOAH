"""Policy /8 daily forecast commits: an on-time commit inside the round's UTC date.

An in-memory chain only (``forecast_chain_fixture``): 12-second blocks, and the
first fixture block is exactly 00:00:00 UTC on the first round date.
"""
import json

import pytest

from noah.reports import forecast_daily as daily
from noah.reports import forecast_state as state
from noah.reports.forecast_archive import ArchiveReader
from noah.reports.forecast_collector import ForecastStateRefused, RoundPending
from noah.reports.forecast_round_doc import build_round
from noah.reports.tests import forecast_chain_fixture as f

A, B, C, D = (f.hotkey(i) for i in range(1, 5))
MIDNIGHT = f.FIRST_BLOCK + f.DAY_BLOCKS  # first block of the next UTC date
SNAPSHOT = f.FIRST_BLOCK + 50            # 00:10:00 UTC, as live rounds are


def late_snapshot_round():
    """Round 0 with its snapshot at 00:10 UTC: its commit window runs 50 blocks
    past midnight, so the UTC date ends before the window does."""
    return build_round(genesis_hash=f.GENESIS, mining_netuid=f.MINING, round_date=f.round_date(0),
                       block_number=SNAPSHOT, block_hash=f.block_hash(SNAPSHOT),
                       block_timestamp_ms=f.block_ms(SNAPSHOT),
                       subnet_netuids=[0, f.MINING, *f.ELIGIBLE])


def commit(signer, document, block, **changes):
    row, _reveal = f.pair(signer, document, day=0)
    return f.call(signer, bytes.fromhex(row["data_hex"]), block, **changes)


def test_only_an_on_time_commit_inside_the_utc_date_counts():
    document = late_snapshot_round()
    other = f.document(1)
    chain = f.MemoryChain(MIDNIGHT + 100).add(
        commit(A, document, SNAPSHOT),                 # first block of the window
        commit(B, document, MIDNIGHT - 1),             # 23:59:48 UTC, the date's last block
        commit(C, document, MIDNIGHT + 10),            # inside the window, after 00:00 UTC
        commit(D, document, SNAPSHOT + 5, successful=False),
        commit(D, document, SNAPSHOT + 6, finalized=False),
        commit(D, document, SNAPSHOT + 7, target_netuid=f.MINING + 1),
        commit(D, other, SNAPSHOT + 8),                # names another day's round
    )
    record = daily.collect(ArchiveReader(chain), document)
    assert record["status"] == "round" and record["last_block"] == MIDNIGHT - 1
    assert record["hotkeys"] == sorted([A, B])
    # Only whether it was sent counts: no reveal exists, and nothing at or after midnight is read.
    assert not any(method == "block_calls" and number >= MIDNIGHT for method, number in chain.log)


def test_the_date_must_have_ended_at_the_finalized_head():
    document = late_snapshot_round()
    with pytest.raises(RoundPending):
        daily.collect(ArchiveReader(f.MemoryChain(MIDNIGHT - 1)), document)
    assert daily.day_last_block(ArchiveReader(f.MemoryChain(MIDNIGHT)), document) == MIDNIGHT - 1


def test_pending_rounds_are_recorded_once_and_an_incomplete_read_is_retried(tmp_path):
    document = late_snapshot_round()
    chain = f.MemoryChain(MIDNIGHT + 100).add(commit(A, document, SNAPSHOT + 1))
    chain.fail[("block_calls", SNAPSHOT + 1)] = "always"
    first = daily.collect_pending(tmp_path, [document["round_date"]], lambda: ArchiveReader(chain),
                                  document_for=lambda d: document)
    assert first["recorded"] == [] and first["pending"][0]["round_date"] == document["round_date"]
    assert daily.load(tmp_path, document["round_date"]) is None  # never recorded as "no commit"
    chain.fail.clear()
    second = daily.collect_pending(tmp_path, [document["round_date"]], lambda: ArchiveReader(chain),
                                   document_for=lambda d: document)
    assert second["recorded"] == [{"round_date": document["round_date"], "hotkeys": 1}]
    assert daily.load(tmp_path, document["round_date"])["hotkeys"] == [A]
    # A recorded date is final: no further reads.
    chain.log.clear()
    assert daily.collect_pending(tmp_path, [document["round_date"]], lambda: ArchiveReader(chain),
                                 document_for=lambda d: document)["recorded"] == []
    assert chain.log == []


def test_a_record_is_written_once_and_a_different_one_is_refused(tmp_path):
    none = daily.no_round(f.round_date(0), genesis_hash="0x" + f.GENESIS, mining_netuid=f.MINING)
    assert none["genesis_hash"] == f.GENESIS and none["hotkeys"] == [] and none["round"] is None
    daily.retain(tmp_path, none)
    daily.retain(tmp_path, none)
    found = daily.collect(ArchiveReader(f.MemoryChain(MIDNIGHT + 1)), late_snapshot_round())
    with pytest.raises(ForecastStateRefused):
        daily.retain(tmp_path, found)
    assert daily.load(tmp_path, f.round_date(0)) == none


@pytest.mark.parametrize("change", [
    lambda r: r.update(status="void"),
    lambda r: r.update(hotkeys=sorted([A, B], reverse=True)),
    lambda r: r.update(hotkeys=[A, A]),
    lambda r: r.update(hotkeys=["A" * 64]),
    lambda r: r.update(last_block=SNAPSHOT - 1),
    lambda r: r.update(last_block=None),
    lambda r: r.update(round_id="0" * 64),
    lambda r: r.update(round_date=f.round_date(1)),
    lambda r: r.update(mining_netuid=f.MINING + 1),
    lambda r: r.update(extra=1),
    lambda r: r.pop("hotkeys"),
])
def test_malformed_records_are_refused(change):
    document = late_snapshot_round()
    chain = f.MemoryChain(MIDNIGHT + 1).add(commit(A, document, SNAPSHOT),
                                            commit(B, document, SNAPSHOT, extrinsic_index=2))
    record = daily.collect(ArchiveReader(chain), document)
    assert record["hotkeys"] == sorted([A, B])
    change(record)
    with pytest.raises(ForecastStateRefused):
        daily.validate_daily(record)


def test_a_no_round_record_carries_no_round():
    record = daily.no_round(f.round_date(0), genesis_hash=f.GENESIS, mining_netuid=f.MINING)
    for key, value in (("hotkeys", [A]), ("last_block", 1), ("round_id", "0" * 64)):
        with pytest.raises(ForecastStateRefused):
            daily.validate_daily({**record, key: value})


def test_the_layout_authority_accepts_only_canonical_filed_daily_records(tmp_path):
    record = daily.no_round(f.round_date(0), genesis_hash=f.GENESIS, mining_netuid=f.MINING)
    name = f"{state.DAILY}/{f.round_date(0)}.json"
    assert state.is_member(name) and state.DAILY in state.DURABLE_DIRECTORIES
    assert state.validate_member(name, daily.encoded(record)) == record
    with pytest.raises(ForecastStateRefused):
        state.validate_member(name, json.dumps(record, indent=1).encode())
    with pytest.raises(ForecastStateRefused):
        state.validate_member(f"{state.DAILY}/{f.round_date(1)}.json", daily.encoded(record))

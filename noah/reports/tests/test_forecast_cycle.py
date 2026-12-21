"""The scheduled forecast cycle: accept signed round documents, resolve closed rounds.

An in-memory chain only. The signing key is a throwaway generated in the test;
the cycle itself only verifies.
"""
import fcntl
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from noah.reports import forecast_cycle as cycle
from noah.reports import forecast_cycle_cli as cli
from noah.reports import forecast_round_doc as doc
from noah.reports import forecast_state as state
from noah.reports.forecast_archive import ArchiveReader
from noah.reports.forecast_collector import (
    ForecastStateRefused, load_round, resolve_round, round_path, trailing_records,
)
from noah.reports.forecast_round import HORIZON_BLOCKS, REVEAL_WINDOW_BLOCKS
from noah.reports.tests import forecast_chain_fixture as f

sr25519 = pytest.importorskip("sr25519")
PAIR = sr25519.pair_from_seed(bytes([21]) * 32)        # throwaway test key
SIGNER = PAIR[0].hex()
OTHER = sr25519.pair_from_seed(bytes([22]) * 32)
A, B = f.hotkey(1), f.hotkey(2)


def signed(document, pair=PAIR):
    unsigned = doc.unsigned_publication(document, trusted_public_key=pair[0].hex())
    return {**unsigned, "signature": sr25519.sign(pair, doc.signature_payload(unsigned)).hex()}


def deliver(inbox, document, *, pair=PAIR, name=None):
    inbox.mkdir(exist_ok=True)
    path = inbox / (name or f"{document['round_date']}.json")
    path.write_text(json.dumps(signed(document, pair)))
    return path


def chain_for(day, head, *, reveal=True):
    chain = f.MemoryChain(head)
    chain.drift = 400
    document = f.document(day)
    for index, signer in enumerate((A, B), 1):
        commit, shown = f.pair(signer, document, day=day, index=index)
        chain.add(commit)
        if reveal:
            chain.add(shown)
    return chain


def run(tmp_path, chain, **options):
    options.setdefault("documents", tmp_path / "inbox")
    options.setdefault("trusted_public_key", SIGNER)
    return cycle.run_cycle(tmp_path, chain, mining_netuid=f.MINING, **options)


def test_document_is_accepted_only_after_its_snapshot_block_is_finalized(tmp_path):
    document = f.document(0)
    deliver(tmp_path / "inbox", document)
    early = run(tmp_path, f.MemoryChain(f.snapshot_block(0) - 1))
    assert early["accepted"] == [] and early["waiting"][0]["round_date"] == f.round_date(0)
    assert cycle.document_dates(tmp_path) == []
    status = run(tmp_path, f.MemoryChain(f.snapshot_block(0)))
    assert status["outcome"] == "completed" and status["accepted"] == [f.round_date(0)]
    kept = cycle.load_publication(tmp_path, f.round_date(0))
    assert kept["round"] == document and kept["signer_public_key"] == SIGNER
    assert doc.verify_publication(kept, trusted_public_key=SIGNER) == document
    # The same round signed again is the same publication (signatures are randomized).
    deliver(tmp_path / "inbox", document)
    assert run(tmp_path, f.MemoryChain(f.snapshot_block(0)))["refused"] == []
    assert status["pending"][0]["round_date"] == f.round_date(0) and status["resolved"] == []
    assert load_round(tmp_path, f.round_date(0)) is None
    # The delivery directory is only read.
    assert sorted(os.listdir(tmp_path / "inbox")) == [f"{f.round_date(0)}.json"]


def test_round_is_resolved_once_its_window_is_closed_and_matches_a_direct_resolution(tmp_path):
    document = f.document(0)
    deliver(tmp_path / "inbox", document)
    open_head = f.snapshot_block(0) + HORIZON_BLOCKS + REVEAL_WINDOW_BLOCKS - 1
    assert run(tmp_path, chain_for(0, open_head))["resolved"] == []
    status = run(tmp_path, chain_for(0, f.closed_head(0)))
    assert status["resolved"] == [{"round_date": f.round_date(0), "status": "resolved", "void_reason": None,
                                   "reads": status["resolved"][0]["reads"]}]
    record = load_round(tmp_path, f.round_date(0))
    direct = resolve_round(ArchiveReader(chain_for(0, f.closed_head(0))), document)
    assert {key: value for key, value in record.items() if key != "reads"} == {
        key: value for key, value in direct.items() if key != "reads"}
    assert record["miners"][A]["status"] == "revealed"
    # A later cycle has nothing left to do and reads no block.
    again = f.MemoryChain(f.closed_head(0) + 50)
    status = run(tmp_path, again)
    assert status["resolved"] == [] and status["pending"] == [] and status["retained_rounds"] == 1
    assert {method for method, _ in again.log} <= {"genesis_hash", "finalized_head"}
    saved = json.loads((tmp_path / state.WORK / "cycle-status.json").read_text())
    assert saved == status and saved["schema"] == cycle.STATUS_SCHEMA


def other_subnets(document):
    return f.document(0, subnets=[0, f.MINING, *f.ELIGIBLE[:-1]])


def other_block(document):
    return {**document, "block_hash": "77" * 32}


def other_time(document):
    return {**document, "block_timestamp_ms": document["block_timestamp_ms"] + 6_000}


def other_chain(document):
    return {**document, "genesis_hash": "88" * 32}


def other_netuid(document):
    return {**document, "mining_netuid": 81}


@pytest.mark.parametrize("change, reason", [
    (other_subnets, "eligible_list_differs_from_chain"),
    (other_block, "snapshot_block_hash_differs"),
    (other_time, "snapshot_timestamp_differs"),
    (other_chain, "another_chain"),
    (other_netuid, "another_mining_subnet"),
])
def test_signed_document_that_disagrees_with_the_chain_is_refused(tmp_path, change, reason):
    deliver(tmp_path / "inbox", change(f.document(0)))
    status = run(tmp_path, f.MemoryChain(f.closed_head(0)))
    assert status["refused"] == [{"round_date": f.round_date(0), "reason": reason}]
    assert status["accepted"] == [] and cycle.document_dates(tmp_path) == []


def test_unsigned_wrongly_signed_or_misfiled_documents_are_refused(tmp_path):
    inbox = tmp_path / "inbox"
    deliver(inbox, f.document(0), pair=OTHER)                                # signed by another key
    deliver(inbox, f.document(1), name=f"{f.round_date(2)}.json")            # filed under another date
    (inbox / f"{f.round_date(3)}.json").write_text("{not json")
    altered = signed(f.document(4))
    altered["round"]["eligible_netuids"] = altered["round"]["eligible_netuids"][:-1]
    (inbox / f"{f.round_date(4)}.json").write_text(json.dumps(altered))
    (inbox / f"{f.round_date(5)}.json").symlink_to(deliver(tmp_path / "elsewhere", f.document(5)))
    (inbox / "notes.txt").write_text("ignored")
    status = run(tmp_path, f.MemoryChain(f.closed_head(5)))
    reasons = {row["round_date"]: row["reason"] for row in status["refused"]}
    assert set(reasons) == {f.round_date(day) for day in (0, 2, 3, 4, 5)}
    assert reasons[f.round_date(0)].startswith("not_verified") and reasons[f.round_date(4)].startswith("not_verified")
    assert reasons[f.round_date(2)] == "filed_under_another_date" and reasons[f.round_date(3)] == "not_json"
    assert reasons[f.round_date(5)] == "not_a_plain_file_within_size"
    assert status["accepted"] == [] and not (tmp_path / state.DOCUMENTS).exists()


def test_first_retained_document_stands_and_a_different_one_is_reported(tmp_path):
    inbox = tmp_path / "inbox"
    deliver(inbox, f.document(0))
    assert run(tmp_path, f.MemoryChain(f.snapshot_block(0)))["accepted"] == [f.round_date(0)]
    before = cycle.document_path(tmp_path, f.round_date(0)).read_bytes()
    second = {**f.document(0), "block_timestamp_ms": f.document(0)["block_timestamp_ms"] + 1}
    deliver(inbox, second)
    status = run(tmp_path, f.MemoryChain(f.snapshot_block(0)))
    assert status["refused"] == [{"round_date": f.round_date(0), "reason": "a_different_publication_is_already_retained"}]
    assert cycle.document_path(tmp_path, f.round_date(0)).read_bytes() == before
    with pytest.raises(ForecastStateRefused):
        cycle.retain_publication(tmp_path, signed(second))


def test_without_a_configured_signer_nothing_is_accepted_but_retained_rounds_still_resolve(tmp_path):
    deliver(tmp_path / "inbox", f.document(0))
    status = run(tmp_path, f.MemoryChain(f.closed_head(0)), documents=None, trusted_public_key=None)
    assert status["accepted"] == [] and "no round signer" in status["detail"]
    cycle.retain_publication(tmp_path, signed(f.document(0)))
    status = run(tmp_path, chain_for(0, f.closed_head(0)), documents=None, trusted_public_key=None)
    assert [row["round_date"] for row in status["resolved"]] == [f.round_date(0)]


def test_retained_document_is_reverified_before_it_is_resolved(tmp_path):
    forged = signed(f.document(0), OTHER)
    path = cycle.document_path(tmp_path, f.round_date(0))
    path.parent.mkdir(parents=True)
    path.write_bytes(state.canonical(forged))                    # well formed, but not our signer
    status = run(tmp_path, chain_for(0, f.closed_head(0)))
    assert status["resolved"] == [] and status["pending"] == []
    assert f.round_date(0) in [row["round_date"] for row in status["refused"]]
    assert load_round(tmp_path, f.round_date(0)) is None


def test_incomplete_read_is_retried_until_the_grace_point_then_void_for_everyone(tmp_path):
    document = f.document(0)
    deliver(tmp_path / "inbox", document)
    failing = (("emission_sample", document["target_block"]))
    first = chain_for(0, f.closed_head(0))
    first.fail[failing] = "always"
    status = run(tmp_path, first)
    assert status["resolved"] == [] and status["pending"][0]["reason"] == "incomplete_read_will_retry"
    assert load_round(tmp_path, f.round_date(0)) is None                      # an outage does not void by itself
    fetched_first = status["reads"]["fetched"]
    assert status["reads"]["kept"] > 14_000                                   # completed reads are kept

    # Same outage, head now past the grace point: void for everyone, and final.
    late = chain_for(0, f.closed_head(0) + cycle.RESOLVE_GRACE_BLOCKS)
    late.fail[failing] = "always"
    other = tmp_path / "other"
    other.mkdir()
    cycle.retain_publication(other, signed(document))
    status = cycle.run_cycle(other, late, mining_netuid=f.MINING, trusted_public_key=SIGNER, documents=None)
    assert status["resolved"][0]["status"] == "void" and status["resolved"][0]["void_reason"] == "incomplete_read"
    assert load_round(other, f.round_date(0))["miners"] == {}

    # In the first directory the node recovers before the grace point: the
    # retry resolves the round and re-reads almost nothing.
    recovered = chain_for(0, f.closed_head(0) + 100)
    status = run(tmp_path, recovered)
    assert status["resolved"][0]["status"] == "resolved"
    assert status["reads"]["fetched"] < 50 < fetched_first and status["reads"]["cached"] > 14_000
    assert status["reads"]["kept"] == 0                                       # nothing pending: scratch is emptied
    assert load_round(tmp_path, f.round_date(0))["miners"][A]["status"] == "revealed"


def test_cycle_deadline_stops_reading_and_never_voids(tmp_path):
    deliver(tmp_path / "inbox", f.document(0))
    ticks = iter(range(0, 10_000_000, 1))
    chain = chain_for(0, f.closed_head(0) + cycle.RESOLVE_GRACE_BLOCKS + 10)
    status = run(tmp_path, chain, deadline_seconds=200, clock=lambda: next(ticks))
    assert status["resolved"] == [] and load_round(tmp_path, f.round_date(0)) is None
    assert [row["reason"] for row in status["pending"]] == ["cycle_time_used_up"]
    assert 0 < status["reads"]["kept"] < 1_000                    # what was read is kept for the next cycle
    # With time, the same state resolves normally.
    status = run(tmp_path, chain_for(0, f.closed_head(0) + cycle.RESOLVE_GRACE_BLOCKS + 10))
    assert status["resolved"][0]["status"] == "resolved"


def test_unreachable_chain_is_reported_and_changes_nothing(tmp_path):
    deliver(tmp_path / "inbox", f.document(0))
    chain = f.MemoryChain(f.closed_head(0))
    chain.fail[("finalized_head", None)] = "always"
    status = run(tmp_path, chain)
    assert status["outcome"] == "chain_unavailable" and status["accepted"] == []
    assert not (tmp_path / state.DOCUMENTS).exists() and not (tmp_path / state.ROUNDS).exists()


def test_only_one_cycle_runs_at_a_time(tmp_path):
    work = tmp_path / state.WORK
    work.mkdir(parents=True)
    held = os.open(work / "cycle.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        chain = f.MemoryChain(f.closed_head(0))
        assert run(tmp_path, chain)["outcome"] == "busy" and chain.log == []
    finally:
        os.close(held)
    assert run(tmp_path, f.MemoryChain(f.closed_head(0)))["outcome"] == "completed"


def test_seven_scheduled_rounds_feed_the_trailing_window_and_gaps_are_listed(tmp_path):
    inbox = tmp_path / "inbox"
    for day in (0, 1, 2, 4):
        deliver(inbox, f.document(day))
    chain = f.MemoryChain(f.closed_head(4))
    chain.drift = 400
    for day in (0, 1, 2, 4):
        for index, signer in enumerate((A, B), 1):
            chain.add(*f.pair(signer, f.document(day), day=day, index=index))
    status = run(tmp_path, chain)
    assert [row["round_date"] for row in status["resolved"]] == [f.round_date(day) for day in (0, 1, 2, 4)]
    assert status["missing_documents"] == [f.round_date(3)] and status["retained_rounds"] == 4
    assert len(trailing_records(tmp_path, f.round_date(2))) == 3
    skipped = []
    assert len(trailing_records(tmp_path, f.round_date(4), skipped_dates=skipped)) == 4
    assert skipped == [f.round_date(3)]


def test_scratch_cache_is_never_trusted_as_evidence(tmp_path):
    path = tmp_path / "cache.sqlite"
    cache = cycle.ReadCache(path, f.GENESIS)
    cache.put("block_ref", 5, {"hash": "aa" * 32, "timestamp_ms": 9})
    cache.put("emission_sample", 5, {1: (3, 4), 2: [5, 6]})
    cache.put("baseline_snapshot", 5, {"subnets": {1: {"spot": 1, "burn": 2, "enabled": True}}, "rank": 3, "exponent": "1/2^64"})
    cache.put("block_calls", 5, [{"block_number": 5, "bad": object()}])        # not storable: skipped
    assert cache.get("emission_sample", 5) == ({1: [3, 4], 2: [5, 6]},)
    assert cache.get("baseline_snapshot", 5)[0]["subnets"] == {1: {"spot": 1, "burn": 2, "enabled": True}}
    assert cache.get("block_calls", 5) is None and cache.get("block_ref", 6) is None
    cache.prune(6)
    assert cache.count() == 0
    cache.put("block_ref", 5, {"hash": "aa" * 32, "timestamp_ms": 9})
    cache.close()
    assert cycle.ReadCache(path, "99" * 32).count() == 0          # another chain: emptied
    path.write_bytes(b"this is not a database")
    damaged = cycle.ReadCache(path, f.GENESIS)                    # damaged scratch: dropped and rebuilt
    assert damaged.count() == 0
    damaged.close()

    # A wrong cached value still meets the reader's checks: here a block
    # reference with a bad hash is refused instead of being believed.
    cache = cycle.ReadCache(path, f.GENESIS)
    cache.put("block_ref", f.snapshot_block(0), {"hash": "zz", "timestamp_ms": 1})
    source = cycle.CachedSource(f.MemoryChain(f.closed_head(0)), cache)
    from noah.reports.forecast_archive import ArchiveIncomplete
    with pytest.raises(ArchiveIncomplete):
        ArchiveReader(source).block_ref(f.snapshot_block(0))
    cache.close()


def test_state_members_have_one_check(tmp_path):
    deliver(tmp_path / "inbox", f.document(0))
    run(tmp_path, chain_for(0, f.closed_head(0)))
    for folder in ("documents", "rounds"):
        name = f"forecast-state/{folder}/{f.round_date(0)}.json"
        data = (tmp_path / name).read_bytes()
        assert state.is_member(name) and state.validate_member(name, data)
        for bad_name, bad_data in (
                (f"forecast-state/{folder}/{f.round_date(1)}.json", data),           # misfiled
                (name, data + b" "), (name, data[:-1]), (name, b"{}\n"), (name, b""),
                (name, json.dumps(json.loads(data), indent=1).encode()),              # not canonical
                (f"forecast-state/{folder}/x.json", data), (f"forecast-state/{folder}.json", data),
                (f"forecast-state/other/{f.round_date(0)}.json", data)):
            with pytest.raises(ForecastStateRefused):
                state.validate_member(bad_name, bad_data)
    other = "forecast-state/rounds/" + f.round_date(0) + ".json"
    with pytest.raises(ForecastStateRefused):                                         # a document filed as a record
        state.validate_member(other, (tmp_path / f"forecast-state/documents/{f.round_date(0)}.json").read_bytes())
    assert state.is_work("forecast-state/work") and state.is_work("forecast-state/work/read-cache.sqlite")
    assert not state.is_work("forecast-state/rounds") and not state.is_member("forecast-state/work/x.json")


def test_cycle_cannot_sign_and_takes_no_key_file():
    for module in (cycle, cli, state):
        source = Path(module.__file__).read_text()
        for word in ("sr25519.sign", "pair_from_seed", "Keypair", "signing_key", "key_file", "submit_extrinsic"):
            assert word not in source, (module.__name__, word)


def arguments(tmp_path, **changes):
    values = {"state": tmp_path, "netuid": f.MINING, "endpoint_file": None, "documents": tmp_path / "inbox",
              "signer": SIGNER, "deadline_seconds": 60}
    return SimpleNamespace(**{**values, **changes})


def test_command_runs_one_cycle_over_a_supplied_session_and_never_prints_the_endpoint(tmp_path, monkeypatch):
    deliver(tmp_path / "inbox", f.document(0))
    chain = chain_for(0, f.closed_head(0))
    opened = []

    class Session:
        closed = False

        def init_runtime(self):
            opened.append("runtime")

        def close(self):
            Session.closed = True

    def connect(url):
        opened.append(url)
        return Session()

    import noah.reports.forecast_archive as archive
    monkeypatch.setattr(archive, "SubstrateArchiveSource", lambda substrate, mining_netuid, reopen: chain)
    secret = "wss://archive.invalid/key-do-not-print"
    status = cli.execute(arguments(tmp_path), connect=connect, environ={cli.ENDPOINT_ENV: secret})
    assert opened == [secret, "runtime"] and Session.closed
    assert status["resolved"][0]["status"] == "resolved" and secret not in json.dumps(status)
    assert secret not in (tmp_path / state.WORK / "cycle-status.json").read_text()

    endpoint_file = tmp_path / "endpoint"
    endpoint_file.write_text(secret + "\n")
    opened.clear()
    cli.execute(arguments(tmp_path, endpoint_file=endpoint_file), connect=connect, environ={})
    assert opened[0] == secret


@pytest.mark.parametrize("changes, environ", [
    ({}, {}),                                                        # no endpoint at all
    ({}, {"NOAH_FORECAST_CYCLE_ENDPOINT": "file:///etc/passwd"}),
    ({"signer": None}, {"NOAH_FORECAST_CYCLE_ENDPOINT": "ws://x"}),  # documents without signer
    ({"documents": None}, {"NOAH_FORECAST_CYCLE_ENDPOINT": "ws://x"}),
    ({"documents": Path("relative")}, {"NOAH_FORECAST_CYCLE_ENDPOINT": "ws://x"}),
    ({"deadline_seconds": 0}, {"NOAH_FORECAST_CYCLE_ENDPOINT": "ws://x"}),
    ({"state": Path("relative")}, {"NOAH_FORECAST_CYCLE_ENDPOINT": "ws://x"}),
    ({"endpoint_file": Path("/nonexistent/endpoint")}, {"NOAH_FORECAST_CYCLE_ENDPOINT": "ws://x"}),
])
def test_command_refuses_unusable_arguments_before_connecting(tmp_path, changes, environ):
    def connect(url):
        raise AssertionError("must not connect")
    with pytest.raises(ValueError):
        cli.execute(arguments(tmp_path, **changes), connect=connect, environ=environ)


def test_command_is_registered_with_the_validator_report_commands():
    from noah.reports.cli import parser as build_parser
    args = build_parser().parse_args(["validator", "forecast-cycle", "--state", "/s", "--netuid", "82"])
    assert args.action == "forecast-cycle" and args.signer is None and args.endpoint_file is None
    assert not hasattr(args, "endpoint")          # the endpoint is never a command-line value


def test_daily_commits_are_recorded_once_the_round_date_ends(tmp_path):
    """Policy /8: the cycle records who committed on time for an accepted round
    as soon as its UTC date has ended, long before the round itself resolves."""
    from noah.reports import forecast_daily

    deliver(tmp_path / "inbox", f.document(0))
    before = run(tmp_path, chain_for(0, f.snapshot_block(1) - 1, reveal=False))
    assert before["accepted"] == [f.round_date(0)] and before["daily_recorded"] == []
    assert before["daily_pending"][0]["round_date"] == f.round_date(0)
    after = run(tmp_path, chain_for(0, f.snapshot_block(1) + 5, reveal=False))
    assert after["daily_recorded"] == [{"round_date": f.round_date(0), "hotkeys": 2}]
    record = forecast_daily.load(tmp_path, f.round_date(0))
    assert record["hotkeys"] == sorted([A, B]) and record["last_block"] == f.snapshot_block(1) - 1
    assert load_round(tmp_path, f.round_date(0)) is None  # the round itself is still open
    assert state.validate_member(f"{state.DAILY}/{f.round_date(0)}.json",
                                 forecast_daily.path_for(tmp_path, f.round_date(0)).read_bytes()) == record


def _seat_commits(directory, hotkey_hex):
    """What the validator's day read puts in the fixture for day 0, one seat."""
    from noah.chain.ss58 import address_of
    from noah.core.chain_adapter import _forecast_commits

    fixture = {"miners": [{"uid": 0}]}
    return _forecast_commits(directory, fixture, {0: address_of(bytes.fromhex(hotkey_hex))},
                             maintenance_day=0, day=0, day_anchor_ts=f.FIRST_DAY_MS // 1000,
                             to_block=f.snapshot_block(1) - 1, genesis_hash=f.GENESIS, netuid=f.MINING,
                             finalized_time=lambda: f.FIRST_DAY_MS // 1000 + 2 * 86400)


def test_a_round_refused_against_the_chain_is_no_round_for_the_day(tmp_path):
    """Policy /8: a document refused against the chain is never accepted, so the
    day has no round and the forecast part is skipped for everyone."""
    deliver(tmp_path / "inbox", other_block(f.document(0)))
    status = run(tmp_path, chain_for(0, f.snapshot_block(1) + 5, reveal=False))
    assert status["refused"][0]["reason"] == "snapshot_block_hash_differs"
    assert status["daily_recorded"] == [] and cycle.document_dates(tmp_path) == []
    assert _seat_commits(tmp_path, A) == {"0": [None]}


def test_a_round_that_later_voids_still_counts_its_on_time_commits(tmp_path):
    """Void is decided days later from this validator's own reads; the daily
    requirement uses only whether the commit was sent."""
    deliver(tmp_path / "inbox", f.document(0))
    chain = chain_for(0, f.closed_head(0) + RESOLVE_GRACE, reveal=False)
    chain.fail[("emission_sample", f.document(0)["target_block"])] = "always"
    status = run(tmp_path, chain)
    assert status["daily_recorded"][0]["round_date"] == f.round_date(0)
    assert load_round(tmp_path, f.round_date(0))["status"] == "void"
    assert _seat_commits(tmp_path, A) == {"0": [1]}
    assert _seat_commits(tmp_path, f.hotkey(9)) == {"0": [0]}


RESOLVE_GRACE = cycle.RESOLVE_GRACE_BLOCKS


def _save_no_round(directory, round_date):
    from noah.reports import forecast_daily

    return forecast_daily.retain(directory, forecast_daily.no_round(
        round_date, genesis_hash=f.GENESIS, mining_netuid=f.MINING))


def test_a_document_after_a_saved_no_round_is_refused_and_not_retained(tmp_path):
    """(c) Scoring saved "no round" after the deadline; a document arriving later
    is refused on every cycle with the reason the monitor reports, never kept."""
    from noah.reports import forecast_daily

    _save_no_round(tmp_path, f.round_date(0))
    deliver(tmp_path / "inbox", f.document(0))
    for _ in range(2):
        status = run(tmp_path, chain_for(0, f.snapshot_block(1) + 5, reveal=False))
        assert status["refused"] == [{"round_date": f.round_date(0),
                                      "reason": forecast_daily.NO_ROUND_CONFLICT}]
        assert status["accepted"] == [] and cycle.document_dates(tmp_path) == []
        assert forecast_daily.load(tmp_path, f.round_date(0))["status"] == "no_round"
    saved = json.loads((tmp_path / cycle.WORK / "cycle-status.json").read_text())
    assert saved["refused"] == status["refused"]


def test_a_retained_document_beside_a_saved_no_round_is_refused_every_cycle(tmp_path):
    """(c) A race with scoring left both files: the daily step refuses the date
    instead of skipping it, and the saved "no round" stays."""
    from noah.reports import forecast_daily

    deliver(tmp_path / "inbox", f.document(0))
    run(tmp_path, chain_for(0, f.snapshot_block(1) - 1, reveal=False))  # accepted, day not ended
    assert cycle.document_dates(tmp_path) == [f.round_date(0)]
    _save_no_round(tmp_path, f.round_date(0))
    for _ in range(2):
        status = run(tmp_path, chain_for(0, f.snapshot_block(1) + 5, reveal=False))
        assert {"round_date": f.round_date(0), "reason": forecast_daily.NO_ROUND_CONFLICT} in status["refused"]
        assert status["daily_recorded"] == [] and status["daily_pending"] == []
    assert forecast_daily.load(tmp_path, f.round_date(0))["status"] == "no_round"


def test_a_document_the_chain_refuses_keeps_its_own_reason_after_a_saved_no_round(tmp_path):
    """The chain check runs first: a document that disagrees with the chain is
    reported for that, not as a no-round conflict, and is not retained."""
    from noah.reports import forecast_daily

    _save_no_round(tmp_path, f.round_date(0))
    deliver(tmp_path / "inbox", other_block(f.document(0)))
    status = run(tmp_path, chain_for(0, f.snapshot_block(1) + 5, reveal=False))
    assert status["refused"] == [{"round_date": f.round_date(0), "reason": "snapshot_block_hash_differs"}]
    assert cycle.document_dates(tmp_path) == []
    assert forecast_daily.load(tmp_path, f.round_date(0))["status"] == "no_round"


def test_command_reopens_a_lost_session_with_the_same_constructor_and_closes_every_session(tmp_path, monkeypatch):
    opened, closed = [], []

    class Session:
        def __init__(self, number):
            self.number = number

        def init_runtime(self):
            opened.append(("runtime", self.number))

        def close(self):
            closed.append(self.number)

    def connect(url):
        opened.append(("connect", len(opened)))
        return Session(len(closed) + len([o for o in opened if o[0] == "connect"]))

    kept = {}

    def source(substrate, mining_netuid, reopen):
        kept.update(first=substrate, reopen=reopen)
        return f.MemoryChain(f.closed_head(0))

    import noah.reports.forecast_archive as archive
    monkeypatch.setattr(archive, "SubstrateArchiveSource", source)
    original = cycle.run_cycle

    def run_and_reopen(*args, **kwargs):
        second = kept["reopen"]()
        assert second is not kept["first"] and closed == [kept["first"].number]  # the dead one is closed first
        return original(*args, **kwargs)

    monkeypatch.setattr(cycle, "run_cycle", run_and_reopen)
    cli.execute(arguments(tmp_path), connect=connect, environ={cli.ENDPOINT_ENV: "wss://x.invalid"})
    assert [kind for kind, _ in opened] == ["connect", "runtime", "connect", "runtime"]
    assert len(closed) >= 2  # both sessions closed by the end


def test_a_connection_dropped_on_every_read_stays_pending_until_the_grace_point(tmp_path):
    """A dropped websocket the reader cannot get past (every reopened session
    drops too) is an incomplete read: pending, never void, before
    reveal_close + RESOLVE_GRACE_BLOCKS."""
    from noah.reports.forecast_archive import ArchiveSessionLost

    class Dropping(f.MemoryChain):
        def __init__(self, head):
            super().__init__(head)
            self.reopened = 0

        def reopen(self):
            self.reopened += 1

        def _touch(self, method, number):
            if (method, number) == ("emission_sample", document["target_block"]):
                self.log.append((method, number))
                raise ArchiveSessionLost(f"{method} (WebSocketConnectionClosedException)")
            super()._touch(method, number)

    document = f.document(0)
    deliver(tmp_path / "inbox", document)
    template = chain_for(0, f.closed_head(0) + cycle.RESOLVE_GRACE_BLOCKS - 1)
    chain = Dropping(template.head)
    chain.calls, chain.drift = template.calls, template.drift
    status = run(tmp_path, chain)
    assert status["resolved"] == [] and status["pending"][0]["reason"] == "incomplete_read_will_retry"
    assert "ArchiveSessionLost" in status["pending"][0]["detail"]
    assert load_round(tmp_path, f.round_date(0)) is None and chain.reopened >= 1


def test_open_legacy_round_resolves_with_current_no_burn_baseline(tmp_path):
    from noah.reports.forecast_round import BASELINE_VERSION, LEGACY_BASELINE_VERSION, round_id
    document = f.document(0)
    document["baseline_version"] = LEGACY_BASELINE_VERSION
    original_id = round_id(document)
    deliver(tmp_path / "inbox", document)
    chain = _BurnedBaselineChain(f.closed_head(0)).add(*f.pair(A, document, day=0))
    status = run(tmp_path, chain)
    assert len(status["resolved"]) == 1
    record = load_round(tmp_path, f.round_date(0))
    assert record["baseline_version"] == BASELINE_VERSION
    assert record["round"]["baseline_version"] == LEGACY_BASELINE_VERSION
    assert record["round_id"] == original_id.hex()
    assert record["miners"][A]["status"] == "revealed"
    vector = json.loads((Path(__file__).parent / "fixtures/synthetic/forecast-roll-no-burn-v2.json").read_text())["legacy_comparison"]
    assert record["roll_ppm"] == vector["corrected_ppm"]


def test_retained_legacy_roll_is_not_resolved_again_or_rewritten(tmp_path):
    from pathlib import Path
    from noah.reports.forecast_collector import _baselines, retain_round
    from noah.reports.forecast_round import LEGACY_BASELINE_VERSION
    vector = json.loads((Path(__file__).parent / "fixtures/synthetic/forecast-roll-no-burn-v2.json").read_text())["legacy_comparison"]
    document = f.document(0)
    document["baseline_version"] = LEGACY_BASELINE_VERSION
    deliver(tmp_path / "inbox", document)
    chain = _BurnedBaselineChain(f.closed_head(0)).add(*f.pair(A, document, day=0))
    record = resolve_round(ArchiveReader(chain), document)
    record.pop("baseline_version")
    legacy_roll = {int(n): ppm for n, ppm in vector["legacy_ppm"].items()}
    record["roll_ppm"] = {str(n): ppm for n, ppm in legacy_roll.items()}
    record["baselines"] = _baselines({int(n): v for n, v in record["origin_ppm"].items()}, legacy_roll,
                                    {int(n): v for n, v in record["truth_ppm"].items()})
    path = retain_round(tmp_path, record)
    before = path.read_bytes()
    cycle.retain_publication(tmp_path, signed(document))
    status = cycle.resolve_pending(tmp_path, lambda: pytest.fail("resolved round was read again"),
                                   trusted_public_key=SIGNER)
    assert status == {"resolved": [], "pending": [], "refused": []}
    assert path.read_bytes() == before
    assert load_round(tmp_path, f.round_date(0)) == record
    assert vector["legacy_ppm"] != vector["corrected_ppm"]


class _BurnedBaselineChain(f.MemoryChain):
    def baseline_snapshot(self, number):
        snapshot = super().baseline_snapshot(number)
        snapshot["subnets"][1]["burn"] = 2**32
        return snapshot

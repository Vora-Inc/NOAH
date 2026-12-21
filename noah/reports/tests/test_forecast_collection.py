"""Day-0 commit lookup, Day-7 reveal window, verification, and fail-closed reads."""

import copy

import pytest

from noah.reports.backing.protocol.forecast_preimage import (
    COMMIT_DOMAIN, FORECAST_DOMAIN, HEADER, commitment_matches, encode_forecast,
)
from noah.reports.backing.protocol.context_commitment import DOMAIN as REPORT_COMMIT_DOMAIN
from noah.reports.forecast_archive import ArchiveIncomplete, ArchiveReader
from noah.reports.forecast_collector import (
    ForecastStateRefused, RoundPending, load_round, resolve_round, retain_round, select_forecast,
    validate_record,
)
from noah.reports.forecast_round import round_id
from noah.reports.forecast_verification import COMMIT_WINDOW_BLOCKS, verify_reveal
from noah.reports.tests import forecast_chain_fixture as f

A, B = f.hotkey(1), f.hotkey(2)


def chosen(calls, doc, signer=A):
    return select_forecast(calls, hotkey_hex=signer, document=doc)


# ------------------------------------------------- Day-0 lookup at Day 7 ----

def test_seven_overwritten_daily_commits_and_the_day7_reveal_finds_the_day0_commit():
    docs = [f.document(day) for day in range(8)]
    calls, preimages = [], []
    for day in range(7):                      # Day 0..6: one new commit a day, same hotkey
        preimage = f.forecast(docs[day], signer=A, day=day)
        preimages.append(preimage)
        calls.append(f.call(A, f.commit_for(docs[day], preimage), docs[day]["block_number"] + 5))
    reveal = f.call(A, preimages[0], docs[0]["target_block"] + 3)   # Day 7: reveal of round 0
    calls.append(reveal)
    # Day 7 also carries that day's own new commit, the eighth write to the slot.
    calls.append(f.call(A, f.commit_for(docs[7], f.forecast(docs[7], signer=A, day=7)),
                        docs[7]["block_number"] + 5, 2))

    # The single CommitmentOf slot now holds the latest commit. It cannot match Day 0's reveal.
    slot = bytes.fromhex(calls[-1]["data_hex"])
    assert not commitment_matches(slot, preimages[0])
    assert all(not commitment_matches(bytes.fromhex(c["data_hex"]), preimages[0]) for c in calls[1:7])

    got = chosen(calls, docs[0])
    assert got["status"] == "revealed" and got["reason"] == "exact_match"
    assert got["commit"] is calls[0] and got["reveal"] is reveal
    assert got["commit"]["block_number"] == docs[0]["block_number"] + 5
    assert got["ppm"] == f.WEIGHTS
    assert got["diagnostics"]["round_commits"] == 1      # the other six name other rounds
    # Every other round is still committed and simply not yet revealed.
    for day in range(1, 7):
        other = chosen(calls, docs[day])
        assert (other["status"], other["reason"]) == ("missing", "no_reveal")
        assert other["commit"] is calls[day]


def test_reveal_of_another_round_never_satisfies_this_round():
    d0, d1 = f.document(0), f.document(1)
    c0, _ = f.pair(A, d0, day=0)
    c1, r1 = f.pair(A, d1, day=1)
    # Place round 1's reveal inside round 0's window: still not round 0's reveal.
    moved = {**r1, "block_number": d0["target_block"] + 9}
    assert chosen([c0, c1, moved], d0)["status"] == "missing"


# ------------------------------------------------------- reveal window ------

@pytest.mark.parametrize("offset,status,reason", [
    (0, "revealed", "exact_match"),                       # opens at the target block T
    (7_199, "revealed", "exact_match"),                   # last block inside
    (7_200, "late", "reveal_late"),                       # the close block itself is late
    (9_000, "late", "reveal_late"),
    (-1, "missing", "reveal_early"),                      # before T
])
def test_reveal_window_is_judged_by_inclusion_block(offset, status, reason):
    doc = f.document(0)
    commit, reveal = f.pair(A, doc, day=0, reveal_offset=offset)
    got = chosen([commit, reveal], doc)
    assert (got["status"], got["reason"]) == (status, reason)
    assert (got["ppm"] is not None) == (status == "revealed")


def test_missing_reveal_and_never_committed():
    doc = f.document(0)
    commit, reveal = f.pair(A, doc, day=0)
    assert (chosen([commit], doc)["status"], chosen([commit], doc)["reason"]) == ("missing", "no_reveal")
    got = chosen([reveal], doc)                           # a reveal with no commit proves nothing
    assert (got["status"], got["reason"]) == ("never_committed", "no_commit")
    assert chosen([], doc)["status"] == "never_committed"
    assert chosen([commit, reveal], doc, signer=B)["status"] == "never_committed"


@pytest.mark.parametrize("offset,timely", [(0, True), (COMMIT_WINDOW_BLOCKS - 1, True),
                                           (COMMIT_WINDOW_BLOCKS, False), (-1, False)])
def test_commit_window_bounds(offset, timely):
    doc = f.document(0)
    commit, reveal = f.pair(A, doc, day=0, commit_offset=offset)
    got = chosen([commit, reveal], doc)
    assert got["status"] == ("revealed" if timely else "never_committed")
    if not timely:
        assert got["reason"] == "commit_outside_window"


# ---------------------------------------------------------- duplicates ------

def test_first_commit_stands_and_a_later_commit_cannot_replace_it():
    doc = f.document(0)
    first = f.forecast(doc, signer=A, day=0)
    changed = [f.WEIGHTS[n] for n in f.ELIGIBLE]
    changed[0], changed[1] = changed[0] - 50_000, changed[1] + 50_000
    second = f.forecast(doc, changed, signer=A, day=0)
    c1 = f.call(A, f.commit_for(doc, first), doc["block_number"] + 10)
    c2 = f.call(A, f.commit_for(doc, second), doc["block_number"] + 20)
    # Revealing the later forecast does not match the first commit.
    got = chosen([c1, c2, f.call(A, second, doc["target_block"] + 5)], doc)
    assert (got["status"], got["commit"]) == ("missing", c1)
    assert got["diagnostics"] == {"round_commits": 2, "later_commits": 1, "other_signers": 0}
    # Revealing the first forecast does.
    assert chosen([c2, c1, f.call(A, first, doc["target_block"] + 5)], doc)["status"] == "revealed"
    # Same block: the lower extrinsic index is first.
    same = [f.call(A, f.commit_for(doc, second), doc["block_number"] + 10, 7), c1]
    assert chosen(same, doc)["commit"] is c1


def test_duplicate_reveals_use_the_first_and_a_late_copy_cannot_rescue_or_spoil():
    doc = f.document(0)
    commit, reveal = f.pair(A, doc, day=0)
    again = {**reveal, "block_number": reveal["block_number"] + 50}
    late = {**reveal, "block_number": doc["reveal_close_block"] + 1}
    got = chosen([commit, late, again, reveal], doc)
    assert got["status"] == "revealed" and got["reveal"] is reveal
    assert chosen([commit, late], doc)["status"] == "late"


# -------------------------------------------------- domain separation -------

def test_report_context_envelope_is_never_a_forecast_commit():
    doc = f.document(0)
    preimage = f.forecast(doc, signer=A, day=0)
    forecast_commit = f.commit_for(doc, preimage)
    assert forecast_commit.startswith(COMMIT_DOMAIN) and len(forecast_commit) == 79
    report_envelope = REPORT_COMMIT_DOMAIN + forecast_commit[len(COMMIT_DOMAIN):]   # same 79 bytes, report tag
    calls = [f.call(A, report_envelope, doc["block_number"] + 10), f.call(A, preimage, doc["target_block"] + 5)]
    assert chosen(calls, doc)["status"] == "never_committed"


def test_committed_report_payload_is_an_invalid_reveal_not_a_forecast():
    doc = f.document(0)
    report = b"noah-rpt-v1" + bytes(192)                 # 203 bytes, report domain
    commit = f.call(A, f.commit_for(doc, report), doc["block_number"] + 10)
    reveal = f.call(A, report, doc["target_block"] + 5)
    got = chosen([commit, reveal], doc)
    assert (got["status"], got["reason"]) == ("invalid", "reveal_wrong_domain")
    assert verify_reveal(doc, commit, reveal)["reason"] == "reveal_wrong_domain"
    other = b"noah-xyz-v1" + bytes(40)
    c2, r2 = f.call(A, f.commit_for(doc, other), doc["block_number"] + 10), f.call(A, other, doc["target_block"] + 5)
    assert chosen([c2, r2], doc)["reason"] == "reveal_wrong_domain"


def test_wrong_domain_reveal_that_matches_no_commit_is_ignored():
    doc = f.document(0)
    commit, _ = f.pair(A, doc, day=0)
    stray = f.call(A, b"noah-rpt-v1" + bytes(192), doc["target_block"] + 5)
    assert chosen([commit, stray], doc)["status"] == "missing"


# ----------------------------------------------- structure and range --------

def raw_reveal(count, values, salt=bytes(16), version=1):
    return HEADER.pack(FORECAST_DOMAIN, version, count, salt) + b"".join(v.to_bytes(3, "little") for v in values)


@pytest.mark.parametrize("payload,reason", [
    (raw_reveal(12, [1_000_001] + [0] * 11), "reveal_malformed"),          # above 1,000,000 ppm
    (raw_reveal(12, [0] * 11), "reveal_malformed"),                        # count says 12, 11 present
    (raw_reveal(12, [0] * 12, version=2), "reveal_malformed"),             # unknown version
    (raw_reveal(11, [0] * 11), "subnet_list_mismatch"),                    # 11 values, 12 signed subnets
    (raw_reveal(13, [0] * 13), "subnet_list_mismatch"),
    (raw_reveal(161, [0] * 161), "reveal_malformed"),                      # above the 160 cap
], ids=["ppm-above-max", "short-body", "version-2", "one-subnet-short", "one-subnet-long", "161-subnets"])
def test_bad_reveals_are_invalid(payload, reason):
    doc = f.document(0)
    commit = f.call(A, f.commit_for(doc, payload), doc["block_number"] + 10)
    reveal = f.call(A, payload, doc["target_block"] + 5)
    got = chosen([commit, reveal], doc)
    assert (got["status"], got["reason"], got["ppm"]) == ("invalid", reason, None)


def test_binding_to_round_subnet_and_extrinsic_signer():
    doc, other_round = f.document(0), f.document(1)
    commit, reveal = f.pair(A, doc, day=0)
    assert verify_reveal(doc, commit, reveal)["status"] == "VERIFIED"
    # Another signer replays A's reveal bytes under A's commit: not B's forecast.
    stolen = {**reveal, "signer": B}
    assert verify_reveal(doc, commit, stolen)["reason"] == "signer_differs"
    assert chosen([commit, stolen], doc, signer=A)["status"] == "missing"
    assert chosen([commit, stolen], doc, signer=B)["status"] == "never_committed"
    # B copies A's commit and reveal byte for byte: B earns the same forecast only
    # by publishing both itself, and each call is bound to its own signer.
    assert verify_reveal(other_round, commit, reveal)["reason"] == "commit_wrong_round"
    assert bytes.fromhex(commit["data_hex"])[15:47] == round_id(doc)
    wrong_net = {**commit, "target_netuid": 5}
    assert verify_reveal(doc, wrong_net, reveal)["reason"] == "commit_wrong_subnet"
    foreign = f.call(A, f.commit_for({**doc}, f.forecast(doc, signer=A, day=0)), doc["block_number"] + 10)
    raw = bytearray(bytes.fromhex(foreign["data_hex"])); raw[11] = 81   # envelope names subnet 81
    assert chosen([{**foreign, "data_hex": bytes(raw).hex()}, reveal], doc)["status"] == "never_committed"
    tampered = {**reveal, "data_hex": reveal["data_hex"][:-2] + "ff"}
    assert verify_reveal(doc, commit, tampered)["reason"] == "commitment_mismatch"


@pytest.mark.parametrize("change,reason", [
    ({"successful": False}, "call_failed"), ({"finalized": False}, "not_finalized"),
    ({"call": "Commitments.other"}, "not_a_commitment_call"), ({"signer": "xyz"}, "signer_unknown"),
    ({"data_hex": "zz"}, "payload_unknown"),
])
def test_failed_unfinalized_or_malformed_calls_are_never_used(change, reason):
    doc = f.document(0)
    commit, reveal = f.pair(A, doc, day=0)
    assert verify_reveal(doc, {**commit, **change}, reveal)["reason"] == "commit_" + reason
    assert verify_reveal(doc, commit, {**reveal, **change})["reason"] == "reveal_" + reason
    if "signer" not in change:
        assert chosen([{**commit, **change}, reveal], doc)["status"] == "never_committed"
        assert chosen([commit, {**reveal, **change}], doc)["status"] == "missing"


# ------------------------------------------------ resolve one round ---------

def resolved(chain, day=0):
    return resolve_round(ArchiveReader(chain), f.document(day))


def two_miner_chain():
    doc = f.document(0)
    chain = f.MemoryChain(f.closed_head(0))
    chain.drift = 400
    worse = [f.WEIGHTS[n] for n in f.ELIGIBLE]
    worse[0], worse[1] = worse[0] - 90_000, worse[1] + 90_000
    chain.add(*f.pair(A, doc, day=0), *f.pair(B, doc, day=0, ppm=worse, index=2))
    return chain, doc


def test_round_resolves_only_after_the_window_closes_by_finalized_head():
    chain, doc = two_miner_chain()
    for head in (doc["target_block"] - 1, doc["target_block"], doc["reveal_close_block"] - 1):
        chain.head = head
        with pytest.raises(RoundPending):
            resolved(chain)
    chain.head = doc["reveal_close_block"]
    record = resolved(chain)
    assert record["status"] == "resolved" and record["finalized_head"] == doc["reveal_close_block"]
    assert record["participation"] == {"committed": 2, "revealed": 2}
    assert record["miners"][A]["error_micronats"] < record["miners"][B]["error_micronats"]
    assert record["baselines"]["hurdle_micronats"] == min(
        record["baselines"]["carry_micronats"], record["baselines"]["roll_micronats"])
    assert set(record["origin_ppm"]) == {str(n) for n in f.ELIGIBLE}
    assert record["target"]["hash"] == f.block_hash(doc["target_block"])


def test_record_recomputes_offline_and_tampering_is_refused(tmp_path):
    chain, doc = two_miner_chain()
    record = resolved(chain)
    path = retain_round(tmp_path, record)
    assert retain_round(tmp_path, record) == path                       # same bytes: accepted
    assert load_round(tmp_path, doc["round_date"]) == record
    for change in (
        lambda r: r["miners"][A].__setitem__("error_micronats", 0),
        lambda r: r.__setitem__("baseline_version", "unknown-version"),
        lambda r: r.pop("baseline_version"),
        lambda r: r["baselines"].__setitem__("hurdle_micronats", r["baselines"]["hurdle_micronats"] + 1),
        lambda r: r["truth_ppm"].__setitem__("1", r["truth_ppm"]["1"] + 1),
        lambda r: r["participation"].__setitem__("revealed", 1),
        lambda r: r["round"].__setitem__("mining_netuid", 81),
        lambda r: r.__setitem__("finalized_head", doc["reveal_close_block"] - 1),
    ):
        altered = copy.deepcopy(record)
        change(altered)
        with pytest.raises(ForecastStateRefused):
            validate_record(altered)
    altered = copy.deepcopy(record)
    altered["miners"][A]["status"], altered["miners"][A]["ppm"], altered["miners"][A]["error_micronats"] = "missing", None, None
    altered["participation"]["revealed"] = 1
    with pytest.raises(ForecastStateRefused, match="different record"):
        retain_round(tmp_path, altered)                                 # the first record is immutable


def test_roll_baseline_unavailable_leaves_carry_as_the_hurdle():
    chain, _ = two_miner_chain()
    chain.rank = 2.5
    record = resolved(chain)
    assert record["status"] == "resolved" and record["roll_ppm"] is None
    assert record["roll_reason"] == "non_integer_gate"
    assert record["baselines"]["roll_micronats"] is None
    assert record["baselines"]["hurdle_micronats"] == record["baselines"]["carry_micronats"]


# ------------------------------------------- incomplete reads void ----------

def test_one_unreadable_truth_sample_voids_the_round_for_everyone():
    chain, doc = two_miner_chain()
    chain.fail[("emission_sample", doc["target_block"] - 360 * 7)] = "always"
    record = resolved(chain)
    assert (record["status"], record["void_reason"]) == ("void", "incomplete_read")
    assert record["miners"] == {} and record["baselines"] is None
    assert record["participation"] == {"committed": 0, "revealed": 0}
    assert "unavailable after retries" in record["void_detail"]
    validate_record(record)


@pytest.mark.parametrize("method,block", [
    ("block_calls", f.snapshot_block(0) + 10),            # a commit-window block
    ("block_calls", f.snapshot_block(0) + 50_400 + 10),   # a reveal-window block
    ("emission_sample", f.snapshot_block(0)),             # an origin sample
    ("baseline_snapshot", f.snapshot_block(0)),
    ("block_ref", f.snapshot_block(0) + 50_400),
])
def test_any_missing_read_voids_and_is_never_read_as_absent(method, block):
    chain, _ = two_miner_chain()
    chain.missing.add((method, block))
    record = resolved(chain)
    assert (record["status"], record["void_reason"], record["miners"]) == ("void", "incomplete_read", {})


def test_request_budget_exhaustion_voids_the_round():
    chain, doc = two_miner_chain()
    record = resolve_round(ArchiveReader(chain, request_budget=5_000), doc)
    assert (record["status"], record["void_reason"]) == ("void", "incomplete_read")
    assert "request budget exhausted" in record["void_detail"]
    assert len(chain.log) == 5_000                        # the source is never asked past the budget


def test_transient_faults_are_retried_within_the_limit():
    chain, doc = two_miner_chain()
    chain.fail[("block_calls", doc["block_number"] + 10)] = 2
    record = resolve_round(ArchiveReader(chain, retries=2), doc)
    assert record["status"] == "resolved" and record["reads"]["retries"] == 2
    chain, doc = two_miner_chain()
    chain.fail[("block_calls", doc["block_number"] + 10)] = 3
    assert resolve_round(ArchiveReader(chain, retries=2), doc)["status"] == "void"


def test_cache_answers_a_repeat_without_a_second_read():
    chain, doc = two_miner_chain()
    reader = ArchiveReader(chain)
    first = resolve_round(reader, doc)
    asked = len(chain.log)
    second = resolve_round(reader, doc)
    assert len(chain.log) == asked and reader.cache_hits > 14_000
    assert {**second, "reads": None} == {**first, "reads": None}


def test_reader_refuses_unfinalized_blocks_and_wrong_shapes():
    chain = f.MemoryChain(1_000)
    reader = ArchiveReader(chain)
    with pytest.raises(ArchiveIncomplete, match="not finalized"):
        reader.block_calls(1_001)
    chain.add(f.call(A, b"x" * 32, 999))
    chain.calls[998] = [f.call(A, b"x" * 32, 999)]         # a call filed under the wrong block
    assert len(reader.block_calls(999)) == 1
    with pytest.raises(ArchiveIncomplete, match="requested block"):
        reader.block_calls(998)
    for bad in (dict(request_budget=0), dict(retries=-1), dict(request_budget=True)):
        with pytest.raises(ValueError):
            ArchiveReader(chain, **bad)


def test_snapshot_block_must_match_the_round_document():
    chain, doc = two_miner_chain()
    forged = f.document(0)
    forged["block_hash"] = "ab" * 32
    record = resolve_round(ArchiveReader(chain), forged)
    assert record["status"] == "void" and "snapshot block differs" in record["void_detail"]


def test_empty_group_and_zero_emission_are_void_not_zero_scores(monkeypatch):
    chain, doc = two_miner_chain()
    monkeypatch.setattr(f, "WEIGHTS", {**f.WEIGHTS, 9: 0, 10: 0})    # no near-cutoff subnet
    assert resolved(chain)["void_reason"] == "empty_group"
    chain.drift = 0
    monkeypatch.setattr(f, "WEIGHTS", {n: 0 for n in f.WEIGHTS})
    assert resolved(chain)["void_reason"] == "origin_zero_denominator"


# ------------------------------------------------ live source boundary ------

class FakeNode:
    """Answers the handful of read calls the live source makes. No socket."""

    def __init__(self):
        self.methods = []
        self.broken = set()

    def rpc_request(self, method, params):
        self.methods.append(method)
        if method in self.broken:
            return {"error": {"code": -1}}
        if method == "chain_getFinalizedHead":
            return {"result": "0x" + "aa" * 32}
        if method == "chain_getHeader":
            return {"result": {"number": hex(151_000)}}
        if method == "chain_getBlockHash":
            return {"result": "0x" + f.block_hash(params[0])}
        raise AssertionError(f"unexpected call {method}")

    def query_map(self, module, name, block_hash=None):
        self.methods.append(f"{module}.{name}")
        assert module == "SubtensorModule" and block_hash.startswith("0x")
        return {"SubnetTaoInEmission": [(1, 70), (2, 30)], "SubnetExcessTao": [(2, 5), (9, 1)]}[name]


def test_live_source_issues_only_reads_and_an_undecodable_baseline_voids_the_round():
    from noah.reports.forecast_archive import ArchiveUnavailable, SubstrateArchiveSource
    node = FakeNode()
    source = SubstrateArchiveSource(node, mining_netuid=82)
    assert source.finalized_head() == 151_000
    assert source.emission_sample(150_000) == {1: [70, 0], 2: [30, 5], 9: [0, 1]}
    # This scripted node declares no storage metadata, so the baseline read is
    # refused, never guessed (decoding itself: test_forecast_chain_reader).
    with pytest.raises(ArchiveIncomplete, match="metadata is unreadable"):
        source.baseline_snapshot(100_000)
    assert set(node.methods) == {"chain_getFinalizedHead", "chain_getHeader", "chain_getBlockHash",
                                 "SubtensorModule.SubnetTaoInEmission", "SubtensorModule.SubnetExcessTao"}
    assert not [m for m in node.methods if m.startswith(("author_", "state_call")) or "submit" in m]
    node.broken.add("chain_getBlockHash")
    with pytest.raises(ArchiveUnavailable):
        source.emission_sample(150_000)
    reader = ArchiveReader(source, retries=1)
    with pytest.raises(ArchiveIncomplete, match="unavailable after retries"):
        reader.emission_sample(150_000)
    assert reader.stats()["retries"] == 1
    public = {name for name in dir(SubstrateArchiveSource) if not name.startswith("_")}
    assert public == {"genesis_hash", "finalized_head", "block_ref", "block_calls", "emission_sample",
                      "baseline_snapshot", "reopen"}


# ------------------------------------------- a stalled or closed session ------

from noah.reports.forecast_archive import ArchiveSessionLost  # noqa: E402


class LossyChain(f.MemoryChain):
    """The in-memory source whose session can time out; ``reopen`` replaces it."""

    def __init__(self, head):
        super().__init__(head)
        self.lost = {}          # (method, block) -> remaining losses, or "always"
        self.reopened = 0

    def reopen(self):
        self.reopened += 1

    def _touch(self, method, number):
        left = self.lost.get((method, number))
        if left == "always" or left:
            self.log.append((method, number))
            if left != "always":
                self.lost[(method, number)] = left - 1
            raise ArchiveSessionLost(method)
        super()._touch(method, number)


def lossy(head=1_000):
    chain = LossyChain(head)
    chain.add(f.call(A, b"x" * 32, 999))
    return chain


def asked(chain, method="block_calls"):
    return [row for row in chain.log if row[0] == method]


def test_a_timed_out_session_is_reopened_and_the_read_returns_data():
    chain = lossy()
    chain.lost[("block_calls", 999)] = 1
    reader = ArchiveReader(chain)
    assert len(reader.block_calls(999)) == 1
    assert chain.reopened == 1 and len(asked(chain)) == 2 and reader.stats()["retries"] == 1


def test_a_session_lost_on_every_attempt_is_incomplete_after_the_retries():
    chain = lossy()
    chain.lost[("block_calls", 999)] = "always"
    reader = ArchiveReader(chain, retries=2)
    with pytest.raises(ArchiveIncomplete, match="unavailable after retries .ArchiveSessionLost"):
        reader.block_calls(999)
    assert chain.reopened == 2 and len(asked(chain)) == 3 and reader.stats()["retries"] == 2


def test_a_malformed_read_is_not_retried_or_reopened():
    chain = lossy()
    chain.missing.add(("block_calls", 999))
    reader = ArchiveReader(chain)
    with pytest.raises(ArchiveIncomplete, match="block_calls failed .KeyError"):
        reader.block_calls(999)
    assert chain.reopened == 0 and len(asked(chain)) == 1


def test_reopening_never_reaches_past_the_request_budget():
    chain = lossy()
    chain.lost[("block_calls", 999)] = "always"
    reader = ArchiveReader(chain, request_budget=3, retries=5)   # one request goes to the finalized head
    with pytest.raises(ArchiveIncomplete, match="request budget exhausted"):
        reader.block_calls(999)
    assert len(asked(chain)) == 2 and chain.reopened == 1 and reader.requests == 3


def test_a_failed_reopen_is_incomplete():
    chain = lossy()
    chain.lost[("block_calls", 999)] = 1

    def broken():
        raise OSError("refused")

    chain.reopen = broken
    with pytest.raises(ArchiveIncomplete, match="could not be reopened .OSError"):
        ArchiveReader(chain).block_calls(999)


class StallingNode(FakeNode):
    """The bounded SDK's behaviour: a request deadline closes the session, and a
    closed session refuses every later request."""

    def __init__(self, stall=()):
        super().__init__()
        self.stall = set(stall)
        self._report_closed = False

    def rpc_request(self, method, params):
        from noah.reports.backing.sdk_client import ReportRpcTimeout
        from noah.reports.common import ReportError
        if self._report_closed:
            raise ReportError("report SDK connection is closed; reconcile before retrying")
        if method in self.stall:
            self._report_closed = True
            raise ReportRpcTimeout("report SDK request deadline exceeded")
        return super().rpc_request(method, params)

    def get_metadata_storage_function(self, pallet, name, block_hash=None):
        from noah.reports.backing.sdk_client import ReportRpcTimeout
        if "metadata" in self.stall:
            self._report_closed = True
            raise ReportRpcTimeout("report SDK request deadline exceeded")
        raise AttributeError(name)


def test_the_live_source_reopens_after_a_stalled_rpc_and_reads_on_the_new_session():
    from noah.reports.forecast_archive import SubstrateArchiveSource

    sessions = []

    def reopen():
        sessions.append(StallingNode())
        return sessions[-1]

    first = StallingNode(stall={"chain_getBlockHash"})
    source = SubstrateArchiveSource(first, mining_netuid=82, reopen=reopen)
    reader = ArchiveReader(source)
    assert reader.emission_sample(150_000) == {1: (70, 0), 2: (30, 5), 9: (0, 1)}
    assert len(sessions) == 1 and first._report_closed and "chain_getBlockHash" in sessions[0].methods
    # Later reads use the new session; without the fix each failed at once on the dead one.
    assert reader.emission_sample(150_001) == {1: (70, 0), 2: (30, 5), 9: (0, 1)}
    assert len(sessions) == 1 and reader.stats()["retries"] == 1


def test_a_timeout_a_decoder_relabels_as_unreadable_is_still_a_lost_session():
    """sdk_layout turns ValueError (ReportRpcTimeout is one) into "metadata is
    unreadable"; once the session has closed that is a lost session, retried
    once on a new session, which then reports its own (genuine) refusal."""
    from noah.reports.forecast_archive import SubstrateArchiveSource

    sessions = []

    def reopen():
        sessions.append(StallingNode())
        return sessions[-1]

    source = SubstrateArchiveSource(StallingNode(stall={"metadata"}), mining_netuid=82, reopen=reopen)
    with pytest.raises(ArchiveIncomplete, match="metadata is unreadable .AttributeError"):
        ArchiveReader(source).baseline_snapshot(100_000)
    assert len(sessions) == 1


def test_a_live_source_without_a_reopen_stops_at_the_lost_session():
    from noah.reports.forecast_archive import SubstrateArchiveSource

    source = SubstrateArchiveSource(StallingNode(stall={"chain_getBlockHash"}), mining_netuid=82)
    with pytest.raises(ArchiveIncomplete, match="cannot be reopened"):
        ArchiveReader(source).emission_sample(150_000)


def test_the_cycle_cache_passes_reopen_to_the_live_source():
    from noah.reports.forecast_cycle import CachedSource

    chain = lossy()
    CachedSource(chain, None).reopen()
    CachedSource(f.MemoryChain(1), None).reopen()      # a source without reopen: nothing to do
    assert chain.reopened == 1


# ------------------------------------------- a dropped websocket ------

import json  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402


@pytest.fixture
def fake_websocket(monkeypatch):
    """A stand-in for websocket-client's exception classes; no socket."""
    module = types.ModuleType("websocket")

    class WebSocketException(Exception):
        pass

    class WebSocketConnectionClosedException(WebSocketException):
        pass

    module.WebSocketException = WebSocketException
    module.WebSocketConnectionClosedException = WebSocketConnectionClosedException
    monkeypatch.setitem(sys.modules, "websocket", module)
    return module


class Socket:
    connected = True


class DroppingNode(FakeNode):
    """substrate-interface with ``auto_reconnect=False``: once the connection
    drops, every later request on this session fails the same way."""

    def __init__(self, drop=None, on=("chain_getBlockHash",)):
        super().__init__()
        self.websocket = Socket()
        self.drop, self.on = drop, set(on)
        self.dead = None
        self.tried = []

    def _raise(self, kind):
        if kind == "closed":
            raise sys.modules["websocket"].WebSocketConnectionClosedException("Connection to remote host was lost.")
        if kind == "reset":
            raise ConnectionResetError(54, "Connection reset by peer")
        if kind == "pipe":
            raise BrokenPipeError(32, "Broken pipe")
        if kind == "close_frame":
            self.websocket.connected = False
        raise json.JSONDecodeError("Expecting value", "", 0)   # also "malformed": connected stays True

    def rpc_request(self, method, params):
        self.tried.append(method)
        if self.dead:
            self._raise(self.dead)
        if self.drop and method in self.on:
            kind, self.drop = self.drop, None
            if kind != "malformed":
                self.dead = "pipe" if kind == "reset" else kind
            self._raise(kind)
        return super().rpc_request(method, params)


def live(first, *, again=None):
    """A live source over ``first``; each reopen gives a new node from ``again``."""
    from noah.reports.forecast_archive import SubstrateArchiveSource
    sessions = []

    def reopen():
        sessions.append(again() if again else DroppingNode())
        return sessions[-1]

    return SubstrateArchiveSource(first, mining_netuid=82, reopen=reopen), sessions


def clean_reads():
    from noah.reports.forecast_archive import SubstrateArchiveSource
    reader = ArchiveReader(SubstrateArchiveSource(FakeNode(), mining_netuid=82))
    return reader.finalized_head(), reader.emission_sample(150_000)


@pytest.mark.parametrize("kind", ["closed", "reset", "pipe", "close_frame"])
def test_a_dropped_websocket_is_reopened_and_the_read_matches_a_clean_read(fake_websocket, kind):
    first = DroppingNode(drop=kind)
    source, sessions = live(first)
    reader = ArchiveReader(source)
    assert (reader.finalized_head(), reader.emission_sample(150_000)) == clean_reads()
    assert len(sessions) == 1 and "chain_getBlockHash" in sessions[0].methods
    assert reader.stats()["retries"] == 1
    # Later reads use the new session, not the dead one.
    before = len(first.methods)
    assert reader.emission_sample(150_001) == clean_reads()[1]
    assert len(first.methods) == before and len(sessions) == 1


def test_a_malformed_reply_on_a_connected_socket_is_not_retried(fake_websocket):
    first = DroppingNode(drop="malformed")
    source, sessions = live(first)
    reader = ArchiveReader(source)
    with pytest.raises(ArchiveIncomplete, match="emission_sample failed .JSONDecodeError"):
        reader.emission_sample(150_000)
    assert sessions == [] and first.tried.count("chain_getBlockHash") == 1
    assert first.websocket.connected is True and reader.stats()["retries"] == 0


def test_a_drop_on_every_attempt_is_incomplete_after_the_retries(fake_websocket):
    from noah.reports.forecast_archive import DEFAULT_RETRIES
    first = DroppingNode(drop="closed")
    source, sessions = live(first, again=lambda: DroppingNode(drop="closed"))
    reader = ArchiveReader(source)
    with pytest.raises(ArchiveIncomplete, match="unavailable after retries .ArchiveSessionLost"):
        reader.emission_sample(150_000)
    # One attempt per session: the first plus one after each of the retries' reopens.
    assert len(sessions) == DEFAULT_RETRIES and reader.stats()["retries"] == DEFAULT_RETRIES
    assert [node.tried.count("chain_getBlockHash") for node in [first, *sessions]] == [1] * (DEFAULT_RETRIES + 1)


@pytest.mark.parametrize("kind", ["closed", "reset", "close_frame"])
def test_without_a_reopen_a_drop_stops_cleanly(fake_websocket, kind):
    """The miner's tool builds the live source without ``reopen``."""
    from noah.reports.forecast_archive import SubstrateArchiveSource
    source = SubstrateArchiveSource(DroppingNode(drop=kind), mining_netuid=82)
    with pytest.raises(ArchiveIncomplete, match="cannot be reopened"):
        ArchiveReader(source).emission_sample(150_000)


def test_without_the_websocket_client_the_other_drop_checks_still_apply(monkeypatch):
    import ast
    from pathlib import Path
    from noah.reports import forecast_archive
    from noah.reports.forecast_archive import SubstrateArchiveSource
    monkeypatch.setitem(sys.modules, "websocket", None)        # importing it raises ImportError

    class Closed(Exception):                                    # what a websocket error would be
        pass

    node = DroppingNode()
    source = SubstrateArchiveSource(node, mining_netuid=82)
    assert source._session_lost(ConnectionResetError()) and source._session_lost(BrokenPipeError())
    assert not source._session_lost(Closed()) and not source._session_lost(ValueError())
    node.websocket.connected = False
    assert source._session_lost(Closed()) and source._session_lost(ValueError())

    for kind in ("reset", "close_frame"):
        source, sessions = live(DroppingNode(drop=kind))
        reader = ArchiveReader(source)
        assert (reader.finalized_head(), reader.emission_sample(150_000)) == clean_reads()
        assert len(sessions) == 1
    # The module itself imports nothing outside the standard library at load time.
    tree = ast.parse(Path(forecast_archive.__file__).read_text())
    top = {alias.name.split(".")[0] for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
           for alias in node.names} | {node.module for node in tree.body
                                       if isinstance(node, ast.ImportFrom) and node.module}
    assert top <= {"__future__", "annotations", "functools", "re"}

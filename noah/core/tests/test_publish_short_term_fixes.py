"""Frozen-request reader switching, assignment fallback and hold logging."""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from noah.core import report_publication, report_readers
from noah.core import report_runtime as runtime
from noah.core.calculation_record import encoded
from noah.core.publish_hold import PublicationOnHold, PublishHold
from noah.core.report_publication import ReportPublicationRefused, ReportReaderUnavailable

PAIR = ["ws://primary.invalid", "ws://secondary.invalid"]
STANDBY = [["ws://standby-a.invalid", "ws://standby-b.invalid"],
           ["ws://standby-c.invalid", "ws://standby-d.invalid"]]


# -- run_worker: availability is a distinct, still-refusing failure -------------

@pytest.fixture(autouse=True)
def isolated_worker_path(monkeypatch):
    # This module fakes subprocess execution; do not require an installed worker.
    monkeypatch.setattr(report_publication, "worker_python", lambda: sys.executable)


class _Completed:
    def __init__(self, code, stdout=b""):
        self.returncode, self.stdout = code, stdout


def _fake_run(code, payload=b"", raises=None):
    def run(argv, *, stdout, **_):
        if raises is not None:
            raise raises
        stdout.write(payload)
        return _Completed(code)
    return run


@pytest.mark.parametrize("reason", ["timeout", "connection", "rate_limit"])
def test_worker_exit_75_is_reader_unavailable_with_its_reason(monkeypatch, reason):
    payload = json.dumps({"schema": "noah.report-reader-unavailable/1", "reason": reason}).encode()
    monkeypatch.setattr(report_publication.subprocess, "run", _fake_run(75, payload))
    monkeypatch.setattr(report_publication, "worker_timeout", lambda action, arguments: 5)
    with pytest.raises(ReportReaderUnavailable) as raised:
        report_publication.run_worker("adjudicate", "--invocation", "x", "--output", "y")
    assert raised.value.reason == reason
    assert isinstance(raised.value, ReportPublicationRefused)


def test_worker_exit_75_with_unexpected_output_is_generic_unavailable(monkeypatch):
    monkeypatch.setattr(report_publication.subprocess, "run", _fake_run(75, b'{"reason":"evil"}'))
    monkeypatch.setattr(report_publication, "worker_timeout", lambda action, arguments: 5)
    with pytest.raises(ReportReaderUnavailable) as raised:
        report_publication.run_worker("assignment-week", "--invocation", "x")
    assert raised.value.reason == "unavailable"


def test_evidence_refusal_exit_is_not_reader_unavailable(monkeypatch):
    monkeypatch.setattr(report_publication.subprocess, "run", _fake_run(2))
    monkeypatch.setattr(report_publication, "worker_timeout", lambda action, arguments: 5)
    with pytest.raises(ReportPublicationRefused) as raised:
        report_publication.run_worker("adjudicate", "--invocation", "x", "--output", "y")
    assert not isinstance(raised.value, ReportReaderUnavailable)


def test_exit_75_from_a_non_reader_action_stays_an_ordinary_refusal(monkeypatch):
    monkeypatch.setattr(report_publication.subprocess, "run", _fake_run(75))
    monkeypatch.setattr(report_publication, "worker_timeout", lambda action, arguments: 5)
    with pytest.raises(ReportPublicationRefused) as raised:
        report_publication.run_worker("adjudicate-verify", "--package", "x")
    assert not isinstance(raised.value, ReportReaderUnavailable)


def test_reader_worker_timeout_is_reader_unavailable(monkeypatch):
    monkeypatch.setattr(report_publication.subprocess, "run",
                        _fake_run(0, raises=subprocess.TimeoutExpired("worker", 5)))
    monkeypatch.setattr(report_publication, "worker_timeout", lambda action, arguments: 5)
    with pytest.raises(ReportReaderUnavailable) as raised:
        report_publication.run_worker("assignment-day", "--invocation", "x")
    assert raised.value.reason == "timeout"


# -- Fix 1: switch readers only on availability, only before any send --------

class _Intent:
    def __init__(self, value=None):
        self.value = value

    def load(self):
        return self.value


def _switch_case(tmp_path, monkeypatch, outcomes, *, intent=None, standby=STANDBY):
    request = {"eval_day": 7, "frozen": True}
    path = tmp_path / "day-7.request.json"
    path.write_bytes(encoded(request))
    adapter = SimpleNamespace(_publish_intent=_Intent(intent))
    calls = []

    def collect(root, frozen_request, frozen_path, pair):
        calls.append((list(pair), frozen_request, frozen_path.read_bytes()))
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(runtime, "_collect_package", collect)
    monkeypatch.setattr(report_readers, "standby_pairs", lambda adapter, primary: [list(p) for p in standby])
    return adapter, request, path, calls


def test_reader_outage_retries_the_same_frozen_request_on_the_next_pair(tmp_path, monkeypatch):
    adapter, request, path, calls = _switch_case(tmp_path, monkeypatch, [
        ReportReaderUnavailable("x", "timeout"), ReportReaderUnavailable("x", "rate_limit"), ("aa" * 32, {"ok": 1})])
    before = path.read_bytes()
    assert runtime.collect_frozen_request(adapter, tmp_path, request, path, PAIR) == ("aa" * 32, {"ok": 1})
    assert [pair for pair, _, _ in calls] == [PAIR, STANDBY[0], STANDBY[1]]
    assert all(frozen is request and raw == before for _, frozen, raw in calls)
    assert path.read_bytes() == before


def test_healthy_readers_never_read_the_standby_file(tmp_path, monkeypatch):
    adapter, request, path, calls = _switch_case(tmp_path, monkeypatch, [("bb" * 32, {})])
    monkeypatch.setattr(report_readers, "standby_pairs",
                        lambda *a: (_ for _ in ()).throw(AssertionError("standby file read")))
    assert runtime.collect_frozen_request(adapter, tmp_path, request, path, PAIR)[0] == "bb" * 32
    assert [pair for pair, _, _ in calls] == [PAIR]


def test_evidence_refusal_never_switches_readers(tmp_path, monkeypatch):
    refusal = ReportPublicationRefused("report worker refused authenticated evidence")
    adapter, request, path, calls = _switch_case(tmp_path, monkeypatch, [refusal])
    with pytest.raises(ReportPublicationRefused) as raised:
        runtime.collect_frozen_request(adapter, tmp_path, request, path, PAIR)
    assert raised.value is refusal and len(calls) == 1


def test_no_switch_while_a_publication_intent_exists(tmp_path, monkeypatch):
    outage = ReportReaderUnavailable("x", "connection")
    adapter, request, path, calls = _switch_case(tmp_path, monkeypatch, [outage, ("cc" * 32, {})],
                                                 intent={"day": 7, "sent": "unknown"})
    with pytest.raises(ReportPublicationRefused, match="publication intent exists"):
        runtime.collect_frozen_request(adapter, tmp_path, request, path, PAIR)
    assert len(calls) == 1


def test_no_switch_when_the_frozen_request_file_changed(tmp_path, monkeypatch):
    adapter, request, path, calls = _switch_case(tmp_path, monkeypatch, [
        ReportReaderUnavailable("x", "timeout"), ("cc" * 32, {})])
    original = runtime._collect_package

    def collect_and_tamper(*args):
        path.write_bytes(b"{}")
        return original(*args)
    runtime._collect_package = collect_and_tamper
    try:
        with pytest.raises(ReportPublicationRefused, match="frozen request changed"):
            runtime.collect_frozen_request(adapter, tmp_path, request, path, PAIR)
    finally:
        runtime._collect_package = original
    assert len(calls) == 1


def test_outage_without_standby_pairs_keeps_the_original_failure(tmp_path, monkeypatch):
    outage = ReportReaderUnavailable("x", "timeout")
    adapter, request, path, calls = _switch_case(tmp_path, monkeypatch, [outage], standby=[])
    with pytest.raises(ReportReaderUnavailable) as raised:
        runtime.collect_frozen_request(adapter, tmp_path, request, path, PAIR)
    assert raised.value is outage and len(calls) == 1


def test_all_pairs_unavailable_raises_the_last_outage(tmp_path, monkeypatch):
    outages = [ReportReaderUnavailable("x", "timeout") for _ in range(3)]
    adapter, request, path, calls = _switch_case(tmp_path, monkeypatch, outages)
    with pytest.raises(ReportReaderUnavailable) as raised:
        runtime.collect_frozen_request(adapter, tmp_path, request, path, PAIR)
    assert raised.value is outages[-1] and len(calls) == 3


# -- Standby pair file validation ---------------------------------------------

GENESIS = "11" * 32


def _pairs(**changes):
    value = {"schema": "noah-report-reader-pairs/1", "genesis_hash": GENESIS, "pairs": STANDBY}
    value.update(changes)
    return json.dumps(value).encode()


def test_standby_pairs_parse_and_keep_two_readers_each():
    assert report_readers.parse(_pairs(), genesis_hash="0x" + GENESIS, primary=PAIR) == STANDBY


@pytest.mark.parametrize("changes", [
    {"genesis_hash": "22" * 32},
    {"schema": "other"},
    {"pairs": []},
    {"pairs": [["ws://only-one.invalid"]]},
    {"pairs": [["ws://same.invalid", "ws://same.invalid:80"]]},
    {"pairs": [list(reversed(PAIR))]},
    {"pairs": [STANDBY[0], list(reversed(STANDBY[0]))]},
    {"pairs": [["file:///etc/passwd", "ws://b.invalid"]]},
    {"pairs": [STANDBY[0]] * 5},
])
def test_invalid_standby_files_are_refused(changes):
    with pytest.raises(report_readers.ReaderPairsRefused):
        report_readers.parse(_pairs(**changes), genesis_hash=GENESIS, primary=PAIR)


def test_invalid_standby_file_disables_switching_without_raising(monkeypatch):
    monkeypatch.setattr(report_readers, "_read", lambda: _pairs(genesis_hash="22" * 32))
    adapter = SimpleNamespace(runner_chain=SimpleNamespace(genesis_hash=lambda: "0x" + GENESIS))
    assert report_readers.standby_pairs(adapter, PAIR) == []


def test_missing_standby_file_means_no_switch(monkeypatch):
    monkeypatch.setattr(report_readers, "_read", lambda: None)
    assert report_readers.standby_pairs(SimpleNamespace(), PAIR) == []


# -- Fix 2: weekly and daily assignment files fall back to the second reader ---

def test_fallback_tries_second_reader_only_on_availability():
    seen = []

    def read(endpoint):
        seen.append(endpoint)
        if endpoint == PAIR[0]:
            raise ReportReaderUnavailable("x", "connection")
        return {"from": endpoint}
    assert runtime.with_reader_fallback(PAIR, read, "weekly assignment file") == {"from": PAIR[1]}
    assert seen == PAIR


def test_fallback_does_not_retry_validation_failures():
    seen = []

    def read(endpoint):
        seen.append(endpoint)
        raise ReportPublicationRefused("weekly builder template differs")
    with pytest.raises(ReportPublicationRefused, match="template differs"):
        runtime.with_reader_fallback(PAIR, read, "weekly assignment file")
    assert seen == PAIR[:1]


def test_fallback_with_both_readers_down_raises():
    with pytest.raises(ReportReaderUnavailable):
        runtime.with_reader_fallback(PAIR, lambda e: (_ for _ in ()).throw(
            ReportReaderUnavailable("x", "timeout")), "daily late-joiner file")


def test_weekly_publication_uses_second_reader_and_same_validation(monkeypatch, tmp_path):
    used = []

    def worker(action, *arguments):
        invocation = json.loads(Path(arguments[1]).read_bytes())
        used.append((action, invocation["endpoint"]))
        if invocation["endpoint"] == PAIR[0]:
            raise ReportReaderUnavailable("x", "rate_limit")
        raise ReportPublicationRefused("stop after the endpoint choice")  # validation path not reached
    monkeypatch.setattr(runtime, "run_worker", worker)
    monkeypatch.setattr(runtime, "load_policy", lambda path: {"schema": "noah.weekly-assignment-template/2"})
    monkeypatch.setattr(runtime, "bind_activation", lambda *a, **k: None)
    import noah.core.weekly_runtime as weekly
    monkeypatch.setattr(weekly, "bind_template", lambda *a, **k: None)
    adapter = SimpleNamespace(weekly_assignments=True, report_gate_enabled=True,
                              weekly_assignment_signing_key_file="/k", report_gate_policy_path="/p",
                              _submitted_record_dir=str(tmp_path),
                              runner_chain=SimpleNamespace(endpoints={"primary": PAIR[0], "secondary": PAIR[1]}))
    assert runtime.publish_weekly(adapter) is None  # failure is reported and retried later
    assert used == [("assignment-week", PAIR[0]), ("assignment-week", PAIR[1])]


def test_daily_roster_read_falls_back_to_second_reader(monkeypatch):
    used = []

    def read(invocation):
        used.append(invocation["endpoint"])
        if invocation["endpoint"] == PAIR[0]:
            raise ReportReaderUnavailable("x", "timeout")
        return {"endpoint": invocation["endpoint"], "day": invocation["day"]}
    monkeypatch.setattr(runtime, "_read_daily_assignment", read)
    assert runtime._read_daily_assignment_from({"t": 1}, "2026-12-20", PAIR) == {
        "endpoint": PAIR[1], "day": "2026-12-20"}
    assert used == PAIR


def test_daily_roster_poll_submits_both_readers(monkeypatch):
    submitted = []

    class Executor:
        def submit(self, function, *args):
            submitted.append((function, args))
            return SimpleNamespace(done=lambda: False)
    adapter = SimpleNamespace(_daily_roster_executor=Executor())
    assert runtime._poll_daily_assignment(adapter, {"t": 1}, "2026-12-20", PAIR) is None
    assert submitted == [(runtime._read_daily_assignment_from, ({"t": 1}, "2026-12-20", tuple(PAIR)))]


# -- Fix 3: a publication hold is logged as a hold ------------------------------

def _hold_error(tmp_path, reason="investigating day 1340 send"):
    hold = PublishHold(tmp_path / "hold.json")
    hold.set(reason)
    try:
        hold.raise_if_held()
    except PublicationOnHold as error:
        return error
    raise AssertionError("hold did not raise")


def test_hold_keeps_its_message_and_carries_its_recorded_reason(tmp_path):
    error = _hold_error(tmp_path)
    assert str(error).startswith("PUBLICATION ON HOLD: publication is held")
    assert error.hold_reason == "investigating day 1340 send"


def test_ordinary_tick_logs_hold_as_publication_on_hold(tmp_path):
    from noah.core.loop import tick
    from noah.core.tests.test_loop import SchedulableChain, _paths, read_state
    error = _hold_error(tmp_path)

    class HeldChain(SchedulableChain):
        def live_uids(self, height):
            raise error
    state_path, lock_path = _paths(tmp_path)
    chain = HeldChain(head=25, tempo=20, settle_blocks=1)
    result, last = tick(chain, settle_blocks=1, state_path=state_path, lock_path=lock_path)
    state = read_state(state_path)
    assert state["phase"] == "publication_on_hold"
    assert state["hold_reason"] == "investigating day 1340 send"
    # Handling is unchanged: waiting, error severity, nothing advanced or published.
    assert result.outcome == "waiting" and result.severity == "error" and last is None
    assert chain.publish_calls == []


def test_ordinary_read_failure_is_still_read_failed(tmp_path):
    from noah.core.loop import tick
    from noah.core.reader import ChainUnreadable
    from noah.core.tests.test_loop import SchedulableChain, _paths, read_state

    class FlakyChain(SchedulableChain):
        def live_uids(self, height):
            raise ChainUnreadable("dropped")
    state_path, lock_path = _paths(tmp_path)
    tick(FlakyChain(head=25, tempo=20, settle_blocks=1), settle_blocks=1,
         state_path=state_path, lock_path=lock_path)
    state = read_state(state_path)
    assert state["phase"] == "read_failed" and "hold_reason" not in state


def test_day_catchup_logs_hold_as_day_catchup_publication_on_hold(tmp_path):
    from noah.core.loop import _attempt_day_catchup
    from noah.core.tests.test_loop import SchedulableChain, _paths, read_state
    error = _hold_error(tmp_path, "operator review")

    class HeldChain(SchedulableChain):
        def live_uids(self, height):
            raise error
    state_path, lock_path = _paths(tmp_path)
    pending = {"day": 3, "height": 20}
    day_catchup = {"pending": dict(pending)}
    result, last = _attempt_day_catchup(
        HeldChain(head=45, tempo=20, settle_blocks=1), pending, state_path=state_path,
        lock_path=lock_path, identity=None, refused_heights=set(), day_catchup=day_catchup,
        last_attempted_height=19, last_attempted_tempo=None, tempo=20)
    state = read_state(state_path)
    assert state["phase"] == "day_catchup_publication_on_hold"
    assert state["hold_reason"] == "operator review" and state["day"] == 3
    assert state["day_catchup_pending"] == pending
    assert result.outcome == "waiting" and last == 19
    assert day_catchup["pending"] == pending


def test_no_new_pair_starts_after_one_full_collection_time(tmp_path, monkeypatch):
    slow = ReportReaderUnavailable("x", "timeout")
    adapter, request, path, calls = _switch_case(tmp_path, monkeypatch, [slow, ("dd" * 32, {})])
    clock = iter([0.0, runtime.SWITCH_TIME_LIMIT_SECONDS + 1])
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    with pytest.raises(ReportReaderUnavailable) as raised:
        runtime.collect_frozen_request(adapter, tmp_path, request, path, PAIR)
    assert raised.value is slow and len(calls) == 1

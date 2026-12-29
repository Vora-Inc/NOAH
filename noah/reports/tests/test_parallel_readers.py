"""Process isolation, aggregate limits, bounded failure and real offline replay."""
import multiprocessing
import os
import time
from pathlib import Path

import pytest

from noah.reports.common import ReportError
from noah.reports.parallel_readers import ProcessProviderBudget, collect_parallel


def test_collectors_overlap_and_isolate_sdk_state(tmp_path):
    budget = ProcessProviderBudget(seconds=5)
    state = []
    def collect(label):
        state.append(label)
        (tmp_path / label).write_text(str(os.getpid()))
        deadline = time.monotonic() + 2
        while not all((tmp_path / name).exists() for name in ('a', 'b')):
            if time.monotonic() > deadline:
                raise AssertionError('readers did not overlap')
            time.sleep(.01)
        assert state == [label]
    collect_parallel(['a', 'b'], collect, budget)
    assert state == []
    assert len({(tmp_path / name).read_text() for name in ('a', 'b')}) == 2


@pytest.mark.parametrize('kind', ['calls', 'bytes', 'retained'])
def test_atomic_cap_is_shared_and_cannot_double_across_readers(kind):
    budget = ProcessProviderBudget(seconds=5, calls=1000, response_bytes=1000,
        total_bytes=1000, retained_bytes=1000)
    def collect(_):
        for _ in range(750):
            if kind == 'calls':
                budget.request({'method': 'chain_getHeader'})
            elif kind == 'bytes':
                budget.response(b'x')
            else:
                budget.retain(1)
    with pytest.raises(ReportError, match='reader failed'):
        collect_parallel(['a', 'b'], collect, budget)
    assert getattr(budget, kind) == 1000


def test_deadline_stops_all_workers_without_new_per_reader_budget():
    budget = ProcessProviderBudget(seconds=.15)
    before = {p.pid for p in multiprocessing.active_children()}
    start = time.monotonic()
    with pytest.raises(ReportError, match='time budget'):
        collect_parallel(['a', 'b'], lambda _: time.sleep(30), budget)
    assert time.monotonic() - start < 4
    assert {p.pid for p in multiprocessing.active_children()} == before


def test_worker_failure_is_sanitized_and_stops_sibling(tmp_path):
    budget = ProcessProviderBudget(seconds=5)
    def collect(label):
        if label == 'a':
            raise RuntimeError('https://secret.invalid/credential')
        time.sleep(2)
        (tmp_path / 'must-not-exist').touch()
    start = time.monotonic()
    with pytest.raises(ReportError, match='reader failed') as error:
        collect_parallel(['a', 'b'], collect, budget)
    assert 'secret' not in str(error.value)
    assert time.monotonic() - start < 2
    assert not (tmp_path / 'must-not-exist').exists()


def test_abrupt_worker_exit_is_not_success():
    with pytest.raises(ReportError, match='status unavailable'):
        collect_parallel(['a', 'b'], lambda _: os._exit(0), ProcessProviderBudget(seconds=5))


@pytest.mark.parametrize('raw', [b'{"ok":true,"unexpected_payload":"credential"}', b'x'*4097])
def test_malformed_or_oversized_status_refuses_without_exposing_payload(monkeypatch, raw):
    import noah.reports.parallel_readers as module
    def corrupt(_operation, _source, _budget, channel):
        channel.send_bytes(raw)
        channel.close()
    monkeypatch.setattr(module, '_collect', corrupt)
    with pytest.raises(ReportError) as error:
        collect_parallel(['a', 'b'], lambda _: None, ProcessProviderBudget(seconds=5))
    assert 'credential' not in str(error.value)


def test_shared_retention_exact_three_and_three_quarter_gib_boundary():
    from noah.reports.adjudication import budget_for_request
    from noah.reports.tests.test_shared_window import MultiRawChain
    budget = budget_for_request(MultiRawChain().request(), process_safe=True)
    assert budget.retained_limit == 3840*1024**2
    for _ in range(480):
        budget.retain(8*1024**2)
    assert budget.retained == 3840*1024**2
    with pytest.raises(ReportError, match='retained byte budget'):
        budget.retain(1)
    budget.bytes = budget.total_limit - 1
    budget.response(b'x')
    with pytest.raises(ReportError, match='response byte budget'):
        budget.response(b'x')


def test_two_readers_can_retain_evidence_beyond_previous_aggregate_limit():
    from noah.reports.adjudication import budget_for_request
    from noah.reports.tests.test_shared_window import MultiRawChain
    budget = budget_for_request(MultiRawChain().request(), process_safe=True)
    def collect(_):
        for _ in range(96):
            budget.retain(8*1024**2)
    collect_parallel(['a', 'b'], collect, budget)
    assert budget.retained == 1536*1024**2
    with pytest.raises(ReportError, match='retained byte budget'):
        budget.retain(8*1024**2 + 1)


def test_process_budget_cannot_start_with_existing_connections():
    budget = ProcessProviderBudget()
    budget.connections.append(object())
    with pytest.raises(ReportError, match='before provider connections'):
        collect_parallel(['a', 'b'], lambda _: None, budget)


def test_killed_lock_owner_cannot_hang_budget():
    budget = ProcessProviderBudget(seconds=5)
    def abandon():
        budget._lock.acquire()
        os._exit(1)
    process = budget.context.Process(target=abandon)
    process.start()
    process.join(2)
    try:
        with pytest.raises(ReportError, match='lock unavailable'):
            budget.request({'method': 'chain_getHeader'})
    finally:
        if process.is_alive():
            process.kill()
            process.join(1)


def test_real_synthetic_package_matches_sequential_and_replays(tmp_path, monkeypatch):
    from noah.reports import adjudication
    from noah.reports.tests import test_shared_window as fixtures
    original = adjudication.adjudicate
    readers = {name: fixtures.MultiRawChain() for name in ('reader_a', 'reader_b')}
    request, sequential = fixtures.produce(tmp_path / 'sequential', readers)
    monkeypatch.setattr(fixtures, 'adjudicate', lambda invocation, output:
        original(invocation, output, parallel=True))
    readers = {name: fixtures.MultiRawChain() for name in ('reader_a', 'reader_b')}
    parallel_request, parallel = fixtures.produce(tmp_path / 'parallel', readers)
    assert request == parallel_request
    assert fixtures.normalized(sequential) == fixtures.normalized(parallel)
    assert adjudication.verify_adjudication(Path(tmp_path / 'parallel'), request,
        parallel['manifest_sha256']) == parallel

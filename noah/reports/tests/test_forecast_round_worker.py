from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from noah.reports import forecast_round_worker as worker
from noah.reports.assignments import snapshot_target_ms
from noah.reports.common import ReportError
from noah.reports.tests.test_assignments import template


@pytest.fixture
def build_inputs(monkeypatch):
    day = "2026-12-05"
    configuration = template()
    target = snapshot_target_ms(configuration, day)
    finalized = {"timestamp_ms": target + 12_000, "block_number": 10001}
    snapshot = {"timestamp_ms": target, "block_number": 10000, "block_hash": "55" * 32}
    readers = []

    def connect(endpoint, *, auto_discover):
        assert not auto_discover
        reader = SimpleNamespace(endpoint=endpoint, closed=False)
        reader.close = lambda: setattr(reader, "closed", True)
        readers.append(reader)
        return reader

    def boundary(self, schedule, target_ms):
        assert schedule == configuration and target_ms == target
        return {"snapshot": snapshot, "finalized": finalized}

    start = SimpleNamespace(subnets={"ws://127.0.0.1:9911": [0, 82, 41], "ws://127.0.0.1:9912": [41, 82]})
    monkeypatch.setattr(worker._Reader, "boundary", boundary)
    monkeypatch.setattr(worker, "sdk_layout", lambda connection, _: connection.endpoint)
    monkeypatch.setattr(worker, "read_registered_subnets", lambda rpc, pin, endpoint: start.subnets[endpoint])
    invocation = {"template": configuration, "day": day, "endpoints": list(start.subnets)}
    return SimpleNamespace(invocation=invocation, connect=connect, readers=readers,
                           finalized=finalized, data=start)


def test_two_readers_must_agree_on_the_unsigned_round(build_inputs):
    b = build_inputs
    document = worker.build(b.invocation, connect=b.connect)
    assert document["eligible_netuids"] == [41]
    assert document["block_number"] == 10000
    assert all(reader.closed for reader in b.readers)
    b.data.subnets[b.invocation["endpoints"][1]] = [42]
    with pytest.raises(ReportError, match="differ between readers"):
        worker.build(b.invocation, connect=b.connect)


def test_same_endpoint_under_a_different_scheme_or_path_is_refused(build_inputs):
    b = build_inputs
    b.invocation["endpoints"] = ["https://example.net", "wss://example.net:443/path"]
    with pytest.raises(ReportError, match="distinct reader addresses"):
        worker.build(b.invocation, connect=b.connect)
    assert not b.readers


@pytest.mark.parametrize("expired", [
    {"block_number": 17200},
    {"timestamp_ms": int(datetime(2026, 12, 6, tzinfo=timezone.utc).timestamp()) * 1000},
])
def test_closed_or_prior_round_is_not_built(build_inputs, expired):
    b = build_inputs
    b.finalized.update(expired)
    with pytest.raises(ReportError, match="commit window|current finalized UTC day"):
        worker.build(b.invocation, connect=b.connect)
    assert b.readers[0].closed

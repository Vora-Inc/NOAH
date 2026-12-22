"""Reader outages are a closed, separate failure class in read-only report workers."""
import errno
import json
import socket
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

from noah.reports import cli
from noah.reports.availability import EXIT_CODE, availability_reason
from noah.reports.backing.rpc import RunFailure
from noah.reports.backing.sdk_client import ReportRpcTimeout
from noah.reports.common import ReportError


@pytest.mark.parametrize("error,reason", [
    (RunFailure("rpc_transport"), "connection"),
    (RunFailure("rpc_rate_limit"), "rate_limit"),
    (RunFailure("run_budget_exceeded"), "timeout"),
    (ReportRpcTimeout("report SDK request deadline exceeded"), "timeout"),
    (ReportError("report invocation time budget exceeded"), "timeout"),
    (ReportError("parallel report collection timed out"), "timeout"),
    (ReportError("parallel report reader failed: connection"), "connection"),
    (ReportError("parallel report reader failed: rate_limit"), "rate_limit"),
    (ReportError("parallel report reader failed: timeout"), "timeout"),
    (ReportError("assignment RPC rate limited"), "rate_limit"),
    (TimeoutError("read"), "timeout"),
    (socket.timeout("read"), "timeout"),
    (ConnectionResetError("reset"), "connection"),
    (OSError(errno.ENETUNREACH, "unreachable"), "connection"),
    (URLError(TimeoutError("slow")), "timeout"),
    (URLError(ConnectionRefusedError("refused")), "connection"),
    (HTTPError("http://x.invalid", 429, "Too Many Requests", None, None), "rate_limit"),
    (HTTPError("http://x.invalid", 503, "Unavailable", None, None), "connection"),
])
def test_availability_failures_are_classified(error, reason):
    assert availability_reason(error) == reason


@pytest.mark.parametrize("error", [
    RunFailure("decode_error"),
    RunFailure("block_not_canonical"),
    RunFailure("block_state_unavailable"),
    RunFailure("lock_cross_check_failed"),
    ReportError("raw session replay differs"),
    ReportError("parallel report reader failed: collection"),
    ReportError("report read request or call budget refused"),
    ReportError("weekly assignments: assignment genesis differs"),
    ValueError("report collection ancestry discontinuity"),
    HTTPError("http://x.invalid", 401, "Unauthorized", None, None),
    OSError(errno.EACCES, "denied"),
    KeyError("result"),
    # Provider text is never trusted: a refusal mentioning timeouts is still a refusal.
    ReportError("rate limit timeout connection"),
])
def test_evidence_and_unknown_failures_are_not_availability(error):
    assert availability_reason(error) is None


def test_wrapped_connect_failure_uses_only_its_cause():
    def wrapped(cause):
        try:
            raise RuntimeError("no endpoint accepted a runtime connection") from cause
        except RuntimeError as error:
            return error
    assert availability_reason(wrapped(ConnectionRefusedError("refused"))) == "connection"
    assert availability_reason(wrapped(ValueError("bad metadata"))) is None
    assert availability_reason(RuntimeError("other text")) is None


def _invoke(monkeypatch, capsys, error, argv):
    monkeypatch.setattr(cli, "execute", lambda args: (_ for _ in ()).throw(error))
    code = cli.main(argv)
    return code, capsys.readouterr()


@pytest.mark.parametrize("action,extra", [
    ("adjudicate", ["--invocation", "i.json", "--output", "out"]),
    ("assignment-week", ["--invocation", "i.json"]),
    ("assignment-day", ["--invocation", "i.json"]),
])
def test_cli_reports_reader_outage_with_its_own_exit_code(monkeypatch, capsys, action, extra):
    code, out = _invoke(monkeypatch, capsys, RunFailure("rpc_rate_limit"), ["validator", action, *extra])
    assert code == EXIT_CODE == 75
    assert json.loads(out.out) == {"schema": "noah.report-reader-unavailable/1", "reason": "rate_limit"}
    assert "rate_limit" in out.err


def test_cli_keeps_exit_2_for_evidence_refusals(monkeypatch, capsys):
    code, out = _invoke(monkeypatch, capsys, RunFailure("decode_error"),
                        ["validator", "adjudicate", "--invocation", "i.json", "--output", "out"])
    assert code == 2 and out.out == ""


def test_cli_keeps_exit_2_for_outages_in_other_actions(monkeypatch, capsys):
    code, _ = _invoke(monkeypatch, capsys, TimeoutError("slow"),
                      ["validator", "adjudicate-verify", "--package", "p", "--manifest-sha256", "a" * 64,
                       "--request", "r"])
    assert code == 2


class _Channel:
    def __init__(self):
        self.sent = []

    def send_bytes(self, raw):
        self.sent.append(raw)

    def close(self):
        pass


@pytest.mark.parametrize("error,reason", [
    (RunFailure("rpc_transport"), "connection"),
    (RunFailure("rpc_rate_limit"), "rate_limit"),
    (TimeoutError("slow"), "timeout"),
    (ReportError("report invocation time budget exceeded"), "deadline"),
    (RunFailure("decode_error"), "collection"),
    (ReportError("raw session replay differs"), "collection"),
])
def test_parallel_reader_status_keeps_outage_reason(error, reason):
    from noah.reports.parallel_readers import _collect
    channel = _Channel()
    budget = SimpleNamespace(remaining=lambda: 1, close=lambda: None)
    _collect(lambda source: (_ for _ in ()).throw(error), {"id": "reader_a"}, budget, channel)
    assert json.loads(channel.sent[0]) == {"ok": False, "reason": reason}


def test_parallel_outage_reason_becomes_a_classifiable_worker_error():
    for reason, expected in (("connection", "connection"), ("rate_limit", "rate_limit"),
                             ("timeout", "timeout"), ("collection", None)):
        assert availability_reason(ReportError(f"parallel report reader failed: {reason}")) == expected


@pytest.mark.parametrize("reply,rate_limited", [
    ({"jsonrpc": "2.0", "id": 1, "error": {"code": -32004, "message": "busy"}}, True),
    ({"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "Rate limit exceeded"}}, True),
    ({"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "Too Many Requests"}}, True),
    ({"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "unknown block"}}, False),
    ({"jsonrpc": "2.0", "id": 1}, False),
])
def test_assignment_worker_reports_rate_limit_replies(reply, rate_limited):
    from noah.reports.assignment_worker import _rpc_result
    with pytest.raises(ReportError) as raised:
        _rpc_result(reply)
    assert (availability_reason(raised.value) == "rate_limit") is rate_limited


def test_assignment_worker_result_is_unchanged_for_good_replies():
    from noah.reports.assignment_worker import _rpc_result
    assert _rpc_result({"jsonrpc": "2.0", "id": 1, "result": "0xab"}) == "0xab"

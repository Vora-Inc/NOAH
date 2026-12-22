"""Closed classification of reader availability failures for report workers.

Only a timeout, a dropped or refused connection, or a rate limit counts. Evidence,
policy, identity, decoding, budget-size and unknown failures are not
availability: callers must keep treating them as refusals. Classification uses
exception types and fixed internal reason codes, never provider text, so a
provider cannot talk the validator into switching readers.
"""
import errno

# EX_TEMPFAIL: the worker reports "a reader was unavailable" with this exit code.
EXIT_CODE = 75
SCHEMA = "noah.report-reader-unavailable/1"
REASONS = ("timeout", "connection", "rate_limit")
ACTIONS = ("adjudicate", "assignment-week", "assignment-day")

_RUN_FAILURES = {"rpc_transport": "connection", "rpc_rate_limit": "rate_limit",
                 "run_budget_exceeded": "timeout"}
_REPORT_ERRORS = {
    "report invocation time budget exceeded": "timeout",
    "parallel report collection timed out": "timeout",
    "parallel report reader failed: timeout": "timeout",
    "parallel report reader failed: deadline": "timeout",
    "parallel report reader failed: connection": "connection",
    "parallel report reader failed: rate_limit": "rate_limit",
    "assignment RPC rate limited": "rate_limit",
}
_CONNECT_WRAPPER = "no endpoint accepted a runtime connection"
_NETWORK_ERRNOS = frozenset({
    errno.ECONNREFUSED, errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE,
    errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EHOSTDOWN,
})


def availability_reason(error):
    """``"timeout"``, ``"connection"``, ``"rate_limit"`` or ``None``."""
    from .common import ReportError
    from .backing.rpc import RunFailure
    from .backing.sdk_client import ReportRpcTimeout
    if isinstance(error, ReportRpcTimeout):
        return "timeout"
    if isinstance(error, RunFailure):
        return _RUN_FAILURES.get(error.reason)
    if isinstance(error, ReportError):
        return _REPORT_ERRORS.get(str(error))
    if type(error) is RuntimeError and error.args == (_CONNECT_WRAPPER,):
        # backing.collector._connect wraps the last dial failure exactly once.
        cause = error.__cause__
        return None if cause is None or cause is error else availability_reason(cause)
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, ConnectionError):
        return "connection"
    try:
        from urllib.error import HTTPError, URLError
    except ImportError:  # pragma: no cover - standard library
        HTTPError = URLError = ()
    if HTTPError and isinstance(error, HTTPError):
        if error.code == 429:
            return "rate_limit"
        return "connection" if error.code in (502, 503, 504) else None
    if URLError and isinstance(error, URLError):
        reason = error.reason
        if isinstance(reason, TimeoutError):
            return "timeout"
        if isinstance(reason, ConnectionError) or (
                isinstance(reason, OSError) and reason.errno in _NETWORK_ERRNOS):
            return "connection"
        return None
    if isinstance(error, OSError):
        if error.errno == errno.ETIMEDOUT:
            return "timeout"
        return "connection" if error.errno in _NETWORK_ERRNOS else None
    return _sdk_reason(error)


def _sdk_reason(error):
    try:
        from websockets.exceptions import ConnectionClosed, InvalidStatus
    except ImportError:
        return None
    if isinstance(error, ConnectionClosed):
        return "connection"
    if isinstance(error, InvalidStatus):
        status = getattr(getattr(error, "response", None), "status_code", None)
        if status == 429:
            return "rate_limit"
        return "connection" if status in (502, 503, 504) else None
    return None


def unavailable_document(reason):
    if reason not in REASONS:
        raise ValueError("unsupported reader availability reason")
    return {"schema": SCHEMA, "reason": reason}

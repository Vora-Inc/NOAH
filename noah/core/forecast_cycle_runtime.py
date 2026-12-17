"""Start forecast collection from its independent dispatcher. Never waits for it.

Attached only when ``NOAH_FORECAST_LANE_ENABLED`` is true (which itself needs
``NOAH_REPORT_REWARD=bonus-110-split-v1``). With the shipping defaults this
module is not imported and the loop does nothing extra.

The cycle is slow chain reading (thousands of blocks for one round). It must
not delay ordinary scoring, weight publication or report scoring. So:

* ``tick`` is polled independently of scoring and maintenance and starts a separate
  process using the isolated report interpreter. It returns at once and never
  waits for the child.
* At most one child runs. A child that outlives ``CHILD_LIMIT_SECONDS`` is
  killed. A new one starts no sooner than ``INTERVAL_SECONDS`` after the last.
* Any failure to start is reported and swallowed by the caller
  (``report_runtime.run_forecast_cycle``).

The child only reads the chain and verifies a published round document with a
public key. No key file is passed, because none is needed: this side cannot
sign. The endpoint may hold an access key, so it travels in the child's
environment (or as a file path), never on the command line.

The outcome of each cycle is in ``forecast-state/work/cycle-status.json``.
Scoring (``forecast_runtime``) reads only the retained round records and stays
fail-closed if the cycle has not produced them.
"""

import json
import os
import subprocess
import time
from pathlib import Path

from .report_publication import worker_python

INTERVAL_SECONDS = 600
CHILD_LIMIT_SECONDS = 2_400
CHILD_DEADLINE_SECONDS = 1_500
ENDPOINT_ENV = "NOAH_FORECAST_CYCLE_ENDPOINT"
INVOCATION_ENV = "NOAH_FORECAST_CYCLE_INVOCATION"
TRANSPORT_ENV = ("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                 "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                 "http_proxy", "https_proxy", "all_proxy", "no_proxy")


def configure(adapter, settings):
    """Attach cycle state only when the lane is switched on."""
    if getattr(settings, "forecast_lane_enabled", False) is not True:
        if hasattr(adapter, "_forecast_cycle"):
            del adapter._forecast_cycle
        return
    adapter._forecast_cycle = {
        "signer": getattr(settings, "forecast_round_signer", None),
        "documents": getattr(settings, "forecast_round_documents", None),
        "endpoint_file": getattr(settings, "forecast_archive_endpoint_file", None),
        "process": None, "started": None, "next": None, "last_exit": None,
    }


def _installed_worker():
    """Select the report interpreter adjacent to the executing source."""
    source = Path(__file__).resolve().parents[2]
    payload = source.parent.parent.parent
    packaged_source = ("source", "services", "noah")
    if payload.name == "payload" and source.relative_to(payload).parts == packaged_source:
        expected = payload.parent / "venv-reports/bin/python"
    else:
        expected = source / ".venv-reports/bin/python"
    if Path(worker_python()) != expected or not expected.is_file():
        raise ValueError("forecast collection requires the installed report interpreter")
    return str(expected)


def _environment(adapter, state):
    # Only transport settings are needed by the read-only child. In particular,
    # the validator's key and dynamic-loader settings are not part of this handoff.
    env = {key: os.environ[key] for key in TRANSPORT_ENV if key in os.environ}
    env[INVOCATION_ENV] = json.dumps({
        "state": str(adapter._submitted_record_dir), "netuid": adapter.netuid,
        "deadline_seconds": CHILD_DEADLINE_SECONDS, "endpoint_file": state["endpoint_file"],
        "documents": state["documents"], "signer": state["signer"],
    })
    if not state["endpoint_file"]:
        env[ENDPOINT_ENV] = list(adapter.runner_chain.endpoints.values())[0]
    return env


def tick(adapter, *, clock=time.monotonic, launch=None):
    """One non-blocking step. Returns ``"off"``, ``"running"``, ``"waiting"`` or ``"started"``."""
    launch = subprocess.Popen if launch is None else launch
    if getattr(adapter, "forecast_lane_enabled", False) is not True:
        return "off"
    state = getattr(adapter, "_forecast_cycle", None)
    if state is None or getattr(adapter, "_submitted_record_dir", None) is None:
        return "off"
    now = clock()
    process = state["process"]
    if process is not None:
        code = process.poll()
        if code is None:
            if now - state["started"] > CHILD_LIMIT_SECONDS:
                process.kill()  # Reaped by a later poll; never waited for here.
            return "running"
        state["process"], state["last_exit"] = None, code
    if state["next"] is not None and now < state["next"]:
        return "waiting"
    state["next"] = now + INTERVAL_SECONDS
    command = [_installed_worker(), "-I", "-m", "noah.reports.forecast_cycle_cli"]
    state["process"] = launch(
        command, env=_environment(adapter, state),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    state["started"] = now
    return "started"

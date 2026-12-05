"""The validator loop's forecast cycle hook: opt-in, non-blocking, isolated. No process is started."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from noah.core import forecast_cycle_runtime as hook
from noah.core import report_runtime as runtime
from noah.core.settings import Settings, SettingsError
from noah.core.tests.test_settings import COMPLETE

SIGNER = "ab" * 32
LANE = dict(COMPLETE, NOAH_FORECAST_LANE_ENABLED="true", NOAH_REPORT_REWARD="bonus-110-split-v1")
SECRET = "wss://node.invalid/access-key"


def test_validator_score_directory_stays_under_configured_root(tmp_path, monkeypatch):
    from neurons.validator import _submitted_record_dir

    root = tmp_path / "validator"
    root.mkdir()
    monkeypatch.setenv("NOAH_RUNTIME_ROOT", str(root))
    assert _submitted_record_dir() == root.resolve() / "ticket-16" / "scores"

    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "ticket-16").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SettingsError, match="inside NOAH_RUNTIME_ROOT"):
        _submitted_record_dir()


class Child:
    def __init__(self):
        self.code, self.killed = None, False

    def poll(self):
        return self.code

    def kill(self):
        self.killed = True


class Launcher:
    def __init__(self):
        self.started = []

    def __call__(self, command, **options):
        child = Child()
        self.started.append((command, options, child))
        return child


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "_installed_worker", lambda: "/opt/reports/bin/python")
    value = SimpleNamespace(forecast_lane_enabled=True, _submitted_record_dir=str(tmp_path), netuid=82,
                            runner_chain=SimpleNamespace(endpoints={"primary": SECRET, "second": "wss://other"}))
    hook.configure(value, SimpleNamespace(forecast_lane_enabled=True, forecast_round_signer=SIGNER,
                                          forecast_round_documents="/srv/rounds",
                                          forecast_archive_endpoint_file=None))
    return value


def test_shipping_defaults_make_the_hook_a_complete_no_op(monkeypatch):
    settings = Settings.from_mapping(COMPLETE)
    assert settings.forecast_lane_enabled is False and settings.forecast_round_signer is None
    assert settings.forecast_round_documents is None and settings.forecast_archive_endpoint_file is None
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("no process may start"))
    monkeypatch.delitem(sys.modules, "noah.core.forecast_cycle_runtime")
    reports = []
    for chain in (SimpleNamespace(), SimpleNamespace(forecast_lane_enabled=False), object(),
                  SimpleNamespace(forecast_lane_enabled="true")):          # only the boolean counts
        assert runtime.run_forecast_cycle(chain, reports.append) is None
    assert reports == [] and "noah.core.forecast_cycle_runtime" not in sys.modules     # not even imported
    a = SimpleNamespace(_forecast_cycle={"left": "over"})
    hook.configure(a, SimpleNamespace(forecast_lane_enabled=False))
    assert not hasattr(a, "_forecast_cycle") and hook.tick(a, launch=Launcher()) == "off"


def test_cycle_settings_need_the_lane_and_are_checked():
    for name, value in (("NOAH_FORECAST_ROUND_SIGNER", SIGNER), ("NOAH_FORECAST_ROUND_DOCUMENTS", "/srv/rounds"),
                        ("NOAH_FORECAST_ARCHIVE_ENDPOINT_FILE", "/etc/noah/archive")):
        with pytest.raises(SettingsError, match="NOAH_FORECAST_LANE_ENABLED=true"):
            Settings.from_mapping({**COMPLETE, name: value})
        with pytest.raises(SettingsError, match="NOAH_FORECAST_LANE_ENABLED=true"):
            Settings.from_mapping({**COMPLETE, "NOAH_REPORT_REWARD": "bonus-110-split-v1", name: value})
    plain = Settings.from_mapping(LANE)
    assert plain.forecast_round_signer is None and plain.forecast_round_documents is None
    full = Settings.from_mapping({**LANE, "NOAH_FORECAST_ROUND_SIGNER": SIGNER,
                                  "NOAH_FORECAST_ROUND_DOCUMENTS": "/srv/rounds",
                                  "NOAH_FORECAST_ARCHIVE_ENDPOINT_FILE": "/etc/noah/archive"})
    assert (full.forecast_round_signer, full.forecast_round_documents, full.forecast_archive_endpoint_file) == (
        SIGNER, "/srv/rounds", "/etc/noah/archive")
    for bad in ({"NOAH_FORECAST_ROUND_SIGNER": SIGNER},                                 # signer without directory
                {"NOAH_FORECAST_ROUND_DOCUMENTS": "/srv/rounds"},
                {"NOAH_FORECAST_ROUND_SIGNER": SIGNER.upper(), "NOAH_FORECAST_ROUND_DOCUMENTS": "/srv/rounds"},
                {"NOAH_FORECAST_ROUND_SIGNER": "0x" + SIGNER, "NOAH_FORECAST_ROUND_DOCUMENTS": "/srv/rounds"},
                {"NOAH_FORECAST_ROUND_SIGNER": SIGNER[:-2], "NOAH_FORECAST_ROUND_DOCUMENTS": "/srv/rounds"},
                {"NOAH_FORECAST_ROUND_SIGNER": SIGNER, "NOAH_FORECAST_ROUND_DOCUMENTS": "rounds"},
                {"NOAH_FORECAST_ARCHIVE_ENDPOINT_FILE": "archive"}):
        with pytest.raises(SettingsError):
            Settings.from_mapping({**LANE, **bad})


def test_tick_starts_one_read_only_child_and_never_waits(adapter, monkeypatch):
    monkeypatch.setenv("LD_PRELOAD", "/tmp/not-for-worker.so")
    monkeypatch.setenv("NOAH_WEEKLY_ASSIGNMENT_SIGNING_KEY_FILE", "/tmp/not-for-worker")
    launch, now = Launcher(), [1_000.0]
    assert hook.tick(adapter, clock=lambda: now[0], launch=launch) == "started"
    command, options, child = launch.started[0]
    assert command == ["/opt/reports/bin/python", "-I", "-m", "noah.reports.forecast_cycle_cli"]
    assert json.loads(options["env"][hook.INVOCATION_ENV]) == {
        "state": adapter._submitted_record_dir, "netuid": 82, "deadline_seconds": hook.CHILD_DEADLINE_SECONDS,
        "documents": "/srv/rounds", "signer": SIGNER, "endpoint_file": None,
    }
    # The endpoint may hold an access key: environment only, never an argument.
    assert SECRET not in " ".join(command) and options["env"][hook.ENDPOINT_ENV] == SECRET
    assert "PYTHONPATH" not in options["env"] and "PYTHONHOME" not in options["env"]
    assert "LD_PRELOAD" not in options["env"]
    assert "NOAH_WEEKLY_ASSIGNMENT_SIGNING_KEY_FILE" not in options["env"]
    assert options["stdin"] == options["stdout"] == options["stderr"] == subprocess.DEVNULL
    # No key file of any kind is handed over; the signer value is a public key.
    assert not any("key" in part.lower() for part in command)
    assert not hasattr(child, "wait")                                 # the hook has nothing to wait on

    for _ in range(5):                                                # still running: nothing new starts
        now[0] += 400
        assert hook.tick(adapter, clock=lambda: now[0], launch=launch) == "running"
    assert len(launch.started) == 1 and not child.killed


def test_finished_child_is_followed_by_the_next_one_after_the_interval(adapter):
    launch, now = Launcher(), [0.0]
    clock = lambda: now[0]
    hook.tick(adapter, clock=clock, launch=launch)
    launch.started[0][2].code = 0
    now[0] = hook.INTERVAL_SECONDS - 1
    assert hook.tick(adapter, clock=clock, launch=launch) == "waiting"
    assert adapter._forecast_cycle["last_exit"] == 0 and len(launch.started) == 1
    now[0] = hook.INTERVAL_SECONDS
    assert hook.tick(adapter, clock=clock, launch=launch) == "started" and len(launch.started) == 2
    # A failed child is treated the same way: recorded, then retried later.
    launch.started[1][2].code = 1
    now[0] += hook.INTERVAL_SECONDS
    assert hook.tick(adapter, clock=clock, launch=launch) == "started"
    assert adapter._forecast_cycle["last_exit"] == 1


def test_overdue_child_is_killed_without_waiting(adapter):
    launch, now = Launcher(), [0.0]
    clock = lambda: now[0]
    hook.tick(adapter, clock=clock, launch=launch)
    child = launch.started[0][2]
    now[0] = hook.CHILD_LIMIT_SECONDS
    assert hook.tick(adapter, clock=clock, launch=launch) == "running" and not child.killed
    now[0] = hook.CHILD_LIMIT_SECONDS + 1
    assert hook.tick(adapter, clock=clock, launch=launch) == "running" and child.killed
    child.code = -9
    assert hook.tick(adapter, clock=clock, launch=launch) == "started"
    assert hook.CHILD_DEADLINE_SECONDS < hook.CHILD_LIMIT_SECONDS


def test_endpoint_file_and_missing_signer_shape_the_command(adapter):
    adapter._forecast_cycle.update(endpoint_file="/etc/noah/archive", signer=None, documents=None)
    launch = Launcher()
    hook.tick(adapter, clock=lambda: 0.0, launch=launch)
    command, options, _ = launch.started[0]
    invocation = json.loads(options["env"][hook.INVOCATION_ENV])
    assert invocation["endpoint_file"] == "/etc/noah/archive"
    assert invocation["signer"] is None and invocation["documents"] is None
    assert "/etc/noah/archive" not in command and hook.ENDPOINT_ENV not in options["env"]


def test_a_failing_hook_is_reported_and_never_reaches_the_loop(adapter, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("cannot start")

    monkeypatch.setattr(hook.subprocess, "Popen", broken)
    reports = []
    assert runtime.run_forecast_cycle(adapter, reports.append) is None
    assert reports == ["[forecast] collection cycle was not started: OSError"]
    assert SECRET not in reports[0]

    def loud(message):
        raise RuntimeError("log is down")

    adapter._forecast_cycle["next"] = None
    assert runtime.run_forecast_cycle(adapter, loud) is None            # a failing report is dropped too
    adapter._forecast_cycle["next"] = None
    assert runtime.run_forecast_cycle(adapter) is None

    # The missing isolated interpreter is the same kind of failure.
    monkeypatch.undo()
    monkeypatch.setenv("NOAH_REPORT_PYTHON", "/nonexistent/python")
    adapter._forecast_cycle["next"] = None
    assert runtime.run_forecast_cycle(adapter, reports.append) is None and len(reports) == 2


def test_working_hook_returns_the_tick_state(adapter, monkeypatch):
    launch = Launcher()
    monkeypatch.setattr(hook.subprocess, "Popen", launch)
    assert runtime.run_forecast_cycle(adapter) == "started"
    assert runtime.run_forecast_cycle(adapter) == "running"


def test_loop_calls_the_hook_after_ordinary_publication_and_report_steps():
    source = (Path(hook.__file__).parent / "loop.py").read_text()
    weekly = source.index("publish_weekly(chain)")
    daily = source.index("publish_daily_supplements(chain)")
    forecast = source.index("run_forecast_cycle(chain, diagnostic)")
    tick = source.index("result = tick(") if "result = tick(" in source else 0
    assert tick < weekly < daily < forecast
    assert source.count("run_forecast_cycle(") == 1


def test_hook_module_holds_no_signing_or_key_loading():
    source = Path(hook.__file__).read_text()
    for word in ("Keypair", "sr25519", "signing_key", "key_file", "wallet", ".wait(", "communicate("):
        assert word not in source

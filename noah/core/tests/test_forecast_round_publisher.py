"""Exercise the opt-in assignment-only round signing path with synthetic keys."""

from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sr25519

from noah.core import forecast_round_publisher as publisher
from noah.core.report_publication import ReportPublicationRefused
from noah.core.tests.test_forecast_cycle_runtime import LANE
from noah.core.settings import Settings, SettingsError
from noah.reports.forecast_cycle import document_path, load_publication
from noah.reports.forecast_round_doc import build_round, verify_publication
from noah.reports.tests.test_schedule import schedule


class Worker:
    def __init__(self):
        self.future = Future()
        self.requests = []

    def submit(self, function, request):
        self.requests.append(request)
        return self.future


@pytest.fixture
def round_setup(tmp_path, monkeypatch):
    configuration = schedule()
    configuration.pop("reported_netuid")
    disposable_bytes = bytes([42]) * 32
    path = tmp_path / "assignment.seed"
    path.write_bytes(disposable_bytes)
    path.chmod(0o600)
    key = sr25519.pair_from_seed(disposable_bytes)[0].hex()
    configuration.update(schema="noah.weekly-assignment-template/2", effective_day=0,
                         assignment_signer_public_key=key, commitment_format="context-v1")
    root = tmp_path / "scores"
    root.mkdir()
    endpoints = {"primary": "ws://localhost:9901", "secondary": "ws://localhost:9902"}
    adapter = SimpleNamespace(_submitted_record_dir=str(root), _forecast_cycle={},
                              weekly_assignment_signing_key_file=str(path),
                              runner_chain=SimpleNamespace(endpoints=endpoints))
    now = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)
    day = now.date().isoformat()
    start = int(now.replace(hour=0).timestamp())
    anchor = configuration["day_anchor_ts"]
    adapter._report_forecast_transition = {
        "day_anchor_ts": anchor, "effective_day": (start - anchor) // 86400 + 14,
    }
    document = build_round(genesis_hash=configuration["genesis_hash"],
                           mining_netuid=configuration["mining_netuid"], round_date=day,
                           block_number=12000, block_hash="45" * 32, subnet_netuids=[0, 5, 6, 82],
                           block_timestamp_ms=publisher.snapshot_target_ms(configuration, day))
    worker = Worker()
    monkeypatch.setattr(publisher, "ThreadPoolExecutor", lambda **kwargs: worker)
    publisher.configure(adapter, configuration)
    return SimpleNamespace(adapter=adapter, worker=worker, now=now, day=day, root=root,
                           configuration=configuration, document=document, key=key)


def test_assignment_custody_signs_once_and_reuses_retained_bytes(round_setup, monkeypatch):
    r = round_setup
    publisher.tick(r.adapter, instant=r.now)
    assert len(r.worker.requests) == 1
    assert set(r.worker.requests[0]) == {"template", "day", "endpoints"}
    assert not document_path(r.root, r.day).exists()
    r.worker.future.set_result(r.document)
    publisher.tick(r.adapter, instant=r.now)
    signed = load_publication(r.root, r.day)
    assert verify_publication(signed, trusted_public_key=r.key) == r.document
    assert r.adapter._forecast_cycle["signer"] == r.key
    assert r.adapter._forecast_cycle["documents"] == str(document_path(r.root, r.day).parent)
    before = document_path(r.root, r.day).read_bytes()
    publisher.configure(r.adapter, r.configuration)
    monkeypatch.setattr(publisher, "signing_pair", lambda *args: pytest.fail("must not sign twice"))
    publisher.tick(r.adapter, instant=r.now)
    assert document_path(r.root, r.day).read_bytes() == before
    assert len(r.worker.requests) == 1


def test_publisher_does_not_start_before_first_round(round_setup):
    r = round_setup
    assert publisher.tick(r.adapter, instant=r.now - timedelta(days=1)) is None
    assert r.worker.requests == []
    assert not document_path(r.root, r.day).exists()



def test_result_for_previous_day_is_never_signed(round_setup, monkeypatch):
    r = round_setup
    publisher.tick(r.adapter, instant=r.now)
    r.worker.future.set_result(r.document)
    monkeypatch.setattr(publisher, "signing_pair", lambda *args: pytest.fail("must not sign a stale round"))
    publisher.tick(r.adapter, instant=r.now + timedelta(days=1))
    assert not document_path(r.root, r.day).exists()


def test_invalid_or_mismatched_document_cannot_reach_signer(round_setup, monkeypatch):
    r = round_setup
    publisher.tick(r.adapter, instant=r.now)
    r.worker.future.set_result(dict(r.document, genesis_hash="99" * 32))
    monkeypatch.setattr(publisher, "signing_pair", lambda *args: pytest.fail("must not sign a wrong chain"))
    with pytest.raises(ReportPublicationRefused, match="assignment authority"):
        publisher.tick(r.adapter, instant=r.now)
    assert not document_path(r.root, r.day).exists()


def test_settings_require_existing_assignment_custody():
    options = dict(LANE, NOAH_REPORT_GATE_ENABLED="true", NOAH_REPORT_GATE_POLICY="/etc/weekly.json",
                   NOAH_WEEKLY_ASSIGNMENTS="true", NOAH_WEEKLY_ASSIGNMENT_SIGNING_KEY_FILE="/etc/assignment.seed",
                   NOAH_FORECAST_PUBLISH_ROUNDS="true")
    assert Settings.from_mapping(options).forecast_publish_rounds is True
    for changes in ({"NOAH_WEEKLY_ASSIGNMENTS": "false"},
                    {"NOAH_WEEKLY_ASSIGNMENT_SIGNING_KEY_FILE": "relative.seed"},
                    {"NOAH_FORECAST_ROUND_SIGNER": "18" * 32, "NOAH_FORECAST_ROUND_DOCUMENTS": "/etc/external"}):
        with pytest.raises(SettingsError, match="weekly assignment signing"):
            Settings.from_mapping({**options, **changes})

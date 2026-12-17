"""Forecast publication and collection keep polling during blocked maintenance."""
from threading import Event
from types import SimpleNamespace

import pytest

from noah.core import forecast_dispatcher as dispatcher
from noah.core import report_runtime


def test_disabled_lane_starts_no_thread(monkeypatch):
    monkeypatch.setattr(dispatcher, 'Thread', lambda **kw: pytest.fail('disabled lane started work'))
    with dispatcher.running(SimpleNamespace(forecast_lane_enabled=False), lambda *a, **k: None):
        pass


def test_forecasts_continue_while_maintenance_is_blocked(monkeypatch):
    first, completed_round, maintenance_release = Event(), Event(), Event()
    calls = []
    monkeypatch.setattr(dispatcher, 'POLL_SECONDS', 0.01)
    def forecast(adapter, diagnostic):
        calls.append('poll')
        if len(calls) == 1:
            first.set()  # First poll starts the unsigned read.
        else:
            completed_round.set()  # Next poll can retain the finished round.
    monkeypatch.setattr(report_runtime, 'run_forecast_cycle', forecast)
    adapter = SimpleNamespace(forecast_lane_enabled=True)
    with dispatcher.running(adapter, lambda *a, **k: None):
        assert first.wait(2)
        # Simulate maintenance occupying the main loop; it cannot service a hook.
        assert not maintenance_release.is_set()
        assert completed_round.wait(2)
        assert adapter._forecast_dispatcher.thread.is_alive()
        maintenance_release.set()
    assert not adapter._forecast_dispatcher.thread.is_alive()


def test_failed_poll_does_not_stop_the_next_poll_or_main_work(monkeypatch):
    recovered = Event()
    calls = []
    messages = []
    monkeypatch.setattr(dispatcher, 'POLL_SECONDS', 0.01)
    def forecast(adapter, diagnostic):
        calls.append('poll')
        if len(calls) == 1:
            raise RuntimeError('private provider detail must not be logged')
        recovered.set()
    monkeypatch.setattr(report_runtime, 'run_forecast_cycle', forecast)
    with dispatcher.running(SimpleNamespace(forecast_lane_enabled=True),
                            lambda m, **kw: messages.append(m)):
        assert recovered.wait(2)
    assert any('RuntimeError' in m for m in messages)
    assert all('private provider detail' not in m for m in messages)


def test_only_one_dispatcher_can_own_an_adapter(monkeypatch):
    monkeypatch.setattr(report_runtime, 'run_forecast_cycle', lambda *a: None)
    adapter = SimpleNamespace(forecast_lane_enabled=True)
    with dispatcher.running(adapter, lambda *a, **k: None):
        with pytest.raises(RuntimeError, match='already running'):
            with dispatcher.running(adapter, lambda *a, **k: None):
                pass

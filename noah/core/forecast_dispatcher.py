"""Poll the enabled forecast lane independently of scoring and maintenance."""

from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Event, Thread

POLL_SECONDS = 30


class Dispatcher:
    def __init__(self, adapter, diagnostic):
        self.adapter = adapter
        self.diagnostic = diagnostic
        self.stopping = Event()
        self.poll_count = 0
        self.last_poll_utc = None
        self.last_error_type = None
        self.thread = Thread(target=self._run, name="noah-forecast-dispatcher", daemon=True)

    def _report(self, message, severity="info"):
        try:
            self.diagnostic(message, severity=severity)
        except Exception:
            pass

    def _run(self):
        from .report_runtime import run_forecast_cycle

        self._report("[forecast] independent dispatcher started; poll_seconds=30")
        while not self.stopping.is_set():
            try:
                run_forecast_cycle(self.adapter, self.diagnostic)
                self.last_error_type = None
            except Exception as error:
                self.last_error_type = type(error).__name__
                self._report(f"[forecast] dispatcher poll failed ({self.last_error_type})", "error")
            self.poll_count += 1
            self.last_poll_utc = datetime.now(timezone.utc).isoformat()
            self.stopping.wait(POLL_SECONDS)

    def stop(self):
        self.stopping.set()
        self.thread.join(timeout=1)


@contextmanager
def running(adapter, diagnostic):
    """Start only in the live runner, never during configuration or preflight.

    This dispatcher is the sole caller of the forecast hook. Its existing
    unsigned worker, assignment-only signer, immutable retention and collector
    locks remain unchanged. Maintenance cannot postpone a poll.
    """
    if getattr(adapter, "forecast_lane_enabled", False) is not True:
        yield
        return
    previous = getattr(adapter, "_forecast_dispatcher", None)
    if previous is not None and previous.thread.is_alive():
        raise RuntimeError("forecast dispatcher already running")
    dispatcher = Dispatcher(adapter, diagnostic)
    adapter._forecast_dispatcher = dispatcher
    dispatcher.thread.start()
    try:
        yield
    finally:
        dispatcher.stop()

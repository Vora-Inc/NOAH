"""Two isolated collectors, with one atomic invocation budget and deadline.

Only fixed status codes cross IPC. SDK objects and endpoint-bearing exceptions
stay in their owning process. Fork precedes all provider socket creation.
"""
import json
import multiprocessing
from multiprocessing.connection import wait

from .budget import ProviderBudget
from .common import ReportError

FAILURES = {
    'report invocation time budget exceeded': 'deadline',
    'report read request or call budget refused': 'calls',
    'report invocation response byte budget exceeded': 'response_bytes',
    'report invocation retained byte budget exceeded': 'retained_bytes',
    'report shared budget lock unavailable': 'budget_lock',
}


class ProcessProviderBudget(ProviderBudget):
    def __init__(self, **kwargs):
        self.context = multiprocessing.get_context('fork')
        self._counts = self.context.RawArray('Q', 3)
        self._lock = self.context.Lock()
        super().__init__(**kwargs)

    calls = property(lambda self: self._counts[0], lambda self, value: self._counts.__setitem__(0, value))
    bytes = property(lambda self: self._counts[1], lambda self, value: self._counts.__setitem__(1, value))
    retained = property(lambda self: self._counts[2], lambda self, value: self._counts.__setitem__(2, value))

    def _account(self, method, value):
        if not self._lock.acquire(timeout=min(1, self.remaining())):
            raise ReportError('report shared budget lock unavailable')
        try:
            return method(value)
        finally:
            self._lock.release()

    def request(self, payload):
        return self._account(super().request, payload)

    def response(self, raw):
        return self._account(super().response, raw)

    def retain(self, size):
        return self._account(super().retain, size)


def _collect(operation, source, budget, channel):
    status = {'ok': False, 'reason': 'collection'}
    try:
        operation(source)
        budget.remaining()
        budget.close()
        status = {'ok': True}
    except BaseException as error:
        # Never serialize endpoint URLs, RPC replies, tracebacks or SDK objects.
        try:
            from .availability import availability_reason
            available = availability_reason(error) if isinstance(error, Exception) else None
        except Exception:
            available = None
        if isinstance(error, TimeoutError):
            status['reason'] = 'timeout'
        elif isinstance(error, ReportError) and str(error) in FAILURES:
            status['reason'] = FAILURES[str(error)]
        elif available is not None:
            # Closed codes only: a reader outage stays distinguishable from evidence.
            status['reason'] = available
        elif isinstance(error, ReportError):
            status['reason'] = 'collection'
    try:
        channel.send_bytes(json.dumps(status).encode('ascii'))
    finally:
        channel.close()


def collect_parallel(sources, operation, budget):
    if not isinstance(budget, ProcessProviderBudget) or len(sources) != 2:
        raise ReportError('parallel readers require two sources and a shared process budget')
    if budget.connections or budget.transports:
        raise ReportError('parallel readers must start before provider connections')
    workers, channels = [], []
    try:
        for source in sources:
            receive, send = budget.context.Pipe(duplex=False)
            channels.append(receive)
            worker = budget.context.Process(target=_collect, args=(operation, source, budget, send), daemon=True)
            try:
                worker.start()
            finally:
                send.close()
            workers.append(worker)
        pending = set(channels)
        while pending:
            ready = wait(pending, timeout=budget.remaining())
            if not ready:
                budget.remaining()
                raise ReportError('parallel report collection timed out')
            for channel in ready:
                try:
                    raw = channel.recv_bytes(4096)
                except (EOFError, OSError) as error:
                    raise ReportError('parallel report worker status unavailable') from error
                if raw != b'{"ok": true}':
                    reason = next((name for name in {*FAILURES.values(), 'timeout', 'connection', 'rate_limit', 'collection'}
                        if raw == json.dumps({'ok': False, 'reason': name}).encode('ascii')), 'invalid_status')
                    raise ReportError(f'parallel report reader failed: {reason}')
                pending.remove(channel)
        for worker in workers:
            worker.join(timeout=min(1, budget.remaining()))
            if worker.exitcode != 0:
                raise ReportError('parallel report worker did not exit cleanly')
        budget.remaining()
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
        for worker in workers:
            worker.join(timeout=1)
            if worker.is_alive():
                worker.kill()
                worker.join(timeout=1)
        for channel in channels:
            channel.close()

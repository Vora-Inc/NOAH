"""Transport-only daily ingestion retries never authorize a second send."""
import json
import pytest
from ...chain.live import ChainUnavailable,LiveRunnerChain,ReadTransportUnavailable,_temporary_transport_failure
from ...chain.sources import SourceDisagreement
from ..loop import _read_retry_waiting,read_state,run_forever
from .test_day_readiness import scenario,profile,CLOSE,SETTLE
from .test_automatic_null_day_close import GENESIS,make_adapter
from .test_proxy_route import VALIDATOR


@pytest.fixture(autouse=True)
def no_real_transport_wait(monkeypatch):
    # Exercise retry budgets without adding real network backoff to local tests.
    monkeypatch.setattr('noah.chain.live._pause', lambda seconds: None)


def fail(error):raise error

def transient_read():
    return LiveRunnerChain(object(),netuid=2,endpoint='https://synthetic.invalid')._ask(
        'final block events',lambda:fail(ConnectionRefusedError('reader unavailable')))


def install_outage(s,monkeypatch):
    original=s.adapter.read;calls=[]
    def read(height):
        calls.append(height)
        if len(calls)==1:return transient_read()
        return original(height)
    monkeypatch.setattr(s.adapter,'read',read)
    monkeypatch.setattr('noah.core.loop.time.time',lambda:1_800_000_000+s.clock[0])
    return calls


def test_same_day_height_survives_outage_then_publishes_once(scenario,monkeypatch):
    s=scenario;s.step(CLOSE-1,0);pending=dict(s.cache['pending'])
    calls=install_outage(s,monkeypatch)
    assert s.step(CLOSE+SETTLE,300).outcome=='day_catchup_pending'
    state=read_state(s.path/'loop.json')
    assert state['day_catchup_pending']==pending and pending['height'] not in state['refused_heights']
    assert s.cache['pending']==pending and not s.ledger.calls
    s.step(CLOSE+SETTLE,599);assert len(calls)==1
    assert s.step(CLOSE+SETTLE,600).outcome=='published'
    assert calls==[pending['height'],pending['height']] and len(s.ledger.calls)==1
    receipt=json.loads((s.path/'scores/day-0.submitted.json').read_text())
    assert receipt['height']==pending['height'] and receipt['applied_weights_readback']['confirmed']


def test_restart_respects_durable_cooldown(scenario,monkeypatch):
    s=scenario;s.step(CLOSE-1,0);install_outage(s,monkeypatch);s.step(CLOSE+SETTLE,300)
    for clock,expected in ((599,0),(600,1)):
        s.clock[0]=clock
        run_forever(make_adapter(s.path,s.ledger),settle_blocks=SETTLE,state_path=s.path/'loop.json',lock_path=s.path/'loop.lock',identity=f'{GENESIS}/2/{VALIDATOR}',iterations=1)
        assert len(s.ledger.calls)==expected


@pytest.mark.parametrize('error',[ChainUnavailable('malformed events'),SourceDisagreement('different hashes'),ValueError('decoder defect')])
def test_bad_data_is_still_terminal(scenario,monkeypatch,error):
    s=scenario;s.step(CLOSE-1,0)
    monkeypatch.setattr(s.adapter,'read',lambda height:fail(error))
    assert s.step(CLOSE+SETTLE,300).outcome=='day_catchup_abandoned'
    assert not s.ledger.calls and s.cache['pending'] is None


def test_same_transport_failure_after_send_is_not_ingestion_retry(scenario):
    s=scenario;s.step(CLOSE-1,0)
    s.ledger.after_send=lambda _:fail(ReadTransportUnavailable('confirmation unavailable'))
    assert s.step(CLOSE+SETTLE,300).outcome=='day_catchup_abandoned'
    assert len(s.ledger.calls)==1 and (s.path/'intent.json').exists()
    assert 'day_catchup_read_retry' not in read_state(s.path/'loop.json')
    run_forever(make_adapter(s.path,s.ledger),settle_blocks=SETTLE,state_path=s.path/'loop.json',lock_path=s.path/'loop.lock',identity=f'{GENESIS}/2/{VALIDATOR}',iterations=1)
    assert len(s.ledger.calls)==1


def test_clock_jump_does_not_bypass_live_monotonic_delay(monkeypatch):
    pending={'day':1,'height':100};retry={**pending,'failed_at':1000,'not_before':1300};cache={'read_retry':retry}
    wall=[1100];mono=[50]
    monkeypatch.setattr('noah.core.loop.time.time',lambda:wall[0]);monkeypatch.setattr('noah.core.loop.time.monotonic',lambda:mono[0])
    assert _read_retry_waiting(cache,pending)
    wall[0]=99999;mono[0]=249;assert _read_retry_waiting(cache,pending)
    mono[0]=250;assert not _read_retry_waiting(cache,pending)
    cache={'read_retry':retry};wall[0]=1;mono[0]=0;assert _read_retry_waiting(cache,pending)
    mono[0]=300;assert not _read_retry_waiting(cache,pending)


def test_malformed_retry_metadata_is_not_discarded_to_bypass_delay(tmp_path):
    path=tmp_path/'loop.json';path.write_text(json.dumps({'phase':'day_catchup_read_wait','day_catchup_pending':{'day':1,'height':100},'day_catchup_read_retry':{'day':2,'height':100,'failed_at':1000,'not_before':1300}}))
    from ..publish_intent import PublicationStatusUnknown
    with pytest.raises(PublicationStatusUnknown):read_state(path)


@pytest.mark.parametrize('error',[ConnectionRefusedError(),ConnectionResetError(),TimeoutError()])
def test_transport_types_are_recognized(error):
    assert _temporary_transport_failure(error)


def test_sdk_bridge_contract_is_exact():
    from async_substrate_interface.errors import SubstrateRequestException,MaxRetriesExceeded
    assert _temporary_transport_failure(SubstrateRequestException('Independent archive unavailable'))
    assert _temporary_transport_failure(SubstrateRequestException({'code':-32098,'message':'Independent archive unavailable'}))
    assert _temporary_transport_failure(MaxRetriesExceeded('Max retries reached.'))
    for bad in (MaxRetriesExceeded(),MaxRetriesExceeded('exhausted'),ValueError('Independent archive unavailable'),SubstrateRequestException('Independent archive unavailable extra'),SubstrateRequestException({'code':-32000,'message':'Independent archive unavailable'}),SubstrateRequestException('Block not found'),OSError(13,'permission denied')):
        assert not _temporary_transport_failure(bad)


@pytest.mark.parametrize('reply',['Independent archive unavailable',
    {'code':-32098,'message':'Independent archive unavailable'}])
def test_shared_reader_retries_only_exact_sdk_transport_contract(monkeypatch,reply):
    from async_substrate_interface.errors import SubstrateRequestException
    from ...chain import live
    waits=[];asked=[];monkeypatch.setattr(live,'_pause',waits.append)
    driver=LiveRunnerChain(object(),netuid=2,endpoint='https://synthetic.invalid')
    def read():
        asked.append(True)
        if len(asked)==1:raise SubstrateRequestException(reply)
        return 42
    assert driver._ask('fixed historical query',read)==42
    assert len(asked)==2 and waits==[1]


def test_shared_reader_does_not_retry_other_sdk_errors(monkeypatch):
    from async_substrate_interface.errors import SubstrateRequestException
    from ...chain import live
    waits=[];asked=[];monkeypatch.setattr(live,'_pause',waits.append)
    driver=LiveRunnerChain(object(),netuid=2,endpoint='https://synthetic.invalid')
    def read():
        asked.append(True);raise SubstrateRequestException('Block not found')
    with pytest.raises(ChainUnavailable):driver._ask('fixed historical query',read)
    assert len(asked)==1 and waits==[]


def test_unknown_day_preserves_original_height_across_restart(scenario,monkeypatch):
    s=scenario;install_outage(s,monkeypatch)
    monkeypatch.setattr(s.adapter,'scoring_day_at',lambda height:fail(ReadTransportUnavailable('timestamp unavailable')))
    assert s.step(CLOSE+SETTLE,300).outcome=='day_catchup_pending'
    state=read_state(s.path/'loop.json');retry=state['day_catchup_read_retry']
    assert retry['day'] is None and state.get('day_catchup_pending') is None
    target=retry['height'];s.ledger.block=CLOSE+SETTLE+360;s.clock[0]=599
    run_forever(make_adapter(s.path,s.ledger),settle_blocks=SETTLE,state_path=s.path/'loop.json',lock_path=s.path/'loop.lock',identity=f'{GENESIS}/2/{VALIDATOR}',iterations=1)
    assert not s.ledger.calls
    s.clock[0]=600
    run_forever(make_adapter(s.path,s.ledger),settle_blocks=SETTLE,state_path=s.path/'loop.json',lock_path=s.path/'loop.lock',identity=f'{GENESIS}/2/{VALIDATOR}',iterations=1)
    assert len(s.ledger.calls)==1
    assert json.loads((s.path/'scores/day-0.submitted.json').read_text())['height']==target


def test_new_period_does_not_bypass_transport_cooldown(scenario,monkeypatch):
    s=scenario;s.step(CLOSE-1,0);calls=install_outage(s,monkeypatch)
    s.step(CLOSE+SETTLE,300)
    s.step(CLOSE+SETTLE+360,599)
    assert len(calls)==1 and not s.ledger.calls
    assert s.step(CLOSE+SETTLE+360,600).outcome=='published'
    assert len(s.ledger.calls)==1


def test_repeated_outage_rearms_original_day_cooldown(scenario, monkeypatch):
    s = scenario
    s.step(CLOSE - 1, 0)
    pending = dict(s.cache['pending'])
    original = s.adapter.read
    calls = []

    def read(height):
        calls.append(height)
        if len(calls) <= 2:
            return transient_read()
        return original(height)

    monkeypatch.setattr(s.adapter, 'read', read)
    monkeypatch.setattr('noah.core.loop.time.time', lambda: 1_800_000_000 + s.clock[0])
    for clock in (300, 600):
        assert s.step(CLOSE + SETTLE, clock).outcome == 'day_catchup_pending'
        assert s.cache['pending'] == pending
        state = read_state(s.path / 'loop.json')
        assert state['day_catchup_read_retry']['not_before'] == 1_800_000_000 + clock + 300
        assert pending['height'] not in state['refused_heights']
    s.step(CLOSE + SETTLE, 899)
    assert len(calls) == 2 and not s.ledger.calls
    assert s.step(CLOSE + SETTLE, 900).outcome == 'published'
    assert calls == [pending['height']] * 3 and len(s.ledger.calls) == 1


def test_short_day_zero_cannot_bypass_retry_cooldown(tmp_path, monkeypatch):
    from .test_loop import DayZeroAwareChain, DAY_ZERO_LAST_BLOCK, DAY_ZERO_TICK

    class ShortDay(DayZeroAwareChain):
        def scoring_day_at(self, height):
            return height * DAY_ZERO_TICK // 86400

        def read(self, height):
            calls.append(height)
            if len(calls) == 1:
                return transient_read()
            return super().read(height)

    chain = ShortDay(head=400, settle_blocks=1)
    calls = []
    clock = [300]
    monkeypatch.setattr('noah.core.loop.time.time', lambda: 1_800_000_000 + clock[0])
    monkeypatch.setattr('noah.core.loop.time.monotonic', lambda: clock[0])
    for now, expected in ((300, 1), (301, 1), (599, 1), (600, 2)):
        clock[0] = now
        run_forever(chain, settle_blocks=1, state_path=tmp_path/'loop.json',
                    lock_path=tmp_path/'loop.lock', iterations=1)
        assert len(calls) == expected
    assert calls == [DAY_ZERO_LAST_BLOCK, DAY_ZERO_LAST_BLOCK]
    assert len(chain.publish_calls) == 1


@pytest.mark.parametrize('restart', [False, True])
def test_prior_publication_read_outage_preserves_original_day(scenario, monkeypatch, restart):
    s = scenario
    s.step(CLOSE - 1, 0)
    pending = dict(s.cache['pending'])
    original = s.adapter.already_published
    calls = []
    def checked(height):
        calls.append(height)
        if len(calls) == 1:
            raise ReadTransportUnavailable('prior publication read unavailable')
        return original(height)
    monkeypatch.setattr(s.adapter, 'already_published', checked)
    monkeypatch.setattr('noah.core.loop.time.time', lambda: 1_800_000_000 + s.clock[0])
    assert s.step(CLOSE + SETTLE, 300).outcome == 'day_catchup_pending'
    state = read_state(s.path / 'loop.json')
    assert state['day_catchup_pending'] == pending
    assert pending['height'] not in state['refused_heights']
    assert not s.ledger.calls and not list((s.path / 'scores').glob('*.calculation.json'))
    if restart:
        for now, sends in ((599, 0), (600, 1)):
            s.clock[0] = now
            run_forever(make_adapter(s.path, s.ledger), settle_blocks=SETTLE,
                        state_path=s.path/'loop.json', lock_path=s.path/'loop.lock',
                        identity=f'{GENESIS}/2/{VALIDATOR}', iterations=1)
            assert len(s.ledger.calls) == sends
    else:
        s.step(CLOSE + SETTLE, 599)
        assert len(calls) == 1 and not s.ledger.calls
        assert s.step(CLOSE + SETTLE, 600).outcome == 'published'
        assert calls == [pending['height']] * 2
    receipt = json.loads((s.path/'scores/day-0.submitted.json').read_text())
    assert receipt['height'] == pending['height'] and len(s.ledger.calls) == 1


def test_prior_publication_disagreement_is_not_retryable(scenario, monkeypatch):
    s = scenario
    s.step(CLOSE - 1, 0)
    monkeypatch.setattr(s.adapter, 'already_published',
                        lambda height: fail(SourceDisagreement('different prior publication evidence')))
    assert s.step(CLOSE + SETTLE, 300).outcome == 'day_catchup_abandoned'
    assert 'day_catchup_read_retry' not in read_state(s.path/'loop.json')
    assert not s.ledger.calls


def test_prior_check_transport_failure_preserves_unresolved_intent(scenario, monkeypatch):
    s = scenario
    s.step(CLOSE - 1, 0)
    s.ledger.after_send = lambda _: fail(ReadTransportUnavailable('confirmation unavailable'))
    assert s.step(CLOSE + SETTLE, 300).outcome == 'day_catchup_abandoned'
    intent = s.path/'intent.json'
    before = intent.read_bytes()
    from ..period import run_period, IngestionTemporarilyUnavailable
    monkeypatch.setattr(s.adapter, 'already_published',
                        lambda height: fail(ReadTransportUnavailable('reconciliation unavailable')))
    with pytest.raises(IngestionTemporarilyUnavailable):
        run_period(s.adapter)
    assert intent.read_bytes() == before and len(s.ledger.calls) == 1
    # The real check still reconciles the existing intent; it cannot send anew.
    run_forever(make_adapter(s.path, s.ledger), settle_blocks=SETTLE,
                state_path=s.path/'loop.json', lock_path=s.path/'loop.lock',
                identity=f'{GENESIS}/2/{VALIDATOR}', iterations=1)
    assert len(s.ledger.calls) == 1

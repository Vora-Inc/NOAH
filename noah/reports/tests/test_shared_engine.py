"""Reader-separated raw-input sharing; no cached engine or verdict authority."""
import copy
from types import SimpleNamespace
import pytest
from noah.reports.shared_engine import SharedEngineSource, SharedReplaySource
from noah.reports.backing.source import ReplayError
from noah.reports.backing.rpc import Receipt, result_sha256
from noah.reports.budget import ProviderBudget
from noah.reports.common import ReportError
from noah.reports import shared_streams as streams
PIN='0x'+'a'*64


@pytest.mark.parametrize('remaining,delay,succeeds', [(600, 35, True), (20, 35, False)])
def test_shared_rpc_waits_for_bounded_gateway_recovery_without_renewing_deadline(
        monkeypatch, remaining, delay, succeeds):
    from noah.reports.backing import rpc
    import json
    import websockets.sync.client
    clock = [0.0]
    budget = ProviderBudget(seconds=remaining, clock=lambda: clock[0])
    observed = []
    class Socket:
        def send(self, raw):
            self.request = json.loads(raw)
        def recv(self, *, timeout):
            observed.append(timeout)
            clock[0] += min(timeout, delay)
            if timeout < delay:
                raise TimeoutError('bounded test response unavailable')
            return json.dumps({'jsonrpc': '2.0', 'id': self.request['id'], 'result': '0x0000'})
        def close(self):
            pass
    monkeypatch.setattr(websockets.sync.client, 'connect', lambda *a, **kw: Socket())
    monkeypatch.setattr(rpc.time, 'sleep', lambda seconds: None)
    source = SharedEngineSource('ws://unused.invalid', 'reader_a', PIN, budget)
    source.begin_round()
    if succeeds:
        assert source.call('state_call', ['StakeInfoRuntimeApi_get_coldkey_lock', '0x0000', PIN]) == '0x0000'
        assert observed == [60]
        assert budget.calls == 1 and len(source.shared_receipts) == 1
    else:
        with pytest.raises(TimeoutError):
            source.call('state_call', ['StakeInfoRuntimeApi_get_coldkey_lock', '0x0000', PIN])
        assert observed == [20]
        assert not source.shared_receipts
    assert budget.deadline == remaining
    assert rpc.RPC_TIMEOUT_S == 30  # Legacy and standalone report timeout is unchanged.


def receipt(method='state_getStorage',params=None,result=None):
    params=['0xab',PIN] if params is None else params
    result={'value':[1]} if result is None else result
    sha,size=result_sha256(result)
    return Receipt(method,params,result,1,0,sha,size,'reader_a')


def live(value=None):
    budget=ProviderBudget();source=SharedEngineSource('ws://unused.invalid','reader_a',PIN,budget)
    source.begin_round()
    def call(method,params):
        row=receipt(method,params,copy.deepcopy(value));source.client.receipts.append(row);return row.result
    source.client.call=call
    return source,budget


def test_first_result_hit_and_replay_are_isolated_and_charged_once():
    source,budget=live()
    first=source.call('state_getStorage',['0xab',PIN]);charged=budget.retained
    first['value'].append(2)
    assert source.call('state_getStorage',['0xab',PIN])=={'value':[1]}
    assert budget.retained==charged>0 and len(source.shared_receipts)==1
    replay=SharedReplaySource([source.shared_receipts[0].to_json()],PIN)
    a=replay.for_round([]);a.call('state_getStorage',['0xab',PIN])['value'].append(3)
    assert replay.for_round([]).call('state_getStorage',['0xab',PIN])=={'value':[1]}


def test_readers_never_share_cache_or_budget_failure():
    a,_=live({'reader':'a'});b,_=live({'reader':'b'})
    assert a.call('state_getStorage',['0xab',PIN])!=b.call('state_getStorage',['0xab',PIN])
    failure=ReportError('original failure')
    def refuse():raise failure
    a.budget.connections=[SimpleNamespace(check_failure=refuse)]
    with pytest.raises(ReportError) as caught:a.call('state_getStorage',['0xab',PIN])
    assert caught.value is failure


@pytest.mark.parametrize('method,params',[('chain_getFinalizedHead',[]),('state_getMetadata',[]),('state_getStorage',['0xab','0x'+'b'*64]),('state_getKeysPaged',['0xab',1000,PIN])])
def test_common_engine_requires_exact_immutable_snapshot(method,params):
    with pytest.raises(ReplayError):SharedReplaySource([receipt(method,params).to_json()],PIN)


def test_missing_conflicting_and_round_misplaced_raw_inputs_refuse():
    row=receipt().to_json();changed=receipt(result={'value':[2]}).to_json()
    with pytest.raises(ReplayError):SharedReplaySource([row,changed],PIN)
    source=SharedReplaySource([row],PIN)
    with pytest.raises(ReplayError):source.for_round([row])
    with pytest.raises(ReplayError):source.for_round([]).call('state_getStorage',['0xcd',PIN])


def test_global_retention_limit_is_not_bypassed():
    source,budget=live();budget.retained=budget.retained_limit
    with pytest.raises(ReportError,match='retained'):source.call('state_getStorage',['0xab',PIN])
    assert not source.shared_receipts


def test_shared_inventory_outlives_single_report_budget_with_identical_replay(monkeypatch):
    import json
    from noah.reports.backing import reads
    from noah.reports.backing.keys import hex_encode, alpha_v2_prefix
    from noah.reports.tests.fakes import alpha_storage_key
    from noah.reports.backing.rpc import RpcClient, RunFailure
    clock = [0.0]
    budget = ProviderBudget(seconds=600, clock=lambda: clock[0])
    key_hexes = sorted(hex_encode(alpha_storage_key(hot, cold, 82))
                  for hot, cold in [(b'h'*32, b'c'*32), (b'i'*32, b'd'*32)])
    monkeypatch.setattr(reads, 'KEY_PAGE_SIZE', 1)
    prefix = hex_encode(alpha_v2_prefix())
    def transport(endpoint, payload, timeout):
        budget.request(payload)
        assert payload['method'] == 'state_getKeysPaged'
        assert payload['params'][0:2] == [prefix, 1] and payload['params'][-1] == PIN
        resume_cursor = payload['params'][2]
        key_page = [key_hex for key_hex in key_hexes if resume_cursor is None or key_hex > resume_cursor][:1]
        clock[0] += 100
        reply = {'jsonrpc': '2.0', 'id': payload['id'], 'result': key_page}
        budget.response(json.dumps(reply))
        return reply
    budget.transport = transport
    short_target = RpcClient(['ws://unused.invalid'], PIN, transport,
                             run_budget_s=180, clock=lambda: clock[0])
    source = SharedEngineSource('ws://unused.invalid', 'reader_a', PIN, budget)
    source.begin_round()
    actual = source.alpha_inventory(82)
    assert clock[0] == 300 and budget.calls == 3
    assert actual == SharedReplaySource([row.to_json() for row in source.shared_receipts], PIN).alpha_inventory(82)
    with pytest.raises(RunFailure, match='run_budget_exceeded'):
        short_target.call('state_getKeysPaged', [prefix, 1, None, PIN])
    assert budget.calls == 3
    clock[0] = 601
    with pytest.raises(ReportError, match='time budget'):
        source.alpha_inventory(82)
    assert budget.calls == 3


def test_new_target_does_not_replenish_shared_invocation_deadline():
    clock = [0.0]
    budget = ProviderBudget(seconds=600, clock=lambda: clock[0])
    source = SharedEngineSource('ws://unused.invalid', 'reader_a', PIN, budget)
    source.begin_round()
    assert source.client.deadline == 600
    clock[0] = 240
    source.begin_round()
    assert source.client.deadline == 600 and budget.deadline == 600
    clock[0] = 601
    with pytest.raises(ReportError, match='time budget'):
        source.begin_round()


def test_chunk_sequence_and_stream_bounds(tmp_path,monkeypatch):
    monkeypatch.setattr(streams,'CHUNK_BYTES',16)
    rows=[{'n':i} for i in range(5)]
    streams.write(tmp_path,'engine',rows)
    assert len(streams.paths(tmp_path,'engine'))==3 and streams.load(tmp_path,'engine')==rows
    (tmp_path/'engine-0001.jsonl.gz').unlink()
    with pytest.raises(ReportError,match='noncontiguous'):streams.load(tmp_path,'engine')


@pytest.mark.parametrize('kind', ['responses', 'engine'])
def test_configured_stream_capacity_exceeds_old_boundary_and_stays_bounded(tmp_path, monkeypatch, kind):
    # Exercise the real file-count bound without allocating gigabytes of evidence.
    assert streams.CHUNK_BYTES == 32 * 1024**2
    assert streams.MAX_CHUNKS == 128
    monkeypatch.setattr(streams, 'CHUNK_BYTES', 10)
    rows = [{'n': i} for i in range(streams.MAX_CHUNKS)]
    # Each row fits individually; no pair fits a chunk.
    streams.write(tmp_path, kind, rows)
    assert len(streams.paths(tmp_path, kind)) == 128
    assert streams.load(tmp_path, kind) == rows
    overflow = tmp_path / 'overflow'
    overflow.mkdir()
    with pytest.raises(ReportError, match='chunk count exceeds bound'):
        streams.write(overflow, kind, rows + [{'n': 128}])
    # A surplus contiguous file is rejected by the independent replay reader too.
    import shutil
    shutil.copyfile(tmp_path / f'{kind}-0000.jsonl.gz', tmp_path / f'{kind}-0128.jsonl.gz')
    with pytest.raises(ReportError, match='missing or noncontiguous'):
        streams.load(tmp_path, kind)


def test_chunk_count_and_rehashed_expansion_bound(tmp_path,monkeypatch):
    import gzip,json
    monkeypatch.setattr(streams,'CHUNK_BYTES',8);monkeypatch.setattr(streams,'MAX_CHUNKS',1)
    with pytest.raises(ReportError,match='count'):streams.write(tmp_path,'responses',[{'n':1},{'n':2}])
    p=tmp_path/'engine-0000.jsonl.gz';p.write_bytes(gzip.compress(b'{"large":"xxxxxxxx"}\n'))
    with pytest.raises(ReportError,match='expansion'):streams.load(tmp_path,'engine')


def test_events_only_for_requested_mining_netuid_or_unknown_shape():
    from noah.reports.backing.collector import _body_has_commitment
    def block(args):
        return {'extrinsics':[SimpleNamespace(value={'call':{'call_module':'Commitments',
            'call_function':'set_commitment','call_args':args}})]}
    assert not _body_has_commitment(block({'netuid':83}),82)
    assert _body_has_commitment(block({'netuid':82}),82)
    assert _body_has_commitment(block({'netuid':'82'}),82)
    assert _body_has_commitment(block([]),82)
    assert _body_has_commitment(block({'netuid':83}))  # Historical behavior.
    nested={'extrinsics':[SimpleNamespace(value={'call':{'call_args':[{'name':'call','value':
        block({'netuid':82})['extrinsics'][0].value['call']}]}})]}
    assert _body_has_commitment(nested,82)


def test_indexed_alpha_matches_each_original_target_and_refuses_missing_page():
    from noah.reports.backing.reads import Reader
    from noah.reports.tests.fakes import alpha_storage_key
    from noah.reports.backing.keys import hex_encode,alpha_v2_prefix
    keys=[hex_encode(alpha_storage_key(b'h'*32,b'c'*32,82)),
          hex_encode(alpha_storage_key(b'i'*32,b'c'*32,82)),
          hex_encode(alpha_storage_key(b'j'*32,b'd'*32,83))]
    params=[hex_encode(alpha_v2_prefix()),1000,None,PIN]
    keys.sort()
    rows=[receipt('state_getKeysPaged',params,keys).to_json()]
    common=SharedReplaySource(rows,PIN)
    class Plain:
        def call(self,method,actual):assert actual==params;return copy.deepcopy(keys)
    for netuid in (82,83,84):
        old=Reader(Plain(),PIN);new=Reader(common.for_round([]),PIN)
        assert old.discover_coldkeys(netuid)==new.discover_coldkeys(netuid)
        assert (old.page_count,old.position_count)==(new.page_count,new.position_count)
    with pytest.raises(ReplayError):Reader(SharedReplaySource([],PIN).for_round([]),PIN).discover_coldkeys(82)


def test_package3_capacity_is_selected_only_for_compatible_weekly_requests():
    from noah.reports.adjudication import budget_for_request,LIMITS,SHARED_LIMITS
    from noah.reports.tests.test_shared_window import MultiRawChain
    request=MultiRawChain().request()
    budget=budget_for_request(request)
    assert budget.total_limit==budget.retained_limit==3840*1024**2
    assert 7190 < budget.remaining() <= 7200
    assert (budget.max_calls,budget.response_limit)==(200000,8*1024**2)
    request.pop('assignments')
    assert budget_for_request(request).total_limit==256*1024**2
    assert (LIMITS.total_bytes,LIMITS.total_expanded_bytes)==(256*1024**2,512*1024**2)
    assert (SHARED_LIMITS.total_bytes,SHARED_LIMITS.total_expanded_bytes)==(1536*1024**2,3840*1024**2)


@pytest.mark.parametrize('kind',['cycle','order','oversize','foreign'])
def test_shared_alpha_inventory_refuses_nonprogressing_or_malformed_pages(kind,monkeypatch):
    from noah.reports.backing import reads
    from noah.reports.backing.rpc import RunFailure
    from noah.reports.backing.keys import hex_encode,alpha_v2_prefix
    monkeypatch.setattr(reads,'KEY_PAGE_SIZE',2)
    prefix=hex_encode(alpha_v2_prefix())
    pages=iter([[prefix+'01',prefix+'02'],[prefix+'01',prefix+'02']] if kind=='cycle' else
        [[prefix+'02',prefix+'01']] if kind=='order' else
        [[prefix+'01',prefix+'02',prefix+'03']] if kind=='oversize' else [['0xwrong']])
    source=SimpleNamespace(call=lambda *_:next(pages))
    with pytest.raises(RunFailure):reads.alpha_inventory(source,PIN)

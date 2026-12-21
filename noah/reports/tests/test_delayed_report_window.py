"""Resource-bound extension preserves frozen evaluation and proof semantics."""
import copy
from types import SimpleNamespace
import pytest
from noah.reports.adjudication_contract import MAX_REPORT_WINDOW_BLOCKS,validate_request
from noah.reports.adjudication import _expected_members,budget_for_request,SHARED_LIMITS,ANCESTRY_LIMIT
from noah.reports.shared_window import expected_members,window_binding,eligible
from noah.reports.identity_shapes import validate_shared_window
from noah.reports.tests.test_shared_window import MultiRawChain
from noah.reports.common import ReportError,digest
from noah.reports.backing.collector import _walk

@pytest.fixture(scope='module')
def original():return MultiRawChain().request()

def request_at(original,count):
    request=copy.deepcopy(original)
    request['evaluation']['block_number']=request['policy']['required_rounds'][0]['block_number']+count-1
    return request

@pytest.mark.parametrize('count',[10001,11661,14401])
def test_all_package_and_identity_bounds_accept_exact_frozen_input(original,count,tmp_path):
    request=request_at(original,count);before=copy.deepcopy(request)
    validate_request(request)
    assert _expected_members(request)
    for version in (2,3):
        if version==3:
            for label in ('reader_a','reader_b'):
                root=tmp_path/'shared'/label;root.mkdir(parents=True)
                for kind in ('responses','engine'):(root/f'{kind}-0000.jsonl.gz').touch()
        assert expected_members(request,version=version,root=tmp_path)
    for schema in ('noah.report-shared-window/1','noah.report-shared-window/2'):
        validate_shared_window({'schema':schema,'reader':'reader_a','binding':window_binding(request['policy']['required_rounds'][0],request['evaluation'],10000),'files':[]})
    assert request==before

def test_overlimit_refuses_before_request_can_be_frozen(original,tmp_path):
    request=request_at(original,14402)
    with pytest.raises(ReportError,match='report-window block limit'):validate_request(request)
    with pytest.raises(ReportError,match='block limit'):_expected_members(request)
    for version in (2,3):
        if version==3:
            for label in ('reader_a','reader_b'):
                root=tmp_path/'shared'/label;root.mkdir(parents=True)
                for kind in ('responses','engine'):(root/f'{kind}-0000.jsonl.gz').touch()
        with pytest.raises(ReportError,match='block limit'):expected_members(request,version=version,root=tmp_path)
    with pytest.raises(ReportError,match='window distance'):
        validate_shared_window({'schema':'noah.report-shared-window/2','reader':'reader_a','binding':window_binding(request['policy']['required_rounds'][0],request['evaluation'],10000),'files':[]})

def test_shared_window_identity_and_independent_budgets_unchanged(original):
    request=request_at(original,11661)
    assert eligible(request)
    request['policy']['required_rounds'][1]['block_number']+=1
    assert not eligible(request)
    budget=budget_for_request(original)
    try:
        assert budget.max_calls==200000 and budget.total_limit==1280*1024**2
        assert 3599<budget.remaining()<=3600
        assert SHARED_LIMITS.total_bytes==512*1024**2 and SHARED_LIMITS.total_expanded_bytes==1280*1024**2
        assert ANCESTRY_LIMIT==10000
    finally:budget.close()

def test_ancestor_limit_still_separate(original):
    from noah.reports.evaluation import prove_evaluation
    request=request_at(original,11661);evaluation=request['evaluation']
    class Source:
        def call(self,method,params):
            if method=='chain_getBlockHash':return '0x'+request['genesis_hash']
            if method=='chain_getFinalizedHead':return '0x'+'a'*64
            return {'number':hex(evaluation['block_number']+10001),'parentHash':'0x'+'b'*64}
    with pytest.raises(ReportError,match='ancestry budget'):
        prove_evaluation(Source(),evaluation,genesis_hash=request['genesis_hash'],max_ancestor_distance=10000)

class Chain:
    @staticmethod
    def h(n):return '0x'+f'{n:064x}'
    def rpc_request(self,method,params):
        n=int(params[0],16);return {'result':{'number':hex(n),'parentHash':self.h(n-1)}}
    def get_block(self,*,block_hash):
        return {'extrinsics':[SimpleNamespace(value={'call':{'call_module':'Timestamp','call_function':'set','call_args':{'now':int(block_hash,16)*12000}}})]}

def test_real_full_limit_walk_and_ancestry_remain_bounded():
    chain=Chain();count=MAX_REPORT_WINDOW_BLOCKS
    rows,errors=_walk(chain,chain.h(count),stop={'hash':chain.h(1),'number':1},max_blocks=count)
    assert len(rows)==14401 and not errors and all(row['finalized'] for row in rows)
    with pytest.raises(ValueError,match='block budget'):
        _walk(chain,chain.h(count+1),stop={'hash':chain.h(1),'number':1},max_blocks=count)

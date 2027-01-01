"""Exact608 registry admission; no live chain or production signer."""
from pathlib import Path
from hashlib import sha256
import pytest
from noah.chain.runtime_compatibility import CAPABILITIES, verify
from noah.chain.runtime_upgrade import approved_capabilities

GENESIS = "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"
CODE = "0x7e4ef57ed4b256a5af6f2552eb9099f61a39e279bae412e00a91b04c59128f3f"
METADATA = "e9bbe53abef00f19c60bbb7e8368f4c5a454b90a85d95c924360607c2ce013ec"

@pytest.fixture
def identity(monkeypatch):
    root = Path(__file__).resolve().parents[3]
    registry = root / "runtime-approvals/finney.approvals"
    key = (registry.parent / "finney-public-key.txt").read_text().strip()
    authority_fingerprint_sha256 = "c6703e557d01f4276e406c24ae01457c2d4ce3531f9e8fe01ec9a45d84573f89"
    assert sha256(bytes.fromhex(key)).hexdigest() == authority_fingerprint_sha256
    monkeypatch.setenv("NOAH_RUNTIME_APPROVALS", str(registry))
    monkeypatch.setenv("NOAH_RUNTIME_APPROVAL_KEY", key)
    rows = verify(registry.read_bytes(), key)
    assert set(rows) == {(GENESIS, n) for n in (497,498,499,501,502,506,507,508,509,600,601,602,603,604,606,607,608)}
    row = rows[(GENESIS,608)]
    assert (row.transaction,row.code,row.metadata,row.source,row.capabilities) == (
        3,CODE,METADATA,"f07227d6c0b25bfe630a269b71b74defd87be922",CAPABILITIES)
    assert sha256(registry.read_bytes()).hexdigest() == "2fd53829f9c9a082aeb76ac9dc68730a1439b333047c2b2e84c80ebc7cbcfec5"
    return dict(genesis=GENESIS,spec=608,transaction=3,code=CODE,metadata=METADATA)

def test_exact608_identity_admits_all_five_consumers(identity):
    assert approved_capabilities(identity) == sorted(CAPABILITIES)

@pytest.mark.parametrize("field,value", [
    ("genesis","0x"+"00"*32), ("spec",609), ("transaction",2),
    ("code","0x"+"00"*32), ("metadata","00"*32),
])
def test608_mismatch_cannot_use_signed_approval(identity,field,value):
    assert approved_capabilities({**identity,field:value}) == []


def test608_typescript_admits_exact_registry_and_rejects_boundaries(identity, tmp_path, monkeypatch):
    import subprocess
    root = Path(__file__).resolve().parents[3]
    module = (root / "verification/noah-ts/src/runtime_compatibility.ts").as_uri()
    script = """
      import assert from 'node:assert/strict';
      const { approvedMetadata } = await import(process.argv[1]);
      const i = JSON.parse(process.argv[2]);
      for (const cap of ['burn','ema','reports','token','weights']) {
        assert.equal(approvedMetadata(i.genesis,i.spec,i.transaction,i.code,cap),i.metadata);
      }
      for (const [field,value] of [['genesis','0x'+'00'.repeat(32)],['spec',609],['transaction',2],['code','0x'+'00'.repeat(32)]]) {
        const j={...i,[field]:value};
        assert.equal(approvedMetadata(j.genesis,j.spec,j.transaction,j.code,'weights'),undefined);
      }
    """
    import json
    result = subprocess.run(['node','--input-type=module','-e',script,module,json.dumps(identity)], check=False)
    assert result.returncode == 0
    registry = root / "runtime-approvals/finney.approvals"
    corrupt = tmp_path / 'corrupt.approvals'
    corrupt.write_bytes(registry.read_bytes() + b'x')
    monkeypatch.setenv('NOAH_RUNTIME_APPROVALS',str(corrupt))
    refusal = "const {approvedMetadata}=await import(process.argv[1]);const i=JSON.parse(process.argv[2]);if(approvedMetadata(i.genesis,i.spec,i.transaction,i.code,'weights')!==undefined)process.exit(2);"
    assert subprocess.run(['node','--input-type=module','-e',refusal,module,json.dumps(identity)],check=False).returncode == 0


def test_historical606_read_caps_preserve_weight_refusal(identity):
    historical = dict(genesis=GENESIS,spec=606,transaction=3,
        code="0x42cd10f1975964debc23a6f4ab2c6fcd391667008f1666d35fbb16726bb672f1",
        metadata="a792c82530020cdedb61541392cdfedf5fcb97bd64ee26e2519b6cd9d3340d20")
    assert approved_capabilities(historical) == ['burn','ema','reports','token']
    import subprocess,json
    root = Path(__file__).resolve().parents[3]
    module = (root / 'verification/noah-ts/src/runtime_compatibility.ts').as_uri()
    script = "const {approvedMetadata}=await import(process.argv[1]);const i=JSON.parse(process.argv[2]);for(const cap of ['burn','ema','reports','token']){if(approvedMetadata(i.genesis,i.spec,i.transaction,i.code,cap)!==i.metadata)process.exit(2);}if(approvedMetadata(i.genesis,i.spec,i.transaction,i.code,'weights')!==undefined)process.exit(3);"
    assert subprocess.run(['node','--input-type=module','-e',script,module,json.dumps(historical)],check=False).returncode == 0

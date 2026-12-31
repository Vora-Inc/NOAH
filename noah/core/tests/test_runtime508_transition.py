"""Exact published508 registry admission; no live chain or production signer."""
from pathlib import Path
from hashlib import sha256
import pytest
from noah.chain.runtime_compatibility import CAPABILITIES, verify
from noah.chain.runtime_upgrade import approved_capabilities

GENESIS = "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"
CODE = "0xfff89d91c8b0ad16124429cdfff864269a27cf135a4b5bd572f0890cd73ae9e9"
METADATA = "f16a79a0bd00574e68dc317d3f8f756748979d65657b41d4533e5491313242ca"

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
    row = rows[(GENESIS,508)]
    assert (row.transaction,row.code,row.metadata,row.source,row.capabilities) == (
        3,CODE,METADATA,"2ef149c0960e9e5495af2833b35574cb4e69ee8a",CAPABILITIES)
    assert sha256(registry.read_bytes()).hexdigest() == "2fd53829f9c9a082aeb76ac9dc68730a1439b333047c2b2e84c80ebc7cbcfec5"
    return dict(genesis=GENESIS,spec=508,transaction=3,code=CODE,metadata=METADATA)

def test_exact508_identity_admits_all_five_consumers(identity):
    assert approved_capabilities(identity) == sorted(CAPABILITIES)

@pytest.mark.parametrize("field,value", [
    ("genesis","0x"+"00"*32), ("spec",509), ("transaction",2),
    ("code","0x"+"00"*32), ("metadata","00"*32),
])
def test508_mismatch_cannot_use_signed_approval(identity,field,value):
    assert approved_capabilities({**identity,field:value}) == []

"""502 -> 506 admission regression tests, using an ephemeral test authority.

Code/source identify the released compressed 506 WASM. Metadata bytes are
deliberately synthetic; these tests neither approve 506 semantics nor sign a
production registry. The deployed application need not be upgraded to use it.
"""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from noah.chain import burn_context, token_context
from noah.chain.live import LiveRunnerChain
from noah.chain.runtime_compatibility import CAPABILITIES, Approval, RuntimeApprovalRequired
from noah.chain.runtime_upgrade import approved_capabilities, install
from noah.chain.runtime_compatibility import verify
from noah.chain.sources import Refusal
from noah.core.tests.test_runtime_compatibility import signed

PREVIOUS = Approval(
    "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03",
    502, 3, "0x75c89480832a120dff0163a2abca837efd5b6ed6ea9da3e23ddb8efefff949d3",
    "ba1dcb66dce0d214d35a373b2bf296ca2a50f94a43d7ae4568d9433d3bed1385",
    "5bc718c48d93444b17787504affebda7999fd53a", CAPABILITIES,
)
METADATA = b"meta\x0fsynthetic-506-test-only"
CANDIDATE = Approval(
    PREVIOUS.genesis, 506, 3,
    "0xbe2a94cfee6188af05c86378158c7d417d053f403dd137fca2f73f01404dafcb",
    sha256(METADATA).hexdigest(),
    "536013fa7f00bff3aa254cc818d80d64da4772c9", CAPABILITIES,
)


def identity(row):
    return {name: getattr(row, name) for name in (
        "genesis", "spec", "transaction", "code", "metadata"
    )}


def consumers(monkeypatch, row, metadata):
    def rpc(_, method, params):
        if method == "state_getRuntimeVersion":
            return dict(specVersion=row.spec, transactionVersion=row.transaction)
        if method == "state_getStorageHash":
            return row.code
        if method == "chain_getBlockHash":
            return row.genesis
        pytest.fail("unexpected RPC: " + method)

    monkeypatch.setattr(token_context, "rpc", rpc)
    monkeypatch.setattr(token_context, "explicit_metadata", lambda *_: metadata)
    chain = SimpleNamespace(
        block_hash=lambda _: "pinned", genesis_hash=lambda: row.genesis,
        _connection=None, _ask=lambda _, read: read(),
    )
    return (
        lambda: token_context.runtime_identity(None, "pinned"),
        lambda: LiveRunnerChain.weight_runtime(chain, 1),
    )


@pytest.fixture
def registry(tmp_path, monkeypatch, signed):
    key, sign = signed
    path = tmp_path / "test-only.approvals"
    monkeypatch.setenv("NOAH_RUNTIME_APPROVALS", str(path))
    monkeypatch.setenv("NOAH_RUNTIME_APPROVAL_KEY", key)
    install(path, sign(PREVIOUS), key)
    return key, sign, path


def test_previous_approval_does_not_admit_506(registry, monkeypatch):
    assert approved_capabilities(identity(PREVIOUS)) == sorted(CAPABILITIES)
    assert approved_capabilities(identity(CANDIDATE)) == []
    for read in consumers(monkeypatch, CANDIDATE, METADATA):
        with pytest.raises(RuntimeApprovalRequired):
            read()


def test_additive_test_registry_preserves_502_and_admits_exact_506(registry, monkeypatch):
    key, sign, path = registry
    install(path, sign(PREVIOUS, CANDIDATE), key)
    assert approved_capabilities(identity(PREVIOUS)) == sorted(CAPABILITIES)
    assert approved_capabilities(identity(CANDIDATE)) == sorted(CAPABILITIES)
    token, weights = consumers(monkeypatch, CANDIDATE, METADATA)
    assert token() == dict(spec_version=506, transaction_version=3, code_hash=CANDIDATE.code)
    assert weights() == (506, 3, CANDIDATE.code)
    assert burn_context.metadata_for(
        CANDIDATE.genesis, 506, 3, CANDIDATE.code
    ) == CANDIDATE.metadata


@pytest.mark.parametrize("field,value", [
    ("genesis", "0x" + "00" * 32),
    ("spec", 505),
    ("transaction", 2),
    ("transaction", True),
    ("code", PREVIOUS.code),
    # Uncompressed compact WASM is a distinct identity from installed :code.
    ("code", "0x4a359cb918179ae9965b8e500fdb60e33824321e1452a91faa565201c47c79ea"),
    ("metadata", PREVIOUS.metadata),
])
def test_506_identity_mismatch_is_refused(registry, field, value):
    key, sign, path = registry
    install(path, sign(PREVIOUS, CANDIDATE), key)
    assert approved_capabilities(identity(replace(CANDIDATE, **{field: value}))) == []


def test_506_old_metadata_cannot_authorize_consumer(registry, monkeypatch):
    key, sign, path = registry
    install(path, sign(PREVIOUS, CANDIDATE), key)
    for read in consumers(monkeypatch, CANDIDATE, b"meta\x0fold"):
        with pytest.raises(Refusal):
            read()


def test_506_reports_approval_cannot_authorize_weights(registry, monkeypatch):
    key, sign, path = registry
    install(path, sign(PREVIOUS, replace(CANDIDATE, capabilities=frozenset({"reports"}))), key)
    assert approved_capabilities(identity(CANDIDATE)) == ["reports"]
    for read in consumers(monkeypatch, CANDIDATE, METADATA):
        with pytest.raises(RuntimeApprovalRequired):
            read()


def test_506_report_reader_binds_metadata_and_reports_capability(registry, monkeypatch):
    from noah.chain import token_context
    from noah.reports.backing.reads import Reader

    def call(method, params):
        return {
            "state_getRuntimeVersion": dict(specVersion=506, transactionVersion=3),
            "chain_getBlockHash": CANDIDATE.genesis,
            "state_getStorageHash": CANDIDATE.code,
        }[method]

    reader = Reader(SimpleNamespace(call=call), "0x" + "12" * 32)
    monkeypatch.setattr(token_context, "explicit_metadata", lambda *_: METADATA)
    assert not reader.qualified_runtime(506)
    key, sign, path = registry
    install(path, sign(PREVIOUS, CANDIDATE), key)
    assert reader.qualified_runtime(506)
    monkeypatch.setattr(token_context, "explicit_metadata", lambda *_: b"meta\x0fold")
    # The verified copy saved by the approved read is reused for the same code hash.
    assert reader.qualified_runtime(506)
    # With no saved copy, the node's metadata is downloaded and still not qualified.
    monkeypatch.setenv("NOAH_RUNTIME_METADATA_CACHE", "")
    assert not reader.qualified_runtime(506)


def test_506_corruption_or_registry_rollback_preserves_installed_bytes(registry):
    key, sign, path = registry
    data = sign(PREVIOUS, CANDIDATE)
    install(path, data, key)
    corrupt = bytes([data[0] ^ 1]) + data[1:]
    for rejected in (sign(PREVIOUS), corrupt):
        with pytest.raises(ValueError):
            install(path, rejected, key)
        assert path.read_bytes() == data


def test_distributed_506_registry_matches_existing_trust_and_historical_rows():
    service = Path(__file__).resolve().parents[3]
    folder = service / "runtime-approvals"
    key = (folder / "finney-public-key.txt").read_text().strip()
    authority_fingerprint_sha256 = "c6703e557d01f4276e406c24ae01457c2d4ce3531f9e8fe01ec9a45d84573f89"
    assert sha256(bytes.fromhex(key)).hexdigest() == authority_fingerprint_sha256
    raw = (folder / "finney.approvals").read_bytes()
    registry_sha256 = "2fd53829f9c9a082aeb76ac9dc68730a1439b333047c2b2e84c80ebc7cbcfec5"
    assert sha256(raw).hexdigest() == registry_sha256
    rows = verify(raw, key)
    assert set(rows) == {(CANDIDATE.genesis, n) for n in (497, 498, 499, 501, 502, 506, 507, 508, 509, 600, 601, 602, 603, 604, 606, 607, 608)}
    assert rows[(PREVIOUS.genesis, 502)] == PREVIOUS
    # This assertion uses the real released metadata identity; unit fixtures above
    # deliberately use synthetic metadata and a disposable signing authority.
    assert rows[(CANDIDATE.genesis, 506)] == replace(
        CANDIDATE,
        metadata="6aca05a77611045215a2c1b5643f5a6099b3042767ae9b59f0f8663c3bb1abbb",
    )

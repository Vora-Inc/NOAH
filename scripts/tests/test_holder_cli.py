"""Offline coverage of the public holder command and direct-wallet workflow."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from noah_vote.proposal import proposal_sha256
from noah_vote_holder import cli, wallet
from noah_vote_holder.bundle import VoteError, https_reader, read_ballot

PROPOSAL_ID = "NP-TEST-1"
OPEN = 1000
CLOSE = OPEN + 14_400
# Synthetic account derived from a SHA-256 digest. No key pair is loaded.
ADDRESS = "5Gynqh7jTi4RyFBFWer8yx2jrMtRNJDJqHKyh6s44JscjsfD"
REMARK = f"NOAHV1:{PROPOSAL_ID}:option:yes"
TX_HASH = "0x" + "ab" * 32
GENESIS = "0x" + "12" * 32
BLOCK_HASH = "0x" + "ab" * 32
FORMAT = "noah-holder-vote/bundle/v1"


def encoded(doc):
    return (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode()


def sample(block=OPEN + 1, mock=False, number=False, mutate_row=None):
    proposal = {
        "format": "noah-holder-vote/proposal/v1",
        "proposal_id": PROPOSAL_ID,
        "question": "Adopt the sample proposal?",
        "type": "number" if number else "choice",
        "open_block": OPEN,
        "close_block": CLOSE,
        "missed_turnout_rule": "close",
        "exclusions": [],
    }
    if number:
        proposal["number"] = {"min": "-2", "max": "12.5", "decimal_places": 1}
    else:
        proposal["options"] = [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]
    row = {k: proposal[k] for k in ("proposal_id", "question", "type", "open_block", "close_block")}
    row["proposal_sha256"] = proposal_sha256(proposal)
    row["first_published_block"] = OPEN - 10
    row["status"] = "upcoming" if block < OPEN else "open" if block < CLOSE else "closed"
    if mutate_row:
        mutate_row(row)
    index = {"format": FORMAT, "generated_at_block": block, "proposals": [row]}
    manifest = {"format": FORMAT, "generated_at_block": block, "files": {}}
    if mock:
        index["mock"] = manifest["mock"] = True
    files = {"index.json": encoded(index),
             f"proposals/{PROPOSAL_ID}/proposal.json": encoded(proposal)}
    for path, data in files.items():
        manifest["files"][path] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    manifest_data = encoded(manifest)
    bundle_id = f"block-{block}-{hashlib.sha256(manifest_data).hexdigest()[:12]}"
    files["manifest.json"] = manifest_data
    return bundle_id, {"current.txt": (bundle_id + "\n").encode(),
                       **{f"{bundle_id}/{path}": data for path, data in files.items()}}


def test_preview_from_a_local_bundle(tmp_path, capsys):
    _, files = sample()
    for path, data in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    argv = ["preview", PROPOSAL_ID, "--bundle-dir", str(tmp_path), "--option", "yes"]
    assert cli.main(argv) == 0
    assert REMARK in capsys.readouterr().out


def test_one_pointer_read_and_proposal_bound_to_manifest():
    bundle_id, files = sample()
    reads = []

    def read(path):
        reads.append(path)
        return files[path]

    assert read_ballot(read, PROPOSAL_ID).proposal.proposal_id == PROPOSAL_ID
    assert reads == ["current.txt", f"{bundle_id}/manifest.json", f"{bundle_id}/index.json",
                     f"{bundle_id}/proposals/{PROPOSAL_ID}/proposal.json"]


@pytest.mark.parametrize(
    "name", ["manifest.json", "index.json", f"proposals/{PROPOSAL_ID}/proposal.json"]
)
def test_rejects_changed_bundle_bytes(name):
    bundle_id, files = sample()
    files[f"{bundle_id}/{name}"] += b" "
    with pytest.raises(VoteError, match="does not match"):
        read_ballot(files.__getitem__, PROPOSAL_ID)


@pytest.mark.parametrize("field,value", [
    ("open_block", OPEN - 1),
    ("first_published_block", OPEN),
    ("status", "closed"),
    ("proposal_sha256", "0" * 64),
])
def test_rejects_inconsistent_terms_with_valid_manifest(field, value):
    _, files = sample(mutate_row=lambda row: row.update({field: value}))
    with pytest.raises(VoteError):
        read_ballot(files.__getitem__, PROPOSAL_ID)


@pytest.mark.parametrize("url", ["file:///tmp", "http://example.org", "https://x@y.test",
                                 "https://example.org/?token=1"])
def test_requires_credential_free_https(url):
    with pytest.raises(VoteError, match="HTTPS"):
        https_reader(url)


@pytest.mark.parametrize("choice,expected", [
    (["--number", "12.5"], f"NOAHV1:{PROPOSAL_ID}:number:12.5"),
    (["--number", "-2"], f"NOAHV1:{PROPOSAL_ID}:number:-2"),
    (["--abstain"], f"NOAHV1:{PROPOSAL_ID}:abstain"),
])
def test_number_and_abstention_preview(monkeypatch, capsys, choice, expected):
    _, files = sample(number=True)
    monkeypatch.setenv("NOAH_VOTE_BUNDLE_URL", "https://example.org/votes")
    monkeypatch.setattr(cli, "https_reader", lambda _: files.__getitem__)
    assert cli.main(["preview", PROPOSAL_ID, *choice]) == 0
    assert expected in capsys.readouterr().out
    assert cli.main(["preview", PROPOSAL_ID, "--number", "12.51"]) == 2


class FakeWallet:
    def __init__(self):
        self.coldkeypub = SimpleNamespace(ss58_address=ADDRESS, crypto_type=1)
        self.unlocked = SimpleNamespace(ss58_address=ADDRESS, crypto_type=1)
        self.unlocks = 0

    @property
    def coldkey(self):
        self.unlocks += 1
        return self.unlocked


class FakeChain:
    def __init__(self):
        self.best = OPEN + 5
        self.finalized = OPEN + 2
        self.inclusion = OPEN + 6
        self.submissions = 0
        self.signs = 0
        self.unknown = False

    def get_block_hash(self, block):
        return GENESIS if block == 0 else BLOCK_HASH

    def get_chain_head(self):
        return "best"

    def get_chain_finalised_head(self):
        return "finalized"

    def get_block_number(self, block_hash):
        heights = {"best": self.best, "finalized": self.finalized, BLOCK_HASH: self.inclusion}
        return heights[block_hash]

    def compose_call(self, **kwargs):
        assert kwargs == {"call_module": "System", "call_function": "remark_with_event",
                          "call_params": {"remark": REMARK.encode("ascii")}}
        return kwargs

    def get_payment_info(self, **kwargs):
        return {"partialFee": 3}

    def create_signed_extrinsic(self, **kwargs):
        self.signs += 1
        return SimpleNamespace(extrinsic_hash=bytes.fromhex(TX_HASH[2:]))

    def submit_extrinsic(self, signed, wait_for_finalization):
        self.submissions += 1
        if self.unknown:
            raise TimeoutError
        assert wait_for_finalization is True
        digest = hashlib.blake2b(REMARK.encode(), digest_size=32).hexdigest()
        event = {"event": {"module_id": "System", "event_id": "Remarked",
                           "attributes": {"sender": ADDRESS, "hash": "0x" + digest}}}
        return SimpleNamespace(extrinsic_hash=TX_HASH, block_hash=BLOCK_HASH,
                               is_success=True, finalized=True, triggered_events=[event])

    def close(self):
        pass


@pytest.fixture
def cast_setup(monkeypatch):
    chain, account = FakeChain(), FakeWallet()
    _, files = sample()
    monkeypatch.setattr(cli, "https_reader", lambda _: files.__getitem__)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        wallet, "_connect", lambda *args: (chain, account, GENESIS, lambda key: key)
    )
    args = ["cast", PROPOSAL_ID, "--bundle-url", "https://example.org",
            "--option", "yes", "--wallet", "test-wallet"]
    return chain, account, args


@pytest.mark.parametrize("approval,unknown,expected,submissions", [
    ("no", False, 2, 0), (PROPOSAL_ID, False, 0, 1), (PROPOSAL_ID, True, 3, 1),
])
def test_never_unlocks_before_approval_or_retries(monkeypatch, capsys, cast_setup,
                                                      approval, unknown, expected, submissions):
    chain, account, args = cast_setup
    chain.unknown = unknown

    def approve(_):
        assert account.unlocks == chain.signs == chain.submissions == 0
        return approval

    monkeypatch.setattr("builtins.input", approve)
    assert cli.main(args) == expected
    assert account.unlocks == chain.signs == chain.submissions == submissions
    output = capsys.readouterr()
    if unknown:
        assert f"outcome unknown for {TX_HASH}" in output.err
    if expected == 0:
        assert f"Vote finalized in block {chain.inclusion}: {TX_HASH}" in output.out


@pytest.mark.parametrize("mock,block", [(True, OPEN), (False, OPEN - 1), (False, CLOSE)])
def test_never_casts_from_mock_or_unopened_or_closed_bundle(monkeypatch, cast_setup, mock, block):
    chain, account, args = cast_setup
    _, files = sample(mock=mock, block=block)
    monkeypatch.setattr(cli, "https_reader", lambda _: files.__getitem__)
    assert cli.main(args) == 2
    assert account.unlocks == chain.submissions == 0


def test_refuses_to_sign_if_the_chain_has_already_reached_close(monkeypatch, cast_setup):
    chain, account, args = cast_setup
    chain.best = CLOSE
    assert cli.main(args) == 2
    assert account.unlocks == chain.submissions == 0


def test_refuses_if_ballot_pointer_advances_past_close_during_review(monkeypatch, cast_setup):
    chain, account, args = cast_setup

    def approve(_):
        _, closed = sample(block=CLOSE)
        monkeypatch.setattr(cli, "read_ballot",
                            lambda _, pid: read_ballot(closed.__getitem__, pid))
        return PROPOSAL_ID

    monkeypatch.setattr("builtins.input", approve)
    assert cli.main(args) == 2
    assert account.unlocks == chain.submissions == 0


def test_never_signs_with_a_fee_higher_than_the_reviewed_fee(monkeypatch, cast_setup):
    chain, _, args = cast_setup
    quotes = iter((3, 4))
    monkeypatch.setattr(chain, "get_payment_info", lambda **_: {"partialFee": next(quotes)})
    monkeypatch.setattr("builtins.input", lambda _: PROPOSAL_ID)
    assert cli.main(args) == 2
    assert chain.signs == chain.submissions == 0


@pytest.mark.parametrize("value", [None, 0, 2, True, "1"])
def test_refuses_unsupported_public_coldkey_before_requesting_fee(monkeypatch, cast_setup, value):
    chain, account, args = cast_setup
    account.coldkeypub.crypto_type = value
    monkeypatch.setattr(chain, "get_payment_info", lambda **_: pytest.fail("fee requested"))
    assert cli.main(args) == 2
    assert account.unlocks == chain.signs == chain.submissions == 0


def test_refuses_unsupported_unlocked_coldkey_before_postapproval_fee_or_sign(monkeypatch,
                                                                                 cast_setup):
    chain, account, args = cast_setup
    account.unlocked.crypto_type = 2
    estimates = []

    def fee(**_):
        estimates.append(3)
        return {"partialFee": 3}

    monkeypatch.setattr(chain, "get_payment_info", fee)
    monkeypatch.setattr("builtins.input", lambda _: PROPOSAL_ID)
    assert cli.main(args) == 2
    assert estimates == [3]
    assert account.unlocks == 1
    assert chain.signs == chain.submissions == 0


def test_finalized_transaction_needs_the_expected_remark(monkeypatch, cast_setup):
    chain, _, args = cast_setup
    submit = chain.submit_extrinsic

    def submit_without_remark(*args, **kwargs):
        receipt = submit(*args, **kwargs)
        receipt.triggered_events = []
        return receipt

    monkeypatch.setattr(chain, "submit_extrinsic", submit_without_remark)
    monkeypatch.setattr("builtins.input", lambda _: PROPOSAL_ID)
    assert cli.main(args) == 3
    assert chain.submissions == 1

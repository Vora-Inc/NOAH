"""Runtime metadata cache keyed by genesis and runtime code hash."""

import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from noah.chain import burn_context as burn
from noah.chain import metadata_cache
from noah.chain.tests.test_burn_context import BLOCK, FRAME, GENESIS, META, PIN, RPC

ACCOUNT_DIRECTORY = metadata_cache._account_directory


def downloads(rpc):
    return sum(1 for method, _ in rpc.calls if method == "state_call")


def code_hash_reads(rpc):
    return sum(1 for method, args in rpc.calls if method == "state_getStorageHash")


def saved_files():
    return sorted(metadata_cache.directory().glob("*.metadata"))


def test_first_check_downloads_and_stores_second_check_does_not_download():
    first = RPC()
    burn.read(first, BLOCK, PIN, 82)
    assert downloads(first) == 1 and len(saved_files()) == 1
    second = RPC()
    burn.read(second, BLOCK, PIN, 82)
    assert downloads(second) == 0
    assert code_hash_reads(second) == 1  # the code hash is still read every time


def test_saved_copy_survives_a_restart():
    burn.read(RPC(), BLOCK, PIN, 82)
    script = (
        "import sys; sys.path.insert(0, %r)\n"
        "from noah.chain import burn_context as burn\n"
        "from noah.chain.tests.test_burn_context import RPC, BLOCK, PIN\n"
        "rpc = RPC(); burn.read(rpc, BLOCK, PIN, 82)\n"
        "print(sum(1 for m, _ in rpc.calls if m == 'state_call'))\n"
    ) % str(Path(__file__).resolve().parents[3])
    root = str(metadata_cache.directory())
    patch = "from noah.chain import metadata_cache\nfrom pathlib import Path\nmetadata_cache._account_directory=lambda:Path(%r)\n" % root
    script = script.replace("from noah.chain import burn_context as burn\n", patch + "from noah.chain import burn_context as burn\n")
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                         env=dict(os.environ), check=True)
    assert out.stdout.strip() == "0"


def test_changed_code_hash_downloads_again():
    burn.read(RPC(), BLOCK, PIN, 82)
    other = RPC()
    other_code = "0x" + "12" * 32
    other.overrides["state_getStorageHash"] = other_code
    with pytest.raises(BaseException, match="not been reviewed"):
        burn.read(other, BLOCK, PIN, 82)  # unreviewed code is refused as before
    assert all(other_code[2:] not in p.name for p in saved_files())


@pytest.mark.parametrize("corrupt", [b"", META[:-10], META + b"x", b"meta\x0f" + b"\x00" * 40])
def test_corrupt_saved_copy_falls_back_to_download(corrupt):
    burn.read(RPC(), BLOCK, PIN, 82)
    saved_files()[0].write_bytes(corrupt)
    rpc = RPC()
    burn.read(rpc, BLOCK, PIN, 82)
    assert downloads(rpc) == 1
    assert saved_files()[0].read_bytes() == META


def test_corrupt_saved_copy_still_refuses_wrong_metadata():
    burn.read(RPC(), BLOCK, PIN, 82)
    saved_files()[0].write_bytes(META[:-1])
    rpc = RPC()
    wrong = META[:-1] + bytes([META[-1] ^ 1])
    rpc.overrides["state_call"] = "0x" + (b"\x01" + ((len(wrong) << 2) | 2).to_bytes(4, "little") + wrong).hex()
    with pytest.raises(BaseException, match="metadata declaration/default is not reviewed"):
        burn.read(rpc, BLOCK, PIN, 82)
    assert downloads(rpc) == 1


def test_unwritable_cache_directory_behaves_as_before(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(metadata_cache, "_account_directory", lambda: blocker / "cache")
    for _ in range(2):
        rpc = RPC()
        burn.read(rpc, BLOCK, PIN, 82)
        assert downloads(rpc) == 1


def test_cache_off_when_directory_setting_is_empty(monkeypatch):
    monkeypatch.setenv("NOAH_RUNTIME_METADATA_CACHE", "")
    for _ in range(2):
        rpc = RPC()
        burn.read(rpc, BLOCK, PIN, 82)
        assert downloads(rpc) == 1


@pytest.mark.parametrize("setting", ["/tmp/untrusted", "../../untrusted", "0", "false"])
def test_environment_value_never_selects_a_cache_path(monkeypatch, setting):
    monkeypatch.setenv(metadata_cache.ENV, setting)
    assert metadata_cache.directory() is None
    rpc = RPC()
    burn.read(rpc, BLOCK, PIN, 82)
    assert downloads(rpc) == 1


@pytest.mark.parametrize("setting", ["1", "true", "ON"])
def test_explicit_toggle_uses_only_account_directory(monkeypatch, setting):
    root = metadata_cache.directory()
    monkeypatch.setenv(metadata_cache.ENV, setting)
    monkeypatch.setenv("XDG_CACHE_HOME", "/untrusted")
    monkeypatch.setenv("HOME", "/untrusted")
    assert metadata_cache.directory() == root


def test_registered_account_cache_ignores_home_and_xdg_environment(monkeypatch):
    before = ACCOUNT_DIRECTORY()
    monkeypatch.setenv("HOME", "/untrusted")
    monkeypatch.setenv("XDG_CACHE_HOME", "/untrusted")
    assert ACCOUNT_DIRECTORY() == before


def test_saved_copy_is_only_used_for_its_own_genesis_and_code():
    approved = sha256(META).hexdigest()
    code = burn.REVIEWED[492][0]
    metadata_cache.save(GENESIS, code, META, approved)
    assert metadata_cache.load(GENESIS, code, approved) == META
    assert metadata_cache.load("0x" + "ee" * 32, code, approved) is None
    assert metadata_cache.load(GENESIS, "0x" + "ee" * 32, approved) is None
    assert metadata_cache.load(GENESIS, code, "0" * 64) is None
    metadata_cache.save(GENESIS, code, META + b"x", approved)  # never saves a mismatch
    assert metadata_cache.load(GENESIS, code, approved) == META

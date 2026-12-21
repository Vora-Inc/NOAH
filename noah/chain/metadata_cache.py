"""Local copies of verified runtime metadata, keyed by genesis and code hash.

Runtime approval checks read the 32-byte runtime code hash every time, then
download the full V15 metadata (several MB) to confirm its sha256 equals the
approved metadata hash. Metadata is fixed by the runtime code, so a copy that
was downloaded and matched once can be reused for the same genesis and code
hash. A saved copy is used only when its own sha256 equals the approved hash
expected on this check; otherwise the caller downloads and compares as before.
A missing, unreadable, truncated or altered copy therefore falls back to the
download. Nothing is accepted because of the cache alone, and a copy is saved
only after the download matched the approval.

Directory: ``NOAH_RUNTIME_METADATA_CACHE`` when set (empty turns the cache
off), else ``$XDG_CACHE_HOME/noah/runtime-metadata``, else
``~/.cache/noah/runtime-metadata``. If it cannot be read or written, every
check downloads, as before.
"""

import hashlib
import os
import re
import tempfile
from pathlib import Path

ENV = "NOAH_RUNTIME_METADATA_CACHE"
MAX_BYTES = 16 * 1024**2 + 5
_HASH = re.compile(r"0x[0-9a-fA-F]{64}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def directory():
    if ENV in os.environ:
        value = os.environ[ENV].strip()
        return Path(value) if value else None
    base = os.environ.get("XDG_CACHE_HOME", "").strip()
    root = Path(base) if base else Path.home() / ".cache"
    return root / "noah" / "runtime-metadata"


def _path(genesis, code_hash):
    root = directory()
    if root is None or not isinstance(genesis, str) or not isinstance(code_hash, str):
        return None
    if not _HASH.match(genesis) or not _HASH.match(code_hash):
        return None
    return root / f"{genesis.lower()}-{code_hash.lower()}.metadata"


def load(genesis, code_hash, approved_sha256):
    """Saved metadata for this genesis and code hash if it hashes to the approval."""
    if not isinstance(approved_sha256, str) or not _SHA.match(approved_sha256):
        return None
    path = _path(genesis, code_hash)
    if path is None:
        return None
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != approved_sha256:
        return None
    return data


def save(genesis, code_hash, data, approved_sha256):
    """Keep a downloaded copy, only when it matched the approval."""
    if not isinstance(data, (bytes, bytearray)):
        return
    if not isinstance(approved_sha256, str) or hashlib.sha256(data).hexdigest() != approved_sha256:
        return
    path = _path(genesis, code_hash)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        return


def approved_metadata(genesis, code_hash, approved_sha256, download):
    """Metadata for an approval compare: the verified saved copy, else a download."""
    saved = load(genesis, code_hash, approved_sha256)
    if saved is not None:
        return saved
    data = download()
    save(genesis, code_hash, data, approved_sha256)
    return data

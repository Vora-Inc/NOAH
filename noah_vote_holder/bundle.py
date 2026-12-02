"""Read one pinned proposal from a published bundle."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from noah_vote.proposal import MAX_BLOCK, PROPOSAL_ID_RE, Proposal, parse_proposal, proposal_sha256

_FORMAT = "noah-holder-vote/bundle/v1"
_BUNDLE_ID = re.compile(r"block-([0-9]{1,10})-([0-9a-f]{12})")
MAX_FILE_BYTES = 8 * 1024 * 1024


class VoteError(ValueError):
    """A ballot or vote cannot be used."""


@dataclass(frozen=True)
class Ballot:
    proposal: Proposal
    digest: str
    bundle_id: str
    block: int
    status: str
    mock: bool


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def https_reader(url: str) -> Callable[[str], bytes]:
    base = url.rstrip("/")
    try:
        parsed = urlsplit(base)
        secure = (parsed.scheme == "https" and parsed.hostname and not (
            parsed.username or parsed.password or parsed.query or parsed.fragment
        ))
    except ValueError:
        secure = False
    if not secure or any(ord(char) <= 32 or ord(char) == 127 for char in base):
        raise VoteError("Use an HTTPS bundle URL without credentials, a query or fragment.")
    opener = build_opener(_NoRedirect())

    def read(path: str) -> bytes:
        try:
            request = Request(f"{base}/{path}", headers={"Cache-Control": "no-cache"})
            with opener.open(request, timeout=15) as response:
                return response.read(MAX_FILE_BYTES + 1)
        except (OSError, URLError, ValueError) as err:
            raise VoteError(f"Could not read {path} from the configured ballot origin.") from err

    return read


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise VoteError("Bundle JSON contains a duplicate key.")
        obj[key] = value
    return obj


def _object(data: bytes, path: str) -> dict:
    try:
        doc = json.loads(data, object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError) as err:
        raise VoteError(f"{path} is not valid bundle JSON.") from err
    if not isinstance(doc, dict):
        raise VoteError(f"{path} must contain a JSON object.")
    return doc


def read_ballot(read: Callable[[str], bytes], proposal_id: str) -> Ballot:
    if not PROPOSAL_ID_RE.fullmatch(proposal_id):
        raise VoteError("Invalid proposal ID.")

    def read_file(path):
        data = read(path)
        if len(data) > MAX_FILE_BYTES:
            raise VoteError(f"{path} exceeds the supported bundle file size.")
        return data

    pointer = read_file("current.txt")
    try:
        bundle_id = pointer.decode("ascii").removesuffix("\n")
    except UnicodeError as err:
        raise VoteError("The ballot pointer is invalid.") from err
    match = _BUNDLE_ID.fullmatch(bundle_id)
    if match is None:
        raise VoteError("The ballot pointer is invalid.")
    block = int(match[1])
    if str(block) != match[1] or block > MAX_BLOCK:
        raise VoteError("The ballot pointer names an invalid block.")
    manifest_data = read_file(f"{bundle_id}/manifest.json")
    if hashlib.sha256(manifest_data).hexdigest()[:12] != match[2]:
        raise VoteError("The ballot manifest does not match its immutable bundle ID.")
    manifest = _object(manifest_data, "manifest.json")
    entries = manifest.get("files")
    if (manifest.get("format") != _FORMAT or type(manifest.get("generated_at_block")) is not int
            or manifest["generated_at_block"] != block or not isinstance(entries, dict)):
        raise VoteError("The ballot manifest format or block is invalid.")

    def verified(path):
        entry = entries.get(path)
        if not isinstance(entry, dict):
            raise VoteError(f"{path} is missing from the manifest.")
        data = read_file(f"{bundle_id}/{path}")
        if (type(entry.get("bytes")) is not int or entry["bytes"] != len(data)
                or entry.get("sha256") != hashlib.sha256(data).hexdigest()):
            raise VoteError(f"{path} does not match the ballot manifest.")
        return _object(data, path)

    index = verified("index.json")
    rows = index.get("proposals")
    mock = manifest.get("mock", False)
    if (index.get("format") != _FORMAT or type(index.get("generated_at_block")) is not int
            or index["generated_at_block"] != block or type(mock) is not bool
            or index.get("mock", False) is not mock or not isinstance(rows, list)
            or not all(isinstance(row, dict) for row in rows)):
        raise VoteError("The ballot index does not agree with its manifest.")
    matches = [row for row in rows if row.get("proposal_id") == proposal_id]
    if len(matches) != 1:
        raise VoteError("The current bundle does not contain one eligible entry for that proposal.")
    row = matches[0]
    raw = verified(f"proposals/{proposal_id}/proposal.json")
    proposal = parse_proposal(raw)
    digest = proposal_sha256(raw)
    expected = {"proposal_id": proposal.proposal_id, "question": proposal.question,
                "type": proposal.type, "open_block": proposal.open_block,
                "close_block": proposal.close_block, "proposal_sha256": digest}
    if proposal.proposal_id != proposal_id or any(row.get(k) != v for k, v in expected.items()):
        raise VoteError("The ballot terms do not match their index entry.")
    if block < proposal.open_block:
        status = "upcoming"
    elif block < proposal.close_block:
        status = "open"
    else:
        status = "closed"
    first = row.get("first_published_block")
    if (row.get("status") != status or type(first) is not int or not 0 <= first <= block
            or (first >= proposal.open_block and not mock)
            or proposal.missed_turnout_rule != "close"):
        raise VoteError("The ballot status, announcement, or turnout rule is invalid.")
    return Ballot(proposal, digest, bundle_id, block, status, mock)

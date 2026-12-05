"""Forecast commit and Day-7 reveal, in a journal the report miner does not read.

A forecast round stays committed for seven days while a new round commits
every day. Those journals live under ``forecast-journals`` (or
``NOAH_FORECAST_JOURNAL_DIR``), never under ``reports/``. One send is in
flight at a time. An existing journal is reconciled by its extrinsic hash and
is not signed again.

The size check calls :func:`payload_space` locally. A chain may supply
``forecast_commitment_quota(netuid, hotkey, required_space)`` and receive that
integer. This module does not import the report quota allowlist.

A commit is sent only while the finalized head is inside the validator's
commit window, ``[snapshot_block, snapshot_block + 7200)``
(``forecast_verification.commit_window``). After that the validator does not
count a commit, so none is signed or sent and no quota is spent: the round is
reported as ``expired`` with ``commit_window_closed``.

The shipping lane flag stays off. Callers reach this module only when a
forecast file was passed explicitly.
"""

from __future__ import annotations

import fcntl
import json
import os
from datetime import date
from pathlib import Path

from .backing.protocol.forecast_preimage import (
    build_commitment,
    commitment_matches,
    decode_commitment,
    encode_forecast,
    payload_space,
)
from .common import ReportError, immutable_json, locked, read_json
from .forecast_example import INPUT_SCHEMA
from .forecast_round import round_id, validate_round, window_state, inclusion_status
from .forecast_verification import commit_status

JOURNAL_ENV = "NOAH_FORECAST_JOURNAL_DIR"
STATE_SCHEMA = "noah.forecast.miner-state.v1"
TERMINAL = frozenset({"finalized", "failed"})
_PHASES = ("commit", "reveal")


def forecast_required_space(payload: bytes) -> int:
    """Tempo charge for one forecast field. The report allowlist is not consulted."""
    return payload_space(payload)


def check_forecast_quota(chain, *, mining_netuid, hotkey, payload, genesis_hash):
    """Local forecast size, then an optional chain read that is given that size.

    ``chain.forecast_commitment_quota`` is the Slice 3 plug-in. When it is
    absent, ``chain.commitment_quota(netuid, hotkey, required_space)`` is
    called with the same integer. A chain with neither method is checked
    locally and allowed through this hook; the field still has to fit one
    BigRaw payload, which ``payload_space`` already enforced.
    """
    required = forecast_required_space(payload)
    reader = getattr(chain, "forecast_commitment_quota", None)
    if reader is None:
        reader = getattr(chain, "commitment_quota", None)
    if reader is None:
        return {
            "required_space": required,
            "allowed": True,
            "source": "forecast_payload_space",
        }
    quota = reader(mining_netuid, hotkey, required)
    if not isinstance(quota, dict) or quota.get("required_space") != required:
        raise ReportError("forecast quota check did not use the local forecast size")
    observed = str(quota.get("genesis_hash", "")).removeprefix("0x").lower()
    if observed and observed != genesis_hash:
        raise ReportError("commitment quota belongs to another chain")
    return quota


def forecast_journal_root(config, journal_dir=None) -> Path:
    """Directory that is a sibling of report state, not a child of it."""
    if journal_dir is not None:
        root = Path(journal_dir)
    else:
        env = os.environ.get(JOURNAL_ENV)
        if env:
            from .common import configured_state_path

            root = configured_state_path(config.state_dir, env)
        else:
            root = Path(config.state_dir) / "forecast-journals"
    reports = (Path(config.state_dir) / "reports").resolve()
    resolved = root.resolve()
    if resolved == reports or _is_relative_to(resolved, reports):
        raise ReportError("forecast journals must stay outside report journals")
    return root


def forecast_directory(config, document, journal_dir=None) -> Path:
    from .backing.keys import ss58_decode

    validate_round(document)
    return (
        forecast_journal_root(config, journal_dir)
        / document["genesis_hash"]
        / str(document["mining_netuid"])
        / ss58_decode(config.miner_hotkey).hex()
        / round_id(document).hex()
    )


def load_forecast_input(forecast):
    """Read a miner input file or an already-loaded document. No chain and no key."""
    if isinstance(forecast, (str, Path)):
        forecast = read_json(forecast)
    if not isinstance(forecast, dict) or forecast.get("schema") != INPUT_SCHEMA:
        raise ReportError("forecast file schema")
    document = forecast.get("round")
    netuids = document.get("eligible_netuids") if isinstance(document, dict) else None
    if isinstance(netuids, list) and len(netuids) > 160:
        raise ReportError("more than 160 subnets fails closed")
    validate_round(document)
    origin = _ppm_map(forecast.get("origin_ppm"), "origin ppm")
    prediction = _ppm_map(forecast.get("prediction_ppm"), "prediction ppm")
    eligible = set(document["eligible_netuids"])
    if set(origin) != eligible or set(prediction) != eligible:
        raise ReportError("forecast ppm does not match the eligible list")
    return {"round": document, "origin_ppm": origin, "prediction_ppm": prediction}


def forecast_document_url(configured_url, stamp):
    """Use the already configured assignment origin for the dated forecast."""
    from urllib.parse import urlsplit

    try:
        if date.fromisoformat(stamp).isoformat() != stamp:
            raise ValueError("date")
        parsed = urlsplit(configured_url or "")
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.fragment):
            raise ValueError("origin")
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("port")
    except (TypeError, ValueError):
        raise ReportError("forecast input requires a UTC date and a configured HTTPS assignment origin") from None
    return f"https://{parsed.netloc}/miner-assignment/forecast/{stamp}.json"


def _download_forecast(url, limit):
    from urllib.request import HTTPRedirectHandler, Request, build_opener

    class RefuseRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    request = Request(url, headers={"Accept": "application/json"})
    try:
        with build_opener(RefuseRedirect()).open(request, timeout=20) as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ReportError("forecast host returned an invalid response")
            return response.read(limit + 1)
    except OSError:
        raise ReportError("signed forecast round is unavailable from the assignment host") from None


def build_forecast_input(config, stamp, output, *, prediction_file=None, download=_download_forecast, connect=None):
    """Verify one hosted round and build an immutable input without wallet access."""
    from .adjudication_contract import _strict_json
    from .backing.sdk_client import live_sdk
    from .forecast_archive import ArchiveReader, SubstrateArchiveSource
    from .forecast_example import example_input
    from .forecast_round_doc import verify_publication
    from .forecast_state import MAX_DOCUMENT_BYTES, canonical
    from .forecast_truth import sample_block_numbers, truth_ppm

    trusted = getattr(config, "assignment_signer_public_key", None)
    if not trusted:
        raise ReportError("configure the trusted weekly assignment signer before downloading a forecast")
    url = forecast_document_url(getattr(config, "assignments_url", None), stamp)
    raw = download(url, MAX_DOCUMENT_BYTES)
    signed = _strict_json(raw, MAX_DOCUMENT_BYTES, "forecast publication")
    if raw != canonical(signed):
        raise ReportError("forecast document is not canonical")
    document = verify_publication(signed, trusted_public_key=trusted)
    _bind(config, document)
    if document["round_date"] != stamp:
        raise ReportError("signed forecast is for a different UTC date")
    eligible = set(document["eligible_netuids"])
    if not eligible:
        raise ReportError("forecast round has no eligible subnets")

    connect = live_sdk if connect is None else connect
    chain = connect(config.endpoint, auto_discover=False)
    try:
        reader = ArchiveReader(SubstrateArchiveSource(chain, mining_netuid=config.netuid), request_budget=128)
        if reader.genesis_hash() != document["genesis_hash"]:
            raise ReportError("forecast archive belongs to another chain")
        snapshot = reader.block_ref(document["block_number"])
        if (snapshot["hash"], snapshot["timestamp_ms"]) != (document["block_hash"], document["block_timestamp_ms"]):
            raise ReportError("signed forecast snapshot differs from archive")
        samples = []
        for height in sample_block_numbers(document["block_number"]):
            samples.append({netuid: pair for netuid, pair in reader.emission_sample(height).items()
                            if netuid in eligible})
        truth = truth_ppm(samples)
    finally:
        chain.close()
    if truth.status != "ok":
        raise ReportError("forecast origin emissions are incomplete")
    result = example_input(document, {netuid: truth.ppm.get(netuid, 0) for netuid in eligible})
    if prediction_file is not None:
        with Path(prediction_file).open("rb") as handle:
            prediction = _strict_json(handle.read(MAX_DOCUMENT_BYTES + 1), MAX_DOCUMENT_BYTES, "forecast predictions")
        result["prediction_ppm"] = {str(netuid): ppm for netuid, ppm in _ppm_map(prediction, "prediction ppm").items()}
    load_forecast_input(result)
    if Path(output).is_symlink():
        raise ReportError("forecast input output is a symbolic link")
    immutable_json(output, result)
    return {"action": "forecast_input", "round_date": stamp, "round_id": signed["round_id"],
            "eligible_subnets": len(eligible), "output": str(output), "sent": False}


def forecast_tick(
    config,
    forecast,
    *,
    authorized=False,
    allow_mainnet=False,
    chain=None,
    signer_factory=None,
    journal_dir=None,
):
    """Advance one forecast phase, or reconcile the one uncertain journal.

    ``forecast`` is the day's input. Older rounds are read from the journal.
    A new signature is requested only when the phase journal does not exist.
    """
    loaded = load_forecast_input(forecast)
    document = loaded["round"]
    _bind(config, document)
    root = forecast_journal_root(config, journal_dir)
    owned = chain is None
    if owned:
        from .backing.chain_session import SubstrateChain

        chain = SubstrateChain(config.endpoint)
    from .backing.submit import _refuse_wrong_chain

    try:
        _refuse_wrong_chain(
            chain.genesis(),
            {"genesis": document["genesis_hash"]},
            allow_mainnet=allow_mainnet,
        )
        with locked(root):
            return _tick_locked(
                config,
                loaded,
                chain,
                root,
                authorized=authorized,
                allow_mainnet=allow_mainnet,
                signer_factory=signer_factory,
                journal_dir=journal_dir,
            )
    finally:
        if owned:
            chain.substrate.close()


def advance_forecast(
    config,
    forecast,
    *,
    authorized=False,
    allow_mainnet=False,
    chain=None,
    signer_factory=None,
    journal_dir=None,
):
    """Reconcile, then reveal a window that is open, then commit today.

    Each step is one send. The next step runs only after the previous journal
    is terminal. At most one reveal is open: targets are 50,400 blocks apart
    and the window is 7,200 blocks.
    """
    steps = []
    sent = False
    for _ in range(4):
        step = forecast_tick(
            config,
            forecast,
            authorized=authorized,
            allow_mainnet=allow_mainnet,
            chain=chain,
            signer_factory=signer_factory,
            journal_dir=journal_dir,
        )
        steps.append(step)
        sent = sent or bool(step.get("sent"))
        if step.get("action") != "reconciled" and not step.get("sent"):
            break
    summary = dict(steps[-1])
    summary["sent"] = sent
    summary["steps"] = [
        {key: step[key] for key in ("action", "sent", "phase") if key in step} for step in steps
    ]
    return summary


def _tick_locked(config, loaded, chain, root, *, authorized, allow_mainnet, signer_factory, journal_dir):
    document = loaded["round"]
    head = _finalized_number(chain)
    today = forecast_directory(config, document, journal_dir)
    uncertain = _oldest(root, lambda directory: _uncertain_phase(directory) is not None)
    if uncertain is not None:
        phase = _uncertain_phase(uncertain)
        saved_round = read_json(uncertain / "round.json")
        outcome = _run_phase(
            config,
            chain,
            uncertain,
            saved_round,
            phase,
            authorized=authorized,
            signer_factory=signer_factory,
            existing=True,
        )
        return _with_missed(
            {
                **_status(uncertain, saved_round),
                "action": "reconciled",
                "sent": False,
                "phase": phase,
                "locator": outcome.get("locator"),
            },
            root,
            head,
        )
    ready = _oldest(
        root,
        lambda directory: _reveal_ready(directory, head),
    )
    if ready is not None:
        saved_round = read_json(ready / "round.json")
        outcome = _run_phase(
            config,
            chain,
            ready,
            saved_round,
            "reveal",
            authorized=authorized,
            signer_factory=signer_factory,
            existing=False,
        )
        return _with_missed(_phase_result(ready, saved_round, outcome, "reveal"), root, head)
    commit_state = _phase_state(today, "commit") if (today / "round.json").is_file() else None
    if commit_state is None and commit_status(head, document) == "on_time":
        if not authorized:
            raise ReportError("submission requires confirmation; use --yes for an authorized scheduled run")
        with locked(today):
            _materialize(today, loaded)
        outcome = _run_phase(
            config,
            chain,
            today,
            document,
            "commit",
            authorized=authorized,
            signer_factory=signer_factory,
            existing=False,
        )
        return _with_missed(_phase_result(today, document, outcome, "commit"), root, head)
    status = _status(today, document) if (today / "forecast.json").is_file() else {
        "round_id": round_id(document).hex(),
        "directory": str(today),
        "commit": "not_submitted",
        "reveal": "not_submitted",
    }
    if commit_state == "finalized" and _phase_state(today, "reveal") == "finalized":
        action, reason = "complete", None
    elif head < document["block_number"]:
        action, reason = "waiting", "snapshot_not_final"
    elif commit_state == "failed":
        action, reason = "failed", "commit_failed"
    elif commit_status(head, document) == "late" and commit_state != "finalized":
        action, reason = "expired", "commit_window_closed"
    elif commit_state == "finalized" and window_state(head, document) == "closed" and _phase_state(today, "reveal") != "finalized":
        action, reason = "expired", "reveal_window_closed"
    else:
        action, reason = "waiting", "reveal_not_open" if commit_state == "finalized" else "commit_not_open"
    return _with_missed({**status, "action": action, "sent": False, "reason": reason}, root, head)


def _run_phase(config, chain, directory, document, phase, *, authorized, signer_factory, existing):
    from .backing.keys import ss58_decode
    from .backing.submit import SigningRuntimeRefused, SubmitError, require_sr25519
    from .proxy import route

    del existing  # The journal file, not the caller, decides whether this send is new.
    saved = _saved(directory)
    payload = _payload(saved, phase)
    forecast_required_space(payload)
    if phase == "reveal" and not commitment_matches(bytes.fromhex(saved["commitment"]), payload):
        raise ReportError("stored reveal does not match the stored commit")
    path = directory / f"{phase}.journal"
    already = path.is_file()
    if not already and not authorized:
        raise ReportError("submission requires confirmation; use --yes for an authorized scheduled run")
    if hasattr(chain, "is_registered") and not chain.is_registered(document["mining_netuid"], config.miner_hotkey):
        raise ReportError("hotkey has no uid on the mining subnet")
    if hasattr(chain, "search_from_block"):
        block = document["block_number"]
        current = chain.search_from_block
        if current is None or current > block:
            chain.search_from_block = block
    chain.report_proxy = route(config)
    quota = None
    keypair = None
    if not already:
        head = _finalized_number(chain)
        opened = window_state(head, document)
        if phase == "commit" and commit_status(head, document) != "on_time":
            raise ReportError("forecast commit is outside the 7200-block commit window")
        if phase == "reveal" and opened != "open":
            raise ReportError("forecast reveal is outside the 7200-block window")
        if _phase_state(directory, "commit") != "finalized" and phase == "reveal":
            raise ReportError("reveal requires a finalized commit")
        quota = check_forecast_quota(
            chain,
            mining_netuid=document["mining_netuid"],
            hotkey=config.miner_hotkey,
            payload=payload,
            genesis_hash=document["genesis_hash"],
        )
        if not quota.get("allowed"):
            return {"sent": False, "state": "waiting", "quota": quota}
        ensure = getattr(chain, "ensure_supported_signing_runtime", None)
        if ensure is not None:
            ensure()
        preflight = getattr(chain, "preflight_proxy_report", None)
        if chain.report_proxy and preflight is not None:
            preflight(document["mining_netuid"], "BigRaw", payload)
        signer_address = chain.report_proxy["delegate"] if chain.report_proxy else config.miner_hotkey
        if signer_factory is None:
            from .miner import wallet_signer

            signer_factory = wallet_signer
        keypair = signer_factory(config)
        require_sr25519(keypair)
        if keypair.public_key != ss58_decode(signer_address):
            raise ReportError("configured report wallet does not match the expected signer")
    fd, body, owner = _open_journal(path, phase, _sha256(payload))
    try:
        if not owner:
            outcome = _resume(fd, body, chain, phase, payload, document, config.miner_hotkey)
        else:
            try:
                extrinsic_hash, handle = chain.sign(keypair, document["mining_netuid"], "BigRaw", payload)
            except SigningRuntimeRefused:
                _store(fd, _body(fd) | {"state": "failed", "submission_attempted": False, "reason": "signing_runtime_refused"})
                raise
            _store(fd, _body(fd) | {"state": "submitted", "extrinsic_hash": extrinsic_hash})
            try:
                inclusion = chain.broadcast(handle)
            except Exception as exc:
                _store(fd, _body(fd) | {"state": "unresolved", "reason": "broadcast did not return"})
                raise SubmitError("outcome unknown") from exc
            outcome = _accept(fd, chain, phase, payload, document, inclusion, sent=True, hotkey=config.miner_hotkey)
        outcome["quota"] = quota
        return outcome
    finally:
        os.close(fd)


def _resume(fd, body, chain, phase, payload, document, hotkey):
    from .backing.submit import SubmitError

    state = body.get("state")
    if state == "finalized":
        return {"state": "finalized", "sent": False, "locator": body.get("locator")}
    if state == "failed":
        if body.get("submission_attempted") is False:
            raise SubmitError("previous signing was refused; no submission attempted")
        raise SubmitError("previous extrinsic failed")
    if state == "claimed" or not body.get("extrinsic_hash"):
        _store(fd, body | {"state": "unresolved", "reason": "no recorded extrinsic"})
        raise SubmitError("outcome unknown")
    found = chain.find(body["extrinsic_hash"])
    if found is None:
        _store(fd, body | {"state": "unresolved", "reason": "extrinsic not on the finalized chain"})
        raise SubmitError("outcome unknown")
    return _accept(fd, chain, phase, payload, document, found, sent=False, hotkey=hotkey)


def _with_missed(result, root, head):
    result["missed_reveals"] = _missed_reveals(root, head)
    return result


def _phase_result(directory, document, outcome, action):
    status = _status(directory, document)
    if outcome.get("state") == "waiting":
        return {
            **status,
            "action": "waiting",
            "sent": False,
            "phase": action,
            "reason": "commitment_quota",
            "commitment_quota": outcome.get("quota"),
        }
    extra = {}
    if outcome.get("quota") is not None:
        extra["commitment_quota"] = outcome["quota"]
    if outcome.get("locator") is not None:
        extra["locator"] = outcome["locator"]
    return {**status, "action": action, "sent": bool(outcome.get("sent")), "phase": action, **extra}


def _accept(fd, chain, phase, payload, document, inclusion, *, sent, hotkey):
    from .backing.submit import SubmitError

    current = _body(fd)
    if not inclusion.success:
        _store(fd, current | {"state": "failed", "extrinsic_hash": inclusion.extrinsic_hash})
        raise SubmitError("extrinsic failed")
    proof = chain.finality(inclusion.block_hash, inclusion.block_number)
    if not proof.get("matches"):
        _store(
            fd,
            current
            | {
                "state": "unresolved",
                "extrinsic_hash": inclusion.extrinsic_hash,
                "reason": "inclusion is not on the finalized chain",
            },
        )
        raise SubmitError("outcome unknown")
    if phase == "reveal" and inclusion_status(inclusion.block_number, document) != "on_time":
        _store(fd, current | {"state": "failed", "extrinsic_hash": inclusion.extrinsic_hash, "reason": "reveal outside window"})
        raise SubmitError("reveal is outside the 7200-block window")
    if phase == "commit" and commit_status(inclusion.block_number, document) != "on_time":
        # Included, but outside the window the validator counts. It is final and is not resent.
        _store(fd, current | {"state": "failed", "extrinsic_hash": inclusion.extrinsic_hash, "reason": "commit outside window"})
        raise SubmitError("commit is outside the 7200-block commit window")
    if phase == "commit":
        stored = _read_commitment(chain, document["mining_netuid"], hotkey)
        if stored != payload:
            _store(
                fd,
                current
                | {
                    "state": "unresolved",
                    "extrinsic_hash": inclusion.extrinsic_hash,
                    "reason": "CommitmentOf does not hold the expected commitment",
                },
            )
            raise SubmitError("outcome unknown")
    locator = {
        "extrinsic_hash": inclusion.extrinsic_hash,
        "block_hash": inclusion.block_hash,
        "block_number": inclusion.block_number,
        "extrinsic_index": inclusion.extrinsic_index,
        "block_timestamp_ms": inclusion.block_timestamp_ms,
        "target_netuid": document["mining_netuid"],
        "success": True,
        "finality": proof,
    }
    _store(fd, current | {"state": "finalized", "extrinsic_hash": inclusion.extrinsic_hash, "locator": locator})
    return {"state": "finalized", "sent": sent, "locator": locator}


def _materialize(directory, loaded, salt=None):
    document = loaded["round"]
    immutable_json(directory / "round.json", document)
    path = directory / "forecast.json"
    if path.exists():
        saved = read_json(path)
        saved_ppm = _ppm_map(saved.get("prediction_ppm"), "saved prediction")
        if saved.get("schema") != STATE_SCHEMA or saved.get("round_id") != round_id(document).hex() or saved_ppm != loaded["prediction_ppm"]:
            raise ReportError("existing forecast state differs; preserve it and use the original forecast")
        decode_commitment(bytes.fromhex(saved["commitment"]))
        return saved
    if salt is None:
        import secrets

        salt = secrets.token_bytes(16)
    netuids = document["eligible_netuids"]
    preimage = encode_forecast(netuids, [loaded["prediction_ppm"][netuid] for netuid in netuids], salt)
    identity = round_id(document)
    commitment = build_commitment(document["mining_netuid"], identity, preimage)
    saved = {
        "schema": STATE_SCHEMA,
        "round_id": identity.hex(),
        "salt": salt.hex(),
        "preimage": preimage.hex(),
        "commitment": commitment.hex(),
        "prediction_ppm": {str(netuid): loaded["prediction_ppm"][netuid] for netuid in netuids},
    }
    immutable_json(path, saved)
    return saved


def _saved(directory):
    path = directory / "forecast.json"
    if not path.is_file():
        raise ReportError("forecast journal has no saved preimage")
    saved = read_json(path)
    if saved.get("schema") != STATE_SCHEMA:
        raise ReportError("forecast journal schema")
    return saved


def _payload(saved, phase):
    field = "commitment" if phase == "commit" else "preimage"
    try:
        payload = bytes.fromhex(saved[field])
    except (KeyError, TypeError, ValueError) as exc:
        raise ReportError("forecast journal payload") from exc
    if phase == "commit":
        decode_commitment(payload)
    else:
        from .backing.protocol.forecast_preimage import decode_forecast

        decode_forecast(payload)
    return payload


def _read_commitment(chain, netuid, hotkey):
    """Return the stored ``noah-fct-c1`` bytes, or None.

    The report reader only decodes ``noah-rpt-c1``. A live session is queried
    here and decoded with the forecast envelope. A test double may return the
    raw envelope from ``commitment``.
    """
    custom = getattr(chain, "forecast_commitment", None)
    if custom is not None:
        return _as_commitment(custom(netuid, hotkey))
    substrate = getattr(chain, "substrate", None)
    if substrate is not None:
        stored = substrate.query("Commitments", "CommitmentOf", [netuid, hotkey]).value
        return _extract_commitment(stored)
    if hasattr(chain, "commitment"):
        return _as_commitment(chain.commitment(netuid, hotkey))
    return None


def _as_commitment(stored):
    if stored is None:
        return None
    if isinstance(stored, (bytes, bytearray)) and bytes(stored).startswith(b"noah-fct-c1"):
        decode_commitment(bytes(stored))
        return bytes(stored)
    return _extract_commitment(stored)


def _extract_commitment(stored):
    found = []

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "BigRaw" and isinstance(item, str) and item.startswith("0x"):
                    try:
                        raw = bytes.fromhex(item[2:])
                        decode_commitment(raw)
                        found.append(raw)
                    except ValueError:
                        pass
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(stored)
    if len(found) == 1:
        return found[0]
    if isinstance(stored, (bytes, bytearray)) and bytes(stored).startswith(b"noah-fct-c1"):
        return bytes(stored)
    return None


def _bind(config, document):
    validate_round(document)
    genesis = (getattr(config, "genesis_hash", None) or "").removeprefix("0x").lower()
    if genesis != document["genesis_hash"]:
        raise ReportError("miner configuration and forecast round must name the same genesis")
    if config.netuid != document["mining_netuid"]:
        raise ReportError("miner configuration and forecast round mining subnet differ")


def _finalized_number(chain) -> int:
    reader = getattr(chain, "finalized_number", None)
    if callable(reader):
        number = reader()
    else:
        substrate = getattr(chain, "substrate", None)
        if substrate is None:
            raise ReportError("finalized head")
        head = substrate.rpc_request("chain_getFinalizedHead", [])["result"]
        number = substrate.get_block_header(head)["header"]["number"]
        number = int(number, 16) if isinstance(number, str) else number
    if type(number) is not int or number < 0:
        raise ReportError("finalized head")
    return number


def _ppm_map(values, label):
    if not isinstance(values, dict) or not values:
        raise ReportError(label)
    checked = {}
    for key, ppm in values.items():
        if type(key) is int:
            netuid = key
        elif isinstance(key, str) and 1 <= len(key) <= 5 and key.isascii() and key.isdecimal():
            netuid = int(key)
            if str(netuid) != key:
                raise ReportError(label)
        else:
            raise ReportError(label)
        if not 1 <= netuid <= 65535 or netuid in checked:
            raise ReportError(label)
        if type(ppm) is not int or not 0 <= ppm <= 1_000_000:
            raise ReportError(label)
        checked[netuid] = ppm
    return checked


def _status(directory, document):
    return {
        "round_id": round_id(document).hex(),
        "directory": str(directory),
        "commit": _phase_state(directory, "commit") or "not_submitted",
        "reveal": _phase_state(directory, "reveal") or "not_submitted",
    }


def _phase_state(directory, phase):
    path = Path(directory) / f"{phase}.journal"
    if not path.is_file():
        return None
    return read_json(path).get("state")


def _uncertain_phase(directory):
    for phase in _PHASES:
        state = _phase_state(directory, phase)
        if state is not None and state not in TERMINAL:
            return phase
    return None


def _reveal_ready(directory, head):
    if _phase_state(directory, "commit") != "finalized":
        return False
    if _phase_state(directory, "reveal") is not None:
        return False
    document = read_json(directory / "round.json")
    return window_state(head, document) == "open"


def _missed_reveals(root, head):
    missed = 0
    for directory in _round_dirs(root):
        if _phase_state(directory, "commit") != "finalized":
            continue
        if _phase_state(directory, "reveal") is not None:
            continue
        document = read_json(directory / "round.json")
        if window_state(head, document) == "closed":
            missed += 1
    return missed


def _oldest(root, predicate):
    chosen = None
    chosen_block = None
    for directory in _round_dirs(root):
        if not predicate(directory):
            continue
        document = read_json(directory / "round.json")
        block = document["target_block"]
        if chosen is None or block < chosen_block:
            chosen = directory
            chosen_block = block
    return chosen


def _round_dirs(root):
    root = Path(root)
    if not root.exists():
        return []
    return [path.parent for path in sorted(root.glob("*/*/*/*/round.json")) if path.is_file()]


def _sha256(payload: bytes) -> str:
    import hashlib

    return hashlib.sha256(payload).hexdigest()


def _open_journal(path: Path, phase: str, payload_sha256: str):
    from .backing.submit import SubmitError

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        fresh = True
    except FileExistsError:
        fd = os.open(path, os.O_RDWR)
        fresh = False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(fd)
        raise SubmitError("another command holds this phase") from exc
    if fresh:
        body = {"extrinsic_hash": None, "payload_sha256": payload_sha256, "phase": phase, "state": "claimed"}
        _store(fd, body)
        return fd, body, True
    body = _body(fd)
    if body.get("payload_sha256") != payload_sha256 or body.get("phase") != phase:
        os.close(fd)
        raise SubmitError("journal belongs to a different payload")
    return fd, body, False


def _body(fd: int) -> dict:
    os.lseek(fd, 0, os.SEEK_SET)
    raw = os.read(fd, 1_000_000)
    return json.loads(raw.decode()) if raw.strip() else {}


def _store(fd: int, body: dict) -> None:
    from .backing.submit import SubmitError

    data = (json.dumps(body, indent=2, sort_keys=True) + "\n").encode()
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise SubmitError("could not persist submission journal")
        view = view[written:]
    os.fsync(fd)


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True

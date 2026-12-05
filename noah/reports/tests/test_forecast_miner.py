"""Reference forecast miner: separate journal, Day-7 reveal, carry-only example.

Chain objects here are in-memory. No socket, no key file, and no mainnet genesis.
"""

import ast
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from noah.reports import cli, miner
from noah.reports.backing.keys import ss58_encode
from noah.reports.backing.protocol.forecast_preimage import commitment_matches, decode_forecast
from noah.reports.backing.submit import Inclusion, SubmitError
from noah.reports.common import ReportError
from noah.reports.forecast_baselines import carry_baseline, daily_hurdle
from noah.reports.forecast_example import carry_prediction, write_example_forecast
from noah.reports.forecast_miner import (
    INPUT_SCHEMA,
    check_forecast_quota,
    forecast_journal_root,
    forecast_required_space,
    forecast_tick,
    load_forecast_input,
)
from noah.reports.forecast_round import (
    FORECAST_LANE_ENABLED,
    make_round,
    window_state,
)
from noah.reports.forecast_score import MinerInput, ResolvedRound, day_error, score_window
from noah.reports.tests.test_submit import Key

GENESIS = "ab" * 32
HOT = b"\x33" * 32
ORIGIN = {1: 20_000, 4: 5_000, 9: 500, 11: 10}
TRUTH = {1: 10_000, 4: 4_000, 9: 200, 11: 10}
WHEN = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
BASE_BLOCK = 9_000_000


class Chain:
    """Finalized-head double. Broadcast can drop the reply after recording it."""

    def __init__(self, hotkey, netuid=82):
        self.genesis_hash = "0x" + GENESIS
        self.head = BASE_BLOCK
        self.stored = None
        self.sent = []
        self.known = {}
        self.visible = True
        self.lose = False
        self.signs = 0
        self.registered = {(netuid, hotkey)}

    def genesis(self):
        return self.genesis_hash

    def finalized_number(self):
        return self.head

    def is_registered(self, netuid, hotkey):
        return (netuid, hotkey) in self.registered

    def commitment(self, netuid, hotkey):
        return self.stored

    def sign(self, keypair, netuid, variant, payload):
        self.signs += 1
        digest = "0x" + hashlib.sha256(payload).hexdigest()
        handle = {"netuid": netuid, "variant": variant, "payload": payload, "hash": digest}
        return digest, handle

    def broadcast(self, handle):
        inclusion = Inclusion(handle["hash"], "0x" + "cd" * 32, self.head, 0, 0, True)
        self.sent.append(handle)
        self.known[handle["hash"]] = inclusion
        if handle["payload"].startswith(b"noah-fct-c1"):
            self.stored = handle["payload"]
        if self.lose:
            raise ConnectionError("lost reply")
        return inclusion

    def find(self, extrinsic_hash):
        if not self.visible:
            return None
        return self.known.get(extrinsic_hash)

    def finality(self, block_hash, block_number):
        return {"matches": True, "finalized_head": "0x" + "ef" * 32, "canonical_hash": block_hash}


def signer(_config):
    return Key(HOT)


def no_sign(_config):
    raise AssertionError("signer must not load")


def _moment(day_index):
    moment = WHEN + timedelta(days=day_index)
    return moment.date().isoformat(), int(moment.timestamp() * 1000)


def _round(day_index, netuids=(1, 4, 9, 11), mining_netuid=82, block=None):
    day, timestamp = _moment(day_index)
    return make_round(
        genesis_hash=GENESIS,
        mining_netuid=mining_netuid,
        round_date=day,
        block_number=BASE_BLOCK + day_index * 7_200 if block is None else block,
        block_hash=f"{day_index + 1:064x}",
        block_timestamp_ms=timestamp,
        eligible_netuids=list(netuids),
    )


def _config(tmp_path, netuid=82):
    return SimpleNamespace(
        genesis_hash=GENESIS,
        netuid=netuid,
        miner_hotkey=ss58_encode(HOT),
        state_dir=str(tmp_path),
        endpoint="ws://fixture.invalid:9944",
    )


def _file(tmp_path, document, name="forecast.json"):
    path = tmp_path / name
    write_example_forecast(path, document, {netuid: ORIGIN[netuid] for netuid in document["eligible_netuids"]})
    return path


def _submit(config, path, chain, **kwargs):
    kwargs.setdefault("authorized", True)
    kwargs.setdefault("signer_factory", signer)
    return forecast_tick(config, path, chain=chain, **kwargs)


def test_shipping_defaults_stay_off_and_the_size_hook_is_local():
    assert FORECAST_LANE_ENABLED is False
    source = Path(forecast_tick.__code__.co_filename).read_text()
    assert "required_space_for_payload" not in source
    assert "noah.scoring" not in source and "noah.points" not in source
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            assert not isinstance(node.value, float)
    payload = b"noah-fct-c1" + b"\x00" * 68
    # A real envelope is built below; the helper must refuse a truncated one.
    with pytest.raises(ValueError):
        forecast_required_space(payload)


def test_example_generator_scores_zero_edge_and_zero_points(tmp_path):
    document = _round(0)
    path = _file(tmp_path, document)
    loaded = load_forecast_input(path)
    prediction = loaded["prediction_ppm"]
    assert prediction == carry_baseline(prediction)
    assert prediction == carry_prediction(prediction, document["eligible_netuids"])
    assert list(prediction) == list(carry_baseline(prediction))
    miner_error = day_error(prediction, prediction, TRUTH)
    roll = {1: 12_000, 4: 4_200, 9: 250, 11: 10}
    roll_error = day_error(prediction, roll, TRUTH)
    perfect = day_error(prediction, TRUTH, TRUTH)
    assert miner_error > roll_error > perfect == 0
    hurdle = daily_hurdle(miner_error, roll_error)
    assert hurdle == roll_error and hurdle < miner_error
    rounds = [
        ResolvedRound(
            hurdle,
            {"reference": "revealed", "closer": "revealed"},
            {"reference": miner_error, "closer": perfect},
        )
        for _ in range(7)
    ]
    window = score_window(rounds, (MinerInput("reference", True), MinerInput("closer", True)))
    rows = {row.miner_id: row for row in window.miners}
    assert window.status == "ready"
    assert rows["reference"].edge_micronats == 0
    assert rows["reference"].points_milli == 0
    assert rows["closer"].edge_micronats == hurdle
    assert rows["closer"].points_milli > 0


def test_more_than_160_subnets_fail_closed_before_a_chain_call():
    netuids = [netuid for netuid in range(1, 400) if netuid != 82][:161]
    payload = {
        "schema": INPUT_SCHEMA,
        "round": {"eligible_netuids": netuids},
        "origin_ppm": {str(netuid): 1 for netuid in netuids},
        "prediction_ppm": {str(netuid): 1 for netuid in netuids},
    }
    with pytest.raises(ReportError, match="more than 160 subnets fails closed"):
        load_forecast_input(payload)
    with pytest.raises(ValueError, match="more than 160 subnets fails closed"):
        carry_prediction({netuid: 1 for netuid in netuids}, netuids)
    accepted = [netuid for netuid in range(1, 400) if netuid != 82][:160]
    document = _round(0, netuids=tuple(accepted))
    origin = {netuid: 20_000 if netuid < 20 else 5_000 if netuid < 80 else 500 if netuid < 140 else 10 for netuid in accepted}
    # The loader accepts the maximum field. The scorer is not involved.
    loaded = load_forecast_input(
        {
            "schema": INPUT_SCHEMA,
            "round": document,
            "origin_ppm": {str(netuid): origin[netuid] for netuid in accepted},
            "prediction_ppm": {str(netuid): origin[netuid] for netuid in accepted},
        }
    )
    assert len(loaded["prediction_ppm"]) == 160


def test_seven_daily_commits_stay_in_flight_in_their_own_journal(tmp_path):
    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    documents = [_round(day) for day in range(7)]
    directories = []
    for day, document in enumerate(documents):
        # Each round is committed on its own day, inside its 7,200-block commit window.
        chain.head = document["block_number"] + 10
        assert all(window_state(chain.head, earlier) == "not_open" for earlier in documents[:day + 1])
        result = _submit(config, _file(tmp_path, document, f"day-{day}.json"), chain)
        assert result["action"] == "commit" and result["sent"] is True
        assert result["commit"] == "finalized" and result["reveal"] == "not_submitted"
        directories.append(Path(result["directory"]))
    assert len(set(directories)) == 7
    assert len(chain.sent) == 7
    assert all(handle["variant"] == "BigRaw" and handle["payload"].startswith(b"noah-fct-c1") for handle in chain.sent)
    reports = Path(config.state_dir) / "reports"
    assert list(reports.glob("**/*.journal")) == []
    for directory in directories:
        assert "reports" not in directory.parts
        assert directory.is_relative_to(Path(config.state_dir) / "forecast-journals")
        journal = json.loads((directory / "commit.journal").read_text())
        assert journal["state"] == "finalized"
        assert not (directory / "reveal.journal").exists()


def test_commit_is_not_sent_once_the_7200_block_commit_window_has_closed(tmp_path):
    """The validator counts a commit only in [snapshot, snapshot + 7200); the miner sends none after it."""
    from noah.reports.forecast_verification import COMMIT_WINDOW_BLOCKS, commit_status

    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    checks = []

    def quota(netuid, hotkey, required):
        checks.append(required)
        return {"allowed": True, "required_space": required, "genesis_hash": GENESIS}

    chain.forecast_commitment_quota = quota
    document = _round(0)
    path = _file(tmp_path, document)
    close = document["block_number"] + COMMIT_WINDOW_BLOCKS
    assert COMMIT_WINDOW_BLOCKS == 7_200 and commit_status(close, document) == "late"

    # One block past the window, well before the target: nothing is signed, sent or charged.
    for head in (close, close + 1, document["target_block"] - 1):
        chain.head = head
        assert window_state(head, document) == "not_open"
        result = _submit(config, path, chain, signer_factory=no_sign)
        assert result["action"] == "expired" and result["reason"] == "commit_window_closed"
        assert result["sent"] is False and result["commit"] == "not_submitted"
    assert chain.signs == 0 and chain.sent == [] and checks == []
    assert list(Path(config.state_dir).glob("forecast-journals/**/*.journal")) == []
    assert not list(Path(config.state_dir).glob("forecast-journals/**/forecast.json"))
    # Before the snapshot is final it waits; it does not expire.
    chain.head = document["block_number"] - 1
    early = _submit(config, path, chain, signer_factory=no_sign)
    assert early["action"] == "waiting" and early["reason"] == "snapshot_not_final" and chain.signs == 0

    # The last block of the window still commits.
    other = _round(1)
    chain.head = other["block_number"] + COMMIT_WINDOW_BLOCKS - 1
    sent = _submit(config, _file(tmp_path, other, "day-1.json"), chain)
    assert sent["action"] == "commit" and sent["sent"] is True and chain.signs == 1 and checks == [100]
    # A committed round is never reported as expired afterwards.
    chain.head = other["block_number"] + COMMIT_WINDOW_BLOCKS + 5
    parked = _submit(config, _file(tmp_path, other, "day-1.json"), chain, signer_factory=no_sign)
    assert parked["action"] == "waiting" and parked["reason"] == "reveal_not_open" and chain.signs == 1


def test_commit_included_after_the_window_is_recorded_as_failed_and_not_resent(tmp_path):
    from noah.reports.forecast_verification import COMMIT_WINDOW_BLOCKS

    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    document = _round(0)
    path = _file(tmp_path, document)
    chain.head = document["block_number"] + COMMIT_WINDOW_BLOCKS - 1
    real = chain.broadcast

    def slow(handle):                      # sent in time, included one block after the window
        chain.head += 1
        return real(handle)

    chain.broadcast = slow
    with pytest.raises(SubmitError, match="outside the 7200-block commit window"):
        _submit(config, path, chain)
    journal = next(Path(config.state_dir).glob("forecast-journals/**/commit.journal"))
    assert json.loads(journal.read_text())["state"] == "failed"
    again = _submit(config, path, chain, signer_factory=no_sign)
    assert again["action"] == "failed" and again["reason"] == "commit_failed" and again["sent"] is False
    assert chain.signs == 1 and len(chain.sent) == 1


def test_a_missed_reveal_does_not_block_the_next_open_commit(tmp_path):
    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    first = _round(0)
    chain.head = first["block_number"]
    committed = _submit(config, _file(tmp_path, first, "day-0.json"), chain)
    assert committed["commit"] == "finalized"
    chain.head = first["reveal_close_block"]
    later = _round(8)
    assert window_state(chain.head, first) == "closed"
    assert window_state(chain.head, later) == "not_open"
    skipped = _submit(config, _file(tmp_path, later, "day-8.json"), chain)
    assert skipped["action"] == "commit" and skipped["sent"] is True
    assert skipped["missed_reveals"] >= 1
    assert len(chain.sent) == 2


def test_day7_reveal_matches_the_day0_salt_and_restart_does_not_resend(tmp_path):
    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    document = _round(0)
    chain.head = document["block_number"]
    path = _file(tmp_path, document)
    with pytest.raises(ReportError, match="confirmation"):
        forecast_tick(config, path, chain=chain, signer_factory=no_sign)
    assert list(Path(config.state_dir).glob("forecast-journals/**/*.journal")) == []
    committed = _submit(config, path, chain)
    saved = json.loads((Path(committed["directory"]) / "forecast.json").read_text())
    chain.head = document["target_block"] - 1
    waiting = _submit(config, path, chain, signer_factory=no_sign)
    assert waiting["action"] == "waiting" and waiting["sent"] is False and chain.signs == 1
    chain.head = document["target_block"]
    revealed = _submit(config, path, chain)
    assert revealed["action"] == "reveal" and revealed["sent"] is True
    commit_payload = chain.sent[0]["payload"]
    reveal_payload = chain.sent[1]["payload"]
    assert commit_payload == bytes.fromhex(saved["commitment"])
    assert reveal_payload == bytes.fromhex(saved["preimage"])
    assert decode_forecast(reveal_payload).salt == bytes.fromhex(saved["salt"])
    assert commitment_matches(commit_payload, reveal_payload)
    assert len(reveal_payload) == 30 + 3 * len(document["eligible_netuids"])
    assert chain.sent[1]["variant"] == "BigRaw"
    done = _submit(config, path, chain, signer_factory=no_sign)
    assert done["action"] == "complete" and done["sent"] is False
    assert chain.signs == 2 and len(chain.sent) == 2
    chain.head = document["reveal_close_block"]
    # The reveal already landed inside the window; a later head does not resend it.
    assert _submit(config, path, chain, signer_factory=no_sign)["sent"] is False


def test_one_pass_reveals_the_open_window_then_commits_today(tmp_path):
    from noah.reports.forecast_miner import advance_forecast

    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    first = _round(0)
    chain.head = first["block_number"]
    opened = _submit(config, _file(tmp_path, first, "day-0.json"), chain)
    saved = json.loads((Path(opened["directory"]) / "forecast.json").read_text())
    chain.head = first["target_block"]
    second = _round(7)                       # the round whose snapshot is the first round's target
    assert second["block_number"] == first["target_block"]
    assert window_state(chain.head, first) == "open"
    assert window_state(chain.head, second) == "not_open"
    result = advance_forecast(
        config,
        _file(tmp_path, second, "day-1.json"),
        chain=chain,
        authorized=True,
        signer_factory=signer,
    )
    assert [step["action"] for step in result["steps"]] == ["reveal", "commit", "waiting"]
    assert result["sent"] is True
    assert chain.sent[1]["payload"] == bytes.fromhex(saved["preimage"])
    assert commitment_matches(chain.sent[0]["payload"], chain.sent[1]["payload"])
    assert chain.sent[2]["payload"].startswith(b"noah-fct-c1")
    assert len(chain.sent) == 3


def test_uncertain_broadcast_reconciles_without_a_second_signature(tmp_path):
    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    document = _round(0)
    chain.head = document["block_number"]
    path = _file(tmp_path, document)
    chain.lose = True
    with pytest.raises(SubmitError, match="unknown"):
        _submit(config, path, chain)
    assert chain.signs == 1 and len(chain.sent) == 1
    chain.lose = False
    chain.visible = False
    with pytest.raises(SubmitError, match="unknown"):
        _submit(config, path, chain, authorized=False, signer_factory=no_sign)
    chain.visible = True
    recovered = _submit(config, path, chain, authorized=False, signer_factory=no_sign)
    assert recovered["action"] == "reconciled"
    assert recovered["sent"] is False
    assert recovered["commit"] == "finalized"
    assert chain.signs == 1 and len(chain.sent) == 1
    # The recovered commit is final, so the same file does not sign again.
    chain.head = document["block_number"]
    parked = _submit(config, path, chain, signer_factory=no_sign)
    assert parked["sent"] is False and chain.signs == 1


def test_quota_hook_uses_the_forecast_size_and_refuses_without_signing(tmp_path, monkeypatch):
    from noah.reports.backing import commitment_quota

    def forbid(*_args, **_kwargs):
        raise AssertionError("report allowlist must not size a forecast")

    monkeypatch.setattr(commitment_quota, "required_space_for_payload", forbid)
    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    document = _round(0)
    chain.head = document["block_number"]
    seen = []

    def deny(netuid, hotkey, required):
        seen.append((netuid, hotkey, required))
        return {"allowed": False, "required_space": required, "genesis_hash": GENESIS, "source": "slice3"}

    chain.forecast_commitment_quota = deny
    result = _submit(config, _file(tmp_path, document), chain)
    assert result["action"] == "waiting" and result["reason"] == "commitment_quota"
    assert result["sent"] is False and chain.signs == 0 and chain.sent == []
    assert seen[0][2] == 100
    local = check_forecast_quota(
        SimpleNamespace(),
        mining_netuid=82,
        hotkey=config.miner_hotkey,
        payload=bytes.fromhex(json.loads(Path(result["directory"], "forecast.json").read_text())["commitment"]),
        genesis_hash=GENESIS,
    )
    assert local["allowed"] is True and local["source"] == "forecast_payload_space" and local["required_space"] == 100


def test_journal_dir_flag_and_env_stay_outside_report_state(tmp_path, monkeypatch):
    config = _config(tmp_path)
    chain = Chain(config.miner_hotkey)
    document = _round(0)
    chain.head = document["block_number"]
    path = _file(tmp_path, document)
    custom = tmp_path / "custom-forecast"
    result = _submit(config, path, chain, journal_dir=custom)
    assert Path(result["directory"]).is_relative_to(custom)
    assert not (tmp_path / "forecast-journals").exists()
    other = tmp_path / "from-env"
    monkeypatch.setenv("NOAH_FORECAST_JOURNAL_DIR", str(other))
    second = _round(1)
    chain.head = second["block_number"]
    moved = _submit(config, _file(tmp_path, second, "next.json"), chain)
    assert Path(moved["directory"]).is_relative_to(other)
    with pytest.raises(ReportError, match="outside report"):
        forecast_journal_root(config, Path(config.state_dir) / "reports")
    from noah.reports.backing.protocol.policy import MAINNET_GENESIS

    chain.genesis_hash = MAINNET_GENESIS
    with pytest.raises(SubmitError, match="Mainnet"):
        _submit(config, path, chain, journal_dir=custom)


def test_schedule_loop_commits_only_when_the_forecast_file_is_present(tmp_path, monkeypatch):
    from noah.reports.schedule_runner import scheduled_tick
    from noah.reports.tests.test_schedule import ANCHOR, schedule

    value = schedule()
    config = SimpleNamespace(
        genesis_hash=value["genesis_hash"],
        netuid=2,
        ark_coldkey=ss58_encode(bytes.fromhex(value["ark_coldkey"])),
        validator_hotkey=ss58_encode(bytes.fromhex(value["ark_validator_hotkey"])),
        miner_hotkey=ss58_encode(HOT),
        state_dir=str(tmp_path),
        endpoint="ws://fixture.invalid:9944",
    )
    document = _round(0, netuids=(1, 4, 9), mining_netuid=2)
    document["genesis_hash"] = value["genesis_hash"]
    # make_round already validated the previous genesis. Rebuild against the schedule genesis.
    day, timestamp = _moment(0)
    document = make_round(
        genesis_hash=value["genesis_hash"],
        mining_netuid=2,
        round_date=day,
        block_number=BASE_BLOCK,
        block_hash=f"{1:064x}",
        block_timestamp_ms=timestamp,
        eligible_netuids=[1, 4, 9],
    )
    path = tmp_path / "forecast.json"
    write_example_forecast(path, document, {1: 20_000, 4: 5_000, 9: 500})
    chain = Chain(config.miner_hotkey, netuid=2)
    chain.genesis_hash = "0x" + value["genesis_hash"]
    chain.head = document["block_number"]
    chain.finalized_time_ms = lambda: (ANCHOR + 100) * 1000

    def forbid(*_args, **_kwargs):
        raise AssertionError("forecast lane must stay idle without a file")

    monkeypatch.setattr(miner, "forecast_submit_tick", forbid)
    idle = scheduled_tick(config, value, chain=chain, authorized=True)
    assert idle["action"] == "waiting" and idle["sent"] is False and "forecast" not in idle
    from noah.reports.forecast_miner import forecast_tick as real_tick

    def forward(*args, **kwargs):
        kwargs.setdefault("signer_factory", signer)
        return real_tick(*args, **kwargs)

    monkeypatch.setattr(miner, "forecast_submit_tick", forward)
    live = scheduled_tick(
        config, value, chain=chain, authorized=True, forecast_file=path, forecast_journal_dir=tmp_path / "lane"
    )
    assert live["action"] == "waiting" and live["sent"] is True
    assert live["forecast"]["steps"][0]["action"] == "commit"
    assert live["forecast"]["sent"] is True
    assert list((Path(config.state_dir) / "reports").glob("**/*.journal")) == []
    assert list((tmp_path / "lane").glob("**/commit.journal"))


def test_cli_forecast_flags_are_opt_in(tmp_path, monkeypatch):
    from noah.deposits.assistant import config as config_module

    path = tmp_path / "schedule.json"
    path.write_text("{}")
    forecast = tmp_path / "forecast.json"
    forecast.write_text("{}")
    journal = tmp_path / "journals"
    configuration = SimpleNamespace(state_dir=str(tmp_path))
    monkeypatch.setattr(config_module, "load_config", lambda _path: configuration)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    calls = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return {"sent": False, "action": "waiting"}

    monkeypatch.setattr("noah.reports.schedule_runner.scheduled_tick", record)
    assert cli.main(["miner", "run", "--schedule", str(path)]) == 0
    assert calls == [((configuration, {}), {"authorized": False, "allow_mainnet": False})]
    calls.clear()
    assert cli.main([
        "miner", "run", "--schedule", str(path), "--yes",
        "--forecast-file", str(forecast), "--forecast-journal-dir", str(journal),
    ]) == 0
    assert calls == [(
        (configuration, {}),
        {
            "authorized": True,
            "allow_mainnet": False,
            "forecast_file": forecast,
            "forecast_journal_dir": journal,
        },
    )]
    calls.clear()
    monkeypatch.setenv("NOAH_FORECAST_FILE", str(forecast))
    monkeypatch.setenv("NOAH_FORECAST_JOURNAL_DIR", str(journal))
    assert cli.main(["miner", "run", "--schedule", str(path)]) == 0
    forwarded = calls[0][1]
    assert forwarded["forecast_file"] == forecast
    assert forwarded["forecast_journal_dir"] == journal
    parsed = cli.parser().parse_args(["miner", "run", "--schedule", str(path)])
    assert parsed.forecast_file is None and parsed.forecast_journal_dir is None


def test_implicit_forecast_paths_cannot_escape_miner_state(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    outside = tmp_path / "operator-private"
    outside.mkdir()
    (state / "alias").symlink_to(outside, target_is_directory=True)
    config = _config(state)

    for path in ("../operator-private", "alias", str(outside)):
        monkeypatch.setenv("NOAH_FORECAST_JOURNAL_DIR", path)
        with pytest.raises(ReportError, match="inside the miner state directory"):
            forecast_journal_root(config)

    assert forecast_journal_root(config, outside) == outside


def test_hosted_forecast_builds_private_miner_input_after_verification(tmp_path, monkeypatch):
    import sr25519
    from noah.reports import forecast_archive
    from noah.reports.forecast_miner import build_forecast_input
    from noah.reports.forecast_round_doc import signature_payload, unsigned_publication
    from noah.reports.forecast_state import canonical

    document = make_round(genesis_hash=GENESIS, mining_netuid=82, round_date=WHEN.date().isoformat(),
                          block_number=BASE_BLOCK, block_hash="b" * 64,
                          block_timestamp_ms=int(WHEN.timestamp() * 1000), eligible_netuids=[4, 9])
    stamp = document["round_date"]
    pair = sr25519.pair_from_seed(bytes([42]) * 32)
    config = SimpleNamespace(genesis_hash="0x" + GENESIS, netuid=82, endpoint="archive",
                             assignments_url="https://assignments.example/miner-assignment/{week}.json",
                             assignment_signer_public_key=pair[0].hex())
    signed = unsigned_publication(document, trusted_public_key=config.assignment_signer_public_key)
    signed["signature"] = sr25519.sign(pair, signature_payload(signed)).hex()
    output = tmp_path / "input.json"
    heights = []
    closes = []

    class Archive:
        def genesis_hash(self):
            return GENESIS

        def finalized_head(self):
            return BASE_BLOCK

        def block_ref(self, height):
            assert height == BASE_BLOCK
            return {"hash": document["block_hash"], "timestamp_ms": document["block_timestamp_ms"]}

        def emission_sample(self, height):
            heights.append(height)
            return {4: (1, 0), 9: (2, 1), 6: (9, 0)}

    def connect(endpoint, *, auto_discover):
        assert endpoint == "archive" and auto_discover is False
        return SimpleNamespace(close=lambda: closes.append(True))

    def download(url, limit):
        assert url == f"https://assignments.example/miner-assignment/forecast/{stamp}.json"
        assert limit == 64 * 1024
        return canonical(signed)

    monkeypatch.setattr(forecast_archive, "SubstrateArchiveSource", lambda chain, mining_netuid: Archive())
    predictions = tmp_path / "predictions.json"
    predictions.write_text('{"4":200000,"9":800000}')
    summary = build_forecast_input(config, stamp, output, download=download, connect=connect,
                                   prediction_file=predictions)
    assert summary["round_id"] == signed["round_id"] and summary["sent"] is False
    assert output.stat().st_mode & 0o777 == 0o600
    assert load_forecast_input(output) == {"round": document, "origin_ppm": {4: 250000, 9: 750000},
                                          "prediction_ppm": {4: 200000, 9: 800000}}
    assert heights == list(range(BASE_BLOCK, BASE_BLOCK - 7200, -360)) and closes == [True]
    assert build_forecast_input(config, stamp, output, download=download, connect=connect,
                                prediction_file=predictions) == summary

    bad = tmp_path / "bad.json"
    signed["signature"] = "0" * 128
    with pytest.raises(ValueError, match="round signature"):
        build_forecast_input(config, stamp, bad, download=download,
                             connect=lambda *_a, **_k: pytest.fail("unverified chain access"))
    assert not bad.exists()

"""Offline public forecast feed: schema-valid, dated + latest, no network, no upload."""

import copy
import hashlib
import json
import socket

import pytest

from noah.chain.ss58 import address_of
from noah.reports import cli, forecast_public_export as export, forecast_public_export_cli as export_cli
from noah.reports.forecast_collector import round_path
from noah.reports.forecast_int_math import score_error
from noah.reports.tests import forecast_chain_fixture as f

A, B, C, OWNER, IDLE = (f.hotkey(i) for i in (1, 2, 3, 4, 5))
ROSTER = [{"uid": uid, "hotkey": address_of(bytes.fromhex(key)), "eligible": eligible}
          for uid, key, eligible in ((7, A, True), (3, B, True), (11, C, True), (0, OWNER, False), (20, IDLE, True))]
WHEN = "2027-01-20T01:00:00Z"


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    """Nine rounds, day 1 void. A perfect; B misses day 5; C worse than A; OWNER perfect; IDLE silent."""
    root = tmp_path_factory.mktemp("state")
    f.build_state(root, 9, {
        A: lambda day: 0, B: lambda day: "skip" if day == 5 else 2_000,
        C: lambda day: 5_000, OWNER: lambda day: 0,
    }, void_days={1})
    return root


def feed(state, **changes):
    arguments = dict(roster=ROSTER, spec_version=497, generated_at=WHEN)
    arguments.update(changes)
    return export.build_feed(state, **arguments)


# ------------------------------------------------------------ schema --------

def test_schema_copy_is_the_frozen_schema_with_one_documented_number_changed():
    text = export.SCHEMA_PATH.read_text()
    assert text.count('"maximum": 9210440') == 1 and "9210340" not in text
    restored = text.replace('"maximum": 9210440', '"maximum": 9210340')
    assert hashlib.sha256(restored.encode()).hexdigest() == export.FROZEN_SCHEMA_SHA256
    assert export.load_schema()["$defs"]["micronats"]["maximum"] == export.MICRONATS_MAX == 9_210_440
    assert export.load_schema()["$id"] == "noah.forecast.public.v1"


def test_the_bumped_limit_is_the_true_largest_error_and_is_not_clamped():
    assert score_error(1_000_000, 0) == score_error(0, 1_000_000) == 9_210_440   # ln(1,000,100 / 100)
    assert export.FROZEN_MICRONATS_MAX == 9_210_340 < 9_210_440
    schema = export.load_schema()
    frozen = json.loads(json.dumps(schema)); frozen["$defs"]["micronats"]["maximum"] = 9_210_340
    probe = {"$ref": "#/$defs/micronats", "$defs": schema["$defs"]}
    assert export._errors(9_210_440, probe, schema, "$") == []
    assert export._errors(9_210_441, probe, schema, "$") == ["$: above maximum"]
    assert export._errors(9_210_440, probe, frozen, "$") == ["$: above maximum"]   # why the frozen file needs the change


def test_exported_feed_validates_against_the_schema(state):
    document = feed(state)
    assert export.schema_errors(document) == []
    assert export.validate_feed(document) is document
    assert (document["schema"], document["data_mode"], document["sample_notice"]) == (
        "noah.forecast.public.v1", "live", None)
    assert document["chain"] == {"network": "finney", "genesis_hash": "0x" + f.GENESIS, "spec_version": 497}
    assert document["mining_netuid"] == 82 and document["generated_at"] == WHEN
    assert document["protocol"]["reward_policy"] == "bonus-110-split-v1"
    assert document["protocol"]["baseline_version"] == "spot-only-no-burn-integer-v2"


@pytest.mark.parametrize("change", [
    lambda d: d.__setitem__("extra", 1),
    lambda d: d.__setitem__("data_mode", "preview"),
    lambda d: d.__setitem__("sample_notice", "x" * 30),                 # live must carry null
    lambda d: d["chain"].__setitem__("genesis_hash", "0x" + "11" * 32),
    lambda d: d.__setitem__("mining_netuid", 81),
    lambda d: d["protocol"].__setitem__("horizon_blocks", 50_401),
    lambda d: d["rounds"][0].__setitem__("status", "void"),
    lambda d: d["rounds"][0]["snapshot"].__setitem__("hash", "9d2b"),
    lambda d: d["rounds"][0].__setitem__("baselines", None),            # resolved needs baselines
    lambda d: d["rounds"][1].__setitem__("baselines", d["rounds"][0]["baselines"]),   # unresolved must not
    lambda d: d["rounds"][-1]["subnets"][0].__setitem__("origin_ppm", 1_000_001),
    lambda d: d["leaderboard"]["entries"][0].__setitem__("rank", None),
    lambda d: d["leaderboard"]["entries"][0]["rounds"].pop(),           # scored needs 7 rounds
    lambda d: d["leaderboard"]["entries"][-1].__setitem__("forecast_points_milli", 5),
    lambda d: d["leaderboard"]["entries"][0]["miner"].__setitem__("hotkey", "0x" + "ab" * 32),
    lambda d: d["leaderboard"]["entries"][0].__setitem__("forecast_points_milli", 100_001),
    lambda d: d.__setitem__("generated_at", "2027-01-20 01:00:00"),
    lambda d: d["rounds"][0]["baselines"].__setitem__("carry_micronats", 9_210_441),
])
def test_schema_check_refuses_each_kind_of_wrong_document(state, change):
    document = copy.deepcopy(feed(state))
    change(document)
    assert export.schema_errors(document)
    with pytest.raises(export.ForecastExportError, match="does not match the schema"):
        export.validate_feed(document)


def test_cross_field_rules_stated_in_words_are_enforced(state):
    for change in (
        lambda d: d["rounds"].reverse(),
        lambda d: d["rounds"][0]["participation"].__setitem__("revealed", 99),
        lambda d: d["rounds"][-1]["group_counts"].__setitem__("tail", 9),
        lambda d: d["rounds"][-1]["subnets"][0].__setitem__("group", "tail"),
        lambda d: d["rounds"][0]["baselines"].__setitem__("hurdle_micronats", 1),
        lambda d: d["rounds"][0]["target"].__setitem__("number", 5),
        lambda d: d["leaderboard"]["entries"].reverse(),
        lambda d: d["leaderboard"]["entries"][0]["rounds"][0].__setitem__("hurdle_micronats", 7),
    ):
        document = copy.deepcopy(feed(state))
        change(document)
        assert export.schema_errors(document) == []          # shape alone does not catch these
        with pytest.raises(export.ForecastExportError):
            export.validate_feed(document)


def test_unsupported_schema_keyword_is_refused_not_ignored():
    with pytest.raises(export.ForecastExportError, match="unsupported schema keyword"):
        export.schema_errors({}, {"type": "object", "patternProperties": {}})


# ----------------------------------------------------------- content --------

def test_rounds_report_resolved_and_unresolved_without_inventing_zeros(state):
    rounds = feed(state)["rounds"]
    assert [r["round_date"] for r in rounds] == [f.round_date(day) for day in range(9)]
    assert [r["status"] for r in rounds] == ["resolved", "unresolved"] + ["resolved"] * 7
    void = rounds[1]
    assert void["baselines"] is None and void["subnets"] is None
    assert void["target"] == {"number": f.snapshot_block(1) + 50_400, "hash": None, "timestamp_ms": None}
    assert void["eligible_count"] == 12 and void["participation"] == {"committed": 0, "revealed": 0}
    first = rounds[0]
    assert first["subnets"] is None                                    # older than the detail window
    assert first["participation"] == {"committed": 4, "revealed": 4}
    assert first["group_counts"] == {"large": 5, "mid": 3, "near": 2, "tail": 2}
    last = rounds[-1]
    assert [row["netuid"] for row in last["subnets"]] == f.ELIGIBLE
    assert rounds[5]["participation"] == {"committed": 4, "revealed": 3}   # B's missing reveal
    # The latest 8 rounds carry detail; the void one among them has none to show.
    assert [r["subnets"] is not None for r in rounds] == [False, False] + [True] * 7
    assert export.DETAIL_ROUNDS == 8


def test_leaderboard_ranks_scored_miners_and_withholds_a_broken_window(state):
    board = feed(state)["leaderboard"]
    # Window: the 7 resolved rounds among days 2..8 (day 1 is void and skipped).
    assert board["as_of_round_date"] == f.round_date(8)
    assert board["window"] == {"first_round_date": f.round_date(2), "last_round_date": f.round_date(8),
                               "resolved_rounds": 7}
    assert [e["miner"]["uid"] for e in board["entries"]] == [7, 11, 3]
    first, second, withheld = board["entries"]
    assert (first["rank"], first["status"]) == (1, "scored")
    assert first["error_7d_micronats"] == 0 and first["edge_micronats"] == board["hurdle_7d_micronats"]
    # floor(100,000 x edge / max(best_edge, 50,000)): the 50,000 floor applies to a small best edge.
    for entry in (first, second):
        assert entry["forecast_points_milli"] == (
            100_000 * entry["edge_micronats"]) // max(board["best_edge_micronats"], 50_000)
    assert (second["rank"], second["status"]) == (2, "scored")
    assert 0 < second["forecast_points_milli"] < first["forecast_points_milli"] <= 100_000
    assert board["best_edge_micronats"] == first["edge_micronats"] >= second["edge_micronats"]
    assert (withheld["rank"], withheld["status"], withheld["forecast_points_milli"]) == (
        None, "withheld_missing_reveal", 0)
    assert withheld["error_7d_micronats"] is None and withheld["edge_micronats"] is None
    statuses = [r["reveal_status"] for r in withheld["rounds"]]
    assert statuses.count("missing") == 1 and statuses.count("revealed") == 6
    assert all((r["error_micronats"] is None) == (r["reveal_status"] != "revealed") for r in withheld["rounds"])
    text = json.dumps(board)
    assert address_of(bytes.fromhex(OWNER)) not in text and address_of(bytes.fromhex(IDLE)) not in text
    assert all(key not in text for key in (A, B, C, OWNER))              # no raw public keys either


def test_short_history_is_reported_as_insufficient_with_zero_points(tmp_path):
    f.build_state(tmp_path, 3, {A: lambda day: 0})
    document = feed(tmp_path)
    board = document["leaderboard"]
    assert board["window"]["resolved_rounds"] == 3 and board["hurdle_7d_micronats"] is None
    assert board["best_edge_micronats"] is None
    assert [(e["status"], e["rank"], e["forecast_points_milli"], len(e["rounds"])) for e in board["entries"]] == [
        ("insufficient_history", None, 0, 3)]


def test_exporter_refuses_bad_inputs_and_altered_state(tmp_path, state):
    with pytest.raises(export.ForecastExportError, match="no retained forecast round"):
        feed(tmp_path)
    for bad in ("2027-01-20", "2027-13-01T00:00:00Z", None, "2027-01-20T01:00:00+00:00"):
        with pytest.raises(export.ForecastExportError, match="generation time"):
            feed(state, generated_at=bad)
    for bad in (0, "497", True):
        with pytest.raises(export.ForecastExportError, match="spec version"):
            feed(state, spec_version=bad)
    with pytest.raises(export.ForecastExportError, match="duplicate roster identity"):
        feed(state, roster=ROSTER + [{**ROSTER[0], "uid": 99}])
    with pytest.raises(export.ForecastExportError, match="roster"):
        feed(state, roster=[{"uid": 1, "hotkey": "not-an-address", "eligible": True}])
    f.build_state(tmp_path, 2, {A: lambda day: 0})
    path = round_path(tmp_path, f.round_date(1))
    path.write_bytes(path.read_bytes().replace(b'"status":"revealed"', b'"status":"late"'))
    with pytest.raises(export.ForecastExportError, match="forecast state"):
        feed(tmp_path)


# ------------------------------------------------------ files and CLI -------

def test_dated_and_latest_files_are_written_and_a_changed_dated_file_is_refused(tmp_path, state):
    out = tmp_path / "public"
    result = export.export_feed(state, roster=ROSTER, spec_version=497, generated_at=WHEN)
    assert result["dated_filename"] == "noah-forecast-2027-01-20.json" and result["latest_filename"] == "latest.json"
    written = export.write_feed(out, result)
    assert written["dated_file_created"] is True
    dated, latest = out / "noah-forecast-2027-01-20.json", out / "latest.json"
    assert dated.read_bytes() == latest.read_bytes() == result["json_bytes"]
    assert hashlib.sha256(dated.read_bytes()).hexdigest() == result["sha256"]
    assert export.schema_errors(json.loads(latest.read_bytes())) == []
    assert sorted(p.name for p in out.iterdir()) == ["latest.json", "noah-forecast-2027-01-20.json"]
    assert export.write_feed(out, result)["dated_file_created"] is False       # exact retry
    changed = export.export_feed(state, roster=ROSTER, spec_version=498, generated_at=WHEN)
    with pytest.raises(export.ForecastExportError, match="not overwritten"):
        export.write_feed(out, changed)
    assert dated.read_bytes() == latest.read_bytes() == result["json_bytes"]   # neither file moved
    next_day = export.export_feed(state, roster=ROSTER, spec_version=497, generated_at="2027-01-21T01:00:00Z")
    export.write_feed(out, next_day)
    assert latest.read_bytes() == next_day["json_bytes"] and dated.read_bytes() == result["json_bytes"]


def arguments(tmp_path, state, out=None):
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps(ROSTER))
    return ["validator", "export-forecast-public", "--state", str(state), "--roster", str(roster),
            "--spec-version", "497", "--generated-at", WHEN, "--out", str(out or tmp_path / "public")]


def test_cli_runs_offline_and_reports_no_publication(tmp_path, state, capsys, monkeypatch):
    seen = []
    original = export.export_feed

    def guarded(*args, **kwargs):
        for attempt in (lambda: socket.create_connection(("127.0.0.1", 9)),
                        lambda: socket.getaddrinfo("example.invalid", 443),
                        lambda: socket.socket().connect(("127.0.0.1", 9))):
            with pytest.raises(Exception, match="offline network access refused"):
                attempt()
            seen.append("refused")
        return original(*args, **kwargs)

    monkeypatch.setattr(export, "export_feed", guarded)
    assert cli.main(arguments(tmp_path, state)) == 0
    assert seen == ["refused"] * 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "PREPARED" and result["publication_performed"] is False
    assert result["feed_schema"] == "noah.forecast.public.v1" and result["rounds"] == 9
    assert result["leaderboard_entries"] == 3 and result["dated_file_created"] is True
    public = tmp_path / "public"
    assert hashlib.sha256((public / "latest.json").read_bytes()).hexdigest() == result["feed_sha256"]
    assert socket.create_connection.__module__ == "socket"                # the guard is removed afterwards


def test_cli_keeps_private_state_and_public_output_apart(tmp_path, state):
    parser_args = cli.parser().parse_args(arguments(tmp_path, state, out=state / "public"))
    with pytest.raises(export.ForecastExportError, match="separate trees"):
        export_cli.execute(parser_args)
    inside = cli.parser().parse_args(arguments(tmp_path, state, out=tmp_path))
    with pytest.raises(export.ForecastExportError, match="private roster inside public output"):
        export_cli.execute(inside)
    with pytest.raises(SystemExit):
        cli.parser().parse_args(arguments(tmp_path, state)[:-2])           # --out is required
    source = open(export.__file__).read() + open(export_cli.__file__).read()
    for word in ("urllib", "requests", "boto", "http.client", "upload(", "subprocess"):
        assert word not in source

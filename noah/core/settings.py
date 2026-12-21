"""Reading the validator's settings, and refusing the ones that only look fine.

Settings are read once, at startup, before anything connects to a chain. The
job here is not to be helpful about bad input. It is to stop the validator
starting at all when a setting is wrong, because every alternative to stopping
is worse: a validator that guesses publishes weights, and a published weight
vector cannot be taken back.

Three refusals carry most of the weight, and none of them is about a value
being absent. Absence is easy. These are about values that a lenient reader
would accept and a human would misread.

**The subnet number has no safe default.** Zero is not a placeholder on this
chain, it is the root subnet. Substituting it for an unset value would aim a
weight vector at an entirely different subnet, and nothing about the run would
look unusual. So an unset subnet number stops the validator by name.

**A safety flag written in good faith can read as off.** The twin-proof gate is
what stops the validator publishing when the two scoring implementations
disagree. Compared with the string "true", a file saying `True` reads as false
and the gate is gone, with the operator believing they switched it on. Only
known spellings are accepted, in any case, and anything else is refused rather
than treated as off.

**A typo in a setting's NAME is the same hazard as a typo in its value.** A line
reading `NOAH_REQUIRE_TWIN_PROF=false` sets nothing, leaves the real gate at
whatever it would otherwise be, and produces a run identical to one where the
line is absent. Unknown settings beginning with our own prefix are refused, with
a suggestion of the name that was probably meant.

No key material passes through here, ever. These settings hold the NAME of a
wallet and the NAME of a hotkey inside it, which is all that is needed to ask
the wallet software to sign. A mnemonic, a seed or a private key never appears
in this module, in the example file, or in any log line the validator writes.
"""

import difflib
import os
import re
import stat
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional

PREFIX = "NOAH_"

NETWORKS = ("finney", "test", "local")
LOG_LEVELS = ("debug", "info", "warning", "error")

# Sealed publication is the default. Direct publication is an explicit mode
# for a chain configured without commit/reveal; startup policy gates still apply.
PUBLISH_MODES = ("sealed", "direct")
PUBLISH_MODE_DEFAULT = "sealed"

# Only these two, in any case. Accepting "yes", "on" or "1" as well would be
# leniency bought for nothing: it widens what the file can say without making
# any wrong value safe, and this module's whole argument is that a settings
# reader should refuse what it was not given rather than interpret it.
TRUE_SPELLINGS = ("true",)
FALSE_SPELLINGS = ("false",)

# Digits and nothing else. Python's int() would read "2_0" as 20 and "  20  "
# as 20, neither of which a person scanning the file would see, so the shape is
# checked before the conversion.
WHOLE_NUMBER = re.compile(r"^[0-9]+$")

KEYS = (
    "NOAH_RUNTIME_APPROVALS",
    "NOAH_RUNTIME_APPROVAL_KEY",
    "NOAH_SCORING_MODE",
    "NOAH_POINTS_POLICY",
    "NOAH_REPORT_GATE_ENABLED",
    "NOAH_REPORT_GATE_POLICY",
    "NOAH_REPORT_REWARD",
    "NOAH_FORECAST_LANE_ENABLED",
    "NOAH_FORECAST_PUBLISH_ROUNDS",
    "NOAH_FORECAST_ROUND_SIGNER",
    "NOAH_FORECAST_ROUND_DOCUMENTS",
    "NOAH_FORECAST_ARCHIVE_ENDPOINT_FILE",
    "NOAH_REPORT_SOURCE_HANDOFF",
    "NOAH_REPORT_SOURCE_HANDOFF_SHA256",
    "NOAH_WEEKLY_ASSIGNMENTS",
    "NOAH_WEEKLY_ASSIGNMENT_SIGNING_KEY_FILE",
    "NOAH_LATE_JOINER_PUBLISH",
    "NOAH_LATE_JOINER_SCORING",
    "NOAH_BURN_ALLOCATION_BPS",
    # Interpreter override owned by reports.dispatch and report test scripts.
    # Runtime-only: Settings never reads/executes it or changes scoring from it.
    "NOAH_REPORT_PYTHON",
    "NOAH_STARTER_ENTRY_SNAPSHOT",
    "NOAH_WALLET_NAME",
    "NOAH_WALLET_HOTKEY",
    "NOAH_NETWORK",
    "NOAH_NETUID",
    "NOAH_CHAIN_ENDPOINT",
    "NOAH_LOG_LEVEL",
    "NOAH_SCORE_INTERVAL_BLOCKS",
    "NOAH_WEIGHT_INTERVAL_BLOCKS",
    "NOAH_SETTLE_BLOCKS",
    "NOAH_REQUIRE_TWIN_PROOF",
    "NOAH_LOCAL_GENESIS",
    # The second, independent chain endpoint the real chain adapter
    # (noah/core/chain_adapter.py, #436) needs to build a dual-sourced
    # AgreeingChain. The identical name neurons/miner.py's own
    # SECOND_ENDPOINT_VAR already reads for the census's sources_agree
    # check -- this is the same physical second connection, not a second,
    # separately-configured value for it. Optional here: unset means "no
    # second source configured", and the adapter refuses to build a
    # single-sourced read path rather than silently accepting one.
    "NOAH_ENDPOINT_2",
    # Optional: the path of a file holding the value NOAH_ENDPOINT_2 would
    # carry, for an endpoint whose URL contains an access key. Set this or
    # NOAH_ENDPOINT_2, never both.
    "NOAH_ENDPOINT_2_FILE",
    # The four settings issue #566 wires into build_chain_adapter, each
    # optional here for the identical reason NOAH_ENDPOINT_2 is: the gate,
    # a dry run and survey() all need to work with none of these set, and
    # build_chain_adapter is where an absence becomes a real, named refusal
    # (ChainAdapterRefused, itself a SettingsError) rather than a startup
    # crash. All four reuse an EXISTING name from neurons/miner.py wherever
    # one already exists for the identical physical fact, rather than
    # inventing a second, separately-configured value for it -- the same
    # reasoning NOAH_ENDPOINT_2 above already states.
    #
    # The Ark's own coldkey -- neurons/miner.py's ARK_ADDRESS_VAR, unchanged.
    "NOAH_ARK_ADDRESS",
    # The designated Ark Validator's own hotkey (issue #282 item 4/4a,
    # #302) -- the SAME name scripts/daily_deposit_service.py's own
    # _resolve_validator_hotkey already reads for the identical physical
    # fact on the writer/submission side. Optional here, like
    # NOAH_ARK_ADDRESS: noah.core.chain_adapter.build_chain_adapter fails
    # closed by name when a mainnet deployment has none configured, rather
    # than this module refusing a legitimate local/test run that never
    # touches deposits.
    "NOAH_VALIDATOR_HOTKEY",
    # A JSON file carrying this subnet's real scoring dials -- neurons/
    # miner.py's DIALS_JSON_VAR, unchanged. See noah.core.chain_adapter's
    # own _real_dials (ported from, and kept in sync with, miner.py's
    # function of the same name -- see that function's own docstring for
    # why it is ported rather than imported) for exactly what shape this
    # file must be and where its ruled values come from
    # (the selected parameter profile).
    "NOAH_DIALS_JSON",
    # The settled M1-revised parameters profile (ticket #112): a JSON file
    # carrying the entry-deposit threshold and ongoing seat-holding floor,
    # among other scoring dials -- noah.scoring.parameters.load_parameters(),
    # the SINGLE canonical reader of this file, reads it directly via
    # os.environ, never through this Settings mapping (see that module's own
    # docstring, and noah.config.profile.entry_deposit_rao()/
    # ongoing_hold_rao(), which delegate to it and are what
    # noah.deposits.entry_gate/noah.deposits.d143/noah.core.chain_adapter's
    # own EntryDepositAmountMismatched cross-check actually call). Listed
    # here only so a real, documented line in .env.validator is never
    # refused as an unknown/typo'd NOAH_ setting -- the identical reason
    # NOAH_RUNTIME_ROOT below is listed but not a Settings dataclass field.
    "NOAH_PARAMETERS_JSON",
    # Where this validator's own local history store lives. Reuses
    # neurons/miner.py's own HISTORY_DB_VAR name for the override, but NOT
    # its default path: the validator gets its own default, under a
    # different base directory, so a miner and a validator running on the
    # same machine for the same Ark do not silently open and write the
    # SAME sqlite file from two independent processes unless an operator
    # explicitly names one path for both (see
    # noah.core.chain_adapter._default_validator_history_db_path's own
    # docstring).
    "NOAH_HISTORY_DB",
    # How many blocks apart _sample_holdings's own stride reads a wallet's
    # position. NOT a chain fact and not read from parameters.yaml: no
    # ruled value exists for it anywhere in this project, and
    # noah/chain/store.py's own module docstring says so directly --
    # "[the holding requirement,] over what stretch of time, is not
    # settled." An operator-configured value, refused when absent rather
    # than defaulted to a number invented here -- see
    # noah.core.chain_adapter.HoldingStrideNotConfigured's own docstring.
    "NOAH_HOLDING_STRIDE_BLOCKS",
    # The first scored UTC day on which coldkey-swap lineage carries a miner's
    # history to its new coldkey (noah.chain.coldkey_lineage). Unset by
    # default: every day scores exactly as before, byte for byte.
    "NOAH_COLDKEY_LINEAGE_FROM_DAY",
    # The ruled, flat entry-deposit amount [P-020: "500 NOAH held to
    # register; 100 of it becomes the first Ark deposit"], in rao. The
    # identical "not a chain fact, not hardcoded, not read from
    # parameters.yaml (a different repository from the one this code ships
    # in)" reasoning NOAH_DIALS_JSON's own comment above already gives --
    # noah.core.chain_adapter._entry_deposits_for uses it to recognise
    # which of a coldkey's real, observed NOAH deposits IS its entry
    # deposit, never to invent one that was not observed (#570). Optional
    # here for the identical reason every #566 setting above is: the gate,
    # a dry run and survey() all need to work with it unset, and
    # build_chain_adapter is where an absence becomes a real, named
    # refusal (EntryDepositAmountNotWired) rather than a startup crash.
    "NOAH_ENTRY_DEPOSIT_RAO",
    # The evidence writer reads this override directly from the environment.
    # Configure durable storage explicitly rather than relying on checkout depth.
    "NOAH_RUNTIME_ROOT",
    # Optional application event sink, read directly from the process environment.
    "NOAH_EVENT_LOG",
    # Issue #334: where the per-day sealed-commit ledger lives (default:
    # commit-ledger.json beside loop.json). Known here, not a Settings field;
    # read via os.environ.get by neurons/validator.py, like NOAH_RUNTIME_ROOT.
    "NOAH_COMMIT_LEDGER_PATH",
    # Runtime metadata cache directory (noah.chain.metadata_cache). Read
    # directly from the process environment; known here, not a Settings
    # field, like NOAH_RUNTIME_ROOT and NOAH_COMMIT_LEDGER_PATH.
    "NOAH_RUNTIME_METADATA_CACHE",
    # Ticket #16 (B06), issue #56 comment 5720306237: which publish path
    # run_period uses -- "sealed" (default, unchanged) or "direct" (this
    # explicit non-production mode; see PUBLISH_MODES above). Optional here for the identical reason NOAH_HISTORY_DB is:
    # unset means "sealed", the existing default behavior, never a startup
    # refusal. A REQUIRED, explicit choice would defeat the point -- every
    # existing deployment that has never heard of this setting must keep
    # publishing exactly as it does today.
    "NOAH_PUBLISH_MODE",
    "NOAH_EPOCH_COLLECTION",
    "NOAH_EPOCH_REPUBLICATION",
    # Mainnet only (ticket #293 mainnet startup). Unset on every other network.
    # NOAH_MAINNET_ENABLE: must equal mainnet's exact genesis hash to lift the
    # chain guard's refusal (noah.core.mainnet). NOAH_SUBMIT_ENDPOINT: an
    # optional separate endpoint the signed commit is SUBMITTED through, when the
    # read endpoints do not accept author_submitExtrinsic. NOAH_EXPECTED_SIGNER_ADDRESS:
    # the public ss58 the loaded wallet hotkey must equal (never key material).
    "NOAH_MAINNET_ENABLE",
    "NOAH_SUBMIT_ENDPOINT",
    "NOAH_EXPECTED_SIGNER_ADDRESS",
    # Proxy route (noah.core.proxy_route): the public address of the DEDICATED proxy signer
    # whose key the unit loads. When set, NOAH_EXPECTED_SIGNER_ADDRESS is the validator's own
    # (commit identity) address and its key is never loaded. Public addresses only.
    "NOAH_PROXY_SIGNER_ADDRESS",
)


class SettingsError(Exception):
    """Something about the settings stops the validator starting."""


class MissingSetting(SettingsError):
    """A setting the validator cannot invent a value for."""


class BadSetting(SettingsError):
    """A setting whose value is present and cannot be used."""


class UnknownSetting(SettingsError):
    """A setting name the validator does not know, usually a typo."""


def _shown(value):
    """What an error message says in place of an operator-typed value: nothing of it.

    A value typed into the wrong setting may be an endpoint URL with an access key, in any shape
    (bad scheme, no scheme, spaces, a bare key), so a refusal names the setting and the reason only.
    """
    return "(the value is not shown)"


def _shown_name(key):
    return key if re.fullmatch(r"[A-Za-z0-9_]+", key) else "(a name that is not shown)"


def parse_env_file(text):
    """Read a settings file into a plain mapping.

    Deliberately small. It understands comments, blank lines, an `export`
    prefix and surrounding quotes, and it refuses anything else rather than
    inventing a meaning for it.
    """
    parsed = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise BadSetting(
                f"line {number} of the settings file has no '=' in it (the line is not shown). "
                f"Every setting is written as NAME=value."
            )
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key in parsed:
            raise BadSetting(
                f"{_shown_name(key)} is set twice in the settings file, and line {number} is the "
                f"second. Taking the last one silently is how a file can say one thing "
                f"at the top and mean another at the bottom. Delete one of them."
            )
        parsed[key] = value
    return parsed


def _present(mapping, key):
    value = mapping.get(key, "").strip()
    if not value:
        raise MissingSetting(
            f"{key} is not set, and the validator will not start without it. "
            f"See .env.validator.example for what it means."
        )
    return value


MAX_ENDPOINT_FILE_BYTES = 64 * 1024


def _second_endpoint(mapping):
    """The second chain endpoint, from NOAH_ENDPOINT_2 or the file named by NOAH_ENDPOINT_2_FILE.

    The file's content may hold an access key, so no message here ever
    includes any of it: only the setting names, the path and the kind of failure.
    """
    direct = mapping.get("NOAH_ENDPOINT_2", "").strip()
    path = mapping.get("NOAH_ENDPOINT_2_FILE", "").strip()
    if not path:
        return direct
    if direct:
        raise BadSetting(
            "NOAH_ENDPOINT_2 and NOAH_ENDPOINT_2_FILE are both set. Set only one: "
            "the second endpoint comes from either the setting or the file, never both."
        )

    def refuse(reason):
        # The path is operator-typed and may be the URL itself (in any shape), so it is repeated
        # only when it is plainly an absolute filesystem path.
        from ..scoring.parameters import plain_path_text

        shown = plain_path_text(path)
        return BadSetting(f"NOAH_ENDPOINT_2_FILE names {shown}, which {reason}.")

    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode):
            # A FIFO or a device would block or never end: only a regular file is read.
            raise IsADirectoryError
        if info.st_size > MAX_ENDPOINT_FILE_BYTES:
            raise refuse(f"is larger than {MAX_ENDPOINT_FILE_BYTES} bytes (too large)") from None
        with open(path, "rb") as handle:
            raw = handle.read(MAX_ENDPOINT_FILE_BYTES + 1)
    except FileNotFoundError:
        raise refuse("does not exist (missing)") from None
    except (IsADirectoryError, NotADirectoryError):
        raise refuse("is not a file") from None
    except PermissionError:
        raise refuse("cannot be read (unreadable: permission denied)") from None
    except (OSError, ValueError):
        raise refuse("cannot be read (unreadable)") from None
    if len(raw) > MAX_ENDPOINT_FILE_BYTES:
        raise refuse(f"is larger than {MAX_ENDPOINT_FILE_BYTES} bytes (too large)")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise refuse("is not valid UTF-8 text (not text)") from None
    value = text.strip()
    if not value:
        raise refuse("is empty")
    return value


def _whole_number(mapping, key, *, minimum):
    value = _present(mapping, key)
    if not WHOLE_NUMBER.match(value):
        raise BadSetting(
            f"{key} must be a whole number written in digits, and it is {_shown(value)}. "
            f"Decimal points, underscores and signs are refused rather than rounded "
            f"or reinterpreted."
        )
    number = int(value)
    if number < minimum:
        raise BadSetting(f"{key} must be at least {minimum}, and it is {number}.")
    return number


def _one_of(mapping, key, allowed):
    value = _present(mapping, key).lower()
    if value not in allowed:
        raise BadSetting(f"{key} must be one of {', '.join(allowed)}, and it is {_shown(value)}.")
    return value


def _one_of_or_default(mapping, key, allowed, default):
    """Like ``_one_of``, except unset means ``default`` rather than refusing
    to start.

    ``_one_of``'s callers (``NOAH_NETWORK``, ``NOAH_LOG_LEVEL``) have no safe
    unset meaning, so absence is refused exactly like a bad value. This
    setting is the opposite case: unset MUST mean the literal behavior this
    validator already has today (see PUBLISH_MODE_DEFAULT's own comment), so
    absence is not an error -- but a PRESENT, misspelled value still is,
    identically to ``_one_of``. Silently reading a typo as the default would
    be the exact hazard this module's own docstring names for
    NOAH_REQUIRE_TWIN_PROOF: a setting that looks configured and is not.
    """
    raw = mapping.get(key, "").strip()
    if not raw:
        return default
    value = raw.lower()
    if value not in allowed:
        raise BadSetting(f"{key} must be one of {', '.join(allowed)}, and it is {_shown(value)}.")
    return value


def _flag(mapping, key):
    value = _present(mapping, key).lower()
    if value in TRUE_SPELLINGS:
        return True
    if value in FALSE_SPELLINGS:
        return False
    raise BadSetting(
        f"{key} must be true or false, and it is {_shown(value)}. It is not guessed at, "
        f"because a safety gate that reads an unrecognised value as false would "
        f"switch itself off while the person who wrote the line believed they had "
        f"switched it on. Accepted: {', '.join(TRUE_SPELLINGS + FALSE_SPELLINGS)}."
    )


def _refuse_unknown(mapping):
    for key in mapping:
        if not key.startswith(PREFIX) or key in KEYS:
            continue
        suggestions = difflib.get_close_matches(key, KEYS, n=1, cutoff=0.6)
        hint = f" Did you mean {suggestions[0]}?" if suggestions else ""
        raise UnknownSetting(
            f"{_shown_name(key)} is not a setting this validator knows.{hint} A misspelled name "
            f"sets nothing and leaves the real setting at whatever it would otherwise "
            f"be, so it is refused rather than ignored."
        )


@dataclass(frozen=True)
class Settings:
    """Everything the validator needs to know before it connects to anything."""

    wallet_name: str
    wallet_hotkey: str
    network: str
    netuid: int
    chain_endpoint: Optional[str]
    second_chain_endpoint: Optional[str]
    log_level: str
    score_interval_blocks: int
    weight_interval_blocks: int
    settle_blocks: int
    require_twin_proof: bool
    local_genesis: Optional[str]
    ark_address: Optional[str]
    designated_validator_hotkey: Optional[str]
    dials_json: Optional[str]
    history_db: Optional[str]
    holding_stride_blocks: Optional[int]
    entry_deposit_rao: Optional[int]
    publish_mode: str
    scoring_mode: str = "legacy"
    points_policy: Optional[str] = None
    starter_entry_snapshot: Optional[str] = None
    epoch_collection: bool = False
    epoch_republication: bool = False
    coldkey_lineage_from_day: Optional[int] = None
    mainnet_enable: Optional[str] = None
    submit_endpoint: Optional[str] = None
    expected_signer_address: Optional[str] = None
    proxy_signer_address: Optional[str] = None
    report_gate_enabled: bool = False
    report_gate_policy: Optional[str] = None
    report_reward: str = "gate"
    report_source_handoff: Optional[str] = None
    report_source_handoff_sha256: Optional[str] = None
    weekly_assignments: bool = False
    weekly_assignment_signing_key_file: Optional[str] = None
    late_joiner_publish: bool = False
    late_joiner_scoring: bool = False
    forecast_lane_enabled: bool = False
    forecast_publish_rounds: bool = False
    forecast_round_signer: Optional[str] = None
    forecast_round_documents: Optional[str] = None
    forecast_archive_endpoint_file: Optional[str] = None
    burn_allocation_bps: int = 0

    def __repr__(self):
        # Endpoint fields show their label only: a hosted RPC URL may carry an API key.
        from ..chain.sources import endpoint_label

        shown = ", ".join(
            f"{f.name}="
            + (
                repr(endpoint_label(getattr(self, f.name)))
                if f.name.endswith("endpoint") and getattr(self, f.name)
                else repr(getattr(self, f.name))
            )
            for f in fields(self)
        )
        return f"Settings({shown})"

    @classmethod
    def from_mapping(cls, mapping):
        """Validate a mapping of settings, refusing anything not understood."""
        # Unknown names first: a typo reported as a typo is more use than the
        # same typo reported as the correct setting being absent.
        _refuse_unknown(mapping)

        if not mapping.get("NOAH_NETUID", "").strip():
            raise MissingSetting(
                "NOAH_NETUID is not set. There is no default: subnet 0 is the chain's "
                "root subnet, not an unset value, so guessing it would aim this "
                "validator's weights at the wrong subnet entirely and the run would "
                "look ordinary. Set it to the subnet this validator runs on."
            )

        epoch_flags = {key: _flag({key: mapping.get(key, "false")}, key) for key in
                       ("NOAH_EPOCH_COLLECTION", "NOAH_EPOCH_REPUBLICATION")}
        if (epoch_flags["NOAH_EPOCH_REPUBLICATION"]
                and mapping.get("NOAH_PUBLISH_MODE", PUBLISH_MODE_DEFAULT) != "direct"):
            raise BadSetting("epoch republication requires direct publication mode")
        scoring_mode = _one_of_or_default(
            mapping, "NOAH_SCORING_MODE", ("legacy", "points-402040-v2", "points-402040-v3", "points-402040-v4", "points-204040-v5", "points-204040-v6", "points-204040-v2-2", "points-204040-v2-3"), "legacy"
        )
        points_policy = mapping.get("NOAH_POINTS_POLICY", "").strip() or None
        if (scoring_mode in ("points-402040-v2", "points-402040-v3", "points-402040-v4", "points-204040-v5", "points-204040-v6", "points-204040-v2-2", "points-204040-v2-3")) != bool(points_policy):
            raise BadSetting("points scoring mode and NOAH_POINTS_POLICY must be selected together")

        report_gate_enabled = _flag(
            {"NOAH_REPORT_GATE_ENABLED": mapping.get("NOAH_REPORT_GATE_ENABLED", "false")},
            "NOAH_REPORT_GATE_ENABLED",
        )
        report_reward = _one_of_or_default(
            mapping, "NOAH_REPORT_REWARD", ("gate", "bonus-20", "bonus-110-split-v1"), "gate")
        # Off unless the line says true. On, it only lets a bonus-110-split-v1
        # day read verified forecast points; it selects no reward by itself.
        forecast_lane_enabled = _flag(
            {"NOAH_FORECAST_LANE_ENABLED": mapping.get("NOAH_FORECAST_LANE_ENABLED", "false")},
            "NOAH_FORECAST_LANE_ENABLED",
        )
        if forecast_lane_enabled and report_reward != "bonus-110-split-v1":
            raise BadSetting(
                "NOAH_FORECAST_LANE_ENABLED is true, and it needs NOAH_REPORT_REWARD=bonus-110-split-v1. "
                "No other reward pays forecast points.")
        # Used only by the forecast collection cycle. The signer is a public
        # key for verification; this validator holds no round-signing key.
        forecast_round_signer = mapping.get("NOAH_FORECAST_ROUND_SIGNER", "").strip() or None
        forecast_round_documents = mapping.get("NOAH_FORECAST_ROUND_DOCUMENTS", "").strip() or None
        forecast_archive_endpoint_file = mapping.get("NOAH_FORECAST_ARCHIVE_ENDPOINT_FILE", "").strip() or None
        for name, value in (("NOAH_FORECAST_ROUND_SIGNER", forecast_round_signer),
                            ("NOAH_FORECAST_ROUND_DOCUMENTS", forecast_round_documents),
                            ("NOAH_FORECAST_ARCHIVE_ENDPOINT_FILE", forecast_archive_endpoint_file)):
            if value is not None and not forecast_lane_enabled:
                raise BadSetting(f"{name} is set, and it needs NOAH_FORECAST_LANE_ENABLED=true. "
                                 "It has no effect with the forecast lane off, so it is refused.")
        if forecast_round_signer is not None and re.fullmatch(r"[0-9a-f]{64}", forecast_round_signer) is None:
            raise BadSetting("NOAH_FORECAST_ROUND_SIGNER must be a public key written as 64 lowercase "
                             "hexadecimal characters. It is used only to verify round documents.")
        if (forecast_round_signer is None) != (forecast_round_documents is None):
            raise BadSetting("NOAH_FORECAST_ROUND_SIGNER and NOAH_FORECAST_ROUND_DOCUMENTS must be set "
                             "together: the directory is where signed round documents arrive and the "
                             "key is what they are verified against.")
        for name, value in (("NOAH_FORECAST_ROUND_DOCUMENTS", forecast_round_documents),
                            ("NOAH_FORECAST_ARCHIVE_ENDPOINT_FILE", forecast_archive_endpoint_file)):
            if value is not None and not os.path.isabs(value):
                raise BadSetting(f"{name} must be an absolute path.")
        weekly_assignments = _flag(
            {"NOAH_WEEKLY_ASSIGNMENTS": mapping.get("NOAH_WEEKLY_ASSIGNMENTS", "false")},
            "NOAH_WEEKLY_ASSIGNMENTS",
        )
        forecast_publish_rounds = _flag(
            {"NOAH_FORECAST_PUBLISH_ROUNDS": mapping.get("NOAH_FORECAST_PUBLISH_ROUNDS", "false")},
            "NOAH_FORECAST_PUBLISH_ROUNDS",
        )
        assignment_key = mapping.get("NOAH_WEEKLY_ASSIGNMENT_SIGNING_KEY_FILE", "").strip()
        if forecast_publish_rounds and (not forecast_lane_enabled or not weekly_assignments
                or not report_gate_enabled or not Path(assignment_key).is_absolute()
                or forecast_round_signer is not None):
            raise BadSetting("forecast round publication needs the forecast lane, weekly assignment signing, "
                             "and no external forecast signer or inbox")
        # Policy /8 daily requirement: on-time forecast commits are read through the
        # forecast lane, against round documents it accepted or published itself.
        if scoring_mode == "points-204040-v2-3" and (
                not forecast_lane_enabled or (forecast_round_signer is None and not forecast_publish_rounds)):
            raise BadSetting("points-204040-v2-3 scoring needs NOAH_FORECAST_LANE_ENABLED=true and round "
                             "documents: NOAH_FORECAST_ROUND_SIGNER with NOAH_FORECAST_ROUND_DOCUMENTS, "
                             "or NOAH_FORECAST_PUBLISH_ROUNDS=true. Its daily requirement reads forecast commits.")
        late_base = weekly_assignments and report_gate_enabled
        late_joiner_publish = late_base and _flag(
            {"NOAH_LATE_JOINER_PUBLISH": mapping.get("NOAH_LATE_JOINER_PUBLISH", "false")},
            "NOAH_LATE_JOINER_PUBLISH",
        )
        late_joiner_scoring = late_base and _flag(
            {"NOAH_LATE_JOINER_SCORING": mapping.get("NOAH_LATE_JOINER_SCORING", "false")},
            "NOAH_LATE_JOINER_SCORING",
        )
        burn_text = mapping.get("NOAH_BURN_ALLOCATION_BPS", "0").strip()
        if burn_text not in ("0", "9800"):
            raise BadSetting(
                "NOAH_BURN_ALLOCATION_BPS accepts only 0 or 9800. "
                f"It is {_shown(burn_text)}."
            )
        burn_allocation_bps = int(burn_text)
        if burn_allocation_bps and scoring_mode not in ("points-204040-v5", "points-204040-v6", "points-204040-v2-2", "points-204040-v2-3"):
            raise BadSetting("nonzero burn allocation requires points-204040-v5, points-204040-v6, points-204040-v2-2, or points-204040-v2-3 scoring")
        # OFF does not resolve, inspect or retain an unused policy path.
        report_gate_policy = None
        if report_gate_enabled:
            report_gate_policy = _present(mapping, "NOAH_REPORT_GATE_POLICY")

        report_source_handoff = mapping.get("NOAH_REPORT_SOURCE_HANDOFF", "").strip() or None
        report_source_handoff_sha256 = mapping.get("NOAH_REPORT_SOURCE_HANDOFF_SHA256", "").strip() or None
        if bool(report_source_handoff) != bool(report_source_handoff_sha256):
            raise BadSetting("report source handoff needs both path and SHA256")
        if report_source_handoff and (not report_gate_enabled
                or not Path(report_source_handoff).is_absolute()
                or re.fullmatch(r"[0-9a-f]{64}", report_source_handoff_sha256) is None):
            raise BadSetting("report source handoff requires reports ON, absolute path and SHA256")

        endpoint = mapping.get("NOAH_CHAIN_ENDPOINT", "").strip()
        second_endpoint = _second_endpoint(mapping)

        stride_raw = mapping.get("NOAH_HOLDING_STRIDE_BLOCKS", "").strip()
        if stride_raw and not WHOLE_NUMBER.match(stride_raw):
            raise BadSetting(
                f"NOAH_HOLDING_STRIDE_BLOCKS must be a whole number written in digits, and "
                f"it is {_shown(stride_raw)}. Decimal points, underscores and signs are refused "
                f"rather than rounded or reinterpreted."
            )
        holding_stride_blocks = int(stride_raw) if stride_raw else None
        lineage_raw = mapping.get("NOAH_COLDKEY_LINEAGE_FROM_DAY", "").strip()
        if lineage_raw and not WHOLE_NUMBER.match(lineage_raw):
            raise BadSetting(
                f"NOAH_COLDKEY_LINEAGE_FROM_DAY must be a whole UTC day number written in "
                f"digits, and it is {_shown(lineage_raw)}."
            )
        coldkey_lineage_from_day = int(lineage_raw) if lineage_raw else None
        if holding_stride_blocks is not None and holding_stride_blocks < 1:
            raise BadSetting(
                f"NOAH_HOLDING_STRIDE_BLOCKS must be at least 1, and it is {holding_stride_blocks}."
            )

        entry_deposit_raw = mapping.get("NOAH_ENTRY_DEPOSIT_RAO", "").strip()
        if entry_deposit_raw and not WHOLE_NUMBER.match(entry_deposit_raw):
            raise BadSetting(
                f"NOAH_ENTRY_DEPOSIT_RAO must be a whole number written in digits, and it "
                f"is {_shown(entry_deposit_raw)}. Decimal points, underscores and signs are "
                f"refused rather than rounded or reinterpreted."
            )
        entry_deposit_rao = int(entry_deposit_raw) if entry_deposit_raw else None
        if entry_deposit_rao is not None and entry_deposit_rao < 1:
            raise BadSetting(
                f"NOAH_ENTRY_DEPOSIT_RAO must be at least 1, and it is {entry_deposit_rao}."
            )

        return cls(
            wallet_name=_present(mapping, "NOAH_WALLET_NAME"),
            wallet_hotkey=_present(mapping, "NOAH_WALLET_HOTKEY"),
            network=_one_of(mapping, "NOAH_NETWORK", NETWORKS),
            netuid=_whole_number(mapping, "NOAH_NETUID", minimum=0),
            chain_endpoint=endpoint or None,
            second_chain_endpoint=second_endpoint or None,
            log_level=_one_of(mapping, "NOAH_LOG_LEVEL", LOG_LEVELS),
            score_interval_blocks=_whole_number(mapping, "NOAH_SCORE_INTERVAL_BLOCKS", minimum=1),
            weight_interval_blocks=_whole_number(mapping, "NOAH_WEIGHT_INTERVAL_BLOCKS", minimum=1),
            settle_blocks=_whole_number(mapping, "NOAH_SETTLE_BLOCKS", minimum=0),
            require_twin_proof=_flag(mapping, "NOAH_REQUIRE_TWIN_PROOF"),
            # Optional, and only meaningful for a local chain, which gets a new
            # identity every rebuild. Empty means "use the recorded one".
            local_genesis=mapping.get("NOAH_LOCAL_GENESIS", "").strip() or None,
            ark_address=mapping.get("NOAH_ARK_ADDRESS", "").strip() or None,
            # Issue #282 item 4/4a, #302: the SAME real address
            # scripts/daily_deposit_service.py's own _resolve_validator_hotkey
            # already reads under this identical name for the WRITER side
            # (submission always targets it by construction) -- one name for
            # one physical fact, read here for the READER/scoring side's own
            # qualification check (noah.chain.deposits.deposits_in_block's
            # designated_validator_hotkey). Optional here, like ark_address:
            # environment-specific, and a mainnet deployment with this unset
            # fails closed where it is actually consumed
            # (noah.core.chain_adapter.build_chain_adapter), never here --
            # this module reads settings, it does not know which network a
            # given call is for beyond `network` itself, and local/test
            # tooling that never touches deposits legitimately has no need
            # to set it.
            designated_validator_hotkey=mapping.get("NOAH_VALIDATOR_HOTKEY", "").strip() or None,
            dials_json=mapping.get("NOAH_DIALS_JSON", "").strip() or None,
            history_db=mapping.get("NOAH_HISTORY_DB", "").strip() or None,
            holding_stride_blocks=holding_stride_blocks,
            coldkey_lineage_from_day=coldkey_lineage_from_day,
            entry_deposit_rao=entry_deposit_rao,
            publish_mode=_one_of_or_default(
                mapping, "NOAH_PUBLISH_MODE", PUBLISH_MODES, PUBLISH_MODE_DEFAULT
            ),
            points_policy=points_policy,
            report_gate_enabled=report_gate_enabled,
            report_gate_policy=report_gate_policy,
            report_reward=report_reward,
            report_source_handoff=report_source_handoff,
            report_source_handoff_sha256=report_source_handoff_sha256,
            weekly_assignments=weekly_assignments,
            weekly_assignment_signing_key_file=(assignment_key or None) if weekly_assignments and report_gate_enabled else None,
            late_joiner_publish=late_joiner_publish,
            late_joiner_scoring=late_joiner_scoring,
            forecast_lane_enabled=forecast_lane_enabled,
            forecast_publish_rounds=forecast_publish_rounds,
            forecast_round_signer=forecast_round_signer,
            forecast_round_documents=forecast_round_documents,
            forecast_archive_endpoint_file=forecast_archive_endpoint_file,
            burn_allocation_bps=burn_allocation_bps,
            scoring_mode=scoring_mode,
            starter_entry_snapshot=mapping.get("NOAH_STARTER_ENTRY_SNAPSHOT", "").strip() or None,
            epoch_collection=epoch_flags["NOAH_EPOCH_COLLECTION"],
            epoch_republication=epoch_flags["NOAH_EPOCH_REPUBLICATION"],
            mainnet_enable=mapping.get("NOAH_MAINNET_ENABLE", "").strip() or None,
            submit_endpoint=mapping.get("NOAH_SUBMIT_ENDPOINT", "").strip() or None,
            expected_signer_address=mapping.get("NOAH_EXPECTED_SIGNER_ADDRESS", "").strip()
            or None,
            proxy_signer_address=mapping.get("NOAH_PROXY_SIGNER_ADDRESS", "").strip() or None,
        )


def require_report_gate_runtime_ready(settings):
    """Validate opt-in prerequisites before connecting or loading a wallet."""
    if not getattr(settings, "report_gate_enabled", False):
        return
    if settings.publish_mode != "direct":
        raise BadSetting("report enforcement requires direct publication")
    if settings.scoring_mode not in ("legacy", "points-204040-v5", "points-204040-v6", "points-204040-v2-2", "points-204040-v2-3"):
        raise BadSetting("report enforcement supports only Legacy, V2.0, V6, V2.2 or V2.3 scoring")
    from .report_runtime import load_policy
    from .report_publication import check_worker_ready
    policy = load_policy(settings.report_gate_policy)
    if policy["mining_netuid"] != settings.netuid:
        raise BadSetting("report policy mining subnet differs from validator settings")
    check_worker_ready()

"""Inspect a public ballot and optionally cast a Bittensor wallet vote."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from noah_vote.proposal import CHOICE, NUMBER, Proposal, parse_number

from .bundle import MAX_FILE_BYTES, Ballot, VoteError, https_reader, read_ballot


def _remark(proposal: Proposal, args: argparse.Namespace) -> str:
    prefix = f"NOAHV1:{proposal.proposal_id}"
    if args.abstain:
        return f"{prefix}:abstain"
    if args.option is not None:
        if proposal.type != CHOICE or args.option not in proposal.option_ids:
            raise VoteError("Choose an option ID shown in the ballot.")
        return f"{prefix}:option:{args.option}"
    if proposal.type != NUMBER or proposal.number_range is None:
        raise VoteError("This ballot needs an option or abstention.")
    bounds = proposal.number_range
    number = parse_number(args.number, bounds.decimal_places)
    if not bounds.min <= number <= bounds.max:
        raise VoteError(f"The number must be between {bounds.min} and {bounds.max}.")
    return f"{prefix}:number:{args.number}"


def _public_text(text: str) -> str:
    # Questions come from the publisher. Render terminal controls visibly.
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in text)


def _show(ballot: Ballot, remark: str) -> None:
    proposal = ballot.proposal
    print(f"{proposal.proposal_id} · {ballot.status} at block {ballot.block}"
          f"{' · mock ballot' if ballot.mock else ''}")
    print(_public_text(proposal.question))
    print(f"Voting blocks: {proposal.open_block} to {proposal.close_block}, inclusive")
    if proposal.type == CHOICE:
        option = next((option for option in proposal.options
                       if remark.endswith(f":option:{option.id}")), None)
        if option is not None:
            print(f"Selected: {_public_text(option.label)}")
    print("Call: System.remark_with_event")
    print(f"Remark: {remark}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="noah-vote", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("preview", "cast"):
        cmd = commands.add_parser(action, help="show exact vote text" if action == "preview"
                                  else "review and submit one vote from a local wallet")
        cmd.add_argument("proposal_id")
        source = cmd.add_mutually_exclusive_group()
        source.add_argument(
            "--bundle-url", help="official HTTPS bundle root (or set NOAH_VOTE_BUNDLE_URL)"
        )
        if action == "preview":
            source.add_argument("--bundle-dir", type=Path, help="read a local fixture bundle root")
        else:
            cmd.add_argument("--wallet", required=True, help="Bittensor wallet name")
            cmd.add_argument("--wallet-path", help="Bittensor wallets directory")
        choice = cmd.add_mutually_exclusive_group(required=True)
        choice.add_argument("--option", metavar="ID")
        choice.add_argument("--number")
        choice.add_argument("--abstain", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        directory = getattr(args, "bundle_dir", None)
        if directory is not None:
            def read(path):
                with (directory / path).open("rb") as file:
                    return file.read(MAX_FILE_BYTES + 1)
        else:
            url = args.bundle_url or os.environ.get("NOAH_VOTE_BUNDLE_URL")
            if not url:
                raise VoteError("Set NOAH_VOTE_BUNDLE_URL to the official HTTPS bundle root.")
            read = https_reader(url)
        ballot = read_ballot(read, args.proposal_id)
        remark = _remark(ballot.proposal, args)
        _show(ballot, remark)
        if args.action == "preview":
            return 0
        if ballot.mock or ballot.status != "open":
            raise VoteError("Voting requires a real ballot published as open.")
        if not sys.stdin.isatty():
            raise VoteError("Open an interactive terminal to review and approve a vote.")
        from .wallet import UnknownVoteOutcome, cast

        def still_current():
            latest = read_ballot(read, args.proposal_id)
            if latest.mock or latest.status != "open" or latest.digest != ballot.digest:
                raise VoteError("The published ballot changed or is no longer open.")
            return latest

        try:
            cast(ballot, remark, args.wallet, args.wallet_path, still_current)
        except UnknownVoteOutcome as err:
            print(str(err), file=sys.stderr)
            return 3
    except (OSError, ValueError) as err:
        # Proposal parsers can include user or publisher text in diagnostics.
        message = str(err) if not isinstance(err, OSError) else "The bundle file could not be read."
        print(_public_text(message), file=sys.stderr)
        return 2
    except EOFError:
        print("No vote sent.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

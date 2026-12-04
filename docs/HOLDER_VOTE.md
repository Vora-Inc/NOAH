# NOAH holder voting proposal

This is a proposal for advisory voting by SN82 NOAH holders. It describes how a vote would run once an official ballot is announced. The examples use a made-up proposal.

## Who can vote

Any wallet with eligible SN82 NOAH can vote. This includes miners, validators and people who only hold NOAH. Use the coldkey that holds the NOAH. Check the ballot for exclusions and any minimum voting weight.

Each wallet has one counted choice per proposal. You can change your choice during the block window. The last valid, finalized vote in the window counts. Your choice and wallet address are public on Bittensor.

## How to vote

1. Open the [NOAH votes page](https://subnet82.com/votes) once it is available. Find the question, proposal ID, options, and opening and closing blocks. Use the official HTTPS bundle URL from the announcement.
2. In this repository, install the command into a virtual environment. Install the wallet dependencies if you want the command to submit the vote.

   ```sh
   python -m venv .venv-validator
   . .venv-validator/bin/activate
   python -m pip install -c constraints.txt '.[validator]'
   ```
3. Set the bundle root and preview your choice.

   ```sh
   export NOAH_VOTE_BUNDLE_URL=https://example.org/path/to/vote-bundles
   noah-vote preview NP-2026-001 --option yes
   ```

   Replace the example URL and proposal ID with the official ones. Preview can also run with a plain `python -m pip install .`.

   To try the command with a synthetic ballot and no network connection, run:

   ```sh
   noah-vote preview SAMPLE-UPCOMING --option yes --bundle-dir fixtures/holder-vote/ballots
   ```
4. From a terminal, cast the choice using the name of your existing Bittensor wallet.

   ```sh
   noah-vote cast NP-2026-001 --option yes --wallet my-wallet
   ```

   Review the ballot, coldkey, chain and estimated fee before confirming. Your existing Bittensor wallet handles unlocking. Use `--abstain` to abstain, or `--number 12.5` for a numerical ballot. If the command reports an unknown outcome, check the transaction hash in finalized chain history before trying again.

The casting command uses a direct local wallet with an SR25519 coldkey. You can also copy the exact remark shown by preview and use a wallet that supports the `System.remark_with_event` call on Bittensor Finney. Submit the remark bytes during the ballot window. The account recorded as the remark sender must be the holding coldkey, including when using a proxy or multisig. Submit early enough for inclusion by the closing block.

## How the result is counted and published

1. The operator announces the ballot as JSON before its opening block. The public bundle includes the terms, the block window and the exact on-chain remark for each choice.
2. The voting service reads finalized on-chain remarks and SN82 holding snapshots. It uses the proposed rules below to give each eligible ballot its weight.
3. The service publishes a running tally. After the closing block finalizes and closing lock data is available, it publishes the final tally and a recount file. An option ballot uses weighted totals, and a numeric ballot uses a weighted median. Abstention contributes to the proposed 20% turnout threshold.
4. Anyone can download the recount file for a published result and rerun the tally from these inputs.

   ```sh
   python -m noah_vote.recount < recount.json
   # Sample data, no wallet or chain connection
   python -m noah_vote.recount < fixtures/holder-vote/recount.json
   ```

The recount checks the calculation against the supplied inputs. Checking whether those inputs cover the complete chain history is a separate archive verification.

A vote is advisory and gives the voter no miner points. If a result is adopted as a scoring change, it goes through a separate policy release with its own review and effective date.

## Proposed vote rules

| Rule | Draft setting |
| --- | --- |
| Voting window | Both opening and closing blocks count. The minimum window is 14,400 blocks, about two days. |
| Base weight | The lower of the opening-day balance and the average across 30 daily snapshots ending on opening day. |
| Holding age | Each layer of the balance earns up to 10% extra after 365 days. Adding NOAH begins a new layer and preserves the age of older holdings. |
| Locks | Up to the base balance, decaying locks add 15%. A permanent lock adds 30% for the amount still permanently locked at close. The part that stops qualifying for 30% earns 15%. |
| Turnout | Counted votes must represent at least 20% of eligible voting weight. Abstentions count toward turnout. A ballot that misses turnout still publishes its tally, with the result marked as missed. |

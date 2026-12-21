# Scoring rules by version

> Mainnet used V2.2 (`points-204040-v2-2`, policy/7) for December 8 through December 16, 2026 UTC. V2.3 applies from December 17, 2026 at 00:00 UTC. The current deposit obligation is 10% of the previous UTC day's eligible earnings, and the contribution bonus is 0 at a 10% lifetime ratio and 40 at 15%. Scoring days before 1359 keep the V2.1 (`points-204040-v6`, policy/6) 50% obligation and the bonus of 0 at 50% and 40 at 75%, from November 24, 2026 at 00:00 UTC (scoring day 1345). V2 (`points-204040-v5`, policy/5) remains the policy for its earlier results.
>
> V2.3 (`points-204040-v2-3`, policy/8) applies on Mainnet from December 17, 2026 at 00:00 UTC. December 16 stays on V2.2; older days keep their recorded policies. V2.3 adds the [Maintenance Deposit](ORDINARY_SCORING.md#maintenance-deposit), starts a newly registered seat's history on its registration day, and adds a [daily requirement](ORDINARY_SCORING.md#daily-requirement): a forecast commit and a Maintenance Deposit every day. Forecast scoring itself is already on under V2.2 and does not wait for V2.3; see [Forecast scoring](FORECAST_SCORING.md).

> From the December 21, 2026 scoring day (1372), a seat at or above the 10% lifetime contribution line can meet the maintenance-deposit test with any positive credited deposit that day, instead of 1 NOAH-equivalent. Its prepaid balance must still cover the full obligation. Below that line, catch-up days, the forecast-commit requirement and earlier recorded days keep their existing rules. The fixture records this boundary as `pointsAnyDepositStreakFromDay`; see [Maintenance Deposit](ORDINARY_SCORING.md#maintenance-deposit).

Mainnet V2, V2.1 and V2.2 use [ordinary 20 / 40 / 40 scoring](ORDINARY_SCORING.md).
It has no starter pool and no new-miner entry payment. The linked specification
includes the exact formula, token valuation, maturity, daily consistency, debt,
prepayment, catch-up and publication behavior, with examples. The live obligation
is 10% from scoring day 1359.

## V2.3 (effective December 17, 2026 UTC)

From December 17, 2026 at 00:00 UTC, V2.3 adds three rules on Mainnet:

1. A seat registered on or after the effective day starts fresh on its registration day. Earlier maturity, streak, missed days, earnings, deposits, prepaid balance and debt do not carry over, and deposits made before that registration day are not credited. Register first, then deposit. Seats registered earlier keep their history.
2. On every UTC day after its registration day, a seat must send an on-time forecast commit for that day's round and make a Maintenance Deposit that day. Only whether the commit was sent counts. Prepaid credit covers neither part. Send both by 23:55 UTC; 00:00 UTC is the cutoff.
3. Each missed day cuts maturity by about 20% (slightly more, because it rounds down along the curve). The cuts stack.

See [daily requirement](ORDINARY_SCORING.md#daily-requirement).

Read the mode and policy in a retained calculation and verify its publication on chain.
[Historical scoring](LEGACY_SCORING.md) remains available to reproduce older records.
Do not apply its decay or starter rules to ordinary V2, V2.1 or V2.2 scoring.

# Points mode selection

> Mainnet used V2.2 (`points-204040-v2-2`, policy/7) for December 8 through December 16, 2026 UTC. V2.3 applies from December 17, 2026 at 00:00 UTC. The current deposit obligation is 10% of the previous UTC day's eligible earnings, and the contribution bonus is 0 at a 10% lifetime ratio and 40 at 15%. Scoring days before 1359 keep the V2.1 (`points-204040-v6`, policy/6) 50% obligation and the bonus of 0 at 50% and 40 at 75%, from November 24, 2026 at 00:00 UTC (scoring day 1345). V2 (`points-204040-v5`, policy/5) remains the policy for its earlier results.
>
> V2.3 (`points-204040-v2-3`, policy/8) applies on Mainnet from December 17, 2026 at 00:00 UTC. December 16 stays on V2.2; older days keep their recorded policies. V2.3 adds the [Maintenance Deposit](ORDINARY_SCORING.md#maintenance-deposit), starts a newly registered seat's history on its registration day, and adds a [daily requirement](ORDINARY_SCORING.md#daily-requirement): a forecast commit and a Maintenance Deposit every day. Forecast scoring itself is already on under V2.2 and does not wait for V2.3; see [Forecast scoring](FORECAST_SCORING.md).

Mainnet uses `points-204040-v2-2` (V2.2) from scoring day 1359: see [the full ordinary scoring rules](ORDINARY_SCORING.md).
`points-204040-v2-3` (V2.3) applies on Mainnet from December 17, 2026 at 00:00 UTC. It adds the Maintenance Deposit, a history start on the registration day, and a daily forecast-commit and Maintenance Deposit requirement. To select it, the settings must have `NOAH_SCORING_MODE=points-204040-v2-3`, `NOAH_FORECAST_LANE_ENABLED=true` with `NOAH_REPORT_REWARD=bonus-110-split-v1`, and a source of round documents (`NOAH_FORECAST_ROUND_SIGNER` with `NOAH_FORECAST_ROUND_DOCUMENTS`, or `NOAH_FORECAST_PUBLISH_ROUNDS=true`); without them the settings are refused. Its profile is `docs/parameters/profiles/mainnet-production-points-204040-v2-3.json`. Its effective day is the switch day of the installed policy/8 document; there is no default. Mainnet uses December 17, 2026 at 00:00 UTC.
Installing this source or selecting a parameter profile does not by itself change a running validator. Mode, verified migration/pricing policy,
profile and publication state must agree.

Previous v2/v3 rules are documented only for historical reproduction in
[legacy points mode](LEGACY_POINTS_MODE.md). V4 EMA accounting is preserved by
V5; the ordinary onboarding and points rules change, not the receipt pricing policy.
For validator setup use [validator setup](VALIDATOR_QUICKSTART.md).

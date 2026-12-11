# Points mode selection

> Mainnet uses V2.2 (`points-204040-v2-2`, policy/7) from December 8, 2026 at 00:00 UTC (scoring day 1359). The current deposit obligation is 10% of the previous UTC day's eligible earnings, and the contribution bonus is 0 at a 10% lifetime ratio and 40 at 15%. Scoring days before 1359 keep the V2.1 (`points-204040-v6`, policy/6) 50% obligation and the bonus of 0 at 50% and 40 at 75%, from November 24, 2026 at 00:00 UTC (scoring day 1345). V2 (`points-204040-v5`, policy/5) remains the policy for its earlier results.

Mainnet uses `points-204040-v2-2` (V2.2) from scoring day 1359: see [the full ordinary scoring rules](ORDINARY_SCORING.md).
Installing this source or selecting a parameter profile does not by itself change a running validator. Mode, verified migration/pricing policy,
profile and publication state must agree.

Previous v2/v3 rules are documented only for historical reproduction in
[legacy points mode](LEGACY_POINTS_MODE.md). V4 EMA accounting is preserved by
V5; the ordinary onboarding and points rules change, not the receipt pricing policy.
For validator setup use [validator setup](VALIDATOR_QUICKSTART.md).

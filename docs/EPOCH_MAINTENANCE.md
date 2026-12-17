# Daily scoring and epoch publication

> Mainnet used V2.2 (`points-204040-v2-2`, policy/7) for December 8 through December 16, 2026 UTC. V2.3 applies from December 17, 2026 at 00:00 UTC. The current deposit obligation is 10% of the previous UTC day's eligible earnings, and the contribution bonus is 0 at a 10% lifetime ratio and 40 at 15%. Scoring days before 1359 keep the V2.1 (`points-204040-v6`, policy/6) 50% obligation and the bonus of 0 at 50% and 40 at 75%, from November 24, 2026 at 00:00 UTC (scoring day 1345). V2 (`points-204040-v5`, policy/5) remains the policy for its earlier results.
>
> V2.3 (`points-204040-v2-3`, policy/8) applies on Mainnet from December 17, 2026 at 00:00 UTC. December 16 stays on V2.2; older days keep their recorded policies. V2.3 adds the [Maintenance Deposit](ORDINARY_SCORING.md#maintenance-deposit), starts a newly registered seat's history on its registration day, and adds a [daily requirement](ORDINARY_SCORING.md#daily-requirement): a forecast commit and a Maintenance Deposit every day. Forecast scoring itself is already on under V2.2 and does not wait for V2.3; see [Forecast scoring](FORECAST_SCORING.md).

Under ordinary V2, V2.1 and V2.2 scoring, daily calculations produce ordinary
weights without a starter allocation. Epoch collection gathers finalized history;
epoch republication refreshes the latest verified ordinary vector. It does not
recompute the daily score and does not require a starter guard.

Read [ordinary scoring and outage rules](ORDINARY_SCORING.md#publication-and-outages).
A previous day's receipt remains valid recovery evidence when a transaction was
submitted before the cutoff and included after midnight. Exact calculation,
identity, transaction and event checks remain mandatory. Recovery never authorizes
a new send after the 24-hour expiry.

During multi-day catch-up, every missed day's complete accounting is verified and
retained. Stale days are explicitly recorded as accounted but not published;
the latest completed day's fresh scores supply the next daily publication.
A catch-up record never substitutes for a finalized transaction receipt. Preserve
these records and their retained calculations in backups and restored state.

Reconstruct each completed day using activity and holding cohorts through that
day. Collecting a later day's receipts must not change an earlier day's first
activity, registration fallback or holding samples. Later receipts remain in the
ledger for their own days. The existing within-day sampling grid and completeness
checks still apply; a retry must not delete historical samples or replace retained
calculations to hide a mismatch.

Preserve publication intents and receipts across restarts. Resolve an uncertain
submission before sending again. See [publication recovery](runbooks/publication-status-unknown.md).
[Legacy epoch maintenance](LEGACY_EPOCH_MAINTENANCE.md) describes older modes,
including their separate starter guard; do not run it as a V5 requirement.

Forecast round publication and collection are polled every 30 seconds by a dedicated dispatcher inside the validator. Scoring and epoch maintenance do not postpone these polls. The existing paired-reader checks, assignment signer, immutable documents, collector limits and independent website delivery remain in place.

## V2.3 day reads

From December 17, 2026 UTC, a Mainnet V2.3 day is scored only after its forecast commit record exists.

- A day with an accepted round document waits until the forecast cycle records that round's on-time commits. An incomplete chain read is retried. It is never recorded as "no commit".
- A day with no accepted round document waits until the finalized chain reaches 00:00 UTC two days after the day began. It is then saved once as "no round", and that record is final.
- A round document that arrives for a date saved as "no round" is refused, and the monitor reports it.
- A live seat with no registration block refuses the day.

Epoch republication still does not recompute a day.

## Ordinary maintenance after a registration replacement

A closed-day calculation and its publication receipt remain immutable. A replacement miner must never receive the former holder's score. In zero-burn ordinary mode, a separate maintenance proof can resend the effective weights already stored on-chain when both finalized readers agree that the only removed weights belong to changed registrations. Surviving recipients keep their stored weights; new identities receive zero.

This path requires an authenticated daily source and known last publication, preserved report and producer proofs, unchanged policy and recipient ownership, and no unresolved send. The largest surviving stored weight must remain 65,535, so replay cannot renormalize other recipients. Any other weight change, loss of the maximum, owner payment, new nonzero recipient, additional registration drift or expired scoring day refuses before signing. Runtime, nonce, mortality, intent persistence and exact applied-weight verification remain mandatory. A new closed day still requires its own normal calculation.

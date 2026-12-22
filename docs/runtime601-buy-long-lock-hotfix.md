# Runtime601 buy-long lock hotfix

This targeted reader correction addresses `lock_cross_check_failed` for buy-long
collateral: the non-decaying locks seen on SN56 and SN44 at finalized block
9774479, and decaying locks such as the one on SN1 at block 9779476. The
official601 runtime's coldkey lock includes off-stake buy-long collateral; its
stake-availability lock excludes that collateral.

On a mismatch only, the reader checks the pinned `Lending.BuyLongLockedCollateral`
record and `SubtensorModule.DecayingLock`, then subtracts the side lock's exact
mass at the report block:

- Non-decaying (`DecayingLock` = false), at least100rao: the stored mass. It does
  not decay and cannot be removed by dust cleanup, so nothing more is read.
- Decaying (`DecayingLock` = true or absent), or any lock stored below100rao: the
  mass rolled forward to the report block as runtime601 does it. This also reads
  the pinned `UnlockRate`, `MaturityRate`, `SubnetOwnerHotkey` and
  `LastOwnerHotkeyLostBlock`. A lock is removed as dust only when both its rolled
  mass and its rolled conviction are below100.

The rolling reproduces the runtime601 fixed-point arithmetic (substrate-fixed0.6.0)
bit for bit, with no tolerance. The normalized mass must equal the runtime
availability row exactly. The separate collateral/available check is retained.
Malformed evidence and unexplained differences continue to fail closed. Earlier
runtimes and already matching approved rows keep the original reads and results.
The same lock model is supported for601 and later runtimes only after the existing
report-runtime qualification succeeds. Future602+ code must have its own reviewed
report approval; its version number alone never enables this adjustment. Changed
or unsupported lock layouts and unapproved runtimes continue to fail closed.

No formula, report preimage, calculation version, signature, deadline or successful
report answer is changed. This is a narrow fix, not general support for every
future lending-lock configuration. It requires an existing exact runtime601
approval; the official approval is already present on public main.

Use the tested hotfix commit named in the PR in your existing isolated miner/report
environment, then retry the original report-preparation command with the SAME
round document and snapshot block. Preserve existing prepared/sent state and keys.
Do not retime the round or bypass commit/reveal deadlines. For the configured
December22 round, commit closes at02:16UTC (December21 18:16Pacific).

A local preparation failure is not an on-chain excuse. While the validator cannot
reconstruct a valid reference, it records an unresolved calculation, and the
reporting bonus is not awarded. All three assigned reports must verify for that
bonus. Once a corrected reference is available, an absent on-time commit can be
classified as missing. Forecast and ordinary scoring rules are separate.

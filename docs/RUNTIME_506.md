# Runtime 506 compatibility

Status: qualified signed runtime 506 approval included in this release.

This update targets runtime compatibility for the application version already
installed by an operator. It does not release NOAH V2.3, change scoring settings,
enable features, or require an application upgrade. Existing runtime guards stay
in force. Finney runtime 506 is an upstream chain version, separate from the NOAH
application version.

## Exact runtime

| Field | Value |
| --- | --- |
| Upstream tag | [v506](https://github.com/RaoFoundation/subtensor/releases/tag/v506) |
| Source | `536013fa7f00bff3aa254cc818d80d64da4772c9` |
| Spec / transaction version | 506 / 3 |
| Genesis | `0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03` |
| Compressed on-chain WASM blake2b-256 | `0xbe2a94cfee6188af05c86378158c7d417d053f403dd137fca2f73f01404dafcb` |
| Released WASM SHA-256 | `936acd3d7c2351dab9542dca6cd7a9378dc3104bb6aaf25a44463cfd6a523b69` |
| Explicit V15 metadata SHA-256 | `6aca05a77611045215a2c1b5643f5a6099b3042767ae9b59f0f8663c3bb1abbb` |

At 19:44 UTC on December 15, 2026, two independent finalized Finney readers
agreed at block 9729958. Their complete code bytes matched the official released
compressed WASM (3,405,123 bytes). The uncompressed compact WASM is a different
hash and cannot replace this identity. An independent reproducible build was not
performed.

## Qualification and delivery

The accepted 502-to-506 source interval includes Lending, RealPaysFee,
proxied MEV Shield, account-policy and transaction-wrapper changes. The complete
consumer-contract interval was reviewed, including intermediate releases.
Commitments, report/swap API definitions, swap implementation, staking availability
helpers, the staked-coverage migration and weight guards are unchanged in the
compared source files. Slow EMA arithmetic and Burn defaults retain their
existing behavior. Upstream lending and emission accounting do change live
balances; readers continue to use exact finalized proofs and runtime simulation.
This does not assert that all chain economic behavior is unchanged.

The existing application and its installed SDK passed paired token/EMA/Burn,
quota, staked-coverage, availability/lock and swap-boundary probes. Disposable
SR25519 fixtures for direct/proxy/sealed weights and both report formats passed
local signature verification and read-only node validation through semantic
account guards. No test transaction was broadcast and no production wallet was
used. Historical Burn/EMA and transaction preparation regressions also passed.
These checks establish compatibility for the tested consumers, not a successful
publication by an arbitrary account or a reproducible source build.

The regression tests use an ephemeral test authority and synthetic metadata;
they check fail-closed admission, historical-row retention, capability separation,
wrong metadata/transaction/code/genesis, corrupt signatures and rollback refusal.
They are not production approval bytes or full upstream semantic qualification.

The exact signed registry contains six entries, preserving all previous
497/498/499/501/502 rows and capabilities and adding 506 for `burn`, `ema`,
`reports`, `token` and `weights`.
Registry SHA256: `46a3403e83fe9df3c700a0543345dfffb5dafc492a5a3821474306b21ff4a3db`.
It uses the existing verification key; no new trust authority is introduced.
Follow [runtime compatibility setup](RUNTIME_COMPATIBILITY.md) to install the
packaged file or refresh from the direct HTTPS feed. Configure the same resolved
registry path and key in miner, report, validator and TypeScript verifier
processes. A downloaded file remains untrusted until its signature verifies.

Never bypass a runtime refusal or reuse a 502 approval for 506. Retain prior
approvals for historical replay. Real account delegation, funding, nonce,
publication reconciliation and finalized readback remain separate operational
requirements. Do not clear pending or unknown-send state to force publication.

This runtime update intentionally excludes Testnet. Host installation needs
its own authority and an exact installed-version preflight.
Retain pending days, intents, nonce/unknown-send state and accounting history.
Do not deploy an application artifact from a feature branch for this update.

## Runtime 507

The signed feed now includes runtime 507 and preserves all six earlier approvals. Official production WASM matches both finalized readers. Source: `c105acbefb108ef76170fcffeedd01a676ae2b40`. Transaction version remains 3. The child-key threshold fix affects an operation NOAH does not call. Installed consumer reads and five disposable signing routes passed without broadcasting.

Registry SHA256: 46a3403e83fe9df3c700a0543345dfffb5dafc492a5a3821474306b21ff4a3db

Code: `0x86a0dc0fc83da66ed325cbce1e79577504cba3aa36d7793c83c2bd70ae69506a`

V15 metadata SHA256: 9dad743ff8e5c274eea9139314f5cf8350dcc563cbe3ecf92106887ea544310c

Use the existing verification key and installation commands above to refresh the additive registry. No application/SDK upgrade or V2.3 release is required. Preserve pending publication state; admission does not prove a new publication succeeded.

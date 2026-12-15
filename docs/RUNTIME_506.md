# Runtime 506 compatibility preparation

Status: draft qualification, no production 506 approval shipped.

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

The accepted 502-to-506 source interval includes the intermediate Lending,
RealPaysFee, proxied MEV Shield, account-policy and transaction-wrapper changes.
The 505-to-506 version-only summary does not qualify this full interval. Review
report coverage and runtime APIs, swap arithmetic, quota/rollover, historical
Python/TypeScript proofs, effective Burn defaults, weight layout/readback and
actual signed proxy/report routes against each consumer's installed dependencies.
Unsigned call composition alone does not establish signed acceptance.

The regression tests use an ephemeral test authority and synthetic metadata;
they check fail-closed admission, historical-row retention, capability separation,
wrong metadata/transaction/code/genesis, corrupt signatures and rollback refusal.
They are not production approval bytes or full upstream semantic qualification.

Until qualification and production signing finish, the packaged registry remains
unchanged. A runtime refusal should remain visible. Do not bypass it or reuse a
502 approval for 506. After a separately reviewed signed additive registry is
available, follow [runtime compatibility setup](RUNTIME_COMPATIBILITY.md) with
the established verification key; preserve every previous row and capability.
Python and TypeScript must independently verify the exact signed bytes. An
approval must also be qualified with the operator's existing application and SDK.

This preparation intentionally excludes Testnet. Any later direct-Mainnet
installation needs its own authority and exact installed-version preflight.
Retain pending days, intents, nonce/unknown-send state and accounting history.
Do not deploy an application artifact from a feature branch for this update.

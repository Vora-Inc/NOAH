# Runtime 602 compatibility

The additive signed registry retains all eleven previous approvals and the existing verification key. Install or refresh it using [runtime compatibility instructions](RUNTIME_COMPATIBILITY.md). Noah scoring and deposit rules are unchanged by this compatibility-data update.

| Identity | Value |
| --- | --- |
| Official release | [v602](https://github.com/RaoFoundation/subtensor/releases/tag/v602) |
| Source | `2b776f21d01eab2c6bab28d8157d764448fa9040` |
| Spec / transaction | 602 / 3 |
| Released WASM blake2b-256 | `0x2100c33536a3970b725ffea30b93234c13348884b5276fba01dd61fb1942ec67` |
| Released WASM SHA-256 | `a51f9c77a2d76230c5afba374451e15d5c6203fe722e57b08735bc8dc1fc021f` |
| Explicit V15 metadata SHA-256 | `6d99f40f979880a973bf051485cf8347b717ab74e1ded127bd1be042b8701da7` |

The review covers the contracts used by Noah's token, EMA, effective-Burn, reports and weight consumers. Runtime602 adds basket redemption and read APIs, fixes basket/swap-credit bookkeeping and selective mechagraph validation, optimizes registration decay, and refunds successful direct gamma-deposit closure fees. Those changes preserve the exercised Noah call layouts, transaction version, signing extensions, report lock/availability interfaces and existing proxy route. Noah reads authoritative chain state and runtime swap simulations; this approval does not introduce local models of unrelated basket or lending economics.

Both independent finalized readers matched the exact official WASM bytes and V15 metadata. The existing validator SDK11.1.0/core0.1.3 passed token/EMA/Burn, quota, staked coverage, lock/availability and swap-boundary probes. Five disposable direct/proxy/sealed/report routes passed local signature verification and read-only runtime validation to the expected unfunded/unregistered-account guards. No transaction was broadcast by those probes and no production wallet was used. The isolated report interpreter passed its startup/isolation check.

This is consumer-specific compatibility qualification. It does not claim funded dispatch, actual daily publication, blanket SDK/account-policy support or an independent rebuild of the upstream runtime. Future versions still require their own reviewed identity and capability approval. All wrong-genesis, version, code, metadata and signature refusals remain.

The exact registry SHA-256 is `0af5eca7b44429630ee00fcb3a2c1e0c1935432e4e707097bb429e67da1ef43c`, containing twelve signed entries. Configure the same registry path and existing public verification key in miner/report and validator processes, and in both Python and TypeScript verifiers. The packaged file is usable without a network fetch. The default public-main HTTPS feed gains this registry only after the matching public PR merges; a prepared branch is a separate delivery surface.

# Runtime 601 compatibility

The additive signed registry retains all ten previous approvals and the existing verification key. Install/refresh it using [runtime compatibility instructions](RUNTIME_COMPATIBILITY.md). Noah scoring and deposit rules are unchanged by this registry update.

| Identity | Value |
| --- | --- |
| Official release | [v601](https://github.com/RaoFoundation/subtensor/releases/tag/v601) |
| Source | `26b0fa5537fa93668b3292f3f00563fcc9e291f3` |
| Spec / transaction | 601 / 3 |
| Compressed WASM blake2b-256 | `0xa98bc8fce22ffcf5217bc9dffb6a459369be1e0fc29be14467c75121b2c2bf7c` |
| Released WASM SHA-256 | `8cfb23df0fc2a2fbc149c81744fd9f16c96c80ed0144cd4d00fd72f8a5a96528` |
| Explicit V15 metadata SHA-256 | `a45e78d3c1faaab99ce00cb511e3cd6d895a6e960224f8797cbe466db09a44e6` |

601 introduces tunable native and swap fees, locked buy-long/lending changes, coldkey/hotkey swap accounting and weight changes, and paid channel-commitment quota behavior. The existing weight and free `set_commitment` call layouts, transaction version and signed extensions remain compatible with the exercised Noah consumers. The NonFungible weight/report route remains supported. Noah reads authoritative finalized state and runtime swap simulations rather than reproducing the new lending/fee economics.

Exact official WASM bytes and V15 metadata matched both independent readers. Installed SDK11.1.0/core0.1.3 passed paired token/EMA/Burn, quota, coverage, lock/availability and swap-boundary reads. Five disposable SR25519 direct/proxy/sealed/report signing routes passed local signatures and read-only runtime validation to expected account guards; no transaction was broadcast. The isolated report interpreter passed startup/isolation. This is consumer-specific compatibility evidence, not funded dispatch, actual daily publication, blanket PQ/lending support or an independent runtime rebuild.

All five capabilities (`burn`, `ema`, `reports`, `token`, `weights`) bind the exact tuple. Historical admissions and wrong-version/code/metadata/genesis/signature refusal boundaries remain.

Registry SHA-256: `20755529ad668e93ab93dcae6f9e1c4a07859fa07da5062b939db3e5e715b36d`.

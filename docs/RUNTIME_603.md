# Runtime 603 compatibility

This additive signed registry retains all twelve previous approvals and the existing verification key. Use the [runtime compatibility setup](RUNTIME_COMPATIBILITY.md) for both miner/report and validator clients, including Python and TypeScript. Scoring, deposit minimums and the deliberately spot-only forecast hurdle are unchanged by this approval-data update.

| Identity | Value |
| --- | --- |
| Official release | [v603](https://github.com/RaoFoundation/subtensor/releases/tag/v603) |
| Source | `8f13c4442fd62a29c7f850e1244cc9053104ebb1` |
| Spec / transaction | 603 / 3 |
| Released compressed WASM blake2b-256 | `0x7cedc4921cd7e2e6c88de0fb8a9d0ea43236f0a6b6cb8d5969c8724e273d698d` |
| Released compressed WASM SHA-256 | `6f870070346129cdcd5718a4b55d46e3cccf2039fb1db9a7f463a371177487ee` |
| Explicit V15 metadata SHA-256 | `8cbce06d31bd9cda3fc2c53b7bcd5a2c0b8743f65921cd2371c9912598451eaa` |
| Signed registry SHA-256 | `2920c1e9d5ca8a879ec29ae4986dd2097d27396194f9038a73ca14ddfc67de71` |

The thirteen-entry signed registry adds the exact 603 identity for token, EMA, Burn, reports and weights. Wrong genesis, transaction version, code, metadata, capabilities or signature still refuse. The released compressed WASM matches both independent finalized readers byte for byte; its digest and upgrade manifest bind the full official source commit.

Upstream 603 changes short-cover credited flow, caps cover credit, changes emission-funded gamma flow accounting, and adds the root-settable pool-depth ramp `FlowPriceLiquidityK`. At the qualification snapshot, this setting was already `1000000000000` rao with maturity lambda 1, even though the release default is dormant. Noah reads actual emission storage for forecast truth and existing raw slow-EMA/spot fields for valuation. Its approved forecast baseline formula is unchanged. No chain governance parameter is changed by this registry.

Existing consumed storage and API layouts, direct/proxy/sealed weight calls, Commitments calls and transaction version remain compatible. SDK 11.3.18/core 0.1.25 adds the new admin/storage bindings; the existing qualified SDK 11.1.0/core 0.1.3 passed Noah's exercised routes without a dependency upgrade. Paired probes covered token/EMA/Burn, report quota, lock/availability, staked coverage and swap boundaries. Five disposable transaction routes verified signatures and reached expected post-authentication unfunded/unregistered rejections through read-only runtime validation. No transaction was broadcast and no production wallet was loaded by qualification. The isolated report worker passed startup checks.

These are consumer-specific checks, not blanket SDK/account-policy certification or proof of an actual funded publication. Future runtimes require their own approval. The packaged signed registry works offline. The public-main HTTPS feed gains it only after the matching reviewed public update merges; a local proposal is not feed delivery.

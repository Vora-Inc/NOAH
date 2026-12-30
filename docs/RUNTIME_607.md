# Runtime 607 compatibility

The signed fifteen-entry registry adds Finney 607 for token, EMA, Burn, reports and weights, preserving all fourteen prior rows and the existing verification key. Use [runtime compatibility setup](RUNTIME_COMPATIBILITY.md) for both miner/report and validator clients. A checkout alone does not configure a running client; existing images need a verified registry/feed or a new image build.

| Identity | Value |
| --- | --- |
| Official release | [v607](https://github.com/RaoFoundation/subtensor/releases/tag/v607) |
| Source | `f28fe2cc5b6354987f56e90626a4657fb78a03fa` |
| Spec / transaction | 607 / 3 |
| Compressed WASM blake2b-256 | `0xb6434495131bfea122ee0ce11023128fddeda0a35a18b4a143563376e0fdfbce` |
| Compressed WASM SHA-256 | `0b922e11c25fa48bb9807f8f5bd3540df1cc1c5fe611997a6c4dbcfe339efa64` |
| Explicit V15 metadata SHA-256 | `04d72cbd4ef990e53c7d77e6eed20f0899cdb0198840a6383697e5f8775b5ff3` |
| Signed registry SHA-256 | `6bbc42f17dbea576a0ed851995c790886c6b331a9fbec920bdb83528b4ccb101` |

Both independent finalized readers matched the exact released compressed WASM (2629850 bytes). The official deployment records first607 block9834222. No independent upstream rebuild is claimed. V14 metadata matches604 except the version constant: existing calls, storage, events, signed extensions and runtime API layouts remain unchanged.

Runtime606 disables proof-based post-quantum account migration. Runtime607 retains that restriction and applies a one-shot cleanup of six exact invalid bindings. Existing signed bindings and bound-account policy remain in effect; this approval does not convert accounts or bypass signing policy. Operators must check their own account eligibility. Current consumer qualification confirmed the validator and proxy accounts are unbound classical accounts, not hashed accounts, with global EC freeze off.

Paired probes passed token/EMA/Burn, report quota and staked coverage, availability/locks and swap simulation boundaries. Installed SDK11.1.0/core0.1.3 prepared five disposable direct/proxy/commitment/report signatures and runtime validation reached expected post-authentication guards. No production wallet or transaction submission was used. This establishes signature interoperability, not successful publication or CRv3 commit/reveal execution. Isolated report-wallet/decoder startup passed without a dependency change.

No Noah scoring, deposit, forecast, economic configuration or application change is included. Wrong genesis, transaction version, code, metadata, capability and signature still refuse. 605/606 are not added as production approvals. Historical proofs remain covered by retained qualifications. The HTTPS feed carries607 only after this public PR merges; before then use the reviewed signed file and maintained append-only installer. Actual native publication/readback remains a separate functional check.

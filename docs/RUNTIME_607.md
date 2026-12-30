# Runtime 607 compatibility

The signed sixteen-entry registry adds Finney 607 for token, EMA, Burn, reports and weights, including historical606 read support while preserving all fifteen previously signed rows and the existing verification key. Use [runtime compatibility setup](RUNTIME_COMPATIBILITY.md) for both miner/report and validator clients. A checkout alone does not configure a running client; existing images need a verified registry/feed or a new image build.

| Identity | Value |
| --- | --- |
| Official release | [v607](https://github.com/RaoFoundation/subtensor/releases/tag/v607) |
| Source | `f28fe2cc5b6354987f56e90626a4657fb78a03fa` |
| Spec / transaction | 607 / 3 |
| Compressed WASM blake2b-256 | `0xb6434495131bfea122ee0ce11023128fddeda0a35a18b4a143563376e0fdfbce` |
| Compressed WASM SHA-256 | `0b922e11c25fa48bb9807f8f5bd3540df1cc1c5fe611997a6c4dbcfe339efa64` |
| Explicit V15 metadata SHA-256 | `04d72cbd4ef990e53c7d77e6eed20f0899cdb0198840a6383697e5f8775b5ff3` |
| Signed registry SHA-256 | `8bcf2a81e967ccf5b7c85b6e04119a492279c177cdbd25ea8c0a59dcdd2be041` |

Both independent finalized readers matched the exact released compressed WASM (2629850 bytes). The official deployment records first607 block9834222. No independent upstream rebuild is claimed. V14 metadata matches604 except the version constant: existing calls, storage, events, signed extensions and runtime API layouts remain unchanged.

Runtime606 disables proof-based post-quantum account migration. Runtime607 retains that restriction and applies a one-shot cleanup of six exact invalid bindings. Existing signed bindings and bound-account policy remain in effect; this approval does not convert accounts or bypass signing policy. Operators must check their own account eligibility. Current consumer qualification confirmed the validator and proxy accounts are unbound classical accounts, not hashed accounts, with global EC freeze off.

Paired probes passed token/EMA/Burn, report quota and staked coverage, availability/locks and swap simulation boundaries. Installed SDK11.1.0/core0.1.3 prepared five disposable direct/proxy/commitment/report signatures and runtime validation reached expected post-authentication guards. No production wallet or transaction submission was used. This establishes signature interoperability, not successful publication or CRv3 commit/reveal execution. Isolated report-wallet/decoder startup passed without a dependency change.

No Noah scoring, deposit, forecast, economic configuration or application change is included. Wrong genesis, transaction version, code, metadata, capability and signature still refuse. 605 is not added. Historical606 has only burn, EMA, reports and token capabilities; it cannot approve weight publication. Historical proofs remain covered by retained qualifications. The HTTPS feed carries607 only after this public PR merges; before then use the reviewed signed file and maintained append-only installer. Actual native publication/readback remains a separate functional check.

The exact606 parent was live at9834082–9834221. Its source is `9f22150bc83258c8ee65bb67aeaf6db2f24f5f0c`, code `0x42cd10f1975964debc23a6f4ab2c6fcd391667008f1666d35fbb16726bb672f1`, V15 metadata `a792c82530020cdedb61541392cdfedf5fcb97bd64ee26e2519b6cd9d3340d20`, and compressed WASM SHA256 `5fbd8e08b28c4556bd5164369c4e3f6353bccabc6a5fd5f3274d6b56e0f78e5e`. Both independent readers matched the official606WASM and historical consumer probes. Adding this row resolves the reproduced token-parent refusal at first607block9834222. The separate exact-schema EMA guard still refuses that single upgrade block when the SDK supplies parent metadata; no fallback or guard relaxation is included. Interior606/607 reads passed.

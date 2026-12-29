# Runtime 604 compatibility

This additive registry retains all thirteen previous approvals and the existing verification key. Use the [runtime compatibility setup](RUNTIME_COMPATIBILITY.md) for both miner/report and validator clients, including Python and TypeScript. Scoring, deposit minimums and the deliberately spot-only forecast hurdle are unchanged by this approval-data update.

**Status: signed.** The packaged registry verifies against the existing verification key. Configure and verify it on each client; a software checkout or merged PR alone does not configure a running installation.

| Identity | Value |
| --- | --- |
| Official release | [v604](https://github.com/RaoFoundation/subtensor/releases/tag/v604) |
| Source | `c8bd005c7df37d4144a8d11881c51f6cfd2392d1` |
| Spec / transaction | 604 / 3 |
| Released compressed WASM blake2b-256 | `0xd64f4d424435dc3fe6938f9ffaea60394fc3f2aff4640241715c7f7e143dbcaf` |
| Released compressed WASM SHA-256 | `c8df142c5b876e54dde7f1bf82bce788186ae55cc2fbc9e7b0f57cab988360a7` |
| Explicit V15 metadata SHA-256 | `98532edef84384f77081ee9bd27df774d2dcbf8eda71b0c58fdbe86458336d90` |
| Signed registry SHA-256 | `729d9ab058b09f9e679b89e2493e956736590d4f8b65623fd8fa18c1591686ac` |

The fourteen-entry registry adds the exact 604 identity for token, EMA, Burn, reports and weights. Wrong genesis, transaction version, code, metadata, capabilities or signature still refuse.

Verified before signing: two independent finalized readers agree on spec, transaction version, code and metadata; the released compressed WASM is byte-identical to on-chain code; and its published digest and deployment record name the full official source commit. Runtime 604 activated at block 9830527. The SubtensorModule storage version stays 7, and the signed extensions are unchanged.

The metadata change from 603 is additive only: call `allow_coldkey_swap_from` (201), event `ColdkeySwapAllowedFromSet` (185), and storage `ColdkeySwapAllowedFrom` and `HashedAccounts.RegistrationSponsor`. Apart from the version constant, no existing call, event, storage or constant layout or pallet index changed.

Upstream 604 also restricts `create_pure` and `create_safe_pure` to `Any` proxies, tightens reveal-round admission for CRv3 timelocked commits, and changes EVM staking precompile gas metering. In the node RPC, separately from the runtime, it limits `state_getKeys` and `childstate_getKeys` to unsafe mode and caps `state_queryStorageAt`, read proofs and storage subscriptions at 1,000 keys. For Noah this is approval data only: no scoring, deposit or forecast change, and no chain governance parameter is changed by this registry.

Compatibility probes exercised token/EMA/Burn, report quota and coverage, lock/availability and swap simulations. SDK11.1.0/core0.1.3 prepared and locally signed direct weights, proxy weights, sealed hash commitments and Raw32/BigRaw report calls with disposable unfunded/unregistered keys. Runtime validation reached the expected post-authentication guards; no production wallet or transaction submission was used. This does not establish successful CRv3 timelocked commit/reveal execution under the tightened reveal-round guard. Current direct-weight consumers keep their existing nonce, fee, era, identity and finality safeguards.

The HTTPS feed carries this registry after the corresponding public update merges. Before then, install the reviewed signed file with the maintained append-only installer. Actual weight publication/readback remains an installation-specific functional check. Future runtimes require their own approval.

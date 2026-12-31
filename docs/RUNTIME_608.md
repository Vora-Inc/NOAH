# Runtime 608 compatibility

The seventeen-entry signed registry adds Finney608 for token, EMA, Burn, reports and weights, preserving all sixteen older qualifications and the existing verification key. Historical606 retains four read capabilities and no weight permission. Configure the actual running client using [runtime compatibility setup](RUNTIME_COMPATIBILITY.md); existing images need an updated image or verified registry/feed.

| Identity | Value |
| --- | --- |
| Official release | [v608](https://github.com/RaoFoundation/subtensor/releases/tag/v608) |
| Source | `f07227d6c0b25bfe630a269b71b74defd87be922` |
| Spec / transaction | 608 / 3 |
| Compressed WASM blake2b-256 | `0x7e4ef57ed4b256a5af6f2552eb9099f61a39e279bae412e00a91b04c59128f3f` |
| Compressed WASM SHA-256 | `8c2e143c1ce9da3f4c6095812ad1d42fc7273df2653b643a415826af3c239929` |
| Explicit V15 metadata SHA-256 | `e9bbe53abef00f19c60bbb7e8368f4c5a454b90a85d95c924360607c2ce013ec` |
| Signed registry SHA-256 | `2fd53829f9c9a082aeb76ac9dc68730a1439b333047c2b2e84c80ebc7cbcfec5` |

Both independent finalized readers matched the exact official2629599-byte compressed WASM. The official deployment records first608block9844527. No independent upstream rebuild is claimed. Reader metadata layouts match607 except System.Version; existing storage, events, call layouts, signed extensions and runtime API shapes remain.

608restricts Wasm contract upload and instantiation to root. ContractsApi upload/instantiate refuse with BadOrigin; those operations are outside the Noah token/EMA/Burn/report/weight consumers. Transaction version remains3. No storage migration or Noah economic-policy/application change is required. Existing classical-signing account policy remains enforced. Unsent payloads prepared under an earlier spec must be rebuilt by the normal guarded signer; never resend an uncertain transaction or rewrite its journal.

Paired token/EMA/Burn/report quota and coverage/availability/lock/swap probes pass. Installed SDK11.1.0/core0.1.3 passes five disposable direct/proxy/commitment/report signature and runtime-validation routes; no production wallet or transaction submission was used. Isolated report-worker startup passes with its existing wallet/decoder. These are interoperability checks; actual production publication and finalized applied weights are separate evidence.

Wrong genesis, transaction version, code, metadata, capabilities, signature or regressive registry still refuse. No signature or runtime guard is weakened. The published main HTTPS feed carries608only after this compatibility PR merges; an unmerged branch or local package is not a completed public rollout. Install only the verified signed file through the maintained append-only installer with the existing public verification key.

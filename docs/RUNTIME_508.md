# Runtime 508 compatibility

The signed registry adds Finney runtime 508 while preserving all seven previous
approvals and the existing verification key. Install it using the
[runtime compatibility instructions](RUNTIME_COMPATIBILITY.md).

| Field | Value |
| --- | --- |
| Official release | [v508](https://github.com/RaoFoundation/subtensor/releases/tag/v508) |
| Source | `2ef149c0960e9e5495af2833b35574cb4e69ee8a` |
| Spec / transaction | 508 / 3 |
| Compressed WASM blake2b-256 | `0xfff89d91c8b0ad16124429cdfff864269a27cf135a4b5bd572f0890cd73ae9e9` |
| Released WASM SHA-256 | `bfdc937db26ae7d8790c4c93ea02553ad0d90149aea73105f33d664c967adcef` |
| Explicit V15 metadata SHA-256 | `f16a79a0bd00574e68dc317d3f8f756748979d65657b41d4533e5491313242ca` |

Runtime 508 changes chain accounting, lending and swap arithmetic, adds a Lending
proxy type, and retains transaction version 3. Existing Validate/Weights proxy
scope and the report commitment calls remain compatible. NOAH consumes finalized
chain values and runtime swap simulation; this update does not claim that chain
economics are unchanged or enable new lending functionality.

Qualification compared complete WASM bytes and explicit metadata across two
independent finalized readers with the official release. Token/EMA/Burn, report
quota, staked coverage, availability/lock mass and swap-boundary probes agreed.
Disposable SR25519 direct/proxy/sealed weight and Raw32/BigRaw report transactions
passed local signature checks and read-only runtime validation through expected
account guards. No test transaction was broadcast. These checks do not establish
funded dispatch, a new daily publication, all PQ signing schemes, or an independent
reproducible runtime build.

The registry authorizes `burn`, `ema`, `reports`, `token` and `weights` only for
the exact reviewed tuple. Historical approvals and all mismatch/signature guards
remain in force. Runtime compatibility and V2.3 scoring activation are separate
settings; installing the registry does not select a scoring policy.

Registry SHA-256: `a0b2eec7d19e3b3a798a478ec686f4d9fe0daa6f89f561a1dfa09c547e3b3fd4`.

# Runtime 509 compatibility

The signed registry adds Finney runtime 509 while preserving all eight previous
approvals and the existing verification key. Install it using the
[runtime compatibility instructions](RUNTIME_COMPATIBILITY.md).

| Field | Value |
| --- | --- |
| Official release | [v509](https://github.com/RaoFoundation/subtensor/releases/tag/v509) |
| Source | `30a3d5cd5ab804e570d2e0c22b278cb426687f67` |
| Spec / transaction | 509 / 3 |
| Compressed WASM blake2b-256 | `0x88e1ca4c20acfa9b632874d0368cc03305d3de7bae5869fd68e63938287ead98` |
| Released WASM SHA-256 | `947874af6ddcc2cb46ff3c70c36993ae06d0f13754b9b2cbac3edec76945fee2` |
| Explicit V15 metadata SHA-256 | `5bdadfd33fabe2c8899c779caa067921efbac7b5c5c201e8d8f9c2b89a2e72ef` |

Runtime 509 adds forward-only credited-flow accounting, optional rank-based
emission gating and a maturity price discount. At qualification the new flow
gate was disabled, the maturity discount zero and the existing price gate enabled.
These upstream controls can change chain emission economics after root cutover.
NOAH consumes finalized chain values and swap simulation; its scoring policy,
allocation, report format and signing rules are unchanged by this registry.

SubnetInfoRuntimeApi v5 adds read-only flow queries. Existing report runtime APIs,
staked coverage, commitment quota, token/EMA/Burn layouts and transaction version 3
remain compatible. PoolLiquidityTaxed is now an epoch/dissolution summary; NOAH
does not consume that event. New staking/locking, lending and root controls are
outside the capabilities qualified here. The installed SR25519 SDK routes were
qualified without a dependency update; this does not qualify every new SDK feature.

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

Registry SHA-256: `cc1ac8e6bb413091abf62faf95a1afd5bab4b0691af64f5b12f5664e3ee21667`.

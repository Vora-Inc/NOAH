# Runtime 600 compatibility

The signed registry adds Finney runtime 600 and retains all nine previous
approvals and the existing verification key. Install or refresh it using the
[runtime compatibility instructions](RUNTIME_COMPATIBILITY.md).

| Field | Value |
| --- | --- |
| Official release | [v600](https://github.com/RaoFoundation/subtensor/releases/tag/v600) |
| Source | `e51a5410a594c9e9db91ea3cac66c093e0c832ce` |
| Spec / transaction | 600 / 3 |
| Compressed WASM blake2b-256 | `0x334855c0480954ea8f29ec080bf073fc6df55448b8a37c581de2983472f18a27` |
| Released WASM SHA-256 | `628afc39f74e0974718b16c4c6b21cca50e5d9f7b80ba6fa786f74bbb55ed6a0` |
| Explicit V15 metadata SHA-256 | `ef4a4d4722109875ef4d28af22b0338bcb03610aa0faed0d698a1493fd0c6fd5` |

Runtime 600 changes upstream flow ranking from signed credited TAO to signed
credited TAO divided by the square root of the current pool TAO reserve. Signs,
zero reserves and ties use exact integer comparisons. Ranking views change even
when the optional flow gate is off. This can change upstream emission economics
when the flow gate is enabled; a rank alone does not determine a payout.

At qualification the upstream flow gate was off, the existing price gate on and
the maturity discount 1. That discount differs from the earlier runtime509
observation; the registry preserves upstream state. NOAH reads raw finalized
EMA/spot/storage and authoritative swap simulation rather than reproducing this
emission pipeline. Noah scoring, allocation, report format and signing policies
are unchanged by this approval.

Transaction version3, signed extensions/account types, proxy filters, existing
weight and commitment calls, report quota/coverage/locks, token/EMA/Burn layouts
and consumed runtime APIs are unchanged from509. No SDK, wallet, decoder or
application dependency upgrade is required for the exercised consumer routes.

Qualification matched complete released WASM bytes and V15 metadata across two
independent finalized readers. Token/EMA/Burn, report quota, staked coverage,
availability/lock mass and swap-boundary probes agreed. Five disposable SR25519
weight/report signing routes passed local signatures and read-only runtime
validation to expected account guards. The actual isolated report worker passed
startup/isolation checks. No test transaction was broadcast. These checks do not
establish funded dispatch, actual600 daily publication, blanket PQ qualification
or an independent reproducible runtime build.

The registry admits `burn`, `ema`, `reports`, `token` and `weights` only for the
exact reviewed tuple. All historical qualifications and mismatch/signature guards
remain. Installing compatibility data does not select a scoring policy.

Registry SHA-256: `f8e680c8cbb0ea627723353736ee9b682a71877df784f862cc5da30001fdd8fb`.

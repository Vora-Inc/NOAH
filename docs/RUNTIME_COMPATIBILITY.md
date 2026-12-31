# Runtime compatibility

Clients can load signed approvals for newly reviewed chain runtimes without a
software update. An approval binds the chain genesis, spec version, transaction
version, exact WASM hash, V15 metadata digest, upstream source commit and the
reviewed capabilities. Existing packaged qualifications remain usable.

The report tool bundles the reviewed Finney runtime 499 WASM and source pins,
including stake coverage and commitment quota. Runtime 499 reports need no feed
configuration. The signed feed below supplies the other runtime consumers and later reviewed runtimes.

The report tool also bundles the reviewed Finney runtime 501 WASM and source
pins, including stake coverage and commitment quota. Runtime 501 reports need
transaction version 3 and no feed configuration. Spec 500 was never live on
Finney; 499 was followed directly by 501.

Runtime 502 requires the signed registry for reports as well as the other
consumers. The approval binds transaction version 3, WASM code hash
`0x75c89480832a120dff0163a2abca837efd5b6ed6ea9da3e23ddb8efefff949d3`,
V15 metadata SHA-256
`ba1dcb66dce0d214d35a373b2bf296ca2a50f94a43d7ae4568d9433d3bed1385`
and upstream tagged source `5bc718c48d93444b17787504affebda7999fd53a`.
The review compared live WASM bytes and metadata across independent readers.
The official release binary was unavailable, so an independent comparison of
that binary with the tagged source remains unverified. The signed approval
records the reviewed compatibility decision; it does not establish a
reproducible source-to-binary build. Runtime and publication checks remain active.

Runtime 506 and 507 also require the registry for reports and other runtime
consumers. Their exact identities and qualification are retained in
[the historical compatibility notes](RUNTIME_506.md).

Runtime 508 requires the registry and binds transaction version 3, official
source `2ef149c0960e9e5495af2833b35574cb4e69ee8a`, compressed WASM code hash
`0xfff89d91c8b0ad16124429cdfff864269a27cf135a4b5bd572f0890cd73ae9e9`
and explicit V15 metadata SHA-256
`f16a79a0bd00574e68dc317d3f8f756748979d65657b41d4533e5491313242ca`.
See [runtime 508 compatibility](RUNTIME_508.md) for scope and limitations.

Runtime 509 also requires the signed registry. Its exact released WASM, metadata,
source identity, consumer qualification and upstream economic changes are in
[runtime 509 compatibility](RUNTIME_509.md). This approval preserves existing
Noah scoring settings and historical runtime qualifications.

Runtime 600 also requires the signed registry. See [runtime 600 compatibility](RUNTIME_600.md)
for exact released WASM, V15 metadata, source identity, consumer qualification and
upstream reserve-adjusted flow ranking. This update preserves Noah scoring policy
and all historical runtime qualifications.

Runtime 601 requires the additive signed registry. See [runtime 601 compatibility](RUNTIME_601.md) for exact identities and qualification scope.

Runtime 602 also requires the additive signed registry. See [runtime 602 compatibility](RUNTIME_602.md) for its official source, WASM identity and consumer-specific qualification.

Runtime 603 and604 also require the additive signed registry. See [runtime603 compatibility](RUNTIME_603.md) and [runtime604 compatibility](RUNTIME_604.md) for official source/WASM/V15 metadata identities and consumer qualification.

## Install the reviewed Finney registry

This release supplies signed approvals for Finney 497, 498, 499, 501, 502, 506, 507, 508, 509, 600, 601, 602, 603, 604, historical606 (read capabilities only),607 and **608 / transaction version 3**, covering `burn`, `ema`, `reports`, `token` and `weights`. Bundled report pins cover the report tool; validator weights and token/EMA/burn consumers must also configure this signed registry.

The actual public Ed25519 verification value is distributed in [finney-public-key.txt](../runtime-approvals/finney-public-key.txt). It is independent of miner and validator wallets. The SHA-256 fingerprint of its decoded 32 bytes is `c6703e557d01f4276e406c24ae01457c2d4ce3531f9e8fe01ec9a45d84573f89`. Check that fingerprint against your trusted release channel before first use; a download URL alone does not establish trust.

From the public repository root, use the validator interpreter or isolated report interpreter, which supplies PyCryptodome. Choose a directory owned by the refresh-job user:

```sh
export NOAH_RUNTIME_APPROVAL_KEY="$(cat runtime-approvals/finney-public-key.txt)"
export NOAH_RUNTIME_APPROVALS="$HOME/.local/share/noah/runtime-approvals/finney.approvals"
mkdir -p "$(dirname "$NOAH_RUNTIME_APPROVALS")"
python -B -m noah.chain.runtime_upgrade install \
  --path "$NOAH_RUNTIME_APPROVALS" \
  --key "$NOAH_RUNTIME_APPROVAL_KEY" \
  --file runtime-approvals/finney.approvals
```

The verifier must report `installed` with seventeen entries for this release. The signed registry SHA-256 is `2fd53829f9c9a082aeb76ac9dc68730a1439b333047c2b2e84c80ebc7cbcfec5`. The installer rejects a bad signature or any update that removes or changes an existing qualification.

Use an absolute regular path with no symlink aliases. Keep both environment variables available to miner/report processes. Add those same two resolved values to the validator settings file if it starts with `--env`; shell exports do not override that file. Give Python and TypeScript verifiers the same path and key. The file and download URL remain untrusted until signature verification succeeds.

After this update is merged, the direct HTTPS feed is `https://raw.githubusercontent.com/Vora-Inc/NOAH/main/runtime-approvals/finney.approvals`. To install from it instead of the packaged file, replace `--file runtime-approvals/finney.approvals` with `--url` and that URL. Keep historical approvals with retained proof evidence.

`--url` accepts an HTTPS endpoint without redirects. A failed fetch or a signed
document that drops an existing approval leaves the previous file in place.
Retain the file with historical scoring evidence so verifiers can still read
proofs from an earlier runtime. Rotate a compromised approval key through the
normal managed release and verify historical evidence before retiring its files.

## Keep miner and validator approvals current

Configure one HTTPS feed of successive signed registries. Keep the signer
offline and serve only the signed registry. Append newly qualified runtimes
while retaining prior entries for historical replay.

Give the refresh job a dedicated settings file and point the miner, validator,
and report workers at the same local path and public key.

With the two exports above still set, create a separate three-setting refresh file. This resolves the home path before writing; the settings parser does not expand shell variables inside a saved file.

```sh
cat > runtime-sync.env <<EOF
NOAH_RUNTIME_APPROVALS=$NOAH_RUNTIME_APPROVALS
NOAH_RUNTIME_APPROVAL_KEY=$NOAH_RUNTIME_APPROVAL_KEY
NOAH_RUNTIME_APPROVAL_URL=https://raw.githubusercontent.com/Vora-Inc/NOAH/main/runtime-approvals/finney.approvals
EOF
```

Run this command once to verify the feed, then use the host scheduler to run
it every five minutes. Use the isolated report interpreter on miner hosts or
the validator interpreter on validator hosts.

```sh
python -B -m noah.chain.runtime_upgrade sync --env runtime-sync.env
```

Keep write access to the registry directory with the refresh job owner. For
containers, mount the directory so the readers can see atomic replacements
of the registry file. Give consumer containers a read-only mount and pass
only the path and verification key to them. Monitor refresh failures through
the scheduler and keep the last verified registry available during a feed outage.

Python and TypeScript verify the local registry independently. They read
entries on demand, and the validator retries a runtime-gated day when the
registry changes. Once the feed is configured, publishing an approval for a
compatible runtime requires no new miner image or validator release.

Operators can exercise a prospective runtime with `runtime_upgrade rehearse`
on two finalized qualification readers. For an unapproved runtime provide
`--source` with the full reviewed source commit and `--wasm` with the exact
candidate bytes. The command uses disposable trust scoped to read-only proof
readers and composes unsigned calls. A production approval still requires
behavioral review and the operator's signature.

The first line is the lowercase hex signature. The signed bytes start on the
next line with `noah-runtime-approvals/1`, followed by tab-separated rows with
these fields in order. End every line with LF.

```text
genesis  spec  transaction  wasm_hash  metadata_sha256  source_commit  capabilities
```

Use `0x` for genesis and WASM hashes. Use lowercase hex without a prefix for
metadata and source commit. Sort rows by genesis and numeric spec. Sort
capabilities alphabetically with commas between them. Available capabilities
are `burn`, `ema`, `reports`, `token` and `weights`. EMA requires token approval.

## Locate the report implementation

From the public repository root, match the full path when locating the backing
implementation (`-name` only matches a basename):

```sh
find noah -type f -path '*/reports/backing/*' \( -name 'constants.py' -o -name 'commitment_quota.py' \)
```

Runtime 607 requires the additive signed registry. See [runtime 607 compatibility](RUNTIME_607.md) for exact identities, account-policy review and qualification limits.

The607registry includes historical606 for parent-dependent token/report replay. It does not authorize606weight publication. The strict EMA schema guard remains enforced at exact runtime-upgrade blocks.

Runtime608 requires the additive signed registry. See [runtime608 compatibility](RUNTIME_608.md) for the root-only contract change, exact identities and qualification limits. The607qualification and historical606read support remain intact.

# Runtime compatibility

Clients can load signed approvals for newly reviewed chain runtimes without a
software update. An approval binds the chain genesis, spec version, transaction
version, exact WASM hash, V15 metadata digest, upstream source commit and the
reviewed capabilities. Existing packaged qualifications remain usable.

The report tool bundles the reviewed Finney runtime 499 WASM and source pins,
including stake coverage and commitment quota. Runtime 499 reports need no feed
configuration. The optional signed feed below supports later reviewed runtimes.

Set `NOAH_RUNTIME_APPROVAL_KEY` to the trusted Ed25519 public key as 64 lowercase
hex digits. Set `NOAH_RUNTIME_APPROVALS` to the locally installed regular approval file.
Use a direct path beneath your home, working directory, standard temporary
directory, or one of `/etc`, `/opt`, `/run`, `/srv` and `/var`.
The runtime does not follow symlink aliases for operator files.
Obtain the public key from the release operator through a trusted channel.
Treat the file and download URL as untrusted until signature verification passes.
Use the validator or isolated report runtime for imports that need PyCryptodome.
The public key is for runtime approval only and is independent of miner and
validator wallets.

Install a cached registry atomically from an approved source with the same key
configured on the client. This example reads a downloaded file.

```sh
python -m noah.chain.runtime_upgrade install \
  --path "$NOAH_RUNTIME_APPROVALS" \
  --key "$NOAH_RUNTIME_APPROVAL_KEY" \
  --file /path/to/downloaded-approvals
```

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

```dotenv
NOAH_RUNTIME_APPROVALS=/etc/noah-runtime-compatibility/registry.approvals
NOAH_RUNTIME_APPROVAL_KEY=<trusted-ed25519-public-key-hex>
NOAH_RUNTIME_APPROVAL_URL=https://raw.githubusercontent.com/Vora-Inc/NOAH/main/runtime-approvals/finney.approvals
```

Run this command once to verify the feed, then use the host scheduler to run
it every five minutes. Use the isolated report interpreter on miner hosts or
the validator interpreter on validator hosts.

```sh
python -B -m noah.chain.runtime_upgrade sync --env /path/to/runtime-sync.env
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

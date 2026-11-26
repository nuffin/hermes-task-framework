# task-lifecycle-portability reconciliation

Scope: reconcile only `skills/task-lifecycle-portability/SKILL.md` in the task-framework-skill-compaction worktree. This pass writes only that target and the same-directory reconciliation artifact; it does not modify other skills, code, schema, CLI, tests, Personal Suite source, pip packages, remotes, or shared systems.

## File hashes

- Target before: `7998eff85c3b8e3a9c4897e4c4308c81e073522955be07112bf3d06aa0c004ea`
- Target after: `6f0d5ac80de8381724a0b6a302b6663827e207743a772d541077cd50bf5f1b97`

## Authority evidence

Reviewed the task-framework entry point and the requested references. The following SHA-256 values record the authority inputs used for this reconciliation:

- `skills/task-framework/SKILL.md` — `94e52aebd14baff27b16e2b52eb4943df1f088a59e71f6f4fb1770397969e8fc`
- `skills/task-framework/references/canonical-runtime-contract.md` — `2aa03e3c23639761f446d1f5d42a9a7e3c74fed9556d9360c20de9ee41c0e927`
- `skills/task-framework/references/lifecycle-and-state-machine.md` — `ec1e42d83dd407bce2df78663a69e276270a26d4520908df4f782e98c03e8813`
- `skills/task-framework/references/task-directory-layout.md` — `1a7dd20b0894c170b9cbc2a624cccbec7930d95b3d89a742443c3b4e58f1e8b2`
- `skills/task-framework/references/command-and-legacy-reference.md` — `a6d03c403448173bf65d65590e906ad57c3cbe6fd24f3fee2cda2372b54a807b`
- `skills/task-cross-machine-sync/SKILL.md` (read-only cross-check) — `d68111a17d3a304d4b7660d5931e02d183e66bcab48d2b25f3084c9cb4ff5085`

Key reconciled boundaries:

- Canonical sources remain the contract, concrete-step brief, and append-only event log; projections do not become fact sources.
- Receipts/evidence and artifact references remain byte/digest/readback-bound evidence, not task completion.
- Task identity, epoch, attempt, provider/model/resolver, and process/session/dispatch continuity are preserved only when contract-backed; machine paths, ports, environment overlays, and all secrets/credentials are excluded.
- Relocation requires containment, authorized target, digest/order/CAS/readback checks, and does not rewrite canonical facts or projections.
- Git/rsync/copy/transport/remote-ref alignment proves transport only; remote state cannot replace local canonical state.
- Divergence, partial transfer, stale receipt, identity mismatch, missing artifact, dirty WIP, and conflict are fail-closed/quarantine or bounded-handoff conditions.
- Promotion, import, continuation, and recovery are distinct guarded operations. Only the evidenced lifecycle `continue` contract is described; portability import/promotion/recovery writers remain explicitly `PENDING`/`UNKNOWN`.
- The old `manage_task.py export/import/rebuild` surface is not claimed as current canonical capability.

## Verification

- `git diff --check`: PASS.
- Target headings: 9; fenced-code delimiter count: 0 and balanced.
- Four relative authority links were checked and all resolve to existing files.
- The old positive `manage_task.py export/import/rebuild` command block is absent.
- Dangerous semantic scan matches occur only in explicit prohibitions (transport is not completion, no silent destructive actions, and no secret migration); no positive capability claim was introduced.
- Scope is limited to this target and this reconciliation artifact; no sync, rsync, copy, remote/fetch/push, rebase, reset, delete, deploy, or commit operation was executed.

## Unhandled follow-up

- An implementation-backed archive export/import/rebuild contract is still not established by the reviewed authority set; do not implement or claim it in this reconciliation.
- Canonical path-rewrite/relocation writer semantics, promotion writer semantics, and recovery writer semantics remain `PENDING`/`UNKNOWN` until runtime/schema/CLI/test evidence is added by a separately authorized task.
- Secret scanning and policy for historical or ignored files were not expanded here; portability must continue to exclude credential-bearing material rather than infer a scanner capability.
- This artifact records this skill only; it is not evidence that the suite reconciliation is complete or that a release review passed.

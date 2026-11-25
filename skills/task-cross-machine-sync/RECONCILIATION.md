# task-cross-machine-sync reconciliation record

## Scope

- Changed only `skills/task-cross-machine-sync/SKILL.md` in the resolved task worktree.
- The user-supplied worktree basename `task-framework-compaction` did not exist; the discovered and used worktree is `task-framework-skill-compaction` under the same task directory.
- No pull, fetch, push, remote write, deploy, database, service, commit, schema, CLI, test, or Personal Suite change was performed.
- This record is the one permitted same-directory reconciliation artifact.

## Hashes

- Before: `129ce81c569307ccb7e7d9db5e78b787e9f2f72d5f784f17dbc87eb2be66d388`
- After: `d68111a17d3a304d4b7660d5931e02d183e66bcab48d2b25f3084c9cb4ff5085`
- Hash command: `sha256sum skills/task-cross-machine-sync/SKILL.md`

## Authority evidence reviewed

- `skills/task-framework/SKILL.md`: canonical sources are the contract, immutable brief, and append-only runtime events; service/reducer/receipt/readback owns mutation; `TASK.md`, `TASKS.md`, `INDEX`, README, and metadata are projections/navigation; Q/W and legacy/refusal boundaries are explicit.
- `skills/task-framework/references/canonical-runtime-contract.md`: mutation binds root, scope, identity, digests/CAS, event, receipt/evidence, guarded projection, and readback; partial writes require recovery and are not success.
- `skills/task-framework/references/lifecycle-and-state-machine.md`: projection/checklist edits are not canonical; `completion-check` is read-only; Execution Focus and Convergence requires bounded scope, handoff, and no indefinite retry.
- `skills/task-framework/references/command-and-legacy-reference.md`: exact Q/W command inventory; `update-index`, legacy writers, and registry-only apply surfaces are not implicit writers.
- `skills/task-cross-machine-sync/scripts/task_git_sync.py`: status is inspection; pull/push require `--execute`; pull invokes legacy `_run_update_index()` and push/pull use raw Git transport, so this is not canonical runtime promotion.
- `skills/task-cross-machine-sync/scripts/task_checkpoint_sync.py`: source evidence supports transport safeguards for node/remote/branch validation, `--execute`/authorization gates, cooperative writer lease, live-writer guard, fingerprints, checkpoint refs, journal phases, divergence handling, and bounded recovery. It also invokes `update-index.py`, writes derived views, and performs raw Git push/index promotion; no task-framework event/reducer/receipt/readback binding is present.
- `tests/test_task_git_sync.py` and `tests/test_task_checkpoint_sync.py`: evidence covers transport behavior and refusal/recovery cases, not canonical task-runtime promotion.
- `skills/task-framework/phase3/registry.py`: exposed task-framework operations and their event/receipt pipelines were reviewed; no cross-machine Git promotion operation was evidenced.

## Reconciled decisions

- Task root, source/target, task identity, runtime identity, branch, remote, node, lease, CAS/fingerprint, journal/recovery, and receipt/evidence/readback boundaries now point back to task-framework or are explicitly labeled transport-only.
- `auto_push`, `cooperative_writers`, `authorize_push`, and `--execute` are documented as explicit inputs/assertions, not proof of runtime lock acquisition or remote authorization.
- `update-index.py`, `TASKS`/`INDEX`, `TASK.md` checkboxes, and projection writers are explicitly non-canonical. Unsupported promotion is `PENDING`/`NOT_IMPLEMENTED` with structured refusal/handoff language.
- Q/read-only inspection, W/promotion, checkpoint/report evidence, and task completion/acceptance are separated.
- Live writer guard, busy Git operation refusal, merge/rebase/cherry-pick/revert safety, divergence, fingerprint/CAS checks, cooperative lease, journal/recovery, and bounded convergence remain transport responsibilities.

## Unprocessed follow-up

- Implement and independently evidence a canonical cross-machine promotion operation that binds source/schema/registry/CLI/tests to task-framework events, reducer projections, receipt/evidence, and readback. This is out of scope.
- Replace or retire legacy transport calls that write projections if a future implementation is authorized. This is out of scope.
- Run real remote synchronization or promotion tests against a named remote. Not performed; requires explicit external authorization.
- Reconcile the other suite skills serially in their own turns. Not performed here.

## Verification performed

- `git diff --check -- skills/task-cross-machine-sync/SKILL.md skills/task-cross-machine-sync/RECONCILIATION.md`: passed.
- `audit-genericity.py --strict` on the skill: passed (`Reusability: generic`).
- Heading scan: 9 headings, all structurally ordered.
- Fence scan: 6 fence markers (3 balanced fenced blocks).
- Link scan: 4 relative links checked, 0 missing.
- Dangerous-semantics scan: confirmed explicit non-canonical/refusal wording for `update-index`, `TASKS`, `INDEX`, checkbox/projection writers, `--execute`, authorization flags, completion, and release claims.

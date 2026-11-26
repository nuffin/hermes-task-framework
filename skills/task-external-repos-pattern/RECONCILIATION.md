# Reconciliation record: task-external-repos-pattern

Scope: reconcile only `skills/task-external-repos-pattern/SKILL.md` in the
`task-framework-skill-compaction` worktree. No runtime, schema, CLI, test,
PS, pip, remote, or external-repository operation was performed.

## Hashes

- Target before edit: `4930afaca783ecf36e253d182d47ea93810452393f4f59fa10aa73aef01f0466`
- Target after edit: `e78d3aee33867bc68e9458420fd90c356b83ff23e117a2e589bf8182b1d3cf84`
- Authority files were read-only and unchanged:
  - `skills/task-framework/SKILL.md`: `94e52aebd14baff27b16e2b52eb4943df1f088a59e71f6f4fb1770397969e8fc`
  - `skills/task-framework/references/canonical-runtime-contract.md`: `2aa03e3c23639761f446d1f5d42a9a7e3c74fed9556d9360c20de9ee41c0e927`
  - `skills/task-framework/references/lifecycle-and-state-machine.md`: `ec1e42d83dd407bce2df78663a69e276270a26d4520908df4f782e98c03e8813`
  - `skills/task-framework/references/command-and-legacy-reference.md`: `a6d03c403448173bf65d65590e906ad57c3cbe6fd24f3fee2cda2372b54a807b`

## Authority evidence applied

- External repositories are treated as explicitly authorized external targets;
  names, URLs, owners, and related projects do not grant write permission.
- Canonical task contract, immutable step brief where applicable, append-only
  event log, guarded service, reducer, receipt/evidence, CAS, recovery, and
  readback remain task-framework ownership.
- `TASK.md`, metadata, `INDEX`, directory names, Git commits, and generated
  reports are not task-state authority.
- Cleanup, migration, projection writing, and direct recursive filesystem
  mutation are not inherited capabilities. Unsupported operations are marked
  `NOT_IMPLEMENTED`, `PENDING`, or `UNKNOWN` rather than made executable.
- Git clone/checkout/branch/commit/merge and repository analysis are explicitly
  separated from task lifecycle, completion, acceptance, and final review.
- Execution Focus is bounded to the current external-repository scope; failures
  do not auto-expand scope or retry without a bounded budget.

Read-only supporting checks:

- `task-lifecycle-discipline/SKILL.md`
- `task-lifecycle-edge-cases/SKILL.md`

## Verification evidence

- `git diff --check -- skills/task-external-repos-pattern/SKILL.md`: PASS
- Markdown fence scan (`grep -c '^```'`): `2` (balanced)
- Heading scan (`grep -c '^#'`): `10`
- Four authority links resolved to existing files: PASS
- Old executable-danger scan for `task_reset`, `rm -rf`, `manage_task.py`,
  `update-index`, `git reset`, and `git clean`: no matches
- Only the target skill was modified before this artifact was added.

## Unprocessed follow-up

- `FOLLOW_UP`: If a future task proposes real external-repository cleanup,
  reclone, migration, or extension mutation, first obtain implementation-backed
  schema/registry/CLI/test evidence for the exact authorized write-set, CAS,
  journal/recovery, receipt, projection, and readback path. This reconciliation
  did not implement or validate such a runtime operation.
- `FOLLOW_UP`: This is one skill reconciliation only; no suite-wide completion
  or release review status is claimed.

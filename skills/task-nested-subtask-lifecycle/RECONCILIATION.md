# Reconciliation record: task-nested-subtask-lifecycle

## Scope

Only `skills/task-nested-subtask-lifecycle/SKILL.md` and this artifact are in
scope for this reconciliation. No child task was created, moved, deleted, or
written. No metadata, index, runtime state, schema, CLI, test, PS, remote,
deploy, commit, or push operation was performed.

## Hashes

- Before: `555c2042f4b62674f9c45c1aefcf65b0bc56e6d36b54944536d5abe5d5bf5ace`
- After: `f369de3c562b52228bed22ca9babb7c8bfa5c2938e22ed10dc46c43bd8e3c3e1`
- Hash command: `sha256sum skills/task-nested-subtask-lifecycle/SKILL.md`

## Authority evidence used

- `skills/task-framework/SKILL.md`: contract/event/reducer/receipt/projection
  ownership; guarded mutation sequence; identity/scope; completion/review;
  legacy-writer prohibitions.
- `skills/task-framework/references/canonical-runtime-contract.md`:
  `task-contract.yaml`, BRIEF, and `runtime/state/events.jsonl` authority;
  receipt/readback boundary; named outputs and reference resolution remain
  `PENDING`/`UNKNOWN` where unestablished.
- `skills/task-framework/references/lifecycle-and-state-machine.md`:
  guarded lifecycle; `accept`, `continue`, `reopen`, and `final-review`
  boundaries; TASK/TODO and Execution Focus projection rules; bounded handoff.
- `skills/task-framework/references/task-memory-and-subtasks.md`:
  MEMORY/CHANGELOG projection/context ownership and nested-task lifecycle/
  automation `SECOND-STAGE`/`PENDING`/`UNKNOWN` without a matching canonical
  contract.
- `skills/task-framework/references/command-and-legacy-reference.md`:
  exposed Q/W commands, event/receipt bindings, refusal surfaces, and legacy
  writer distinction.
- Schema/CLI/test evidence was read-only cross-checked in
  `skills/task-framework/schema/core.py`, `phase3/registry.py`,
  `scripts/manage_task.py`, `scripts/task_api.py`, and
  `tests/test_nested_subtasks.py`. This supports `parent_task_id`, guarded
  `continues_from`, the compatibility parent metadata/containment fields, and
  the no-child-of-child guard, but does not promote compatibility metadata or
  nested automation beyond the canonical reference disposition.

## Reconciliation result

The skill now keeps the parent/child design and containment/no-deeper-child
safety boundary while making the following explicit:

- canonical identity is `task_id`/`parent_task_id`; `continues_from` is not a
  parent link;
- `parent_path`, `parent_hash`, general depth, child scope, and named-output/
  reference semantics are not canonical unless an exact current contract is
  cited, so they are `PENDING`/`UNKNOWN` as applicable;
- TASK/Manifest, child TASK/MEMORY/CHANGELOG, metadata, INDEX, manifests, and
  diagnostics are projections/context, never runtime fact or acceptance;
- completion requires the contract-bound event, receipt/evidence, and digest /
  readback boundary; artifact paths do not grant external write permission;
- child follow-ups do not enlarge parent scope, and blocked work is handed off
  with bounded evidence rather than treated as completion;
- hand-move, direct metadata/index edit, legacy migration, and destructive
  reset are refusal/diagnostic boundaries, not repairs.

## Verification and follow-up

- `git diff --check -- skills/task-nested-subtask-lifecycle/SKILL.md`: passed.
- Heading, fenced-block, link, and prohibited-legacy-semantics scans were run
  against the target; links resolve to the four named task-framework
  references.
- The worktree already contained unrelated changes in other skills; they were
  left untouched and are not claimed as part of this reconciliation.

Unresolved follow-up remains outside this one-skill change: a canonical guarded
nested-child creation command/registry contract; canonical depth, parent path /
hash, and child-scope fields; named-output/reference resolution with a cycle
checker; and migration/repair writers. These remain `PENDING`/`UNKNOWN` or
`NOT_IMPLEMENTED` until separately evidenced. This record is not a suite-wide
completion or release review result.

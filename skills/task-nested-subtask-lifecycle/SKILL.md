---
name: task-nested-subtask-lifecycle
description: "Use when a related TODO needs a bounded child-task decision."
version: 1.3.0
author: Hermes Agent
license: MIT
category: hermes
metadata:
  hermes:
    scenes: [hermes, common]
    tags: [task-framework, nested-task, subtask, lifecycle, containment]
    relations:
    - type: depends_on
      target: compact-directory-memory
      properties: {reason: owns runtime/ file formats for nested subtask runtime directories, strength: strong}
---

# Nested Subtask Lifecycle

Use this optional skill to route a strongly related TODO to a bounded child
objective without treating the child as an automatic extension of the parent.
The task-framework contract, accepted events, reducer state, receipts, and
readback are authoritative; `TASK.md`, metadata, `INDEX`, `MEMORY.md`,
`CHANGELOG.md`, manifests, and named-output views are projections or context.

## Authority and identity

Resolve the configured task root from the actual configuration/registry
authorization authority (normally `HERMES_TASKS_ROOT` when explicitly set). Reject an
ambiguous root, path escape, symlink escape, missing required identity, or unauthorized
target. Bind provider/model provenance, author/reviewer, and available process/session
identity whenever the contract requires them. Dispatch/invocation IDs are optional
opaque metadata and never act as a gate; never fill a missing value with a plausible default.

The v1 `task-contract` schema establishes `task_id` and permits `parent_task_id`. The canonical `child-create` request additionally binds `parent_root_relpath`, `parent_link_id`, `parent_epoch`, `parent_revision`, and derived `depth` in the child contract; its exact request, confirmation marker, event, receipt, and CLI/API contract are owned by the task-framework schema and registry. `continues_from` is not a parent link. The typed-target registry exposes `task-subtasks` only for this guarded operation; use only the exact scope declared by the current operation. Named-output/reference semantics remain separate. Unsupported fields or semantics still remain `PENDING`/`UNKNOWN` unless the current schema/registry/CLI/test contract is cited.

The compatibility `manage_task.py create --parent` path and nested-subtask
tests evidence `parent_hash`, `parent_path`, `is_subtask`, `depth: 1`, exact
`parent/subtasks/` containment, and rejection of a child creating further
children. That evidence does not authorize canonical writes. Compatibility
requests retain the no-deeper-child guard; canonical requests use the same
`child-create` operation and require the exact current confirmation marker for
computed depth greater than one.

## Execution mode and child admission

Select exactly one mode before child creation:

- `DIRECT`: L0 completes the bounded objective; no child task or child conversation.
- `FLAT`: one terminal L1 task may execute; it cannot create L2.
- `HIERARCHICAL`: L1 may propose a direct L2 child, but L0 confirms the complete
  proposal before `child-create`; L2 is terminal and cannot create L3/deeper.

The child brief must carry independent `execution_mode`, `brief_role`,
`work_type`, and `assigned_level` fields. Invalid fields, unlisted combinations,
or work-type/role conflicts return `INVALID_BRIEF` before child, receipt, event,
or projection writes. A valid child waiting for confirmation, dependency,
authority, budget, or environment returns `BLOCKED` with a reason code.

## Route before creation

1. Read the parent contract and replayed event state. Treat the parent
   `TASK.md` Manifest/TODO as navigation and intake context only.
2. Write a bounded Problem Kernel: `objective`, `in-scope`, `non-goals`,
   `unchanged behavior`, `deliverable`, and `acceptance/stop condition`.
3. Decide whether the issue is continuous work, an explicitly authorized
   nested child, or a separate top-level task. A child issue or follow-up does
   not automatically enlarge the parent scope.
4. Check the current command registry and CLI for the exposed guarded `child-create` operation. Use that single operation for first-level and explicitly authorized deeper children; never use the legacy manager create path as a canonical writer.
5. For computed depth greater than one, require the exact current confirmation/authorization marker. If the operation or marker is unavailable, return a structured `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED` finding. Do not create a directory, edit metadata, or claim that routing completed.

If a future/current contract explicitly exposes child creation, it must still
use the guarded sequence: authorized root and target, complete identity,
contract/source digest and CAS, typed event through the service, receipt and
evidence, reducer projections, and byte/digest/replay readback. A successful
parser or a new directory is not completion.

## Parent/child containment and safety

Where a compatibility reader exposes a child, its real path must be directly
contained by the exact parent `subtasks/` directory and within the configured
root; symlinks and outside paths are rejected. Root listings may show the
parent while omitting the child as an independent root, but that is a
projection/navigation rule, not proof of lifecycle state. Validate the child
contract's `parent_task_id` against the parent's canonical `task_id`; do not
use a directory basename or `parent_hash` as runtime identity.

The compatibility guard rejects a child that attempts to create a further
child. Preserve that safety boundary for compatibility trees. Canonical `child-create` may represent task-DAG nesting when the current contract
explicitly authorizes it, but task-child depth never creates a deeper conversation
level. All execution delegation remains L0→L1→optional L2; L2 cannot create L3.

## Context, outputs, and acceptance

The parent Manifest and child `TASK.md`, `MEMORY.md`, and `CHANGELOG.md` are
context/projections. They can record navigation, a handoff, or a named link,
but cannot establish a child fact, acceptance, completion, dependency, or
parent status. A checkbox, manifest row, index row, diagnostic, or named-output
entry alone is never acceptance.

Named-output and artifact-reference resolution is `PENDING`/`UNKNOWN` in the
bounded contract. Never treat a named output path as arbitrary external write
permission. Any supported artifact dependency must have an explicitly
authorized typed target and scope, canonicalized root containment, source and
artifact digests, readback digest, and the required event/receipt/evidence
binding. If any boundary, resolver, digest, or readback is absent, fail closed.

For a child to be considered complete, use the exposed contract-bound
operation and read back its result. `completion-check` is read-only
eligibility, not success. `accept` records the guarded `ACCEPTED` event and
completion receipt when its preconditions pass. Artifact acceptance additionally
requires the `final-review` boundary: final artifact path, artifact digest,
readback digest, scope, review receipt, and reviewer identity. Do not infer
which operation applies from a manifest; cite the child contract and receipt.

## Execution Focus and convergence

Keep one child objective, one explicit acceptance boundary, and one evidence
artifact. Child artifacts or diagnostics are not parent completion. A failure,
blocked child, or unavailable nested writer requires a bounded handoff with
`scope`, `completed`, `remaining blockers`, `evidence`, and `next command`; it
does not authorize retry loops, parent-scope expansion, metadata repair, or
silent success. Reconcile the parent only through its own guarded event and
receipt path after the child result is independently evidenced.

## Verification checklist

- Parent and child resolve to canonical contracts and replayed events; identity
  uses `task_id`/`parent_task_id`, not projection paths or hashes.
- `continues_from` is tied only to the cited guarded continuation/rework
  binding; any depth request is checked against the canonical `child-create`
  contract and its current confirmation marker.
- Every mutation has a typed event, receipt/evidence, CAS/digest binding, and
  byte/digest/replay readback; a checkbox or manifest is never substituted.
- Artifact dependencies pass authorized-root containment, typed scope,
  digest, readback, and authorization checks; no named path grants permission.
- No child-of-child compatibility creation, hand-move, direct metadata/index
  edit, legacy migration, or destructive reset is used as a repair. Canonical
  deeper children, when explicitly authorized, reuse `child-create`.
- The final report separates completed child evidence from parent completion and
  records any blocked or unimplemented follow-up.

Load the task-framework references for the applicable authority details:
[canonical-runtime-contract.md](../task-framework/references/canonical-runtime-contract.md),
[lifecycle-and-state-machine.md](../task-framework/references/lifecycle-and-state-machine.md),
[task-memory-and-subtasks.md](../task-framework/references/task-memory-and-subtasks.md),
and [command-and-legacy-reference.md](../task-framework/references/command-and-legacy-reference.md).

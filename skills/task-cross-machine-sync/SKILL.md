---
author: Hermes Agent
category: software-development
description: Synchronize a task-framework task root across machines with guarded transport, writer coordination, and explicit promotion boundaries.
license: MIT
metadata:
  hermes:
    reusability: generic
    scenes: [hermes, coding, devops]
    tags: [task-framework, git, cross-machine, synchronization, portability, promotion]
    relations:
    - type: depends_on
      target: task-framework
      properties: {reason: canonical task state, identity, scope, evidence, and readback remain task-framework-owned, strength: strong}
    - type: depends_on
      target: task-lifecycle-portability
      properties: {reason: export/import remains the one-task fallback, strength: strong}
    - type: complemented_by
      target: task-artifact-integrity
      properties: {reason: validates context and evidence after transport, strength: strong}
name: task-cross-machine-sync
platforms: [linux, macos]
version: 2.2.0
---

# Task Cross-Machine Sync

Use this skill for cross-machine inspection, checkpoint transport, and
promotion safety around a Git-backed task root. It owns transport concerns:
node identity, remote and branch checks, cooperative-writer coordination,
content fingerprints, checkpoint refs, divergence handling, and recovery
journals. It does not redefine task-framework state or perform real remote
operations as part of this documentation reconciliation.

## Authority boundary: task-framework is canonical

Load the task-framework entry point and the routed references before treating a
sync or promotion as a task operation:

- [task-framework entry point](../task-framework/SKILL.md) owns the task root,
  task/source/target scope, canonical identity, operation modes, and refusal
  boundary.
- [canonical runtime contract](../task-framework/references/canonical-runtime-contract.md)
  owns `task-contract.yaml`, immutable step briefs,
  `runtime/state/events.jsonl`, guarded service appends, reducer replay,
  receipts/evidence, recovery markers, and readback.
- [lifecycle and state machine](../task-framework/references/lifecycle-and-state-machine.md)
  owns lifecycle events, completion/review semantics, projection rules, and
  Execution Focus and Convergence.
- [command and legacy reference](../task-framework/references/command-and-legacy-reference.md)
  owns exact Q/W command spelling and legacy/refusal status.

The following are transport inputs, not authority grants:

- `tasks_root`, `$HERMES_TASKS_ROOT`, a configured path, or a Git top-level
  must be resolved and authorized through task-framework. A config path cannot
  select an arbitrary task root or authorize a path-escaping target.
- The source task, destination/target task, task ID, step ID, epoch, and
  attempt are the task-framework identity and scope. A directory name, Git
  branch, node name, or content hash cannot substitute for them.
- `provider`, `model`, `resolver`, author/reviewer, process, and session
  provenance remain the identity required by the applicable task-framework
  contract. An optional dispatch/invocation ID is opaque metadata only. The sync `node_id` identifies a transport peer; it
  is provenance for this transport and is not a runtime actor identity.
- `remote`, `remote_url`, and `branch` describe a Git transport destination.
  They do not authorize a task-state mutation or remote write. Remote/branch
  divergence is a transport finding that must be reconciled without inventing
  a task event.
- A writer lease, CAS/fingerprint, checkpoint ref, journal, recovery worktree,
  receipt-like transport record, or post-flight report protects or describes
  transport. None is a task-framework receipt, canonical event, reducer result,
  acceptance record, or proof of completion.

Canonical W work follows the task-framework sequence: resolve authorized root
and scope; bind complete identity; validate contract bytes, source digest,
expected state, schema, target policy, and CAS; append a typed event through
the guarded service; persist receipt/evidence; derive guarded projections;
and read back bytes, digests, and replay coherence. A sync transport may
refuse before or after this sequence, but it must not replace any step with a
Git/index operation.

## Canonical state and projection prohibition

`task-contract.yaml`, the immutable step brief, and the append-only runtime
event log are the canonical sources named by task-framework. `runtime/state.yaml`,
`TASK.md`, `TASKS.md`, `INDEX`, README-like views, changelogs, and inbox views
are projections or navigation surfaces unless an exact cited runtime contract
says otherwise.

Therefore:

- `update-index.py`, direct `TASKS`/`INDEX` writes, direct `TASK.md` checkbox
  edits, and a projection writer are not canonical runtime mutation.
- A sync implementation must not turn a successful Git merge, checkpoint,
  report, or checkbox edit into a task event, acceptance, completion, or
  coherent state claim.
- If transport leaves a projection needing refresh, the only acceptable path
  is an evidenced, guarded service/event/reducer/readback path exposed by the
  task-framework source, schema, CLI, and tests. Otherwise return a structured
  refusal and mark the promotion path `PENDING` or `NOT_IMPLEMENTED`.
- The current legacy transport sources are not evidence of such an integration:
  `scripts/task_git_sync.py` calls the legacy `_run_update_index()` during
  `pull`, and `scripts/task_checkpoint_sync.py` invokes `update-index.py` and
  writes derived `README.md`/`TASKS.md` content while promoting Git state.
  Those paths may provide transport safety evidence, but they must not be
  documented as canonical task-runtime mutation.

No source/schema/registry/CLI/test evidence currently binds cross-machine
Git promotion to a task-framework event, reducer projection, canonical receipt,
and readback contract. The canonical task-runtime promotion path is therefore
`NOT_IMPLEMENTED`/`PENDING` here. Do not fill that gap with a new implementation
claim in this skill.

## Read-only Q-mode versus W/promotion

Q-mode is inspection, not mutation. Use task-framework's exact Q surfaces and
transport status inspection to resolve the root, identity, contract/event
state, Git branch/remotes, divergence, fingerprints, and recovery markers.
Canonical Q commands do not write ordinary state, projections, events,
receipts, cache, or temporary files. A checkpoint/report produced by inspection
is evidence about an observation; it is not task completion.

The transport status command is read-only:

```bash
python3 scripts/task_git_sync.py status --tasks-root <authorized-root>
```

The following are mutation-capable transport entry points, not Q-mode commands:

```bash
python3 scripts/task_git_sync.py pull --tasks-root <authorized-root> --remote <remote> --branch <branch> --execute
python3 scripts/task_git_sync.py push --tasks-root <authorized-root> --remote <remote> --branch <branch> --execute
python3 scripts/task_git_sync.py sync --config /absolute/path/task-sync.json --execute
```

These commands are documented for contract review only. This reconciliation
performs no pull, fetch, push, merge, rebase, cherry-pick, revert, promotion,
or remote read/write.

`--execute` is an explicit mutation input and a safety gate; it is not proof
that the user authorized the named remote/branch, the target task, or the
underlying task-runtime write. Likewise, `auto_push`, `cooperative_writers`,
and `authorize_push` are explicit user/system authorization inputs or owner
assertions. They do not prove that a runtime writer lock was acquired, that
all writers cooperate, or that a remote publication is authorized. A missing
or ambiguous authorization is a structured refusal, not a default.

## Transport configuration and identity

A checkpoint configuration may contain the following transport fields:

```json
{
  "tasks_root": "/absolute/path/to/tasks",
  "remote": "origin",
  "remote_url": "ssh://host/owner/tasks.git",
  "branch": "main",
  "node_id": "node-one",
  "auto_push": true,
  "cooperative_writers": true,
  "max_blob_bytes": 10485760,
  "command_timeout_seconds": 30,
  "network_retries": 2
}
```

The exact parser and runtime source remain authoritative. The fields mean:

- `tasks_root` must be the task-framework-authorized root and, where the
  transport implementation requires it, the exact Git repository top-level;
- `remote`, literal `remote_url`, and `branch` must match the explicitly named
  transport target; no SCP spelling or implicit branch repair is allowed;
- `node_id` is validated transport provenance, not a substitute for
  task-framework identity;
- `auto_push` and `cooperative_writers` declare explicit opt-in intent. They
  do not grant a lock or remote permission;
- limits bound transport work and do not widen task scope or retry authority.

Remote push remains a separate external effect. It requires explicit user
authorization for the exact remote and branch, must not force-update history,
and must be verified by reading back the exact remote head when an authorized
real operation is performed. This skill does not perform that operation.

## Guarded transport responsibilities

When an authorized implementation is run, retain these transport safeguards;
do not reinterpret them as task-framework state:

1. Resolve and re-read the task-framework root and target. Reject ambiguous
   roots, path escapes, missing targets, and a branch/remote that differs from
   the authorization.
2. Acquire the shared cooperative writer lease and run the live-writer guard.
   The guard covers cooperating canonical writers and known live Python/Hermes
   processes as implemented; it does not make arbitrary editors, plugins,
   shells, old deployments, or filesystem writers safe. Never kill a process
   to clear the guard.
3. Refuse interrupted merge, rebase, cherry-pick, revert, and busy Git index
   operations. Do not use `reset --hard`, `clean`, force-push, or unsigned
   fallback to make a transaction green.
4. Capture a content fingerprint and base commit before checkpointing. The
   fingerprint must cover the eligible tracked/untracked content and Git index
   state required by the implementation. Recheck it before push and promotion;
   a changed fingerprint is a concurrent-edit refusal.
5. Keep checkpoint refs and an append-only transaction journal for before,
   staged/working, integrated, conflict, push-failed, promotion-failed, and
   recovery-required states. Preserve recovery data; do not delete a journal or
   backup ref to make a later run appear successful.
6. Reconcile only the permitted derived-file conflicts mechanically. Task
   contract, runtime, evidence, or other task-content conflicts require an
   isolated recovery worktree and human/task-framework reconciliation. Main
   must not be left in a rebase conflict.
7. Check remote divergence before publication and read back the exact remote
   head after an authorized push. A remote-advanced, push-failed, or
   promotion-failed result is blocked/handoff evidence, not completion.
8. Preserve local changes and the original index on failure. A partial
   transport write remains partial; report the journal, refs, fingerprints,
   and readback available, and do not silently retry or claim a coherent task
   projection.

Cooperative writer coordination reduces races but cannot make Git/filesystem
promotion atomic against arbitrary writers. Do not enable unattended
promotion when the cooperation assumption cannot be enforced.

## Promotion disposition

Use this bounded decision sequence:

1. In Q-mode, resolve the task-framework contract/event state and transport
   source/target/remote evidence. Classify the requested operation and exact
   scope before touching any writer.
2. If the requested change is a canonical task-runtime mutation, use only an
   exposed task-framework W operation with its identity, CAS, event, receipt,
   projection, and readback contract. Cross-machine promotion does not create a
   new operation by convention.
3. If no source/schema/registry/CLI/test evidence binds that operation, return
   a structured refusal marked `PENDING` or `NOT_IMPLEMENTED`, preserve
   transport journal/recovery evidence, and hand off the missing integration.
4. If the request is only a Git checkpoint/report, label it precisely as
   checkpoint/report evidence. It does not update task state, satisfy
   `completion-check`, create `final-review`, or prove acceptance.
5. For an authorized external write, separately record the exact user/system
   authorization, remote/branch, node, base/integrated commits, fingerprint,
   writer lease result, journal phase, remote-head readback, and any
   task-framework receipt/readback. Do not merge these evidence types.

The existing checkpoint tests establish transport behaviors such as refusal
without authorization, fingerprint/concurrent-edit protection, writer-lock
contention, remote divergence, and promotion recovery. They do not establish a
canonical runtime event/reducer/receipt integration. Keep that distinction in
any report.

## Execution Focus and Convergence

Keep one sync/promotion request to one bounded objective, explicit in-scope
root/source/target and remote/branch, named non-goals, one transport evidence
record, and one acceptance/stop condition. Later discoveries do not expand the
scope automatically. Follow-up work for canonical integration, schema/CLI
changes, legacy writer removal, or real remote testing must be a separate
handoff.

Classify findings as `IN_SCOPE_BLOCKER`, `IN_SCOPE_SHOULD_FIX`, `FOLLOW_UP`,
`OUT_OF_SCOPE`, or `UNKNOWN`. A conflict is handled only for the current
scope. On failure, return `blocked` or a structured handoff containing scope,
completed checks, remaining blocker, evidence/journal path, and next command.
Retry only within the implementation's bounded retry budget for the same
transaction; do not loop indefinitely or broaden the promotion target.

## Fallback and reporting

For a one-task transfer, offline move, or non-Git task root, use
`task-lifecycle-portability` export/import. Preserve the task-framework task
identity and provenance, and verify the destination with the canonical
contract/event/readback rules before calling it a mirror.

Every report must separate:

- task-framework authority and canonical state evidence;
- transport source/target, node, branch, remote, writer lease, fingerprints,
  checkpoint refs, journal/recovery, and remote-head evidence;
- Q/read-only observations versus W/promotion effects;
- checkpoint/report evidence versus task completion/acceptance;
- explicit authorization and any external effect; and
- blocked work, follow-up, unknowns, and unverified claims.

A successful Git command, checkpoint, report, or local projection is never by
itself a successful task-framework operation, completed task, accepted artifact,
or release. Never claim suite completion or release PASS from this skill.

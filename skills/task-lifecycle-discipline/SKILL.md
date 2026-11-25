---
author: Hermes Agent
category: software-development
description: "Manage task lifecycle safely: find-before-create, guarded rename/delete policy, task-root boundaries, and projection-safe lifecycle handling."
license: MIT
metadata:
  hermes:
    scenes: [hermes, coding]
    tags: [task-framework, lifecycle, task-management, preflight, rename, deletion, projections]
    relations:
    - type: depends_on
      target: task-framework
      properties: {reason: task-framework owns the canonical contract, guarded lifecycle operations, storage, and command authority, strength: strong}
    - type: complemented_by
      target: task-timestamp-convention
      properties: {reason: naming policy is maintained separately, strength: strong}
name: task-lifecycle-discipline
platforms: [linux, macos]
version: 2.1.0
---

# Task Lifecycle Discipline

Owns lifecycle safety policy around `task-framework`; it does not replace the
canonical contract, guarded service, reducer, registry, schema, CLI, or tests.
Load [task-framework](../task-framework/SKILL.md) first. Its runtime contract and
references are authoritative when this skill's policy meets a lifecycle command
or a state/projection question.

## Canonical boundary and authority

The canonical fact sources are the task contract, immutable step brief where
applicable, and append-only runtime event log. The guarded service accepts typed
mutations; the reducer derives projections. `TASK.md`, `README.md`, metadata,
`INDEX`/`TASKS.md`, `CHANGELOG.md`, and `MEMORY.md` are projections, navigation,
or context surfaces, not runtime fact sources. Do not use a checkbox, copied
metadata, an index entry, or a changelog line to justify a state transition.

Read the detailed rules when needed:

- [canonical runtime contract](../task-framework/references/canonical-runtime-contract.md)
  for ownership, CAS, receipt, recovery, projection, and readback boundaries;
- [lifecycle and state machine](../task-framework/references/lifecycle-and-state-machine.md)
  for lifecycle events, TASK/TODO projection rules, completion, continuation,
  and [Execution Focus and Convergence](../task-framework/references/lifecycle-and-state-machine.md#execution-focus-and-convergence);
- [command and legacy reference](../task-framework/references/command-and-legacy-reference.md)
  for exact command names, Q/W classification, and refusal surfaces.

## Find before create

Before creating a task:

1. Search the configured canonical task root through the task API search surface
   (for example, `task_api.py search <terms>` only when that exact CLI surface is
   available in the current contract).
2. Reuse a matching active task when its authorized scope already covers the
   request; do not create a duplicate from a similar directory name.
3. Create only when no existing task matches and the requested work needs a
   durable task boundary.
4. Use a specific kebab-case name containing the system/domain and deliverable.

Generic file-writing does not automatically require a task. Create one for
explicit task requests, durable multi-step work, cross-session coordination, or
a task-framework pipeline. Creation policy is not an implementation claim about
post-create files or index side effects: use the canonical `bootstrap`/creation
surface and its receipt when exposed; otherwise classify the path as `PENDING`,
`UNKNOWN`, or `NOT_IMPLEMENTED` rather than copying a template or declaring
completion.

## Task-root boundary

Resolve the configured task root and exact task identity before any lifecycle
operation. A project repository, device, service, cache root, temporary worktree,
or other target outside the task directory may be read or modified only when the
user explicitly names it or the task contract authorizes the target and allowed
operations. Never infer external scope from a related task, a topic match, or a
project name. Reject ambiguous roots, path escapes, missing identity, and an
unresolved target; do not substitute a plausible default.

Never hand-generate hashes, metadata, projections, or runtime events. The
canonical root configuration is authoritative; compatibility environment names
must not silently become a second authority.

## Status, reset, cleanup, and reindex boundary

Canonical Phase 3 `status` is a guarded W transition with its typed
`DISPATCHED` event, receipt/evidence, CAS and readback requirements. It is not a
legacy writer and must not be rejected merely because a wrapper has a similar
name.

The old `scripts/manage_task.py` status/reset paths, when encountered, are
legacy wrapper surfaces only: they may refuse, delegate to the canonical
operation, or report compatibility status. They must not directly clear
`output/`, reset checkboxes, rewrite `TASK.md` or another projection, rewrite
metadata, or implicitly reindex. The registry-only `reset` surface is
`NOT_IMPLEMENTED` and must return a structured non-success; it is not permission
to mutate anything. Legacy `update-index` and legacy reindex writers are likewise
refusal, compatibility, or delegation surfaces, never implicit writers.

Do not provide or execute an unguarded recursive deletion command, direct output
cleanup, checkbox writer, old writer command, or implicit reindex workaround.

Any future or separately exposed reset/cleanup operation must declare an explicit,
typed write-set and authorized target, validate identity, contract/digest, CAS,
and scope, then use the guarded mutation pipeline: typed event/service mutation,
mutation journal and recovery marker when required, receipt/evidence, guarded
projection, and byte/digest/replay readback. If that path is not evidenced by the
current schema, registry, CLI, and tests, its disposition is `NOT_IMPLEMENTED`
(or `PENDING`/`UNKNOWN` where evidence is incomplete).

## Rename safety

Rename is a lifecycle policy operation, not raw `mv`, copy/remove, migration, or
recreation:

1. Resolve the exact task through the canonical API/contract surface and confirm
   the authorized task root.
2. Validate the requested lowercase kebab-case name and preserve the task identity
   and hash suffix where the contract requires it.
3. Preflight the full relative-path/type/size/digest manifest and all references;
   identify collisions, related-task links, named outputs, and downstream users.
4. Use only an evidenced guarded rename operation with an explicit typed write-set,
   CAS/journal/recovery, receipt, guarded projections, and readback. If no such
   operation is exposed, return `NOT_IMPLEMENTED`; do not fall back to raw
   filesystem commands or a permanent ad-hoc migration script.
5. Reconcile human-facing projections only after the canonical mutation is
   accepted. Updating `TASK.md`, metadata, links, or indexes alone never performs
   or proves a rename.

The manifest and reference checks are safety policy; they do not establish that a
runtime rename implementation exists.

## Delete safety

Deletion requires an exact resolved task path, explicit user authorization, and a
preflight of task context, related-task closure, required inputs/outputs, and
downstream references. Archive only when explicitly requested or required by an
evidenced rollback contract. A delete, archive, or cleanup is allowed only
through an exposed guarded operation with an explicit typed write-set, CAS,
journal/recovery handling, receipt/evidence, guarded projection, and readback.
If no such operation is evidenced, return `NOT_IMPLEMENTED` and leave the task
unchanged.

Never delete by glob, topic fragment, process output, inferred path, or raw
recursive filesystem command. Never treat a new directory, regenerated index,
or edited checklist as proof that deletion or archival succeeded.

## Adapter and projection discipline

External systems may use the canonical task API for resolution, search, metadata,
and extension fields, but they must not parse directory names as state, edit
`.hermes-task.json` as a shortcut, or hardcode an index-writer path. Index and
human-facing files may be refreshed only by the canonical guarded projection
path, not by this skill's lifecycle policy.

## Execution Focus and Convergence

For a complex lifecycle remediation, keep one bounded objective, explicit
non-goals, allowed paths, acceptance boundary, and evidence artifact. Load the
[task-framework lifecycle reference](../task-framework/references/lifecycle-and-state-machine.md#execution-focus-and-convergence)
for the canonical route and classify every unsupported step as `PENDING`,
`UNKNOWN`, or `NOT_IMPLEMENTED`. Do not add a new pipeline, schema, registry
operation, or writer in this skill; make unresolved design or implementation a
separate follow-up.

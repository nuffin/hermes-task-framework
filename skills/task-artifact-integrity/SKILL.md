---
author: Hermes Agent
category: software-development
description: Validate task context closure, canonical artifacts, evidence bindings, and safe relocation or deletion preconditions without becoming a task-framework writer or completion authority.
license: MIT
metadata:
  hermes:
    reusability: generic
    scenes: [hermes, coding, research]
    tags: [task-framework, artifact-integrity, evidence, receipt, readback, relocation, audit]
    relations:
    - type: depends_on
      target: task-framework
      properties: {reason: task-framework owns canonical task events, receipts, projections, and lifecycle boundaries, strength: strong}
    - type: complemented_by
      target: task-lifecycle-discipline
      properties: {reason: lifecycle safety defines guarded rename, delete, and continuation ownership, strength: strong}
name: task-artifact-integrity
platforms: [linux, macos]
version: 2.2.0
---

# Task Artifact Integrity

Use when validating task context closure, artifact/evidence/reference integrity, or
preflighting safe relocation, deletion, or continuation. This skill is a
read-only diagnostic and safety gate. It does not own task state, lifecycle
transitions, acceptance, release, projection repair, migration, or deletion.

## Authority boundary

Load the [task-framework entry point](../task-framework/SKILL.md) first. Its
canonical-runtime-contract and lifecycle references remain authoritative.

| Layer | Authority / treatment |
|---|---|
| Canonical sources | `task-contract.yaml` (task intent and acceptance), `runtime/steps/STEP-ID/BRIEF.yaml` (immutable step brief), and `runtime/state/events.jsonl` (accepted append-only facts). Validate these first. |
| Bound evidence | Receipts and evidence are durable, schema-bound proof attached to canonical events; verify their source digest, identity, and readback, but do not promote them into an independent state source. |
| Projections/navigation | `runtime/state.yaml`, `TASK.md`, `INDEX`/`TASKS.md`, `metadata`, README-like views, changelogs, inbox views, and step `TODO.md`/`LOG.md`/`MEMORY.md`. They may be checked for drift and closure, but projection self-consistency is not canonical truth. |

A projection that disagrees with the contract or event replay is stale or
invalid. Never use a coherent `TASK.md`, `INDEX`, checkbox, metadata file, or
README to infer completion, acceptance, readiness, or a lifecycle fact.

## Context closure and readiness

Resolve the task through the canonical task-framework read surface (normally
`describe`), then inspect without mutation:

1. authorized task root, contract identity, current epoch/state, and the
   replayable event stream;
2. every step named by the contract, its immutable `BRIEF.yaml`, and the
   relevant step context files;
3. input/output/script inventories, named outputs, dependencies, related or
   superseded tasks, and cross-task references;
4. projection drift, missing/empty/stale files, unresolved references, and
   legacy artifacts; and
5. symlinks and path components before treating any artifact as portable.

Context closure, readiness, and relocation safety are valid evidence about the
quality of a handoff or precondition. They are not task completion, acceptance,
release approval, or permission to create a completion event. Missing facts are
reported as `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED`, never filled with a
plausible default.

## Artifact, receipt, and evidence checks

For every artifact or evidence reference, record the relative path and check all
of the following before reporting a positive finding:

- resolve it against the authorized task root and require the resolved path to
  remain inside that root; reject ambiguous roots and path traversal;
- use no-follow inspection (`lstat` semantics) and reject a symlink or symlinked
  ancestor; reject an absolute path unless the applicable canonical contract
  explicitly permits a root-contained absolute path; do not follow a
  task-escaping link;
- read the actual bytes, calculate the declared SHA-256 digest, and compare it
  with the readback digest; a digest or readback mismatch is a blocker;
- validate receipt schema, `source_digest`, task identity, epoch, and event
  binding; receipt identity must agree with the event it describes; and
- when evidence is present, validate its `task_id`, `step_id`, `epoch`,
  `attempt_id`, path, digest/readback digest, and complete operation identity
  (provider, model, resolver, process/session/dispatch identity and any required
  author/reviewer identity) against the current canonical operation.

Only make the task/step/epoch/attempt/identity claim when the corresponding
evidence exists and is bound. If required evidence is absent, unreadable, or
not bound, report `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED` as appropriate and
return non-success; never manufacture a successful result. An integrity PASS
means only that the checked integrity conditions passed.

For lifecycle-specific evidence, use the [canonical runtime contract](../task-framework/references/canonical-runtime-contract.md)
and [lifecycle and state machine](../task-framework/references/lifecycle-and-state-machine.md).
In particular, completion eligibility is read-only, `final-review` requires
artifact path/digest/readback/scope/review-receipt/reviewer binding, and the
guarded service—not this skill—owns event append, receipt persistence,
projection derivation, and canonical readback.

## Safe relocation, deletion, and continuation preflight

Preflight may diagnose, block, or report only. It must not copy, rename,
rewrite, regenerate, append, delete, reset, or otherwise change task facts or
projections. In particular, do not:

- edit `TASK.md`, `INDEX`, metadata, README, TODO, LOG, or MEMORY to make the
  inspection pass;
- migrate facts, rewrite references, append changelog/index entries, delete
  source/input artifacts, reset a task, or create a completion/continuation
  event; or
- treat a manifest comparison or projection regeneration as proof of canonical
  equality.

A safe preflight checks the exact source and destination roots, authorization,
containment, destination non-overwrite, file type/size/relative-path/SHA-256
manifest, references, required context, receipt/evidence bindings, and
symlink/no-follow policy. A failed or incomplete preflight leaves the source
unchanged and is not permission to retry destructively.

If an actual relocation, deletion, continuation, or recovery is authorized,
route it to the task-framework guarded service and its evidenced operation.
That writer must own the typed event, CAS, mutation journal/recovery marker
when required, receipt/evidence, guarded projections, and byte/digest/replay
readback. If no exact guarded operation is exposed by the current
schema/registry/CLI/tests, classify the action `NOT_IMPLEMENTED`; do not fall
back to raw filesystem commands, direct projection writers, `reset`, or
recursive deletion. `continue` is a guarded creation of an independent
canonical task; this skill only checks its source bindings and destination
preconditions.

## Execution Focus

Keep one bounded objective, one acceptance boundary, one evidence artifact, and
explicit allowed paths. Record `objective`, `in-scope`, `non-goals`, `unchanged
behavior`, `deliverable`, and `acceptance/stop condition` before inspection.
Classify every finding exactly as one of the lifecycle dispositions:

- `IN_SCOPE_BLOCKER` / blocker: stop the proposed operation;
- `IN_SCOPE_SHOULD_FIX` / should-fix: repair within the declared boundary
  before handoff when it does not require a new writer or scope;
- `FOLLOW_UP` / follow-up: record for a separately authorized bounded task;
- `OUT_OF_SCOPE`: outside the current remediation boundary; it does not trigger
  current remediation; or
- `UNKNOWN`: evidence is insufficient or the contract is unresolved.

`PENDING` and `NOT_IMPLEMENTED` are non-success dispositions, not invitations
to invent behavior. Honor bounded iteration, time, and review budgets; do not
rerun indefinitely, widen scope, redesign task-framework, or convert a
follow-up into an in-scope fix. Stop when no in-scope blocker remains or when
the evidence boundary is unknown, and report the next bounded command or
handoff.

## Read-only diagnostic tooling

These helpers are supplemental diagnostics and do not override canonical
runtime/schema/registry/CLI/test authority:

```bash
python3 scripts/task_integrity.py audit <hash-or-dir>
python3 scripts/task_integrity.py symlinks <hash-or-dir>
python3 scripts/task_integrity.py post-flight <hash-or-dir>
python3 scripts/task_integrity.py closure <hash-or-dir>
python3 scripts/task_integrity.py manifest <hash-or-dir>
python3 scripts/task_integrity.py compare <source-dir> <destination-dir>
```

Treat `manifest` and `compare` as read-only comparisons for this skill; do not
use an output option to rewrite a task projection or canonical source. A helper
failure is a diagnostic finding, not evidence that a legacy writer may be used.
For relocation-specific context, the [task-root relocation checklist](references/task-root-relocation.md)
is subordinate to the authority boundary above.

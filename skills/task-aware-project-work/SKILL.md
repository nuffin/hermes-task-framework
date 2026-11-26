---
author: Hermes Agent
category: software-development
description: Load canonical task and project context before bounded project work without becoming a task-lifecycle authority.
license: MIT
metadata:
  hermes:
    scenes: [hermes, coding]
    tags: [task-framework, task-context, project-root, worktree, scope, continuation]
    relations:
    - type: depends_on
      target: task-context-storage
      properties: {reason: supplies context ownership and retention boundaries, strength: strong}
    - type: depends_on
      target: compact-directory-memory
      properties: {reason: supplies hierarchical context read conventions, strength: strong}
name: task-aware-project-work
platforms: [linux, macos]
version: 2.1.0
---

# Task-Aware Project Work

Use before continuing project work that is associated with a task, or before
creating or changing a project artifact whose ownership and scope must be
resolved. This skill performs bounded association and context loading. It does
not own task lifecycle, acceptance, release, mutation authorization, or
projection repair.

## Authority boundary

The task-framework contract and runtime are authoritative. Read the
[task-framework entry point](../task-framework/SKILL.md) and the applicable
references when the question reaches lifecycle or state semantics:

- [canonical runtime contract](../task-framework/references/canonical-runtime-contract.md)
  owns contract, immutable step brief, events, guarded writes,
  receipts/evidence, reducer replay, and readback boundaries.
- [lifecycle and state machine](../task-framework/references/lifecycle-and-state-machine.md)
  owns continuation, review, completion eligibility, bounded execution focus,
  and finding dispositions.
- [command and legacy reference](../task-framework/references/command-and-legacy-reference.md)
  owns exposed Q/W commands and refusal/legacy-writer boundaries.

The task association, project root, repository, worktree, and module are
execution-routing facts. They help identify where an authorized operation may
read or work; they do not establish task state, acceptance, completion,
release, or permission to mutate a target.

| Surface | This skill may use it for | It cannot establish |
| --- | --- | --- |
| Task name/hash, registry entry, project mapping, association, or cache/hash | Bounded candidate discovery and navigation | Current lifecycle truth, completion, acceptance, or release |
| `task-contract.yaml` and the concrete `runtime/steps/STEP-ID/BRIEF.yaml` | Objective, authorized roots/targets, scope, non-goals, and step identity | A mutation without the task-framework guarded path |
| `runtime/state/events.jsonl`, receipts/evidence, and reducer replay/current projection | Current canonical state and evidence coherence | A new event, receipt, acceptance, or repair by this skill |
| `TASK.md`, `README.md`, `INDEX`, `TASKS.md`, metadata, `CHANGELOG.md`, and links | Navigation, human context, and projection comparison | A fact source, status writer, completion proof, or release gate |

A project mapping, cache, hash, or registry association is only a clue until it
is reconciled with the canonical contract and event/reducer state. A project
name, branch, or current directory never grants authorization by itself.

## Pre-work protocol

### 1. Establish a bounded Problem Kernel

Before discovery, state the one objective and the acceptance/stop condition:

- `objective`
- `in-scope`
- `non-goals`
- `unchanged behavior`
- `deliverable`
- `acceptance/stop condition`

Later discoveries do not expand this kernel. Adjacent architecture, schema,
subsystem, pipeline, optimization, or product work is a follow-up unless the
canonical brief explicitly includes it.

### 2. Resolve task truth before project mapping

1. Resolve the requested task candidate by the supplied identifier or an
   explicit task reference, using only the task-framework's exposed,
   read-only query surface when one is needed. The guarded `task_api.py describe`
   spelling is compatibility-only for that canonical read query; it is not a
   legacy writer or a lifecycle shortcut. Do not invent command aliases or use
   legacy status/index writers.
2. Load the task contract, the concrete step `BRIEF.yaml`, the current
   canonical state from event replay, and the bound receipts/evidence needed
   to understand the step. A projection may be read for navigation, but a
   disagreement is stale/invalid and must not justify a write.
3. Load the contract's authorized roots/targets, scope, non-goals, identity
   requirements, and any explicit project/repository/worktree/module binding.
   If the contract, brief, state, or evidence cannot be read or reconciled,
   fail closed or produce a bounded handoff.
4. Read existing root and subsystem context (`TASK.md`, canonical memory or
   context pair, and recent changelog) only as context. Legacy `TASK_MEMORY.md` is not canonical;
   it is archaeological evidence only when canonical context is absent, and it
   cannot override the contract or replay.

Reading context does not authorize mutation, task creation/dispatch, remote
operations, deployment, cleanup, rebase, or release. Those actions require
their own explicit authorization and the task-framework guarded operation.

### 3. Identify the project execution scope

From the already-resolved contract and authorized targets, identify exactly:

- project root;
- repository and worktree;
- target module or subsystem;
- task/step scope and explicit non-goals; and
- any external target, only when its exact path/object and allowed operation
  are explicitly authorized.

Verify each path against the declared target and repository identity. Treat
current directory, branch name, repository name, task name, cached mapping,
and hash matching as candidate evidence only. Do not silently switch to a
nearby project, a sibling worktree, a different branch, or a remembered path.
Do not broaden a module boundary because discovery found related files.

### 4. Inspect without turning projections into authority

Use project-facing `TASK.md`, `README.md`, `INDEX`/`TASKS.md`, metadata,
`CHANGELOG.md`, and links for navigation and context. Compare them against
contract plus event/reducer evidence when relevant. Do not directly edit a
status, checkbox, index, metadata association, changelog fact, or registry
hash to make work appear active, complete, accepted, or released. Do not treat
project-registry/hash association as task completion or acceptance.

If a project artifact is missing, search only the resolved project root,
repository/worktree, module, and explicitly authorized targets with a bounded
candidate list. Existing context does not authorize creating a replacement.
Route lifecycle or projection changes to the task-framework owner instead of
repairing them here.

## Fail-closed conditions and handoff

Stop project work and return a structured, bounded handoff when any of these
conditions is present:

| Condition | Required disposition |
| --- | --- |
| Wrong project or task association | Refuse the association; name the verified target and do not switch silently |
| Missing task, contract, step brief, canonical state, or required evidence | Fail closed; report the missing item and the next read-only recovery question |
| Ambiguous project root, repository, worktree, or module | Do not choose a default; list the bounded candidates and the deciding fact |
| Stale association, cache, registry entry, hash, or projection | Treat it as stale; reconcile against contract/events or hand off; never repair it here |
| Dirty worktree or unexpected local changes | Do not mutate, clean, rebase, or hide them; hand off with the observed boundary |
| Scope/non-goal mismatch or path escape | Refuse the operation and report the exact mismatch |
| Discovery would require unbounded scanning | Stop at the declared boundary and hand off the unresolved candidate |

The handoff records `scope`, `completed`, `remaining blockers`, `evidence`, and
`next command` (read-only unless separately authorized). It does not claim
completion, acceptance, release, or coherent projection. Never automatically
repair, rebase, clean, create a task, dispatch work, or retry indefinitely.

## Execution Focus

- **Problem Kernel:** one objective, explicit in-scope/non-goals, unchanged
  behavior, deliverable, and acceptance/stop condition.
- **Bounded discovery:** resolve one canonical task/step and one declared
  project scope; inspect finite candidates only within authorized roots.
- **No architecture/scope expansion:** related findings become follow-up or
  require adjudication; they do not enlarge the current operation.
- **Blocker-only remediation:** classify findings and address only an
  in-scope blocker; do not repair projections or invent lifecycle behavior.
- **Handoff/closeout:** preserve evidence and report scope, completed reads,
  blockers, and next command; completion and release remain task-framework
  decisions.

## Pitfalls

- A ticket, project registry row, branch, current directory, or cached hash is
  not canonical task state or authorization.
- A project-facing checklist or README is not a task lifecycle writer.
- Do not create a missing context pair, duplicate a project/subsystem, or
  rewrite a stale association as a convenience.
- Do not use legacy `manage_task.py`, direct checkbox/status edits, or index
  regeneration as a shortcut.
- Do not claim a project artifact is accepted until the task-framework
  contract, guarded event, receipt/evidence, reducer projection, and readback
  establish it.

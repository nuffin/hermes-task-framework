---
author: Hauzer
category: software-development
description: Route task context to the appropriate retention layer without owning task-framework runtime state.
license: MIT
metadata:
  hermes:
    scenes:
    - hermes
    - coding
    tags:
    - task-framework
    - task-context
    - memory
    - changelog
    - knowledge-management
    relations:
    - type: depends_on
      target: compact-directory-memory
      properties:
        reason: compact-directory-memory owns context file formats and hierarchy
        strength: strong
    - type: complemented_by
      target: task-framework
      properties:
        reason: task-framework owns lifecycle, runtime facts, and guarded projections
        strength: strong
name: task-context-storage
version: 2.1.0
---

# Task Context Storage

Use this skill to decide where durable or chronological context belongs: global `memory()`, task context files, hierarchical `memories/`, or raw logs. It owns context placement, retention, and routing decisions only. File formats and directory hierarchy belong to [`compact-directory-memory`](../compact-directory-memory/SKILL.md).

This skill does not own task-framework runtime status, lifecycle, event, projection, receipt, evidence, authorization, or acceptance semantics.

## Authority boundary

Canonical task intent, lifecycle facts, and acceptance evidence remain with the task-framework contract and guarded runtime pipeline:

- `task-contract.yaml` — task intent and acceptance boundary;
- `runtime/steps/STEP-ID/BRIEF.yaml` — immutable brief for the concrete step;
- `runtime/state/events.jsonl` — accepted transition facts;
- the reducer — replay from events into projections;
- receipts/evidence and readback — operation and artifact proof.

`MEMORY.md`, `CHANGELOG.md`, `TASK.md`, `TASKS.md`, `INDEX`, README files, metadata, inbox views, and other context files cannot override those authorities. For lifecycle, status, event, projection, scope, or receipt questions, resolve [`task-framework`](../task-framework/SKILL.md) and its applicable references first, especially [`canonical-runtime-contract.md`](../task-framework/references/canonical-runtime-contract.md), [`lifecycle-and-state-machine.md`](../task-framework/references/lifecycle-and-state-machine.md), and [`task-memory-and-subtasks.md`](../task-framework/references/task-memory-and-subtasks.md).

## Placement and retention decisions

| Destination | Put here | Keep out of here |
|---|---|---|
| Global `memory()` | User preferences, durable cross-task corrections, and stable environment facts reused across unrelated tasks | Task progress, commits, issue numbers, transient failures, session outcomes, or runtime status |
| Task or subsystem `MEMORY.md` | Stable expected-state facts, constraints, durable paths/interfaces, ownership boundaries, and invariants another session must know | Transient status, phase completion, blocked/acceptance/dispatch/review claims, checklists, event claims, or receipt claims |
| Task or subsystem `CHANGELOG.md` | Contextual chronological decisions, operations, observed verification, failures, fixes, blockers, and exact follow-up context | A replacement for events, receipts, reducer replay, acceptance, or canonical lifecycle status |
| Raw log area | Command output, traces, and generated diagnostics retained for investigation | Declarative facts or an unbound completion/acceptance claim |

The stable-facts versus chronological-history split remains useful for context retention. It does not replace the event log, reducer, receipts/evidence, or guarded projection path. A `CHANGELOG.md` entry can preserve what was observed for a later session, but it cannot make a task complete, blocked, dispatched, accepted, reviewed, or otherwise change runtime state. Do not write transient runtime status, phase completion, blocked state, acceptance, dispatch, or review as facts in `MEMORY.md`.

When an observation contains both reusable context and a local decision, split it: route the durable cross-task preference to global `memory()`, the stable local consequence to `MEMORY.md` only if it is genuinely expected state, and the contextual decision/observation to `CHANGELOG.md`. Route runtime transition facts and proof through task-framework instead.

## Projection and context boundaries

Treat the surfaces as follows:

- Contract, BRIEF, accepted events, reducer output, receipts, and evidence are the runtime authority described above.
- `TASK.md`, `TASKS.md`, `INDEX`, README files, metadata, and inbox/listing views are projections or navigation surfaces. They are not fact sources.
- `MEMORY.md`, `CHANGELOG.md`, and `memories/<subsystem>/` are context records. They support cross-session understanding but are not a second control plane.

Never directly edit a checkbox, runtime status, `TASKS.md`, `INDEX`, metadata, or another projection as a shortcut. Do not restore or invoke a legacy status, index, cleanup, or other direct writer. Context routing must not be used to manufacture a runtime event, receipt, acceptance, or completion claim.

## Hierarchical and cross-session context

For a hierarchical task, use the layout and read/write protocol from `compact-directory-memory`: root context summarizes shared facts and the context map; a subsystem context owns only that subsystem's facts and history. Route subsystem stable facts to `memories/<subsystem>/MEMORY.md` and subsystem history to `memories/<subsystem>/CHANGELOG.md`. Read only the resolved task root and the relevant subsystem needed for the current bounded objective.

Cross-session or hierarchical context access is not authorization to choose an arbitrary task root, read or write an external target, or expand scope. Resolve the configured authorized root, target, and scope under task-framework before any operation; follow its path and authorization rules even when a context file is available elsewhere. A context read does not grant mutation permission. If the question concerns status, lifecycle, scope authorization, completion, recovery, or acceptance, consult canonical contract/event state before editing context files.

## Execution Focus

Keep context整理 to one bounded objective, one explicit acceptance boundary, and one evidence artifact. Do not enlarge task scope, treat a follow-up as completed work, or repeatedly rewrite memory without a changed stable fact. Record an adjacent unresolved issue as a clearly labeled follow-up and route lifecycle/control-plane work to task-framework. Stop when the in-scope context decision is verified; do not use context maintenance to continue execution indefinitely.

## Relationship to adjacent skills

- `compact-directory-memory` supplies the concrete `MEMORY.md`, `CHANGELOG.md`, and `memories/` formats, hierarchy, and compression rules.
- `task-framework` supplies lifecycle, authorization, canonical runtime facts, guarded mutation, projections, receipts/evidence, and readback rules.

Keep this skill focused on the decision of where context belongs and how long it should be retained; do not copy either skill's full workflow or reintroduce a legacy writer.

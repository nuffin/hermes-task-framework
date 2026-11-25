---
author: Hermes Agent
category: software-development
description: Use for task-lifecycle edge-case diagnosis and guarded reconciliation planning when projections, phase directories, or evidence disagree with canonical task state.
license: MIT
metadata:
  hermes:
    related_skills:
    - task-framework
    - task-lifecycle-discipline
    - <domain-skill>
    scenes:
    - writing
    - research
    - hermes
    tags:
    - task
    - lifecycle
    - recovery
    - edge-case
    - reconciliation
    - evidence
    - conflict
    - task-framework
    - software-development
name: task-lifecycle-edge-cases
platforms:
- linux
- macos
version: 1.1.0
---

# Task Lifecycle Edge Cases

Use this skill to diagnose lifecycle edge cases, collect evidence, report conflicts, and prepare a bounded guarded-reconciliation plan. It is a documentation and diagnosis skill, not a runtime implementation. It does not own canonical state, provide a writer, or copy the full `task-framework` pipeline.

## Authority boundary

The canonical sources are, in order of responsibility:

1. `task-contract.yaml` for task intent and acceptance boundary.
2. `runtime/steps/STEP-ID/BRIEF.yaml` for the immutable brief of a concrete step.
3. `runtime/state/events.jsonl` for accepted lifecycle facts and their order.
4. `receipts/` and `evidence/` for operation results, digests, identity, scope, artifact bindings, and readback proof.
5. The guarded service and reducer for accepted event append and replay into projections.

`runtime/state.yaml`, `TASK.md`, `TASKS.md`, metadata, README files, changelogs, inbox views, root indexes, and phase-directory names are projections, navigation, or supporting evidence. They may reveal a discrepancy but cannot establish canonical facts or authorize a write. When the references below are needed, use the authoritative `task-framework` contract and state-machine guidance:

- [Canonical runtime contract](../task-framework/references/canonical-runtime-contract.md)
- [Lifecycle and state machine](../task-framework/references/lifecycle-and-state-machine.md)
- [Command and legacy reference](../task-framework/references/command-and-legacy-reference.md)

## Operating posture

For every edge case, keep the objective bounded: identify the task and authorized scope, collect canonical evidence, compare projections against replay, classify the finding, and return a report or guarded plan. Do not turn an observation into a state transition. A projection can be stale, incomplete, or corrupted even when its bytes look plausible.

Use these dispositions precisely:

- `IN_SCOPE_BLOCKER`: canonical evidence is required for the current bounded diagnosis and is missing, contradictory, or unreadable.
- `IN_SCOPE_SHOULD_FIX`: the current diagnosis can continue, but a bounded reconciliation gap remains.
- `FOLLOW_UP`: a separately authorized repair, implementation, or product decision is needed; it is not part of this diagnosis.
- `OUT_OF_SCOPE`: adjacent cleanup, migration, redesign, or unrelated task work.
- `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED`: the available contract, event replay, receipt, schema, registry, CLI, or test evidence cannot prove the proposed conclusion.

A successful diagnosis is a report with evidence and an explicit disposition. A follow-up, plan, or delegation is not a repair success and must not be reported as one.

## Evidence collection and conflict report

Begin with a read-only evidence inventory. Record the path, presence, byte digest where available, relevant identifiers, and whether the item is canonical, a projection, or supporting evidence.

| Evidence | Diagnostic use | Authority |
|---|---|---|
| `task-contract.yaml` | identity, intent, acceptance, source digest, and scope | canonical contract |
| `runtime/steps/STEP-ID/BRIEF.yaml` | step identity, immutable execution brief, source binding | canonical brief |
| `runtime/state/events.jsonl` | accepted event IDs, order, payload bindings, and replay input | canonical fact log |
| `receipts/` and `evidence/` | operation outcome, identity, CAS, artifact/readback bindings, recovery markers | canonical operation evidence |
| reducer replay / guarded readback | derived state and coherence check | guarded runtime result |
| `runtime/state.yaml` | compare derived state and locate stale projection | projection only |
| `TASK.md`, README, metadata, `TASKS.md`, root index | navigation and discrepancy clues | projection/navigation only |
| phase directories and output artifacts | existence, digest, and source-binding clues | supporting evidence only |

The conflict report should contain:

1. task identity and authorized root/scope;
2. the contract, brief, event-log, receipt/evidence, and replay/readback references inspected;
3. source and projection digests, event IDs/order, artifact bindings, and missing or invalid evidence;
4. the conflict classification and the strongest supported canonical conclusion;
5. the exact disposition (`IN_SCOPE_*`, `FOLLOW_UP`, `OUT_OF_SCOPE`, `UNKNOWN`, `PENDING`, or `NOT_IMPLEMENTED`);
6. a bounded next step, owner, and required guard/evidence; and
7. an explicit statement that no canonical state was changed by this diagnosis.

If canonical parsing, replay, identity, scope, digest, CAS, receipt, or readback evidence fails, fail closed. Preserve and cite any existing recovery marker such as `.mutation-journal.json` or `needs_recovery.json`; do not claim coherence, silently retry, or infer a missing fact from a projection.

## TASK.md missing or damaged

A missing, deleted, or corrupted `TASK.md` is a projection-integrity edge case, not permission to reconstruct canonical state.

### Guarded diagnostic sequence

1. Resolve the authorized task root and task identity without treating a directory name or root index entry as proof.
2. Read `task-contract.yaml`, applicable step `BRIEF.yaml`, `runtime/state/events.jsonl`, and available `receipts/` and `evidence/`.
3. Check event ordering, source/digest bindings, recovery markers, and reducer/readback coherence. Use `TASK.md`, README, metadata, changelogs, root indexes, and phase directories only to locate discrepancies or missing evidence.
4. If canonical replay is coherent and the runtime contract exposes a guarded projection/readback path, describe that path and its preconditions. This skill does not perform the projection, supply a writer, or declare the projection repaired.
5. If replay cannot establish the status, identity, phase, completion, or acceptance facts, report a structured fail-closed result as `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED` and list the missing proof.

Do not copy surrounding `TASK.md`, README, metadata, root-index, or artifact content into a canonical source. Do not mark a phase complete because a directory or output exists. Do not edit `TASK.md` as a substitute for an event, receipt, reducer, or guarded projection operation. A human-facing reconstruction, if separately authorized and supported by the runtime, belongs to the guarded service and its readback evidence, not to this skill.

## Artifact resurrection and partial operations

When a task or phase appears orphaned, resurrected, or partially executed, distinguish discovery from proof:

- A contract without accepted events may describe intent but does not prove execution.
- An event without its required receipt/evidence or readback is incomplete and may require recovery.
- An output without a source binding, artifact digest, and accepted event is supporting evidence only.
- A projection or directory that names a task not present in the authorized root is a path/scope conflict.
- A stale index, metadata record, or old artifact cannot authorize creation, continuation, acceptance, or deletion.

Report the canonical facts that can be replayed, the facts that remain unproven, and the guarded operation that would be needed if the runtime contract supports it. Otherwise use `NOT_IMPLEMENTED` or `PENDING`; do not resurrect state by copying, renaming, recreating, or editing projections.

## Phase-directory divergence

When phase directories, output paths, or their checklists diverge, diagnose rather than reconcile by file operation.

1. Compare the contract and step brief with accepted event records and receipt/evidence bindings.
2. Digest relevant directories and artifacts; identify source/event/digest/path conflicts, missing receipts, duplicate identities, and CAS or scope mismatches.
3. Treat directory names, `TASK.md`, and index/checklist status as projections. Never choose an older projection over canonical facts merely because it is complete-looking.
4. Report whether the divergence is stale projection, missing evidence, replay conflict, path escape, or an unresolved implementation boundary.
5. If repair is supported, produce a guarded plan naming authorization, CAS/snapshot, journal/recovery marker, service operation, receipt/evidence, projection, and readback checks. If those capabilities are not evidenced, mark the repair `PENDING` or `NOT_IMPLEMENTED`.

Do not raw-merge, copy, move, delete, rename, or overwrite phase directories or artifacts to make them agree. Do not use a projection edit, cleanup command, legacy index writer, or direct file operation as a canonical repair. Any externally authorized mutation must be performed by the guarded owner with evidence and readback; this skill only reports the plan and its unresolved conditions.

## Edge-case classifications

Use the smallest applicable classification and retain the evidence trail:

- lost or damaged projection (`TASK.md`, index, metadata, README);
- orphaned or apparently resurrected task/phase artifact;
- phase-directory or output-path divergence;
- event/replay ordering or duplicate-identity conflict;
- receipt/evidence, artifact-digest, or readback gap;
- contract, brief, source-digest, CAS, identity, root, or scope conflict;
- partial mutation with recovery marker;
- unsupported repair, migration, archive, deletion, or legacy-writer request.

A single incident may have several findings, but do not merge unrelated lifecycle issues into an unbounded remediation. Preserve the distinction between canonical fact, projection symptom, supporting evidence, and unproven claim.

## Execution Focus and Convergence

Keep one bounded edge-case objective, one authorized scope, and one evidence-backed acceptance boundary. Later discoveries do not automatically expand the scope. Classify adjacent repair, migration, implementation, or product decisions as `FOLLOW_UP` or `OUT_OF_SCOPE`; follow-up work is not evidence that the current repair succeeded. Close the diagnosis when no `IN_SCOPE_BLOCKER` remains, with a handoff containing `scope`, `completed`, `remaining blockers`, `evidence`, and `next guarded command or owner`.

For any proposed next action, name the guard, canonical source, expected event/receipt or refusal, recovery behavior, and readback check. Prefer a read-only guarded check or fill plan when available. If the runtime, schema, registry, CLI, or tests do not establish the operation, return `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED` rather than inventing a writer. Do not automatically widen scope to fix a neighboring projection, index, task, repository, or service.

## Prohibited shortcuts

- Do not treat `TASK.md`, `INDEX`, metadata, README, changelog, a checkbox, a phase directory, or an artifact alone as status authority.
- Do not provide executable steps that directly edit `TASK.md`, regenerate an index, or update ordinary state outside the guarded runtime path.
- Do not use legacy status/index writers, reset/cleanup fallbacks, raw filesystem reconciliation, or destructive deletion as recovery.
- Do not claim `reconcile` itself is a lifecycle event; it may only delegate an actual supported execution/review outcome, with failure quarantined.
- Do not call an unverified command spelling or infer support from a registry-only or historical entry.
- Do not claim completion, acceptance, repair, or release from a projection, plan, follow-up, or partial write.

## Minimal handoff template

```text
Edge-case: <classification>
Task/scope: <authorized identity and scope>
Canonical evidence: <contract / brief / events / receipts / evidence / replay>
Projection symptoms: <TASK.md / index / metadata / directory observations>
Conflict: <source, event, digest, path, CAS, identity, or readback discrepancy>
Disposition: <IN_SCOPE_BLOCKER | IN_SCOPE_SHOULD_FIX | FOLLOW_UP | OUT_OF_SCOPE | UNKNOWN | PENDING | NOT_IMPLEMENTED>
Supported conclusion: <only what replay/readback proves>
Guarded next step: <owner, guard, operation, receipt/evidence, readback—or refusal>
Unchanged: <canonical state and projections were not changed by this diagnosis>
```

This skill must remain aligned with the authority and refusal boundaries in [task-framework/SKILL.md](../task-framework/SKILL.md); it does not replace that skill or establish runtime, schema, registry, CLI, or test behavior.

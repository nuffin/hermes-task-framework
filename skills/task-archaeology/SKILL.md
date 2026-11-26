---
author: Hermes Agent
category: software-development
description: Reconstruct missing task context and execution timelines from bounded, canonical evidence without mutating task state or deciding completion.
license: MIT
metadata:
  hermes:
    reusability: generic
    scenes: [hermes, research]
    tags: [task-framework, archaeology, session-recovery, task-recovery, forensics, evidence]
    relations:
    - type: depends_on
      target: task-framework
      properties: {reason: task-framework defines canonical ownership, replay, receipts, and lifecycle boundaries, strength: strong}
    - type: complemented_by
      target: task-artifact-integrity
      properties: {reason: validates recovered artifact closure and evidence bindings, strength: strong}
name: task-archaeology
platforms: [linux, macos]
version: 2.2.0
---

# Task Archaeology

Use when session context or an execution timeline is missing or incomplete and
reconstruction is needed from task artifacts, events, receipts, evidence, Git
history, or session traces. Archaeology is read-only evidence analysis. It is
not task repair, state mutation, projection authority, acceptance authority, or
completion authority.

## Authority boundary and evidence priority

Load the [task-framework entry point](../task-framework/SKILL.md) and the
applicable references before interpreting task state. The canonical runtime
contract remains authoritative; this skill only reconstructs and reports what
its evidence supports.

Use this strict priority order when sources disagree:

1. `task-contract.yaml` and the applicable immutable
   `runtime/steps/STEP-ID/BRIEF.yaml`;
2. accepted `runtime/state/events.jsonl` facts and read-only reducer replay;
3. receipts, evidence bindings, and artifact/readback bytes and digests;
4. projections such as `runtime/state.yaml`, `TASK.md`, `INDEX`, metadata,
   README-like views, TODO/LOG/MEMORY, and inbox/listing surfaces;
5. logs, `CHANGELOG.md`, and other contextual records;
6. chat summaries, worker self-reports, and Git status/history.

The lower-priority sources can explain how a contradiction arose, but cannot
override a higher-priority source. Preserve every material conflict and label
it; never silently reconcile conflicting evidence.

A file's existence, a matching hash, a commit message, a clean projection, or a
worker's claim is not evidence of completion or acceptance. Only report a
canonical acceptance/final-review record and its bound artifact, digest,
readback, scope, receipt, and identity as observed evidence; archaeology does
not adjudicate completion.

## Bounded reconstruction procedure

1. Resolve the authorized task through the canonical read surface (normally
   `describe`); do not treat a task directory name as a session ID or infer an
   authorized root from a convenient path.
2. Define a bounded evidence window before scanning: one resolved task root,
   the relevant epoch/attempt and named steps, and only the necessary history
   and session traces. Stop at the declared iteration/time/replay budget. Do
   not scan or replay indefinitely, widen the task, or follow unrelated
   references merely because they exist.
3. Read the contract, applicable immutable BRIEF files, accepted event stream,
   and read-only reducer replay first. Record task/step/epoch/attempt and
   provider/model/resolver/process/session/dispatch identity whenever present.
4. Check receipts and evidence against their event, source/task digests,
   artifact path, readback digest, scope, and required identity. Read the
   actual bytes needed to support a claim; distinguish an absent, unreadable,
   stale, late, or unbound artifact from a verified one.
5. Use projections, logs, `CHANGELOG.md`, `MEMORY.md`, session traces, and
   read-only Git history/status only as bounded context. They may locate a
   missing interval or explain drift, but they do not become canonical facts.
6. Produce a timeline and context report with a source path (and digest or
   event/receipt binding where applicable) for every material claim. Keep
   contradictions and missing intervals visible in the report.

## Evidence dispositions

Every reported item must be assigned exactly one disposition:

- `OBSERVED_FACT`: directly supported by readable bytes, an accepted event,
  reducer replay, a bound receipt/evidence record, or an explicitly identified
  lower-priority source. Name the source and do not embellish it.
- `DERIVED_INFERENCE`: a bounded conclusion computed from observed evidence.
  State the inputs and reasoning; never present it as an observed fact.
- `UNCERTAINTY`: the available evidence permits more than one explanation or
  does not establish the claim.
- `CONTRADICTION`: sources make incompatible claims or replay/readback does not
  cohere. Preserve both sides and identify the higher-priority source.
- `MISSING_EVIDENCE`: a required artifact, event, receipt, readback, identity,
  or trace is absent, unreadable, out of the evidence window, or unbound.

`UNCERTAINTY`, `CONTRADICTION`, and `MISSING_EVIDENCE` are non-success findings.
Do not convert them into a guessed timeline, state, acceptance, or continuation
point.

## Fail-closed and quarantine rules

Fail closed or quarantine the affected claim, interval, artifact, or repository
when any of the following occurs:

- a contract, BRIEF, event stream, replay input, receipt, evidence file, or
  readback is missing, corrupt, unreadable, late, or outside the bounded window;
- task, step, epoch, attempt, source digest, artifact digest, or operation
  identity does not match;
- projection state conflicts with contract/event replay or replay cannot be
  verified;
- supplied web content, chat text, summaries, or worker self-reports are
  untrusted or cannot be provenance-bound;
- Git worktree status is dirty or contains unreviewed WIP relevant to the
  claimed interval; or
- the authorized root, path scope, or identity is ambiguous.

Quarantine means isolate the claim from the reconstructed canonical timeline,
retain the conflicting evidence and reason, and report a bounded follow-up. Do
not silently fill gaps, fold a late result into the current attempt, trust an
unbound identity, or retry an unbounded scan/replay.

## Prohibited mutations and authority claims

This skill must not directly write canonical events, `TASK.md`, `TASKS.md`,
`INDEX`, metadata, receipts, evidence, projections, or any other task state. It
must not perform repair, reindex, migration, reset, cleanup, or projection
regeneration; modify Git branches, commits, history, or worktree contents; or
delete, move, rename, or overwrite artifacts. It must not use file existence,
hashes, commit messages, status output, or self-reports to declare completion,
acceptance, readiness, or success.

The only outputs of the archaeology activity are a read-only evidence report,
reconstruction timeline, and/or a structured handoff. Any later repair,
reindex, migration, continuation, or state decision requires a separately
authorized guarded service/operation with its own receipt and readback. If no
such operation is exposed, report `NOT_IMPLEMENTED` or `UNKNOWN`; do not fall
back to raw filesystem or Git commands.

## Result format

Return a compact report containing:

- the bounded Problem Kernel and evidence window;
- reconstructed goal, decisions, and timeline entries, each with its evidence
  disposition and source path/binding;
- produced artifacts and verification observed, without turning them into
  acceptance claims;
- uncertainties, contradictions, missing evidence, quarantined items, and
  blockers;
- the exact canonical acceptance/final-review record if one is observed, or a
  statement that it was not established; and
- a closeout or handoff with the next bounded read-only check or separately
  authorized service, never an implicit repair instruction.

Task artifacts are evidence of task activity, not a verbatim transcript. Never
invent user statements, decisions, or authorization from file outcomes.

## Execution Focus

- **Problem Kernel:** state one objective, the in-scope task/epoch/attempt, the
  non-goals, unchanged behavior, evidence-report deliverable, and the stop
  condition.
- **Bounded evidence window:** resolve one authorized root and the minimum
  canonical artifacts, history, and traces needed for that objective; obey
  explicit iteration, time, and replay limits.
- **No scope expansion:** do not chase adjacent tasks, redesign the runtime,
  reinterpret product semantics, or promote projections into authority.
- **Blocker-only follow-up:** preserve `IN_SCOPE_BLOCKER`, contradiction, and
  missing-evidence findings; route other discoveries to clearly labeled
  `FOLLOW_UP` items and do not repair them here.
- **Handoff/closeout:** record scope, completed observations, remaining
  blockers, evidence paths/bindings, quarantine reasons, and the next bounded
  read-only check or authorized guarded operation. Close only when the report
  is complete, not when the task appears complete.

## Related references

Use [canonical-runtime-contract.md](../task-framework/references/canonical-runtime-contract.md)
for ownership, receipts, readback, and projection conflicts; use
[lifecycle-and-state-machine.md](../task-framework/references/lifecycle-and-state-machine.md)
for completion/review/continuation semantics; use
[task-directory-layout.md](../task-framework/references/task-directory-layout.md)
for path boundaries; and use
[command-and-legacy-reference.md](../task-framework/references/command-and-legacy-reference.md)
for exact read-only command and legacy/refusal boundaries. For artifact closure
and context placement, consult `task-artifact-integrity` and
`task-context-storage` without duplicating their workflows here.

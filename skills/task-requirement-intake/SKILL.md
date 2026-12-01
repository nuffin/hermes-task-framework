---
name: task-requirement-intake
description: Use when a user or execution finding needs bounded requirement clarification, scope control, acceptance criteria, dependency/risk capture, or a guarded handoff without promoting draft text into task runtime state.
version: 1.2.0
author: Hermes Agent
license: MIT
category: hermes
platforms: [linux, macos]
metadata:
  hermes:
    reusability: generic
    scenes: [hermes, common]
    tags: [task-framework, requirements, intake, clarification, scope, acceptance, handoff, fail-closed]
---

# Task Requirement Intake

Use this skill for requirement clarification before, between, or after execution
phases. It preserves the requirement's meaning, boundary, acceptance conditions,
dependencies, risks, and user decisions. It is an intake and handoff boundary,
not a second task runtime.

The canonical task contract, guarded lifecycle, event log, receipts/evidence,
and reducer projections remain owned by task-framework. Load
[task-framework](../task-framework/SKILL.md) and its routed references when a
question reaches those authorities. For the three-entry-point ordinary-dialogue
clarification/preflight gate, load
`task-framework/references/lifecycle-and-state-machine.md`; this skill records
requirement meaning and handoff only. Do not copy the runtime workflow here.

## Authority and artifact boundary

Keep the following distinctions explicit:

| Artifact or decision | What intake may do | What intake must not claim |
|---|---|---|
| intake note, discussion document, brief draft, or checklist | capture observed facts, proposed interpretations, open questions, scope, non-goals, and evidence needs | canonical task intent, accepted runtime state, dispatch, completion, or release |
| `task-contract.yaml` | identify the fields that a confirmed contract must settle | create, overwrite, or infer a canonical contract from an unconfirmed draft |
| `runtime/steps/STEP-ID/BRIEF.yaml` | prepare a bounded candidate brief for later guarded use | treat a draft brief as the immutable runtime brief for `STEP-ID` |
| `runtime/state/events.jsonl` | cite the event or operation needed for a later handoff | append, synthesize, or reinterpret an event |
| receipt/evidence and readback | specify the evidence required to prove an operation | substitute a conversation, checklist, worker self-report, or file hash for a guarded receipt |
| reducer-derived state and projections (`runtime/state.yaml`, `TASK.md`, `TASKS.md`, `INDEX`, README, changelog, inbox) | use them as context and reconcile visible discrepancies | edit a projection as a shortcut or treat it as runtime truth |

An intake artifact may link to canonical artifacts after they exist, but the
link does not promote the intake artifact. If canonical bytes, event replay,
receipt/evidence, or projection readback disagree, preserve the disagreement
and fail closed; do not repair by editing a projection or by declaring the
draft authoritative.

## Clarification and approval gates

Separate these gates and name them in the handoff:

1. **Requirement clarification gate** — the user has answered the minimum
   questions needed to define the Problem Kernel, scope, non-goals, unchanged
   behavior, dependencies, risks, and verifiable acceptance conditions.
2. **Task-contract gate** — an explicitly authorized task-framework operation has
   established or revised the canonical contract and any applicable immutable
   step brief, with its guarded receipt/readback.
3. **Execution gate** — an authorized worker may implement only the established
   contract and allowed paths, producing execution evidence.
4. **Review/acceptance gate** — an independent or otherwise contract-required
   review records artifact/readback evidence and user acceptance where required.
5. **Closeout/release gate** — the named lifecycle and release controls establish
   completion or release; intake clarity alone never does.

“Requirements are clear” means only that gate 1 is satisfied. It does not mean
the task is created, accepted, dispatched, executed, reviewed, completed, or
released. This skill never creates or dispatches a task automatically. Even when
the user explicitly authorizes creation or dispatch, route through the named
guarded task-framework command and require its receipt and exact readback; do
not simulate the result in a document.

## Intake record

For each requirement, preserve a stable local identifier and these fields:

- execution mode: `DIRECT`, `FLAT`, or `HIERARCHICAL`;
- independent `brief_role`, `work_type`, and `assigned_level` fields;
- source and observed evidence, including whether a statement is fact,
  hypothesis, proposal, or user-confirmed decision;
- Problem Kernel: `objective`, `in-scope`, `non-goals`, `unchanged behavior`,
  `deliverable`, and `acceptance/stop condition`;
- dependencies, affected boundaries, risks, and irreversible or security,
  product, financial, privacy, or data consequences;
- disposition: `CLEAR`, `NEEDS_CONFIRMATION`, `UNKNOWN`, `PENDING`,
  `CONFLICT`, `OUT_OF_SCOPE`, or `FOLLOW_UP`;
- the smallest unanswered user question, if one can change the product or
  safety meaning; and
- the next handoff, evidence requirement, or explicit blocker.

A discussion document, TODO row, README, changelog, or checkbox may mirror this
record for human navigation. It must not be used as a state transition,
acceptance record, dispatch receipt, or completion proof.

## Brief admission disposition

Before task, child, dispatch, receipt, or runtime writes, validate
`execution_mode`, `brief_role`, `work_type`, and `assigned_level`. A malformed
field, invalid six-row combination, or unsupported work-type/role pair is
`INVALID_BRIEF` with a stable reason code and exact field paths. A structurally
valid requirement waiting for user/L0 confirmation, dependency, authority,
budget, or environment is `BLOCKED`; it is not an invalid brief. Intake must
not silently infer, normalize, or repair conflicting values.

## Acceptance criteria

Write criteria that are:

- observable and testable against a named artifact, behavior, or readback;
- bounded to the stated paths, actors, inputs, outputs, and time/iteration
  budget;
- explicit about non-goals and behavior that must remain unchanged; and
- paired with the evidence and stop condition that distinguish pass, fail, and
  not-run.

Do not convert a vague wish into an implementation detail, architecture choice,
status value, schema claim, or command claim. A checklist can organize work but
cannot establish acceptance. `completion-check` is eligibility, not success;
`final-review` and user acceptance remain separate guarded boundaries when the
canonical contract requires them.

## Fail-closed dispositions and bounded clarification

- `NEEDS_CONFIRMATION`, `UNKNOWN`, `PENDING`, and `CONFLICT` block any action
  whose semantics depend on the missing or conflicting fact.
- `OUT_OF_SCOPE` is recorded and excluded; it is not silently folded into the
  current task.
- `FOLLOW_UP` records a bounded later question or evidence item; it is not a
  hidden task, automatic route, or reason to widen the current scope.
- Never choose a default that changes product, security, financial, privacy,
  data, lifecycle, or irreversible semantics without the required user
  decision or authoritative evidence.
- Clarify in bounded rounds. Each round should reduce a concrete ambiguity or
  close a concrete evidence gap. Stop at the first sufficient clarification,
  at the stated round/budget limit, or at a genuine blocker; do not spin or
  expand the problem to avoid making a boundary decision.

If a finding is both in scope and blocking, preserve the evidence and hand off a
blocker. If it is not blocking, classify it as `FOLLOW_UP` or `OUT_OF_SCOPE` and
continue only within the frozen boundary.

## Execution Focus

Route each intake through this short focus:

1. **Problem Kernel** — state the objective, observed problem, actor, evidence,
   and acceptance/stop condition.
2. **In-scope / non-goals** — freeze allowed behavior, paths, unchanged
   behavior, and explicit exclusions.
3. **Bounded clarification rounds** — ask only questions that can change the
   kernel or acceptance; record confirmed answers and unresolved dispositions.
4. **No architecture expansion** — do not turn a requirement gap into a new
   subsystem, schema, pipeline, or broad refactor; send that design need to a
   separately authorized decision.
5. **Blocker-only remediation** — remediate only an `IN_SCOPE_BLOCKER`; keep
   suggestions, adjacent defects, and future improvements as follow-up.
6. **Handoff / closeout** — record scope, confirmed contract inputs, remaining
   blockers, evidence needed, next guarded command or worker boundary, and the
   condition for closeout. Never label the handoff accepted, complete, or
   released unless the canonical lifecycle evidence says so.

## Handoff and closeout

A safe handoff contains the intake identifier, confirmed facts, unresolved
items, exact scope/non-goals, acceptance criteria, dependency/risk notes,
allowed paths, evidence/readback requirements, and the next authorized owner or
command. A worker brief can consume this handoff, but the handoff does not
become a canonical `task-contract.yaml` or immutable STEP BRIEF by implication.

Before closeout, reconcile the handoff against canonical contract bytes and
replayed events when a task already exists. Require the relevant execution,
review, receipt/evidence, and readback records. If any required item is missing,
conflicting, not run, or only asserted by a checklist or document, report the
exact non-success disposition instead of claiming completion or release.

This skill contains no runtime, schema, CLI, or test implementation. Its job is
to keep requirement meaning and execution authority separate while routing the
smallest justified next step.

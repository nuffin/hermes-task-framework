# Lifecycle and state machine

Load this reference for creation, continuation, completion, review, TODO, or task-state questions. It is normative documentation of the currently evidenced lifecycle subset plus explicit pending dispositions; it does not define an implementation beyond the registry/schema/CLI/test contract. Ordinary task queries should remain on [SKILL.md](../SKILL.md).

## Guarded lifecycle

The lifecycle starts by resolving the authorized root/target and complete identity, then validating contract bytes, source digest, expected state, schema, target policy, and CAS. A successful operation appends a typed event through the guarded service, persists receipt/evidence, derives projections through the reducer, and reads back bytes/digests/replay coherence. A failed precondition is a structured non-success; it does not become a projection update.

The named W operations and their current event bindings are: `bootstrap` → `CREATED`/bootstrap receipt; canonical `status` and `dispatch` → `DISPATCHED`; `accept` → `ACCEPTED`; `reopen` → `REOPENED`; `continue` → `CREATED` with continuation binding; `abandon` → `ABANDONED`; `execution-record` → `EXECUTION_RECORDED`; `review-record` → `REVIEW_RECORDED`; `revision-request` → `REVISION_REQUESTED`; `final-review` → `FINAL_REVIEW_RECORDED`; and `supersede` → `SUPERSEDED`. `reconcile` is protected delegation, not a `RECONCILE` runtime event: successful forwarding records the actual execution or review event/receipt, and failure is quarantined.

这些状态的日常说法不清楚时，以套件级术语表为准：个人套件仓 `hermes-personal-suite` 根目录 `docs/glossary.md` 的「状态与变迁」一节，那里有每个状态的意思和状态机变迁图。（When the everyday wording of these states is unclear, the suite-level glossary is authoritative: the section 「状态与变迁」 (states and transitions) of `docs/glossary.md` at the root of the personal suite repository `hermes-personal-suite`, which gives the meaning of each state and the state-machine transition diagram.）任务的状态机（执行态、事件、变迁规则）有变化时，必须在同一次改动里同步修改那份术语表的「状态与变迁」一节：两边一起改，不能只改一边。（Whenever the task state machine (execution states, events, transition rules) changes, the 「状态与变迁」 section of that glossary must be updated in the same change: both sides change together, never only one.）

## Completion and review

`completion-check` determines eligibility from verified contract/state and is read-only. Completion is not implicit success. `final-review` is an acceptance record bound to final artifact path, artifact digest, readback digest, scope, review receipt, and reviewer identity. An artifact not read back and bound to the receipt is not accepted.

`reopen` and `continue` advance epoch and bind `continues_from` when guarded preconditions pass. Revision/rework binds the prior attempt, brief SHA, source artifact digest, reviewer identity, and creates the next attempt where the contract requires those fields. `review_rounds`, late-result handling, and continuation policy beyond the named bindings remain `PENDING`/`UNKNOWN` unless the exact schema/CLI/test contract is cited.

## TASK, TODO, listing, and creation

`TASK.md` presents human-readable goal, status, checklist, notes, and acceptance information as a projection. A checkbox edit cannot silently complete a TODO. TODO reconcile/acceptance behavior is limited to the guarded or refusal/no-op behavior evidenced by the tests; direct checkbox edits and an implicit `update-index.py` writer are not canonical.

Listing candidates, a live scan, `TASKS.md`, `INDEX`, or README views are discovery/navigation and must be reconciled against contract plus events before a decision. Source-backed creation may establish a directory and initial contract/projection, but post-create virtual environments, tickets, automatic index updates, inbox side effects, and every post-create behavior are `PENDING`. Use the exposed `bootstrap`/acceptance surface and its receipt rather than copying a template and declaring completion.

## Execution Focus and Convergence

Keep execution to one bounded objective, one explicit acceptance boundary, and one evidence artifact. Resolve the canonical contract and event state before editing; keep `TASK.md` and other human-facing files as projections, not fact inputs.

Before execution, write a Problem Kernel with these fields: `objective`, `in-scope`, `non-goals`, `unchanged behavior`, `deliverable`, and `acceptance/stop condition`. Later discoveries do not automatically expand the scope. Adjacent problems, future optimizations, and reviewer preferences remain outside the current deliverable unless explicitly brought into scope.

Each step or worker brief must state a bounded budget for `iterations`, `time`, and `review rounds`, plus `allowed paths`, `deliverable`, and `verification`. Reaching any one budget ends that attempt; it is not permission to redesign or retry indefinitely. During a repair, make no architecture, schema, subsystem, or pipeline expansion and do not redefine a frozen canonical contract. A need for new design becomes a follow-up or requires user adjudication.

Review only the current scope and diff. Only an `IN_SCOPE_BLOCKER` triggers rework; when no such blocker remains, close out immediately. A structured handoff records `scope`, `completed`, `remaining blockers`, `evidence`, and `next command`; a successor continues from that handoff without reopening scope or re-diverging. Keep requirements separate from implementation: clarify requirements or product semantics before implementation when they are not frozen, and do not reinterpret product semantics during a repair.

In Q-mode, use read-only `repair-check` followed by `repair-fill-plan` when repair planning is needed. If canonical read, parse, or readback checks fail, retain the controlled `.mutation-journal.json` and `needs_recovery.json` markers, return non-success, and block later mutation until authorized recovery. In W-mode, use canonical `status` through its guarded event and receipt path. Use `reconcile` only to record the actual execution or review outcome; quarantine a failed delegation rather than inventing completion.

Classify every finding as `IN_SCOPE_BLOCKER`, `IN_SCOPE_SHOULD_FIX`, `FOLLOW_UP`, `OUT_OF_SCOPE`, or `UNKNOWN`. Apply only bounded in-scope remediation, preserve the evidence trail, and stop when no `IN_SCOPE_BLOCKER` remains. Reference hierarchical-delegate and requirements-convergence-gate guidance when relevant; do not copy their full workflows. Legacy `TASK.md` writers, cleanup through reset, destructive recursive deletion fallback, and implicit migration or writer behavior remain prohibited.

## Methodology only

Dependency graphs and choosing the first ready item are methodology. Composite software/research/code-review phases, BREAK continuity, no-repeated-confirmation policy, and cross-skill orchestration are not current implementation guarantees unless an exact runner/schema/CLI/test contract supports the claim.

Return to [SKILL.md](../SKILL.md), or load [canonical-runtime-contract.md](canonical-runtime-contract.md) for ownership and readback.

## Ordinary-dialogue clarification and preflight gate

This gate is a conversation boundary, not a second task authority, runtime
state machine, schema, CLI, or interaction card/form. Its labels are dialogue
outcomes only and must never be written as task runtime facts. It is applied
before the first task creation, before each proposed L0→L1 dispatch, and before
each proposed L1→L2 child creation/dispatch. It may pass confirmed inputs to
the existing task-framework, hierarchical-delegate, pipeline, event, receipt,
evidence, projection, and readback authorities, but it never replaces them.
Agent interpretation, lint output, recommendations, and summaries are
non-authoritative: they cannot substitute for the user's confirmation or for
the canonical contract, event, receipt, evidence, projection, or readback.

### Brief admission before task creation or dispatch

Validate `execution_mode`, `brief_role`, `work_type`, and `assigned_level` before
any task, child, dispatch, receipt, or event write. A malformed field, invalid
six-row combination, or unsupported work-type/role pair returns
`INVALID_BRIEF` with a stable reason code and exact field paths. A structurally
valid proposal waiting for user/L0 confirmation, dependency, authority, budget,
or environment returns `BLOCKED`; it is not an invalid brief. The validator
must not infer or silently rewrite missing or conflicting values.

### 1. First task creation: Task Understanding

Before invoking the source-backed creation surface, ordinary dialogue must
present a Task Understanding containing all of these fields:

- execution mode: `DIRECT`, `FLAT`, or `HIERARCHICAL`;
- `brief_role`, `work_type`, and `assigned_level` as independent fields;
- objective and deliverable;
- `IN_SCOPE` and `OUT_OF_SCOPE`/non-goals;
- behavior that must remain unchanged;
- observable acceptance and stop condition;
- dependencies and execution order;
- authorized roots and targets (including repository, path, branch, and
  worktree when applicable);
- actor, authorizer, and authority boundary;
- risks and irreversible effects;
- environment and credential boundary (credential file location only, never a
  secret value);
- time, iteration, leaf, and review-round budget; and
- proposed L1 tracks with their dependency gates.

Run a convergence lint over that dialogue before asking for confirmation. The
lint must identify undefined terms, unresolved pronouns, vague verbs, missing
scope/path/branch/environment, unclear authorizer, unobservable acceptance,
unclear dependency order, unbounded risk or irreversibility, credential gaps,
unbounded goals or infinite retries, conflicting constraints, and incomplete
L0/L1/L2 grant fields. Wording improvements are non-blocking suggestions;
questions are blocking only when an answer can change semantics, scope, safety,
authorization, or an irreversible result.

If blocking uncertainty remains, ordinary dialogue must list the questions,
the current understanding, what each answer changes, and the smallest safe
recommended options, then state exactly `INTAKE_PENDING_CONFIRMATION`. No task
directory, task contract, dispatch, child task, or runtime fact may be created
or written before confirmation. Refusal, timeout, or no answer is `BLOCKED`,
not permission to choose a high-impact default. Clarification is bounded by the
finite round/time/iteration budget stated in the understanding; at the bound,
handoff the unresolved blocker and stop.

If no blocking uncertainty remains, show the understanding summary and the
literal sentence: `No blocking ambiguity remains in the current understanding.`
The dialogue outcome is `AWAITING_USER_CONFIRMATION` by default. An explicit
user confirmation is still required before task creation. A confirmation binds
only to the exact understanding/proposal then shown; any user modification,
new constraint, or changed target invalidates it and requires a fresh lint and
fresh confirmation. A suggestion that does not change semantics may be marked
non-blocking, but it must not be silently promoted to a requirement.
When a confirmation no longer matches the shown text, report
`STALE_CONFIRMATION` and do not dispatch or create anything until the changed
proposal has passed a fresh lint and confirmation.

### 2. L0→L1: dispatch preflight

Before any yolo/delegate call, each proposed L1 grant must pass the same
ordinary-dialogue lint and confirmation boundary. The proposal must explicitly
contain the complete fields required by `hierarchical-delegate`:

```text
Goal:
execution_mode:
brief_role:
work_type:
assigned_level:
IN_SCOPE:
OUT_OF_SCOPE:
allowed paths/repos:
DONE_WHEN:
evidence required:
max duration/leaf bound:
max L2 leaf duration:      # default <= 5 minutes unless the brief states an explicit purpose
max iterations/calls:
L1 direct leaf list/count:
handoff path:
authority:
side effects:
identity:
```

`max duration/leaf bound` is not satisfied by a leaf count alone. It must state
the maximum duration for each direct L2 leaf, the maximum iterations/calls for
the L1 grant and its leaves, and the complete direct L2 leaf list and count.
The default maximum duration of an L2 leaf is 5 minutes or less, unless the
brief explicitly states the purpose requiring a longer bound. Exceeding any
one of these budgets requires a handoff or `BLOCKED` disposition; the L1 may
not expand scope or retry indefinitely. If any required field is missing or
ambiguous, the proposal returns to ordinary dialogue with L0/the user for
confirmation, and dispatch is forbidden until that confirmation is obtained.

The exact repository/path/branch/worktree and copy-pasteable start and
acceptance commands belong in the proposal when they are known; missing or
ambiguous facts are not inferred. A missing field, unresolved ambiguity,
unclear authorizer, unsafe side effect, missing credential boundary, or
unobservable `DONE_WHEN` returns the proposal to ordinary dialogue for
confirmation and blocks dispatch. Multiple independent L1 proposals may be
shown in one ordinary message; no interaction card/form is implied.

### 3. L1→L2: child proposal gate

Before an L1 creates or dispatches an L2 child, the complete child proposal(s)
must be returned to L0/the user in ordinary dialogue for confirmation. Each
child uses the same grant fields above and additionally names its single
verifiable deliverable, direct parent, dependency gate, leaf time/iteration
bound, file boundary, side-effect boundary, and evidence/readback command.
Independent children may be listed together in one ordinary message, but no
child task, worker, or child runtime fact may exist before confirmation. If the
user changes any proposal, prior confirmation is stale; rerun the lint for the
changed set and require fresh confirmation for all affected children. L1 must
not reinterpret the change as an automatic steer or broaden another grant; the
observable disposition is `STALE_CONFIRMATION` until the changed proposals are
confirmed.

### 4. Entry-point and evidence boundary matrix

The following is the verified minimum, not an expanded runtime claim:

| Entry point | Verified source-backed fact | State/event/evidence boundary | Unverified surface |
|---|---|---|---|
| first task creation | task-framework names the guarded `bootstrap` operation; the Phase 3 CLI/service source exposes `bootstrap` and creates the initial canonical task | `bootstrap` binds the canonical contract and records `CREATED` plus a bootstrap receipt; guarded projection and readback remain required | the dialogue gate itself has no runtime writer; legacy creation routes and post-create side effects remain `PENDING`/`UNKNOWN` unless separately cited |
| L0→L1 | `hierarchical-delegate` names `run_l0`/`delegate_l1_track`; the delivery wrapper routes to the L1 orchestration stage | the grant, dependency validation, bounded L1 handoff, and verifiable evidence are required by the authority; no reviewed source establishes a task-framework runtime event/receipt for an L1 dispatch | exact yolo/delegate API, child-task creation command, persisted L1 state, and runtime receipt are `UNKNOWN`/`PENDING`/`NOT_IMPLEMENTED`; do not invent them |
| L1→L2 | `hierarchical-delegate` names `run_l1_track`/`delegate_l2_leaf`; the delivery wrapper routes to L2 leaf dispatch | direct-child grant, dependency gate, leaf output, and L2 evidence return to L1 are required; L1 validates and hands compact status to L0 | exact child creation/writer API, persisted child state, and runtime receipt/readback are `UNKNOWN`/`PENDING`/`NOT_IMPLEMENTED`; do not claim a child exists from a proposal |

The first row connects to canonical `task-contract.yaml`, event replay,
receipt/evidence, projections, and readback only after the user gate passes.
The latter rows connect one-way to the existing delegation/pipeline and
task-framework authorities; a grant, conversation, checklist, or worker
self-report is not a canonical event, receipt, completion record, or review.

### 5. Review, rework, bounded closeout, and blocked handling

Clarification is separate from implementation review. `REWORK_REQUIRED` is a
revision event/receipt when the canonical review contract supports it, not a
long-lived task state and not a reason to reopen the intake gate without a
changed proposal. Review suggestions are not clarification blockers unless
they change the frozen scope, safety, authorization, or acceptance semantics.

At each handoff, record the confirmed understanding, exact scope/non-goals,
remaining blockers, next authorized owner/command, and evidence/readback needed
for closeout. Remediate only in-scope blockers; do not expand architecture,
scope, or retry limits. Closeout is eligible only through the canonical
lifecycle evidence: a dialogue summary, checkbox, clarification document,
proposal, or worker claim cannot establish completion or release. If the user
refuses, times out, or does not answer a blocking question, preserve the
questions and handoff as `BLOCKED` and perform no downstream creation,
dispatch, child, or runtime-fact write.

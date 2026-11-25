# Lifecycle and state machine

Load this reference for creation, continuation, completion, review, TODO, or task-state questions. It is normative documentation of the currently evidenced lifecycle subset plus explicit pending dispositions; it does not define an implementation beyond the registry/schema/CLI/test contract. Ordinary task queries should remain on [SKILL.md](../SKILL.md).

## Guarded lifecycle

The lifecycle starts by resolving the authorized root/target and complete identity, then validating contract bytes, source digest, expected state, schema, target policy, and CAS. A successful operation appends a typed event through the guarded service, persists receipt/evidence, derives projections through the reducer, and reads back bytes/digests/replay coherence. A failed precondition is a structured non-success; it does not become a projection update.

The named W operations and their current event bindings are: `bootstrap` → `CREATED`/bootstrap receipt; canonical `status` and `dispatch` → `DISPATCHED`; `accept` → `ACCEPTED`; `reopen` → `REOPENED`; `continue` → `CREATED` with continuation binding; `abandon` → `ABANDONED`; `execution-record` → `EXECUTION_RECORDED`; `review-record` → `REVIEW_RECORDED`; `revision-request` → `REVISION_REQUESTED`; `final-review` → `FINAL_REVIEW_RECORDED`; and `supersede` → `SUPERSEDED`. `reconcile` is protected delegation, not a `RECONCILE` runtime event: successful forwarding records the actual execution or review event/receipt, and failure is quarantined.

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

# task-requirement-intake reconciliation record

## Scope

- Worktree: `/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/`
- Only edited skill in the original reconciliation lane: `skills/task-requirement-intake/SKILL.md`
- Subsequent gate extension: the same skill was later updated by the task-creation clarification-gate lane; this record is amended below to preserve the two-stage provenance.
- Reconciliation artifact: this file, in the same skill directory
- No task creation, dispatch, remote operation, deployment, commit, push, code/schema/CLI/test/PS change was performed.

## Hash record

Original reconciliation lane:

- Before: `b5c8c029f9e7a43e5b29b2bace00985bb9df7430f6ec9585a82907ef0a24b3b6`
- After: `64352ab159ba848911aeeceea8cc72489f4c6b4d951818e577134d0252764f4b`

Subsequent clarification-gate extension (current final readback):

- Before extension: `64352ab159ba848911aeeceea8cc72489f4c6b4d951818e577134d0252764f4b`
- Current after extension: `1f6cb688f22433936bdaba3c4e02bf07f63989166c6edcf1d8a8a45148d21fd8`
- Hash command: `sha256sum skills/task-requirement-intake/SKILL.md`

## Authority evidence used

- `skills/task-framework/SKILL.md`, sections 2–4, 6–9, and 11: `task-contract.yaml`, immutable STEP BRIEF, append-only events, guarded service, receipts/evidence, reducer projections, Q/W/refusal boundaries, completion eligibility, and projection/checkbox prohibitions.
- `skills/task-framework/references/canonical-runtime-contract.md`, lines 5–23: authority chain, receipt/readback binding, fail-closed conflicts, and projection quality boundary.
- `skills/task-framework/references/lifecycle-and-state-machine.md`, lines 5–35: guarded lifecycle, execution versus review/completion, TASK/TODO projection boundary, Execution Focus, bounded budgets, blocker-only remediation, and finding dispositions.
- `skills/task-framework/references/command-and-legacy-reference.md`, lines 5–39: exposed guarded commands, event/receipt boundaries, refusal surfaces, and legacy projection/writer prohibitions.
- `requirements-discussion-workflow` was read-only checked only for its document-first, `NEEDS_CONFIRMATION`, user-review, and no-guessing boundaries. It was not treated as runtime authority and its unrelated project-specific material was not copied.

## Reconciliation changes

- Recast intake as a requirement clarification and handoff boundary rather than a TODO/runtime lifecycle owner.
- Added an explicit artifact-authority table covering drafts, task contract, STEP BRIEF, events, receipts/evidence, reducer state, and human-facing projections.
- Separated user clarification, task-contract establishment, worker execution, review/acceptance, and closeout/release gates.
- Made automatic task creation/dispatch and document/checklist-based completion explicitly forbidden; guarded command plus receipt/readback is required when separately authorized.
- Added bounded, observable acceptance criteria with non-goals and unchanged behavior.
- Added fail-closed dispositions for `NEEDS_CONFIRMATION`, `UNKNOWN`, `PENDING`, `CONFLICT`, `OUT_OF_SCOPE`, and `FOLLOW_UP`.
- Added the requested Execution Focus route: Problem Kernel, in-scope/non-goals, bounded clarification rounds, no architecture expansion, blocker-only remediation, and handoff/closeout.
- Kept the skill methodological; it makes no runtime, schema, CLI, or test implementation claim.
- Subsequent clarification-gate extension: routed the skill through the canonical ordinary-dialogue Task Understanding, L0→L1, and L1→L2 preflight gate without making intake a runtime authority.

## Verification record

- Read back the complete edited `SKILL.md` after writing.
- `git diff --check -- skills/task-requirement-intake/SKILL.md`: passed with no output.
- Heading/fence/link and old-dangerous-semantics scan: passed; headings are present, fences are balanced (none used), the relative task-framework link resolves, and no legacy intake-runtime writer/dispatch patterns were found.

## Unprocessed follow-up

- `FOLLOW_UP`: remaining suite skills are intentionally not reconciled by this worker; the parent suite workflow must process them one at a time.
- `OUT_OF_SCOPE`: runtime/schema/CLI/tests, other skills, PS synchronization, remote systems, deployment, and release review.
- `NOT_RUN`: task creation, dispatch, execution, review, acceptance, completion, release, commit, and push.
- This record does not assert suite-wide completion or release PASS.

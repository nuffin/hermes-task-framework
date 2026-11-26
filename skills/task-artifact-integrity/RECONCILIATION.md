# task-artifact-integrity reconciliation audit

Scope: the narrow review-fix boundary contains exactly these three files:

- `skills/task-artifact-integrity/SKILL.md`
- `skills/task-artifact-integrity/references/task-root-relocation.md`
- `skills/task-artifact-integrity/RECONCILIATION.md`

The checked worktree is
`worktrees/task-framework-skill-compaction/`. Existing changes under other
suite skills were observed and left untouched. No PS source, other suite skill,
code, schema, CLI, test, pip, remote, or project state was changed.

## Before/after integrity

The following SHA-256 values were recorded immediately before this narrow fix:

- `SKILL.md` before: `8ad4dc346b553422d7149a30aa32760167d22787e89c264c860c6d76eec57209`
- `task-root-relocation.md` before: `c80a1ea2d5fa0e233e15074b394e6f923e25cc89a9ca2ade4ccb88caca7449b2`
- `RECONCILIATION.md` before: `0498a2fa5ac8f8225a49c69fdcfb56a72ef51743d5f5119bbee1317ff9c071e6`
- `SKILL.md` after: `fcb3de2cea01b738a34915082bb12ce8a79a47b83df36593a9fba83a5922af75`
- `task-root-relocation.md` after: `3c61aaeb0f0f6515c98abc01cf321923af14c11af4f211cabfbfdb0393c38d17`
- `RECONCILIATION.md` after: not self-recorded (self-referential hash)

## Authority evidence reviewed

The task-framework lifecycle reference was read and provides the exact finding
taxonomy:

- `IN_SCOPE_BLOCKER`
- `IN_SCOPE_SHOULD_FIX`
- `FOLLOW_UP`
- `OUT_OF_SCOPE`
- `UNKNOWN`

The task-framework authority boundary, canonical runtime contract, receipt and
evidence binding, CAS, projection, event, and digest/readback requirements
were used as the evidence boundary. This narrow fix does not claim a
suite-wide genericity audit; no such audit was executed here.

## Blockers addressed

1. `references/task-root-relocation.md` is now a diagnostic-only and guarded-
   plan reference. It checks root/path, identity, scope, CAS, source, event,
   projection, reference, and digest evidence, records conflicts, and emits
   `PASS`, `PENDING`, `UNKNOWN`, `NOT_IMPLEMENTED`, or structured refusal
   dispositions. It does not authorize direct repair, reference rewriting,
   index regeneration, source deletion, or filesystem move/copy/remove/rename/
   overwrite operations. Actual mutation is conditional on an evidenced,
   explicitly authorized canonical guarded service with CAS, journal/recovery,
   event/receipt/evidence, projection, and byte/digest/replay/readback
   contracts.
2. `SKILL.md` now lists all five lifecycle finding dispositions and states that
   `OUT_OF_SCOPE` does not trigger current remediation.

The relocation/integrity acceptance boundary explicitly remains below task
completion, acceptance, readiness, release, and lifecycle transition claims.

## Verification performed

- Target files were read before editing and after editing.
- The relocation reference was rewritten rather than retaining the prior
  imperative checklist/record sequence.
- The old claim that the imperative relocation sequence was absent was removed
  from this reconciliation and replaced with the actual diagnostic-only change
  record.
- The target heading, fenced-block, relative-link, taxonomy, and dangerous-
  operation scans plus `git diff --check` are recorded after the final edit.
- No relocation, deletion, reset, cleanup, guarded service, database, remote,
  commit, or push operation was executed.
- This artifact does not claim review PASS; it records only the narrow blocker
  fix and its bounded validation evidence.

## Unprocessed follow-up

- Other unprocessed skills, processed skills, PS source, and external/shared
  state remain outside this reconciliation scope.
- Suite-wide reconciliation and any release review gate are not claimed here.
- Runtime implementation/test changes and any exact guarded relocation or
  deletion operation remain governed by task-framework evidence and require a
  separately authorized bounded task.

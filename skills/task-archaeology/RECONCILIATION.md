# task-archaeology reconciliation record

Scope: `skills/task-archaeology/SKILL.md` only in the task-framework-skill-compaction worktree.

## Hash record

- Before: `bcbc43ed808e27ba9f14fd1f99cb7ca2cdec45c8e0c01225b613dfbcccea5b99`
- After: `0241d0d2738101fa2e8f8200d7062ce86cfa7beb13d3e0814ebde2feab78a9a7`
- Hash command: `sha256sum skills/task-archaeology/SKILL.md`

## Authority evidence consulted

- `skills/task-framework/SKILL.md`: canonical ownership is contract + immutable BRIEF + append-only accepted events; reducer replay, receipts/evidence, and readback govern state claims; projections are not fact sources; completion-check is eligibility, not success.
- `skills/task-framework/references/canonical-runtime-contract.md`: authority chain, receipt/readback binding, fail-closed behavior, and projection conflict rules.
- `skills/task-framework/references/lifecycle-and-state-machine.md`: completion/final-review binding, continuation boundaries, and Execution Focus/convergence rules.
- `skills/task-framework/references/task-directory-layout.md`: authorized root/path boundary and projection treatment.
- `skills/task-framework/references/command-and-legacy-reference.md`: read-only command boundaries and refusal of legacy writers.
- `skills/task-artifact-integrity/SKILL.md`: read-only artifact/evidence integrity, identity/digest checks, and no mutation/acceptance authority.
- `skills/task-context-storage/SKILL.md`: context files support understanding but cannot override runtime authority or manufacture lifecycle claims.

## Reconciliation summary

- Preserved the archaeology responsibility for reconstructing context and execution timelines from task artifacts, events, receipts, evidence, Git history, and session traces.
- Added explicit evidence priority, conflict preservation, claim dispositions, bounded evidence windows, fail-closed/quarantine handling, dirty-WIP handling, and identity/epoch/attempt mismatch handling.
- Explicitly prohibited canonical state writes, repair/reindex/migration, projection repair, Git/history mutation, artifact deletion/movement, and completion/acceptance inference.
- Added the requested Execution Focus: Problem Kernel, bounded evidence window, no scope expansion, blocker-only follow-up, and handoff/closeout.
- Kept task-framework implementation details routed to its references rather than copying the framework.

## Verification record

- `git diff --check -- skills/task-archaeology/SKILL.md`: passed.
- `audit-genericity.py --strict`: `RESULT: PASS` (`Reusability: generic`).
- Frontmatter, heading, fence, link, and dangerous-semantics scans: performed after readback; no blocking finding.
- No repair, reindex, migration, Git mutation, remote action, deploy, commit, or push performed.

## Unprocessed follow-up

- Other skills in the suite remain unprocessed by this serial reconciliation pass.
- No suite-wide completion claim or release review PASS is made here.
- Any later repair/reindex/migration or lifecycle decision remains a separately authorized guarded-service task with receipt and readback.

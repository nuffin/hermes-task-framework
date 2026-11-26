# Reconciliation Record: task-timestamp-convention

## Scope

- Target: `skills/task-timestamp-convention/SKILL.md`
- Worktree: `worktrees/task-framework-skill-compaction/`
- Allowed changes: the target skill and this same-directory reconciliation record only.
- No runtime, schema, CLI, test, PS, remote, deploy, commit, push, migration, reindex, or time-modification operation was performed.

## Hashes

- Before edit SHA-256: `6de8d003d031d6710711cc62d329a890629d6cf9a05fe61956238d0a5051dce9` — `skills/task-timestamp-convention/SKILL.md`
- After edit SHA-256: `8759eb054fc0a7f3cb12984c44776822ff187f7511642729fa1c85d212e13d07` — `skills/task-timestamp-convention/SKILL.md`

## Authority evidence

Read-only authority references used for reconciliation:

- `skills/task-framework/references/canonical-runtime-contract.md`: contract, accepted event log, reducer projections, receipt/evidence/readback, and fail-closed conflict boundary.
- `skills/task-framework/references/lifecycle-and-state-machine.md`: event bindings, epoch/attempt/review semantics, completion/readback boundary, projection status, and Execution Focus/Convergence.
- `skills/task-framework/references/task-directory-layout.md`: task path/layout and projection boundary.
- `skills/task-framework/references/command-and-legacy-reference.md`: command/result/receipt boundary and legacy-writer distinction.
- `skills/task-framework/SKILL.md`: parent task-framework scope and container/tooling model.

The edited skill now states that timestamp convention owns representation,
parsing, display, and comparability only. Canonical event ordering, epoch,
attempt, receipt, and readback remain task-framework contract/evidence concerns.
It distinguishes instant, observed/occurred/recorded/received/receipt time,
wall-clock, monotonic duration, filesystem mtime, and Git commit time; keeps
filename/date conventions; and fails closed or preserves `UNKNOWN`/`PENDING`
on unresolved timezone, parse, skew, reversal, duplicate, or conflict cases.

## Verification

- `git diff --check -- skills/task-timestamp-convention/SKILL.md`: PASS.
- Target readback after write: PASS; 188 lines, frontmatter retained.
- Heading scan: PASS; required scope, vocabulary, representation, projection,
  and Execution Focus headings are present.
- Fence scan: PASS; six fenced-marker lines form three balanced code fences.
- Link scan: PASS; all five relative task-framework links resolve in the
  worktree. This is documentation-level verification and does not promote
  those references over implementation/schema authority.
- Old-dangerous-semantic scan: PASS; no positive claim makes filename time,
  wall-clock time, filesystem mtime, or Git commit time canonical or proof of
  ordering/completion/acceptance/release. Negative boundary statements are
  intentionally retained.
- Targeted status scan: PASS; the target is modified and this
  `RECONCILIATION.md` is the only new file in the target skill directory.

## Unprocessed follow-up

- Other suite skills remain unprocessed and were not modified.
- No suite-wide reconciliation completion or release review PASS is claimed.
- Any future implementation/schema/CLI/test change, if required by canonical
  evidence, is outside this documentation-only reconciliation and needs its
  own authorized scope.

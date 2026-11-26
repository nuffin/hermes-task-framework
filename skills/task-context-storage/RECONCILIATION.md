# task-context-storage reconciliation record

Scope: reconcile only `skills/task-context-storage/SKILL.md` in the task-framework compaction worktree. No runtime, schema, CLI, test, PS, remote, deploy, commit, or push operation was performed.

## Hashes

- Before: `7f1aa64bd5619312d66e99c5bbd0350137efba5a603b2be9fe089986393a3c6c`
- After: `8245689ebc6c1426fa12ad84e5140e6198824190198d58f1757645b534bc0980`

## Authority evidence read

- `skills/task-framework/SKILL.md`, §§2, 4, 5, 8: contract/BRIEF/events/reducer/receipts-evidence are canonical; human-facing files are projections; direct legacy writers and projection edits are prohibited; scope follows the authorized root.
- `skills/task-framework/references/canonical-runtime-contract.md`, §§Authority chain, Receipt and recovery boundary, Projection and quality boundary: accepted events, reducer replay, receipt/readback, and fail-closed conflicts own runtime truth.
- `skills/task-framework/references/lifecycle-and-state-machine.md`, §§Guarded lifecycle, TASK/TODO/listing, Execution Focus and Convergence: state changes require guarded events and evidence; TASK/checklists and context files do not complete work; scope and follow-up remain bounded.
- `skills/task-framework/references/task-memory-and-subtasks.md`, §Memory and changelog boundary: MEMORY/CHANGELOG are context/projections and cannot override replayed facts or establish completion.
- `skills/compact-directory-memory/SKILL.md`, §§Scope and ownership boundary, Context pair, Read protocol, Write protocol: this skill supplies context format/hierarchy while task-framework retains lifecycle authority.

## Verification evidence

- `git diff --check -- skills/task-context-storage/SKILL.md`: passed with no output.
- The revised skill explicitly separates placement/retention/routing from runtime authority, keeps stable-fact versus chronological-history routing, blocks runtime status claims in `MEMORY.md`, preserves projection/context boundaries, requires authorized-root resolution for cross-session reads, and adds bounded Execution Focus guidance.

## Unprocessed follow-up

- Other suite skills and any runtime/code/schema/CLI/test implementation remain unprocessed by this single-skill reconciliation. This record does not assert suite completion or a release-review PASS.

# task-root-git-operations reconciliation audit

Scope: `skills/task-root-git-operations/SKILL.md` only.

The audited worktree basename is `task-framework-skill-compaction`; this is
the worktree path audited. No other file is in scope.

## Audit conclusion

The skill preserves its Git-specific responsibilities: shared-root partitioning,
dirty-worktree protection, isolated worktrees, branch/rebase/merge/cherry-pick
safety, conflict-marker handling, exact-path commits, and explicit push
authorization. It does not authorize destructive cleanup of a shared root.

A real semantic omission was found: the skill did not explicitly distinguish Git
`reset --hard`/`clean`/stash/rebase/merge/cherry-pick from task-framework
lifecycle `reset`, cleanup, projection/state mutation, or canonical
event/receipt/readback. The target SKILL.md now states that boundary and
explicitly preserves TASK/MEMORY/CHANGELOG/runtime/INDEX, evidence, and dirty
WIP. It also states that Git history/ref state cannot establish task completion or
acceptance, that release additionally requires task-framework
acceptance/evidence/readback plus an independent authorized release flow, and
that recovery is bounded with no infinite retry or scope expansion.

The task-framework canonical runtime, lifecycle, and command references were
read for this comparison. Writer/lock source inspection was not necessary for
this documentation-only boundary check. No schema, pipeline, CLI, test, PS,
remote, or release state was changed.

## Verification performed

- Frontmatter starts and closes correctly; the target has one H1 and balanced
  fenced blocks.
- Heading/fence/link scan found the expected headings, fenced blocks, and the
  three relative task-framework links; all referenced files were read and exist.
- The semantic scan found the required Git recovery terms and the explicit
  lifecycle/release boundary terms, including scope, artifact preservation,
  event/receipt/readback, completion/acceptance/release, bounded iterations,
  elapsed time, review rounds, no-infinite-retry, no-scope-expansion,
  handoff/blocked handling, and user-authorized follow-up.
- `git diff --check -- skills/task-root-git-operations/SKILL.md
  skills/task-root-git-operations/RECONCILIATION.md` passed.
- The scoped status check shows only the target SKILL.md modified and this
  reconciliation artifact untracked; pre-existing changes elsewhere in the
  worktree were left untouched.
- No reset, clean, stash, rebase, merge, push, deploy, or commit was executed.

# Upgrading `task-framework`

This document describes a local, fast-forward-only upgrade from an older clean
checkout (including `main`) to a completed feature or release commit. The
upgrade helper is deliberately conservative: its default planning mode does
not change either worktree.

## Preconditions

- The source must be a **clean, non-bare worktree** of this repository. A task
  worktree may be used as the source, but only after the work has been tested,
  reviewed, and committed. Do not treat uncommitted task-worktree WIP as a
  release source.
- The source and target must be different, clean, non-bare worktrees in the same
  Git repository. Both must have a checked-out local branch; the source branch
  and target branch must resolve to commits. A detached source or target is
  refused rather than guessed or repaired.
- The target branch's `HEAD` must be an ancestor of the source `HEAD`. A
  divergent or source-behind target is reported as `non-fast-forward` and is
  refused. The helper never rebases, resets, force-updates, pulls, fetches, or
  resolves divergence for you.
- Git identity is not configured automatically. A fast-forward does not need a
  new commit, but repository policy and your normal Git setup still apply.

The helper only reads the `skills/task-framework` tree for its digest. It does
not read or copy secrets, ignored files, credentials, databases, deployment
state, or remote state.

## Command

Run the executable directly or through Python:

```text
skills/task-framework/scripts/upgrade_task_framework.py \
  --source-worktree /absolute/path/to/clean-source \
  --target-repo /absolute/path/to/clean-target \
  --task-root /absolute/path/to/task-root \
  <preflight|manifest|dry-run|apply|verify>
```

`--task-root` is recorded in JSON and must be an existing directory. The
source and target options should be absolute paths. The helper does not push,
pull, fetch, deploy, restart services, modify a database, or configure Git
identity. If the subcommand is omitted, it defaults to `dry-run`; `apply` must
be named explicitly.

## Required sequence

Use this order, stopping on any non-zero result:

1. **Preflight** — validate repository shape, same-repository worktrees,
   branch/ref resolution, clean status, and fast-forward relation.
2. **Manifest/digest** — inspect the JSON source/target commits, branches,
   paths, dirty status, `HEAD` relation, and the tracked
   `skills/task-framework` tree manifest/digest.
3. **Dry-run** — review the complete local plan and diff statistics. This is
   the default safety boundary; it writes neither worktree nor branch state.
4. **User confirmation** — a human reviews the source commit, target branch,
   diff statistics, and plan before authorizing a local update.
5. **Apply** — invoke `apply` explicitly. It runs preflight again, creates a
   readable, non-overwriting local backup ref and backup manifest, then uses
   only a fast-forward merge on the checked-out target branch.
6. **Readback** — run `verify`; it rereads target branch/HEAD/status and the
   skill-tree digest and requires them to match the source.
7. **Rollback/restore if needed** — stop if readback fails. Use the recorded
   backup ref and its printed restore command only after investigating the
   failure; restore is a controlled local Git operation and is not performed
   automatically by this helper.

Example read-only review:

```bash
python3 skills/task-framework/scripts/upgrade_task_framework.py \
  --source-worktree /path/to/repository/worktrees/release \
  --target-repo /path/to/repository \
  --task-root /path/to/tasks preflight

python3 skills/task-framework/scripts/upgrade_task_framework.py \
  --source-worktree /path/to/repository/worktrees/release \
  --target-repo /path/to/repository \
  --task-root /path/to/tasks manifest

python3 skills/task-framework/scripts/upgrade_task_framework.py \
  --source-worktree /path/to/repository/worktrees/release \
  --target-repo /path/to/repository \
  --task-root /path/to/tasks dry-run
```

The JSON `plan.allowed` field must be `true`, and the plan must show the
expected source commit and target branch, before asking the user to approve an
apply. A `false` plan is a hard stop, not a prompt to repair the repository.

After explicit approval:

```bash
python3 skills/task-framework/scripts/upgrade_task_framework.py \
  --source-worktree /path/to/repository/worktrees/release \
  --target-repo /path/to/repository \
  --task-root /path/to/tasks apply

python3 skills/task-framework/scripts/upgrade_task_framework.py \
  --source-worktree /path/to/repository/worktrees/release \
  --target-repo /path/to/repository \
  --task-root /path/to/tasks verify
```

## Backup and restore

Before changing the target, `apply` creates a unique local ref under
`refs/backup/task-framework-upgrade/` pointing to the target's old commit and
writes a non-overwriting JSON backup manifest under the target repository's
Git data directory. The manifest records the target branch, old commit, source
commit requested, backup ref, and a restore command. The helper never deletes
an existing backup and never writes a remote ref.

Do not restore a dirty target. First preserve or discard local changes through
your normal reviewed procedure, then inspect the backup manifest and verify the
ref still resolves. A restore command has the shape:

```bash
git -C /path/to/target update-ref refs/heads/<target-branch> \
  refs/backup/task-framework-upgrade/<backup-name> <source-commit>
```

The final argument is the expected current value; retain it so an unexpected
concurrent change fails rather than being overwritten. Re-check the target
worktree and run `verify` against the intended source after any restoration.

## Failure behavior and boundaries

The helper exits non-zero and reports JSON error details for dirty source or
target worktrees, wrong repository, same worktree, bare repository, detached
or missing branch ref, non-fast-forward relation, Git command failure, or
source/target tree digest mismatch. It is fail-closed: it does not guess a
branch, rebase, reset, force-update, stash, clean, overwrite a backup, or
continue after a failed readback.

`preflight`, `manifest`, `dry-run`, and `verify` are read-only with respect to
repository state. `apply` is the only command that may update the target, and
only with an explicit `--apply` equivalent—the subcommand itself is the
authorization. Review the emitted JSON and the backup manifest as evidence of
what was checked. No remote, secret, ignored-file, deployment, service, or
runtime operation is part of this flow.

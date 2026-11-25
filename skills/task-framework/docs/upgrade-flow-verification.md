# Upgrade-flow verification

Date of this run: 2026-11-25. This record reports read-only validation only; it
does not claim that an upgrade was applied or that the deliverable is a final
release.

## Scope and fixtures

- Script under test:
  `/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/skills/task-framework/scripts/upgrade_task_framework.py`
- Task worktree:
  `/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction`
- Clean source:
  `/home/hauzer/studio/hermes/projects/hermes-task-framework`, branch `main`,
  commit `89eeef53bd5676d54bd792d63658d356c89a7763`.
- Temporary validation worktrees were created from `main` in the task root and
  were removed after testing. Their branches were
  `upgrade-validation-dirty-source-20261125`,
  `upgrade-validation-dirty-target-20261125`, and
  `upgrade-validation-clean-target-20261125`.
- The task worktree had pre-existing unrelated WIP; it was not used as the
  release source and was not cleaned or otherwise modified by validation.
- The complete command/output log is outside the repository at
  `/home/hauzer/.hermes/profiles/smart-health-care/cache/scratch/upgrade-flow-live-20261125.log`.

## Static and CLI checks

Each command was run from the task worktree. Observed exit codes:

| Check | Exact command | Exit |
|---|---|---:|
| Help | `python3 skills/task-framework/scripts/upgrade_task_framework.py --help` | 0 |
| Python compile | `python3 -m py_compile skills/task-framework/scripts/upgrade_task_framework.py` | 0 |
| Targeted Ruff | `ruff check skills/task-framework/scripts/upgrade_task_framework.py` (`All checks passed!`) | 0 |
| Whitespace | `git diff --check -- skills/task-framework/scripts/upgrade_task_framework.py skills/task-framework/docs/UPGRADE.md skills/task-framework/docs/upgrade-flow-verification.md` | 0 |

The help output exposes the five subcommands `preflight`, `manifest`,
`dry-run`, `apply`, and `verify`; `--target-repo` is required and the default
when no subcommand is supplied is implemented as `dry-run`.

## Read-only behavior checks

The following commands were executed by the validation harness
`python3 /home/hauzer/.hermes/profiles/smart-health-care/cache/scratch/upgrade_validation_20261125.py` (harness exit **0**). Every helper stdout was JSON-decoded by the harness.

### Dirty worktrees fail closed

| Case | Exact command | Exit | Observed JSON error |
|---|---|---:|---|
| Dirty source | `python3 /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/skills/task-framework/scripts/upgrade_task_framework.py --source-worktree /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/validation-dirty-source --target-repo /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/validation-dirty-target --task-root /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f preflight` | 2 | `dirty-source` |
| Dirty target | `python3 /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/skills/task-framework/scripts/upgrade_task_framework.py --source-worktree /home/hauzer/studio/hermes/projects/hermes-task-framework --target-repo /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/validation-dirty-target --task-root /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f preflight` | 2 | `dirty-target` |

The dirty fixtures used only untracked files in the temporary worktrees. No
source or target repair was attempted.

### Clean source and temporary target

The clean target was
`/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/validation-target`,
checked out on `upgrade-validation-clean-target-20261125`, at the same commit
as the source. Exact helper commands and results:

| Boundary | Exact command suffix | Exit | Result |
|---|---|---:|---|
| Preflight | `... --task-root /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f preflight` | 0 | `ok: true`; clean source/target; relation `equal`; skill-tree digest equal |
| Manifest | `... --task-root /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f manifest` | 0 | JSON manifest emitted and decoded; zero files/commits in diff |
| Omitted subcommand | `... --task-root /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f` | 0 | Default dry-run; `plan.allowed: true` |
| Dry-run | `... --task-root /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f dry-run` | 0 | `plan.allowed: true`; no remote operations; zero diff |
| Verify | `... --task-root /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f verify` | 0 | `verified: true`; target commit and skill-tree digest equal source |

In the table, `...` is exactly the common prefix below (the full expanded
commands are retained in the external live log):

```text
python3 /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/skills/task-framework/scripts/upgrade_task_framework.py --source-worktree /home/hauzer/studio/hermes/projects/hermes-task-framework --target-repo /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/validation-target
```

The harness recorded the target `HEAD` as
`89eeef53bd5676d54bd792d63658d356c89a7763` before and after the successful
read-only commands, and recorded target status unchanged (clean). No backup
ref changed.

## Cleanup evidence

The harness recorded exit **0** for each temporary `git worktree remove
--force` and `git branch -D` command. It then verified:

- temporary paths absent: **true**;
- temporary branches absent: **true** (the expected `show-ref` absence checks
  returned exit **1**);
- `refs/backup/task-framework-upgrade/` unchanged: **true**;
- old-main status and its pre-existing worktree list remained unchanged.

## Apply and remote status

- `apply`: **NOT_RUN**. No target branch update, backup ref, or backup manifest
  was created by this validation.
- Remote operations (`push`, `pull`, `fetch`): **NOT_RUN**.
- Commit, deploy, service restart, database, and secret operations:
  **NOT_RUN**.

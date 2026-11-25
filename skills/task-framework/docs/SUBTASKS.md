# Nested subtasks

`manage_task.py create <name> --parent <task>` creates a first-class child at
`<parent>/subtasks/<timestamp>.<name>-<hash6>/`. The parent must already exist;
children cannot create further children. The generated metadata contains
`parent_hash`, `parent_path`, `is_subtask`, and `depth`.

```bash
python3 scripts/manage_task.py create diagnostics --parent 6cff1e --desc "Bounded diagnostic work"
python3 scripts/manage_task.py list                         # roots only
python3 scripts/task_api.py describe <child-hash>             # parent + children
python3 scripts/manage_task.py view <parent-hash>             # includes child paths
python3 scripts/manage_task.py status <child-hash> active      # guarded state event
python3 scripts/manage_task.py reset <child-hash>              # legacy refusal unless an explicit plan exists
python3 scripts/manage_task.py reindex                        # Q-mode read-only traversal
```

Root list and root projections intentionally exclude nested children as
independent tasks. The legacy `TASKS.md` writer is not invoked; child
relationships are read from canonical metadata/events and may be materialized
only by an explicit guarded projection write. `reindex` is Q-mode only and
never backfills, moves, deletes, or rewrites legacy directories. Mutations go
through the guarded Phase 3 service and its typed write-set. `input/` is never
copied into output or removed by reset; a legacy reset request is a structured
refusal until an explicit mutation contract exists.

`TASKS.md` is retained only as a real legacy human-index baseline. It is not
created or refreshed by bootstrap, status, reset, or Q-mode reindex, and it is
never a source of task state. The legacy `manage_task.py status`, `reset`, and
`reindex` entrypoints therefore either forward to the canonical Phase 3 query/
event surface or return `error-result/v1` with a zero write-set and no
projection mutation.

The canonical source is the task contract plus immutable step BRIEF bytes;
runtime events, receipts, state, and INDEX are checked projections. A status
or completion update must not rewrite `runtime/steps/<id>/BRIEF.yaml`. Repair
and reindex Q/check/fill-plan/dry-run commands are read-only; apply and W-mode
remain `NOT_IMPLEMENTED` and must be rejected without a write-set.

A child is valid only while its real path is below the exact parent's
`subtasks/` directory. Do not hand-edit metadata or move child directories.

## TODO routing

The lifecycle owner is `task-requirement-intake`; the optional nested-child
procedure is `task-nested-subtask-lifecycle`.

Requirements discovered while executing a parent belong in its `TASK.md` `## TODO` table first. At intake, post-flight, or a phase transition, classify each row as `continuous` (append/refine the parent's Checklist), `nested` (create a child with `--parent`), or `top-level` (create an independent task). Record the resulting checklist phase or task path in the outcome column and mark the row `decomposed` or `routed`. Only explicit `cancelled` or `blocked` outcomes may close a TODO; an open row is unresolved.

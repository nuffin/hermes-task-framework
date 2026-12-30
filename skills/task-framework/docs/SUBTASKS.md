# Nested subtasks

The canonical reusable operation is `child-create`. It accepts one canonical
parent identity, the expected parent epoch/revision CAS snapshot, and a complete
child contract. The default request creates a first-level child at
`<parent>/subtasks/YYYYmmdd-HHMMSS.<task_id>-<hash6>/` (1.7.0: the same
`phase2.runtime.task_directory_name` rule as a top-level task — local wall clock
at creation, then the task id, then `parent_link_id[-6:]`; the directory name is
a projection and identity is read from the contract, never from the name); every
deeper level is the same operation and the same direct `parent/subtasks`
containment rule.

Write the request's `request_id` as `req-<short-name>-<YYYYmmdd-HHMMSS>`: the time part always reaches the seconds and is never the date alone. Reason: a date-only id shows no order, and several requests on the same day cannot be told apart; the same holds for every timestamp written into a document, a file name, or a record — year, month, day, hour, minute, and second.

A computed depth greater than one requires an explicit current confirmation or
authorization marker in the exact request. Without that marker the operation
fails closed with zero canonical writes. There is no separate grandchild
operation and no implicit depth cap once the marker is valid.

The canonical parent contract, child contract, immutable `CHILD_CREATED` event,
child `CREATED` event, dedicated `child-create` receipt, and cross-tree digest
readback prove the relation. `TASK.md`, `metadata`, `INDEX`, manifests, and
other listings are projections/navigation only. Symlinked roots, `subtasks/`
directories, ancestors, destinations, and path escapes are rejected.

Compatibility-only behavior: `manage_task.py create <name> --parent <task>` may
still create an older direct child tree with legacy metadata. It is not the
canonical writer and must not be used to claim a `CHILD_CREATED` relation.
Legacy fields such as `parent_hash`, `parent_path`, `is_subtask`, and `depth` are
compatibility metadata only. The canonical CLI/API spelling is the registry's
`child-create` operation for a new task. For an existing canonical task, run
`reparent-check` and then `child-adopt`, `child-move`, `child-promote` or
`task-relocate` with the matching request. Do not create a second copy of the
child contract. The framework computes new bindings and updates every descendant
whose depth or parent path changed. Existing `.hermes-task.json` projections
retain unrelated fields and reflect the current parent. A promotion removes the
old parent hash/path and sets `is_subtask` false and `depth` zero. A verified
child in a `task_api.py describe` parent view carries `canonical: true`.

The live edge is determined by replaying creation, attachment and detachment,
not by looking for any historical `CHILD_CREATED`. Keep the directory name and
`ref:<hash6>` intact. For count and depth permissions, recovery and independent
reference changes see [migration and archive](../references/migration-and-archive.md).

```bash
python3 skills/task-framework/scripts/cli.py --root <parent-root> child-create <request.json>
python3 scripts/task_api.py describe <parent-task-id>             # canonical readback
python3 scripts/manage_task.py list                               # roots only
python3 scripts/manage_task.py view <parent-hash>                 # compatibility view
```

Root list and root projections intentionally exclude nested children as
independent tasks. Canonical mutations go through the guarded Phase 3 service
and its typed write-set. `input/` is never copied into output or removed by a
reset. The legacy `TASKS.md` writer is not invoked by canonical child-create.

`TASKS.md` is retained only as a real legacy human-index baseline. It is not
created or refreshed by bootstrap, status, reset, or Q-mode reindex, and it is
never a source of task state. Legacy entrypoints either forward to the
canonical Phase 3 query/event surface or return `error-result/v1` with a zero
write-set and no projection mutation.

The canonical source is the task contract plus immutable step BRIEF bytes;
runtime events, receipts, state, and INDEX are checked projections. A status or
completion update must not rewrite `runtime/steps/<id>/BRIEF.yaml`. Repair and
reindex Q/check/fill-plan/dry-run commands are read-only; apply and W-mode
remain `NOT_IMPLEMENTED` and must be rejected without a write-set.

A child is valid only while its real path is below the exact parent's
`subtasks/` directory and canonical parent/child readback succeeds. Do not
hand-edit metadata or move child directories.

## TODO routing

The lifecycle owner is `task-requirement-intake`; the optional nested-child
procedure is `task-nested-subtask-lifecycle`.

Requirements discovered while executing a parent belong in its `TASK.md` `## TODO` table first. At intake, post-flight, or a phase transition, classify each row as `continuous` (append/refine the parent's Checklist), `nested` (invoke canonical `child-create`), or `top-level` (create an independent task). A nested request beyond first level must carry the exact current confirmation marker. Record the resulting checklist phase or task path in the outcome column and mark the row `decomposed` or `routed`. Only explicit `cancelled` or `blocked` outcomes may close a TODO; an open row is unresolved.

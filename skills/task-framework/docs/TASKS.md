| # | Task | Description | Created | Status | Pending | Done |
|---|------|-------------|---------|--------|:-------:|:----:|
| 1 | task-framework-skill | 创建 task-framework skill（方法+容器+工具三层） | 2026-06-03 | active | 0 | 3 |

## Canonical command semantics

The table above is a legacy human index only; it is not a task-state authority.
Canonical task state is derived from `task-contract.yaml` and the append-only
`runtime/state/events.jsonl`, with immutable step `BRIEF.yaml` source bytes.
`TASK.md`, `metadata`, `INDEX`, receipts, and runtime state are projections and
are projections and are refreshed only by the guarded Phase 3 pipeline. Legacy status/reset/index
writers refuse with a structured `error-result/v1`; Q-mode check, fill-plan,
dry-run, and reindex never write. `repair-apply` and `reindex-apply` are guarded
W-mode operations that require an exact approved journaled plan; `reindex-apply`
is limited to the canonical INDEX projection write-set.

This file is the preserved real legacy-entrypoint baseline. It may be read for
historical human context, but no Phase 3 command reads its rows as state and no
Q-mode command rewrites it.

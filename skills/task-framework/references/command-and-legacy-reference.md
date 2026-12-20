# Command and legacy reference

Load this reference for command selection, exact parser spelling, Q/W classification, or legacy-wrapper questions. It is an implementation-backed command index; registry and CLI are authoritative, and this document does not turn registry-only entries into exposed commands. Ordinary task work should not load it.

## Exposed and guarded commands

| Command | Mode/status | Event/receipt or result boundary |
|---|---|---|
| `commands`, `contract`, `completion-check`, `describe` | Q/IMPLEMENTED | no event or receipt; coherent readback |
| `repair-dry-run` | Q/IMPLEMENTED | no event or receipt; refusal/readback boundary |
| `repair-check`, `repair-fill-plan` | guarded read-only Q/IMPLEMENTED; CLI available | literal exposed commands; no ordinary state, projection, event, receipt, cache, or temporary-file writes; fill-plan separates inspect-only findings from authorized writes |
| `reindex --mode Q` | Q/IMPLEMENTED | read-only; no migration, index write, cleanup, or cache update |
| `symlink-check` | Q/IMPLEMENTED; read-only | explicit whole-tree link audit (`symlink_policy.audit_task`); no event, receipt, index, cache, or temporary-file writes; lists every in-scope link with in-task / outside / dangling counts; a rejected link answers `PATH_ESCAPE` with exit code 2 on this machine. The audit keeps the stricter historical classification (an absolute link is rejected even when its target lies inside the task), which `describe`, `child-create`, repair, readback, and the write decision let through |
| `repair-apply` | guarded W/IMPLEMENTED; CLI available | exact plan/CAS/identity; canonical projection regeneration, repair receipt/evidence, and post-readback recovery cleanup |
| `reindex-apply` | guarded W/IMPLEMENTED; CLI available | exact plan/CAS/identity; INDEX-only canonical projection regeneration, repair receipt/evidence, and post-readback journal handling |
| `bootstrap` | W/IMPLEMENTED | `CREATED` / bootstrap receipt |
| canonical `status` | W/IMPLEMENTED | `DISPATCHED` / execution receipt |
| `accept` | W/IMPLEMENTED | `ACCEPTED` / completion receipt |
| `reopen` | W/IMPLEMENTED | `REOPENED` / execution receipt |
| `continue` | W/IMPLEMENTED | `CREATED` / bootstrap receipt with continuation binding |
| `abandon` | W/IMPLEMENTED | `ABANDONED` / execution receipt |
| `dispatch` | W/IMPLEMENTED | `DISPATCHED` / dispatch receipt |
| `execution-record` | W/IMPLEMENTED | `EXECUTION_RECORDED` / execution receipt |
| `review-record` | W/IMPLEMENTED | `REVIEW_RECORDED` / review receipt |
| `revision-request` | W/IMPLEMENTED | `REVISION_REQUESTED` / revision-request receipt |
| `final-review` | W/IMPLEMENTED | `FINAL_REVIEW_RECORDED` / final-review receipt |
| `supersede` | W/IMPLEMENTED | `SUPERSEDED` / supersede receipt |
| `reconcile` | protected delegation | no `RECONCILE` event/receipt; success records actual execution/review result, failure is quarantined |

All Q commands above are read-only. For `repair-check` and `repair-fill-plan`, a canonical read/parse/readback failure may write only the controlled `.mutation-journal.json` and `needs_recovery.json` markers; the command returns non-success and later mutation remains blocked until authorized recovery. A fill-plan can authorize only named canonical projections; it never invents files or trusts old projections as facts.

All W operations still require identity, typed target policy where applicable, result binding, CAS, receipt/evidence, and readback. The operation is not successful merely because a parser accepted its name.

## Refusal and registry-only surfaces

`set-extension`, `reset`, and `run` remain registry-only W/`NOT_IMPLEMENTED` refusal surfaces. `repair-apply` and `reindex-apply` are guarded W operations, not direct projection shortcuts: they require an approved exact plan, plan digest/CAS, authorized root/scope, complete actor identity, typed write-set, receipt/evidence, and byte/digest/replay readback.

The literal parser names are `repair-check`, `repair-fill-plan`, `repair-dry-run`, `repair-apply`, and `reindex-apply`. Do not substitute the unverified human-facing spellings `repair --check`, `repair --fill-plan`, `repair --dry-run`, or `repair --apply`.

## Legacy distinction

Canonical Phase 3 `status` is a guarded W transition and must not be rejected as legacy. Do not call the old `scripts/manage_task.py` or another direct legacy status writer. Legacy `status`, `reset`, `update-index`, and legacy `reindex` writer paths are refusal, compatibility, or delegation surfaces, not implicit writers. `TASK.md`, `TASKS.md`, and `INDEX` remain projections/navigation rather than command authority.

Return to [SKILL.md](../SKILL.md), or load [execution-and-runner.md](execution-and-runner.md) for runner/refusal behavior.

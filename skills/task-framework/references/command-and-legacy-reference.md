# Command and legacy reference

Load this reference for command selection, exact parser spelling, Q/W classification, or legacy-wrapper questions. It is an implementation-backed command index; registry and CLI are authoritative, and this document does not turn registry-only entries into exposed commands. Ordinary task work should not load it.

## Exposed and guarded commands

| Command | Mode/status | Event/receipt or result boundary |
|---|---|---|
| `commands`, `contract`, `completion-check`, `describe` | Q/IMPLEMENTED | no event or receipt; coherent readback |
| `repair-dry-run` | Q/IMPLEMENTED | no event or receipt; refusal/readback boundary |
| `repair-check`, `repair-fill-plan` | guarded read-only Q/IMPLEMENTED; CLI available | literal exposed commands; no ordinary state, projection, event, receipt, cache, or temporary-file writes; no apply behavior |
| `reindex --mode Q` | Q/IMPLEMENTED | read-only; no migration, index write, cleanup, or cache update |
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

All Q commands above are read-only. For `repair-check` and `repair-fill-plan`, a canonical read/parse/readback failure may write only the controlled `.mutation-journal.json` and `needs_recovery.json` markers; the command returns non-success and later mutation remains blocked until authorized recovery. The registry/CLI exposure does not grant apply behavior or permission to write ordinary state, projections, events, receipts, cache, or temporary files.

All W operations still require identity, typed target policy where applicable, result binding, CAS, receipt/evidence, and readback. The operation is not successful merely because a parser accepted its name.

## Refusal and registry-only surfaces

`repair-apply`, `reindex-apply`, `set-extension`, `reset`, and `run` are registry-only W/`NOT_IMPLEMENTED` refusal surfaces. A refusal is structured and non-success; it must not append a fake completion event or update a projection. W/apply claims do not grant migration, index writing, cleanup, or cache updates.

The literal parser names are `repair-check`, `repair-fill-plan`, and `repair-dry-run`. Do not substitute the unverified human-facing spellings `repair --check`, `repair --fill-plan`, `repair --dry-run`, or `repair --apply`.

## Legacy distinction

Canonical Phase 3 `status` is a guarded W transition and must not be rejected as legacy. Do not call the old `scripts/manage_task.py` or another direct legacy status writer. Legacy `status`, `reset`, `update-index`, and legacy `reindex` writer paths are refusal, compatibility, or delegation surfaces, not implicit writers. `TASK.md`, `TASKS.md`, and `INDEX` remain projections/navigation rather than command authority.

Return to [SKILL.md](../SKILL.md), or load [execution-and-runner.md](execution-and-runner.md) for runner/refusal behavior.

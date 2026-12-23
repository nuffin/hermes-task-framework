# Phase 3 command contract matrix

The task contract and replayed `runtime/state/events.jsonl` own state. `TASK.md`, `metadata`, `INDEX`, receipts, and evidence are projections/readbacks; no legacy index is a state authority.

| Command | Mode | Writes | Event | Receipt | Exit | Legacy | Readback |
|---|---|---|---|---|---|---|---|
| `reparent-check` | Q | none | none | none | 0 / refusal | forward | affected trees and CAS |
| `child-adopt`, `child-move`, `child-promote` | W | placement, binding, projections | REPARENTED, applicable CHILD_DETACHED / CHILD_ATTACHED, descendant SUBTREE_RELOCATED | reparent and participating tree receipts | 0 / refusal | refuse | all trees and edges |
| `task-relocate` | W | placement and projections | SUBTREE_RELOCATED | reparent, subtree-relocate | 0 / refusal | refuse | both collections |
| `reparent-recovery-plan` | Q | none | none | none | 0 / refusal | forward | observations and plan digest |
| `reparent-resume`, `reparent-rollback` | W | approved recovery | missing events or inverse placement | bound placement receipts | 0 / refusal | refuse | strict replay |
| `reference-migration-plan` | Q | none | none | none | 0 / refusal | forward | scoped external file list |
| `reference-migrate` | W | approved text targets only | none | original placement receipt as input | 0 / refusal | refuse | per-file digest |
| `completion-check` | Q | none | none | none | 0 eligible / 13 blocked | forward | coherent `snapshot_id` |
| `describe` | Q | none | none | none | 0 / nonzero on refusal | forward | coherent snapshot |
| `repair-check` | Q | none | none | none | 0 valid / 13 blocked | forward | report + `snapshot_id` |
| `repair-fill-plan` | Q | none | none | none | 0 / nonzero on refusal | forward | plan bound to report snapshot |
| `repair-dry-run` | Q | none | none | none | 0 / nonzero on refusal | forward | current snapshot/readback |
| `reindex Q` | Q | none | none | none | 0 valid / nonzero on refusal | forward | report + `snapshot_id` |
| `symlink-check` | Q | none | none | none | 0 / `PATH_ESCAPE` exit code (2 on this machine) when a link is rejected | forward | whole-tree link audit: `ok`, `symlinks`, `rejected`, `counts` (in-task / outside / dangling), `scanned` |
| `repair-apply` | W | guarded INDEX/projection-manifest, repair receipt, recovery journal/marker cleanup, append-only prior-record history | none; repair receipt/evidence | `repair` | 0 / structured refusal | forward | canonical facts, bytes, digests, receipt, recovery-history readback |
| `reindex-apply` | W | guarded INDEX only, repair receipt, recovery journal, append-only prior-record history | none; repair receipt/evidence | `repair` | 0 / structured refusal | forward | canonical facts, INDEX bytes/digests, receipt, recovery-history readback |
| `source-rebaseline` (no `--apply`) | Q | none | none | none | 0 / 1 when the contract drifted / 1 with `PENDING_JOURNAL` when this command's own journal is open | forward | drift listing: `drift`, `refused`, `plan`, `plan_digest`, `write_set`, `approval_template`; over an open journal of this command instead: `journal`, `next_command`, `approval_template` for its `plan_digest` |
| `source-rebaseline --apply` | W | guarded `runtime/state/source-manifest.json` (step briefs only, never the contract) and INDEX, repair receipt written by the applying process, recovery journal, append-only prior-record history | none; repair receipt/evidence | `repair` | 0 / structured refusal | forward | canonical facts, manifest and INDEX bytes/digests, receipt, strict readback; with `--plan-digest` equal to the open journal of this command the interrupted apply is finished instead (`resumed_from_phase`; `--plan` may be omitted) |
| `dispatch` | W | event, receipt, state/projections, INDEX | `DISPATCHED` | `dispatch` | 0 / contract error | forward | event + receipt readback |
| `execution-record` | W | event, receipt, state/projections, INDEX | `EXECUTION_RECORDED` | `execution` | 0 / contract error | forward | event + receipt readback |
| `review-record` | W | event, receipt, state/projections, INDEX | `REVIEW_RECORDED` | `review` | 0 / contract error | forward | event + receipt readback |
| `reconcile` | W | guarded event/receipt only | dynamic guarded result | `execution` or delegated review | 0 / contract error | forward | event + receipt readback |

Q-mode commands use one immutable shared read lease and return `snapshot_id`; they do not create a writer lock, journal, cache, marker, or temporary file. `symlink-check` is the explicit whole-tree link audit; it keeps the stricter historical classification of the old whole-tree check (an absolute link is rejected even when its target lies inside the task), while the per-operation checks behind `describe`, `child-create`, repair, and readback let that same link through. W-mode mutations require identity, typed target policy where applicable, idempotent result binding, CAS, receipt/evidence, and post-write readback. Repair/reindex apply are projection-only W commands: they emit no canonical runtime event, so their registry pipeline omits event/reducer and their receipt is the durable operation record. Repair plans are exact canonical records with an embedded plan digest; application recomputes projections from contract/event facts and never accepts caller-supplied projection bytes. Recovery markers/journals are cleared only after strict readback; incomplete recovery returns `RECOVERY_REQUIRED` or `BLOCKED`, while any pre-existing recovery facts are appended to `.mutation-recovery-history.jsonl` before replacement or cleanup.

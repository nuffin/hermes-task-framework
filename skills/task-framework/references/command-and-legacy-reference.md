# Command and legacy reference

Load this reference for command selection, exact parser spelling, Q/W classification, or legacy-wrapper questions. It is an implementation-backed command index; registry and CLI are authoritative, and this document does not turn registry-only entries into exposed commands. Ordinary task work should not load it.

## Exposed and guarded commands

| Command | Mode/status | Event/receipt or result boundary |
|---|---|---|
| `commands`, `contract`, `completion-check`, `describe` | Q/IMPLEMENTED | no event or receipt; coherent readback |
| `reparent-check` | Q/IMPLEMENTED | placement, snapshots, link and device checks only; no move or approval |
| `repair-dry-run` | Q/IMPLEMENTED | no event or receipt; refusal/readback boundary |
| `repair-check`, `repair-fill-plan` | guarded read-only Q/IMPLEMENTED; CLI available | literal exposed commands; no ordinary state, projection, event, receipt, cache, or temporary-file writes; fill-plan separates inspect-only findings from authorized writes |
| `reindex --mode Q` | Q/IMPLEMENTED | read-only; no migration, index write, cleanup, or cache update |
| `symlink-check` | Q/IMPLEMENTED; read-only | explicit whole-tree link audit (`symlink_policy.audit_task`); no event, receipt, index, cache, or temporary-file writes; lists every in-scope link with in-task / outside / dangling counts; a rejected link answers `PATH_ESCAPE` with exit code 2 on this machine. The audit keeps the stricter historical classification (an absolute link is rejected even when its target lies inside the task), which `describe`, `child-create`, repair, readback, and the write decision let through |
| `repair-apply` | guarded W/IMPLEMENTED; CLI available | exact plan/CAS/identity; canonical projection regeneration, repair receipt/evidence, and post-readback recovery cleanup |
| `reindex-apply` | guarded W/IMPLEMENTED; CLI available | exact plan/CAS/identity; INDEX-only canonical projection regeneration, repair receipt/evidence, and post-readback journal handling |
| `source-rebaseline` | without `--apply`: Q/IMPLEMENTED (read-only drift listing; `PENDING_JOURNAL`, exit 1, when this command's own journal is open); with `--apply`: guarded W/IMPLEMENTED; CLI available | re-records drifted `runtime/steps/STEP-ID/BRIEF.yaml` digests into `runtime/state/source-manifest.json`; the dry run lists each drifted source with the recorded digest, the current digest, and the modification time and writes nothing; the apply requires the dry-run plan, its `plan_digest`, and an approval bound to the actor identity, the authorized root, and scope `canonical-sources`, and runs preflight, plan, approval check, journal, manifest + INDEX write, repair-kind receipt (written by the applying process), strict readback, and journal cleanup in one process; an open journal of this command for the given `--plan-digest` is finished instead (`--plan` may be omitted): a `prepared` journal re-runs the writes from the sources it recorded, a `written` journal verifies the tree against its recorded evidence and writes only the receipt; a drifted `task-contract.yaml` is refused (`BLOCKED`, exit 1) — the contract belongs to its owner, not to this command |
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

`source-rebaseline` is the guarded answer to `canonical source drift detected`. A readback refused for that reason (`describe`, `completion-check`, mutations) returns `BLOCKED` with `details.reason = SOURCE_DRIFT`, the drifted paths under `details.source_drift` (each with `recorded_digest`, `current_digest`, `modified`, `bytes`), contract drift under `details.refused`, `details.next_command = source-rebaseline`, and a `details.hint`. A mutation refused this way (`dispatch`, `status`, `child-create`, the other lifecycle writers) writes nothing: no `needs_recovery.json`, no `.mutation-journal.json`, so the re-record runs at once instead of answering `RECOVERY_REQUIRED`; only a refusal that followed a write, or one whose canonical facts do not verify, still records recovery state. The dry run's `approval_template` carries everything the approval file needs except `actor_identity_digest`, which is the canonical digest of the actor identity the apply runs with. The apply recomputes the plan under the writer lock: when the manifest, the contract, or a drifted source changed since the dry run it answers `CAS_CONFLICT` with the current drift list and writes nothing; an unreadable recovery marker or journal, or the journal of another guarded write, answers `RECOVERY_REQUIRED`. A pre-existing recovery marker of another write is preserved to `.mutation-recovery-history.jsonl` and left in place; clear it afterwards with `repair-apply`, which plans again once the sources are consistent.

An apply that stops between its first write and its journal cleanup leaves this command's own journal open (`operation: source-rebaseline`, `plan_digest`, `phase` `prepared`, `written`, or `needs_recovery`). The dry run then answers `PENDING_JOURNAL` (exit 1) instead of a drift list: `journal` carries the operation, `plan_digest`, `phase`, `error`, and the `receipt_context` summary (`write_set`, `evidence`), `approval_template` is for the journal's `plan_digest`, and `next_command` is `source-rebaseline --apply --plan-digest <that digest> --approval <an approval newly signed for it>`. `--apply` with that digest finishes the interrupted apply in one process: the approval must be newly signed for that `plan_digest` by the applying identity; `--plan` may be omitted (given, its digest must equal `--plan-digest`). A `prepared` journal — or a `needs_recovery` one without readback evidence, meaning nothing durable was written — re-runs the manifest and INDEX writes after verifying that the current sources equal the `sources_after` the journal recorded (a brief edited again is `CAS_CONFLICT`, nothing written); a journal written before 1.6.11 records no `sources_after` and resumes only with `--plan` (`SCHEMA_INVALID` without it). A `written` journal — or a `needs_recovery` one with evidence, meaning the manifest and INDEX were written — never rewrites them: their bytes must equal the recorded digests, no canonical source may have been edited since, and the canonical source event and dispatch attempt must still match the journal (each mismatch is `CAS_CONFLICT` naming the path, nothing written); the interrupted journal is preserved to the history, then strict readback, the receipt `runtime/receipts/receipt-source-rebaseline-<source digest>.json` (reused when an earlier attempt already wrote it for this plan), readback, journal removal. When files changed after the interruption so the recorded INDEX is stale for the current tree, the plan's own `rebuild-index` action is re-run and the receipt attests that INDEX (`index_rebuilt: true`). The same holds while the apply is finishing: when a strict readback finds the INDEX stale because another process wrote an INDEXed file inside the readback window, the plan's own `rebuild-index` is re-run from the current tree and the readback retried, at most three rounds with a half-second pause between them (only entry-set differences are waited out when the plan's write set contains no `rebuild-index`; a pure digest mismatch fails at once). After the last round the failure still names the differing paths. A journal of this command for another `plan_digest` answers `RECOVERY_REQUIRED` with the digest to resume. The result of a resume carries `resumed_from_phase`.

A failed apply never ends with nothing written: the failure branch writes `needs_recovery.json` and a `needs_recovery` journal even when preserving their prior bytes fails, and records that failure verbatim in the marker's `details.preserve_error`. A stale-INDEX failure additionally names the differing paths in its message and carries them in the marker's `details.index` (`missing_from_index`, `in_index_not_on_tree`, `digest_mismatch`), so the marker alone shows which concurrent writer raced the apply. A marker naming this operation and this `plan_digest` is removed (preserved first) by the resume that finishes that plan; any other marker is left for `repair-apply`. `repair-apply` and `reindex-apply` never take over another guarded writer's journal: an open journal whose `operation` is neither `repair-apply` nor `reindex-apply` is refused `RECOVERY_REQUIRED` before any CAS check or write, with the resume command in `message` and `next_command` (a journal without an `operation`, as tests seed, keeps the former behaviour).

Stop every other writer before a recovery or any apply. A long-running writer inside the task tree (a queue daemon rewriting its heartbeat or ledgers every few seconds) makes every strict readback a lottery, and the recovery driver refuses to start while an INDEX-covered file was modified within the last 30 seconds: it names the files and requires an explicit `--quiet-confirmed` (`python3 scripts/tf-recover-task.py <task-root> <authorized-root> [apply] --quiet-confirmed`) to continue; without it the refusal exits 2 with zero writes. Files that must keep changing on their own are declared in the contract's optional `volatile_paths` field (an array of task-relative globs, matched like receipts): a declared path leaves the INDEX exactly like an operation receipt, in the writer and in every readback, so its rewrites cannot stale the INDEX. The field is refused for empty or padded entries, absolute or backslash paths, `..` traversal, the bare `**`, and any glob reaching a canonical source, projection, receipt, or recovery fact. Absent or empty keeps the old behaviour; after a declaration is added the INDEX is stale until the next guarded reindex (the contract digest changed with it).

Recovery-history lines written by the 2026-12-08 writer (`stage: receipt-collision`, `path: runtime/receipts/receipt-(repair-apply|reindex-apply)-<20 hex>.json`) are read again since 1.6.11 through a closed table; every other check (sequence, base64, raw and record digests, unknown keys) is unchanged for them and any other stage or path is still refused. Nothing is migrated: do not edit `.mutation-recovery-history.jsonl`.

## Preview a placement (no writes)

From `skills/task-framework/` run:

```sh
python -m phase3.cli --root "$CHILD" --authorized-root "$SOURCE_TASKS" reparent-check "$REQUEST_JSON" \
  --target-authorized-root "$DEST_TASKS" --target-parent "$PARENT"
```

`CHILD` is the existing task directory. The two roots are task collections, not task directories. Omit the target root for same-root operations. `--target-parent` is an optional existing directory hint, checked against the request identity and target root. Without the hint, the target ID must resolve uniquely inside that root. Never pass a parent for promotion or a root-only move. Request fixtures live in `tests/fixtures/phase1/valid-schemas/` at repository level:

- `child-adopt-request.json` — top-level to child.
- `child-move-request.json` — direct child to another parent.
- `child-promote-request.json` — child to top-level.
- `task-relocate-request.json` — top-level to top-level in a different root.

Supply actual IDs and CAS values. The JSON request cannot choose a destination path. When the response is `CONFIRMATION_REQUIRED`, inspect `details.descendant_count` before passing the count as `subtree_confirmation`. No depth permission is implied. `binding_preview` is informational: it contains all six server-derived fields for an attachment or an empty object for a top-level destination. The new parent revision is the observed revision before attachment. A request cannot supply any binding field, contract, or preview. The transaction must re-read the affected trees under exclusive leases and derive its own candidate; never install the preview.

`event_preview` lists affected task IDs, relationship event kinds, revisions and unchanged lifecycle states. These are not committed events. For `REPARENTED`, `old_binding` and `new_binding` are detached snapshots of the six fields (`parent_task_id`, `parent_root_relpath`, `parent_link_id`, `parent_epoch`, `parent_revision`, `depth`). Adoption starts at `{}`; promotion ends at `{}`; a move has two complete bindings. Root-only relocation is not a parent change.

With an actor, the internal transaction preparer derives the child event from the locked contracts, not the preview. Its payload also records the operation, request ID, reason, logical `from`/`to` locations, link IDs and descendant inventory. Replay checks the old binding against `CREATED` or the preceding `REPARENTED` and advances the revision once without changing lifecycle states. Readback compares the most recent new binding with the contract. Earlier events are never rewritten. Standalone append is refused; this is not a migration command.

`required_targets` describes needed scope, not a grant. `root_indexes_stale` predicts post-move invalidation. `transport` is a preview: different devices require copy and verification, and a later `EXDEV` may still occur even if the device numbers agree. A link requiring rewriting or an external hard link on a cross-device move blocks the preview. The query does not change any link, create a recovery marker, grant approval, or expose a migration writer. A successful query is not evidence of an executed move.

## Existing task placement and reference migration

Use the matching `child-adopt`, `child-move`, `child-promote` or `task-relocate` writer with the same request as the preflight. Each writer checks the operation, actor, versions and authorization again. `reparent-recovery-plan` is read-only; `reparent-resume` and `reparent-rollback` require approval of the exact plan. `reference-migration-plan` and `reference-migrate` are separate from task movement. See [the placement and recovery protocol](migration-and-archive.md) for arguments, confirmation semantics and failure handling.

## Refusal and registry-only surfaces

`set-extension`, `reset`, and `run` remain registry-only W/`NOT_IMPLEMENTED` refusal surfaces. `repair-apply` and `reindex-apply` are guarded W operations, not direct projection shortcuts: they require an approved exact plan, plan digest/CAS, authorized root/scope, complete actor identity, typed write-set, receipt/evidence, and byte/digest/replay readback.

### Repair and reindex: one decision per plan

Run `python -m phase3.cli --root TASK --authorized-root ROOT` from the skill directory, followed by one command below. Use a work directory outside TASK for the plan and external approval; adding either to the indexed tree changes the snapshot.

1. `repair-fill-plan` emits the exact plan on stdout. Save those bytes to PLAN. For INDEX only, use `repair-fill-plan --operation reindex-apply`. Read `plan_digest` as DIGEST. Never edit or rewrap PLAN.
2. `repair-dry-run --plan PLAN --plan-digest DIGEST` checks the plan against the current task. Inspect every ordinary and system write; an inspect-only finding is not permission to mutate.
3. `repair-apply --plan PLAN --plan-digest DIGEST --approval -` (or `reindex-apply` for the INDEX-only plan) emits a single JSON request on stderr and waits for one JSON line on stdin. The external human or authorized scheduler must compare the root, operation, digest, scope and live executor binding with the intended request. To grant it, send exactly `approved` (boolean true), `plan_digest`, `actor_identity_digest`, `authorized_root`, `scope` from the approved decision. The CLI does not approve its own request. Refusal, EOF or mismatch fails closed. An external JSON path instead of `-` remains supported for a pre-bound executor. The controller owns access to the approval channel; the local CLI does not authenticate the person at the keyboard.
4. Check `readback`, the persisted receipt, and `repair-check`. An identical approved retry can return the original verified receipt with `replayed=true`, no writes. A failed transaction is not a replayable success: inspect its journal and use a fresh guarded recovery plan. Never move recovery files by hand.

A lifecycle failure with `RECOVERY_REQUIRED` and `details.event_appended=true` means an event is already durable. Recover and inspect the event stream; do not resend the transition. Pure pre-write INDEX drift remains `BLOCKED`: refresh the INDEX before retrying. `runtime/scratch/`, `runtime/lanes/<lane>/lane.log` and task `tmp/` are volatile, never evidence stores. Keep durable evidence under `runtime/evidence/` or `output/`.

The literal parser names are `repair-check`, `repair-fill-plan`, `repair-dry-run`, `repair-apply`, and `reindex-apply`. Do not substitute the unverified human-facing spellings `repair --check`, `repair --fill-plan`, `repair --dry-run`, or `repair --apply`.

## Legacy distinction

Canonical Phase 3 `status` is a guarded W transition and must not be rejected as legacy. `scripts/manage_task.py status` is a compatibility forward to the same guarded service and exit-code mapping, never a second status writer. Legacy `status`, `reset`, `update-index`, and legacy `reindex` writer paths are refusal, compatibility, or delegation surfaces, not implicit writers. `TASK.md`, `TASKS.md`, and `INDEX` remain projections/navigation rather than command authority.

Return to [SKILL.md](../SKILL.md), or load [execution-and-runner.md](execution-and-runner.md) for runner/refusal behavior.

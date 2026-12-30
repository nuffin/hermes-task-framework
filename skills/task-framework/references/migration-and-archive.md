# Migration and archive

Load this reference only when a task asks about relocation, rename, archive, tar import/export, phase-directory moves, or named-output/reference resolution. Guarded canonical placement is implemented. Archive and rename remain separate, unsupported operations. Ordinary tasks must not load it.

## Relocation and rename

Run from `skills/task-framework` using `python -m phase3.cli --root CHILD --authorized-root SOURCE COMMAND`. Use an explicit source collection, not the parent task. `reparent-check REQUEST.json [--target-authorized-root DEST] [--target-parent PARENT]` is read-only. Replace `reparent-check` with the matching operation only after inspecting the result. Neither the JSON nor a preview selects a destination path.

| Operation | Source → destination | Additional expected versions |
|---|---|---|
| `child-adopt` | top level → child | target parent |
| `child-move` | child → different parent | source and target parents |
| `child-promote` | child → top level | source parent |
| `task-relocate` | top level → different collection | none |
| `child-rename` | child → same parent, server-derived basename (1.7.0) | parent (CAS participant only; no parent event) |

`child-rename` is the only supported way to change a child directory's name (an out-of-band `mv` is an invalid edge). The request carries no basename: the new name is `task_directory_name(task_id, hash6)` with the child's `CREATED` time rendered locally and the unchanged trailing hash6, so a directory that already follows the rule is refused. The child stream gets one `SUBTREE_RELOCATED` with `operation: child-rename` and an unchanged binding, descendants get the ordinary relocation cascade, and the parent stream gets no event; the parent CAS readback rides on the child-side `child-rename` receipt.

Request fields: `schema` = the operation plus `-request`, `version` = `v1`, `request_id`, `reason`, `child_task_id`, `expected_child_epoch`, `expected_child_revision`. Supply `expected_source_parent_epoch` and `expected_source_parent_revision` for detach; `target_parent_task_id`, `expected_target_parent_epoch` and `expected_target_parent_revision` for attach. The optional parent path only locates the named parent. Both collections must be explicitly authorized. Keep the task ID and directory name. Only the new parent is ineligible when CANCELLED, FAILED or BLOCKED. Never reopen a completed task merely to change placement.

### Confirmation protocol

Inspect `confirmation_question` (also in refusal details). Name the exact descendant count, new parent and computed depth when asking about both. Interpret the reply against what was actually asked. “都同意” affirms both only if both were presented; “数量可以” affirms the count alone. A reply limited to depth cannot authorize the count. A negative, unclear or stale answer grants nothing for that item. Ask only for the unresolved item. `phase2.reparent.confirmation_facts` intersects the caller's contextual interpretation with the question; it does not authorize a write. Keep separate facts even for one answer. Set `subtree_confirmation` to the confirmed descendant count; for placement deeper than one, bind `depth_confirmation` using the exact `child-depth-confirmation/v1` marker and the live parent epoch/revision. Use `GuardedMutationService(..., authorization_verifier=...)` with independent verification. CLI: `child-adopt` and `child-move` accept `--depth-approval -`. Without a verifier a deep write is refused. A trusted external controller reads the JSON challenge on stderr, checks the exact request, preflight digest, executor, roots, `depth_confirmation` and `confirmation_question`, and returns one JSON line on stdin with `approved`, `scope`, `plan_digest`, `actor_identity_digest`, `authorized_root` and `answer`. The short answers “深度可以” and “都同意” authorize depth only within the displayed question; “数量可以” does not. The count must be present independently in the request when descendants exist. No human wait holds a writer lock. The locked operation compares the approved preflight again. A new count or depth requires fresh confirmation.

### Commit and recovery

The operation locks the collections in order, rechecks versions and writes `.reparent-journal.jsonl` under each collection. Completed history is retained; a damaged log is not permission to retry. The first event is `REPARENTED` (or `SUBTREE_RELOCATED` for a root-only transfer), followed by detach, attach and descendant events as applicable. Each tree retains an event-bound receipt. The before/after file lists compare the transport boundary, before canonical changes; post-event readback checks the new contract, projections, receipt and edge. Lifecycle and epoch stay unchanged. On Linux a separate mount uses private copy, verification and no-replace publication; source cleanup follows strict readback. No unguarded `mv`, direct cleanup or manual journal edits.

After canonical commit the service invalidates and automatically refreshes README.md and TASKS.md for each affected collection. Inspect `indexes` and `stale_roots`; retry a failed view with `python scripts/update-index.py --tasks-dir ROOT` only for that authorized collection, not by submitting the move again. This is not task-local INDEX repair. An identical committed request uses the original source address and request ID and returns verified receipts without new events.

For `RECOVERY_REQUIRED` use the original source address (even if missing), the same explicit collection arguments and `reparent-recovery-plan --request-id ID --action reparent-resume` or `--action reparent-rollback`. Save the `plan` object outside all participating tasks. Inspect the scope and current observations. Submit the chosen operation with `--request-id ID --plan FILE --plan-digest DIGEST --approval -` and the same target collection. An external human or authorized controller must approve that specific plan and live executor. Resume completes missing steps only. Rollback before append restores the old placement; after append it preserves history and applies an inverse move subject to normal eligibility and authorization. Do not repeat a failed command blindly. Ordinary `repair-apply` cannot clear a placement fence.

### Independent external references

No external scan or rewrite runs with the move. At the new task address use `reference-migration-plan --receipt-id ID --external-root ABSOLUTE_DIRECTORY` only for an explicitly authorized, separate directory. Review the proposed literal absolute-path changes and `skipped` entries. The scanner handles small UTF-8 text files, excludes links, nested canonical tasks, Git metadata, special files and unsupported metadata. It is not a semantic rewrite of arbitrary formats. To update, separately authorize `reference-migrate` with the same arguments plus `--plan FILE --plan-digest DIGEST --approval -`. Store the plan and approval outside the task and scan directory. An approved edit is atomic per file, not across files; on an interruption inspect the changed list and rescan.

## Archive and import/export

Tar/archive/export/import and old-task rename workflows are historical or `UNKNOWN`/`PENDING`; the absence of a verified command does not authorize inventing one. Archive or migration material must not bypass the canonical contract, append-only event log, guarded service, receipt/evidence, or readback. `reconcile` is protected event delegation, not migration.

## Phase directories and references

Task lookup supports nested `ref:<hash6>` through real `subtasks/` directories; ambiguous matches are refused. Phase-directory rename cascades are not included. Return to [SKILL.md](../SKILL.md), or load [task-directory-layout.md](task-directory-layout.md) for path boundaries.

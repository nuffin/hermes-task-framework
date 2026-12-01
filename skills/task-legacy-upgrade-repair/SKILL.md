---
author: Hermes Agent
category: software-development
description: Use when an existing task directory is legacy or incomplete and must be rebuilt in place, under its original root, as a current canonical task.
license: MIT
name: task-legacy-upgrade-repair
platforms:
- linux
- macos
metadata:
  hermes:
    scenes:
    - hermes
    - coding
    tags:
    - task-framework
    - legacy
    - upgrade
    - repair
    - reconstruction
    - evidence
    - stable-root
    related_skills:
    - task-framework
    - task-artifact-integrity
    - task-requirement-intake
version: 2.0.0
---

# Task Legacy Upgrade and Repair — Stable Root

Use this skill when a task directory is legacy, incomplete, structurally
invalid, or not readable by the current task-framework schema. The upgrade
rebuilds current canonical task content in place, inside the original task
root, under one guarded transaction. The original task root path and
directory name remain unchanged. A sibling task MUST NOT be created as the
upgrade result.

## Authority and non-negotiable boundary

Load the current `task-framework` skill and `task-artifact-integrity` before
starting. The current task-framework runtime, schema, registry, CLI, guarded
service, receipt rules, event reducer, and readback rules are authoritative.

This skill owns routing, admission, boundary, and acceptance only. It MUST
NOT contain or perform file migration logic. Every mutation of the task root
during upgrade MUST be executed by one deterministic guarded upgrade
CLI/script or its controlled service operation.

The old `scripts/manage_task.py` writer, old status writer, old reset writer,
direct projection writer, raw `mv`, raw copy-then-delete, `rm -rf`, and
prompt-driven stateless migration MUST NOT be used.

Before any write, record the original task root absolute path, the original
task id, task name, detected source format, repository/worktree/branch
policy, actor process/session identity, budget snapshot, and authorization
boundaries. These facts belong in the source manifest and upgrade record,
not in projection files.

## Stable task identity

1. The original task root path and the original directory name MUST remain
   unchanged. External references to the original task root keep pointing at
   the same task.
2. A sibling task MUST NOT be created as the upgrade result. The upgrade
   output is the same task root rebuilt with current canonical content.
3. The logical task id is kept only when it can be uniquely verified from the
   original contract, original metadata, or an explicit directory identity.
   When the logical task id is missing, conflicting, or not uniquely
   verifiable, the upgrade MUST return `BLOCKED`. The skill MUST NOT guess or
   silently generate a replacement id. `BLOCKED` on the logical task id is a
   manual gate: a human may accept, reject, supply the correct task id, or
   supply a corrected source mapping, and no current canonical fact may be
   written before that decision.
4. Task directory identity is separate from runtime identity. The current
   task contract, epoch, event ids, receipt ids, attempt ids, projection
   digests, and evidence bindings MUST be re-established. Old runtime facts
   do not remain valid merely because the task id or the task root is
   preserved.
5. The upgrade record MUST bind `upgrade_kind:
   legacy-task-rebuild-in-place`, `source_task_id`, `source_task_root`,
   `source_manifest_digest`, `source_format`, `source_capture_readback`,
   `upgrade_revision`, and `source_generation: upgrade-source/<generation>`.

## Source envelope: `upgrade-source/<generation>/`

Old canonical materials that would conflict with the current specification
MUST be captured inside the original task root under:

```text
<task-root>/upgrade-source/<generation>/
├── source-manifest.json
├── task-summary.json
├── task-documents/
├── step-briefs/
├── completion-claims/
├── output-manifests/
├── path-map.json
└── README.md
```

1. `<generation>` is the upgrade transaction's source capture time, formatted
   `YYYYMMDD-HHMMSS`; `source-manifest.json` records the precise
   `captured_at` timestamp with timezone. Every task-framework version
   upgrade first seals the pre-upgrade state of the task as a new immutable
   generation, so `upgrade-source/` forms an append-only history of the task
   before each upgrade. An existing generation MUST NOT be overwritten,
   rewritten, or pruned.
2. `upgrade-source/<generation>/` is historical source evidence, not current
   canonical runtime authority. It MUST be excluded from current event
   replay, current acceptance, current output discovery, and ordinary worker
   writes. Only a manifest-bound guarded upgrade operation may read a named
   historical source file; historical source never becomes a current fact by
   itself.
3. The source-copy allowlist is closed: task-level task books, objectives,
   scope, non-goals, and acceptance descriptions; step-level briefs, step
   instructions, input/output descriptions, stop conditions, and completion
   claims; output artifact manifests directly referenced by completion
   claims and allowed to read; read-only logs or receipt summaries required
   to verify completion claims; and source symlink objects located inside
   the authorized task root without a symlink ancestor. Copying everything
   MUST NOT be used as a default strategy.
4. Excluded categories MUST be recorded with stable reason codes: `.git`,
   worktree metadata, locks, caches, temporary files, ignored files; symlink
   ancestors; path escapes; source symlinks that cannot be safely relocated
   through the path map; secret-like content; and unreferenced external
   paths. Items retained in place inside `input/` are not exclusion items.
5. Ordinary captured files MUST be byte-preserving. Any format conversion
   MUST be written as a separate derived summary and MUST NOT overwrite the
   preserved original. Secret-like source content MUST NOT be copied; it is
   recorded only as a `[REDACTED]` marker plus a stable exclusion reason.
6. Files that would collide with current canonical names in the same root
   MUST be captured into the envelope before rebuild. Directly overwriting
   an old file with current canonical content is prohibited.

## `input/` in-place retention

1. `input/` remains in place in the original task root. The upgrade MUST NOT
   move `input/`, copy `input/` into `upgrade-source/<generation>/`, or
   change its semantics; `input/` is the unprocessed external input area.
2. Symlinks and secrets are allowed inside `input/`. They are neither
   migration failures nor exclusion items.
3. Capture of `input/` is lstat-level only: no-follow, no target reads, no
   content copies. Each entry records path, file type, size, and a digest
   only when safe and allowed. Secret values MUST NOT be serialized into the
   manifest, any derived view, any receipt, or the conversation.
4. Whether a later step may read a concrete `input/` object is decided by
   that step's explicit input-access contract, not by the upgrade.
5. In-place retention of `input/` does not mean its content was accepted,
   executed, verified, or included in current acceptance.

## `source-manifest.json` is the canonical manifest

1. `source-manifest.json` is the canonical manifest of every
   `upgrade-source/<generation>/` envelope. YAML, README, and directory
   layout MUST NOT replace it. A generated YAML view, if any, is a derived
   view only and never source authority.
2. The manifest MUST record: schema and version; the original task root's
   canonical absolute path; original task id, task name, and discovery time;
   for each preserved object the original relative path, stored relative
   path, category, file type, size, and SHA-256; migration disposition,
   migration reason, source manifest entry id, and path-map binding; the
   no-follow capture result; the `input/` lstat inventory and in-place
   retention decision; rejected items and reason codes; source capture
   actor/process/session identity; whether capture completed read-only; and
   readback status.
3. The canonical record shapes are defined in
   `references/legacy-upgrade-record-schema.md`.

## Source symlink objects

1. A source symlink object inside the authorized task root and without a
   symlink ancestor MAY be preserved as a link object. The capture MUST NOT
   follow, copy, or verify the target.
2. The path map computes the relocated link text. When the original link
   text is relative, the relocated link text MUST remain relative. When the
   original link text is absolute, it MUST be preserved verbatim.
3. The original link text, the relocated link text, the link kind (relative
   or absolute), the link object path, the path-map result, and the repair
   reason MUST be recorded in `source-manifest.json`.
4. A missing, unreadable, or unresolvable target MUST NOT cause the link
   object to be deleted or skipped. Target existence never affects link
   object preservation.
5. A source symlink that cannot be safely relocated through the path map
   MUST be recorded as excluded with a stable reason code, and the upgrade
   fails closed.

## Output and labor-result preservation

1. Output and subtask labor results MUST NOT be rejected, deleted, rolled
   back, or overwritten merely because the task is being upgraded.
2. Code changes produced in an authorized repository/worktree MUST NOT be
   reset, checked out, cleaned, deleted, overwritten, or rejected merely
   because the task is being upgraded.
3. Old `output/` content is preserved in `upgrade-source/<generation>/` and
   is restored into current `output/` only after the final
   `legacy-review-repair` step produces a closed `RETAIN_AFTER_REVIEW`
   result with new evidence and readback, through a guarded operation.
4. Nothing in this skill may discard a user-confirmed result without an
   explicit review outcome.

## Artifact version lineage

For artifact families whose old output contract uses `vX` or `vXrevY` file
name versioning:

1. Historical file names in `upgrade-source/<generation>/` MUST remain
   verbatim.
2. Only the numerically latest version of an artifact family is reviewed and
   confirmed. Historical versions are neither re-reviewed nor re-revised.
   File order MUST be parsed from the numeric `X` and `Y` fields in file
   names, not from directory order or filesystem discovery order.
3. Any new or modified output MUST increment from the selected latest
   artifact's major version: `vX` becomes `v(X+1)rev1`; `v1` becomes
   `v2rev1`; `v1rev3` becomes `v2rev1`; `v2` becomes `v3rev1`. Further
   revisions under the same major version increment the revision field:
   `v3rev1`, `v3rev2`, `v3rev3`. New file names MUST carry the full `vXrevY`
   numeric fields.
4. `RETAIN_AFTER_REVIEW` without a new or modified file keeps the original
   file name and version. `RETAIN_AFTER_REVIEW` with a new or modified file
   follows the increment rule.
5. Version branch reconstruction is out of scope. The protocol MUST NOT
   rebuild version branch relationships, infer branch development from
   `vXrevY`, or design a branch-versioning format. Unselected historical
   versions remain preserved as-is.
6. When the latest version cannot be uniquely determined — a missing version
   field, an unparseable version format, or a version conflict inside one
   artifact family — the upgrade MUST return `BLOCKED` instead of guessing a
   version number or picking a branch.
7. Files outside versioned artifact families MUST NOT be auto-renamed.
8. The output manifest MUST record the artifact family, source filename,
   source version, new filename, new version, version transition,
   selected-latest disposition, and naming parse result.

## Event boundary

1. No dedicated upgrade event is invented. Current events remain real
   lifecycle facts of the current task. The event stream MUST NOT gain an
   event whose only purpose is to state that an upgrade happened.
2. Upgrade identity — source generation, source manifest digest, upgrade
   revision, and transaction status — lives in the upgrade record,
   transaction journal, receipt, and recovery marker.
3. Old events, old receipts, and old attempts preserved under
   `upgrade-source/<generation>/` MUST NOT be replayed as current facts.

## Guarded operation boundary

1. Exactly one deterministic guarded CLI/script or its controlled service
   operation owns source capture, source manifest, path map, CAS,
   transaction journal, controller binding, in-place canonical rebuild,
   receipt, and readback. The guarded operation MUST verify parent identity,
   controller identity, target root, parent CAS, source snapshot, and
   allowed paths before any write.
2. Prompt-only migration, raw filesystem moves, copy-then-delete, and direct
   projection writes are prohibited.
3. The skill's role is limited to routing, admission, boundary, and
   acceptance: deciding whether a task is eligible for the guarded upgrade,
   passing exact parameters, and reviewing readback results. The skill MUST
   NOT emulate the guarded operation with manual file edits.
4. The guarded operation MUST return a structured non-success on any failed
   move, write, digest check, or readback, and MUST NOT silently overwrite
   source files.

## Upgrade controller subtask (Plan B)

1. Plan B ordering is mandatory: the pre-upgrade snapshot is established
   first; only then is the controller created through canonical
   `child-create`. A controller created for the current generation MUST NOT
   be discovered by the current pre-upgrade snapshot or by the current
   recursion.
2. Each task node that needs an upgrade MUST create exactly one fresh
   canonical `legacy-upgrade-controller` child for the current generation. A
   controller child from an earlier generation of the same task node MUST
   NOT be reused.
3. The controller directory name MUST be produced by the current
   task-framework canonical directory naming function with the fixed slug
   `legacy-upgrade-controller`, yielding
   `YYYYMMDD-HHMMSS.legacy-upgrade-controller-<6-hex-digit hash>`
   (6 位十六进制 hash).
4. The controller contract MUST bind: `parent_task_id`; `target_task_id`,
   which MUST equal the parent task id; `target_task_root`;
   `target_operation: legacy-task-upgrade-repair`; `source_snapshot_id`;
   `source_generation`; `allowed_paths` and allowed operations;
   `expected_parent_epoch`; `expected_parent_revision`; controller role,
   creation generation, and controller identity.
5. Controller directory containment does not grant permission to modify the
   parent root. The guarded upgrade operation MUST independently verify
   parent identity, controller identity, target root, parent CAS, source
   snapshot, and allowed paths.
6. Controller children, earlier controller children, and controller runtime
   files are excluded from the user subtask recursion set by canonical
   controller role, target task id, and generation binding — never by
   directory name alone.
7. Every controller child creation MUST pass the current `child-create`
   contract, parent CAS, required depth confirmation/authorization, receipt,
   and cross-tree readback.

## Recursive subtask handling

1. Existing user subtasks are discovered recursively but MUST NOT be
   globally regrouped. The format upgrade MUST NOT merge, split, flatten,
   reorder, or re-plan the existing subtask DAG. Each child root retains its
   identity, goal, steps, and history, and owns its own upgrade history
   inside its own root.
2. The parent upgrade captures only the parent's own legacy source. User
   subtasks present in the pre-upgrade snapshot MUST NOT be copied into the
   parent's `upgrade-source/<generation>/`.
3. The parent source manifest MUST record the subtask inventory:
   parent-child binding, each child root, child logical task id, child
   snapshot id, and the recursive upgrade disposition.
4. Every discovered subtask MUST get a verifiable `creation_provenance`
   taken from the child contract, a canonical `child-create` receipt, or a
   parent-child event binding. Guessing provenance from directory names,
   chat logs, `TASK.md`, README, or task descriptions is prohibited.
5. Each subtask MUST receive exactly one disposition:
   - `UPGRADE_NOW` — the parent currently depends on the child's current
     contract, current runtime, current output, current execution, or
     current acceptance. The child runs the same stable-root upgrade inside
     its own root.
   - `DEFERRED_LAZY_UPGRADE` — the parent currently only retains, reads, or
     inherits the child's output or labor result as current input or
     existing working baseline. No controller is created and no child source
     is moved now; the child upgrade triggers when execution, modification,
     regeneration, or the child's own current acceptance is needed.
   - `IGNORED_FOR_CURRENT_SCOPE` — the child is outside the current parent
     scope. No controller is created, no child source is moved, and the
     child is not claimed upgraded or accepted. Already produced subtask
     output and labor results remain preserved and MUST NOT be rolled back,
     deleted, or rejected because of this disposition; a later scope change
     may reroute the child.
6. For `creation_provenance: PARENT_REQUESTED` subtasks, the parent chooses
   among the three dispositions from current dependency, scope, and
   acceptance. For `creation_provenance: USER_REQUESTED` subtasks whose
   result the user already confirmed, the default disposition is
   `DEFERRED_LAZY_UPGRADE` while the parent only reads, inherits, or
   continues using that result; the disposition MUST change to
   `UPGRADE_NOW` when the user still questions the result or requests
   modification or redo, when the parent must execute the subtask, or when
   the child's own current contract, runtime, or evidence is required. The
   upgrade MUST NOT redo, roll back, or reject a user-confirmed result merely
   because of the format upgrade.
7. Provenance decides only the default disposition. It grants no acceptance,
   no current output, and no runtime authority. Parent contract, current
   acceptance, and explicit current user requirements may override the
   default. Every disposition, override reason, and recursive readback MUST
   be written into the parent subtask inventory, source manifest, or
   controlled upgrade record.
8. Recursive rules: each user subtask runs the same stable-root upgrade in
   its own root with its own generation, snapshot, journal, source manifest,
   receipt, readback, and its own fresh controller child; the parent
   controller coordinates recursion but MUST NOT write child source into the
   parent source envelope; the parent `legacy-review-repair` reviews only
   the parent's own completed steps and parent-owned outputs, while each
   child appends and executes its own `legacy-review-repair` in its own
   root; the child's success, blocked, or recovery disposition is written
   back through the parent-child binding as a parent-readable recursive
   disposition without automatically changing parent acceptance; nested user
   subtasks recurse further.
9. The upgrade MUST return `BLOCKED` on a circular parent link, a duplicate
   child identity, a path escape, an unclassifiable subtask, a controller
   binding conflict, or an undeterminable recursion boundary. A child
   directory MUST NOT be moved wholesale into the parent `upgrade-source/`,
   and recursion relations MUST NOT be guessed.

## Inherited result binding

1. A user-confirmed child output or other subtask labor result MAY bind as
   the parent's current input or existing working baseline without upgrading
   the child. Labor results include files under `output/` — documents,
   reports, data, build artifacts — and code, configuration, script, or
   other file modifications the subtask produced in an authorized
   repository/worktree/branch.
2. The binding MUST record: child task identity; the
   artifact/repository/worktree/path reference; the artifact digest, or the
   diff/commit/readback digest for code changes; user confirmation and
   provenance; the parent step input reference; and the allowed access and
   continued-modification scope.
3. The binding lets the parent include the inherited result in the parent's
   current acceptance scope. It does NOT mean the child passed current
   acceptance, and it does NOT convert the child's old completion state into
   current acceptance.
4. The upgrade MUST NOT reset, checkout, clean, delete, overwrite, or roll
   back these labor results. Whether evidence is sufficient for the goal is
   decided by manual review. The system MUST NOT auto-accept evidence. While
   evidence is not yet human-accepted, the parent MAY stay `PENDING` or
   `BLOCKED`, but the labor result is never deleted or rejected.
5. The child must be upgraded first only when its result must be re-executed,
   modified, repaired, or regenerated, or when the child's own current
   runtime or current evidence is required.

## Repair tree and conversation depth

1. Parent and child maintain separate `legacy-review-repair` trees in their
   own roots. The parent's repair step reviews only parent-owned completed
   steps and parent-owned outputs.
2. Recursion in the task-DAG does not grant deeper conversation authority.
   `DIRECT`, `FLAT`, and `HIERARCHICAL` remain the valid execution modes. L2
   is terminal; L3 and deeper conversations are prohibited.
3. Use `DIRECT` when the L0 operator can complete the bounded repair
   directly. Use `FLAT` for one terminal L1 repair executor that creates no
   L2. Use `HIERARCHICAL` only when repair modules are independent and
   independently verifiable; the L1 proposal must be confirmed by L0 before
   any L2 is created or dispatched. Multiple repair substeps do not by
   themselves justify `HIERARCHICAL` mode.

## Upgrade dispositions

Every source inspection MUST end in exactly one disposition:

- `READY_FOR_REBUILD`: source is readable, bounded, and sufficient for the
  guarded in-place rebuild;
- `BLOCKED`: a required identity, path, authorization, evidence, repository
  policy, or current writer is unavailable;
- `INVALID_BRIEF`: a source-derived task or step brief violates the current
  schema or mode/role/work-type/level contract;
- `UNKNOWN`: source facts cannot be established from read-only evidence.

The skill MUST NOT convert `BLOCKED`, `INVALID_BRIEF`, or `UNKNOWN` into a
successful rebuild.

## Step mapping

Every old step MUST get one mapping record:

```yaml
legacy_step_id: <old step id>
new_step_id: <current step id>
source_brief_path: upgrade-source/<generation>/step-briefs/<file>
legacy_status: COMPLETED | INCOMPLETE | UNKNOWN | BLOCKED
completion_claim_disposition: VERIFIED_CLAIM | UNVERIFIED_CLAIM | NOT_CLAIMED
result_correctness: NOT_REVIEWED
repair_required: true | false
```

A source step marked completed is only a completion claim. Verify only that
the claim is readable, bound to the source step identity, and consistent
with the captured source manifest. `result_correctness` MUST be recorded as
`NOT_REVIEWED`. The skill MUST NOT write current `ACCEPTED`, score old
results, or grade old quality. A missing, contradictory, or unbound
completion claim MUST remain `INCOMPLETE`, `UNKNOWN`, or `BLOCKED`.
Completion MUST NOT be inferred from checkboxes, file names, directory
names, `TASK.md`, `INDEX`, metadata, or a projection-only status.

Every rebuilt step brief MUST pass the current `execution_mode`, structured
`brief_role`, `work_type`, and `assigned_level` validation before any task,
child, dispatch, receipt, or event write. A violation returns
`INVALID_BRIEF` with a stable reason code and exact field paths.

## Current canonical rebuild

The guarded operation rebuilds the current task contract, step briefs,
runtime, events, receipts, projections, and readback artifacts inside the
same original task root. The skill MUST NOT hand-construct canonical
`TASK.md`, `INDEX`, metadata, `runtime/state.yaml`, events, receipts, or
projection files. The rebuild enters the current schema, event, receipt,
projection, and readback chain with freshly established identities, while
the preserved source stays sealed under `upgrade-source/<generation>/`.

## Final `legacy-review-repair` step

1. Append one final top-level step named `legacy-review-repair` after all
   rebuilt source steps. Do not insert it into the old step order and do not
   overwrite any old completion claim.
2. The final step MUST reference a bounded `repair-plan.yaml`. The plan MUST
   contain exactly one repair substep for every old step whose completion
   claim is `VERIFIED_CLAIM` or `UNVERIFIED_CLAIM`.
3. Each repair substep MUST contain: `legacy_step_id` and `new_step_id`; the
   original output manifest and digest bindings; one bounded review
   question; exact allowed repair paths; the expected new artifact or
   revision; a stop condition; the evidence format and readback
   requirement; the acceptance owner; whether full rebuild is allowed; and
   the closed outcome set.
4. The closed outcomes are exactly: `RETAIN_AFTER_REVIEW`, which retains the
   output after review and binds new review evidence; `REPAIR_REQUIRED`,
   which produces a new artifact or revision with new evidence in the
   current task; `REBUILD_REQUIRED`, which redoes the work in the current
   task without inheriting the old output. Open-ended wording such as
   “适当修复”、“完成相关工作” or “视情况处理” is prohibited.
5. Repair outputs MUST be current artifacts or current revisions. They MUST
   NOT overwrite anything under `upgrade-source/<generation>/` and MUST NOT
   mark an old output as the current correct result. Old `output/` content
   becomes current `output/` only through a guarded restore that follows an
   explicit `RETAIN_AFTER_REVIEW` with new evidence and readback.
6. Version increments of repair outputs follow the artifact version lineage
   rules above.

## Failure and recovery

1. Failure at any phase MUST preserve the source envelope, source manifest,
   path map, transaction journal, recovery marker, and readback evidence.
2. Silent rollback, deleting old source, overwriting the failure scene, or
   claiming success is prohibited.
3. A failed transaction MUST NOT be reported as an executable current
   canonical task.
4. Continuation, repair, or closure of a failed transaction is a separate
   guarded recovery operation. The skill MUST NOT perform ad-hoc recovery
   with manual file edits.

## Mandatory stop conditions

Stop with a structured non-success before current canonical writes when any
condition holds:

- the source root is ambiguous or outside the authorized scope;
- the source task is being written, or has dirty/lock/recovery state;
- the original task root already contains an unrecorded `upgrade-source/`
  generation or upgrade journal;
- the source manifest cannot be produced completely or read back;
- an unsafe symlink, path escape, secret-like content outside `input/`, or
  unreadable file is discovered;
- the old task's objective, step identity, logical task id, or source
  mapping cannot be determined;
- a current brief fails the current schema;
- the repository/worktree/branch/target is unclear;
- the upgrade transaction lacks complete identity, budget, repository
  policy, CAS, or recovery boundary;
- an old completion claim has no bindable evidence;
- the repair plan cannot generate a unique substep for every old completed
  step;
- the current canonical writer, receipt, event, or readback entry point is
  not implemented;
- any move, write, readback, or digest check inside the transaction fails.

If a source envelope was already captured before a later stop, retain it as
read-only evidence, record the recovery marker, and mark the upgrade
`BLOCKED`; a partially migrated task root MUST NOT be reported as an
upgraded current canonical task.

## Completion and acceptance boundary

The upgrade is not complete when the rebuild merely finishes. The upgrade is
complete only when:

1. the source envelope manifest and readback are valid;
2. every source step has a mapping disposition;
3. every migrated brief passes the current schema;
4. the repair plan has one bounded substep for every applicable completed
   source step;
5. repair outputs have current evidence, receipts, digests, and readback;
6. current acceptance is produced by the guarded lifecycle, never copied
   from old completion claims;
7. the original task root, the verifiable logical task id, and external
   root references are unchanged;
8. subtask dispositions and recursive readbacks are recorded;
9. only source namespaces bound to a manifest, a generation, a journal, and
   a readback exist inside the original task directory;
10. current event replay and projections are coherent.

The current task MUST NOT enter `ACCEPTED`, `SUCCEEDED`, or release-ready
merely because the old task marked steps completed.

## Comparison with the old compatibility approach

The old compatibility approach refuses or diagnoses legacy tasks and leaves
them untouched. This skill adds a controlled in-place reconstruction path:

- the original task root and the verifiable logical task id are preserved,
  so external root references stay valid;
- old files are digest-bound under `upgrade-source/<generation>/`, independent
  of projections or chat history;
- the task re-enters the current schema, event, receipt, projection, and
  readback chain inside the same root;
- old completion claims remain claims rather than correctness proof;
- repair is appended as one explicit final step with one closed substep per
  old completed source step;
- retain, repair, and rebuild are explicit outcomes;
- subtask output and labor results are preserved and can bind as parent
  input or working baseline without forcing child upgrade.

The cost is a guarded transaction with journal, CAS, recovery, and readback;
extra storage under `upgrade-source/`; secret/path/symlink screening;
per-step evidence work; and `BLOCKED`/`UNKNOWN` results when legacy
evidence is insufficient. These costs are required to avoid silently
promoting invalid legacy state.

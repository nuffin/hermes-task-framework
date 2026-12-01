# Legacy upgrade record schema

This reference defines the canonical JSON record shapes used by the stable-root
`task-legacy-upgrade-repair` guarded operation: source envelopes under
`upgrade-source/<generation>/` inside the original task root, the transaction
journal, subtask inventory, inherited result bindings, and the repair plan.
These records are source evidence and planning data; they are not runtime
event or acceptance authority. `source-manifest.json` is the canonical
manifest; YAML views and README files, when generated, are derived views only
and never authority.

All records are JSON. Example values are illustrative; field presence and
semantics are normative. The guarded operation described in the skill owns
producing and reading these records — the skill itself never hand-writes
them.

## Historical source authority vs current canonical runtime

Every record below separates two authorities:

- **historical source authority** — what was true before the upgrade, sealed
  under `upgrade-source/<generation>/` and excluded from current event
  replay, current acceptance, current output discovery, and ordinary worker
  writes;
- **current canonical runtime** — the task contract, steps, events,
  receipts, and readback rebuilt in place inside the same original task root
  by the guarded operation.

The records bind the two through digests and path maps, but a preserved
source object never becomes a current fact by itself, and preserved old
events/receipts/attempts are never replayed as current facts. Old
`TASK.md`, `INDEX`, metadata, README, checkboxes, projections, and old
runtime state are captured as source evidence, never treated as canonical
fact.

## `source-manifest.json`

Stored at `upgrade-source/<generation>/source-manifest.json`. Canonical
manifest of the generation envelope.

```json
{
  "schema": "task-framework/legacy-upgrade-source-manifest",
  "version": "2",
  "manifest_id": "sm-<8-hex>",
  "generation": {
    "generation_id": "20261202-024013",
    "directory": "upgrade-source/20261202-024013",
    "captured_at": "2026-12-02T02:40:13+08:00",
    "captured_at_timezone": "+08:00",
    "upgrade_kind": "legacy-task-rebuild-in-place",
    "append_only": true,
    "task_root_unchanged": true
  },
  "source_task": {
    "task_id": "20260801-120000.report-d4e5f6",
    "task_name": "report",
    "root": "/absolute/path/to/task-root",
    "root_unmodified": true,
    "directory_name_preserved": true,
    "format": "legacy",
    "discovered_at": "2026-12-02T02:40:10+08:00"
  },
  "capture": {
    "actor": "<process/session identity>",
    "read_only_completed": true,
    "no_follow": true,
    "containment_verified": true,
    "readback": {
      "source_envelope_digest": "<lowercase sha256>",
      "manifest_readback_ok": true
    }
  },
  "input_inventory": {
    "retained_in_place": true,
    "no_input_content_copied": true,
    "lstat_entries": [
      {
        "path": "input/data.csv",
        "file_type": "regular",
        "size": 1024,
        "digest": "<lowercase sha256>",
        "digest_allowed": true
      },
      {
        "path": "input/linked.bin",
        "file_type": "symlink",
        "link_text": "../shared/linked.bin",
        "link_kind": "relative",
        "size": 0,
        "followed": false,
        "target_resolved": null
      },
      {
        "path": "input/token.txt",
        "file_type": "regular",
        "size": 64,
        "secret_like": true,
        "content_recorded": false,
        "note": "in-place input secret; lstat only; never serialized"
      }
    ]
  },
  "files": [
    {
      "entry_id": "sm-<8hex>-f001",
      "category": "task-document",
      "original_relative_path": "TASK.md",
      "stored_relative_path": "upgrade-source/20261202-024013/task-documents/TASK.md",
      "file_type": "regular",
      "size": 3072,
      "sha256": "<lowercase sha256>",
      "byte_preserving": true,
      "migration_disposition": "CAPTURED",
      "migration_reason": "legacy task-level status conflicts with current spec",
      "path_map_binding": "pm-001"
    },
    {
      "entry_id": "sm-<8hex>-f002",
      "category": "output-manifest",
      "original_relative_path": "output/manifest.json",
      "stored_relative_path": "upgrade-source/20261202-024013/output-manifests/manifest.json",
      "file_type": "regular",
      "size": 512,
      "sha256": "<lowercase sha256>",
      "byte_preserving": true,
      "migration_disposition": "CAPTURED",
      "migration_reason": "referenced by a completion claim",
      "path_map_binding": "pm-002"
    }
  ],
  "symlinks": [
    {
      "entry_id": "sm-<8hex>-s001",
      "link_object_path": "evidence/old-run.log",
      "original_link_text": "../shared/old-run.log",
      "relocated_link_text": "upgrade-source/20261202-024013/output-manifests/../../../shared/old-run.log",
      "link_kind": "relative",
      "stored_relative_path": "upgrade-source/20261202-024013/output-manifests/old-run.log",
      "repair_reason": "link object relocated with its source directory; relative link text must stay relative",
      "path_map_binding": "pm-003",
      "target_status": "MISSING",
      "target_checked": false,
      "target_preserved": true,
      "note": "target existence does not affect link object preservation"
    }
  ],
  "excluded": [
    {
      "path": "cache/tmp-01",
      "reason_code": "SYMLINK_ANCESTOR"
    },
    {
      "path": "credentials.env",
      "reason_code": "SECRET_REDACTED",
      "marker": "[REDACTED]"
    },
    {
      "path": "output/unreferenced/",
      "reason_code": "UNREFERENCED"
    }
  ],
  "subtask_inventory_ref": "subtask-inventory.json",
  "path_map_ref": "path-map.json"
}
```

Rules:

- `generation` is the source capture time of the upgrade transaction
  (`YYYYMMDD-HHMMSS`); `captured_at` carries the precise time and timezone.
  Generations are append-only: an existing generation is never overwritten.
- `source_task.root` is the original task root; it stays in place. The
  manifest never describes a sibling task root.
- `input_inventory` records lstat-level facts only. Symlink entries record
  link metadata without following; `followed` is `false`. Secret-like input
  entries record `content_recorded: false` and never a value, digest of the
  secret content, or target detail. `digest` is present only when safe and
  allowed. No `input/` content is copied into the envelope.
- `files` entries are byte-preserving ordinary files captured by the closed
  source allowlist; every entry carries a SHA-256, a migration disposition,
  a migration reason, an entry id, and a path-map binding.
- `excluded` entries carry stable reason codes:
  `SECRET_REDACTED | SYMLINK_REFUSED | SYMLINK_ANCESTOR | PATH_ESCAPE |
  UNPARSEABLE_VERSION | UNREFERENCED | UNSUPPORTED | DIRECTORY_BLOCKED`.
  Items retained in place inside `input/` never appear here.
- Secret values never appear anywhere in this manifest, including nested
  fields.

## `task-summary.json`

Derived, read-only summary of the source task. Never source authority,
never canonical runtime state.

```json
{
  "schema": "task-framework/legacy-upgrade-task-summary",
  "version": "2",
  "source_task_id": "20260801-120000.report-d4e5f6",
  "source_task_root": "/absolute/path/to/task-root",
  "source_generation": "upgrade-source/20261202-024013",
  "objective": "<string>",
  "in_scope": ["<string>"],
  "out_of_scope": ["<string>"],
  "steps": [
    {
      "legacy_step_id": "step-01",
      "title": "<string>",
      "legacy_status": "COMPLETED",
      "completion_claim_disposition": "VERIFIED_CLAIM",
      "result_correctness": "NOT_REVIEWED"
    }
  ]
}
```

`source_task_root` always names the original root; the summary never
introduces a sibling task root and never presents the untouched legacy
state as the upgrade outcome.

## `path-map.json`

Binds every captured object's original relative path to its stored
location and records symlink link-text repair.

```json
{
  "schema": "task-framework/legacy-upgrade-path-map",
  "version": "2",
  "source_generation": "upgrade-source/20261202-024013",
  "source_manifest_digest": "<lowercase sha256>",
  "source_task_root": "/absolute/path/to/task-root",
  "bindings": [
    {
      "binding_id": "pm-001",
      "original_relative_path": "TASK.md",
      "stored_relative_path": "upgrade-source/20261202-024013/task-documents/TASK.md",
      "object_kind": "regular",
      "sha256": "<lowercase sha256>"
    },
    {
      "binding_id": "pm-003",
      "object_kind": "symlink",
      "original_relative_path": "evidence/old-run.log",
      "stored_relative_path": "upgrade-source/20261202-024013/output-manifests/old-run.log",
      "original_link_text": "../shared/old-run.log",
      "relocated_link_text": "upgrade-source/20261202-024013/output-manifests/../../../shared/old-run.log",
      "link_kind": "relative",
      "link_kind_preserved": true,
      "repair_reason": "link object relocated with its source directory; relative link text must stay relative",
      "target_status": "MISSING",
      "target_checked": false,
      "link_object_preserved": true
    }
  ]
}
```

Rules:

- A relative link text is relocated to a relative link text; an absolute
  link text is preserved verbatim. The relocated link text must resolve
  against the guarded path map; a source symlink that cannot be safely
  relocated fails closed with reason code `SYMLINK_REFUSED`.
- Target existence, readability, or resolvability never deletes or skips the
  link object; the link object is preserved and recorded regardless.
- Every file/symlink entry in `source-manifest.json` references its
  `path_map_binding` by `binding_id`.

## `subtask-inventory.json`

Parent subtask inventory with verifiable creation provenance and the
current-scope disposition. Stored inside the parent generation envelope
(referenced by `subtask_inventory_ref`).

```json
{
  "schema": "task-framework/legacy-upgrade-subtask-inventory",
  "version": "2",
  "parent_task_id": "20260801-120000.report-d4e5f6",
  "parent_task_root": "/absolute/path/to/task-root",
  "source_generation": "upgrade-source/20261202-024013",
  "subtasks": [
    {
      "child_root": "/absolute/path/to/tasks/20260910-000000.render-987abc",
      "child_task_id": "20260910-000000.render-987abc",
      "binding_kind": "parent_child_event_binding",
      "creation_provenance": "PARENT_REQUESTED",
      "provenance_sources": ["child-create receipt <receipt-id>", "child contract"],
      "provenance_verified": true,
      "child_snapshot_id": "snap-<id>",
      "disposition": "UPGRADE_NOW",
      "disposition_reason": "parent current acceptance depends on child current runtime",
      "default_disposition": "UPGRADE_NOW",
      "disposition_overridden": false,
      "recursive_readback": {
        "status": "PENDING",
        "child_generation": null,
        "child_source_manifest_digest": null
      },
      "controller_binding": {
        "controller_directory": "20261202-024530.legacy-upgrade-controller-a1b2c3",
        "controller_task_id": "20261202-024530.legacy-upgrade-controller-a1b2c3",
        "controller_contract": {
          "parent_task_id": "20260801-120000.report-d4e5f6",
          "target_task_id": "20260801-120000.report-d4e5f6",
          "target_task_root": "/absolute/path/to/task-root",
          "target_operation": "legacy-task-upgrade-repair",
          "source_snapshot_id": "snap-<id>",
          "source_generation": "upgrade-source/20261202-024013",
          "allowed_paths": ["<task-root>", "<child-root>"],
          "allowed_operations": ["source-capture", "in-place-rebuild", "readback"],
          "expected_parent_epoch": 3,
          "expected_parent_revision": 1,
          "controller_role": "legacy-upgrade-controller",
          "creation_generation": "20261202-024013",
          "controller_identity": "<controller identity>"
        }
      }
    },
    {
      "child_root": "/absolute/path/to/tasks/20260912-000000.survey-11a2b3",
      "child_task_id": "20260912-000000.survey-11a2b3",
      "binding_kind": "child_create_receipt",
      "creation_provenance": "USER_REQUESTED",
      "provenance_sources": ["canonical child-create receipt <receipt-id>"],
      "provenance_verified": true,
      "child_snapshot_id": "snap-<id>",
      "disposition": "DEFERRED_LAZY_UPGRADE",
      "disposition_reason": "user-confirmed child output inherited as parent current input; child upgrade deferred until execution or child current acceptance is required",
      "default_disposition": "DEFERRED_LAZY_UPGRADE",
      "disposition_overridden": false,
      "inherited_result_binding_ref": "irb-001",
      "recursive_readback": {
        "status": "NOT_STARTED",
        "child_generation": null,
        "child_source_manifest_digest": null
      }
    },
    {
      "child_root": "/absolute/path/to/tasks/20260915-000000.export-77c4d5",
      "child_task_id": "20260915-000000.export-77c4d5",
      "binding_kind": "child contract",
      "creation_provenance": "PARENT_REQUESTED",
      "provenance_sources": ["child contract <path>"],
      "provenance_verified": true,
      "child_snapshot_id": "snap-<id>",
      "disposition": "IGNORED_FOR_CURRENT_SCOPE",
      "disposition_reason": "outside current parent scope; output and labor results preserved, not rejected",
      "default_disposition": "UPGRADE_NOW",
      "disposition_overridden": true,
      "override_reason": "parent contract current scope excludes this child; later scope change may reroute",
      "recursive_readback": {
        "status": "NOT_STARTED",
        "child_generation": null,
        "child_source_manifest_digest": null
      }
    }
  ]
}
```

Rules:

- `creation_provenance` MUST come from the child contract, a canonical
  `child-create` receipt, or a parent-child event binding — never from
  directory names, chat logs, `TASK.md`, README, or task descriptions. It
  only sets the default disposition; it grants no acceptance, current
  output, or runtime authority.
- `disposition` is exactly one of `UPGRADE_NOW`, `DEFERRED_LAZY_UPGRADE`,
  `IGNORED_FOR_CURRENT_SCOPE`. Overrides must record `disposition_overridden`
  and `override_reason`.
- Controller children, earlier-generation controllers, and controller
  runtime files are excluded from this inventory by canonical controller
  role, target task id, and generation binding — never by directory name
  alone. A controller created for the current generation is not discovered
  by the current pre-upgrade snapshot.
- The parent upgrade captures only parent-owned source; user subtasks are
  never copied into the parent envelope. Each `UPGRADE_NOW` child runs the
  same stable-root upgrade in its own root with its own generation,
  snapshot, journal, manifest, receipt, readback, and its own fresh
  controller child named by the current canonical naming function
  (`YYYYMMDD-HHMMSS.legacy-upgrade-controller-<6-hex-digit hash>`).
- Parent and child maintain separate `legacy-review-repair` trees; recursion
  in the task-DAG grants no deeper conversation authority (L2 terminal, L3
  prohibited).
- A circular parent link, duplicate child identity, path escape,
  unclassifiable subtask, or controller binding conflict returns `BLOCKED`
  with reason code `RECURSION_BOUNDARY_UNDETERMINED`; a child directory is
  never moved wholesale into the parent envelope.

## `inherited-result-binding.json`

Binds a user-confirmed child output or subtask labor result as parent
current input or existing working baseline, without upgrading the child.

```json
{
  "schema": "task-framework/legacy-upgrade-inherited-result-binding",
  "version": "2",
  "binding_id": "irb-001",
  "parent_task_id": "20260801-120000.report-d4e5f6",
  "parent_task_root": "/absolute/path/to/task-root",
  "parent_step_id": "step-02",
  "parent_input_role": "current_input",
  "child_task_id": "20260912-000000.survey-11a2b3",
  "child_task_root": "/absolute/path/to/tasks/20260912-000000.survey-11a2b3",
  "creation_provenance": "USER_REQUESTED",
  "user_confirmation": {
    "confirmed": true,
    "confirmed_by": "<user identity>",
    "confirmed_at": "2026-11-20T10:12:00+08:00",
    "confirmation_evidence": "session record <id>"
  },
  "result_kind": "artifact",
  "artifact_reference": {
    "repository": null,
    "worktree": null,
    "path": "/absolute/path/to/tasks/20260912-000000.survey-11a2b3/output/survey-v3rev2.md",
    "artifact_family": "survey",
    "source_filename": "survey-v3rev2.md",
    "source_version": "v3rev2",
    "digest": "<lowercase sha256>"
  },
  "labor_result_reference": {
    "repository": "/absolute/path/to/repo",
    "worktree": "/absolute/path/to/repo/worktrees/writer-01",
    "branch": "feat/some-feature",
    "path_scope": ["src/report/"],
    "diff_digest": "<lowercase sha256>",
    "commit_sha": "<40-hex commit sha>",
    "readback_digest": "<lowercase sha256>"
  },
  "allowed_usage": {
    "access": "read",
    "continued_modification": false,
    "scope": "parent step-02 input only"
  },
  "evidence_adjudication": "MANUAL",
  "auto_accepted": false,
  "child_upgraded": false
}
```

Rules:

- For an artifact result, `artifact_reference` carries the path, artifact
  family, source filename/version, and digest. For a labor result produced
  in an authorized repository/worktree, `labor_result_reference` carries the
  repository, worktree, branch, path scope, and the diff/commit/readback
  digest. Exactly one of the two references is populated per binding.
- The binding admits the inherited result into the parent's current
  acceptance scope but never converts it into child current acceptance, and
  never records the child as upgraded or accepted
  (`child_upgraded: false` unless the child has its own upgrade record).
- `evidence_adjudication` is `MANUAL`; `auto_accepted` is `false`. Evidence
  sufficiency is decided by human review; the system MUST NOT auto-accept.
  While unadjudicated, the parent may stay `PENDING` or `BLOCKED`, but the
  labor result is never deleted or rejected.
- The upgrade MUST NOT reset, checkout, clean, delete, overwrite, or roll
  back the referenced labor result.
- Record identity lives here and in the parent's upgrade record — no
  dedicated upgrade event is invented in the current event stream.

## `transaction-journal.json`

Append-only transaction journal of the guarded upgrade, written in the task
root's controlled namespace.

```json
{
  "schema": "task-framework/legacy-upgrade-transaction-journal",
  "version": "2",
  "journal_id": "tj-<id>",
  "upgrade_kind": "legacy-task-rebuild-in-place",
  "task_root": "/absolute/path/to/task-root",
  "source_generation": "upgrade-source/20261202-024013",
  "controller_task_id": "20261202-024530.legacy-upgrade-controller-a1b2c3",
  "actor": "<process/session identity>",
  "budget": {
    "total": 3600,
    "spent": 1250,
    "unit": "seconds"
  },
  "entries": [
    {
      "entry_id": "tj-<id>-e001",
      "phase": "source-capture",
      "operation": "pre-upgrade-snapshot",
      "recorded_at": "2026-12-02T02:40:13+08:00",
      "status": "COMPLETED",
      "source_manifest_digest": "<lowercase sha256>",
      "readback_digest": "<lowercase sha256>"
    },
    {
      "entry_id": "tj-<id>-e002",
      "phase": "rebuild",
      "operation": "write-contract",
      "recorded_at": "2026-12-02T02:44:05+08:00",
      "status": "COMPLETED",
      "cas": {
        "expected_epoch": 3,
        "expected_revision": 1,
        "observed_epoch": 3,
        "observed_revision": 1
      }
    },
    {
      "entry_id": "tj-<id>-e003",
      "phase": "rebuild",
      "operation": "write-events",
      "recorded_at": "2026-12-02T02:44:06+08:00",
      "status": "FAILED",
      "error_code": "READBACK_MISMATCH",
      "failure_preserved": {
        "source_envelope_retained": true,
        "manifest_retained": true,
        "path_map_retained": true,
        "journal_retained": true,
        "recovery_marker_written": true,
        "readback_evidence_retained": true
      }
    }
  ]
}
```

Rules:

- The journal is append-only; entries are never rewritten.
- Every entry carries a phase, operation, timestamp, and status. Failed
  entries carry a stable `error_code` and a `failure_preserved` block.
- CAS fields record expected/observed epoch and revision for guarded
  in-place writes.
- No entry introduces a dedicated upgrade event into the current event
  stream; upgrade identity stays in this journal, the upgrade record, the
  receipt, and the recovery marker.

## `recovery-marker.json`

Marks a failed upgrade transaction and its allowed continuation.

```json
{
  "schema": "task-framework/legacy-upgrade-recovery-marker",
  "version": "2",
  "marker_id": "rm-<id>",
  "task_root": "/absolute/path/to/task-root",
  "source_generation": "upgrade-source/20261202-024013",
  "journal_id": "tj-<id>",
  "status": "FAILED",
  "failed_at": "2026-12-02T02:44:06+08:00",
  "error_code": "READBACK_MISMATCH",
  "preserved": {
    "source_envelope": true,
    "source_manifest": true,
    "path_map": true,
    "journal": true,
    "readback_evidence": true
  },
  "allowed_continuation": "guarded-recovery-operation-only",
  "silent_rollback": false,
  "claimed_success": false
}
```

Rules:

- Recovery markers are written on failure and cleared only by a guarded
  recovery operation.
- Continuation, repair, or closure of the failed transaction is a separate
  guarded recovery operation; manual ad-hoc cleanup is prohibited.
- A task root with an unresolved recovery marker blocks further upgrade
  attempts (stop condition) until it is resolved by the guarded recovery
  operation.

## `repair-plan.yaml`

Bounded repair plan for the final `legacy-review-repair` step, one substep
per applicable old completed step. The plan is planning data, not runtime
event authority. It is stored in the current task's controlled namespace
and references the generation envelope.

```yaml
schema: task-framework/legacy-repair-plan
version: "2"
upgrade_kind: legacy-task-rebuild-in-place
task_root: /absolute/path/to/task-root
task_id: 20260801-120000.report-d4e5f6
source_generation: upgrade-source/20261202-024013
source_manifest_digest: <lowercase sha256>
repair_step_id: legacy-review-repair
substeps:
  - substep_id: repair-step-01
    legacy_step_id: step-01
    new_step_id: step-01
    source_output_manifest: upgrade-source/20261202-024013/output-manifests/manifest.json
    source_output_digest: <lowercase sha256>
    artifact_family: survey
    selected_source_filename: survey-v3rev2.md
    selected_source_version: v3rev2
    review_question: "Does the retained survey output still satisfy the current acceptance criteria?"
    allowed_paths: ["<task-root>/output/"]
    expected_output: "v4rev1 survey artifact or RETAIN_AFTER_REVIEW of survey-v3rev2.md"
    stop_condition: "closed executable predicate"
    evidence:
      format: "current artifact manifest schema"
      readback_required: true
    acceptance_owner: "L0 operator"
    full_rebuild_allowed: true
    allowed_outcomes:
      - RETAIN_AFTER_REVIEW
      - REPAIR_REQUIRED
      - REBUILD_REQUIRED
```

Rules:

- Every `VERIFIED_CLAIM` and `UNVERIFIED_CLAIM` in the source summary has
  exactly one substep; every substep has a unique `substep_id` and
  `legacy_step_id`.
- Outcomes are closed: `RETAIN_AFTER_REVIEW`, `REPAIR_REQUIRED`,
  `REBUILD_REQUIRED`. Open-ended instructions are prohibited.
- Repair outputs are current artifacts or revisions; they never overwrite
  the generation envelope.
- Old `output/` content becomes current `output/` only through a guarded
  restore following `RETAIN_AFTER_REVIEW` with new evidence and readback.

## Output version lineage records

Appended to the generation's `output-manifests/` namespace and the current
output manifest to record `vX`/`vXrevY` version transitions.

```json
{
  "schema": "task-framework/legacy-upgrade-version-lineage",
  "version": "2",
  "task_root": "/absolute/path/to/task-root",
  "source_generation": "upgrade-source/20261202-024013",
  "artifact_family": "survey",
  "source_filename": "survey-v3rev2.md",
  "source_version": "v3rev2",
  "selected_latest": true,
  "selection_rule": "highest numeric version parsed from filename X and Y fields",
  "naming_parse": {
    "major": 3,
    "revision": 2,
    "parsed_from": "filename numeric fields",
    "unambiguous": true
  },
  "new_filename": "survey-v4rev1.md",
  "new_version": "v4rev1",
  "version_transition": "v3rev2 -> v4rev1",
  "outcome": "REPAIR_REQUIRED",
  "historical_versions_preserved": ["survey-v1.md", "survey-v2rev1.md", "survey-v3rev1.md"],
  "branch_reconstruction": "OUT_OF_SCOPE"
}
```

Rules:

- Only the numerically latest version of an artifact family is reviewed;
  file order parses the numeric `X`/`Y` fields in file names, not directory
  or discovery order.
- New or modified outputs increment from the selected latest major version:
  `vX` -> `v(X+1)rev1` (`v1` -> `v2rev1`; `v1rev3` -> `v2rev1`; `v2` ->
  `v3rev1`); further same-major revisions increment `rev` (`v3rev1`,
  `v3rev2`, `v3rev3`). New file names carry the full `vXrevY` fields.
- `RETAIN_AFTER_REVIEW` without a new or modified file keeps the original
  filename and version.
- When the latest version cannot be uniquely determined (missing version,
  unparseable format, family conflict), the upgrade returns `BLOCKED`
  (`UNPARSEABLE_VERSION`); the version number is never guessed and no
  branch is selected.
- Files outside versioned artifact families are never auto-renamed.
- Version branch reconstruction is out of scope; unselected historical
  versions remain preserved as-is.

## Upgrade record

Controlled metadata bound to the current rebuilt task. It binds the upgrade
identity to the current runtime; it is not an event.

```json
{
  "schema": "task-framework/legacy-upgrade-record",
  "version": "2",
  "upgrade_kind": "legacy-task-rebuild-in-place",
  "task_root": "/absolute/path/to/task-root",
  "task_id": "20260801-120000.report-d4e5f6",
  "source_task_id": "20260801-120000.report-d4e5f6",
  "source_task_root": "/absolute/path/to/task-root",
  "source_manifest_digest": "<lowercase sha256>",
  "source_format": "legacy",
  "source_capture_readback": "<lowercase sha256>",
  "upgrade_revision": 1,
  "source_generation": "upgrade-source/20261202-024013",
  "controller_task_id": "20261202-024530.legacy-upgrade-controller-a1b2c3",
  "journal_id": "tj-<id>",
  "receipt_ref": "<receipt id of the guarded upgrade operation>",
  "readback_refs": ["<readback id list>"],
  "inherited_result_binding_refs": ["irb-001"]
}
```

Rules:

- The task root and the verifiable logical task id are the original ones;
  no sibling root or new task identity replaces them. Runtime identities
  (epoch, event ids, receipt ids, attempt ids, evidence bindings) are
  re-established by the current canonical rebuild.
- Upgrade identity lives here, in the journal, the receipt, and the
  recovery marker — never in an invented lifecycle event.
- Old completion claims never satisfy current acceptance; acceptance is
  produced only by the current guarded lifecycle.

## Receipt and readback references

The guarded upgrade operation emits a receipt and readback artifacts under
the current receipt/readback rules:

- **receipt** — operation result, digest bindings (source manifest, path
  map, journal, upgraded artifacts), CAS values, actor identity, and
  outcome; identified by receipt id.
- **readback** — post-write reads proving the rebuilt canonical content and
  the preserved envelope match expectations: source envelope digest match,
  manifest digest match, path map binding match, current event/receipt/
  projection digest match, and recursive disposition readback for
  `UPGRADE_NOW` children.

A receipt claiming success without matching readbacks is invalid. The
record shapes above distinguish:

- **historical source authority** (`source-manifest.json`, `path-map.json`,
  `task-summary.json`, version lineage records, generation envelope) from
  **current canonical runtime** (contract, steps, events, receipts,
  projections, readback rebuilt in place);
- **parent input binding** (`inherited-result-binding.json` — what the
  parent consumes as current input/working baseline) from **child current
  acceptance** (only ever produced by the child's own current guarded
  lifecycle, never by the parent's binding or by an inherited result).

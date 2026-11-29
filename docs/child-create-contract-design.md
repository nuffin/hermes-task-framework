# Canonical nested `child-create` contract design

Status: design-only handoff. This document does not implement the operation.

Labels used below:

- **[CONFIRMED]**: semantics fixed by the parent brief/user confirmation.
- **[CURRENT]**: observed in this worktree at `HEAD`.
- **[TARGET]**: the proposed contract that B/C/D must implement.
- **[BLOCKED]**: a fact or authority not established by the inspected source; do not infer it during implementation.

## 1. Scope and non-goals

**[CONFIRMED]** `child-create` is one reusable canonical operation. It creates one child task under one canonical parent. It defaults to first-level creation. A deeper child is allowed only with an explicit, current confirmation/authorized input. The physical layout is tree-isomorphic: every child is directly below its selected parent's `subtasks/` directory. The operation emits `CHILD_CREATED`, writes a child-create receipt bound to the parent identity/epoch/CAS and child identity, and performs canonical bidirectional binding/readback. There is no legacy fallback.

**[TARGET]** The operation is a Phase 3 guarded write. It does not modify the parent contract or any human-facing projection directly. It appends one fact to the parent event stream and bootstraps one child canonical tree, including the child's own `CREATED` event and bootstrap receipt. Reducer-owned projections are refreshed only through the canonical runtime writer.

**Non-goals:** migration of old child directories; hand-moving or renaming a child; parent completion/acceptance; automatic child creation from TODOs, checkboxes, manifests, or worker text; deletion; push/merge/deploy; database changes; PS-repository changes.

## 2. Current source facts and gaps

The inspected `HEAD` is `906c71e3a7794f858cf8c6769cdf590b5a666555` on `l2/A-child-contract`.

- **[CURRENT]** `schema/core.py` has strict unknown-field validation. `task-contract/v1` already accepts optional `parent_task_id`, but has no canonical depth, parent epoch/revision, parent root, or child-link fields. `runtime-event/v1` has a closed event enum without `CHILD_CREATED`. Receipt kinds are closed and have no `child-create` kind. See `schema/core.py:94-101,254-297`.
- **[CURRENT]** `phase2/runtime.py` owns `EventStore`, epoch checks, append-only events, reducer replay, source/projection manifests, path safety, and readback. Epoch changes only for `REOPENED`/`CONTINUED`; ordinary events must use the current epoch. `StateReducer.apply` has no `CHILD_CREATED` branch. See `phase2/runtime.py:62-68,499-511,526-665,719-846,1172-1299`.
- **[CURRENT]** `phase2/mutation.py` owns the writer transaction, event creation, receipt creation, index refresh, and recovery behavior. The transaction is single-root today, and `_mutate` has expected-epoch but not an explicit expected-revision argument. See `phase2/mutation.py:164-201,273-385`.
- **[CURRENT]** `phase3/registry.py` is the command authority. It exposes no `child-create`; `CommandSpec.contract()` declares CAS/readback/pipeline metadata and `_COMMON_ERRORS` includes `EPOCH_CONFLICT`, `CAS_CONFLICT`, `PATH_ESCAPE`, and replay errors. See `phase3/registry.py:70-129,132-161`.
- **[CURRENT]** `phase3/service.py` is the public guarded dispatcher. It requires valid process/session provenance and model provenance (with optional opaque invocation metadata), rejects symlink/path escapes, requires canonical files, performs readback, and refuses legacy-only trees. See `phase3/service.py:48-73,178-237,260-327`.
- **[CURRENT]** `phase3/cli.py` exposes the registry's implemented commands and constructs actor identity from explicit/resolver inputs. It has no child-create parser or dispatch branch. See `phase3/cli.py:24-71,87-120,123-215`.
- **[CURRENT]** compatibility `manage_task.py create --parent` creates a direct `parent/subtasks/<timestamp>.<slug>-<hash6>` directory, writes compatibility metadata (`parent_hash`, `parent_path`, `is_subtask`, `depth: 1`), and rejects a parent already under `subtasks`. This is compatibility evidence, not the canonical child-create contract. See `manage_task.py:283-323,738-817` and `tests/test_nested_subtasks.py:55-85`.
- **[CURRENT]** `task_api.py` discovers direct children physically and only includes one whose child contract `parent_task_id` equals the described parent's task ID. It does not yet require a parent `CHILD_CREATED` event or cross-tree link readback. See `task_api.py:99-138`.
- **[CURRENT]** `SUBTASKS.md` documents direct containment and the current no-child-of-child compatibility guard, while `task-nested-subtask-lifecycle/SKILL.md` explicitly says no canonical nested writer/depth contract exists. The target below replaces that pending surface only for this operation; it does not authorize other nested automation.
- **[CURRENT]** canonical sources are `task-contract.yaml`, immutable step briefs, and `runtime/state/events.jsonl`; `TASK.md`, `metadata`, `INDEX`, `runtime/state.yaml`, README, and compatibility metadata are projections/navigation. See `references/canonical-runtime-contract.md:5-23` and `references/lifecycle-and-state-machine.md:5-21`.

## 3. Request contract (`child-create-request/v1`)

### 3.1 Wire shape

**[TARGET]** Add a strict `child-create-request/v1` schema. The Phase 3 service receives the request plus the existing `actor` argument. Actor identity is not duplicated in the request; it is copied into the parent event, child `CREATED` event, and both receipts by the guarded service.

Allowed top-level fields are exactly:

| Field | Type/requiredness | Meaning and validation |
|---|---|---|
| `schema` | string, required | Exactly `child-create-request`. |
| `version` | string, required | Exactly `v1`. |
| `request_id` | non-blank string, required | Stable idempotency key for this operation. It is the event payload `result_id`; path separators and control bytes are rejected. |
| `parent_task_id` | non-blank string, required | Canonical parent identity. It must equal the task ID read from the selected parent contract. |
| `expected_parent_epoch` | non-negative integer, required | Parent runtime epoch read by the caller. It must equal the current replayed parent state epoch. |
| `expected_parent_revision` | non-negative integer, required | Parent runtime state `revision` read by the caller. It is the explicit CAS value. |
| `child_contract` | object, required | Proposed child contract. It must validate as `task-contract/v1`, have `execution_state=PENDING`, `acceptance_state=PENDING`, `epoch=0`, and have a new `task_id`; it may not supply or contradict server-derived parent-binding fields. |
| `child_step_briefs` | array of objects, required | Exact structured step entries passed to canonical bootstrap. Each entry has `step_id`, `title`, `objective`, `inputs`, `outputs`, and `acceptance`, with the existing step-brief validation. The set and order must exactly match `child_contract.steps`. An empty list is valid only when `child_contract.steps` is empty. |
| `depth_confirmation` | object or null, optional | Required only when computed child depth is greater than 1. Its exact shape is in §3.2. It is not a caller-supplied depth. |

No request field may carry `parent_path`, `child_path`, `child_root`, `depth`, `parent_hash`, a filesystem operation, or a legacy metadata override. The service derives paths, depth, hashes, and compatibility metadata. A target/path object, if needed by the implementation, is internal and must be constructed after containment checks rather than trusted from the request.

`child_contract` accepted input fields are the current `task-contract/v1` fields (`schema`, `version`, `task_id`, `title`, `description`, `execution_state`, `acceptance_state`, `epoch`, `auto_complete`, `execution_profile`, `review_rounds`, `final_review`, `parent_task_id`, `continues_from`, `source_task_id`, `source_epoch`, `source_artifact_digest`, `steps`, `metadata`, `budget`, `handoff`) plus the server-owned child-binding fields proposed in §6. B must make the binding fields optional for top-level tasks and reject a caller value that differs from the operation-derived value. Unknown fields remain errors.

### 3.2 Current confirmation marker for depth > 1

**[TARGET]** `depth_confirmation` must be exactly this object when present:

```json
{
  "schema": "child-depth-confirmation",
  "version": "v1",
  "kind": "explicit-current-confirmation",
  "confirmed": true,
  "confirmation_id": "<non-blank stable id>",
  "authorized_input_id": "<non-blank id from the current confirmation/authorization boundary>",
  "parent_task_id": "<the selected parent task_id>",
  "parent_epoch": 0,
  "parent_revision": 3,
  "confirmed_depth": 2
}
```

The marker is current only if all of these hold under the same parent writer lease: `confirmed` is true; `parent_task_id` equals the request parent; `parent_epoch` equals the observed parent epoch; `parent_revision` equals the observed parent revision; and `confirmed_depth` equals the service-computed depth. `confirmation_id` and `authorized_input_id` are copied into the event/receipt for audit. The marker cannot authorize depth 1 by itself and cannot be reused for another parent, epoch, revision, depth, or request.

**[BLOCKED]** The current repository contains no external authorization resolver or durable user-confirmation service. B/C must either receive the marker from the already-authorized caller boundary or fail closed with `CONFIRMATION_REQUIRED`/`CONFIRMATION_STALE`; they must not manufacture an authorization ID, infer confirmation from a checkbox, or treat arbitrary child metadata as authorization.

### 3.3 Service call boundary

**[TARGET]** The reusable API should be equivalent to:

```text
GuardedMutationService.child_create(
    request: Mapping[str, Any],
    *, actor: Mapping[str, Any],
) -> runtime-result/v1 | error-result/v1
```

The service is constructed for the selected parent root and authorized root. Parent selection is by canonical task identity/path resolution with no symlink following. The CLI `child-create` command must map one-to-one to this operation; `manage_task.py create --parent` must not become a second writer and must not silently fall back to it.

## 4. Parent CAS, identity, and depth algorithm

**[TARGET]** Execute the following inside one top-level writer lease covering the parent and prospective child tree:

1. Resolve the parent directory under the configured/authorized tasks root. Require a real directory containing canonical `task-contract.yaml`, `runtime/state.yaml`, and `runtime/state/events.jsonl`; use the actual runtime path `runtime/state.yaml` for state. Reject legacy-only parents with `LEGACY_ONLY` and zero writes.
2. Read one coherent parent snapshot. Require `parent_task_id == contract.task_id`, `expected_parent_epoch == state.epoch`, `expected_parent_revision == state.revision`, and no unresolved recovery marker. The final append must repeat this CAS check immediately before commit.
3. Compute `parent_depth`: top-level canonical parent has depth 0; otherwise read and validate the parent's canonical binding to its own parent and use its stored computed depth. Never derive depth from a basename, `parent_hash`, a projection, or a caller field.
4. Compute `child_depth = parent_depth + 1`. First-level creation is therefore the default for a top-level parent (`child_depth=1`).
5. If `child_depth > 1`, require and validate `depth_confirmation` as §3.2. If absent/stale/mismatched, return a structured non-success before creating a directory, event, receipt, or projection.
6. Derive `parent_link_id = "child-link-" + sha256(canonical_json({"request_id": request_id, "parent_task_id": parent_task_id, "child_task_id": child_contract.task_id}))[:24]`. This stable link avoids a circular digest between the parent event and child contract. Reject a prior link with different content.
7. Derive the only permitted destination as `<parent_root>/subtasks/<generated-child-directory>`. The generated directory name may retain the established `<timestamp>.<slug>-<hash6>` presentation, but the canonical identity is `child_contract.task_id`, not the basename/hash. The chosen relative path is recorded in the event and receipt and is reused on an idempotent retry.
8. Validate the complete child contract after injecting server-owned binding fields (§6), validate all child step briefs, and preflight that the child destination does not exist and all auxiliary paths are safe.
9. Bootstrap the child canonical tree at epoch 0, including its `CREATED` event and ordinary bootstrap receipt. The child `CREATED` payload carries the stable parent link and parent snapshot binding but does not carry the future parent event digest.
10. Append the parent's `CHILD_CREATED` event at the unchanged parent epoch, with `expected_parent_revision` as its CAS precondition. The reducer increments parent `revision` by one and leaves parent execution/acceptance state unchanged.
11. Write the dedicated `child-create` receipt bound to the committed parent event. Refresh only reducer-owned projections for both trees and read back parent and child canonical snapshots plus the cross-tree link. Return one result containing both identities and both readback digests.

**[BLOCKED]** The current `EventStore.append` enforces epoch and state-projection CAS but has no public revision parameter and no multi-tree transaction. That is an implementation gap, not permission to omit the revision or to append parent and child through independent unlocked calls.

## 5. Physical containment, symlink, path, and scope guards

**[TARGET]** All of the following are mandatory and fail closed:

- Resolve the authorized root and parent with `lstat`/no-follow semantics. Reject a symlinked authorized root, parent, `subtasks/` directory, child leaf, or ancestor. Use `assert_safe_path` semantics for every existing component.
- Require the real child path to be a direct descendant of the exact parent `subtasks/` directory: `child_root.parent == parent_root / "subtasks"` after safe lexical validation. A path containing `..`, `.`, a separator in a single directory component, an absolute path, NUL, or backslash is invalid.
- Require both roots to remain inside the configured authorized root. Record relative paths with POSIX separators and reject `..`; never use a user-supplied absolute path as identity.
- Require the parent to be canonical and the prospective child destination absent. Existing files at the destination, duplicate child identity, duplicate `request_id` with different content, or a pre-existing link are `CAS_CONFLICT`/`REPLAY_CONFLICT`, never overwrite permission.
- Use a typed internal target equivalent to `target_type=directory`, `operation=create`, `capability=task.write`, `scope=task-subtasks`. Add `task-subtasks` to the Phase 3 allowlist; do not broaden the generic default registry or permit delete. The target path is service-derived, not request-controlled.
- Keep the top-level task-root lease used by runtime (`_lock_path` climbs through `subtasks`) so a parent and nested child cannot race through separate leases.
- Do not discover or repair a child by scanning compatibility metadata. A physical child is valid only when its canonical contract and event/link binding agree with the parent's canonical `CHILD_CREATED` event.

## 6. Canonical parent/child binding without a digest cycle

The binding uses a stable `parent_link_id`, not mutually embedded full event digests.

**[TARGET]** The child contract receives these server-owned optional fields when it is a child:

| Field | Value |
|---|---|
| `parent_task_id` | Exact parent canonical `task_id`. |
| `parent_root_relpath` | Parent root relative to the authorized tasks root, POSIX-separated and root-contained. |
| `parent_link_id` | Stable link derived from request/parent/child identities. |
| `parent_epoch` | Parent epoch observed and CAS-checked before creation. |
| `parent_revision` | Parent revision observed before the `CHILD_CREATED` append. |
| `depth` | Computed integer (`parent_depth + 1`); never caller-supplied. |

The child `CREATED` event payload must include `parent_link_id`, `parent_task_id`, `parent_root_relpath`, `parent_epoch`, `parent_revision`, and `depth`. The parent `CHILD_CREATED` payload must include the same binding plus the child identity below.

The parent `CHILD_CREATED` event payload is exactly:

```json
{
  "operation": "child-create",
  "request_id": "<request_id>",
  "parent_link_id": "<stable link>",
  "parent": {
    "task_id": "<parent_task_id>",
    "root_relpath": "<parent root relative path>",
    "epoch": 0,
    "revision_before": 3,
    "revision_after": 4
  },
  "child": {
    "task_id": "<child task_id>",
    "root_relpath": "<parent root>/subtasks/<child directory>",
    "epoch": 0,
    "depth": 1,
    "contract_digest": "<sha256 of child task-contract.yaml bytes>",
    "created_event_digest": "<content_digest of child CREATED event>",
    "created_event_source_digest": "<child event source_digest>"
  },
  "child_contract_digest": "<same child contract digest>",
  "depth_confirmation": null
}
```

For depth > 1, `depth_confirmation` is the validated marker from §3.2; for depth 1 it is null. `revision_after` is the replayed parent revision after this event and must equal `revision_before + 1`. `created_event_digest` is the full canonical event-object digest used for cross-tree readback; it is distinct from the event's replay `source_digest`.

**Cross-tree readback is successful only when all checks pass:**

1. Parent replay contains exactly one `CHILD_CREATED` event for `parent_link_id`/`request_id`.
2. The event's parent identity, epoch, revision-before, and revision-after match the precondition and replayed parent state.
3. The event's child root is a direct, non-symlink child of the exact parent's `subtasks/` directory and lies under the authorized root.
4. The child contract is readable and its `task_id`, `parent_task_id`, `parent_link_id`, `parent_epoch`, `parent_revision`, and `depth` equal the event binding.
5. The child's event stream starts with `CREATED` at epoch 0; its event payload carries the same link/binding; the digest recorded by the parent equals the actual child event digest.
6. The digest recorded by the parent equals the actual child `task-contract.yaml` bytes. Child source/projection manifests and receipts validate using normal `readback_runtime` rules.
7. The child-create receipt has `source_digest == content_digest(parent_child_created_event)`, and its parent/child identity payload equals the readback values.
8. A parent description/list projection may expose the child only after this canonical cross-check. A stale/mismatched physical child is a blocked diagnostic, never a discovered canonical child.

## 7. Receipt contract (`child-create`)

**[TARGET]** Add `child-create` to `RECEIPT_KINDS`. The dedicated operation receipt uses the existing `receipt/v1` envelope and has this exact `result` payload:

```json
{
  "ok": true,
  "operation": "child-create",
  "event_type": "CHILD_CREATED",
  "request_id": "<request_id>",
  "parent": {
    "task_id": "<parent_task_id>",
    "root_relpath": "<parent root relative path>",
    "epoch": 0,
    "revision_before": 3,
    "revision_after": 4,
    "event_digest": "<content_digest of parent event>",
    "event_source_digest": "<parent event source_digest>"
  },
  "child": {
    "task_id": "<child task_id>",
    "root_relpath": "<child root relative path>",
    "epoch": 0,
    "depth": 1,
    "contract_digest": "<child contract bytes digest>",
    "created_event_digest": "<child CREATED event digest>",
    "created_event_source_digest": "<child event source_digest>",
    "bootstrap_receipt_id": "<child bootstrap receipt id>"
  },
  "parent_link_id": "<stable link>",
  "parent_cas": {
    "expected_epoch": 0,
    "expected_revision": 3,
    "observed_epoch": 0,
    "observed_revision": 3
  },
  "depth_confirmation": null,
  "readback": {
    "parent_snapshot_id": "<digest>",
    "child_snapshot_id": "<digest>",
    "binding_verified": true
  }
}
```

The receipt envelope remains bound as follows: top-level `task_id` is the parent ID; top-level `epoch` is the parent event epoch; `source_digest` is `content_digest(parent CHILD_CREATED event)`; `identity` exactly equals the event actor; `digest` and `readback_digest` are generated/checked by `build_receipt`/`ReceiptStore`. The child bootstrap receipt remains separately present and is bound to the child's `CREATED` event. No receipt is successful with a missing child readback or a false `binding_verified`.

## 8. Event/reducer and projection boundaries

**Canonical facts:** parent `task-contract.yaml`; parent `runtime/state/events.jsonl` including `CHILD_CREATED`; child `task-contract.yaml` with derived binding; child `runtime/state/events.jsonl` beginning with `CREATED`; receipts; source manifests; the operation's cross-tree readback result.

**Reducer projections:** parent and child `runtime/state.yaml`, `TASK.md`, `metadata`, `runtime/state/projection-manifest.json`, `INDEX`, and step projections. `CHILD_CREATED` is an ordinary parent-epoch event: it increments parent revision and records actor identity, but does not change parent execution or acceptance state. The child `CREATED` event initializes child state at epoch 0.

**Navigation/compatibility projections:** `task_api.py describe`, `manage_task.py list/view`, `.hermes-task.json`, README, MEMORY, CHANGELOG, and any child listing. They may show the relationship only from canonical readback. They cannot create, accept, complete, or repair it. Parent indexes must continue to exclude the bytes below `subtasks/` as the current runtime index policy does; the parent event and parent projections themselves remain indexed.

**No legacy fallback:** on a noncanonical parent, missing canonical event stream, stale projection, recovery marker, or unsupported legacy-only child, return a structured failure (`LEGACY_ONLY`, `BLOCKED`, or the precise schema/path/CAS code), with `write_set=[]` and `mutation_applied=false`. Do not call compatibility `manage_task.py create --parent`, `_ensure_task_files`, metadata writers, `update-index.py`, or hand-move/rename code as a fallback.

## 9. Idempotency, retry, and rollback expectations

- `request_id` is the sole operation idempotency key and is included in the parent event payload and child-create receipt. A retry with the same request and byte-equivalent canonical payload/actor/binding returns `REPLAY_IDEMPOTENT` (exit success, no new writes) after cross-tree readback. The same key with different parent, child contract, confirmation, actor, or CAS data returns `REPLAY_CONFLICT`.
- A duplicate child `task_id`, duplicate `parent_link_id`, or occupied destination is a conflict. Never overwrite an existing child or attach an existing child to another parent.
- A stale parent epoch or revision fails before any child directory/event/receipt/projection write with `EPOCH_CONFLICT` or `CAS_CONFLICT`. The caller must reread the parent before retrying. A confirmation with stale epoch/revision is not silently refreshed.
- Validation, path, scope, identity, contract, and preflight failures are zero-write failures. The parent event must not exist and the prospective child root must be absent.
- Before any canonical event is fsynced, temporary/prepared child bytes may be cleaned up. After a child or parent event is fsynced, do not delete facts to simulate rollback. If any subsequent receipt/projection/readback step fails, preserve the append-only facts, write the controlled journal/recovery marker, return non-success, and block later writes until separately authorized recovery.
- A failure after child bootstrap but before the parent event is not a success and is not silently rolled back: the multi-tree journal must identify the partial child fact and recovery must reconcile or quarantine it. The operation must never report a parent-child link until both event streams and the dedicated receipt read back coherently.
- Readback is part of success. A parser pass, directory existence, event append, receipt write, or coherent `TASK.md` alone is insufficient.

## 10. Focused test matrix

All tests must run in temporary roots and assert both returned contracts and byte-level snapshots. Tests marked **new** are the focused additions for B/C/D.

| Area | Case | Expected assertion |
|---|---|---|
| Schema | **new** valid first-level request | `child-create-request/v1` validates; derived-only path/depth fields are absent from input. |
| Schema | **new** unknown request field / malformed child contract / step mismatch | `SCHEMA_INVALID`; no filesystem writes. |
| Schema | **new** depth marker absent, false, wrong parent, wrong epoch/revision, wrong confirmed depth | `CONFIRMATION_REQUIRED` or `CONFIRMATION_STALE`; no writes. |
| Schema/event | **new** `CHILD_CREATED` payload and `child-create` receipt | strict schema validation, stable envelope, digest/readback fields, exact payload keys. |
| Creation | **new** top-level parent creates depth-1 child | child is exactly below `parent/subtasks`; parent state execution/acceptance unchanged; parent revision increments; child epoch is 0. |
| Creation | **new** child parent creates depth-2 child with current marker | computed depth is 2; both parent and child links agree; no extra intermediate directory/task is synthesized. |
| Creation | **new** depth-3 chain with marker at each current parent | every edge is direct and independently bound; each depth is computed from the canonical chain. |
| Default guard | **new** child-of-child without marker | rejected before writes; preserves current compatibility safety intent while allowing explicitly authorized deeper creation. |
| Identity/CAS | **new** wrong `parent_task_id`, stale epoch, stale revision, changed parent between snapshot and append | appropriate identity/epoch/CAS error; parent/child snapshots unchanged. |
| Physical safety | **new** symlinked parent, `subtasks`, ancestor, destination, or authorized root | `PATH_ESCAPE`/`TARGET_NOT_AUTHORIZED`; no writes and no symlink following. |
| Physical safety | **new** `..`, absolute, separator, NUL, backslash, outside authorized root | rejected before path resolution/creation. |
| Conflict | **new** duplicate child task ID, link ID, destination, or request ID with changed payload | conflict; existing canonical tree byte-identical. |
| Retry | **new** identical request after success | `REPLAY_IDEMPOTENT`, no second event/receipt/child, binding readback true. |
| Retry | **new** same request ID with changed contract/confirmation/actor | `REPLAY_CONFLICT`, no additional write. |
| Recovery | **new** injected child bootstrap/parent append/receipt/projection/readback failure at each boundary | no false success; journal/recovery marker is present where a fact was fsynced; later mutation is blocked. |
| Binding | **new** tampered parent event child digest, child contract parent link, child `CREATED` payload, or receipt | canonical readback blocks; navigation does not list the child as valid. |
| Projection | **new** parent `describe`/list and child `describe` | relationship appears only after canonical cross-tree readback; root list does not expose child as an independent root. |
| Legacy | **new** canonical child-create against legacy-only parent/child | structured `LEGACY_ONLY`/`NOT_IMPLEMENTED`, empty write set; compatibility create is never called. |
| Existing regression | `tests/test_nested_subtasks.py` all cases | direct physical containment, root listing, symlink rejection, and input preservation remain green; update only assertions that explicitly conflict with the new authorized depth contract. |
| Existing regression | `test_phase2_runtime.py`, `test_phase2_receipt_mutation.py`, `test_phase3_core.py`, `test_e_core_cli_contracts.py`, `test_f1_f2_service_boundary.py` | existing epoch/CAS, receipt, identity, path, registry, CLI, projection, and recovery guarantees remain green. |

## 11. Concrete implementation patch plan

### B — schema/runtime/receipt primitives

1. `skills/task-framework/schema/core.py`
   - Add `CHILD_CREATE_RECEIPT_KIND = "child-create"` to `RECEIPT_KINDS`.
   - Add `child-create-request/v1` definition with the exact top-level fields in §3 and a validator for child contract/steps and confirmation shape.
   - Add optional server-owned child-binding fields to `task-contract/v1` with a validator enforcing all-or-none child binding, non-negative depth, and `parent_task_id != task_id`.
   - Add `CHILD_CREATED` to the `runtime-event/v1` enum and validate its exact payload shape in a dedicated validator. Do not make `payload` permissive enough to bypass these checks.
   - Extend receipt result validation only as needed; preserve unknown-key rejection.

2. `skills/task-framework/phase2/runtime.py`
   - Extend `_EVENT_TYPES` with `CHILD_CREATED`.
   - Add a `StateReducer.apply` branch that leaves execution/acceptance state unchanged, increments revision once, and verifies parent/child payload bindings at the event boundary.
   - Add a read-only cross-tree binding helper (for example `readback_child_binding(parent_root, child_root, parent_event)`) using `assert_safe_path`, direct `subtasks` containment, canonical child readback, and digest checks.
   - Add a revision-CAS parameter/check to the event append path without permitting direct state-file writes. Preserve append-only and recovery semantics.
   - Keep parent `INDEX` exclusion of nested child bytes and make any child-link validation explicit rather than treating physical scan output as authority.

3. `skills/task-framework/phase2/receipts.py`
   - Allow `child-create` through `build_receipt`/`ReceiptStore`.
   - Add a child-create receipt payload validator/binding check: parent top-level envelope, parent event source digest, child identity, CAS, link ID, and readback snapshot IDs.

### C — guarded service, registry, and CLI surface

1. `skills/task-framework/phase3/registry.py`
   - Add `child-create` to `COMMANDS` with `mode="W"`, args/request contract, reads of parent contract/state/events and child destination, writes for parent events/receipts/projections plus child canonical tree, `event_type="CHILD_CREATED"`, `receipt="child-create"`, `cas=True`, `readback=True`, and a pipeline that names multi-tree journal/recovery.
   - Add `task-subtasks` to `PHASE3_TARGET_REGISTRY` for derived directory creation with `task.write`; keep delete denied.
   - Add child-specific errors (`CONFIRMATION_REQUIRED`, `CONFIRMATION_STALE`, `CHILD_BINDING_CONFLICT`, `CHILD_DESTINATION_CONFLICT`) to the command error contract and exit mapping as appropriate.

2. `skills/task-framework/phase2/mutation.py`
   - Add one canonical `MutationService.child_create` primitive. It must execute under the top-level task lease, validate parent epoch/revision, compute depth, inject child binding, bootstrap the child, append `CHILD_CREATED`, write both receipts, refresh projections, and perform cross-tree readback.
   - Extend `_transaction` or add a multi-tree journal variant that records both roots and never deletes an accepted event. Preflight all validation before the first fsync; on post-fsync failure preserve facts and mark recovery.
   - Make `request_id` replay compare the complete canonical request, actor, parent CAS, confirmation, and binding, not just a child ID.

3. `skills/task-framework/phase3/service.py`
   - Add `GuardedMutationService.child_create(request, actor=...)` and make it the only public mutation route. Require `_require_canonical`, `_identity`, authorized-root containment, derived target validation, coherent parent readback, and final parent CAS.
   - Return `runtime-result/v1` with parent/child event and receipt data only after `_result`-style durable readback verifies both trees. Convert legacy/noncanonical inputs to structured zero-write refusal.
   - Update `invoke` mapping for `child-create` and keep all existing mutation/readback/recovery guarantees.

4. `skills/task-framework/phase3/cli.py`
   - Add a literal `child-create` parser. Accept one request JSON file/string (or the exact structured options mapped to the same request), require existing global actor identity, and add no path escape or legacy mode.
   - Dispatch only to `invoke(service, "child-create", request=..., actor=...)`; print one structured result and use the existing exit contract.

5. `skills/task-framework/scripts/manage_task.py` and `scripts/task_api.py`
   - Do not add a second writer. Route an explicitly canonical child-create request to the Phase 3 operation if compatibility exposure is required; otherwise return structured `NOT_IMPLEMENTED`/`LEGACY_ONLY` rather than invoking `_legacy_cmd_create` or direct metadata writes.
   - Change child discovery/description to require the canonical parent event plus cross-tree binding/readback. Compatibility metadata remains projection-only.

### D — focused tests and regression gates

1. Add `tests/test_child_create_contract.py` for request/confirmation/schema/event/receipt validation, exact unknown-field behavior, and no-write failures.
2. Extend `tests/test_phase2_runtime.py` for `CHILD_CREATED` replay, parent revision behavior, cross-tree binding, multi-tree recovery, and revision CAS.
3. Extend `tests/test_phase2_receipt_mutation.py` for child-create receipt envelope/digest/replay/conflict semantics.
4. Extend `tests/test_phase3_core.py` and `tests/test_f1_f2_service_boundary.py` for service identity, authorized-root, typed scope, stale CAS, symlink/path, legacy refusal, and readback gates.
5. Extend `tests/test_e_core_cli_contracts.py` for registry/parser parity and a real CLI create/retry/readback round trip.
6. Extend `tests/test_nested_subtasks.py` and `tests/test_task_api.py` for first-level default, explicit deeper confirmation, canonical bidirectional listing, and tamper rejection. Preserve the existing physical tree and input-preservation assertions.

## 12. Explicit unresolved items

- **[BLOCKED] Authorization authority:** no current source defines how `authorized_input_id` is issued or cryptographically/operationally verified. The implementation must receive it from the already-authorized confirmation boundary or fail closed; it must not invent a resolver.
- **[BLOCKED] Multi-tree transaction/recovery:** current `_transaction` is single-root. B must design and test the bounded two-tree journal before C can claim atomic child-create success.
- **[BLOCKED] Parent state eligibility:** current sources do not define whether closed/accepted/blocked parents may create children. This design permits the operation for any readable non-recovery canonical parent and does not add a hidden lifecycle restriction. If product policy differs, it requires a separate confirmed decision and schema/test update.
- **[BLOCKED] Directory naming presentation:** current compatibility naming is timestamp/slug/hash6, but the canonical operation must make retry path reuse deterministic by link/readback. The exact presentation slug/timestamp policy is not a semantic identity and must not be used as a lookup key.
- **[OUT OF SCOPE]** No production code, PS repository, commit, push, merge, deploy, or database change is included in this leaf.

## 13. Source inspection record

Read-only source inspection covered:

- `skills/task-framework/schema/core.py`
- `skills/task-framework/phase2/contracts.py`
- `skills/task-framework/phase2/validator.py`
- `skills/task-framework/phase2/runtime.py`
- `skills/task-framework/phase2/receipts.py`
- `skills/task-framework/phase2/mutation.py`
- `skills/task-framework/phase3/registry.py`
- `skills/task-framework/phase3/service.py`
- `skills/task-framework/phase3/cli.py`
- `skills/task-framework/scripts/manage_task.py`
- `skills/task-framework/scripts/task_api.py`
- `skills/task-framework/references/canonical-runtime-contract.md`
- `skills/task-framework/references/command-and-legacy-reference.md`
- `skills/task-framework/references/lifecycle-and-state-machine.md`
- `skills/task-framework/references/task-memory-and-subtasks.md`
- `skills/task-framework/docs/SUBTASKS.md`
- `skills/task-nested-subtask-lifecycle/SKILL.md`
- `tests/test_nested_subtasks.py`
- `tests/test_phase2_runtime.py`
- `tests/test_phase2_receipt_mutation.py`
- `tests/test_phase3_core.py`
- `tests/test_e_core_cli_contracts.py`
- `tests/test_f1_f2_service_boundary.py`

Verification commands for this leaf are recorded by the parent handoff: `git diff --check` was run after writing this artifact; no production code was changed.

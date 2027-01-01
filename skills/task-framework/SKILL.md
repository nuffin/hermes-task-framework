---
author: Hermes Agent
category: software-development
description: Use when a task needs a guarded contract, lifecycle operation, evidence trail, or projection-safe status. Treat the contract and event log as authority; refuse unsupported writers and fail closed on ambiguity.
license: MIT
metadata:
  hermes:
    scenes:
    - hermes
    - common
    tags:
    - task-framework
    - methodology
    - task-management
    - software-development
    - tooling
    - logging
    - pdf
    relations:
    - type: depends_on
      target: task-context-storage
      properties:
        reason: defines which persistence layer owns task context
        strength: strong
    - type: depends_on
      target: compact-directory-memory
      properties:
        reason: owns MEMORY.md/CHANGELOG.md formats and hierarchical directory context
        strength: strong
    - type: complemented_by
      target: task-lifecycle-discipline
      properties:
        reason: owns find-before-create, rename, delete, and lifecycle safety policy
        strength: strong
name: task-framework
platforms:
- linux
- macos
tags:
- task
- methodology
- container
- tooling
- decompose
- operations
- logging
- pdf
version: 1.7.6
---

# Task Framework

This is the Phase 2 entry point for task-framework work. It documents the verified contract and its boundaries; it is not a substitute for the runtime, schema, registry, CLI, or tests. A statement is current only when it is marked as current and has source/schema/CLI/test evidence. `PENDING`, `UNKNOWN`, `NOT_IMPLEMENTED`, `HISTORICAL`, and `SECOND-STAGE` are deliberate dispositions, not implied capabilities.

## 1. Scope and model

Use three layers: **Task** is the user-visible objective and acceptance boundary; **Operation** is one guarded state transition or read-only query with defined identity, input, result, and evidence; **container/tooling** is the task directory, runtime, provider, model, resolver, scripts, and artifacts used by an operation. This is methodology, not an implementation claim.

The entry point owns the compact contract below. Detailed, non-conflicting material is routed to [references](references/). A reference is not loaded for an ordinary task unless its scene applies, and no reference overrides runtime, schema, registry, CLI, or test authority. Only files listed in the split manifest are Phase 2 routes; pre-existing files outside that set are preserved but are not promoted or routed by this split.

## 2. Canonical ownership

`task-contract.yaml` is the task contract source; `runtime/steps/STEP-ID/BRIEF.yaml` is the immutable brief for the concrete step identified by `STEP-ID`; and `runtime/state/events.jsonl` is the append-only canonical fact log. The guarded service owns accepted event appends and the reducer owns replay into projections. `runtime/state.yaml`, `TASK.md`, metadata, and `INDEX` are derived projections and are never fact sources. `TASK.md`, `TASKS.md`, README files, changelogs, and inbox views are projections or navigation surfaces unless a cited runtime contract explicitly says otherwise.

For the authority table, receipt/readback binding, and fail-closed conflict behavior, load [canonical-runtime-contract.md](references/canonical-runtime-contract.md).

## 2.1 Execution mode and brief admission

Every task request must select exactly one `execution_mode` before task creation,
child creation, dispatch, or runtime writes:

- `DIRECT`: L0 completes a simple or one-shot bounded objective directly; no
  child conversation or delegation task is created.
- `FLAT`: L0 may create a durable parent task when needed and dispatch one
  terminal L1 brief; L1 does not create L2.
- `HIERARCHICAL`: L0 dispatches bounded L1 tracks. L1 may submit complete L2
  proposals, but L0 confirms each proposal before child creation or dispatch.
  L2 is terminal and cannot create L3 or deeper conversations.

The public brief contract must carry independent fields:

```yaml
execution_mode: DIRECT | FLAT | HIERARCHICAL
brief_role:
  unit_kind: track | deliverable
  terminal: true | false
work_type: code | research | document | operations | review | release
assigned_level: L1 | L2
```

The six confirmed combinations are the only valid non-DIRECT combinations. A
malformed field, invalid combination, or work-type/role incompatibility must
return `INVALID_BRIEF` with a stable reason code and exact field paths before a
task, child, dispatch, receipt, or event write. A structurally valid brief
waiting for confirmation, dependency, authority, budget, or environment returns
`BLOCKED` with a specific reason code. The validator must not silently infer,
normalize, repair, or downgrade a field.

## 3. Lifecycle overview

A guarded lifecycle is: resolve the authorized task and scope; establish complete identity; snapshot and validate the contract/CAS; append a typed event through the service; persist receipt/evidence; derive guarded projections; and read back bytes, digests, and replay coherence. `completion-check` is eligibility, not success. `final-review` is an artifact-bound acceptance record. `reopen`, `continue`, and revision/rework boundaries are only those supported by the named event/schema/CLI/test contracts.

Creating a new child uses `child-create`; placing an existing canonical task uses `reparent-check` followed by the appropriate guarded placement operation. It defaults to a direct first-level child under `parent/subtasks/YYYYmmdd-HHMMSS.<task_id>-<hash6>/` (since 1.7.0 the one `phase2.runtime.task_directory_name` rule shared with top-level `create`: local wall clock at creation, the task id, then `parent_link_id[-6:]`; the directory name is a projection, identity is the contract's `task_id`, and the guarded `child-rename` operation aligns an older `child-*` directory with the rule without changing the edge); a computed depth greater than one requires an explicit current confirmation/authorization marker in the exact request. The child contract, parent `CHILD_CREATED` event, child `CREATED` event, dedicated receipt, and cross-tree readback bind the edge. The compatibility `manage_task.py create --parent` path is not this operation and cannot establish canonical parentage.

For state/event boundaries, TASK/TODO projection rules, completion, continuation, bounded creation guidance, and the ordinary-dialogue clarification/preflight gate for task creation and delegation, load [lifecycle-and-state-machine.md](references/lifecycle-and-state-machine.md). Requirement meaning remains routed through [task-requirement-intake](../task-requirement-intake/SKILL.md); neither document creates a runtime authority.

## 4. Guarded mutation pipeline

Every write stops at the first failed precondition:

1. Resolve the configured task root and explicitly authorized target; reject path escapes, ambiguous roots, and unauthorized external targets.
2. Bind provider/model provenance, author/reviewer where applicable, and available process/session identity. An optional dispatch/invocation ID is metadata only and is never an authorization or continuation gate; local callers use a clearly marked local invocation provenance ID.
3. Parse the contract, verify source digest and expected state, validate schema/target policy, and capture the pre-write snapshot/CAS.
4. Append the typed event and derive state through the reducer; do not edit a projection as a shortcut.
5. Record operation result, task/source digests, identity, scope, artifact/evidence bindings, and any recovery marker in the receipt/evidence.
6. Update guarded projections only after the event and receipt are accepted.
7. Read back written bytes and resulting projection; verify digests and replay coherence.

Parse, digest, root, identity, evidence, replay, path, scope, and readback conflicts fail closed. A partial write is not success: preserve available event/receipt evidence, mark `needs_recovery` or the exact schema equivalent, and do not silently retry, delete, roll back facts, or claim a coherent projection. Recovery is separately authorized.

## 5. Identity, repository policy, and scope

Use the actual configuration/registry authority for the task root. The configured task root is the default filesystem boundary for task-local operations; this wording does not infer authorization from the document or grant access outside the resolved root. Keep the conceptual boundary of `input/`, `output/`, runtime, and evidence separate from authorized external targets. Provider/model provenance and available process/session identity, plus author/reviewer roles where required, are part of the machine contract. An optional dispatch/invocation ID is recorded only as opaque metadata and cannot authorize, lock, deny continuation, or reject a valid CAS/readback operation. Missing identity, changed target/CAS, or unresolved path scope is a structured refusal or `PENDING`/`UNKNOWN` finding, never a fabricated default.

At top-level task bootstrap, the framework first runs Git ownership detection against the canonical task root. An already-owned task root uses that repository and ensures its owning `.gitignore` contains exactly one of each `**/worktrees/`, `**/repos/`, and `**/repositories/`. If no repository owns the root, creation is allowed only with the explicit `existing-only` or `create-authorized` repository-bootstrap policy input; a missing or invalid policy returns a structured refusal and never infers or runs `git init`. A successful repository disposition is included in bootstrap readback.

`worktrees/`, `repos/`, and `repositories/` are explicit external checkout boundaries in task-framework scope logic. Their files, symlinks, manifests, and nested Git repositories are excluded from canonical task manifests, projection/index integrity traversal, symlink inspection, readback, and task-parent staging. Path escapes outside those boundaries remain fail-closed. Symlink checks run per operation: a write target must resolve inside the task root, reads list only the links they touch, and the whole-tree check is the explicit `symlink-check` command: a read-only full audit of every in-scope link in the task tree that exits with `PATH_ESCAPE` (exit code 2 on this machine) when a link is rejected. That audit keeps the stricter historical classification of the old whole-tree check (an absolute link is rejected even when its target lies inside the task), while the everyday operations (`describe`, `child-create`, repair, readback, and the write decision) let that same link through. Tool environments below `runtime/` (a directory named `node_modules` or containing `pyvenv.cfg`, never inside `runtime/state`, `runtime/steps`, `runtime/evidence`, or `runtime/receipts`) are likewise out of scope: not traversed, digested, symlink-checked, or indexed.

Child tasks are independent task roots: the `subtasks/` directory directly below the task root is pruned from the parent's canonical traversal (`scope.ROOT_PRUNED_DIR_NAMES`), so the parent's INDEX, readback, snapshot digests, repair root digest, transaction snapshot, and the `symlink-check` audit cover the parent's own files only; the same directory name at a deeper level stays in scope. INDEX bytes do not change (INDEX never listed a `subtasks` path). A child task is traversed, audited, and indexed from its own root. Load [task-directory-layout.md](references/task-directory-layout.md) for the per-consumer statement.

A task may declare directories directly below its own `runtime/` as process workspaces that take no part in traversal, digests, snapshots, repair, or the link audit: the regular file `runtime/scan-exclusions.json` with `{"schema": "task-scan-exclusions", "version": "v1", "runtime_dirs": ["name", ...]}` lists plain directory names directly below `runtime/`. Without the file nothing changes. A declared directory is not protected: nothing below it is indexed, snapshotted, repaired, or audited, so evidence must never live there. The framework-owned `runtime/state`, `runtime/steps`, `runtime/evidence`, and `runtime/receipts` can never be declared; a malformed declaration, a path-like name, or a control name refuses every traversal of the task (`PATH_ESCAPE`) until the file is corrected. A link of a declared name is not a directory and stays in scope. After a declaration is added or changed the INDEX is stale until the next guarded `reindex-apply`.

Files that change on their own (a queue heartbeat, a ledger a long-running writer rewrites every few seconds) can instead stay in scope and leave only the INDEX: a task declares them in the regular file `runtime/volatile-paths.json` with `{"schema": "task-volatile-paths", "version": "v1", "paths": ["desk/queue-events.log", "desk/queue.heartbeat", "desk/queue.state/"]}` (task-relative globs, `*` crossing `/`, a trailing `/` covering everything below that directory), and a declared path is excluded from the INDEX and from its readback comparison exactly like an operation receipt, so its rewrites cannot make the INDEX stale. The contract's optional `volatile_paths` array (the same globs) is honoured too, but the contract is a canonical source pinned by `runtime/state/source-manifest.json`, so only a list fixed at bootstrap can live there: a contract edited later is source drift no guarded command re-records. The declaration file is an ordinary INDEX-covered file (its digest is in the INDEX and `describe`'s snapshot reports the effective globs under `volatile_paths`): after the declaration is added or changed the INDEX is stale once, the guarded `reindex-apply` (plan, `plan_digest`, approval, receipt, readback) rebuilds it and drops the declared paths, and from then on the declared files can be rewritten freely with `describe` staying `OK`. Both carriers are refused for empty or padded entries, absolute or backslash paths, `..` traversal, the bare `**`, and any glob reaching a canonical source, projection, receipt, recovery fact, or declaration file (`runtime/volatile-paths.json`, `runtime/scan-exclusions.json`); a malformed declaration refuses every traversal of the task (`PATH_ESCAPE`) until it is corrected. Absent or empty keeps the old behaviour.

### Authorized External Targets

An external target is authorized only when the contract, concrete step brief, or explicitly guarded operation names its exact absolute path or concrete external object and allowed operation. The current directory, repository, branch, project name, task name, registry, or configured task root never implies an external target; no external target is inferred by default. External targets remain separate from the default filesystem boundary and must pass the same scope, identity, target, and readback guards.

For path boundaries, projection layout, and unresolved task-`tmp` policy, load [task-directory-layout.md](references/task-directory-layout.md).

## 6. Q-mode, W-mode, and refusal

Q-mode is a read lease/query boundary. The verified canonical Q surfaces are `commands`, `contract`, `completion-check`, `describe`, `repair-dry-run`, `repair-check`, `repair-fill-plan`, `symlink-check`, and `reindex --mode Q`. `symlink-check` is the read-only explicit whole-tree link audit: it writes nothing, lists every in-scope link with its scope and counts (in-task / outside / dangling), and exits with `PATH_ESCAPE` (exit code 2 on this machine) when a link is rejected; it keeps the stricter historical classification of the old whole-tree check (an absolute link is rejected even when its target lies inside the task), which the per-operation checks let through. They do not acquire a legacy writer lock or write ordinary state, projections, events, receipts, cache, temporary files, or legacy-writer output. On canonical read/parse/readback failure, only controlled `.mutation-journal.json` and `needs_recovery.json` markers may be written; the command must return non-success and later mutation remains blocked until authorized recovery.

W/IMPLEMENTED operations are the exact registry operations whose identity, target, CAS, receipt, and readback preconditions pass. `repair-apply` is the guarded task-root projection/recovery writer; `reindex-apply` is the guarded INDEX-only writer. Both require an exact plan digest, authorized root/scope, actor identity, typed write-set, and post-apply byte/digest/replay readback. `repair-check` and `repair-fill-plan` remain CLI-available read-only Q commands: their plans distinguish inspect-only findings from authorized writes and never trust projections as facts. An open `.child-create-journal.json` is reported by `repair-check` as an inspect-only `CHILD_JOURNAL_PRESENT` finding (`valid: false`; no repair write is authorized by it) whose message names the journal's phase and `child-create-resume`: every guarded write on that task is refused while it is open and no repair clears it (since 1.7.6). Use these literal command names; do not substitute `repair --check`, `repair --fill-plan`, or `repair --dry-run`.

`scripts/tf-recover-task.py <task-root> <authorized-root> [apply] [--expect-plan-digest <64 lowercase hex>] [--quiet-confirmed]` (run from `skills/task-framework`; the landed `main` is the live path) is the recovery driver for one task in `needs_recovery`. Before the dry run and before the apply it runs a read-only precheck: when an INDEX-covered file was modified within the last 30 seconds it names the files and refuses (exit 2, zero writes) unless `--quiet-confirmed` is passed explicitly — another writer inside the task tree is exactly what turns a recovery into a raced apply. Without `apply` it is a read-only dry run: the same `repair-check` path as `scripts/cli.py`, every finding classified with the guarded-recovery table (`INDEX_DRIFT`, `PROJECTION_MANIFEST_DRIFT`, `RECOVERY_PRESENT`, `JOURNAL_PRESENT` are repairable; a journal whose `operation` belongs to another guarded writer — `source-rebaseline` — is refused as `PENDING_FOREIGN_JOURNAL` before the classification, dry run and apply alike: exit 2, no plan, no approval template, and the message's resume command is the next step; `RECOVERY_REQUIRED` means `source_valid` is false and there is no manual path, and an apply refusal carrying "never take over another guarded write's journal" routes the same foreign-journal way; anything else — `INSPECT_BLOCKED`, a legacy-format task, an empty canonical event stream — is refused with the class of work it needs), then a `repair_fill_plan` plan with its `plan_digest` and an approval template. Nothing is written anywhere: the plan lives in process memory only. stdout is exactly one JSON document (findings, classification, plan, `plan_digest`, approval template, the identity used, an informational whole-tree symlink audit (advisory only — unlike `symlink-check` it warns and does not refuse; the per-operation guards still refuse a write that resolves outside the task), the precheck's `recent_writes`); the Chinese summary goes to stderr. The task root must be a real directory inside the authorized root with no symlink on either path (`assert_safe_path`, the same rule as the service). With `apply` the check and the plan are recomputed in the same process; `--expect-plan-digest` (the digest noted from the dry run) must equal the fresh one or nothing is written — omitted, the apply is one step: the plan is computed and written in the same process with no dry-run review between them, the framework's plan CAS still binding the write to the fresh check; the approval is built exactly as `_approval_ok` validates it; the actor is the task's own dispatch identity from `runtime/state.yaml` (`attempt.actor`, else `identity`) built with `phase3.cli._actor` — never the current process — and the service's `repair("apply")` runs once. Success requires all of: `ok` and `readback` true, both markers gone, the recovery history grown by exactly the pre-apply marker/journal bytes appended as `before-apply` (and untouched when neither marker existed), every pre-existing receipt byte-identical, `repair-check` without findings, `describe` readback true, and a path-level before/after comparison of the whole scoped tree built from the two check reports' file lists: nothing disappears, only the plan's declared write set changes, and the only additions are new receipts — exactly the one receipt the result names, a replay adding none (markers, the recovery history, lock files and `tmp/` are outside that list by the framework's own scope rule and are covered by their own checks). On the `apply` path that verification calls `describe` (and `repair-check`) through the service, and the framework's own `_read` then writes its advisory active-process marker file (`.task-framework-active-process.json`) under the task's `tmp/` directory; `tmp/` enters no digest, so seeing that file change is expected, not an unexpected write. The actor is refused (`IDENTITY_UNAVAILABLE`, exit 2) when `provider` or `model` is missing in `runtime/state.yaml` — it is never filled from this machine's config — and the identity environment of the process is removed while the actor is built, `HERMES_MODEL_RESOLVER_ALLOWLIST` included, so a script-path resolver recorded in the task is never executed. Exit codes: 0 ok (or `nothing-to-do` on an already healthy task, or `replayed` on a verified replay), 2 refused or blocked with nothing written (also an unclassified exception raised before any write: one JSON error document naming the exception type, no traceback), 1 the apply ran but the verification is incomplete (also an unclassified exception after a write), 3 usage error.

`source-rebaseline` re-records drifted step briefs into `runtime/state/source-manifest.json`. Without `--apply` it is a read-only dry run that lists every drifted source with the recorded digest, the current digest, and the modification time (and says so when nothing drifted). With `--apply --plan --plan-digest --approval` it recomputes the plan, checks the approval against the actor identity and the authorized root, and writes in one process — journal, manifest, INDEX, repair-kind receipt, strict readback, journal cleanup — like a guarded repair. It re-records `runtime/steps/STEP-ID/BRIEF.yaml` only: a drifted `task-contract.yaml` is refused with the reason and the owner to go to. When a readback is refused for source drift, the `BLOCKED` result carries the drifted paths with both digests and the `source-rebaseline` hint. An apply that stopped between its first write and its journal cleanup leaves that journal open: the dry run then answers `PENDING_JOURNAL` (exit 1) with the resume command and plans nothing, and `source-rebaseline --apply --plan-digest <the journal's plan_digest> --approval <an approval newly signed for that digest>` finishes the same plan (`--plan` may be omitted) — a `prepared` journal re-runs the writes from the sources it recorded, a `written` journal verifies the tree against its recorded evidence and writes only the receipt; a changed tree is `CAS_CONFLICT` with nothing written. `repair-apply` and `reindex-apply` never take that journal over: they refuse with the resume command. A failed apply always leaves `needs_recovery.json` and a `needs_recovery` journal (the marker's `details.preserve_error` says when even the preservation failed; a stale-INDEX failure carries the differing paths in the message and in the marker's `details.index`); the same resume finishes it and removes a marker that names this very plan. When a strict readback finds the INDEX stale because another process wrote an INDEXed file inside the readback window, the plan's own `rebuild-index` is re-run from the current tree and the readback retried, at most three rounds with a half-second pause between them; after the last round it still fails closed with the paths named.

`child-create-resume` is an interrupted child-create's own resume command. A child-create commit that fails after its durable facts landed (the canonical child tree, the child `CREATED` event with its bootstrap receipt, the parent `CHILD_CREATED` event, the child-create receipt) leaves `.child-create-journal.json` in `needs_recovery`, and nothing else clears it: every later guarded write on the parent is refused with "child-create has unresolved multi-tree recovery; next: child-create-resume <the original request.json> (journal phase '<phase>')" (the next step since 1.7.6), a retry of `child-create` is refused at its own preflight, and `repair-apply` clears the two recovery marks but never this journal (it does not take over another guarded writer's journal). Run `scripts/cli.py --root <parent> --authorized-root <tasks-root> child-create-resume <request.json>` with the exact original request document — the journal's `request_digest` must match it, so the executor that ran the create re-presents the same request. The actor is compared on its stable fields only (`model` / `provider`): the frozen event actor also carries the creating process's `process_id` / `process_start_time` / `session_id` / `boot_generation`, which no later process can present again, so the resume may run from another process, another conversation or after a reboot (a different model or provider is still `REPLAY_CONFLICT`). The command first verifies every landed fact with zero writes at stake: the committed `CHILD_CREATED` event against the request, the journal's parent/child/link/epoch/revision bindings against that event's payload, the canonical child tree (`_request_matches_child`), the child binding readback (canonical facts fully checked; only a possibly stale INDEX is skipped, the same narrow opt-out repair planning uses), and the child-create receipt. It then rebuilds the parent INDEX with the one runtime manifest, requires a strict readback, and only after that marks the journal `committed`, preserves its exact bytes in `.mutation-recovery-history.jsonl` (stage `before-clear`), and deletes it together with both recovery marks (also preserved first). A failed verification — no committed `CHILD_CREATED` event, unreadable or changed child tree, tampered or missing receipt, changed request — returns `BLOCKED`, `REPLAY_CONFLICT`, or `DIGEST_MISMATCH` and writes nothing. A journal left in `parent_committed` (the process was killed after the `CHILD_CREATED` event and the child-create receipt landed but before the commit finalized, so neither tree carries a recovery mark) is also resumed by this command and the same finalization path, and only after each fact the phase claims is found on disk by name — request digest, child-create receipt, `CHILD_CREATED` event, child tree with its parent binding, the parent's active edge to the child; any one missing returns `BLOCKED` naming it (a changed request is `BLOCKED` here, not `DIGEST_MISMATCH`) and writes nothing. Read back after a successful resume: `repair-check` reports no findings, the journal and both marks are gone with their bytes in the recovery history, the child tree and both events are untouched, and the next guarded write passes. A journal left in `child_committed` (the process was killed after the child `CREATED` event landed but before the parent `CHILD_CREATED` event: the child tree, its `CREATED` event and its bootstrap receipt are on disk, no handler marked either tree, and the parent's own `.mutation-journal.json` may still be the killed transaction's `prepared` document) is resumed by this command as well, and nothing about the phase is trusted. With zero writes at stake the child side must be found on disk by name — the journal's parent/child/link/epoch/revision bindings against the request, the child tree under the authorized root as a direct `subtasks/` member bound to this parent, exactly one child `CREATED` event by the same executor (stable actor fields) carrying its parent binding, exactly one bootstrap receipt for that event, a child `repair-check` without findings, child content equal to the request — and the parent side must still be untouched: no `CHILD_CREATED` for the request or child, no active edge, the parent exactly at the expected epoch and revision. Any miss returns `BLOCKED` naming the fact (another executor or changed child content is `REPLAY_CONFLICT`) and writes nothing. Only then, under the lease with the journal re-read and the parent CAS re-checked, the same parent-side commit `child-create` runs after its child side lands the `CHILD_CREATED` event (carrying the child `CREATED` event's frozen actor, as the binding readback requires), the child-create receipt, the INDEX rebuild and the strict readback, and the journal is marked `committed`, preserved in the recovery history and deleted; the killed transaction's recovery marks on the parent are cleared with their bytes preserved only after that readback. A journal left in `prepared` (the process was killed after the journal was written and before the child `CREATED` event was durable: nothing landed on the parent side, no handler ran, and the parent's own `.mutation-journal.json` is the killed transaction's `prepared` document) is rolled back by this command (since 1.7.6): with zero writes at stake the journal must bind to the request and to this parent root (request digest, parent / child / link id / epoch / revision, the link id being the one the request derives), the parent side must be untouched (no event for the request or the child, no active edge), the journal's `child_root` must be a direct `subtasks/` member of this parent, and whatever is on disk there must be exactly what that window writes — only `bootstrap_task` output (INDEX and manifests included) and at most the one child `CREATED` event by the same executor (stable actor fields); a readable `task-contract.yaml` must equal the contract the request derives; a symlink, a receipt, a recovery mark or any other file is refused. Any miss returns `BLOCKED` naming the fact (a changed request is `DIGEST_MISMATCH`, another executor `REPLAY_CONFLICT`) and writes nothing. Under the lease the uncommitted child tree is deleted entry by entry (the create's own, now empty `subtasks/` directory with it), the journal and the killed transaction's own `prepared` `.mutation-journal.json` are preserved in `.mutation-recovery-history.jsonl` (stage `before-clear`) and deleted; no event, no receipt and no recovery mark is written or cleared (a marker another failure left stays for `repair-apply`). The result carries `rolled_back: true`; a retry of `child-create` with the same request then passes. The five resumable phases are therefore `prepared` (rolled back), `needs_recovery` (the create's own handler marked the trees after its facts landed), `committed` (journal rewritten to committed, not yet deleted), `parent_committed` (parent event and child-create receipt landed, no mark), and `child_committed` (child side landed, parent side not yet).

For the full command/event/receipt inventory and legacy wrapper distinction, load [command-and-legacy-reference.md](references/command-and-legacy-reference.md). For runner behavior and unsupported phases, load [execution-and-runner.md](references/execution-and-runner.md).

## 7. Completion, final review, and continuation

`completion-check` determines eligibility from the verified contract/state and is read-only. `final-review` requires a final artifact path, artifact digest, readback digest, scope, review receipt, and reviewer identity; an artifact not read back and bound to the receipt is not accepted. `reopen` and `continue` advance epoch and bind `continues_from` only when their guarded preconditions pass. Revision/rework binds the prior attempt and the evidenced brief/source artifact/reviewer fields where the contract requires them. Broader review-round, late-result, and continuation policy is `PENDING`/`UNKNOWN` unless the exact contract is cited. `execution-record --evidence` items are written by the caller and must carry `evidence_id` together with `task_id`, `epoch`, `kind`, `path` and `digest` (`schema`, `version` and `readback_digest` are filled in when absent), for example `{"evidence_id": "<id>", "task_id": "<task-id>", "step_id": "<step-id>", "epoch": 0, "kind": "readback", "path": "runtime/evidence/<file>", "digest": "<sha256>", "readback_digest": "<sha256>"}`; the CLI refuses an item without a required key before any service call and names the missing keys, and never invents an `evidence_id`.

## 8. Legacy prohibitions

Do not treat `TASK.md`, `TASKS.md`, `INDEX`, metadata, README, changelog, inbox, or a checkbox as canonical state. Use `scripts/manage_task.py status` only as a guarded compatibility forward, never as a direct legacy writer; canonical Phase 3 `status` is a guarded W transition with its `DISPATCHED` event/receipt contract. Legacy `status`, `reset`, `update-index`, and legacy reindex writer paths are refusal, compatibility, or delegation surfaces, not implicit writers. Do not use raw rename/migration, delete/recreate, direct cleanup, or unguarded `rm -rf`; only the guarded placement commands below move existing tasks. They do not archive or rename them.

For historical/refusal examples and pitfalls, load [migration-and-archive.md](references/migration-and-archive.md) and [pitfalls.md](references/pitfalls.md).

## 9. Reference routing and minimal command index

| Scene | Minimum additional loading |
|---|---|
| ordinary task/query | `SKILL.md` only |
| lifecycle or review task | `lifecycle-and-state-machine.md` plus [Execution Focus and Convergence](references/lifecycle-and-state-machine.md) and `canonical-runtime-contract.md` |
| command/runner or refusal question | `command-and-legacy-reference.md` plus `execution-and-runner.md` |
| path/layout question | `task-directory-layout.md` |
| memory/nested-task question | `task-memory-and-subtasks.md` |
| migration/archive question | `migration-and-archive.md` |
| safety/pitfall question | `pitfalls.md` |
| first task creation, L0→L1 dispatch, or L1→L2 child proposal | `lifecycle-and-state-machine.md` + `task-requirement-intake/SKILL.md` + `hierarchical-delegate` authority |
| video/TTS/compositing/subtitle/slideshow | no reference is created in this stage; use the pending note below |

Existing-task placement: load [migration-and-archive.md](references/migration-and-archive.md). Q: `reparent-check`, `reparent-recovery-plan`, `reference-migration-plan`. W: `child-adopt`, `child-move`, `child-promote`, `task-relocate`, `child-rename` (same parent, server-derived basename, edge untouched; no parent-stream event), `reparent-resume`, `reparent-rollback`, `reference-migrate`. Never treat an indexed path, a preflight, or a count confirmation as depth authorization.

Minimal exposed command index: Q — `commands`, `contract`, `completion-check`, `describe`, `repair-dry-run`, `repair-check`, `repair-fill-plan`, `symlink-check` (read-only whole-tree link audit, stricter historical classification; exit code 2 with `PATH_ESCAPE` when a link is rejected), `reindex --mode Q`, and `source-rebaseline` without `--apply` (read-only drift listing); W — `bootstrap`, canonical `child-create`, `child-create-resume` (finishes an interrupted child-create whose facts landed; §6), canonical `status`, `accept`, `reopen`, `continue`, `abandon`, `dispatch`, `execution-record`, `review-record`, `revision-request`, `final-review`, `supersede`, guarded `repair-apply`, guarded `reindex-apply`, and guarded `source-rebaseline --apply` (re-records drifted step briefs into the source manifest; never the contract); protected delegation — `reconcile` records the actual execution/review event on success and quarantines failure; refusal — `set-extension`, `reset`, and `run`. Recovery driver script — `scripts/tf-recover-task.py <task-root> <authorized-root> [apply] [--expect-plan-digest <digest>]` (read-only dry run by default; `apply` runs one guarded `repair-apply` in the task's own dispatch identity with strict readback verification; see §6).

## 10. SECOND-STAGE and not-migrated material

The bounded current file had no detailed normative body for video/TTS/compositing, subtitle/slideshow production, or a complete TASK template, so no video-domain reference is claimed here. Long changelog/memory examples, nested-task automatic triggers, tar/archive/import/export, phase-directory rename cascades, tutorials, extended pitfalls, operation catalogs, and profile-level approved execution continuity remain pending, historical, or second-stage according to the source dispositions. This split does not promote any of them to an implementation guarantee.

The split and verification facts are recorded in [references-split-manifest.md](references/references-split-manifest.md) and [references-split-verification.md](references/references-split-verification.md).

## 11. Safe operating checklist

Before any operation, and before proposing the first task creation or any L0→L1/L1→L2 dispatch, run the ordinary-dialogue clarification/preflight gate in `lifecycle-and-state-machine.md`. Then identify the exact registry name and mode; resolve the authorized root and target; collect complete identity; snapshot and validate contract/digest/CAS; classify Q, W/IMPLEMENTED, registry-only, or `NOT_IMPLEMENTED`; append a typed event only through the guarded service; create receipt/evidence; project; read back; and verify the result. If a command is not exposed, a field is missing, a source/schema/test citation is absent, a projection conflicts with replay, or the target/CAS changes, stop and return a structured refusal or `PENDING`/`UNKNOWN` finding. Never convert uncertainty into a writer, cleanup, migration, acceptance, or success claim.

# Changelog — task-framework

## 2026-12-20 18:12:59 — v1.6.9

### fix: a DISPATCHED event whose dispatch id sits only in its nested attempt binds again for guarded repair/reindex
- Root cause: the legacy `status` transition (`active` / `in_progress`) wrote its `DISPATCHED` event through the mutation layer's attempt builder, which recorded the invoking identity's `dispatch_id` only inside `payload.attempt.dispatch_id` (and in the event identity); the top-level `payload.dispatch_id` stayed absent, while the `dispatch` writer sets it. `_dispatch_attempt_binding` accepted the nested attempt only when its `dispatch_id` was empty or equal to `payload.dispatch_id`, so it refused the framework's own event with `canonical DISPATCHED attempt dispatch_id mismatches event`. `_repair_receipt_source` therefore raised inside `repair_fill_plan`, which recorded an inspect-only `INSPECT_BLOCKED` finding and emptied the write set: every guarded `repair-apply` and `reindex-apply` plan for a task dispatched that way came back empty although the canonical facts verified. The guarded-recovery classification table filed the shape under "framework fix with an exact-artifact fixture from this task; never manual cleanup".
- Reader (`phase2/runtime.py`, `_dispatch_attempt_binding`): the dispatch id is bound when the payload top level and the nested attempt agree — either one alone is a complete binding, two present values must be equal, and a present `attempt.dispatch_id` must be a non-empty string. A real conflict (`payload.dispatch_id` and `attempt.dispatch_id` both present and different) is still refused with the same message; a non-string nested id is refused as `attempt dispatch_id is invalid`. The `attempt_id`, `task_id`, `epoch`, `actor` and reducer-state binding and the readback receipt binding (`receipt attempt binding mismatch`, `legacy receipt binding mismatch`) are unchanged.
- Writer (`phase2/mutation.py`): when the mutation layer builds the attempt for a `DISPATCHED` event, the identity's `dispatch_id` is now written at the payload top level as well as inside `attempt`, so every `DISPATCHED` event the framework writes carries both and the reader's agreement rule holds by construction. The reducer projects the top-level id into `state.dispatch_id` exactly as it already did for `dispatch`; replay comparison strips `dispatch_id`, so idempotent replays are unaffected.
- Effect on existing tasks: a task whose `DISPATCHED` event has the legacy shape (every task moved to `active` / `in_progress` through canonical `status` before this fix) is repaired by the ordinary guarded `repair-apply` / `reindex-apply` once its INDEX or projection manifest drifts — the legacy event is read as-is and never rewritten, no manual cleanup. Verified plan-only with this code on the incident task (INDEX and projection-manifest drift, `source_valid` true, canonical snapshot digest unchanged): `repair-apply` plans `rebuild-index` + `rebuild-projection-manifest` with journal/receipt/clear-journal system writes, `reindex-apply` plans `rebuild-index`; neither carries `INSPECT_BLOCKED`; the task tree was byte-identical before and after. The classification-table row (PS skill `task-framework-guarded-recovery`) is thereby resolved for this shape: it no longer needs a framework fix.
- Fixture: `tests/fixtures/tp-dispatched-attempt-binding`, produced by `tests/tools/build_dispatched_attempt_binding_fixture.py` on a synthetic task with the guarded framework from this worktree. The generator emulates the pre-fix writer explicitly (a DISPATCHED event's top-level `dispatch_id` is stripped before the event is built), so the legacy shape is reproducible on either side of the fix; `TP_FIXTURE_OUT` redirects a verification run so it does not replace the committed fixture. The INDEX projection is drifted the same way as the incident; no real address, host, project or product name appears (the generator fails on a leak pattern).
- Tests: `tests/test_dispatched_attempt_dispatch_id_binding.py` — the fixture is the legacy shape and its canonical facts verify with only the INDEX stale; `repair-apply` and `reindex-apply` plans for it are non-empty (`rebuild-index`, `record-receipt`) with no `INSPECT_BLOCKED`; `_repair_receipt_source` binds its attempt; `status` now writes the top-level id and the reducer projects it; conflicting top-level/attempt ids are refused in both directions while equal ids bind; a non-string nested id is refused (4 parameters); a receipt with another attempt id is still refused as `receipt attempt binding mismatch`; an unbound legacy repair receipt is still refused as `legacy receipt binding mismatch`. Red before the fix (9 failed, 3 passed — `runtime.py:2015` raised on the fixture), green after (12 passed).

## 2026-12-20 18:06:34 — v1.6.8

### fix: the leaf-13 unchanged-tree test restores the recorded file mode instead of a literal 0o644
- `tests/test_legacy_upgrade_source_capture.py::test_leaf13_task_root_and_input_tree_unchanged` chmods `input/data.csv` to `0o000` to force the `INPUT_UNREADABLE` refusal and restored it in `finally` with the literal `0o644`. The fixture file is created under the process umask (`0o664` under umask `0002`, `0o644` under `0022`), so under umask `0002` the restored mode did not match the `before` snapshot and the final `assert _snapshot_tree(task) == before` failed (`420` vs `436`); the case passed only under umask `0022`. The test now records `stat.S_IMODE(os.lstat(path).st_mode)` before the `0o000` chmod and restores that value in `finally`. No production code changed.
- Tests: the single case passes under umask `0002` and under umask `0022`; the full suite under umask `0002` is 1083 passed, 7 subtests passed (0 failed); `python3 -m compileall -q skills/task-framework` exits 0.

## 2026-12-20 07:32:07 — v1.6.7

### fix: symlink checks run per operation instead of scanning the whole task tree before every lock
- A symlink is no longer a reason to refuse a task operation. `file_lock` and `file_read_lock` call `_assert_task_root` (the root checks only); the whole-tree scan lives only in the explicit `symlink-check` command (`symlink_policy.audit_task`) and is no longer run before every read or write (the unused `_assert_task_tree` copy is removed). `repair._files` and `repair._validate_root` use the root check too. `phase3._snapshot_files` skips links instead of refusing the whole tree. A `child-create` therefore only checks `subtasks/`, the new child directory, and the parent control files; links in other subtasks, `uv`/`yarn` environments, or `input/`/`output/` do not block it.
- The only refusal is a write whose target, once the links on its path are resolved, leaves the task root or crosses a dangling link; it is refused before writing, naming the path, every link crossed, and where it would land. `_atomic_write(path, text, root=...)` applies this per operation: a non-control target that lands inside the task through in-task links is written and the crossed links are noted (`note_write`), an escaping or dangling one is refused before anything lands; control files (contract, INDEX, state, events, receipts, step briefs, projections — `is_control_path`) keep the per-path guard, and writes without `root` keep it too. `subtasks/` pointing outside the task is still refused for `child-create`.
- New `symlink_policy.py` (beside `scope.py`): `check_operation(operation, root, paths)` returns allow, refuse, or allow with notes (write, create, read; any other operation is uncovered: allowed with a warning and the same question), `audit_task` is the whole-tree audit (the historical `inspect_task`, now shared by `scripts/task_symlink_policy.py`; it classifies while walking through `scope.iter_scoped_paths_unsorted`, prints a progress line to stderr every 100,000 entries, and returns `counts` for in-task, outside, and dangling plus `scanned`), `classify_link` and `list_task_links` classify links as in-task, outside, or dangling, `links_on_paths` reports the links met on the paths one operation really touched, `drain_write_notes` hands the noted write links to the command result, `summarize_paths` records a link as `链接 → target` without reading the target, and `QUESTION` is the closing question (default: nothing is excluded).
- Readback and `describe` carry `symlinks` (path, target, resolved, scope), `symlink_notes` and `symlink_question`, but only for links on the paths the readback read (manifests, state, contract, briefs, projections, receipts, evidence) or only recorded (evidence reached through a link, paths named by events and receipts that run through a link, INDEX entries reached through a link); a link elsewhere in the task is not a census item, so `describe` reports an empty list and no question for it (use `symlink-check` to list the whole tree). Every W command result carries the links its writes crossed (`symlinks`, `symlink_notes`, `symlink_question`). `describe` also carries `code: "OK"`. The new Phase 3 command `symlink-check` (Q) runs the whole-tree audit and answers `PATH_ESCAPE` (contract exit code, 2 on this machine) when a link is rejected. `scripts/task_api.py symlinks` and the host-side `symlinks` subcommand of `skills/task-artifact-integrity/scripts/task_integrity.py` keep their behaviour through the shared audit.
- Third pass after review 4: `is_control_path` judges the lexical path and again the path with its links resolved, so a directory link that lands on a control directory (`output/state-link -> ../runtime/state`) keeps the per-path guard; evidence reached through a link is no longer refused on replay or readback — the event replay and the receipt readback skip link paths (`_validate_raw_paths(..., allow_links=True)`, writes keep refusing), the readback records it through `summarize_paths` as `链接 -> target` without reading the target or comparing its digest (`evidence_links`, `digest_verified: false`), an INDEX entry reached through a link (its leaf or a directory above it became the link) is reported under `symlinks` with the question instead of counted stale, and `describe` carries `symlink_notes`, `symlink_question` and `evidence_links`; a symlink leaf resolving inside the task is followed (target rewritten in place, same inode, link kept; the rewrite truncates and writes, it is not an atomic replace) while outside and dangling leaves stay refused; the write is anchored to the resolved directory (opened first, descriptor checked through `/proc/self/fd` to land inside the task, final component opened with `O_NOFOLLOW`, descriptor checked again before writing) so a directory swapped for an outside link after the check cannot redirect it; `refusal_message` names every hop of the resolution chain, not only the links on the lexical path; the result key is `symlink_question` everywhere (`check_operation` and `symlink-check` used `question`); the audit test now asserts classification happened before the walk ended and the `symlink-check` test asserts the JSON `exit_code`.
- Fourth pass after review 5: the INDEX rule above now really holds (an indexed entry reached through a link was excluded from the stale set but never named; it is added to the paths the readback reports, so `describe` names the link and asks), and it is one rule for a leaf link and for a directory link above indexed entries; every path an event or a receipt names that runs through a link is recorded by the readback too (`_linked_raw_paths`: named under `symlinks` with its path, the link is not read and no digest is compared, the question is asked); a write with `root` makes a relative path absolute below the task before the control-file judgment and the write decision, so a relative leaf link is followed and a relative control-file link is refused whatever the working directory is; one note per link (the evidence, event/receipt and INDEX remarks are appended to that link's own note instead of repeating it).
- Tests: `tests/test_symlink_scope_by_operation.py` (child-create beside a sibling subtask's outside link; write through an escaping or dangling link is refused before writing and names the link, with and without `root`; write through an in-task link lands inside and is noted; control files keep the per-path rule even with `root`; describe is `OK` and reports only the links it touched; the audit classifies while walking and reports progress; write notes reach the next command result; evidence summary records `链接 → target`; `symlink-check` rejects with in-task, outside, and dangling counts; uncovered operation warns and asks; `create` conflict; second to fourth pass: in-task link noted, control files with `root` (9 parameters), audit classifies while walking, write notes reach the next result, bound evidence that is a link is recorded (2 scopes, one note per link), leaf link followed (inside, outside, dangling), the directory is rechecked after open, every hop of the chain is named, an indexed file or a directory of indexed entries that became a link is reported and asked about (4), event and receipt paths through a link are recorded not read, a relative target with `root` is judged below the task (2)). Rewritten assertions: `tests/test_scope.py`, `tests/test_tool_environment_scope.py`, `tests/test_repository_and_external_scope.py` (links elsewhere no longer fail readback and are not reported by it; the explicit listing and audit name them), `tests/test_f3_symlink_paths.py` (control-file links still refuse; the exception type is the `RuntimeIntegrityError` family).
- After the final review (review 6; documentation and comments only, 2026-12-20 08:05:42): `symlink-check` is listed in the four command indexes (`SKILL.md` sections 6 and 9, `references/command-and-legacy-reference.md`, `docs/COMMAND-MATRIX.md`) as the read-only explicit whole-tree audit that exits with `PATH_ESCAPE` (exit code 2 on this machine) when a link is rejected. The audit deliberately keeps the stricter historical classification of the old whole-tree check: an absolute link is rejected even when its target lies inside the task, while the per-operation checks (`describe`, `child-create`, repair, readback, the write decision) let the same link through — the old whole-tree check is kept as it was, as a named command. The whole-tree-era sentences left in `references/pitfalls.md` and `references/task-directory-layout.md` and five code comments (`symlink_policy.py` module docstring and `_entry`, `scope.py` twice, `phase3/service.py`) are aligned with the per-operation rule, and the `links_on_paths` docstring names the recorded-but-not-read paths too. No code logic and no test changed.

## 2026-12-20 02:19:06 — v1.6.6

### fix: tool environments below runtime/ no longer block describe, readback, or child-create
- `_assert_task_tree` refused the whole task tree on the first symlink below any subtask `runtime/`, and a lane's virtual environment (`runtime/uv-env`, `runtime/venv-pr61`, with `bin/python` pointing at the system interpreter) consists of such links. `describe` on the PR review desk parent answered `BLOCKED` (exit 13, `symlink path component refused`), so its epoch and version were unreadable and canonical `child-create` could not run.
- `scope.is_tool_environment_root` and `scope.is_tool_environment_path`: a real directory (not a symlink) below the first `runtime/` component of its relative path that is named `node_modules` or contains a regular `pyvenv.cfg` is a tool environment; it and everything below it are out of canonical scope (not traversed, digested, symlink-checked, indexed, or a deliverable). The exemption never applies when `state`, `steps`, `evidence`, or `receipts` appears anywhere after that `runtime/` component (the framework-owned `runtime/state`, `runtime/steps`, `runtime/evidence`, `runtime/receipts`, including below a nested `runtime/` component), nor outside `runtime/`; links there stay fail-closed. A symlink pointing at an environment directory is not an environment and is refused like any other link. A path carrying a `..` component is never inside an environment, so such INDEX entries stay in scope and are reported as drift. `is_canonical_task_path` applies the same rule, so old INDEX entries below an environment are out of scope rather than drift.
- Tests: `tests/test_tool_environment_scope.py` (environment links pass readback; links in `input/`, `output/`, beside the contract, and non-environment links under `runtime/` stay refused; an environment outside `runtime/` is refused; planted markers in control directories grant nothing, also below a nested `runtime/` component; a symlinked environment directory is not an environment and stays refused, as does a link to another task's environment; a path with `..` is never an environment path; a stale INDEX entry below an environment is not drift; the contained relative input alias rule is unchanged).

## 2026-12-20 03:29:12 — v1.6.5

### docs: request id and every timestamp reach the seconds
- `docs/SUBTASKS.md`: a `child-create` request's `request_id` is written `req-<short-name>-<YYYYmmdd-HHMMSS>` — the time part reaches the seconds and is never the date alone, because a date-only id shows no order among one day's requests; the same holds for every timestamp written into a document, a file name, or a record.

## 2026-12-19 05:15:46 — v1.6.4

### fix: one receipt per guarded reindex/repair apply, and stale INDEX is drift, not recovery
- The repair/reindex receipt id was `receipt-{operation}-{source_digest[:20]}`, constant per dispatch attempt, so a second reindex (every ledger edit after a refresh makes INDEX stale again) or a second repair collided with the first receipt, was refused with `legacy receipt binding mismatch`, and — because the journal had already been written — left the task in `needs_recovery`. Each apply now records its own receipt: the base name, then `-2`, `-3`, … for later applies on the same source event. A pre-attempt-id receipt under the base name keeps it, so the replay check still reuses the interrupted apply's receipt.
- A lifecycle write attempted while the INDEX projection was stale answered BLOCKED but also wrote `needs_recovery.json`. It now answers BLOCKED without recovery facts when the canonical facts (events, receipts, contract, state, briefs) verify; a tampered receipt or event still surfaces as recovery state.
- Tests: `tests/test_repair_receipt_per_apply.py` (two reindexes and two repairs in one attempt, both receipts bound to the attempt; stale-INDEX lifecycle write is zero-write).

## 2026-12-17 20:36:16 — v1.6.3

### fix: replace the real-task fixture with a generated generic artifact
- `tests/fixtures/tp-reindex-legacy-receipt` is now produced by `tests/tools/build_tp_reindex_legacy_fixture.py` on a synthetic task (same pre-attempt-id `reindex-apply` incident shape, single-entry fresh recovery history); it carries no real address, host, project or product name.
- `tests/test_reindex_legacy_receipt_recovery.py` derives task id, receipt name, dispatch attempt and plan digest from the fixture instead of hard-coding them.

## 2026-12-15 20:26:58 — v1.6.2

### fix: chain the legacy receipt attestation to preserved before-apply digests at any sequence
- The written-phase journal of a failed guarded apply used to be attested only at history sequence 4, chained to the sequence 1/2 `before-apply` records. Tasks with an earlier failed attempt (extra `before-apply` pairs) could therefore never recover.
- `chained` now means: the record's `previous_journal_digest` / `previous_recovery_digest` equal the raw digests of preserved `before-apply` records for those paths with a lower sequence; `fresh` means both are null. Sequence numbers are no longer hard-coded.
- Tests: `tests/test_legacy_chain_sequence_independent.py` prepends an older failed attempt to the exact EIR artifact (recovery still binds) and proves a written record chained to an unpreserved or later-preserved digest is zero-write.

## 2026-12-15 20:19:12 — v1.6.1

### fix: bind guarded repair receipts to dispatch attempts and recover pre-attempt-id receipts
- Guarded `repair-apply` and `reindex-apply` receipts now carry the canonical DISPATCHED `attempt_id`, so a freshly written receipt on a dispatched task passes readback instead of leaving `needs_recovery.json` plus a `needs_recovery` journal behind.
- Readback accepts pre-attempt-id repair receipts only through a closed, journal-attested binding: `_LEGACY_REPAIR_OPERATIONS` maps `repair-apply` to `task-root` and `reindex-apply` to `canonical-index` with the exact receipt-id prefix, result key set, single `rebuild-index` write, INDEX evidence shape, and the written-phase mutation journal preserved in `.mutation-recovery-history.jsonl`.
- Two attested history layouts are recognised, both fail-closed: `chained` (prior journal and marker preserved as sequence 1/2 `before-apply` records, written journal at sequence 4 chained by their raw digests) and `fresh` (no prior journal or marker existed: the written journal is sequence 1 with null `previous_*` digests; later recovery entries do not invalidate it).
- A legacy receipt's `result.actor` may be the dispatch actor or the CLI operator identity; the canonical binding stays the top-level `identity` equal to the source event actor.
- Tests: exact-artifact fixtures `eir-legacy-receipt` and `tp-reindex-legacy-receipt`; guarded recovery preserves the legacy receipt bytes and the marker/journal bytes in the history before `delete-after-readback`; a tampered receipt, history record, or dispatch attempt is zero-write.

## 2026-12-02 01:42:18 — v1.6.0

### feat: enforce mode-aware brief schema and fail-closed runtime admission
- Added structured `brief_role.unit_kind` and `brief_role.terminal` fields to task and step contracts.
- Added the six legal FLAT/HIERARCHICAL combinations and work-type support validation.
- Added stable `INVALID_BRIEF` reason codes and exact conflicting paths to error results.
- Propagated structured brief fields through CLI step loading and runtime canonical briefs.
- Rejected invalid briefs before task-root writes and preserved no-write behavior.

## 2026-12-02 01:01:12 — v1.5.1

### feat: enforce admission in code and document operations
- Added pre-write brief validation to `code-write` and `document-write` operations.
- Required `INVALID_BRIEF` for malformed or incompatible operation briefs and `BLOCKED` only for valid external gates.

## 2026-12-02 00:57:31 — v1.5.0

### feat: execution-mode and brief admission
- Added DIRECT, FLAT, and HIERARCHICAL mode selection before task, child, dispatch, receipt, or event writes.
- Added independent `brief_role`, `work_type`, and `assigned_level` contract fields.
- Added fail-closed `INVALID_BRIEF` validation for malformed, unlisted, or incompatible brief combinations.
- Distinguished valid blocked execution gates as `BLOCKED` rather than invalid briefs.
- Prohibited L3 and deeper conversation delegation while preserving task-DAG bookkeeping as a separate concern.

## 2026-11-29

### feat: guarded canonical repair and reindex apply
- Added journaled `repair-apply` and `reindex-apply` W operations behind the
  Phase 3 registry and CLI.
- Plans bind the authorized root/scope, canonical facts, file CAS, typed write
  sets, actor identity, receipt/evidence, and strict byte/digest/replay
  readback. Recovery markers and mutation journals are cleared only after a
  successful validated readback; incomplete recovery remains blocked.
- `reindex-apply` is limited to the canonical `INDEX` projection target.

## 2026-08-06 (v1.1.0)

### feat: manage_task.py — task lifecycle commands
- `create` — directory + hash + metadata + templates
- `status` — update `## Status` and regenerate the indexes
- `view` — print README.md + TASK.md (hash/dir/name resolution)
- `reset` — clear output/ + reset checkboxes + set status active (`--no-hard` for soft reset)
- All commands regenerate task-framework-owned root indexes

### fix: code quality (A1-A4, B1/B4/B6, C2/C3/C6)
- A1: replace 4 stale ~/.hermes/skills/ hardcoded paths with relative scripts/ paths
- A2: cmd_init .hermes-task.json schema 5→12 fields (matches cmd_create)
- A3: unify three index systems — reindex calls update-index.py, list scans dirs directly
- A4: task-runner.sh log path logs/ → output/logs/ (matches task_reset cleanup scope)
- B1: hash6() uses secrets.token_hex(3) instead of md5(random) across all 3 scripts
- B4: _safe_move_file/_safe_move_dir rollback on failure (clean dst, preserve src)
- B6: path handling rejects traversal and preserves task-root boundaries
- C2: remove stale "Skill 文件结构一览" section (listed 3 scripts, actually 5)
- C3: add .gitignore, remove tracked __pycache__/*.pyc
- C6: unify env var resolution — all 3 scripts share _resolve_tasks_root() (HERMES_TASKS_ROOT | HERMES_TASKS_DIR → profile config → global config → fallback)

### docs: SKILL.md updates (D1-D5)
- D1: trigger signal section uses manage_task.py create instead of ad-hoc bash
- D3: update create_task.py reference to manage_task.py create
- D4: Named Outputs uses task_ref.set_output() instead of inline python -c
- D5: resolve_ref/check_cycles reference scripts/task_ref.py instead of inline code

## 2026-06-06

- feat: hash-based task_view — search by hash, name glob fallback (92b838d)
- feat: scripts layout — task-runner.sh, task_ref.py with ref: resolution + cycle detection (92b838d)
- feat: CHANGELOG.md template — per-task memory with append-only log format (92b838d, 435f85d)
- fix: browser-screen-record-task scripts/ path alignment (927124f)
- feat: venv management — auto uv venv + pip install per task (927124f)

## 2026-06-05

- feat: timeline chart preview — Phase 3 generate_timeline_chart() shows text bar chart before compositing (c1c0b24)
- refactor: phase dir naming — name-hash6/ instead of phase_NN_name-hash6/ (f3adf22)
- refactor: hash naming — random 6-char hash instead of sequential naming (f4adfb5)
- feat: user-owned REQUIREMENTS.md handling — task-framework never modifies it (723c68b)
- refactor: skill architecture — generic utils/ in scripts/, skill-local .venv, script generation pattern (26e1383)
- feat: TASK.md validation — pre-execution format check, no auto-fix, ask first (2d24006)
- feat: personal/standards symlink support (3ed3c85)
- feat: phase isolation directories for cross-skill composite tasks (05ab115)
- docs: timestamp conversion — separate .mmm and .mmmmmm sections (14b7a68)
- feat: Data Flow table — links files to format docs in composite task templates (7de9fcb)
- feat: composite task model — parallel execution (和 Phase X 同步进行), dependency waits (等待 Phase X 完成) (17a7d26)
- feat: cross-skill composite task support — Skills section, dependency resolution (658c4bc)
- fix: no-placeholder-guessing rule — never fill task placeholders from conversation (78b0388)
- fix: English-only commit messages in quality-gate (78b0388)
- feat: failed status — task_setstatus supports failed/completed/cancelled/paused
- feat: task_reset — reset checkboxes, clear logs/docs, re-enable re-execution
- refactor: four-doc split — PRD + product design + TRD + tech design document-write ref

## 2026-06-04

- fix: document-write references — update to four-doc split
- fix: PROJECT_STRUCTURE.md — tasks path ~/tasks/ → ~/studio/hermes/tasks/

## 2026-06-03

- feat: initial task-framework skill
- Three-layer model: Methodology / Container / Tooling
- Operation catalog: info-search, code-write, paper-reproduce, document-write, code-review, data-analysis
- Composite patterns: software-dev, research, code-review-session
- Task directory structure: tasks/<ts>.<name>-<hash6>/ with TASK.md, README.md, logs/, docs/, scripts/
- Task lifecycle: task_create, task_view, task_list, task_setstatus, task_run, task_submit, task_reset
- Execution strategies: Inline / Script / Subagent / Cron
- Merge from project-tasks skill

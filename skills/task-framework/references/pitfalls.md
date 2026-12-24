# Pitfalls and fail-closed rules

Load this reference when reviewing a proposed workaround, resolving an authority conflict, or checking safety boundaries. It is normative safety guidance derived from the bounded contract plus explicit historical corrections; it is not a command catalog. Ordinary tasks do not need it.

## Do not turn projections into authority

Do not edit `TASK.md`, `TASKS.md`, `INDEX`, metadata, README, changelog, inbox, or a checkbox to manufacture status, completion, acceptance, or replay. Reconcile projections against contract plus append-only events. Do not run direct `update-index` or legacy reindex writers as a repair shortcut.

## Do not fill uncertainty with mutation

Missing required provider/model provenance, author/reviewer/process identity, evidence, changed CAS, ambiguous root, path escape, parse failure, or readback conflict is a structured refusal or `PENDING`/`UNKNOWN`. Dispatch/invocation metadata is optional and advisory only; absence or change never rejects a valid operation. Never invent defaults, broaden scope, retry silently, roll back facts, or claim success.

The same holds for a canonical `DISPATCHED` event: its dispatch id is bound when the payload top level and the nested `attempt` agree — either one alone is a complete binding, two present values that differ are a binding conflict — so a legacy `status` event whose id sits only inside `attempt` is repaired by guarded `repair-apply` / `reindex-apply` like any other; never edit the event or clean up by hand.

## Do not use destructive or raw workarounds

Raw rename/migration, copy-then-delete, delete/recreate, direct cleanup, and unguarded `rm -rf` are prohibited current instructions. The historical `task_reset --hard`/clean-up pattern is retained only as a prohibited correction; legacy reset is a zero-write `NOT_IMPLEMENTED` refusal. No old wrapper becomes canonical because it is convenient.

## Do not mistake a tool environment for evidence, or relax the refusal for other links as write targets

A virtual environment or `node_modules` below `runtime/` is execution tooling: its absolute interpreter links are expected and are not a path escape, and its files are not task evidence. Keep such environments below `runtime/` and outside `runtime/state`, `runtime/steps`, `runtime/evidence`, and `runtime/receipts`; a `pyvenv.cfg` planted there grants no exemption and the environment stays in scope, at any depth and also below a nested `runtime/` component. The environment directory must be a real directory: a symlink pointing at an environment directory is not an environment and stays in scope like any other link: it is refused only when it is the target of a write, and reads list it when they touch it. Do not widen this into a general allowance for links under `runtime/`: source snapshots, worktree links, and test fixtures placed there stay in scope (refused only as write targets; listed by the explicit `symlink-check` command, the read-only whole-tree audit, which exits with `PATH_ESCAPE` (exit code 2 on this machine) when a link is rejected and keeps the stricter historical classification — an absolute link is rejected there even when its target is inside the task; reads list only the links they touch), so keep them under an external checkout boundary (`worktrees/`, `repos/`, `repositories/`).

Non-control directories below `runtime/` are process workspaces. As soon as a directory there contains `pyvenv.cfg`, it leaves the manifest, the INDEX comparison, and the task snapshot, even when its files were indexed before the marker appeared. Do not put anything that must stay traceable there; evidence belongs under `output/` or `runtime/evidence/`. The same holds for a directory the task itself declares in `runtime/scan-exclusions.json`: a declared workspace leaves traversal, digests, snapshots, repair, and the link audit entirely and is not protected, so never point the declaration at a directory that holds evidence, briefs, state, or receipts — the framework refuses control names, path-like names, and malformed declarations rather than guessing.

## Do not work around a recovery history, an open journal, or a failed apply by hand

A recovery history that the current writer did not produce is read, never edited. Lines the 2026-12-08 writer left under stage `receipt-collision` (a prior `receipt-repair-apply-<20 hex>.json` / `receipt-reindex-apply-<20 hex>.json` preserved before a refusal) are accepted since 1.6.11 through a closed table and every other check still applies to them line by line; any other stage or path is refused. Do not migrate, rewrite, or truncate `.mutation-recovery-history.jsonl` to make a readback pass — the next guarded write appends after the legacy sequence on its own.

A failed guarded apply never ends with nothing written: it leaves `needs_recovery.json` and a `needs_recovery` journal even when preserving their prior bytes failed, and the marker's `details.preserve_error` names that failure. Never delete such a marker by hand or treat its absence of `details` as a sign that nothing was preserved; finish the apply with its own command and let that command clear what belongs to it.

An open journal belongs to the guarded writer that wrote it. A `source-rebaseline` journal (`operation: source-rebaseline`) is finished only by `source-rebaseline --apply --plan-digest <its plan_digest>` with an approval newly signed for that digest — the dry run answers `PENDING_JOURNAL` with that command and plans nothing over the journal; `repair-apply` and `reindex-apply` refuse it with the same command instead of taking it over, and a resume verifies the tree against the journal's recorded evidence before it writes anything. Do not hand-edit the journal, do not re-plan over it, and do not clear its marker before the resume has passed its strict readback.

## Stop every other writer before a recovery or any apply

A long-running writer inside the task tree (a queue daemon rewriting its heartbeat and ledgers every few seconds) makes every strict readback a lottery: a file it touches between the INDEX write and the readback leaves the INDEX stale and the apply in `needs_recovery`. The recovery driver refuses to start while an INDEX-covered file was modified within the last 30 seconds; it names the files and only an explicit `--quiet-confirmed` lets it continue. Files that must keep changing on their own are declared volatile: a task-relative glob list, treated exactly like receipts, in the regular file `runtime/volatile-paths.json` (`{"schema": "task-volatile-paths", "version": "v1", "paths": [...]}`) or, for a list fixed at bootstrap, in the contract's optional `volatile_paths` (the contract is pinned by the source manifest, so a contract edited later is source drift no guarded command re-records). They leave the INDEX and stay INDEX-covered as a declaration; a glob reaching a canonical source, projection, recovery fact, or declaration file is refused, and a malformed declaration refuses traversal. Adding or changing the declaration stales the INDEX once: the guarded `reindex-apply` rebuilds it and drops the declared paths, after which their rewrites no longer stale anything. A stale-INDEX failure names the differing paths of each kind, and the recovery marker carries them in `details.index`; a resumed `source-rebaseline` re-runs its own `rebuild-index` for up to three rounds before it fails, still fail-closed.

## Check command mode and evidence

Use literal parser names and distinguish canonical Phase 3 `status` from legacy status writers. Q-mode cannot smuggle in cache, temp, index, migration, cleanup, or legacy-writer output. W-mode requires identity, target policy, CAS, receipt/evidence, projection, and readback. A runner or registry entry that returns `NOT_IMPLEMENTED` cannot be presented as successful execution.

Return to [SKILL.md](../SKILL.md), or load [canonical-runtime-contract.md](canonical-runtime-contract.md) for the full mutation sequence.

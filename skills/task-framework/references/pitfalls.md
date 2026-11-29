# Pitfalls and fail-closed rules

Load this reference when reviewing a proposed workaround, resolving an authority conflict, or checking safety boundaries. It is normative safety guidance derived from the bounded contract plus explicit historical corrections; it is not a command catalog. Ordinary tasks do not need it.

## Do not turn projections into authority

Do not edit `TASK.md`, `TASKS.md`, `INDEX`, metadata, README, changelog, inbox, or a checkbox to manufacture status, completion, acceptance, or replay. Reconcile projections against contract plus append-only events. Do not run direct `update-index` or legacy reindex writers as a repair shortcut.

## Do not fill uncertainty with mutation

Missing required provider/model provenance, author/reviewer/process identity, evidence, changed CAS, ambiguous root, path escape, parse failure, or readback conflict is a structured refusal or `PENDING`/`UNKNOWN`. Dispatch/invocation metadata is optional and advisory only; absence or change never rejects a valid operation. Never invent defaults, broaden scope, retry silently, roll back facts, or claim success.

## Do not use destructive or raw workarounds

Raw rename/migration, copy-then-delete, delete/recreate, direct cleanup, and unguarded `rm -rf` are prohibited current instructions. The historical `task_reset --hard`/clean-up pattern is retained only as a prohibited correction; legacy reset is a zero-write `NOT_IMPLEMENTED` refusal. No old wrapper becomes canonical because it is convenient.

## Check command mode and evidence

Use literal parser names and distinguish canonical Phase 3 `status` from legacy status writers. Q-mode cannot smuggle in cache, temp, index, migration, cleanup, or legacy-writer output. W-mode requires identity, target policy, CAS, receipt/evidence, projection, and readback. A runner or registry entry that returns `NOT_IMPLEMENTED` cannot be presented as successful execution.

Return to [SKILL.md](../SKILL.md), or load [canonical-runtime-contract.md](canonical-runtime-contract.md) for the full mutation sequence.

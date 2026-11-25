# Narrow-fix artifact — repair exposure semantics

## Scope and disposition

- Worktree: `/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction`
- Narrow fix: unify `repair-check` / `repair-fill-plan` as currently exposed, CLI-available, guarded read-only Q commands with registry `IMPLEMENTED` status.
- Modified documentation: `skills/task-framework/SKILL.md` and `skills/task-framework/references/command-and-legacy-reference.md` only.
- Historical inventory disposition: preserved unchanged. No Phase 1 inventory, manifest, verification record, source, registry, schema, CLI, test, adjacent skill, PS, pip, remote, service, cache, database, or deployment content was modified.
- Review disposition: blocker fix complete for the two target documents; this artifact does **not** claim split review PASS.

## Pre/post hashes

| File | Pre-fix SHA-256 | Post-fix SHA-256 |
|---|---|---|
| `skills/task-framework/SKILL.md` | `0670c0d82967f9d510af45fdfab6d98eecca5b1cf588e8977c6544468b686716` | `bb1f008537e08ee9e0da5a874972e0835c1171bb43f8361d558b173bfcac4948` |
| `skills/task-framework/references/command-and-legacy-reference.md` | `c147701434df428430cdc4dada3c4003dd3bab3dac9f505518a0d4800fa1c82f` | `a6d03c403448173bf65d65590e906ad57c3cbe6fd24f3fee2cda2372b54a807b` |

## Source evidence

- `skills/task-framework/phase3/cli.py:106-107`: parser creates the literal `repair-check` and `repair-fill-plan` subcommands.
- `skills/task-framework/phase3/cli.py:161-168`: CLI dispatch recognizes those literal names and invokes the guarded repair service mode.
- `skills/task-framework/phase3/registry.py:126-129`: `_spec` maps implemented specs to `cli_available=True` and `status=IMPLEMENTED`.
- `skills/task-framework/phase3/registry.py:151-152`: registry defines both commands as `mode="Q"`, with no write paths and `query_exit_code=0`.
- `skills/task-framework/SKILL.md:95,97,124`: current Q boundary, guarded read-only exposure, no ordinary state/projection/event/receipt/cache/temp writes, literal spelling, refusal of apply substitution, and recovery-marker boundary.
- `skills/task-framework/references/command-and-legacy-reference.md:11,27,35`: matching command table, recovery/no-write boundary, and literal parser spelling/refusal wording.

## Historical inventory versus current source drift

`skills/task-framework/references/references-split-manifest.md:10` retains the pre-fix command-reference hash and semantic ownership, while `skills/task-framework/references/references-split-verification.md:25` records the earlier compact Q boundary. Those historical records did not state the current CLI exposure/`cli_available` evidence as explicitly as the live source. The current `phase3/cli.py` parser/dispatch and `phase3/registry.py` Q/IMPLEMENTED records are the authoritative evidence for the reconciled wording. The historical inventory was not rewritten.

## Verification

- Static command/link/semantic/old-dangerous-phrase scan: `python /home/hauzer/.hermes/profiles/smart-health-care/cache/scratch/verify_repair_exposure.py` — PASS, 13 checks, 0 failures; relative links `broken=[]`; old dangerous spellings had no non-prohibition hits.
- Targeted `git diff --check -- skills/task-framework/SKILL.md skills/task-framework/references/command-and-legacy-reference.md`: exit 0, no output.
- Full `git diff --check`: exit 0, no output.
- Tests were not run, per scope prohibition. No service/cache/database write or runtime test was performed.

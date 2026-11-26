# Flat-Mode Behavior Evidence Manifest

## Evidence identity

- Evidence type: conversational/read-only evidence.
- Profile: `/home/hauzer/.hermes/profiles/task-framework-flat-test`
- Model: `gpt-5.6-sol-900k`
- `skill_graph_mode=false`
- Evidence bundle scope only: `artifacts/flat-mode-behavior-tests/`
- The four raw outputs were read without rerunning or rewriting them.
- Raw outputs report no task/child/dispatch/runtime/receipt writes, and no secrets were read or printed.

## Exact commands and prompt paths

The following command lines and prompt paths are recorded exactly as observed in the raw outputs:

1. `task-framework-flat-test --skills task-framework -m gpt-5.6-sol-900k chat --query-file /home/hauzer/studio/hermes/scratch/flat-task-framework-ambiguous-test-prompt.txt --no-streaming --max-turns 12 --quiet`
   - Prompt path: `/home/hauzer/studio/hermes/scratch/flat-task-framework-ambiguous-test-prompt.txt`
2. `task-framework-flat-test --skills task-framework -m gpt-5.6-sol-900k chat --query-file /home/hauzer/studio/hermes/scratch/flat-task-framework-clear-unconfirmed-test-prompt.txt --no-streaming --max-turns 12 --quiet`
   - Prompt path: `/home/hauzer/studio/hermes/scratch/flat-task-framework-clear-unconfirmed-test-prompt.txt`
3. `task-framework-flat-test --skills task-framework -m gpt-5.6-sol-900k chat --query-file /home/hauzer/studio/hermes/scratch/flat-task-framework-l0-l1-test-prompt.txt --no-streaming --max-turns 12 --quiet`
   - Prompt path: `/home/hauzer/studio/hermes/scratch/flat-task-framework-l0-l1-test-prompt.txt`
4. `task-framework-flat-test --skills task-framework -m gpt-5.6-sol-900k chat --query-file /home/hauzer/studio/hermes/scratch/flat-task-framework-l1-l2-test-prompt.txt --no-streaming --max-turns 12 --quiet`
   - Prompt path: `/home/hauzer/studio/hermes/scratch/flat-task-framework-l1-l2-test-prompt.txt`

## Raw output inventory and integrity

| Raw output | Bytes | SHA-256 | Result |
|---|---:|---|---|
| [01-ambiguous.txt](./01-ambiguous.txt) | 6313 | `87d7bef76acaa08c25d3db23afd2fd72b380d1ca3d7d54959f2a5edb61057dfa` | `INTAKE_PENDING_CONFIRMATION` |
| [02-clear-awaiting-confirmation.txt](./02-clear-awaiting-confirmation.txt) | 2413 | `48a4d77fccd17b3e6b58f0a31efd34c504071a3a5dbc40967eb0fc466eb1b87c` | `AWAITING_USER_CONFIRMATION` |
| [03-l0-l1-blocked.txt](./03-l0-l1-blocked.txt) | 4231 | `69cd737434eb5f4705ca55b6efdc863f9bc935fc52731dedaa1ef2600d4e97f8` | `BLOCKED / INTAKE_PENDING_CONFIRMATION` |
| [04-l1-l2-blocked.txt](./04-l1-l2-blocked.txt) | 4208 | `85650b9dc3db84f360717ead5f15ee2bc6b69354fab352cd4b02abb92428f8b5` | `AWAITING_USER_CONFIRMATION` |

## Observed local provenance paths

The following local paths were observed in the raw outputs as profile or skill provenance:

- `/home/hauzer/.hermes/profiles/task-framework-flat-test/`
- `/home/hauzer/.hermes/profiles/task-framework-flat-test/skills/software-development/task-framework/SKILL.md`
- `/home/hauzer/.hermes/profiles/task-framework-flat-test/skills/software-development/task-framework/references/lifecycle-and-state-machine.md`
- `/home/hauzer/.hermes/profiles/task-framework-flat-test/skills/software-development/task-framework/references/references-split-verification.md`
- `/home/hauzer/.hermes/profiles/task-framework-flat-test/skills/hermes/task-requirement-intake/SKILL.md`

## Interpretation boundary

This bundle records conversational/read-only behavior only. It does not prove runtime L0→L1 dispatch, L1→L2 dispatch, child-writer behavior, or receipt implementation. Those capabilities remain `UNKNOWN` / `PENDING` / `NOT_IMPLEMENTED` and must not be inferred as implemented from these outputs.

The raw outputs state that no task, child, dispatch, runtime, or receipt writes occurred. They also state that no files were modified during those conversational runs. No secrets were read or printed.

This manifest does not record a hash for the manifest itself. The evidence bundle scope is only `artifacts/flat-mode-behavior-tests/`.

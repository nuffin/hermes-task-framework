# References split verification

This is the Phase 2 structural-split verification record. It reports static/read-only checks and does not claim a final content-review or release PASS.

## Scope and hashes

- Worktree: `/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction`
- Target: `skills/task-framework/SKILL.md`
- Before hash from preserved Phase 1 fix artifact: `85b38aa21dbe7fbd159dad62d1805bb7afd792a8a0b9d598f3318b38053d2e29` (243 lines, 23191 bytes).
- After hash observed after this split: `0670c0d82967f9d510af45fdfab6d98eecca5b1cf588e8977c6544468b686716` (134 lines, 11571 bytes).
- Phase 1 frozen candidate baseline: 1506 lines, 71581 bytes, SHA-256 `413d919bf87f9f56d7045280671c956faa0229afd2416db8d4a6eac4c4c6fc7d`.

## Checks

| Check | Result | Observed fact |
|---|---|---|
| pre-edit hash recorded | PASS | Phase 1 evidence records the immediately prior `SKILL.md` hash, line count, and byte count. |
| post-edit hash/size | PASS | `SKILL.md` is 134 lines and 11571 bytes; after SHA-256 is recorded above. |
| relative link resolution | PASS | Phase 2 set has 28 relative Markdown links and 0 broken targets after this file was created. |
| headings | PASS | Phase 2 set headings are unique within each file; no heading scan error. |
| tables | PASS | Phase 2 set table rows have consistent pipe structure; no malformed row observed. |
| code fences | PASS | Phase 2 set has 0 code-fence delimiters and no unbalanced fence. |
| semantic IDs | PASS | All 35 IDs occur exactly once, in this split manifest; no duplicate or missing ID. |
| authority ownership | PASS with route-summary exception | Each ID has one manifest owner; `SKILL.md` keeps only compact route/core boundaries and each reference owns its detailed topic. No reference claims to override runtime/schema/registry/CLI/tests. |
| Q-mode boundary | PASS | Main and command reference retain literal `repair-check`/`repair-fill-plan`, recovery-marker limits, no-write boundary, and refusal semantics. |
| reconcile boundary | PASS | Reconcile is documented as protected delegation; no `RECONCILE` runtime event/receipt is asserted. |
| dangerous phrase scan | PASS for Phase 2 set | `rm -rf`, `task_reset --hard`, `manage_task.py`, and `update-index` occur only in prohibitions, historical/refusal boundaries, or canonical-status distinction. |
| `git diff --check` | PASS | Targeted check over `skills/task-framework/SKILL.md` and `skills/task-framework/references` returned exit 0. |
| authorized delta | PASS relative to Phase 1 baseline | This worker changed only target `SKILL.md` and files under target `references/`; unrelated pre-existing worktree changes were preserved. |
| manifest readback | PASS | 10 manifest rows match current file existence, bytes, lines, and SHA-256; manifest excludes only its own self-hash. |
| full worktree diff scope | UNKNOWN | The worktree already contains unrelated tracked/untracked Phase 1 changes recorded in `git-status.txt`; a full-tree diff therefore cannot be asserted as target-only without deleting or resetting those changes, which is prohibited. |

## Scenario minimum loading sizes

| Scenario | Minimum set | Lines | Bytes |
|---|---|---:|---:|
| ordinary task/query | `SKILL.md` | 134 | 11571 |
| lifecycle/review task | `SKILL.md` + canonical runtime + lifecycle/state | 186 | 18067 |
| video/domain task | `SKILL.md` plus pending note; no Phase 2 video reference | 134 | 11571 |
| migration/archive task | `SKILL.md` + migration/archive | 149 | 13184 |
| all Phase 2 split files and manifest | 10 Phase 2 files (9 split docs + manifest; verification excluded) | 339 | 34761 |
| frozen Phase 1 candidate | original monolith | 1506 | 71581 |

The video/domain set deliberately does not load a new video reference: the current Phase 1 file had no detailed video-domain body promoted by this stage. Existing pre-task reference files outside the Phase 2 set were not modified, are not routed by this split, and are not counted in these minimum sets.

## Not migrated and UNKNOWN

- Not migrated: detailed video/TTS/compositing and subtitle/slideshow production; complete TASK template; long changelog/memory examples; nested-task automatic triggers; tar/archive/import/export writers; phase-directory rename cascades; tutorials and extended domain examples; profile-level approved execution continuity.
- Not migrated: pre-existing reference corpus under `references/` outside the Phase 2 manifest set. It was preserved rather than rewritten or deleted; its legacy content is not promoted by this split.
- UNKNOWN/PENDING remain for root defaults and compatibility aliases, task-`tmp` policy, wrong-root relocation semantics, named output/reference resolution, cycle checks, broader review-round/late-result policy, and unverified legacy wrapper CLI exposure.
- UNKNOWN: the full worktree's aggregate `git diff --name-only` cannot be target-only because unrelated Phase 1 changes predate this worker; no cleanup/reset was performed.
- This record is not a final release PASS.

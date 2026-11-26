# task-aware-project-work reconciliation record

## Scope

- Worktree: `/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/`
- Only edited skill: `skills/task-aware-project-work/SKILL.md`
- Reconciliation artifact: this file, in the same skill directory
- No project mutation, task creation/dispatch, remote operation, deployment, commit, push, code/schema/CLI/test/PS change was performed.

## Hash record

- Before: `4111f2c54fe2c425eed164618d0b9c7650ad475532d5d7f8bf736efd8a7416e1`
- After: `7a83686b7d966e3a9993344eeedecf3f09c993bccbd8c1be741cbacbbd6b2a0a`
- Hash command: `sha256sum skills/task-aware-project-work/SKILL.md`

## Authority evidence read

- `skills/task-framework/SKILL.md`, §§1–6: task contract, immutable step brief, append-only events, guarded service, reducer projections, authorized root/scope, receipts/evidence, readback, and Q/W/refusal boundaries.
- `skills/task-framework/references/canonical-runtime-contract.md`, §§Authority chain, Receipt and recovery boundary, Projection and quality boundary: contract/BRIEF/events and guarded receipt/readback are canonical; human-facing files are projections/navigation; conflicts fail closed.
- `skills/task-framework/references/lifecycle-and-state-machine.md`, §§Guarded lifecycle, Completion and review, TASK/TODO/listing, Execution Focus and Convergence: completion is not implicit, project-facing checklists are projections, scope is bounded, remediation is blocker-only, and handoff evidence is required.
- `skills/task-framework/references/command-and-legacy-reference.md`, §§Exposed and guarded commands, Refusal and registry-only surfaces, Legacy distinction: read-only queries do not grant writes; legacy status/index writers and direct projection edits are not authority.
- `skills/task-framework/references/task-directory-layout.md` and `pitfalls.md` were read through bounded reference search for path-boundary, projection, ambiguous-root, cache, and fail-closed semantics.

## Reconciliation changes

- Kept project awareness as a routing/context responsibility and explicitly denied task lifecycle, acceptance, release, mutation authorization, and projection repair ownership.
- Added an authority table separating task association/project mapping/cache/hash clues, contract and BRIEF scope, event/reducer/receipt evidence, and project-facing projections.
- Required Problem Kernel, canonical contract/BRIEF/event-replay/evidence loading, authorized roots/targets, scope/non-goals, and explicit project/repository/worktree/module verification before project work.
- Made context loading informational only; project name, branch, current directory, registry, cache, and hash association cannot authorize mutation or establish completion.
- Classified project-facing TASK/README/INDEX/TASKS/metadata/CHANGELOG/links as navigation/context/projection and prohibited direct status, checkbox, index, registry, and association repair.
- Added bounded discovery and fail-closed or bounded-handoff dispositions for wrong project, missing task/context, ambiguous root, stale association, dirty worktree, scope mismatch, path escape, and unbounded scanning.
- Added the requested concise Execution Focus: Problem Kernel, bounded discovery, no architecture/scope expansion, blocker-only remediation, and handoff/closeout.
- Removed the prior instruction to create a missing hierarchical context pair; missing context now fails closed or hands off instead of expanding lifecycle authority.
- Kept the skill methodological and did not add runtime, schema, CLI, or test implementation claims.

## Verification record

- Read back the complete edited `SKILL.md` after writing.
- `git diff --check -- skills/task-aware-project-work/SKILL.md`: passed with no output.
- Heading, fence, link, required-term, and old-dangerous-semantics scan: passed; headings are structured, no fenced code blocks are unbalanced, all three task-framework relative links resolve, required boundary terms are present, and the former implicit context-creation/lifecycle-writer instructions are absent.
- Pre-existing unrelated worktree changes were preserved; no cleanup or reset was performed.

## Unprocessed follow-up

- `FOLLOW_UP`: remaining suite skills are intentionally not reconciled by this worker; the parent suite workflow must process them one at a time.
- `OUT_OF_SCOPE`: task-framework runtime/schema/CLI/tests, project-tasks implementation changes, other skills, PS synchronization, remote systems, deployment, release review, commit, and push.
- `NOT_RUN`: task creation, dispatch, execution, review, acceptance, completion, release, commit, and push.
- This record does not assert suite-wide completion or a release-review PASS.

## Final-review blocker 1 remediation record

- Scope: only `skills/task-aware-project-work/SKILL.md` and `skills/task-framework/SKILL.md`; this reconciliation record was updated solely to preserve provenance for the current hash.
- Blocker: restore the exact canonical-context and filesystem-boundary compatibility wording required by the two failing tests without restoring legacy writers, projection shortcuts, reset/rm-rf behavior, or implicit mutation.
- Before SHA-256: `skills/task-aware-project-work/SKILL.md` = `7a83686b7d966e3a9993344eeedecf3f09c993bccbd8c1be741cbacbbd6b2a0a`; `skills/task-framework/SKILL.md` = `94f2e387c3f435963c7c024d468fd8fb25cb913c255678b705b078fbfd694e4a`.
- After SHA-256: `skills/task-aware-project-work/SKILL.md` = `94b5810deb4bf5ebfc932e9d060482f7391f6e6a7895dabeb28c70cd29fc424e`; `skills/task-framework/SKILL.md` = `4d9e39e45967f84c6a5ffdb6025a1ca5022ec8314ecd46e9d27a4f9887afbaef`.
- Changes: documented `task_api.py describe` as compatibility-only for the guarded canonical read query; restored the exact legacy-context wording in historical/archaeological context; named the default filesystem boundary and an explicit `Authorized External Targets` section with exact-target guards.
- Verification command: `python -m unittest tests.test_skill_ownership tests.test_task_scope_boundary -v`
- Verification output: `Ran 9 tests in 0.142s`; `OK`.
- Markdown/diff checks: `git diff --check -- skills/task-aware-project-work/SKILL.md skills/task-framework/SKILL.md` passed with no output; targeted phrase and prohibition scan confirmed required terms plus canonical guarded ownership/direct-edit prohibitions.
- Not run: full suite, real task creation/dispatch, remote operation, commit, push, deploy, or final review.


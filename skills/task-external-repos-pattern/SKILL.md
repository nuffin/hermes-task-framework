---
author: Hermes Agent
category: software-development
description: Use when a task needs an explicitly authorized external Git repository under repos/ for bounded cloning, isolation, source preservation, analysis, or extension.
license: MIT
metadata:
  hermes:
    reusability: generic
    scenes:
    - research
    - coding
    tags:
    - git
    - repos
    - clone
    - analysis
    - audit
    - task
    - external-target
    relations:
    - type: depends_on
      target: task-framework
      properties:
        reason: canonical task contract, guarded lifecycle, target authorization, and projection ownership
        strength: strong
name: task-external-repos-pattern
platforms:
- linux
- macos
tags:
- task
- repos
- git
- clone
- analysis
- external
version: 1.1.0
---

# External Repositories in Tasks (`repos/` Pattern)

## Scope and use

Use this skill when an authorized task needs one or more external Git
repositories as bounded input for research, audit, architecture analysis, code
extraction, or separately authorized extension work. This skill owns the
`repos/` layout and the external-repository handling boundary. It does not own
task identity, lifecycle state, completion, acceptance, projections, or a
cleanup writer.

Load [task-framework](../task-framework/SKILL.md) first. Its canonical contract,
event log, guarded service, reducer, target policy, receipts, recovery markers,
and readback rules outrank this skill. Load the [canonical runtime
contract](../task-framework/references/canonical-runtime-contract.md) for
ownership and evidence questions, the [lifecycle and state
machine](../task-framework/references/lifecycle-and-state-machine.md) for
completion and Execution Focus, and the [command and legacy
reference](../task-framework/references/command-and-legacy-reference.md) for
command or refusal questions.

## Authorized external-target boundary

A repository is an external target, not an implied part of the task root.
Before any Git or filesystem operation, resolve the exact task identity, task
root, repository path, source URL/ref where applicable, and allowed operation
set from the user request and the task contract. A repository name, owner,
URL, topic match, related project, or existing checkout never grants write
permission.

The default handling mode is read-only after the approved clone or checkout:
inspect source, history, configuration, and dependency structure without
editing the external checkout. Branching, applying patches, committing,
merging, deleting, recloning, or changing remotes requires an explicit
authorized write-set for that exact external target. If target, identity,
scope, CAS, or allowed operation is ambiguous, collect read-only evidence or
return `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED`; do not infer permission.

## Directory layout

Keep external repositories in a top-level `repos/` directory inside the
resolved task. Use a stable task-local repository identifier; the identifier is
only a path label and is not authorization.

```text
tasks/<task-id>/
├── input/                    declared task source materials
├── repos/                    external Git checkouts used by this task
│   ├── <external-repo-id-1>/
│   └── <external-repo-id-2>/
├── output/                   derived analysis artifacts, when authorized
├── runtime/                  canonical task runtime, when present
├── receipts/ and evidence/   operation evidence, when present
├── TASK.md                   human-facing projection, not task authority
└── task-contract.yaml        canonical task contract, when present
```

Create `repos/<external-repo-id>/` only through the approved Git clone or
checkout operation and only for the authorized target. Keep the checkout
isolated from `input/` and `output/`: `input/` is for declared source
materials, `repos/` is the preserved external source tree, and `output/` is
for derived work products. A shallow history, selected ref, submodules, or
other clone choice is in scope only when the task brief or user authorization
supports it; record the choice as evidence when the contract provides a place
for that evidence.

## Source preservation and analysis boundary

Treat the contents of `repos/` as source material. Preserve the checkout and
its provenance for the bounded analysis: retain the source tree and available
Git metadata, and do not silently replace it, rewrite it, or turn it into an
untracked migration workspace. If a clone mode intentionally omits history or
metadata, report that limitation rather than implying full source provenance.

Write reports, extracted snippets, generated indexes, or other analysis results
only to an authorized `output/` or evidence location. Outputs are derived
artifacts, not canonical task facts. Bind an artifact to its source, digest,
scope, and readback evidence when the task contract requires acceptance;
otherwise mark the missing binding `PENDING` or `UNKNOWN`.

Extension work follows the same boundary: read-only inspection is the default;
any modification of the external checkout must name the exact write-set and
remain isolated from task lifecycle state. Do not use the external checkout to
edit `TASK.md`, metadata, the event log, receipts, or an index projection.

## Git operations are not task lifecycle

Git activity inside `repos/` is evidence about the external repository, not a
task-framework lifecycle transition.

| External-repository activity | What it does not establish |
|---|---|
| clone, checkout, or fetch within the authorized target | task creation, dispatch, or progress state |
| branch, patch, or local extension | task acceptance or completion |
| commit or merge in the external checkout | final review, artifact acceptance, or task completion |
| source analysis or a generated report | a canonical event, receipt, or projection update |

Use the canonical guarded lifecycle operation and its receipt/readback for task
status, completion eligibility, acceptance, continuation, review, or
supersession. `TASK.md`, `TASKS.md`, `INDEX`, metadata, directory names, and
Git commits are projections, navigation, or supporting evidence unless a
cited runtime contract says otherwise. Never claim task completion merely
because a clone, branch, commit, merge, report, or checklist exists.

## Cleanup, reset, migration, and writer boundary

`repos/` is preserved by default as the external source for the bounded task,
but that preservation rule is not permission to delete or mutate anything.
There is no implicit external-repository cleanup, reset, migration, index
writer, or human-facing task writer in this skill. Output is not silently
removed or regenerated as a side effect of analyzing a repository.

A cleanup, reclone, source replacement, or migration request may proceed only
when all of the following are evidenced for the exact target:

1. explicit authorization and an exact typed write-set;
2. resolved root, identity, source/contract digest, expected state, CAS, and
   path-scope checks;
3. a guarded service operation with a mutation journal and recovery marker
   when required;
4. a receipt/evidence record, guarded projection step if applicable, and
   byte/digest/replay readback.

If the current schema, registry, CLI, and tests do not establish that complete
path, the operation is `NOT_IMPLEMENTED` (or `PENDING`/`UNKNOWN` when evidence
is incomplete). Preserve available evidence and mark `needs_recovery` when a
supported operation partially writes; do not silently retry, roll back facts,
edit a projection, or substitute a raw filesystem cleanup or migration.

## External task-manager boundary

When several repositories belong to one bounded analysis, keep one
task-framework task and one `repos/` scope for that objective. An external
tracker may be linked as supporting evidence only when separately authorized;
it does not become task authority, and one card per repository is not implied.
Creating a card, issue, branch, or commit never substitutes for the canonical
task contract or acceptance record.

## Execution Focus and Convergence

Keep one bounded external-repository objective, one authorized target scope,
one explicit non-goal list, and one evidence-backed acceptance boundary.
Classify each finding as `IN_SCOPE_BLOCKER`, `IN_SCOPE_SHOULD_FIX`,
`FOLLOW_UP`, `OUT_OF_SCOPE`, `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED`.

If clone, analysis, or cleanup fails, handle only the current authorized scope:
preserve the failure evidence, report the exact next guarded action or
refusal, and do not automatically add repositories, widen the write-set,
change the lifecycle objective, or retry without a bounded budget. A
follow-up for another repository, another phase, migration, or unsupported
cleanup is not evidence that this task succeeded. Close with a handoff naming
`scope`, `completed`, `remaining blockers`, `evidence`, and `next guarded
command or owner`.

## Pitfalls

- Do not place external checkouts in `output/`; doing so confuses source with
  derived artifacts and makes unsafe cleanup more likely.
- Do not place them in `input/`; keep declared source materials distinct from
  a Git checkout with its own provenance.
- Do not infer write authorization from a repository name, owner, remote URL,
  branch name, or related project.
- Do not treat a Git operation, generated report, directory, checklist, or
  external tracker as task status, acceptance, or completion.
- Do not edit canonical state or projections from inside `repos/`, and do not
  invent a cleanup, migration, index, or task-state writer when the guarded
  contract does not expose one.

This skill preserves the external-repository pattern while deferring task
state, lifecycle, cleanup authority, and acceptance to the canonical
`task-framework` contract.

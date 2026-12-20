# Task directory layout

Load this reference for root resolution, task path boundaries, projections, or task-directory questions. It is a bounded path/layout description with explicit pending policy; configuration and registry implementation remain authoritative. Ordinary command or review questions do not need it.

## Scope and conceptual layout

Use `HERMES_TASKS_ROOT` or the actual configuration/registry authority when present. The compatibility alias and historical `~/.hermes/tasks` rule are `PENDING` until root policy is verified in implementation; do not infer a default from this document.

The conceptual task boundary is `input/` for accepted source material, `output/` for produced artifacts, and runtime/evidence locations for execution state. Canonical state authority remains `task-contract.yaml`, the concrete-step `runtime/steps/STEP-ID/BRIEF.yaml`, and `runtime/state/events.jsonl`; `runtime/state.yaml`, `TASK.md`, metadata, and `INDEX` are derived projections.

Exact path policy, task-local `tmp` behavior, and authorized external targets remain `PENDING` where the bounded evidence matrix leaves them unresolved. Keep external targets separate from canonical state authority and reject path escapes, ambiguous roots, and unauthorized targets.

## Repository bootstrap and external checkout boundaries

Top-level bootstrap detects whether the canonical task root is already inside Git. Existing ownership is used without `git init`; the owning repository `.gitignore` is read back with exactly one of each required rule: `**/worktrees/`, `**/repos/`, and `**/repositories/`. When no owner is detected, the caller must supply an explicit repository-bootstrap policy: `existing-only` refuses a missing repository, while `create-authorized` is the only policy that permits creating one. Missing or invalid policy fails closed with a structured disposition and no task artifact mutation.

The directory components `worktrees/`, `repos/`, and `repositories/` are external checkout boundaries. Canonical manifest, INDEX, projection, artifact, integrity, symlink, and readback traversals stop at these components, so checkout files, symlinks, manifests, and nested Git metadata do not become task artifacts or block task status/describe. This scope exclusion is separate from Git ignore. A write target that escapes elsewhere is still rejected. Symlink checks run per operation: a write target must resolve inside the task root, reads list only the links they touch, and the whole-tree check is the explicit `symlink-check` command — a read-only audit that exits with `PATH_ESCAPE` (exit code 2 on this machine) when a link is rejected and keeps the stricter historical classification of the old whole-tree check: an absolute link is rejected even when its target lies inside the task, while `describe`, `child-create`, repair, readback, and the write decision let that same link through.

Tool environments below `runtime/` are out of scope the same way. A directory below any `runtime/` component that is named `node_modules` or contains a `pyvenv.cfg` marker file, together with everything below it, is not traversed, digested, symlink-checked, indexed, or counted as a task deliverable; its interpreter links are tooling, not a path escape. The environment directory must be a real directory: a symlink pointing at an environment directory is not an environment and stays in scope like any other link (refused only as a write target; reads list it when they touch it). The exemption is recognized only below the first `runtime/` component of the relative path and never when `state`, `steps`, `evidence`, or `receipts` appears anywhere after it, so the framework-owned `runtime/state`, `runtime/steps`, `runtime/evidence`, and `runtime/receipts` directories (including below a nested `runtime/` component) never host it. The same environment shape under `input/`, `output/`, or beside the contract stays in scope and its links are refused only as write targets. Old INDEX entries below an environment are treated as out of scope rather than drift.

## Three-layer model

The task is the user-visible objective and acceptance boundary. An operation is one guarded transition or read-only query with identity, input, result, and evidence. The container/tooling layer contains task directory, runtime, provider, model, resolver, scripts, and artifacts. This separation is methodology and does not itself create a registry/schema/CLI capability.

## Projection boundary

A task listing, live scan, `TASKS.md`, `INDEX`, README, or inbox view can discover and navigate candidates, but it is not a fact source. Reconcile it against contract plus events before using it for a decision. Do not repair drift by editing a projection or running an unverified index writer.

Return to [SKILL.md](../SKILL.md), or load [canonical-runtime-contract.md](canonical-runtime-contract.md) for source/projection authority.

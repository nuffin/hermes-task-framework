---
author: Hermes Agent
category: software-development
description: Use when a task closure must remain portable across machines, environments, or worktrees without weakening canonical lifecycle guards.
license: MIT
metadata:
  hermes:
    scenes: [hermes, devops]
    tags: [task-framework, portability, relocation, continuity, recovery]
    relations:
    - type: depends_on
      target: task-artifact-integrity
      properties: {reason: portability must preserve and verify task closure, strength: strong}
name: task-lifecycle-portability
platforms: [linux, macos]
version: 2.1.0
---

# Task Lifecycle Portability

Own the portability boundary for one task: moving a verified task closure between
machines, environments, or worktrees while preserving canonical facts, evidence,
artifact bindings, and identity continuity. Portability is transport and guarded
re-entry, not task completion. Task creation, ordinary status changes, acceptance,
rename, retirement, and deletion belong to their lifecycle owners; damaged-file
reconstruction belongs to `task-lifecycle-edge-cases`.

This skill defines safety and evidence boundaries. It does not add a runtime,
schema, CLI, transport implementation, or test guarantee. A claim below marked
`PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED` must not be presented as an available
operation.

## Canonical and portable closure

The portable closure is the exact, auditable task material needed to re-establish
a task at an authorized destination. Preserve bytes, relative paths, file types,
SHA-256 digests, and ordering; do not turn a copy into a new source of truth.

Portable canonical sources are:

- `task-contract.yaml` for task intent and acceptance;
- `runtime/steps/STEP-ID/BRIEF.yaml` for the immutable concrete-step brief;
- `runtime/state/events.jsonl` for the append-only accepted fact log, in its
  original order.

Portable projections and navigation views (`runtime/state.yaml`, `TASK.md`,
metadata, `INDEX`, `TASKS.md`, README-like views, changelogs, and inbox views)
may travel as context, but never override contract bytes or event replay. A
projection mismatch is stale/invalid evidence, not a reason to edit the
projection or canonical fact.

Portable evidence includes accepted receipts and evidence records, exact artifact
references, artifact digests/readback bindings, recovery markers, and the
context/input/output/scripts closure when those files are in the authorized task
scope. A receipt or artifact reference proves only the operation and bytes it
binds; it does not independently make a task accepted, complete, or releasable.
Missing, stale, unbound, or unread-back evidence blocks re-entry.

### Identity and continuity boundary

Carry forward the task identity/hash and every identity field that is present and
required by the governing contract: epoch, attempt, `continues_from`, provider,
model, resolver, author/reviewer role, process, session, and dispatch identity.
Preserve prior values as historical evidence; never synthesize defaults or silently
rebind a receipt to a different identity. A new continuation or execution has a
new guarded operation identity and must reference the prior epoch/attempt through
its supported contract rather than mutating history.

Machine-specific execution details are not portable runtime authority: absolute
machine paths, worktree locations, ports, environment overlays, process IDs or
live session handles, and all secrets, credentials, tokens, private keys, and
credential-bearing files are excluded. An old machine/session identity may remain
in a receipt as historical evidence, but it is not an instruction to resume that
machine process. Never copy, export, rewrite, or request secrets for portability.

## Guarded relocation and re-entry

Before any proposed move or re-entry, resolve the exact source and destination
under the configured task root and explicitly authorized target. Enforce:

1. real-path containment, no task escape, no ambiguous root, and no unauthorized
   external target;
2. destination non-existence/overwrite policy and rejection of absolute, missing,
   escaping, or forbidden symlink targets;
3. complete inventory and content/type/size/digest comparison, with archive path
   traversal checks where an archive is involved;
4. canonical contract and event-log digest/order checks, receipt/evidence binding,
   artifact existence/readback checks, and identity/epoch/attempt coherence;
5. CAS/fingerprint preconditions before writing, followed by byte-level readback
   and replay/projection coherence checks;
6. an authorized, bounded handoff or operation record for any path mapping.

A path relocation or path rewrite may describe how a destination is reached, but it
must not directly edit canonical event facts, contract bytes, receipts, or derived
projections to make paths appear valid. The current bounded authority does not
establish a general canonical path-rewrite or relocation writer: treat that
operation as `PENDING`/`UNKNOWN` unless an exact runtime/schema/CLI/test contract
is cited. Do not use a projection edit, reindex, reset, merge, or delete as a
relocation shortcut.

A portable closure is not usable merely because files exist at the destination.
The local destination must independently resolve the authorized root, revalidate
digests and identity, and read back the canonical sources before any guarded
lifecycle operation is attempted.

## Transport and synchronization boundary

Git sync, remote-ref or branch alignment, rsync, copy, archive creation, and
network transport can provide evidence about bytes transferred or a remote
snapshot read back. They do not prove local dispatch, execution, acceptance,
task completion, final review, promotion, or release. Remote state is never the
local canonical state; import/re-entry must validate the local contract and event
log rather than trusting a remote head, branch, archive name, or transport exit
code.

Use `task-cross-machine-sync` only for its explicitly configured shared task-root
synchronization boundary. That skill's sync result remains transport evidence and
must not bypass canonical root, identity, CAS, event, receipt, projection, and
readback guards. Do not silently merge divergent task facts or treat a successful
push/pull as lifecycle success.

## Fail-closed handling

The following are non-success conditions: divergence, partial transfer, stale or
unbound receipt, identity/epoch/attempt mismatch, missing artifact, dirty WIP,
conflict, digest/order mismatch, path escape, unauthorized target, or incomplete
readback. Preserve available evidence, quarantine the destination or mark the
bounded recovery state, and issue a bounded handoff naming the blocker and next
authorized check. Do not silently merge, reset, delete, reindex, overwrite,
reconcile facts, or retry without a finite, explicitly authorized budget.

A partial write is not completion. Keep the event/receipt evidence that exists,
mark `needs_recovery` or the exact supported equivalent, and block later mutation
until separately authorized recovery. Recovery must not roll back or rewrite
accepted canonical events.

## Distinct guarded operations

These operations are separate and must not be inferred from one another:

- **Promotion**: publishing or making a validated state the accepted state of a
  destination. No implementation-backed promotion contract is established here;
  status is `PENDING`/`UNKNOWN`.
- **Import**: admitting a transported closure into a local authorized root after
  path, identity, digest, CAS, evidence, and readback checks. The bounded
  authority does not establish an archive import writer; status is
  `PENDING`/`UNKNOWN`.
- **Continuation**: a lifecycle operation, not a transport side effect. The
  evidenced `continue` operation creates a guarded `CREATED` event/receipt with
  a continuation binding and advances epoch when its contract passes. It must not
  be simulated by copying files or editing projections.
- **Recovery**: a separately authorized response to a failed or incomplete
  operation. It is not a successful import, continuation, promotion, or task
  completion. The exact recovery writer remains `PENDING`/`UNKNOWN` unless its
  implementation-backed contract is cited.

The legacy `scripts/manage_task.py export/import/rebuild` surface and a generic
archive/rebuild workflow are not promoted by this skill; the command/reference
contract explicitly leaves that material pending or historical. Do not invoke or
claim those commands as current canonical capability.

## Execution Focus

- **Problem Kernel:** preserve one task's canonical sources, evidence, artifact
  bindings, and identity continuity across a bounded relocation or handoff.
- **Bounded portability scope:** one authorized task closure, one source/dest
  boundary, exact bytes/digests/order, and one finite verification path.
- **No environment/architecture expansion:** do not add runtime, schema, CLI,
  transport, secret handling, orchestration, or release behavior.
- **Blocker-only remediation:** remediate only in-scope path, identity, digest,
  evidence, ordering, containment, CAS, or readback blockers; leave adjacent
  improvements as follow-up.
- **Handoff/closeout:** record scope, transport evidence, canonical readback,
  unresolved blockers, and the next authorized command/check. Close portability
  only when the destination is verified; never label the task complete or release
  ready from transport evidence alone.

## Authority and evidence

For source/projection ownership, receipt binding, CAS, identity, and readback,
load [`canonical-runtime-contract.md`](../task-framework/references/canonical-runtime-contract.md).
For lifecycle events, continuation, completion, and bounded execution focus, load
[`lifecycle-and-state-machine.md`](../task-framework/references/lifecycle-and-state-machine.md).
For root containment, layout, and external-target boundaries, load
[`task-directory-layout.md`](../task-framework/references/task-directory-layout.md).
For exposed commands and legacy refusal/pending surfaces, load
[`command-and-legacy-reference.md`](../task-framework/references/command-and-legacy-reference.md).
For post-transport closure checks, use `task-artifact-integrity`; for an explicitly
configured shared root, consult `task-cross-machine-sync` without treating sync
as lifecycle evidence.

When these references do not establish an implementation-backed portability
operation, report `PENDING`, `UNKNOWN`, or `NOT_IMPLEMENTED` rather than filling
the gap with a plausible command or success claim.

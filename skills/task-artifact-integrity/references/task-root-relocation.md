# Task-root relocation diagnostic and guarded-plan reference

## Purpose and authority

This reference is diagnostic-only. It defines the evidence needed to assess a
possible task-root relocation or recovery boundary; it does not execute that
operation and does not grant mutation authority. The task-framework canonical
runtime contract, lifecycle/state-machine reference, schema, registry, CLI, and
tests remain authoritative.

A diagnostic result is a report about root/path, identity, scope, CAS, source,
event, projection, reference, or digest evidence. `PASS` means only that the
checked integrity conditions passed. It is never task completion, acceptance,
release approval, or permission to create a completion event.

## Diagnostic checks

Inspect the exact proposed source and destination roots and record conflicts
without changing either root. Check only the following evidence boundary:

| Area | Diagnostic evidence | Conflict or incomplete disposition |
|---|---|---|
| Root and path | Authorized root identity, path containment, path components, type, symlink/no-follow behavior, and absence of an ambiguous or escaping path | `IN_SCOPE_BLOCKER`, `UNKNOWN`, or structured refusal |
| Identity | Task/step/epoch/attempt, operation, provider/model/resolver, process/session/dispatch, and required author/reviewer identity | `IN_SCOPE_BLOCKER` or `UNKNOWN` |
| Scope | Declared allowed paths, source/destination scope, contract non-goals, and external-target boundary | `IN_SCOPE_BLOCKER`, `OUT_OF_SCOPE`, or `UNKNOWN` |
| CAS | Expected current version/digest, target existence state, and the canonical compare-and-swap precondition | `IN_SCOPE_BLOCKER`, `PENDING`, or `NOT_IMPLEMENTED` |
| Source | Source artifact type, size, bytes, provenance, declared digest, and independent readback digest | `IN_SCOPE_BLOCKER` or `UNKNOWN` |
| Event | Append-only canonical event, lifecycle state, receipt/evidence binding, epoch, and replay result | `IN_SCOPE_BLOCKER`, `PENDING`, or `UNKNOWN` |
| Projection | Reducer-derived projection bytes/digests and drift from contract/event replay; projections are never canonical truth | `IN_SCOPE_BLOCKER`, `FOLLOW_UP`, or `UNKNOWN` |
| Reference | Related task, named output, dependency, old-root, absolute, external, and path-traversal references | `IN_SCOPE_BLOCKER`, `FOLLOW_UP`, or `UNKNOWN` |
| Digest | SHA-256 declarations, readback digests, manifest evidence, and any source/destination or receipt mismatch | `IN_SCOPE_BLOCKER` or `UNKNOWN` |

The report must state the inspected roots, identity, scope, evidence sources,
observed conflicts, missing facts, and one lifecycle disposition for every
finding. A missing contract, event, receipt, source digest, readback, or
canonical service capability is non-success evidence; use `PENDING`,
`UNKNOWN`, `NOT_IMPLEMENTED`, or a structured refusal rather than a default.

## Diagnostic report shape

Use a report with these fields; values are observations, not implied operations:

```markdown
## Diagnostic report: <operation-id>

- Source root: `<exact path and identity>`
- Destination root: `<exact path and identity, if proposed>`
- Task/step/epoch/attempt: `<bound values or UNKNOWN>`
- Scope: `<authorized paths and scope result>`
- CAS: `<expected/current values and result>`
- Source/event/projection evidence: `<digests, bindings, replay result>`
- Reference evidence: `<resolved, stale, external, or UNKNOWN>`
- Findings: `<one of the five lifecycle dispositions per finding>`
- Disposition: `<PASS, PENDING, UNKNOWN, NOT_IMPLEMENTED, or structured refusal>`
- Completion boundary: `not completion, acceptance, or release evidence`
```

## Guarded-plan boundary

Any actual mutation is outside this reference's authority. It may be performed
only by the corresponding canonical guarded service when all of the following
are evidenced in the applicable contract and operation receipt:

- explicit authorization for the exact source, destination, scope, and action;
- canonical CAS validation and conflict handling;
- a mutation journal and recovery marker where the contract requires them;
- canonical event, receipt, and evidence persistence;
- guarded projection derivation; and
- byte, digest, replay, and readback verification.

If that exact guarded service contract is not exposed or its evidence is
incomplete, the result is `NOT_IMPLEMENTED`, `PENDING`, `UNKNOWN`, or a
structured refusal. This diagnostic reference must not directly repair facts,
rewrite references, regenerate indexes, delete source artifacts, or perform any
move, copy, remove, rename, or overwrite operation. It must not substitute raw
filesystem commands, direct projection writers, reset, or recursive cleanup
for a missing guarded service.

## Acceptance boundary

Relocation or integrity diagnostics can support a handoff or a guarded service
precondition. They cannot establish task completion, acceptance, readiness,
release, or successful lifecycle transition. Those claims require the canonical
contract, typed event, bound receipt/evidence, and required readback through the
task-framework lifecycle authority.

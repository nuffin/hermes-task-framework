# Canonical runtime contract

Load this reference for lifecycle mutations, evidence/readback questions, projection conflicts, or any question about which bytes own task state. It is normative documentation of the implementation-backed subset; runtime, schema, registry, CLI, and tests remain the authority. Do not load it for an ordinary task that only needs the entry-point routing.

## Authority chain

`task-contract.yaml` is the declarative canonical source for task intent and acceptance. `runtime/steps/STEP-ID/BRIEF.yaml` is the immutable brief for the concrete step identified by `STEP-ID`. `runtime/state/events.jsonl` is the append-only fact log of accepted transitions. The guarded service owns accepted event appends and the reducer owns replay into projections.

`runtime/state.yaml`, `TASK.md`, metadata, `INDEX`, `TASKS.md`, README-like views, changelogs, and inbox views are derived projections or navigation surfaces unless a cited runtime contract explicitly says otherwise. A projection that disagrees with contract or event replay is stale or invalid and cannot justify a write.

## Receipt and recovery boundary

A guarded write binds task/source digests, complete identity, scope, artifact/evidence bindings, and readback evidence in its receipt/result. The mutation sequence is authorized root and scope, complete identity, snapshot/preflight/CAS, typed event/reducer, receipt/evidence, guarded projection, and readback. The service fails closed on parse, digest, root, identity, evidence, replay, path, scope, or readback conflicts.

A partial write is not success. Preserve the event/receipt evidence that exists, mark `needs_recovery` or the exact schema equivalent, and do not silently retry, delete, roll back facts, or claim coherent projection. Recovery is separately authorized.

## Identity and unresolved contract claims

Provider/model provenance and author/reviewer identity are required where the schema/CLI contract requires them. Process/session identity is preserved when available; a local invocation receives an explicit local provenance ID. Dispatch/invocation IDs are optional opaque metadata and never authorize, lock, deny continuation, or reject a valid CAS/readback operation. Named outputs, reference resolution, cycle checks, and broader identity policy remain `PENDING`/`UNKNOWN` where the bounded evidence did not establish them; this reference does not promote them.

## Projection and quality boundary

Quality checks verify contract bytes/digest, event ordering, identity completeness, output/artifact binding, receipt/evidence integrity, projection replay, readback, and unresolved recovery markers. They must not repair by editing `TASK.md`, deleting output, regenerating an index through an unverified script, or accepting missing reviewer/artifact identity.

Return to [SKILL.md](../SKILL.md), or load [lifecycle-and-state-machine.md](lifecycle-and-state-machine.md) for state and review semantics.

# Trusted `child-create` integration contract

## Boundary

Standalone `phase3` CLI invocations do not have an authorization authority. They
must remain fail-closed with `AUTHORIZATION_UNAVAILABLE` for a depth greater
than one. Do not add an environment variable, CLI flag, JSON field, or
`authorized_input_id` shortcut to change that behavior.

An in-process orchestration caller that already owns a durable, authenticated
confirmation/authorization source may use
`phase3.TrustedChildCreateIntegration`. The caller supplies an
`authorization_verifier` callable and a stable `authorization_source` label.
The callable is the trusted boundary: it must look up and verify the exact
current marker in its own authorization source before returning a decision.

## Invocation

```python
from phase3 import TrustedChildCreateIntegration, VerifiedAuthorization


def verify_from_orchestrator(marker):
    # The caller must verify its own current record. Do not merely echo a
    # marker from the child-create request.
    record = orchestrator_authorization_store.verify_current(marker)
    if record is None:
        return None
    return VerifiedAuthorization(
        source="eir-task-orchestrator",
        authorized_input_id=record.authorization_id,
        marker=record.marker,
    )

integration = TrustedChildCreateIntegration(
    child_root,
    authorized_root=tasks_root,
    authorization_source="eir-task-orchestrator",
    authorization_verifier=verify_from_orchestrator,
)
result = integration.child_create(request, actor=actor)
```

`request["depth_confirmation"]` is still untrusted input. The adapter passes
its exact marker to the verifier and only exposes `True` to Phase 2 when the
verifier returns a `VerifiedAuthorization` whose source, authorization ID,
and complete marker all match. Phase 2 then binds
`parent_task_id`, parent epoch, parent revision, and computed confirmed depth
under the parent writer lease before any write. Event, child-create receipt,
child bootstrap receipt, and cross-tree readback are returned only through the
existing guarded service result.

The trusted caller must return `None` (or a decision that does not match) when
the marker is absent, stale, issued for another source, or bound to another
parent/epoch/revision/depth. Exceptions are converted by the guarded service
to `AUTHORIZATION_REQUIRED`; no child bytes are written.

## EIR/task orchestration handoff

The task-framework production adapter is implemented and can be called by an
EIR/task orchestrator **only after** that caller provides the trusted verifier
contract above. This repository does not issue or validate EIR authorization
records and therefore does not claim that an EIR caller is wired or unblocked.
Until that binding exists, use the standalone CLI only for depth-1 creation or
expect the documented fail-closed error for deeper creation.

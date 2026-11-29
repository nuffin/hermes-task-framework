"""Trusted in-process integration boundary for canonical child creation.

The standalone CLI has no authorization authority and intentionally remains
fail-closed for depth greater than one.  An embedding orchestration service may
use :class:`TrustedChildCreateIntegration` after it has checked its own durable
confirmation/authorization record.  The verifier must return a
:class:`VerifiedAuthorization` that echoes the exact marker it checked and the
source/authorization ID bound to that check; a request marker alone is never
accepted as proof.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .service import GuardedMutationService


@dataclass(frozen=True)
class VerifiedAuthorization:
    """Decision returned by a trusted orchestration authorization boundary.

    ``marker`` must be the exact marker read from the caller's authorization
    record, not a marker copied from an untrusted child-create request.  The
    adapter compares it recursively with type-sensitive JSON-shaped mapping
    semantics (including the bound ``authorized_input_id``) before it exposes
    a boolean verifier to Phase 3.
    """

    source: str
    authorized_input_id: str
    marker: Mapping[str, Any]


AuthorizationVerifier = Callable[[Mapping[str, Any]], VerifiedAuthorization | None]


def _typed_equal(left: Any, right: Any) -> bool:
    """Compare JSON-shaped marker values without Python coercion."""
    if isinstance(left, Mapping) or isinstance(right, Mapping):
        if not isinstance(left, Mapping) or not isinstance(right, Mapping):
            return False
        if len(left) != len(right):
            return False
        unmatched = list(right.items())
        for left_key, left_value in left.items():
            for index, (right_key, right_value) in enumerate(unmatched):
                if _typed_equal(left_key, right_key):
                    if not _typed_equal(left_value, right_value):
                        return False
                    unmatched.pop(index)
                    break
            else:
                return False
        return not unmatched
    if isinstance(left, list) or isinstance(right, list):
        return (
            isinstance(left, list)
            and isinstance(right, list)
            and len(left) == len(right)
            and all(_typed_equal(item_left, item_right) for item_left, item_right in zip(left, right))
        )
    if type(left) is not type(right):
        return False
    if type(left) not in (type(None), bool, int, float, str):
        return False
    return left == right


class TrustedChildCreateIntegration:
    """Bind a trusted authorization verifier to one guarded service instance.

    The orchestration caller owns the authorization source.  Its verifier is
    called with the exact ``depth_confirmation`` marker supplied to
    ``child_create`` and must return a ``VerifiedAuthorization`` whose source,
    authorization ID, and complete marker all match.  The resulting bound
    callable is passed to ``GuardedMutationService`` and then to Phase 2.

    This class is deliberately in-process: it does not turn JSON, an
    environment variable, a CLI flag, or ``authorized_input_id`` into an
    authorization source.  Callers without a trusted verifier must not create
    this adapter and must use the standalone fail-closed API instead.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        authorization_source: str,
        authorization_verifier: AuthorizationVerifier | None,
        authorized_root: str | Path | None = None,
    ) -> None:
        if not isinstance(authorization_source, str) or not authorization_source.strip():
            raise ValueError("authorization_source is required")
        if not callable(authorization_verifier):
            raise ValueError("a trusted authorization_verifier is required")
        self.authorization_source = authorization_source
        self._authorization_verifier = authorization_verifier
        self.service = GuardedMutationService(
            root,
            authorized_root=authorized_root,
            authorization_verifier=self._verify,
        )

    def _verify(self, marker: Mapping[str, Any]) -> bool:
        """Expose only an exact, source-bound decision to Phase 2."""
        decision = self._authorization_verifier(dict(marker))
        if not isinstance(decision, VerifiedAuthorization):
            return False
        if decision.source != self.authorization_source:
            return False
        if decision.authorized_input_id != marker.get("authorized_input_id"):
            return False
        if not isinstance(decision.marker, Mapping):
            return False
        return _typed_equal(decision.marker, marker)

    def child_create(
        self,
        request: Mapping[str, Any],
        *,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Create a canonical child through the guarded production service."""
        return self.service.child_create(request, actor=actor)


__all__ = [
    "AuthorizationVerifier",
    "TrustedChildCreateIntegration",
    "VerifiedAuthorization",
]

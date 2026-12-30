"""Phase 2 leaf validator.

This layer wraps the strict Phase 1 schemas without changing them.  It adds
stable aliases, policy defaults, typed-target authorization, and error codes
for callers that need a small importable API.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any

try:  # Imported as ``phase2`` when skills/task-framework is on sys.path.
    from schema import (  # noqa: I001
        DuplicateKeyError as Phase1DuplicateKeyError,
        SchemaDefinition,
        SchemaError as Phase1SchemaError,
        UnknownFieldError as Phase1UnknownFieldError,
        get_schema,
        parse_json,
        parse_yaml,
        validate as phase1_validate,
    )
except ImportError:  # pragma: no cover - useful for package-style imports.
    from ..schema import (
        DuplicateKeyError as Phase1DuplicateKeyError,
    )
    from ..schema import (
        SchemaDefinition,
        get_schema,
        parse_json,
        parse_yaml,
    )
    from ..schema import (
        SchemaError as Phase1SchemaError,
    )
    from ..schema import (
        UnknownFieldError as Phase1UnknownFieldError,
    )
    from ..schema import (
        validate as phase1_validate,
    )


class ValidationErrorCode(str, Enum):
    """Stable machine-readable validation failures."""

    INVALID_INPUT = "INVALID_INPUT"
    UNKNOWN_SCHEMA = "UNKNOWN_SCHEMA"
    UNKNOWN_FIELD = "UNKNOWN_FIELD"
    DUPLICATE_KEY = "DUPLICATE_KEY"
    TYPE_ERROR = "TYPE_ERROR"
    ENUM_ERROR = "ENUM_ERROR"
    PATH_ERROR = "PATH_ERROR"
    STATE_ERROR = "STATE_ERROR"
    ROUND_ERROR = "ROUND_ERROR"
    POLICY_ERROR = "POLICY_ERROR"
    IDENTITY_ERROR = "IDENTITY_ERROR"
    TARGET_INVALID = "TARGET_INVALID"
    TARGET_UNAUTHORIZED = "TARGET_UNAUTHORIZED"
    CANONICALIZATION_ERROR = "CANONICALIZATION_ERROR"


class ResultErrorCode(str, Enum):
    """Stable result-level codes used by result/error contracts."""

    OK = "OK"
    INVALID = "INVALID"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


VALIDATION_ERROR_CODES = frozenset(code.value for code in ValidationErrorCode)
RESULT_ERROR_CODES = frozenset(code.value for code in ResultErrorCode)


class ValidationError(ValueError):
    """A Phase 2 validation failure with a stable ``code`` and optional path."""

    def __init__(
        self,
        message: str,
        code: str | ValidationErrorCode = ValidationErrorCode.INVALID_INPUT,
        *,
        path: str | None = None,
    ) -> None:
        self.code = code.value if isinstance(code, ValidationErrorCode) else str(code)
        self.path = path
        super().__init__(message)


@dataclass(frozen=True)
class ValidationResult:
    """Small result carrier for integrations that prefer no exception handling."""

    valid: bool
    value: Any = None
    code: str = "OK"
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.valid


_SCHEMA_ALIASES = {
    "task": "task-contract",
    "task-contract": "task-contract",
    "step": "step-brief",
    "step-brief": "step-brief",
    "runtime": "runtime-state",
    "runtime-state": "runtime-state",
    "event": "runtime-event",
    "runtime-event": "runtime-event",
    "child-create-request": "child-create-request",
    "child-create": "child-create-request",
    "child-adopt": "child-adopt-request",
    "child-adopt-request": "child-adopt-request",
    "child-move": "child-move-request",
    "child-move-request": "child-move-request",
    "child-promote": "child-promote-request",
    "child-promote-request": "child-promote-request",
    "task-relocate": "task-relocate-request",
    "task-relocate-request": "task-relocate-request",
    "child-rename": "child-rename-request",
    "child-rename-request": "child-rename-request",
    "receipt": "receipt",
    "evidence": "evidence",
    "error": "error-result",
    "error-result": "error-result",
    "result": "error-result",
    "typed-target": "typed-target",
    "target": "typed-target",
    "dispatch": "yolo-dispatch",
    "yolo-dispatch": "yolo-dispatch",
    "command": "command-contract",
    "command-contract": "command-contract",
    "handoff": "handoff-budget",
    "handoff-budget": "handoff-budget",
}

_POLICY_DEFAULTS = {
    "execution_profile": "fast",
    "review_rounds": 0,
    "final_review": True,
    "auto_complete": False,
}
_POLICY_FIELDS = frozenset(_POLICY_DEFAULTS)
_POLICY_OPTIONAL_FIELDS = frozenset({"budget", "handoff"})


def _fail(
    message: str,
    code: str | ValidationErrorCode,
    *,
    path: str | None = None,
) -> NoReturn:
    raise ValidationError(message, code, path=path)


def _schema_name(schema: str | SchemaDefinition) -> str:
    if isinstance(schema, SchemaDefinition):
        return schema.name
    if not isinstance(schema, str):
        _fail("schema must be a schema name or SchemaDefinition", ValidationErrorCode.INVALID_INPUT)
    name = schema.split("/", 1)[0]
    if name not in _SCHEMA_ALIASES:
        _fail(f"unknown schema: {schema}", ValidationErrorCode.UNKNOWN_SCHEMA)
    return _SCHEMA_ALIASES[name]


def _plain(value: Any, path: str = "$") -> Any:
    """Copy mappings/lists while retaining scalar types and rejecting odd keys."""
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                _fail(f"{path}: object keys must be strings", ValidationErrorCode.TYPE_ERROR)
            if key in result:
                _fail(f"{path}: duplicate key: {key}", ValidationErrorCode.DUPLICATE_KEY)
            result[key] = _plain(item, f"{path}.{key}")
        return result
    if isinstance(value, list):
        return [_plain(item, f"{path}[{i}]") for i, item in enumerate(value)]
    if isinstance(value, tuple):
        return [_plain(item, f"{path}[{i}]") for i, item in enumerate(value)]
    return value


def _decode_document(data: Any) -> Any:
    if isinstance(data, (bytes, bytearray)):
        try:
            data = bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            _fail(f"invalid UTF-8 document: {exc}", ValidationErrorCode.INVALID_INPUT)
    if not isinstance(data, str):
        return _plain(data)
    text = data.lstrip()
    try:
        # JSON is intentionally selected first for a JSON-looking document so
        # object-pairs duplicate detection remains available to this wrapper.
        return parse_json(data) if text.startswith(("{", "[")) else parse_yaml(data)
    except Phase1DuplicateKeyError as exc:
        _fail(str(exc), ValidationErrorCode.DUPLICATE_KEY)
    except Phase1SchemaError as exc:
        _fail(str(exc), ValidationErrorCode.INVALID_INPUT)


def _phase1_code(exc: Exception) -> ValidationErrorCode:
    text = str(exc).lower()
    if isinstance(exc, Phase1DuplicateKeyError) or "duplicate" in text:
        return ValidationErrorCode.DUPLICATE_KEY
    if isinstance(exc, Phase1UnknownFieldError) or "unknown field" in text:
        return ValidationErrorCode.UNKNOWN_FIELD
    if "path" in text or "nul" in text or "escape" in text:
        return ValidationErrorCode.PATH_ERROR
    if "must differ" in text or "identity" in text:
        return ValidationErrorCode.IDENTITY_ERROR
    if "execution_profile" in text:
        return ValidationErrorCode.POLICY_ERROR
    if "review_round" in text or "rounds" in text:
        return ValidationErrorCode.ROUND_ERROR
    if "execution_state" in text or "acceptance_state" in text or "state" in text:
        return ValidationErrorCode.STATE_ERROR
    if "expected" in text:
        return ValidationErrorCode.TYPE_ERROR
    if "enum" in text or "invalid enum" in text:
        return ValidationErrorCode.ENUM_ERROR
    return ValidationErrorCode.INVALID_INPUT


def _validate_known_paths(value: Any, path: str = "$") -> None:
    """Apply the Phase 1 path safety rule to path-bearing nested values."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in {"path", "target_path", "read_path", "write_path", "artifact_path", "final_artifact_path", "source_path"} and isinstance(item, str):
                if "\\" in item or "\x00" in item or any(
                    part in {".", ".."} for part in item.replace("\\", "/").split("/")
                ):
                    _fail(f"{path}.{key}: path escape or NUL is not allowed", ValidationErrorCode.PATH_ERROR)
            elif key in {"read_paths", "write_paths"} and isinstance(item, list):
                for i, entry in enumerate(item):
                    if not isinstance(entry, str):
                        _fail(f"{path}.{key}[{i}]: expected string", ValidationErrorCode.TYPE_ERROR)
                    if "\\" in entry or "\x00" in entry or any(
                        part in {".", ".."} for part in entry.replace("\\", "/").split("/")
                    ):
                        _fail(f"{path}.{key}[{i}]: path escape or NUL is not allowed", ValidationErrorCode.PATH_ERROR)
            _validate_known_paths(item, f"{path}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _validate_known_paths(item, f"{path}[{i}]")


def _normalize_schema_field(data: dict[str, Any], schema_name: str) -> dict[str, Any]:
    value = data.get("schema")
    if isinstance(value, str) and value in _SCHEMA_ALIASES:
        canonical = _SCHEMA_ALIASES[value]
        if canonical != schema_name:
            _fail(
                f"$.schema: expected {schema_name!r}",
                ValidationErrorCode.INVALID_INPUT,
                path="$.schema",
            )
        if value != canonical:
            data = dict(data)
            data["schema"] = canonical
    return data


def validate_document(schema: str | SchemaDefinition, data: Any) -> dict[str, Any]:
    """Validate and return a detached, Phase 2-canonical contract mapping.

    ``schema`` accepts the Phase 1 names as well as short stable aliases such as
    ``task``, ``step``, ``runtime``, ``event``, ``error`` and ``result``.  JSON
    and the supported YAML text form are accepted in ``data`` so duplicate keys
    remain rejectable instead of being silently collapsed by ``dict``.
    """
    schema_name = _schema_name(schema)
    definition = schema if isinstance(schema, SchemaDefinition) else get_schema(schema_name)
    value = _decode_document(data)
    if not isinstance(value, dict):
        _fail("$: expected object", ValidationErrorCode.TYPE_ERROR, path="$")
    value = _normalize_schema_field(value, schema_name)
    try:
        validated = phase1_validate(value, definition)
    except (Phase1SchemaError, TypeError, ValueError) as exc:
        _fail(str(exc), _phase1_code(exc))
    _validate_known_paths(validated)
    return dict(validated)


def canonicalize(value: Any) -> str:
    """Return deterministic UTF-8 JSON text for a JSON-compatible value."""
    try:
        plain = _plain(value)
        # Reject NaN and infinity explicitly; JSON's non-standard spellings are
        # not stable interchange content.
        def check(item: Any) -> None:
            if isinstance(item, float) and not math.isfinite(item):
                raise ValueError("non-finite numbers are not canonicalizable")
            if isinstance(item, Mapping):
                for child in item.values():
                    check(child)
            elif isinstance(item, list):
                for child in item:
                    check(child)

        check(plain)
        return json.dumps(plain, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except ValidationError:
        raise
    except (TypeError, ValueError, OverflowError) as exc:
        _fail(str(exc), ValidationErrorCode.CANONICALIZATION_ERROR)


def content_digest(value: Any) -> str:
    """Return the SHA-256 digest of canonical content (or raw bytes)."""
    try:
        payload = bytes(value) if isinstance(value, (bytes, bytearray)) else canonicalize(value).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        _fail(str(exc), ValidationErrorCode.CANONICALIZATION_ERROR)
    return hashlib.sha256(payload).hexdigest()


def validate_policy(contract: Any) -> dict[str, Any]:
    """Validate policy fields and materialize their Phase 2 defaults.

    A complete task contract is validated through :func:`validate_document`.
    A policy-only mapping is also accepted for callers constructing a contract
    incrementally; policy-only mappings reject unknown fields.
    """
    value = _decode_document(contract)
    if not isinstance(value, dict):
        _fail("policy must be an object", ValidationErrorCode.POLICY_ERROR)
    is_contract = any(key in value for key in ("schema", "task_id", "execution_state", "acceptance_state", "epoch"))
    if is_contract:
        validated = validate_document("task-contract", value)
        policy = {key: validated.get(key, default) for key, default in _POLICY_DEFAULTS.items()}
        profile = policy["execution_profile"]
        minimum = {"fast": 0, "standard": 1, "strict": 2}[profile]
        if policy["review_rounds"] < minimum:
            _fail(f"{profile} execution requires at least {minimum} review round(s)", ValidationErrorCode.POLICY_ERROR)
        if policy["auto_complete"]:
            metadata = validated.get("metadata") or {}
            if not isinstance(metadata, Mapping) or metadata.get("risk") != "low" or metadata.get("allow_auto_complete") is not True:
                _fail("auto_complete requires low risk and explicit allow_auto_complete", ValidationErrorCode.POLICY_ERROR)
        if policy["final_review"] is False:
            metadata = validated.get("metadata") or {}
            if not isinstance(metadata, Mapping) or metadata.get("risk") != "low" or metadata.get("allow_final_review_skip") is not True:
                _fail("final_review=false requires low risk and explicit allow_final_review_skip", ValidationErrorCode.POLICY_ERROR)
        materialized = dict(validated)
        materialized.update(policy)
        return materialized
    unknown = set(value) - _POLICY_FIELDS - _POLICY_OPTIONAL_FIELDS
    if unknown:
        _fail(f"policy: unknown field(s): {', '.join(sorted(unknown))}", ValidationErrorCode.UNKNOWN_FIELD)
    result = dict(_POLICY_DEFAULTS)
    result.update(value)
    profile = result["execution_profile"]
    if not isinstance(profile, str) or profile not in {"fast", "standard", "strict"}:
        _fail("execution_profile must be fast, standard, or strict", ValidationErrorCode.POLICY_ERROR)
    rounds = result["review_rounds"]
    if isinstance(rounds, bool) or not isinstance(rounds, int) or not 0 <= rounds <= 5:
        _fail("review_rounds must be in 0..5", ValidationErrorCode.ROUND_ERROR)
    minimum = {"fast": 0, "standard": 1, "strict": 2}[profile]
    if rounds < minimum:
        _fail(f"{profile} execution requires at least {minimum} review round(s)", ValidationErrorCode.POLICY_ERROR)
    for key in ("final_review", "auto_complete"):
        if not isinstance(result[key], bool):
            _fail(f"{key} must be boolean", ValidationErrorCode.TYPE_ERROR)
    if "budget" in value:
        budget = value["budget"]
        if not isinstance(budget, Mapping):
            _fail("budget must be an object", ValidationErrorCode.POLICY_ERROR)
        for key in ("tokens", "seconds", "rounds"):
            if key in budget and (isinstance(budget[key], bool)
                                  or not isinstance(budget[key], int)
                                  or budget[key] < 0):
                _fail(f"budget.{key} must be a non-negative integer", ValidationErrorCode.POLICY_ERROR)
        result["budget"] = dict(budget)
    if "handoff" in value:
        handoff = value["handoff"]
        if not isinstance(handoff, Mapping) or handoff.get("bounded") is not True:
            _fail("handoff must be an explicitly bounded object", ValidationErrorCode.POLICY_ERROR)
        result["handoff"] = dict(handoff)
    return result


@dataclass(frozen=True)
class TargetRule:
    """Declarative authorization rule; it never contains an executable adapter."""

    target_type: str
    operations: frozenset[str]
    capabilities: frozenset[str] | None = None
    scopes: frozenset[str] | None = None

    def permits(self, target: Mapping[str, Any]) -> bool:
        if target.get("operation") not in self.operations:
            return False
        if self.capabilities is not None and target.get("capability") not in self.capabilities:
            return False
        return not (self.scopes is not None and target.get("scope") not in self.scopes)


class TypedTargetRegistry:
    """Immutable declarative target registry with fail-closed lookup."""

    def __init__(self, rules: Mapping[str, Any] | None = None) -> None:
        source = {} if rules is None else rules
        if not isinstance(source, Mapping):
            _fail("target registry must be a mapping", ValidationErrorCode.TARGET_INVALID)
        normalized: dict[str, TargetRule] = {}
        for target_type, rule in source.items():
            if not isinstance(target_type, str) or not target_type:
                _fail("target registry keys must be non-empty strings", ValidationErrorCode.TARGET_INVALID)
            normalized[target_type] = self._rule(target_type, rule)
        self._rules = MappingProxyType(normalized)

    @staticmethod
    def _rule(target_type: str, rule: Any) -> TargetRule:
        if isinstance(rule, TargetRule):
            if rule.target_type != target_type:
                _fail("target rule type does not match registry key", ValidationErrorCode.TARGET_INVALID)
            return rule
        if isinstance(rule, (set, frozenset, list, tuple)):
            operations = rule
            capabilities = scopes = None
        elif isinstance(rule, Mapping):
            operations = rule.get("operations", rule.get("allowed_operations"))
            if operations is None and all(isinstance(k, str) and isinstance(v, bool) for k, v in rule.items()):
                operations = [k for k, allowed in rule.items() if allowed]
            capabilities = rule.get("capabilities", rule.get("allowed_capabilities"))
            scopes = rule.get("scopes", rule.get("allowed_scopes"))
        else:
            _fail(f"registry rule for {target_type!r} is not declarative", ValidationErrorCode.TARGET_INVALID)
        if isinstance(operations, str):
            operations = [operations]
        if not isinstance(operations, (set, frozenset, list, tuple)) or not operations:
            _fail(f"registry rule for {target_type!r} has no operations", ValidationErrorCode.TARGET_INVALID)
        if any(not isinstance(item, str) for item in operations):
            _fail(f"registry rule for {target_type!r} has invalid operations", ValidationErrorCode.TARGET_INVALID)

        def strings(value: Any, field: str) -> frozenset[str] | None:
            if value is None:
                return None
            if isinstance(value, str):
                return frozenset((value,))
            if not isinstance(value, (set, frozenset, list, tuple)) or any(not isinstance(x, str) for x in value):
                _fail(f"registry rule for {target_type!r} has invalid {field}", ValidationErrorCode.TARGET_INVALID)
            return frozenset(value)

        return TargetRule(target_type, frozenset(operations), strings(capabilities, "capabilities"), strings(scopes, "scopes"))

    def rule_for(self, target_type: str) -> TargetRule | None:
        return self._rules.get(target_type)

    def __contains__(self, target_type: object) -> bool:
        return target_type in self._rules

    def __getitem__(self, target_type: str) -> TargetRule:
        return self._rules[target_type]

    def as_mapping(self) -> Mapping[str, TargetRule]:
        return self._rules


# These are safe declarative capabilities only.  External targets deliberately
# have no default rule and therefore fail closed.
DEFAULT_TARGET_REGISTRY = TypedTargetRegistry({
    "file": {"operations": ("read", "create", "update", "append", "delete")},
    "directory": {"operations": ("read", "create", "update", "append", "delete")},
    "task": {"operations": ("read", "create", "update", "append", "delete")},
    "step": {"operations": ("read", "create", "update", "append", "delete")},
})


def validate_typed_target(target: Any, registry: TypedTargetRegistry | Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Validate a target and authorize it against a declarative registry.

    No registry entry is executed or resolved.  Unknown target types,
    operations, capabilities, and scopes are rejected rather than guessed.
    """
    value = _decode_document(target)
    if not isinstance(value, dict):
        _fail("typed target must be an object", ValidationErrorCode.TARGET_INVALID)
    if "schema" not in value:
        value = {"schema": "typed-target", "version": "v1", **value}
    validated = validate_document("typed-target", value)
    target_type = validated.get("target_type")
    active = DEFAULT_TARGET_REGISTRY if registry is None else (
        registry if isinstance(registry, TypedTargetRegistry) else TypedTargetRegistry(registry)
    )
    rule = active.rule_for(target_type)
    if rule is None or not rule.permits(validated):
        _fail(
            f"typed target is not authorized: {target_type!r}/{validated.get('operation')!r}",
            ValidationErrorCode.TARGET_UNAUTHORIZED,
        )
    return validated


__all__ = [
    "DEFAULT_TARGET_REGISTRY",
    "RESULT_ERROR_CODES",
    "VALIDATION_ERROR_CODES",
    "ResultErrorCode",
    "TargetRule",
    "TypedTargetRegistry",
    "ValidationError",
    "ValidationErrorCode",
    "ValidationResult",
    "canonicalize",
    "content_digest",
    "validate_document",
    "validate_policy",
    "validate_typed_target",
]

# Keep the typing import local to avoid adding runtime dependencies to callers.
from typing import NoReturn

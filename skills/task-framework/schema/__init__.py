"""Versioned, strict task-framework contract schemas.

This package is intentionally independent of the legacy task commands.  It only
parses and validates documents; it does not create a CLI or mutate artifacts.
"""
from .artifact import (
    ArtifactTreeError,
    ArtifactTreeReport,
    StructuralFinding,
    inspect_artifact_tree,
    parse_artifact_tree,
    validate_artifact_tree,
)
from .core import (
    RECEIPT_KINDS,
    SCHEMA_REGISTRY,
    DuplicateKeyError,
    SchemaDefinition,
    SchemaError,
    UnknownFieldError,
    ValidationError,
    canonical_digest,
    canonical_json,
    digest,
    get_schema,
    list_schemas,
    parse_document,
    parse_json,
    parse_yaml,
    register_schema,
    validate,
)

__all__ = [
    "RECEIPT_KINDS",
    "SCHEMA_REGISTRY",
    "ArtifactTreeError",
    "ArtifactTreeReport",
    "DuplicateKeyError",
    "SchemaDefinition",
    "SchemaError",
    "StructuralFinding",
    "UnknownFieldError",
    "ValidationError",
    "canonical_digest",
    "canonical_json",
    "digest",
    "get_schema",
    "inspect_artifact_tree",
    "list_schemas",
    "parse_artifact_tree",
    "parse_document",
    "parse_json",
    "parse_yaml",
    "register_schema",
    "validate",
    "validate_artifact_tree",
]

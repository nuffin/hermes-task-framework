"""Legacy upgrade source-capture primitives (source-capture design 02D).

This module implements the function-level split of the legacy upgrade
source-capture pipeline.  Each leaf of the design adds exactly one
function to this module.  All fifteen leaves are now present: the
Leaf 14 orchestration landed last, after every primitive — including
the readback — was independently tested, and its commit finalized the
module's ``__all__`` public surface.

Leaf 01 — ``normalize_relative_path``
    Pure normalization of exactly one caller-supplied path value into a
    task-root-relative POSIX path, refusing every unsafe form.  No
    filesystem access, no writes, no orchestration.

Leaf 02 — ``resolve_authorized_task_root``
    Read-only resolution of exactly one task root against an explicit,
    non-empty authorized-root allowlist: root lstat, symlink refusal,
    symlink-ancestor refusal, and authorized-root containment.  This leaf
    also introduces the closed ``Failure`` dict shape and the ``ROOT_*``
    reason-code family shared by all later leaves.  No source-file
    inspection, no input scan, no generation creation, no writes of any
    kind.

Leaf 03 — ``validate_source_spec``
    Pure validation of the caller-supplied source list into ordered closed
    ``SourceSpec`` records: category allowlist, path normalization via
    Leaf 01, duplicate refusal, and ``input/``/``upgrade-source/``
    exclusion.  No filesystem access, no source bytes, no secret
    classification, no writes of any kind.

Leaf 04 — ``classify_secret_like_source``
    Pure name-only classification of exactly one already-normalized
    relative path as secret-like, with exact override precedence, the
    closed path-name marker list, and a ``SECRET_REDACTED`` refusal whose
    context carries only the ``[REDACTED]`` marker.  No filesystem access,
    no source bytes, no digests, no secret values, no writes of any kind.

Leaf 05 — ``allocate_generation_directory``
    Allocation of exactly one collision-safe generation directory
    ``upgrade-source/YYYYMMDD-HHMMSS[-<n>]`` under the authorized task
    root.  The base name is ``moment.strftime("%Y%m%d-%H%M%S")`` with a
    naive ``moment`` localized via ``.astimezone()`` exactly as the
    design specifies.  Creation is atomic no-overwrite (plain
    ``os.mkdir``) and append-only: an occupied name tries ``-1``,
    ``-2``, and so on, stopping after 1000 candidate attempts.  Both the
    parent and the created generation directory are read back with
    ``lstat`` as real non-symlink directories.  Existing generations are
    never pruned, rewritten, or overwritten, and no files, category
    subdirectories, manifests, symlinks, events, receipts, or
    projections are ever created.

Leaf 06 — ``scan_input_lstat``
    Lstat-only, no-follow inventory of the live ``input/`` tree: one
    public wrapper plus its inseparable private recursive scanner
    ``_scan_input_entries``.  Regular non-secret files may carry a
    SHA-256 digest read only from the source file itself; secret-like
    names (Leaf 04 name-only classification) are never opened, read, or
    digested; symlinks are recorded with their link text and never
    followed; real directories recurse without crossing symlinked
    directories; entries are sorted by path.  The input tree stays in
    place — nothing is copied, written, or generated — and the only
    reason code owned here is ``INPUT_UNREADABLE`` for any
    ``scandir``/``lstat``/``readlink``/digest-read ``OSError`` during
    the walk.

Leaf 07 — ``precheck_regular_source``
    Read-only lstat/no-follow readiness precheck of exactly one
    validated ``SourceSpec`` for capture: the final path component is
    routed as ``"regular"`` (real regular file, readable) or
    ``"symlink"`` (the source itself is a link — a routing result
    owned by Leaf 11, not a refusal), and every refusal carries
    exactly one closed ``SOURCE_*`` code.  Ancestor components are
    verified one by one with lstat: every non-final component must be
    an existing non-symlink directory (``SOURCE_SYMLINK_ANCESTOR``
    otherwise).  No source byte is ever opened, read, or digested; no
    link text is read; no symlink is relocated; nothing is written.

Leaf 08 — ``capture_regular_source_file``
    Byte-preserving capture of exactly one regular source file, already
    routed ``"regular"`` by Leaf 07, into an existing generation
    envelope.  The source is opened without following symlinks
    (``O_NOFOLLOW`` where the platform supports it, otherwise
    lstat-before-open plus fstat identity verification) and read once;
    exactly one stored regular file is written under
    ``<generation_rel>/<category-dir>/<stored-tail>`` with an immediate
    SHA-256 digest readback of both the source and the stored bytes.
    The source is never moved, deleted, rewritten, or truncated, and no
    manifest, path-map, symlink, event, receipt, or projection file is
    ever written.  The only reason codes owned here are
    ``CAPTURE_WRITE_FAILED`` and ``CAPTURE_DIGEST_MISMATCH``.

Leaf 09 — ``build_regular_manifest_entry``
    Pure in-memory construction of exactly one Step 01 schema
    ``source-manifest.json`` ``files[]`` entry and its inseparable
    ``path-map.json`` binding for one captured regular file.  Entry and
    binding ids are the deterministic ``sm-<8hex>-fNNN`` and ``pm-NNN``
    forms; ``migration_reason`` is the captured spec reason or the
    per-category default migration reason kept verbatim from the audited
    Step 02A candidate; ``file_type``/``object_kind`` are ``"regular"``;
    ``byte_preserving`` is ``True``; ``migration_disposition`` is
    ``CAPTURED``; and the stored path remains under the captured
    generation prefix.  The single reason code owned here is
    ``ENTRY_INVALID`` (unknown category, missing/malformed SHA-256, size
    disagreement with the captured record, non-positive index, or a
    malformed manifest id).  No filesystem access, no serialization, no
    manifest assembly, no writes of any kind.

Leaf 10 — ``serialize_manifest_and_path_map``
    Canonical compact sorted UTF-8 JSON serialization of the two already
    assembled authority mappings into exactly two files inside one
    existing generation envelope — ``<generation_rel>/source-manifest.json``
    and ``<generation_rel>/path-map.json`` — plus the one permitted
    parent-directory creation.  Each file is written through one atomic
    no-overwrite ``O_CREAT | O_EXCL`` open, so an existing authority file
    is never silently overwritten and the partial file of a failed write
    is preserved as evidence.  Both files are then read back from disk:
    the on-disk SHA-256 digest must equal the returned digest and the
    parsed JSON must equal the input mapping.  The only reason codes
    owned here are ``SERIALIZE_WRITE_FAILED`` (any mkdir, open, write, or
    readback-read ``OSError``) and ``SERIALIZE_READBACK_MISMATCH``
    (digest, JSON round-trip, or stored-file-kind mismatch).  No manifest
    assembly, YAML view, journal, recovery marker, event, receipt, or
    projection is ever written; ``source_envelope_digest`` and
    ``manifest_readback_ok`` are owned by other leaves and are neither
    computed nor rewritten here.

Leaf 11 — ``relocate_source_symlink``
    Link-object-only relocation of exactly one source symlink, already
    routed ``"symlink"`` by Leaf 07, into an existing generation envelope
    under ``<generation_rel>/<category-dir>/<stored-tail>``.  The link
    text is read exactly once with ``os.readlink``; an absolute link
    text is preserved verbatim, while a relative link text is
    recomputed with lexical path arithmetic from the link object's new
    directory so it names the same target path the original text named
    from its original parent.  Exactly one stored symlink object is
    created with ``os.symlink`` (an existing stored link is never
    overwritten) and read back with ``os.lstat`` + ``os.readlink``; the
    original source link must still be an S_ISLNK with its unchanged
    literal link text.  The target is never followed, opened, read,
    resolved, stat'ed, lstat'ed, verified, or repaired — dangling links
    are preserved — and the only reason code owned here is
    ``SYMLINK_REFUSED``.

Leaf 12 — ``build_symlink_manifest_entry``
    Pure in-memory construction of exactly one Step 01 schema
    ``source-manifest.json`` ``symlinks[]`` entry and its inseparable
    ``path-map.json`` binding for one relocated source symlink.  Entry
    and binding ids are the deterministic ``sm-<8hex>-sNNN`` and
    ``pm-NNN`` forms; ``object_kind`` is ``"symlink"``; the target is
    recorded as ``UNKNOWN`` and unchecked (``target_checked`` is
    ``False``, ``target_preserved`` is ``True``); link-kind
    preservation is recorded exactly (``relative`` stays relative,
    ``absolute`` text is verbatim); and the link-object preservation
    flag is ``True``.  The single reason code owned here is
    ``SYMLINK_KIND_MISMATCH`` (malformed record, invalid manifest id
    or index, kind/text incoherence, or an unsafe stored path).  No
    filesystem access, no symlink creation, no target checking, no
    serialization, no manifest assembly, no writes of any kind.

Leaf 13 — ``preflight_capture_plan``
    Read-only pre-generation composition gate: composes Leaves 02, 03,
    04, 06 and 07 — in the exact mandated order — into one closed
    ``CapturePlan`` before any generation allocation or envelope write.
    The plan carries the resolved authorized root, the complete actor
    identity, the validated specs, the caller-declared excluded
    records, the lstat input inventory, the per-source routing, the
    derived stored tails, and the single capture moment.  Member-leaf
    refusals propagate verbatim with their owning code; a duplicate
    stored tail refuses with ``PREFLIGHT_STORED_PATH_COLLISION``; a
    self-contradictory plan refuses with ``PREFLIGHT_PLAN_INCONSISTENT``;
    and a missing or incomplete actor identity refuses with
    ``PREFLIGHT_ACTOR_INCOMPLETE`` — a partial fallback identity is
    never constructed.  Every preflight refusal is a pre-generation
    refusal with an empty write set and no filesystem write of any
    kind; no generation directory is allocated here.

Leaf 14 — ``capture_source_snapshot``
    The one public orchestration of the whole capture in the mandated
    order — preflight plan (Leaf 13) → generation allocation (Leaf 05)
    → bounded regular writes (Leaf 08) and symlink relocations (Leaf
    11) → entry construction (Leaves 09 and 12) → canonical
    serialization (Leaf 10) → final readback (Leaf 15).  It performs no
    filesystem operation of its own; every envelope write comes from a
    composed leaf, and the ordered ``write_set`` is exactly the union
    of those leaves' actual writes.  Success is returned only when
    Leaf 15's readback reports ``ok``; a failure after generation
    allocation (bounded write, entry construction, serialization, or
    readback) returns the single ``SOURCE_CAPTURE_ABORTED`` code with
    the exact ordered write set and a complete ``generation_preserved``
    block — the generation envelope is never deleted, rolled back, or
    overwritten.  Every pre-generation refusal propagates its owning
    member code verbatim with an empty write set and leaves no
    ``upgrade-source/`` tree.  The closed, JSON-serializable result
    carries the established ``legacy-upgrade-source-capture-result``
    fields, and this leaf's commit finalizes the module ``__all__``.

Leaf 15 — ``readback_source_snapshot``
    Strictly read-only verification of one completed source snapshot
    against the closed ``SnapshotFacts`` record produced by Leaf 14:
    manifest and path-map byte digests and JSON round-trips, every
    captured regular file, every original source object (regular files
    by size/digest, symlinks by literal link text), every relocated
    stored symlink object, manifest/path-map binding coherence, and
    ``input/`` retention in place.  The closed ``ReadbackReport``
    carries exactly nine predicate booleans plus ``ok`` (their exact
    conjunction).  The single reason code owned here is
    ``READBACK_MISMATCH``: any read error, malformed facts, missing
    object, digest or JSON mismatch, source mutation, link mismatch,
    missing binding, or removed input refuses with the failing
    predicate named in the failure context.  Object inspection is
    no-follow throughout (``lstat``/``readlink`` plus no-follow digest
    reads); no target is ever followed, resolved, or inspected, and no
    file is ever written, repaired, recaptured, deleted, or overwritten.
"""
from __future__ import annotations

import errno
import hashlib
import importlib.util
import json
import os
import posixpath
import re
import stat
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

_NUL = "\x00"

# Closed ``Failure`` dict shape shared by every leaf of the source-capture
# design (design §2): {"code": str, "message": str, "context": dict | None}.
# Failures are constructed only through ``_failure`` so the shape stays
# closed; no leaf may invent another error shape.
Failure = dict[str, Any]

# Leaf 02 owns the complete ``ROOT_*`` reason-code family (design §2,
# reason-code ownership rule).  No other leaf defines or emits these codes.
ROOT_MISSING = "ROOT_MISSING"
ROOT_UNREADABLE = "ROOT_UNREADABLE"
ROOT_IS_SYMLINK = "ROOT_IS_SYMLINK"
ROOT_NOT_DIRECTORY = "ROOT_NOT_DIRECTORY"
ROOT_SYMLINK_ANCESTOR = "ROOT_SYMLINK_ANCESTOR"
ROOT_AUTHORIZATION_MISSING = "ROOT_AUTHORIZATION_MISSING"
ROOT_OUTSIDE_AUTHORIZED = "ROOT_OUTSIDE_AUTHORIZED"

_ROOT_FAILURE_CODES: frozenset[str] = frozenset(
    (
        ROOT_MISSING,
        ROOT_UNREADABLE,
        ROOT_IS_SYMLINK,
        ROOT_NOT_DIRECTORY,
        ROOT_SYMLINK_ANCESTOR,
        ROOT_AUTHORIZATION_MISSING,
        ROOT_OUTSIDE_AUTHORIZED,
    )
)

# Closed ``SourceSpec`` dict shape (design §2): {"path": str,
# "category": str, "reason": str | None, "secret_like": bool | None}.
SourceSpec = dict[str, Any]

# Leaf 03 owns the single-member ``INVALID_SOURCE_SPEC`` reason code
# (design §2, reason-code ownership rule).  No other code is defined or
# emitted by this leaf; Leaf 01's ``PATH_ESCAPE`` is propagated unchanged.
INVALID_SOURCE_SPEC = "INVALID_SOURCE_SPEC"

# Leaf 01's documented refusal code for a ``None`` normalization return.
# Leaf 03 does not own this code; it only propagates it verbatim.
_PATH_ESCAPE = "PATH_ESCAPE"

# The only categories a source spec may carry (design Leaf 03).
_SOURCE_CATEGORIES: frozenset[str] = frozenset(
    (
        "task-document",
        "step-brief",
        "completion-claim",
        "output-manifest",
    )
)

# Default category for string entries and mappings without ``category``.
_DEFAULT_SOURCE_CATEGORY = "task-document"

# Closed set of keys a source-spec mapping may carry.
_SOURCE_SPEC_KEYS: frozenset[str] = frozenset(
    ("path", "category", "reason", "secret_like")
)

# Task-root-relative prefixes that are never valid capture sources: the
# live input area (lstat-only) and the historical capture area.
_EXCLUDED_PREFIXES: tuple[str, ...] = ("input", "upgrade-source")

# Leaf 04 owns the single-member ``SECRET_REDACTED`` reason code (design
# §2, reason-code ownership rule).  No other leaf defines or emits it, and
# Leaf 04 defines no other reason-code family at all.
SECRET_REDACTED = "SECRET_REDACTED"

# The only secret-derived value any Leaf 04 record may carry (design
# Leaf 04): a stable literal marker, never a name, byte, or digest.
_REDACTED_MARKER = "[REDACTED]"

# Closed path-name marker list (design Leaf 04), kept verbatim.  A marker
# matches as a case-insensitive substring of the lowercased basename.  The
# tuple order is stable and fixes the order of matched markers; no marker
# may be added, renamed, or inferred from file contents.
_SECRET_NAME_MARKERS: tuple[str, ...] = (
    "credentials",
    "credential",
    "secret",
    "token",
    "password",
    "passwd",
    "apikey",
    "api_key",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "htpasswd",
    "private_key",
    ".pem",
    ".p12",
    ".pfx",
    ".keytab",
    "connectionstring",
    "connection_string",
)

# Leaf 05 owns the single-member ``GENERATION_CREATE_FAILED`` reason code
# (design §2, reason-code ownership rule): ``upgrade-source/`` mkdir
# failure, candidate mkdir ``OSError``, or collision-suffix exhaustion
# after 1000 attempts.  No other reason-code family is defined or
# emitted by this leaf.
GENERATION_CREATE_FAILED = "GENERATION_CREATE_FAILED"

# Fixed generation name prefix (design Leaf 05): the target parent is
# exactly ``<task-root>/upgrade-source`` and the created generation
# directory is a single ``YYYYMMDD-HHMMSS[-<n>]`` child.
_GENERATION_PARENT_NAME = "upgrade-source"

# Maximum number of candidate generation names tried before
# ``GENERATION_CREATE_FAILED`` (design Leaf 05): 1000 candidate
# attempts in total — the base name plus suffixes ``-1`` through
# ``-999``.
_MAX_GENERATION_ATTEMPTS = 1000

# Leaf 06 owns the single-member ``INPUT_UNREADABLE`` reason code (design
# §2, reason-code ownership rule): any ``scandir``, ``lstat``,
# ``readlink``, or permitted digest-read ``OSError`` during the input
# inventory walk — plus an input root that cannot be inventoried without
# following a symlink.  No other reason-code family is defined or emitted
# by this leaf.
INPUT_UNREADABLE = "INPUT_UNREADABLE"

# Closed note text carried by every secret-like entry (design Leaf 06).
# A fixed literal: no content, value, or digest ever enters it.
_SECRET_LIKE_SCAN_NOTE = (
    "secret-like input name; content is neither read, recorded, nor digested"
)

# Streaming chunk size for the permitted digest reads (64 KiB, read-only).
_DIGEST_CHUNK_SIZE = 65536

# Leaf 07 owns the complete ``SOURCE_*`` precheck reason-code family
# (design §2, reason-code ownership rule): missing final source,
# unreadable lstat/access probe, non-regular non-symlink final mode,
# and a symlinked non-final path component.  No other leaf defines or
# emits these codes.
SOURCE_MISSING = "SOURCE_MISSING"
SOURCE_UNREADABLE = "SOURCE_UNREADABLE"
SOURCE_NOT_REGULAR = "SOURCE_NOT_REGULAR"
SOURCE_SYMLINK_ANCESTOR = "SOURCE_SYMLINK_ANCESTOR"

_SOURCE_FAILURE_CODES: frozenset[str] = frozenset(
    (
        SOURCE_MISSING,
        SOURCE_UNREADABLE,
        SOURCE_NOT_REGULAR,
        SOURCE_SYMLINK_ANCESTOR,
    )
)

# Routing results for the final path component (design Leaf 07).
# ``"symlink"`` routes a source symlink to Leaf 11 relocation; it is
# never a refusal.
_SOURCE_ROUTE_REGULAR = "regular"
_SOURCE_ROUTE_SYMLINK = "symlink"

# Closed ``CapturedFile`` dict shape (design §2, Leaf 08): {"path": str,
# "category": str, "reason": str | None, "size": int, "sha256": str,
# "stored_rel": str}.  No manifest, event, actor, or acceptance fields.
CapturedFile = dict[str, Any]

# Leaf 08 owns the complete two-member ``CAPTURE_*`` reason-code family
# (design §2, reason-code ownership rule): a safe-open/write/readback
# ``OSError`` (including the symlink-safety open refusal) maps to
# ``CAPTURE_WRITE_FAILED``; a stored-bytes digest that does not equal the
# source digest maps to ``CAPTURE_DIGEST_MISMATCH``.  No other leaf
# defines or emits these codes, and this leaf defines no other family.
CAPTURE_WRITE_FAILED = "CAPTURE_WRITE_FAILED"
CAPTURE_DIGEST_MISMATCH = "CAPTURE_DIGEST_MISMATCH"

_CAPTURE_FAILURE_CODES: frozenset[str] = frozenset(
    (CAPTURE_WRITE_FAILED, CAPTURE_DIGEST_MISMATCH)
)

# Category-directory convention (Step 01 schema envelope layout): each
# allowed Leaf 03 category maps to exactly one closed plural directory
# name directly under the generation envelope.  No other directory may
# be created by this leaf.
_CATEGORY_DIRECTORY_NAMES: dict[str, str] = {
    "task-document": "task-documents",
    "step-brief": "step-briefs",
    "completion-claim": "completion-claims",
    "output-manifest": "output-manifests",
}

# ``os.open`` flags for the no-follow source read.  ``O_BINARY`` keeps
# the read byte-exact on platforms that define it; ``O_NOFOLLOW`` is
# added only where the platform supports it.
_OPEN_READ_FLAGS = os.O_RDONLY | getattr(os, "O_BINARY", 0)
_OPEN_READ_NOFOLLOW_FLAGS = _OPEN_READ_FLAGS | getattr(os, "O_NOFOLLOW", 0)

# Leaf 09 owns the single-member ``ENTRY_INVALID`` reason code (design
# §2, reason-code ownership rule).  No other leaf defines or emits it,
# and this leaf defines no other reason-code family at all.
ENTRY_INVALID = "ENTRY_INVALID"

# Per-category default migration reason for manifest file entries,
# kept verbatim from the audited Step 02A candidate (design Leaf 09):
# a captured file with no explicit spec reason records its category's
# default.  Keys are exactly the Leaf 03 category allowlist.
_DEFAULT_MIGRATION_REASONS: dict[str, str] = {
    "task-document": (
        "legacy task-level material captured byte-preserving "
        "before in-place rebuild"
    ),
    "step-brief": (
        "legacy step brief captured byte-preserving before in-place rebuild"
    ),
    "completion-claim": (
        "legacy completion claim captured as claim-only evidence"
    ),
    "output-manifest": (
        "output manifest referenced by a captured completion claim"
    ),
}

# Closed key set of the Leaf 08 ``CapturedFile`` input record this leaf
# consumes: a record with any other key set is not a ``CapturedFile``.
_CAPTURED_FILE_KEYS: frozenset[str] = frozenset(
    ("path", "category", "reason", "size", "sha256", "stored_rel")
)

# Closed key sets of the Step 01 schema shapes this leaf builds.
_MANIFEST_FILE_ENTRY_KEYS: tuple[str, ...] = (
    "entry_id",
    "category",
    "original_relative_path",
    "stored_relative_path",
    "file_type",
    "size",
    "sha256",
    "byte_preserving",
    "migration_disposition",
    "migration_reason",
    "path_map_binding",
)
_PATH_MAP_BINDING_KEYS: tuple[str, ...] = (
    "binding_id",
    "original_relative_path",
    "stored_relative_path",
    "object_kind",
    "sha256",
)

# ``manifest_id`` form: ``sm-`` followed by exactly 8 lowercase hex
# digits (Step 01 schema ``source-manifest.json`` ``manifest_id``).
_MANIFEST_ID_PATTERN = re.compile(r"sm-[0-9a-f]{8}\Z")

# SHA-256 lowercase-hex digest form (64 characters).
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")

# Leaf 10 owns the complete two-member ``SERIALIZE_*`` reason-code family
# (design §2, reason-code ownership rule): a mkdir, write, or readback-read
# ``OSError`` maps to ``SERIALIZE_WRITE_FAILED``; any post-write mismatch —
# digest, JSON round-trip, or a non-regular stored authority file — maps to
# ``SERIALIZE_READBACK_MISMATCH``.  No other leaf defines or emits these
# codes, and this leaf defines no other reason-code family at all.
SERIALIZE_WRITE_FAILED = "SERIALIZE_WRITE_FAILED"
SERIALIZE_READBACK_MISMATCH = "SERIALIZE_READBACK_MISMATCH"

_SERIALIZE_FAILURE_CODES: frozenset[str] = frozenset(
    (SERIALIZE_WRITE_FAILED, SERIALIZE_READBACK_MISMATCH)
)

# The two generation-relative authority file names (design Leaf 10):
# exactly ``<generation_rel>/source-manifest.json`` and
# ``<generation_rel>/path-map.json`` — never YAML, events, receipts,
# projections, a journal, a recovery marker, or any derived view.
_MANIFEST_FILE_NAME = "source-manifest.json"
_PATH_MAP_FILE_NAME = "path-map.json"

# ``os.open`` flags for the two exclusive no-overwrite authority writes.
# ``O_EXCL`` makes each open a single atomic create-or-fail syscall, so an
# existing authority file is never silently overwritten; ``O_BINARY`` keeps
# the write byte-exact on platforms that define it.
_WRITE_EXCL_FLAGS = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
)

# ``os.open`` flags for the readback reads (read-only, no-follow at the
# final component where the platform supports it).
_OPEN_READ_NOFOLLOW_FLAGS = (
    os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
)

# Closed ``RelocatedLink`` dict shape (design §2, Leaf 11): {"path": str,
# "category": str, "original_link_text": str, "relocated_link_text": str,
# "link_kind": "relative" | "absolute", "stored_rel": str}.  No manifest,
# event, actor, or acceptance fields.
RelocatedLink = dict[str, Any]

# Leaf 11 owns the single-member ``SYMLINK_REFUSED`` reason code (design
# §2, reason-code ownership rule): an ``os.readlink`` failure on the source
# link, an unsafe relocation whose recomputed relative link text escapes
# the authorized task root, a stored-link write or readback failure, or a
# malformed input.  No other leaf defines or emits this code, and this
# leaf defines no other reason-code family at all.
SYMLINK_REFUSED = "SYMLINK_REFUSED"

_SYMLINK_FAILURE_CODES: frozenset[str] = frozenset((SYMLINK_REFUSED,))

# Closed link-kind values for the ``RelocatedLink`` record (design Leaf
# 11): exactly "relative" or "absolute", determined from the literal link
# text alone.
_LINK_KIND_RELATIVE = "relative"
_LINK_KIND_ABSOLUTE = "absolute"

# Closed key set of the Leaf 11 ``RelocatedLink`` input record this leaf
# consumes: a record with any other key set is not a ``RelocatedLink``.
_RELOCATED_LINK_KEYS: frozenset[str] = frozenset(
    (
        "path",
        "category",
        "original_link_text",
        "relocated_link_text",
        "link_kind",
        "stored_rel",
    )
)

# Closed key set of the Step 01 schema ``source-manifest.json``
# ``symlinks[]`` entry this leaf builds (design Leaf 12).
_SYMLINK_MANIFEST_ENTRY_KEYS: tuple[str, ...] = (
    "entry_id",
    "link_object_path",
    "original_link_text",
    "relocated_link_text",
    "link_kind",
    "stored_relative_path",
    "repair_reason",
    "path_map_binding",
    "target_status",
    "target_checked",
    "target_preserved",
    "note",
)

# Closed key set of the Step 01 schema ``path-map.json`` symlink
# ``bindings[]`` record this leaf builds (design Leaf 12).
_SYMLINK_PATH_MAP_BINDING_KEYS: tuple[str, ...] = (
    "binding_id",
    "object_kind",
    "original_relative_path",
    "stored_relative_path",
    "original_link_text",
    "relocated_link_text",
    "link_kind",
    "link_kind_preserved",
    "repair_reason",
    "target_status",
    "target_checked",
    "link_object_preserved",
)

# Fixed literal target status: the target was never checked, so its
# status is exactly ``UNKNOWN`` (never ``MISSING``, never ``PRESENT``).
_TARGET_STATUS_UNKNOWN = "UNKNOWN"

# Leaf 12's fixed note text: the link object is preserved while the
# target remains unchecked, using the Step 01 schema wording where
# present.  The schema example carries ``"target existence does not
# affect link object preservation"``, and the manifest-level rule for
# ``input/`` symlinks uses ``"in-place input symlink; lstat only;
# followed: false"``.  This leaf combines the preserved-object and
# unchecked-target facts into one fixed literal.
_SYMLINK_ENTRY_NOTE = (
    "link object preserved; target existence does not affect link "
    "object preservation; target unchecked"
)

# Leaf 12 owns the single-member ``SYMLINK_KIND_MISMATCH`` reason code
# (design §2, reason-code ownership rule): a malformed or wrong-key-set
# ``RelocatedLink``, an invalid ``manifest_id`` or index, an invalid
# link kind, kind/text incoherence (a relative link whose relocated
# text is absolute, an absolute link whose text was not preserved
# verbatim), or a malformed/unsafe stored relative path.  No other leaf
# defines or emits this code, and this leaf defines no other
# reason-code family at all.
SYMLINK_KIND_MISMATCH = "SYMLINK_KIND_MISMATCH"

_SYMLINK_ENTRY_FAILURE_CODES: frozenset[str] = frozenset(
    (SYMLINK_KIND_MISMATCH,)
)

# Leaf 13 owns the complete three-member ``PREFLIGHT_*`` reason-code
# family (design §2, reason-code ownership rule): an incomplete actor
# identity, a self-contradictory plan, and a duplicate stored tail.
# No other leaf defines or emits these codes, and this leaf defines no
# other reason-code family at all.  Member-leaf failures (leaves 01–04,
# 06, 07) are never translated into this family; they propagate
# verbatim with their owning leaf's code.
PREFLIGHT_ACTOR_INCOMPLETE = "PREFLIGHT_ACTOR_INCOMPLETE"
PREFLIGHT_PLAN_INCONSISTENT = "PREFLIGHT_PLAN_INCONSISTENT"
PREFLIGHT_STORED_PATH_COLLISION = "PREFLIGHT_STORED_PATH_COLLISION"

_PREFLIGHT_FAILURE_CODES: frozenset[str] = frozenset(
    (
        PREFLIGHT_ACTOR_INCOMPLETE,
        PREFLIGHT_PLAN_INCONSISTENT,
        PREFLIGHT_STORED_PATH_COLLISION,
    )
)

# ``write_set`` context value carried by every preflight-owned refusal
# (design §3, pre-generation fail-closed statement): always the empty
# list, because this leaf performs no write of any kind.  Member-leaf
# refusals are propagated verbatim instead, so their contexts — which
# may not carry a ``write_set`` — are never rewritten.
#
# Closed top-level key set of the ``CapturePlan`` record (design Leaf
# 13): exactly the nine keys below, in this order.
_PLAN_KEYS: tuple[str, ...] = (
    "abs_root",
    "actor",
    "specs",
    "excluded_records",
    "input_inventory",
    "input_present",
    "routed",
    "stored_tails",
    "moment",
)

# Closed key set of each ``routed`` item: exactly ``{"spec", "kind"}``
# where ``kind`` is ``"regular"`` or ``"symlink"`` (the Leaf 07 routing
# results, reused verbatim).
_ROUTED_ITEM_KEYS: frozenset[str] = frozenset(("spec", "kind"))

# The caller-declared default reason code of a non-secret exclusion.
# This is record data from the Step 01 schema's closed excluded-reason
# set (design §2), classified by this leaf for caller-declared
# exclusions; it is not a refusal code.
UNREFERENCED = "UNREFERENCED"

# Closed key sets of each ``excluded_records`` item: caller-declared
# exclusions only, with ``reason_code`` exactly ``UNREFERENCED`` for
# a plain declared path and ``SECRET_REDACTED`` (plus the Leaf 04
# ``[REDACTED]`` marker) for a secret-like declared path.
_EXCLUDED_RECORD_KEYS: frozenset[str] = frozenset(
    ("path", "reason_code", "marker")
)
_EXCLUDED_REASON_CODES: frozenset[str] = frozenset(
    (UNREFERENCED, SECRET_REDACTED)
)

# The closed required field set of a complete actor identity, per the
# ``phase3/identity.build_identity()`` contract: session/dispatch/
# process identity, provider, model and provenance fields.  A record
# missing any of these is incomplete and refuses with
# ``PREFLIGHT_ACTOR_INCOMPLETE``; no partial fallback identity is ever
# constructed (Step 02A correction, design §6 item 2).  ``dispatch_id``
# is optional exactly as it is in the authority, and a caller-supplied
# record may carry additional authority fields (``identity_id``,
# ``task_root``, ...) verbatim.
_ACTOR_REQUIRED_KEYS: tuple[str, ...] = (
    "session_id",
    "process_id",
    "process_start_time",
    "boot_generation",
    "provider",
    "model",
    "provenance",
    "identity_source",
)

# Import identity of the identity authority (design Leaf 13, step 7):
# the existing ``phase3/identity.build_identity()`` contract.  The
# module is loaded lazily at first use so this leaf stays importable
# exactly like every other leaf (direct file execution, no package
# context, no ``sys.path`` requirement at import time).
_IDENTITY_MODULE_NAME = "task_framework_phase3_identity"
_IDENTITY_MODULE_PATH = Path(__file__).resolve().parent / "identity.py"

# Leaf 15 owns the single-member ``READBACK_MISMATCH`` reason-code family
# (design §2, reason-code ownership rule): any read error, malformed
# facts, missing object, digest mismatch, JSON round-trip mismatch,
# source mutation, link mismatch, missing binding, or removed input
# during readback verification.  No other leaf defines or emits this
# code, and this leaf defines no other reason-code family at all.
READBACK_MISMATCH = "READBACK_MISMATCH"

_READBACK_FAILURE_CODES: frozenset[str] = frozenset((READBACK_MISMATCH,))

# Closed top-level key set of the ``SnapshotFacts`` record this leaf
# consumes (design Leaf 15): the closed record produced by Leaf 14.  A
# mapping with any other key set is malformed facts and refuses before
# any filesystem access.
_SNAPSHOT_FACTS_KEYS: frozenset[str] = frozenset(
    (
        "generation_rel",
        "manifest",
        "path_map",
        "captured_files",
        "relocated_links",
        "manifest_file_entries",
        "manifest_symlink_entries",
        "path_map_bindings",
        "input_rel",
        "input_present",
    )
)

# Closed key set of each authority-file summary inside ``facts``: the
# three-key ``{"relative_path", "digest", "record"}`` form Leaf 14
# carries verbatim from the Leaf 10 serialization result.
_AUTHORITY_FACT_KEYS: frozenset[str] = frozenset(
    ("relative_path", "digest", "record")
)

# Closed ``ReadbackReport`` key set (design Leaf 15): exactly the nine
# predicate booleans plus ``ok``, which is exactly their conjunction.
_READBACK_PREDICATE_KEYS: tuple[str, ...] = (
    "manifest_digest_verified",
    "manifest_roundtrip_verified",
    "path_map_digest_verified",
    "path_map_roundtrip_verified",
    "captured_files_verified",
    "source_files_unchanged",
    "symlink_objects_verified",
    "path_map_coherent",
    "input_retained_in_place",
    "ok",
)

# Leaf 14 owns the single-member ``SOURCE_CAPTURE_*`` reason-code family
# (design §2, reason-code ownership rule): one mid-write abort code for a
# failure during stages D–F (bounded write, entry construction,
# serialization, or readback) after generation allocation.  Every
# pre-generation refusal — ``ROOT_*``, ``SPEC_*``/``PATH_ESCAPE``,
# ``SECRET_*``, ``INPUT_*``, ``SOURCE_*`` or ``PREFLIGHT_*`` — propagates
# its owning leaf's code verbatim and is never translated into this
# family.  No other reason-code family is defined or emitted here.
SOURCE_CAPTURE_ABORTED = "SOURCE_CAPTURE_ABORTED"

_SOURCE_CAPTURE_FAILURE_CODES: frozenset[str] = frozenset(
    (SOURCE_CAPTURE_ABORTED,)
)

# Closed result schema identity (design Leaf 14, the audited Step 02A
# public result contract preserved verbatim): the closed
# ``legacy-upgrade-source-capture-result`` v1 record every caller of the
# one public orchestration consumes.
_RESULT_SCHEMA = "legacy-upgrade-source-capture-result"
_RESULT_VERSION = "v1"

# Success code of the closed result (design Leaf 14): the single success
# member of the result's ``code`` field.  It is result data, not a
# refusal code, and stays in the audited public contract.
_SOURCE_CAPTURED = "SOURCE_CAPTURED"

# Fixed manifest schema literals (design Leaf 14 / Step 01 schema
# ``source-manifest.json`` v2 and ``path-map.json`` v2): the two
# authority-record identities and versions, plus the fixed
# upgrade-kind marker of the ``generation`` block.
_MANIFEST_SCHEMA = "task-framework/legacy-upgrade-source-manifest"
_MANIFEST_VERSION = "2"
_PATH_MAP_SCHEMA = "task-framework/legacy-upgrade-path-map"
_PATH_MAP_VERSION = "2"
_UPGRADE_KIND = "legacy-task-rebuild-in-place"

# Fixed manifest field literals preserved verbatim from the audited
# Step 02A candidate (design Leaf 14): the subtask inventory reference
# is a hardcoded schema string deferred to the controller design
# (design §6 item 5 — Leaf 14 records it verbatim and performs no
# subtask discovery), and the path-map reference names the sibling
# authority file (Leaf 10's closed file name).
_SUBTASK_INVENTORY_REF = "subtask-inventory.json"

# Exit-code literals of the closed result contract (design Leaf 14):
# success is ``0`` and every refusal is a non-success exit.
_EXIT_SUCCESS = 0
_EXIT_FAILURE = 1


def _under_excluded_prefix(normalized: str) -> bool:
    """True when ``normalized`` is an excluded top-level path or under it."""
    parts = normalized.split("/")
    return any(parts and parts[0] == prefix for prefix in _EXCLUDED_PREFIXES)


def _failure(
    code: str,
    message: str,
    context: dict[str, Any] | None = None,
) -> Failure:
    """Build the one closed ``Failure`` dict shape used by every leaf."""
    return {"code": code, "message": message, "context": context}


def normalize_relative_path(value: Any) -> str | None:
    """Return ``value`` normalized to a task-root-relative POSIX path.

    Accepted input: a non-empty ``str`` that is not absolute, contains no
    NUL byte, and has no ``..`` path component.  ``.`` components are
    dropped and duplicate/trailing separators are collapsed into a
    canonical ``/``-joined relative path (``"./a//b.md"`` -> ``"a/b.md"``).

    Refused input returns ``None``: non-``str`` values, empty or
    whitespace-only strings, NUL-containing strings, absolute paths, any
    path containing a ``..`` component, paths made only of ``.``
    components, and anything that cannot yield a non-empty relative POSIX
    path.

    The function is pure: it performs no filesystem access of any kind (no
    stat, lstat, resolve, exists, open, readlink, or mkdir), so ``None`` is
    the complete refusal signal.  Per the source-capture design's
    reason-code ownership rule, the only reason code a caller may emit for
    a ``None`` return is ``PATH_ESCAPE`` with the raw offending value in
    the message.
    """
    if not isinstance(value, str):
        return None
    if not value.strip():
        return None
    if _NUL in value:
        return None
    parsed = PurePosixPath(value)
    if parsed.is_absolute():
        return None
    parts = parsed.parts
    if not parts:
        # "." / "./" / "./." style dot-only input collapses to nothing.
        return None
    if any(part == ".." for part in parts):
        return None
    normalized = "/".join(parts)
    if not normalized:
        # Defensive: never hand back an empty relative path.
        return None
    return normalized


def resolve_authorized_task_root(
    task_root: str | Path,
    authorized_roots: Sequence[str | Path],
) -> tuple[Path | None, Failure | None]:
    """Resolve ``task_root`` against an explicit authorized-root allowlist.

    The check order is fail-closed:

    1. ``authorized_roots`` must be a non-empty sequence of path values.
       An empty, scalar, or otherwise unusable allowlist refuses with
       ``ROOT_AUTHORIZATION_MISSING``; it never means unrestricted access
       (Step 02A correction, design §6).
    2. ``task_root`` is lstat-verified: it must exist (``ROOT_MISSING``),
       be inspectable (``ROOT_UNREADABLE`` on permission or resolution
       errors), and be a real directory rather than a symlink
       (``ROOT_IS_SYMLINK`` / ``ROOT_NOT_DIRECTORY``).  Non-path-like
       ``task_root`` values are refused as ``ROOT_MISSING``: they can
       never name an existing root.
    3. No ancestor of the task root may be a symlink.  Every ancestor is
       checked with lstat; links are never followed
       (``ROOT_SYMLINK_ANCESTOR``).
    4. At least one authorized root must itself exist as a real,
       non-symlink directory.  Unusable entries (missing, unreadable,
       symlinked, non-directory, non-path-like) are skipped; an allowlist
       with no usable entry left refuses with ``ROOT_AUTHORIZATION_MISSING``.
    5. The task root must be equal to or inside a usable authorized root
       (``ROOT_OUTSIDE_AUTHORIZED`` otherwise).

    On success the returned path is absolute and textually normalized
    (``os.path.abspath``).  Symlinked path components are never resolved
    through; they are refused instead.  The function is strictly
    read-only: it performs only ``lstat`` probes plus pure path-string
    normalization, and never inspects source files, scans input paths,
    creates a generation directory, or writes anything.

    Returns ``(abs_root, None)`` on success, or ``(None, Failure)`` with
    a ``ROOT_*`` code on refusal.
    """
    # 1. The authorization boundary is explicit, non-empty, and a sequence.
    if authorized_roots is None or isinstance(authorized_roots, (str, bytes)):
        return None, _failure(
            ROOT_AUTHORIZATION_MISSING,
            "authorized_roots must be a non-empty sequence of path values",
        )
    try:
        root_values = list(authorized_roots)
    except TypeError:
        return None, _failure(
            ROOT_AUTHORIZATION_MISSING,
            "authorized_roots must be an iterable of path values",
        )
    if not root_values:
        return None, _failure(
            ROOT_AUTHORIZATION_MISSING,
            "authorized_roots is empty; an empty allowlist never means"
            " unrestricted access",
        )

    # 2. Root lstat: exists, inspectable, real directory, not a symlink.
    try:
        abs_task = Path(os.path.abspath(task_root))
    except (TypeError, ValueError):
        return None, _failure(
            ROOT_MISSING,
            "task_root is not a usable path value",
        )
    try:
        task_mode = os.lstat(abs_task).st_mode
    except FileNotFoundError:
        return None, _failure(
            ROOT_MISSING,
            "task_root does not exist",
            {"task_root": str(abs_task)},
        )
    except NotADirectoryError:
        return None, _failure(
            ROOT_NOT_DIRECTORY,
            "a component of task_root is not a directory",
            {"task_root": str(abs_task)},
        )
    except (OSError, ValueError):
        return None, _failure(
            ROOT_UNREADABLE,
            "task_root cannot be inspected",
            {"task_root": str(abs_task)},
        )
    if stat.S_ISLNK(task_mode):
        return None, _failure(
            ROOT_IS_SYMLINK,
            "task_root is a symlink; symlinked roots are refused",
            {"task_root": str(abs_task)},
        )
    if not stat.S_ISDIR(task_mode):
        return None, _failure(
            ROOT_NOT_DIRECTORY,
            "task_root is not a directory",
            {"task_root": str(abs_task)},
        )

    # 3. Symlink-ancestor refusal (lstat only; links are never followed).
    ancestor = abs_task.parent
    while True:
        try:
            ancestor_mode = os.lstat(ancestor).st_mode
        except (OSError, ValueError):
            return None, _failure(
                ROOT_UNREADABLE,
                "an ancestor of task_root cannot be inspected",
                {"task_root": str(abs_task), "ancestor": str(ancestor)},
            )
        if stat.S_ISLNK(ancestor_mode):
            return None, _failure(
                ROOT_SYMLINK_ANCESTOR,
                "an ancestor of task_root is a symlink",
                {"task_root": str(abs_task), "ancestor": str(ancestor)},
            )
        if ancestor.parent == ancestor:
            break
        ancestor = ancestor.parent

    # 4. Usable authorized roots: existing, real, non-symlink directories.
    usable: list[Path] = []
    for value in root_values:
        try:
            candidate = Path(os.path.abspath(value))
            candidate_mode = os.lstat(candidate).st_mode
        except (OSError, TypeError, ValueError):
            continue
        if stat.S_ISLNK(candidate_mode):
            continue
        if not stat.S_ISDIR(candidate_mode):
            continue
        usable.append(candidate)
    if not usable:
        return None, _failure(
            ROOT_AUTHORIZATION_MISSING,
            "no authorized root is a usable real non-symlink directory",
            {"authorized_roots": [str(value) for value in root_values]},
        )

    # 5. Containment in at least one usable authorized root.
    for authorized in usable:
        if abs_task == authorized or authorized in abs_task.parents:
            return abs_task, None
    return None, _failure(
        ROOT_OUTSIDE_AUTHORIZED,
        "task_root is not inside any usable authorized root",
        {
            "task_root": str(abs_task),
            "authorized_roots": [str(path) for path in usable],
        },
    )


def validate_source_spec(
    source_files: Sequence[str | Mapping[str, Any]],
) -> tuple[list[SourceSpec] | None, Failure | None]:
    """Validate the caller-supplied source list into closed ``SourceSpec`` records.

    Each entry is either:

    * a plain ``str`` path (category defaults to ``task-document``); or
    * a mapping with ``path`` (required), ``category`` (optional),
      ``reason`` (optional ``str``), and ``secret_like`` (optional
      ``bool``).  Unknown keys are refused: the input contract is closed
      and nothing is silently copied or ignored.

    For every accepted entry the path is normalized through Leaf 01's
    ``normalize_relative_path`` (never by hand), the category is checked
    against the closed allowlist, and a brand-new ``SourceSpec`` dict is
    built with exactly the four closed keys.  Input order is preserved and
    the caller's mappings are never mutated.

    Refusals all return ``(None, Failure)`` — never a partial list — with
    ``INVALID_SOURCE_SPEC`` for:

    * a non-string, non-mapping entry;
    * a mapping without (or with a non-string) ``path``;
    * an unknown ``category``;
    * a non-string ``reason``;
    * a non-bool ``secret_like``;
    * an unknown mapping key;
    * a duplicate normalized path;
    * a path equal to ``input`` or under ``input/``;
    * a path equal to ``upgrade-source`` or under ``upgrade-source/``.

    When ``normalize_relative_path`` itself refuses (absolute path, ``..``
    component, NUL, empty, non-string), Leaf 01's documented
    ``PATH_ESCAPE`` refusal is propagated unchanged — never renamed to
    ``INVALID_SOURCE_SPEC``.

    The function is pure: no stat, lstat, resolve, open, read, digest, or
    any other filesystem access, and no secret classification (an explicit
    ``secret_like`` override is copied verbatim and that is all).
    """
    if source_files is None or isinstance(source_files, (str, bytes, Mapping)):
        return None, _failure(
            INVALID_SOURCE_SPEC,
            "source_files must be a sequence of str or mapping entries",
        )
    try:
        entries = list(source_files)
    except TypeError:
        return None, _failure(
            INVALID_SOURCE_SPEC,
            "source_files must be an iterable of str or mapping entries",
        )

    specs: list[SourceSpec] = []
    seen_paths: set[str] = set()
    for index, entry in enumerate(entries):
        if isinstance(entry, str):
            raw_path: Any = entry
            category: str = _DEFAULT_SOURCE_CATEGORY
            reason: Any = None
            secret_like: Any = None
        elif isinstance(entry, Mapping):
            keys = set(entry.keys())
            unknown = keys - _SOURCE_SPEC_KEYS
            if unknown:
                return None, _failure(
                    INVALID_SOURCE_SPEC,
                    "source spec contains unknown keys",
                    {
                        "index": index,
                        "unknown_keys": sorted(unknown),
                        "allowed_keys": sorted(_SOURCE_SPEC_KEYS),
                    },
                )
            if "path" not in keys:
                return None, _failure(
                    INVALID_SOURCE_SPEC,
                    "source spec mapping requires a path",
                    {"index": index},
                )
            raw_path = entry["path"]
            if "category" in keys:
                category = entry["category"]
                if not isinstance(category, str) or not category:
                    return None, _failure(
                        INVALID_SOURCE_SPEC,
                        "source spec category must be a non-empty string",
                        {"index": index, "category": category},
                    )
                if category not in _SOURCE_CATEGORIES:
                    return None, _failure(
                        INVALID_SOURCE_SPEC,
                        "source spec category is not in the allowlist",
                        {
                            "index": index,
                            "category": category,
                            "allowed_categories": sorted(_SOURCE_CATEGORIES),
                        },
                    )
            else:
                category = _DEFAULT_SOURCE_CATEGORY
            reason = entry.get("reason")
            if "reason" in keys and not isinstance(reason, str):
                return None, _failure(
                    INVALID_SOURCE_SPEC,
                    "source spec reason must be a string",
                    {"index": index, "reason": reason},
                )
            secret_like = entry.get("secret_like")
            if "secret_like" in keys and not isinstance(secret_like, bool):
                return None, _failure(
                    INVALID_SOURCE_SPEC,
                    "source spec secret_like must be a bool",
                    {"index": index, "secret_like": secret_like},
                )
        else:
            return None, _failure(
                INVALID_SOURCE_SPEC,
                "source entry must be a str or a mapping",
                {"index": index, "entry_type": type(entry).__name__},
            )

        # Path normalization is owned by Leaf 01 and used exactly as-is.
        normalized = normalize_relative_path(raw_path)
        if normalized is None:
            # Leaf 01 refusal: propagate PATH_ESCAPE unchanged (design
            # Leaf 03, reason-code ownership rule).
            return None, _failure(
                _PATH_ESCAPE,
                "source path is not a safe task-root-relative path",
                {"index": index, "path": raw_path},
            )
        if normalized in seen_paths:
            return None, _failure(
                INVALID_SOURCE_SPEC,
                "duplicate normalized source path",
                {"index": index, "path": normalized},
            )
        if _under_excluded_prefix(normalized):
            return None, _failure(
                INVALID_SOURCE_SPEC,
                "source path is inside a reserved capture-excluded area",
                {
                    "index": index,
                    "path": normalized,
                    "excluded": list(_EXCLUDED_PREFIXES),
                },
            )

        seen_paths.add(normalized)
        specs.append(
            {
                "path": normalized,
                "category": category,
                "reason": reason,
                "secret_like": secret_like,
            }
        )
    return specs, None


def _secret_like_record(markers: tuple[str, ...]) -> dict[str, Any]:
    """Build the one closed secret-like classification record (Leaf 04)."""
    return {
        "secret_like": True,
        "markers": markers,
        "refusal": _failure(
            SECRET_REDACTED,
            "secret-like source excluded from capture; its value is never"
            " read or recorded",
            {"marker": _REDACTED_MARKER},
        ),
    }


def classify_secret_like_source(
    relative_path: str,
    *,
    override: bool | None = None,
) -> dict[str, Any]:
    """Classify one already-normalized relative path as secret-like by name only.

    ``relative_path`` is a task-root-relative POSIX path already normalized
    by Leaf 01's ``normalize_relative_path``.  This function never
    re-normalizes, validates, or inspects it: no path policy, no
    ``input/`` special-casing, no source-spec logic, no root authorization.

    ``override`` precedence is exact and evaluated before any name work:

    * ``override is True``  -> ``secret_like`` is ``True`` even for a
      plain name;
    * ``override is False`` -> ``secret_like`` is ``False`` even when the
      name is ``.env``-family or contains a marker;
    * ``override is None``  -> classification is by lowercased basename.

    Name heuristic (design Leaf 04): the lowercased basename is
    secret-like when it is an ``.env``-family name — exactly ``.env``, any
    dotenv variant starting with ``.env`` (``.env.local``,
    ``.env.production``), or any basename ending in ``.env``
    (``prod.env``) — or when it contains one of the closed
    ``_SECRET_NAME_MARKERS`` substrings.  Matching is case-insensitive
    and applies to the basename only; nothing else about the path is
    examined and no marker outside the closed list is ever considered.

    Returns exactly one closed record — a dict, never a tuple:

    * not secret-like::

        {"secret_like": False, "markers": (), "refusal": None}

    * secret-like::

        {"secret_like": True, "markers": <matched markers>, "refusal": Failure}

      where ``markers`` is the stable tuple of closed-list markers found
      in the lowercased basename, in closed-list order (``()`` when the
      ``.env`` name rule or an explicit ``override is True`` decided), and
      ``refusal`` is the closed ``Failure`` shape with code
      ``SECRET_REDACTED`` and context ``{"marker": "[REDACTED]"}``.

    The function is strictly name-only: it performs no open, lstat, stat,
    resolve, read, hash, or digest of any kind.  No secret value, path
    content, file byte, or digest ever enters the record — only the
    ``[REDACTED]`` marker and non-secret classification metadata.
    """
    # 1. Explicit override precedence (design Leaf 04).  Exact bool
    #    identity: only real True/False booleans override, never truthy
    #    lookalikes, and False refuses even marker and .env names.
    if override is False:
        return {"secret_like": False, "markers": (), "refusal": None}

    # 2. Name-only heuristic on the lowercased basename.  The input is
    #    already normalized, so the final component is the basename and
    #    no filesystem or path-policy work is needed.  The .env family is
    #    fail-closed: ``.env`` itself, any dotenv variant whose name
    #    starts with ``.env`` (``.env.local``), and any name ending in
    #    ``.env`` (``prod.env``).
    lowered = relative_path.rsplit("/", 1)[-1].lower()
    markers = tuple(
        marker for marker in _SECRET_NAME_MARKERS if marker in lowered
    )
    env_named = lowered.startswith(".env") or lowered.endswith(".env")
    if override is True or env_named or markers:
        return _secret_like_record(markers)
    return {"secret_like": False, "markers": (), "refusal": None}


def _real_directory(path: Path) -> bool:
    """lstat-only readback: ``path`` is a real directory, not a symlink."""
    try:
        mode = os.lstat(path).st_mode
    except (OSError, ValueError):
        return False
    return stat.S_ISDIR(mode) and not stat.S_ISLNK(mode)


def allocate_generation_directory(
    abs_root: Path,
    moment: datetime,
) -> tuple[dict[str, Any] | None, Failure | None]:
    """Allocate exactly one collision-safe generation directory.

    The target parent is exactly ``abs_root / "upgrade-source"``,
    created when absent.  The candidate generation name is derived from
    ``moment.strftime("%Y%m%d-%H%M%S")``; a naive ``moment`` is localized
    via ``.astimezone()`` exactly as the design specifies (no separate
    timezone policy is invented).  When the base name is already taken,
    the next free suffix ``-1``, ``-2``, … is tried instead — the first
    free candidate wins and no attempt is ever retried.

    Creation uses plain ``os.mkdir`` so each candidate is a single
    atomic no-overwrite syscall: an existing name raises
    ``FileExistsError`` (the collision signal) instead of clobbering
    anything, so existing generations and their contents stay
    byte-for-byte unchanged.  Allocation is strictly append-only; this
    function never prunes, rewrites, deletes, or overwrites a
    generation.

    After a successful mkdir both directories are read back with lstat:
    the parent and the created generation directory must be real
    directories, not symlinks.  On any mkdir ``OSError``, a missing
    parent, a symlinked or non-directory parent, a ``moment`` that
    cannot yield a timestamp, or collision-suffix exhaustion after
    1000 candidate attempts, the function returns
    ``(None, Failure)`` with the single ``GENERATION_CREATE_FAILED``
    code and no success record — and nothing it created is rolled back
    into a deletion.

    On success the returned record is exactly:

    .. code-block:: python

        {
            "generation_id": "YYYYMMDD-HHMMSS[-<n>]",  # str
            "directory": Path,                          # created dir
            "generation_rel": "upgrade-source/<id>",    # str
            "collision_suffix": "-1" | None,            # str | None
        }

    The write boundary is closed: exactly ``upgrade-source/`` (if
    absent) and one generation directory may be created — never files,
    category subdirectories, manifests, symlinks, events, receipts,
    projections, or a timestamp written into any file.
    """
    # 1. Localize a naive moment exactly as the design specifies.
    timestamp: Any = None
    try:
        if moment.tzinfo is None:
            moment = moment.astimezone()
        timestamp = moment.strftime("%Y%m%d-%H%M%S")
    except (AttributeError, ValueError, OverflowError, OSError):
        return None, _failure(
            GENERATION_CREATE_FAILED,
            "moment cannot be converted to a generation timestamp",
            {"moment_type": type(moment).__name__},
        )
    if not timestamp or len(timestamp) != 15 or "-" not in timestamp:
        return None, _failure(
            GENERATION_CREATE_FAILED,
            "moment did not yield a YYYYMMDD-HHMMSS timestamp",
            {"timestamp": timestamp if isinstance(timestamp, str) else None},
        )

    # 2. The target parent is exactly abs_root / "upgrade-source".
    try:
        root = Path(os.fspath(abs_root))
    except (TypeError, ValueError):
        return None, _failure(
            GENERATION_CREATE_FAILED,
            "abs_root is not a usable path value",
            {"abs_root_type": type(abs_root).__name__},
        )
    parent = root / _GENERATION_PARENT_NAME

    # 3. Create the parent when absent, fail-closed otherwise.  This is
    #    the first permitted envelope write (design Leaf 05).  Plain
    #    os.mkdir is a single atomic no-overwrite syscall: an existing
    #    parent raises FileExistsError instead of clobbering anything.
    try:
        os.mkdir(parent)
    except FileNotFoundError:
        return None, _failure(
            GENERATION_CREATE_FAILED,
            "upgrade-source parent could not be created: missing ancestor",
            {"parent": str(parent)},
        )
    except OSError:
        # Exists (real directory, symlink, or file) or unwritable.
        if not _real_directory(parent):
            return None, _failure(
                GENERATION_CREATE_FAILED,
                "upgrade-source exists but is not a real directory",
                {"parent": str(parent)},
            )
    # Readback: the parent must be a real directory, never a symlink.
    if not _real_directory(parent):
        return None, _failure(
            GENERATION_CREATE_FAILED,
            "upgrade-source failed the real-directory readback",
            {"parent": str(parent)},
        )

    # 4. Append-only, atomic no-overwrite candidate allocation.  Each
    #    os.mkdir is a single no-overwrite syscall; FileExistsError is
    #    the collision signal and never an overwrite.  Existing names
    #    and their contents are untouched.
    suffixes: list[str | None] = [None] + [
        f"-{n}" for n in range(1, _MAX_GENERATION_ATTEMPTS)
    ]
    for suffix in suffixes:
        generation_id = timestamp if suffix is None else f"{timestamp}{suffix}"
        candidate = parent / generation_id
        try:
            os.mkdir(candidate)
        except FileExistsError:
            continue
        except OSError:
            return None, _failure(
                GENERATION_CREATE_FAILED,
                "generation directory could not be created",
                {"candidate": str(candidate)},
            )
        # Readback: real directory, not a symlink (lstat only).
        if not _real_directory(candidate):
            return None, _failure(
                GENERATION_CREATE_FAILED,
                "generation directory failed the real-directory readback",
                {"candidate": str(candidate)},
            )
        return (
            {
                "generation_id": generation_id,
                "directory": candidate,
                "generation_rel": f"{_GENERATION_PARENT_NAME}/{generation_id}",
                "collision_suffix": suffix,
            },
            None,
        )

    # 5. Collision-suffix exhaustion after 1000 candidate attempts.
    return None, _failure(
        GENERATION_CREATE_FAILED,
        "no free generation name after 1000 candidate attempts",
        {"base_timestamp": timestamp},
    )


class _InputScanError(Exception):
    """Private, closed exception for one failed inventory probe (Leaf 06).

    Raised only by ``_scan_input_entries`` when a ``scandir``, ``lstat``,
    ``readlink``, or permitted digest-read ``OSError`` interrupts the
    walk.  It carries the offending ``path`` and the ``original`` OSError
    so the public wrapper can convert it into exactly one
    ``INPUT_UNREADABLE`` failure with no partial inventory result.  It is
    never part of any public return shape and no other exception family
    exists in this leaf.
    """

    def __init__(self, path: Path, original: OSError) -> None:
        super().__init__(f"input inventory failed at {path}: {original}")
        self.path = path
        self.original = original


def _digest_regular_file(path: Path) -> str:
    """Stream SHA-256 of one regular source file (read-only, Leaf 06).

    Digest bytes come only from the regular source file itself, read in
    chunks; the digest is never written anywhere.  The caller is
    responsible for the ``digests_enabled`` and non-secret gating.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_DIGEST_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _scan_input_entries(
    directory: Path,
    prefix: str,
    *,
    digests_enabled: bool,
) -> list[dict[str, Any]]:
    """Private recursive no-follow scanner for ``scan_input_lstat``.

    Walks ``directory`` with ``os.scandir`` and lstat-only semantics,
    emitting one closed entry record per filesystem name:

    * regular non-secret — ``{"path", "file_type": "regular", "size",
      "digest"?, "digest_allowed"}``;
    * regular secret-like (Leaf 04 name-only classification) —
      ``{"path", "file_type": "regular", "size", "secret_like": True,
      "content_recorded": False, "note", "digest_allowed": False}`` with
      no ``digest`` key and no content or secret value anywhere;
    * symlink — ``{"path", "file_type": "symlink", "link_text",
      "link_kind", "size", "followed": False, "target_resolved": None}``;
    * directory — ``{"path", "file_type": "directory", "size"}``;
    * anything else — ``{"path", "file_type": "other", "size"}``.

    ``path`` is ``prefix`` + the entry name joined by ``/``; real
    directories recurse with the extended prefix, symlinked directories
    never do.  Only the entries of one directory level are sorted by
    path here; the public wrapper sorts the final flattened list.

    Any ``scandir``, ``lstat``, ``readlink``, or digest-read ``OSError``
    raises the closed private ``_InputScanError(path, original)`` so the
    public wrapper can fail closed with ``INPUT_UNREADABLE`` and no
    partial result.  Nothing is ever written, copied, renamed, or
    followed.
    """
    entries: list[dict[str, Any]] = []
    try:
        iterator = os.scandir(directory)
        with iterator:
            dir_entries = list(iterator)
    except OSError as original:
        raise _InputScanError(directory, original) from original

    for dir_entry in dir_entries:
        name = dir_entry.name
        rel_path = f"{prefix}/{name}" if prefix else name
        entry_path = directory / name
        # Explicit os.lstat per entry (never DirEntry.stat, never
        # follow_symlinks=True): the probe stays at the lstat level and
        # failures surface through the closed private error.
        try:
            info = os.lstat(entry_path)
        except OSError as original:
            raise _InputScanError(entry_path, original) from original
        mode = info.st_mode

        if stat.S_ISLNK(mode):
            try:
                link_text = os.readlink(entry_path)
            except OSError as original:
                raise _InputScanError(entry_path, original) from original
            entries.append(
                {
                    "path": rel_path,
                    "file_type": "symlink",
                    "link_text": link_text,
                    "link_kind": (
                        "absolute" if link_text.startswith("/") else "relative"
                    ),
                    "size": info.st_size,
                    "followed": False,
                    "target_resolved": None,
                }
            )
            continue

        if stat.S_ISDIR(mode):
            entries.append(
                {"path": rel_path, "file_type": "directory", "size": info.st_size}
            )
            entries.extend(
                _scan_input_entries(
                    entry_path, rel_path, digests_enabled=digests_enabled
                )
            )
            continue

        if stat.S_ISREG(mode):
            record = classify_secret_like_source(rel_path)
            if record["secret_like"]:
                entries.append(
                    {
                        "path": rel_path,
                        "file_type": "regular",
                        "size": info.st_size,
                        "secret_like": True,
                        "content_recorded": False,
                        "note": _SECRET_LIKE_SCAN_NOTE,
                        "digest_allowed": False,
                    }
                )
                continue
            if digests_enabled:
                try:
                    digest = _digest_regular_file(entry_path)
                except OSError as original:
                    raise _InputScanError(entry_path, original) from original
                entries.append(
                    {
                        "path": rel_path,
                        "file_type": "regular",
                        "size": info.st_size,
                        "digest": digest,
                        "digest_allowed": True,
                    }
                )
            else:
                entries.append(
                    {
                        "path": rel_path,
                        "file_type": "regular",
                        "size": info.st_size,
                        "digest_allowed": False,
                    }
                )
            continue

        entries.append(
            {"path": rel_path, "file_type": "other", "size": info.st_size}
        )

    entries.sort(key=lambda entry: entry["path"])
    return entries


def scan_input_lstat(
    abs_root: Path,
    input_rel: str,
    *,
    digests_enabled: bool = True,
) -> tuple[dict[str, Any] | None, Failure | None, bool]:
    """Build the lstat-only, no-follow inventory of ``<abs_root>/<input_rel>``.

    The input directory is located through exactly one ``lstat`` probe;
    it is never resolved, followed, or opened for writing.  A missing
    input directory is not an error: the result is the empty inventory
    record with ``input_present=False``::

        ({"retained_in_place": True, "no_input_content_copied": True,
          "lstat_entries": []}, None, False)

    On success the inventory record is exactly::

        {"retained_in_place": True, "no_input_content_copied": True,
         "lstat_entries": [...]}

    where every entry is one closed record produced by the inseparable
    private recursive scanner ``_scan_input_entries`` and the final list
    is sorted by ``path`` (each entry's ``path`` is relative to
    ``input_rel``).  A symlinked input root is refused with
    ``INPUT_UNREADABLE`` rather than followed; a non-directory input
    root is likewise refused rather than inventoried.

    Any ``scandir``, ``lstat``, ``readlink``, or permitted digest-read
    ``OSError`` during the walk — surfaced through the private closed
    ``_InputScanError`` — converts into exactly one
    ``INPUT_UNREADABLE`` failure with ``None`` inventory and no partial
    result.

    The write boundary is none: the input tree stays in place and is
    never copied, renamed, chmodded, utimed, unlinked, or written; no
    generation, manifest, source capture, event, receipt, or projection
    is touched.
    """
    try:
        root = Path(os.fspath(abs_root))
    except (TypeError, ValueError):
        return None, _failure(
            INPUT_UNREADABLE,
            "abs_root is not a usable path value",
            {"abs_root_type": type(abs_root).__name__},
        ), False

    input_path = root / input_rel
    try:
        root_mode = os.lstat(input_path).st_mode
    except FileNotFoundError:
        return (
            {
                "retained_in_place": True,
                "no_input_content_copied": True,
                "lstat_entries": [],
            },
            None,
            False,
        )
    except (OSError, ValueError) as original:
        return None, _failure(
            INPUT_UNREADABLE,
            "input directory cannot be inspected",
            {"input_rel": input_rel, "reason": str(original)},
        ), True

    if stat.S_ISLNK(root_mode):
        return None, _failure(
            INPUT_UNREADABLE,
            "input directory is a symlink; symlinks are never followed",
            {"input_rel": input_rel},
        ), True
    if not stat.S_ISDIR(root_mode):
        return None, _failure(
            INPUT_UNREADABLE,
            "input path is not a directory",
            {"input_rel": input_rel},
        ), True

    try:
        entries = _scan_input_entries(input_path, input_rel, digests_enabled=digests_enabled)
    except _InputScanError as scan_error:
        return None, _failure(
            INPUT_UNREADABLE,
            "input inventory could not be completed",
            {
                "input_rel": input_rel,
                "path": str(scan_error.path),
                "reason": str(scan_error.original),
            },
        ), True

    entries.sort(key=lambda entry: entry["path"])
    return (
        {
            "retained_in_place": True,
            "no_input_content_copied": True,
            "lstat_entries": entries,
        },
        None,
        True,
    )


def precheck_regular_source(
    abs_root: Path,
    spec: SourceSpec,
) -> tuple[str | None, Failure | None]:
    """Precheck exactly one validated source spec for capture readiness.

    The source path is exactly ``abs_root / spec["path"]`` — never
    resolved, never followed.  Semantics are strictly lstat/no-follow:

    * ``("regular", None)`` — only when the source path exists, every
      non-final path component is an existing non-symlink directory,
      the final lstat mode is a regular file, and
      ``os.access(source_path, os.R_OK)`` is true.
    * ``("symlink", None)`` — when the source path itself is a
      symlink.  This is a routing result for Leaf 11 relocation, not a
      refusal; the link text is never read here.
    * ``(None, Failure)`` — one closed refusal with exactly one
      ``SOURCE_*`` code:

      - ``SOURCE_MISSING`` — the final source does not exist;
      - ``SOURCE_UNREADABLE`` — an lstat or access probe failed with
        an ``OSError`` (permission or otherwise);
      - ``SOURCE_NOT_REGULAR`` — the final path exists but is a
        directory, FIFO, socket, device, or any other
        non-regular/non-symlink mode;
      - ``SOURCE_SYMLINK_ANCESTOR`` — a non-final path component is a
        symlink (or an ancestor is missing or not a directory).

    Ancestor components are checked one by one with lstat before the
    final component is inspected, so a routed or accepted source is
    reachable through real directories only.

    The write boundary is none: only ``lstat`` and
    ``os.access(R_OK)`` probes are performed.  No source byte is ever
    opened or read, no digest is computed, no link text is read, no
    symlink is relocated, and nothing is captured, generated, or
    written.  Path resolution operations that follow symlinks
    (``Path.resolve``, ``realpath``, ``stat``, ``Path.exists``) are
    never used.
    """
    # 0. ``abs_root`` must be a usable path value; a non-path root can
    #    never be probed, which fails closed as unreadable.
    try:
        root = Path(os.fspath(abs_root))
    except (TypeError, ValueError):
        return None, _failure(
            SOURCE_UNREADABLE,
            "abs_root is not a usable path value",
            {"abs_root_type": type(abs_root).__name__},
        )

    # The spec is already validated by Leaf 03; its path is a plain
    # normalized task-root-relative string.  Read it exactly once and
    # fail closed when it is not a usable relative path string.
    rel = spec.get("path") if isinstance(spec, Mapping) else None
    if not isinstance(rel, str) or not rel:
        return None, _failure(
            SOURCE_UNREADABLE,
            "source spec does not carry a usable relative path",
            {"path": rel if isinstance(rel, str) else None},
        )
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None, _failure(
            SOURCE_UNREADABLE,
            "source spec path is not a normalized relative path",
            {"path": rel},
        )

    # 1. Ancestor precheck (lstat, no follow): every non-final
    #    component must be an existing non-symlink directory.
    current = root
    for component in parts[:-1]:
        current = current / component
        try:
            component_mode = os.lstat(current).st_mode
        except FileNotFoundError:
            return None, _failure(
                SOURCE_MISSING,
                "a parent directory of the source does not exist",
                {"path": rel, "missing_parent": str(current)},
            )
        except (OSError, ValueError) as original:
            return None, _failure(
                SOURCE_UNREADABLE,
                "a parent directory of the source cannot be inspected",
                {
                    "path": rel,
                    "parent": str(current),
                    "reason": str(original),
                },
            )
        if stat.S_ISLNK(component_mode):
            return None, _failure(
                SOURCE_SYMLINK_ANCESTOR,
                "a parent component of the source path is a symlink",
                {"path": rel, "symlink_ancestor": str(current)},
            )
        if not stat.S_ISDIR(component_mode):
            return None, _failure(
                SOURCE_MISSING,
                "a parent component of the source path is not a directory",
                {"path": rel, "parent": str(current)},
            )

    # 2. Final lstat: exists, inspectable, and routed by mode.
    source_path = current / parts[-1]
    try:
        source_mode = os.lstat(source_path).st_mode
    except FileNotFoundError:
        return None, _failure(
            SOURCE_MISSING,
            "source does not exist",
            {"path": rel},
        )
    except (OSError, ValueError) as original:
        return None, _failure(
            SOURCE_UNREADABLE,
            "source cannot be inspected",
            {"path": rel, "reason": str(original)},
        )

    # 2a. A source symlink is a routing result, not a refusal.  The
    #     link text is never read here (Leaf 11 owns relocation).
    if stat.S_ISLNK(source_mode):
        return _SOURCE_ROUTE_SYMLINK, None

    # 2b. Anything that is neither regular nor a symlink refuses.
    if not stat.S_ISREG(source_mode):
        return None, _failure(
            SOURCE_NOT_REGULAR,
            "source is not a regular file",
            {
                "path": rel,
                "mode_type": stat.S_IFMT(source_mode),
            },
        )

    # 3. Readability probe (access, never open).  ``os.access`` can
    #    only raise for a non-path argument; guard it anyway so the
    #    failure stays closed.
    try:
        readable = os.access(source_path, os.R_OK)
    except (OSError, ValueError, TypeError) as original:
        return None, _failure(
            SOURCE_UNREADABLE,
            "source readability probe failed",
            {"path": rel, "reason": str(original)},
        )
    if not readable:
        return None, _failure(
            SOURCE_UNREADABLE,
            "source is not readable",
            {"path": rel},
        )
    return _SOURCE_ROUTE_REGULAR, None


def _safe_open_source_no_follow(path: Path) -> int:
    """Open exactly one regular source for reading without following symlinks.

    Where the platform supports ``O_NOFOLLOW`` the flag is used, so a
    symlinked final component fails at the ``open`` syscall itself
    (``ELOOP``).  On platforms without it, the fallback is
    lstat-before-open plus an fstat identity check on the opened
    descriptor: the pre-open lstat must be a regular file, the open
    must not fail, and the post-open ``fstat`` must be a regular file
    with the same ``st_dev``/``st_ino`` as the lstat — a source that
    changed from a regular file into a symlink (or anything else)
    between precheck and open therefore fails closed.

    Returns the open file descriptor.  Raises ``OSError`` on any
    refusal; the caller maps that to exactly one ``CAPTURE_WRITE_FAILED``
    failure.
    """
    if hasattr(os, "O_NOFOLLOW"):
        return os.open(path, _OPEN_READ_NOFOLLOW_FLAGS)

    pre = os.lstat(path)
    if not stat.S_ISREG(pre.st_mode):
        raise OSError(errno.ELOOP, "source is not a regular file", os.fspath(path))
    fd = os.open(path, _OPEN_READ_FLAGS)
    try:
        post = os.fstat(fd)
    except OSError:
        os.close(fd)
        raise
    if not stat.S_ISREG(post.st_mode) or (
        post.st_dev, post.st_ino
    ) != (pre.st_dev, pre.st_ino):
        os.close(fd)
        raise OSError(
            errno.ELOOP, "source changed between lstat and open", os.fspath(path)
        )
    return fd


def capture_regular_source_file(
    abs_root: Path,
    spec: SourceSpec,
    generation_rel: str,
) -> tuple[CapturedFile | None, Failure | None]:
    """Capture exactly one regular source file byte-preserving.

    The source path is exactly ``abs_root / spec["path"]`` and the
    stored path is exactly
    ``abs_root / generation_rel / <category-dir> / <stored-tail>``
    (category directory per the Step 01 schema envelope layout,
    stored tail = the source basename).  The stored relative path is
    returned as ``stored_rel`` and always remains under
    ``generation_rel``.

    Semantics, in order:

    * one safe no-follow source read (``O_NOFOLLOW`` where available,
      otherwise lstat-before-open plus fstat identity verification);
      the source is read once and its bytes are preserved exactly;
    * exactly one write: the stored file's parent directory is created
      with ``mkdir(parents=True, exist_ok=True)`` and the stored file
      itself is created with an atomic no-overwrite ``O_CREAT | O_EXCL``
      open — an existing stored file is never silently overwritten;
    * immediate readback: the stored bytes are digested and must equal
      the source digest and ``record["sha256"]``; the stored lstat must
      be a regular file; the source lstat after capture must still be
      regular with the same size and the same content digest as before
      capture;
    * the source is never moved, deleted, rewritten, or truncated, and
      nothing outside the one stored file and its parent directory is
      ever written (no manifests, path maps, symlinks, events,
      receipts, or projections).

    On success the record is exactly the closed six-key
    ``CapturedFile``::

        {"path": str, "category": str, "reason": str | None,
         "size": int, "sha256": str, "stored_rel": str}

    On refusal the return is ``(None, Failure)`` with exactly one of
    this leaf's two reason codes:

    * ``CAPTURE_WRITE_FAILED`` — an unusable ``abs_root``/``spec``/
      ``generation_rel``, an unsafe (symlink-raced or non-regular)
      source open, or any mkdir/open/read/write/readback-st open
      ``OSError``;
    * ``CAPTURE_DIGEST_MISMATCH`` — the stored-bytes digest differs
      from the source digest, or the post-capture source digest
      differs from its pre-capture digest.

    A failed capture never silently deletes or overwrites the partial
    stored file; where a stored path was attempted the failure context
    carries ``write_set`` listing exactly that ``stored_rel``.
    """
    # 0. ``abs_root`` must be a usable path value; a non-path root can
    #    never be read or written, which fails closed.
    try:
        root = Path(os.fspath(abs_root))
    except (TypeError, ValueError):
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "abs_root is not a usable path value",
            {"abs_root_type": type(abs_root).__name__},
        )

    # The spec is already validated and routed "regular" by Leaf 07;
    # its path is a plain normalized task-root-relative string.  Read
    # it exactly once and fail closed when unusable.
    if not isinstance(spec, Mapping):
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "source spec is not a mapping",
            {"spec_type": type(spec).__name__},
        )
    rel = spec.get("path")
    if not isinstance(rel, str) or not rel:
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "source spec does not carry a usable relative path",
            {"path": rel if isinstance(rel, str) else None},
        )
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "source spec path is not a normalized relative path",
            {"path": rel},
        )

    # ``generation_rel`` must be a usable normalized relative path that
    # the stored path can safely live under; the design routes this in
    # from Leaf 05 as e.g. "upgrade-source/20261202-024013".
    if not isinstance(generation_rel, str) or not generation_rel.strip():
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "generation_rel is not a usable relative path value",
            {"generation_rel_type": type(generation_rel).__name__},
        )
    gen_parts = generation_rel.strip().split("/")
    if any(
        part in ("", ".", "..") or part.startswith("\\")
        for part in gen_parts
    ):
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "generation_rel is not a normalized relative path",
            {"generation_rel": generation_rel},
        )

    # 1. Category directory: one closed mapping from the spec's
    #    (already allowlisted) category to its envelope directory name.
    category = spec.get("category")
    if not isinstance(category, str) or category not in _CATEGORY_DIRECTORY_NAMES:
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "source spec category has no category directory",
            {"category": category if isinstance(category, str) else None},
        )
    stored_tail = parts[-1]
    stored_rel = "/".join(
        gen_parts + [_CATEGORY_DIRECTORY_NAMES[category], stored_tail]
    )
    stored_abs = root / stored_rel

    # 2. Safe no-follow source read.  A source that cannot be inspected
    #    or is not a regular file fails closed with
    #    CAPTURE_WRITE_FAILED before any write happens (empty write
    #    set: no stored path was attempted).
    source_abs = root / rel
    try:
        pre_source_lstat = os.lstat(source_abs)
    except OSError as original:
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "source cannot be inspected",
            {"path": rel, "reason": str(original), "write_set": []},
        )
    if not stat.S_ISREG(pre_source_lstat.st_mode):
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "source is not a regular file",
            {
                "path": rel,
                "mode_type": stat.S_IFMT(pre_source_lstat.st_mode),
                "write_set": [],
            },
        )

    # 3. Safe no-follow source open.  A source that cannot be opened
    #    without following a symlink — e.g. a regular-to-symlink race
    #    between the precheck and this open — fails closed with
    #    CAPTURE_WRITE_FAILED before any directory or file is written.
    try:
        source_fd = _safe_open_source_no_follow(source_abs)
    except OSError as original:
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "source could not be opened without following a symlink",
            {"path": rel, "reason": str(original), "write_set": []},
        )

    # 4. The one permitted parent-directory write, then the one
    #    exclusive no-overwrite stored-file write.  Any mkdir/open/
    #    read/write OSError is CAPTURE_WRITE_FAILED; the partial
    #    stored file is left in place as evidence.
    try:
        try:
            stored_abs.parent.mkdir(parents=True, exist_ok=True)
            stored_fd = os.open(
                stored_abs,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
            )
            try:
                digest = hashlib.sha256()
                size = 0
                while True:
                    chunk = os.read(source_fd, _DIGEST_CHUNK_SIZE)
                    if not chunk:
                        break
                    digest.update(chunk)
                    size += len(chunk)
                    view = memoryview(chunk)
                    offset = 0
                    while offset < len(view):
                        offset += os.write(stored_fd, view[offset:])
            finally:
                os.close(stored_fd)
        finally:
            os.close(source_fd)
    except OSError as original:
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "stored file could not be written",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )
    source_digest = digest.hexdigest()

    # 5. Digest readback.  The stored bytes must be a regular file
    #    whose digest equals the source digest exactly.  A mismatch
    #    (including a simulated corrupted write) refuses with
    #    CAPTURE_DIGEST_MISMATCH and never deletes or overwrites the
    #    partial stored file.
    try:
        stored_lstat = os.lstat(stored_abs)
    except OSError as original:
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "stored file cannot be inspected after write",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )
    if not stat.S_ISREG(stored_lstat.st_mode):
        return None, _failure(
            CAPTURE_DIGEST_MISMATCH,
            "stored file is not a regular file",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "size": stored_lstat.st_size,
                "write_set": [stored_rel],
            },
        )
    stored_digest = _digest_regular_file(stored_abs)
    if stored_digest != source_digest:
        return None, _failure(
            CAPTURE_DIGEST_MISMATCH,
            "stored bytes digest does not equal the source digest",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "source_sha256": source_digest,
                "stored_sha256": stored_digest,
                "write_set": [stored_rel],
            },
        )

    # 6. Source-unchanged readback: the source lstat must still be a
    #    regular file of the same size, and its content digest must
    #    still equal the digest computed from the bytes this function
    #    read.  A source mutated concurrently therefore refuses with
    #    CAPTURE_DIGEST_MISMATCH rather than reporting success.
    try:
        post_source_lstat = os.lstat(source_abs)
    except OSError as original:
        return None, _failure(
            CAPTURE_DIGEST_MISMATCH,
            "source cannot be inspected after capture",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )
    if not stat.S_ISREG(post_source_lstat.st_mode) or (
        post_source_lstat.st_size != pre_source_lstat.st_size
    ):
        return None, _failure(
            CAPTURE_DIGEST_MISMATCH,
            "source changed during capture",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "write_set": [stored_rel],
            },
        )
    try:
        recheck_fd = _safe_open_source_no_follow(source_abs)
        try:
            recheck_digest = hashlib.sha256()
            while True:
                chunk = os.read(recheck_fd, _DIGEST_CHUNK_SIZE)
                if not chunk:
                    break
                recheck_digest.update(chunk)
        finally:
            os.close(recheck_fd)
    except OSError as original:
        return None, _failure(
            CAPTURE_WRITE_FAILED,
            "source cannot be re-opened after capture",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )
    post_source_digest = recheck_digest.hexdigest()
    if post_source_digest != source_digest:
        return None, _failure(
            CAPTURE_DIGEST_MISMATCH,
            "source digest changed during capture",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "write_set": [stored_rel],
            },
        )

    # 6. Closed success record: exactly the six CapturedFile keys.
    reason = spec.get("reason")
    return (
        {
            "path": rel,
            "category": category,
            "reason": reason if isinstance(reason, str) or reason is None else None,
            "size": size,
            "sha256": source_digest,
            "stored_rel": stored_rel,
        },
        None,
    )


def build_regular_manifest_entry(
    captured: CapturedFile,
    manifest_id: str,
    index: int,
) -> tuple[dict[str, Any] | None, Failure | None]:
    """Build one manifest ``files[]`` entry and its path-map binding.

    Input: one Leaf 08 ``CapturedFile`` record — exactly the closed
    six-key shape ``{"path": str, "category": str, "reason": str | None,
    "size": int, "sha256": str, "stored_rel": str}`` — a ``manifest_id``
    of the form ``sm-<8 lowercase hex digits>``, and a positive 1-based
    ``index``.  On success the return is exactly ``(entry, binding)``
    with the closed Step 01 schema shapes:

    * ``entry`` — ``files[]`` keys ``entry_id``
      (``f"{manifest_id}-f{index:03d}"``), ``category``,
      ``original_relative_path`` (= ``captured["path"]``),
      ``stored_relative_path`` (= ``captured["stored_rel"]``),
      ``file_type`` (exactly ``"regular"``), ``size``, ``sha256``,
      ``byte_preserving`` (exactly ``True``), ``migration_disposition``
      (exactly ``"CAPTURED"``), ``migration_reason`` (the captured
      reason when it is a non-empty string, else the per-category
      default migration reason kept verbatim from the audited Step 02A
      candidate), and ``path_map_binding`` (= ``binding_id``);
    * ``binding`` — ``bindings[]`` keys ``binding_id``
      (``f"pm-{index:03d}"``), ``original_relative_path``,
      ``stored_relative_path``, ``object_kind`` (exactly
      ``"regular"``), ``sha256``.

    Coherence invariants hold by construction:
    ``entry["sha256"] == binding["sha256"] == captured["sha256"]``;
    ``entry["path_map_binding"] == binding["binding_id"]``; and the
    stored path remains under the captured generation prefix (it starts
    with the ``upgrade-source/<generation>/`` prefix of
    ``captured["stored_rel"]``, which Leaf 08 guarantees).

    On invalid input the return is ``(None, Failure)`` with exactly one
    reason code, this leaf's single-member family ``ENTRY_INVALID``:

    * a ``captured`` record that is not a mapping, does not carry
      exactly the six ``CapturedFile`` keys, or has a non-``str``
      ``path``/``stored_rel``/``category`` or a ``reason`` that is
      neither ``str`` nor ``None``;
    * an unknown category (not in the Leaf 03 allowlist);
    * a missing, non-string, or malformed (not 64 lowercase hex
      digits) ``sha256``;
    * a ``size`` that is not a non-negative ``int`` — a disagreement
      with the captured record's byte count;
    * a ``stored_rel`` that is not a normalized relative path under
      the generation envelope (``upgrade-source/``);
    * a non-positive or non-``int`` ``index`` (must be 1-based, never
      a ``bool``);
    * a ``manifest_id`` that is not a ``str`` of the form
      ``sm-<8 lowercase hex digits>``.

    The function is pure in-memory construction: it performs no
    filesystem access of any kind (no stat, lstat, open, read, or
    mkdir), no serialization, no manifest assembly, and no writes.  The
    input mapping is never mutated.
    """
    # 1. ``captured`` must be exactly the closed CapturedFile record.
    if not isinstance(captured, Mapping):
        return None, _failure(
            ENTRY_INVALID,
            "captured record is not a mapping",
            {"captured_type": type(captured).__name__},
        )
    keys = set(captured.keys())
    if keys != _CAPTURED_FILE_KEYS:
        return None, _failure(
            ENTRY_INVALID,
            "captured record does not carry exactly the CapturedFile keys",
            {
                "captured_keys": sorted(keys),
                "expected_keys": sorted(_CAPTURED_FILE_KEYS),
            },
        )
    path = captured["path"]
    if not isinstance(path, str) or not path:
        return None, _failure(
            ENTRY_INVALID,
            "captured path must be a non-empty string",
            {"path": path if isinstance(path, str) else None},
        )
    stored_rel = captured["stored_rel"]
    if not isinstance(stored_rel, str) or not stored_rel:
        return None, _failure(
            ENTRY_INVALID,
            "captured stored_rel must be a non-empty string",
            {
                "stored_rel": (
                    stored_rel if isinstance(stored_rel, str) else None
                )
            },
        )
    category = captured["category"]
    if not isinstance(category, str) or not category:
        return None, _failure(
            ENTRY_INVALID,
            "captured category must be a non-empty string",
            {"category": category if isinstance(category, str) else None},
        )
    if category not in _SOURCE_CATEGORIES:
        return None, _failure(
            ENTRY_INVALID,
            "captured category is not in the allowlist",
            {
                "category": category,
                "allowed_categories": sorted(_SOURCE_CATEGORIES),
            },
        )
    reason = captured["reason"]
    if reason is not None and not isinstance(reason, str):
        return None, _failure(
            ENTRY_INVALID,
            "captured reason must be a string or None",
            {"reason": reason},
        )

    # 2. Digest and size: copied exactly, and the entry's size is the
    #    captured record's byte count.  A missing, malformed, or
    #    disagreeing value fails closed.
    sha256 = captured["sha256"]
    if not isinstance(sha256, str) or not _SHA256_PATTERN.fullmatch(sha256):
        return None, _failure(
            ENTRY_INVALID,
            "captured sha256 must be a 64-character lowercase hex digest",
            {"sha256": sha256 if isinstance(sha256, str) else None},
        )
    size = captured["size"]
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        return None, _failure(
            ENTRY_INVALID,
            "captured size disagrees with the captured record",
            {"size": size},
        )

    # 3. The stored path must remain strictly under the captured
    #    generation envelope: a normalized relative path of at least
    #    ``upgrade-source/<generation>/<tail>`` (Leaf 05's convention,
    #    guaranteed by Leaf 08), with no empty, dot, or parent
    #    component and no backslash component.
    stored_parts = stored_rel.split("/")
    if (
        len(stored_parts) < 3
        or any(
            part in ("", ".", "..") or part.startswith("\\")
            for part in stored_parts
        )
        or stored_parts[0] != _GENERATION_PARENT_NAME
    ):
        return None, _failure(
            ENTRY_INVALID,
            "captured stored_rel is not under the generation envelope",
            {"stored_rel": stored_rel},
        )

    # 4. ``index`` is a positive 1-based integer.
    if isinstance(index, bool) or not isinstance(index, int):
        return None, _failure(
            ENTRY_INVALID,
            "index must be an int",
            {"index": index, "index_type": type(index).__name__},
        )
    if index <= 0:
        return None, _failure(
            ENTRY_INVALID,
            "index must be a positive 1-based integer",
            {"index": index},
        )

    # 5. ``manifest_id`` is the sm-<8hex> form.
    if not isinstance(manifest_id, str) or not _MANIFEST_ID_PATTERN.fullmatch(
        manifest_id
    ):
        return None, _failure(
            ENTRY_INVALID,
            "manifest_id must be the sm-<8hex> form",
            {
                "manifest_id": (
                    manifest_id if isinstance(manifest_id, str) else None
                )
            },
        )

    # 6. Deterministic closed success pair.
    entry_id = f"{manifest_id}-f{index:03d}"
    binding_id = f"pm-{index:03d}"
    migration_reason = (
        reason if isinstance(reason, str) and reason
        else _DEFAULT_MIGRATION_REASONS[category]
    )
    entry: dict[str, Any] = {
        "entry_id": entry_id,
        "category": category,
        "original_relative_path": path,
        "stored_relative_path": stored_rel,
        "file_type": "regular",
        "size": size,
        "sha256": sha256,
        "byte_preserving": True,
        "migration_disposition": "CAPTURED",
        "migration_reason": migration_reason,
        "path_map_binding": binding_id,
    }
    binding: dict[str, Any] = {
        "binding_id": binding_id,
        "original_relative_path": path,
        "stored_relative_path": stored_rel,
        "object_kind": "regular",
        "sha256": sha256,
    }
    return entry, binding


def _canonical_json_bytes(mapping: Mapping[str, Any]) -> bytes:
    """Serialize one mapping to canonical compact sorted UTF-8 JSON bytes.

    The byte form is exactly the one the design fixes for both authority
    files: ``json.dumps(mapping, sort_keys=True, separators=(",", ":"),
    ensure_ascii=False).encode("utf-8")`` — sorted keys, no separator
    whitespace, and literal UTF-8 (never ``\\uXXXX`` ASCII escapes).
    """
    return json.dumps(
        mapping,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _validate_authority_inputs(
    manifest: Mapping[str, Any],
    path_map: Mapping[str, Any],
    abs_root: Path,
    generation_rel: str,
) -> tuple[Path | None, str | None, Failure | None]:
    """Validate Leaf 10's arguments; return ``(abs_gen, None, None)`` or refuse.

    Refusal reason is always ``SERIALIZE_WRITE_FAILED`` — the mapping and
    path/generation arguments are part of the write contract, so malformed
    values fail closed before any filesystem call is attempted.
    """
    if not isinstance(manifest, Mapping) or not isinstance(path_map, Mapping):
        return None, None, _failure(
            SERIALIZE_WRITE_FAILED,
            "manifest and path_map must both be mappings",
            {
                "manifest_type": type(manifest).__name__,
                "path_map_type": type(path_map).__name__,
            },
        )
    try:
        root = Path(os.fspath(abs_root))
    except (TypeError, ValueError):
        return None, None, _failure(
            SERIALIZE_WRITE_FAILED,
            "abs_root is not a usable path value",
            {"abs_root_type": type(abs_root).__name__},
        )
    if not isinstance(generation_rel, str) or not generation_rel.strip():
        return None, None, _failure(
            SERIALIZE_WRITE_FAILED,
            "generation_rel is not a usable relative path value",
            {"generation_rel_type": type(generation_rel).__name__},
        )
    # Strict normalized-relative check on the raw string: a naive split
    # keeps every ``.``/empty component visible (PurePosixPath would
    # silently collapse them), so ``a/./b``, ``a//b``, and a leading
    # separator all refuse instead of being silently normalized.
    parts = generation_rel.split("/")
    if (
        generation_rel.startswith("/")
        or _NUL in generation_rel
        or not parts
        or any(
            part in ("", ".", "..") or "\\" in part for part in parts
        )
    ):
        return None, None, _failure(
            SERIALIZE_WRITE_FAILED,
            "generation_rel is not a normalized relative path",
            {"generation_rel": generation_rel},
        )
    root_text = os.fspath(root)
    if _NUL in root_text:
        return None, None, _failure(
            SERIALIZE_WRITE_FAILED,
            "abs_root contains a NUL byte",
            {"abs_root_type": type(abs_root).__name__},
        )
    return root, "/".join(parts), None


def _all_bytes(fd: int) -> bytes:
    """Read one open descriptor to EOF in closed chunks (raises OSError)."""
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, _DIGEST_CHUNK_SIZE)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _write_authority_file(
    target_abs: Path,
    target_rel: str,
    data: bytes,
    directory: Path,
    write_set: list[str],
) -> str:
    """Write one authority file exclusively; return its SHA-256 digest.

    The generation directory (or a necessary missing parent) is created with
    ``mkdir(parents=True, exist_ok=True)``, then the file is created with one
    atomic no-overwrite ``O_CREAT | O_EXCL`` open.  Any ``OSError`` — or a
    pre-existing target — raises, which the caller maps to exactly one
    ``SERIALIZE_WRITE_FAILED`` failure with the ordered ``write_set``.
    and never deleted: a failed partial write stays on disk as
    evidence.
    """
    write_set.append(target_rel)
    if directory != target_abs.parent:
        raise OSError(errno.EINVAL, "unrelated write target", os.fspath(target_abs))
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as original:
        raise OSError(
            original.errno,
            f"generation directory could not be created: {original}",
            os.fspath(directory),
        ) from original
    fd = os.open(target_abs, _WRITE_EXCL_FLAGS)
    try:
        digest = hashlib.sha256()
        view = memoryview(data)
        offset = 0
        while offset < len(view):
            written = os.write(fd, view[offset:])
            if written <= 0:
                raise OSError(
                    errno.EIO, "authority write returned no progress", os.fspath(target_abs)
                )
            offset += written
        digest.update(data)
    finally:
        os.close(fd)
    return digest.hexdigest()


def _readback_authority_file(
    target_abs: Path,
    target_rel: str,
    expected_digest: str,
    expected_mapping: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, Failure | None]:
    """Read one authority file back and verify digest and JSON round-trip.

    Returns ``(summary, None)`` when the stored file is a regular file whose
    bytes hash to ``expected_digest`` and parse back to a mapping equal to
    ``expected_mapping``; otherwise ``(None, Failure)`` with
    ``SERIALIZE_READBACK_MISMATCH`` (or ``SERIALIZE_WRITE_FAILED`` when the
    readback open/read itself fails with an ``OSError``).  The stored file is
    never deleted or overwritten on mismatch.
    """
    try:
        stored_lstat = os.lstat(target_abs)
    except OSError as original:
        return None, _failure(
            SERIALIZE_WRITE_FAILED,
            "authority file cannot be inspected after write",
            {
                "relative_path": target_rel,
                "path": str(target_abs),
                "reason": str(original),
                "write_set": [target_rel],
            },
        )
    if not stat.S_ISREG(stored_lstat.st_mode):
        return None, _failure(
            SERIALIZE_READBACK_MISMATCH,
            "authority file is not a regular file",
            {
                "relative_path": target_rel,
                "path": str(target_abs),
                "mode_type": stat.S_IFMT(stored_lstat.st_mode),
                "write_set": [target_rel],
            },
        )
    try:
        read_fd = os.open(target_abs, _OPEN_READ_NOFOLLOW_FLAGS)
    except OSError as original:
        return None, _failure(
            SERIALIZE_WRITE_FAILED,
            "authority file cannot be opened for readback",
            {
                "relative_path": target_rel,
                "path": str(target_abs),
                "reason": str(original),
                "write_set": [target_rel],
            },
        )
    try:
        stored_bytes = _all_bytes(read_fd)
    except OSError as original:
        return None, _failure(
            SERIALIZE_WRITE_FAILED,
            "authority file could not be read back",
            {
                "relative_path": target_rel,
                "path": str(target_abs),
                "reason": str(original),
                "write_set": [target_rel],
            },
        )
    finally:
        os.close(read_fd)
    stored_digest = hashlib.sha256(stored_bytes).hexdigest()
    if stored_digest != expected_digest:
        return None, _failure(
            SERIALIZE_READBACK_MISMATCH,
            "readback digest does not equal the written digest",
            {
                "relative_path": target_rel,
                "path": str(target_abs),
                "returned_sha256": expected_digest,
                "stored_sha256": stored_digest,
                "write_set": [target_rel],
            },
        )
    try:
        parsed = json.loads(stored_bytes)
    except (UnicodeDecodeError, ValueError) as original:
        return None, _failure(
            SERIALIZE_READBACK_MISMATCH,
            "readback bytes are not parseable canonical JSON",
            {
                "relative_path": target_rel,
                "path": str(target_abs),
                "reason": str(original),
                "write_set": [target_rel],
            },
        )
    if not isinstance(parsed, Mapping) or not _mapping_equal(parsed, expected_mapping):
        return None, _failure(
            SERIALIZE_READBACK_MISMATCH,
            "readback JSON does not equal the input mapping",
            {
                "relative_path": target_rel,
                "path": str(target_abs),
                "write_set": [target_rel],
            },
        )
    return (
        {
            "path": str(target_abs),
            "relative_path": target_rel,
            "digest": stored_digest,
        },
        None,
    )


def _mapping_equal(parsed: Any, expected: Mapping[str, Any]) -> bool:
    """Deep equality that allows the caller's non-``dict`` Mapping inputs.

    ``json.loads`` always produces ``dict``/``list``/scalar trees, so this
    recursively compares the parsed tree against the expected mapping and
    treats any ``Mapping`` on the expected side as the dict it stands for.
    """
    if isinstance(expected, Mapping):
        if not isinstance(parsed, Mapping):
            return False
        if set(parsed.keys()) != set(expected.keys()):
            return False
        return all(_mapping_equal(parsed[key], expected[key]) for key in expected)
    if isinstance(expected, Sequence) and not isinstance(expected, (str, bytes)):
        if not isinstance(parsed, Sequence) or isinstance(parsed, (str, bytes)):
            return False
        if len(parsed) != len(expected):
            return False
        return all(_mapping_equal(p, e) for p, e in zip(parsed, expected))
    return parsed == expected


def serialize_manifest_and_path_map(
    manifest: Mapping[str, Any],
    path_map: Mapping[str, Any],
    abs_root: Path,
    generation_rel: str,
) -> tuple[dict[str, Any] | None, Failure | None]:
    """Serialize the assembled manifest and path map to canonical JSON.

    Input: the already assembled ``manifest`` and ``path_map`` mappings
    (record assembly — leaf 09/12/13 work — is done elsewhere and is never
    performed here), ``abs_root``, and one ``generation_rel`` naming an
    existing generation envelope.  Exactly two authority files are written:

    * ``<abs_root>/<generation_rel>/source-manifest.json``
    * ``<abs_root>/<generation_rel>/path-map.json``

    Each mapping is serialized independently with exactly the canonical
    byte form ``json.dumps(mapping, sort_keys=True, separators=(",", ":"),
    ensure_ascii=False).encode("utf-8")`` (sorted keys, compact separators,
    literal UTF-8 with no ``\\uXXXX`` escaping), so the bytes on disk are a
    deterministic function of the mapping alone.

    Behavior, in order:

    * non-mapping ``manifest``/``path_map`` values and malformed
      ``abs_root``/``generation_rel`` values (absolute, empty, ``.``
      components, ``..`` traversal, backslash or embedded-separator
      components) fail closed with ``SERIALIZE_WRITE_FAILED`` before any
      filesystem call — the two absolute paths always remain under
      ``abs_root / generation_rel``;
    * the generation directory (or a missing necessary parent) is created
      with ``mkdir(parents=True, exist_ok=True)``; an existing directory is
      reused as-is and no unrelated file inside it is touched;
    * each file is written through one atomic no-overwrite
      ``O_CREAT | O_EXCL`` open: a pre-existing authority file refuses with
      ``SERIALIZE_WRITE_FAILED`` and its existing bytes are never replaced —
      the partial file of a failed write is likewise preserved as evidence
      and never silently deleted;
    * both files are read back from disk and each readback must satisfy
      both ``sha256(readback_bytes) == returned digest`` and
      ``json.loads(readback_bytes) == input mapping``;
    * the returned digests are real SHA-256 hex digests of the exact bytes
      written, computed over the bytes actually handed to ``os.write``.

    On success the return is the closed record::

        {
            "manifest": {"path": str, "relative_path": str, "digest": str},
            "path_map":  {"path": str, "relative_path": str, "digest": str},
        }

    On refusal the return is ``(None, Failure)`` with exactly one of this
    leaf's two reason codes:

    * ``SERIALIZE_WRITE_FAILED`` — malformed inputs, or any mkdir, open,
      write, or readback-read ``OSError``; ``context.write_set`` carries
      exactly the attempted relative paths, in deterministic
      manifest-then-path-map order;
    * ``SERIALIZE_READBACK_MISMATCH`` — a digest mismatch, a JSON
      round-trip mismatch, a non-regular stored authority file, or a
      tampered write; the attempted paths are preserved in the context.

    The write boundary is closed: exactly the two JSON authority files (plus
    the generation directory's necessary parents) may be created — never
    YAML views, events, receipts, projections, a transaction journal, a
    recovery marker, or any derived view.  The input mappings are never
    mutated, and ``manifest["capture"]["readback"]
    ["source_envelope_digest"]`` / ``manifest_readback_ok`` are owned by
    other leaves: this function neither computes nor rewrites them.
    """
    # 0. Closed input validation before any filesystem access.
    root, generation, input_failure = _validate_authority_inputs(
        manifest, path_map, abs_root, generation_rel
    )
    if input_failure is not None or root is None or generation is None:
        return None, input_failure

    manifest_rel = f"{generation}/{_MANIFEST_FILE_NAME}"
    path_map_rel = f"{generation}/{_PATH_MAP_FILE_NAME}"
    manifest_abs = root / manifest_rel
    path_map_abs = root / path_map_rel
    write_set: list[str] = []

    # 1. Serialize each mapping independently to canonical bytes.  A
    #    non-JSON-serializable value fails closed as a write failure
    #    before anything touches the filesystem.
    try:
        manifest_bytes = _canonical_json_bytes(manifest)
        path_map_bytes = _canonical_json_bytes(path_map)
    except (TypeError, ValueError) as original:
        return None, _failure(
            SERIALIZE_WRITE_FAILED,
            "mapping is not JSON-serializable",
            {"reason": str(original), "write_set": []},
        )

    # 2. Exactly two exclusive authority writes.  Any mkdir/open/write
    #    OSError — including the no-overwrite refusal on an existing
    #    authority file — returns SERIALIZE_WRITE_FAILED with the ordered
    #    attempted relative paths and never deletes a partial file.
    try:
        manifest_digest = _write_authority_file(
            manifest_abs,
            manifest_rel,
            manifest_bytes,
            root / generation,
            write_set,
        )
        path_map_digest = _write_authority_file(
            path_map_abs,
            path_map_rel,
            path_map_bytes,
            root / generation,
            write_set,
        )
    except OSError as original:
        return None, _failure(
            SERIALIZE_WRITE_FAILED,
            "authority file could not be written",
            {
                "reason": str(original),
                "write_set": list(write_set),
            },
        )

    # 3. Byte/digest/JSON readback of both files from disk.  A mismatch
    #    or non-regular stored file returns SERIALIZE_READBACK_MISMATCH
    #    with the attempted paths preserved in the context; the stored
    #    bytes are never silently replaced.
    manifest_summary, manifest_readback_failure = _readback_authority_file(
        manifest_abs, manifest_rel, manifest_digest, manifest
    )
    if manifest_readback_failure is not None:
        return None, manifest_readback_failure
    path_map_summary, path_map_readback_failure = _readback_authority_file(
        path_map_abs, path_map_rel, path_map_digest, path_map
    )
    if path_map_readback_failure is not None:
        return None, path_map_readback_failure

    # 4. Closed success record: exactly the two three-key summaries.
    return (
        {
            "manifest": manifest_summary,
            "path_map": path_map_summary,
        },
        None,
    )


def _lexical_relative_text(target_rel: str, start_rel: str) -> str:
    """Return the relative text from ``start_rel`` to ``target_rel``.

    Both arguments are already-normalized task-root-relative POSIX paths
    (``"."`` means the root itself).  The result is computed purely from
    path components — the longest common prefix, then one ``..`` per
    remaining ``start_rel`` component, then the ``target_rel`` tail —
    with no ``os.getcwd()`` consultation, no filesystem access, and no
    symlink resolution of any kind.
    """
    target_parts: list[str] = [] if target_rel == "." else target_rel.split("/")
    start_parts: list[str] = [] if start_rel == "." else start_rel.split("/")
    common = 0
    limit = min(len(target_parts), len(start_parts))
    while common < limit and target_parts[common] == start_parts[common]:
        common += 1
    parts = [".."] * (len(start_parts) - common) + target_parts[common:]
    if not parts:
        return "."
    return "/".join(parts)


def _escapes_task_root(named_rel: str) -> bool:
    """True when a normalized root-relative path leaves the task root.

    ``named_rel`` is the lexical result of joining a link's directory
    with its (relative) link text and collapsing the result with
    ``posixpath.normpath``; it escapes when it becomes absolute, empty,
    ``..`` itself, or any ``../…`` path.
    """
    return (
        not named_rel
        or named_rel == ".."
        or named_rel.startswith("../")
        or posixpath.isabs(named_rel)
    )


def relocate_source_symlink(
    abs_root: Path,
    spec: SourceSpec,
    generation_rel: str,
) -> tuple[RelocatedLink | None, Failure | None]:
    """Relocate exactly one source symlink object into the envelope.

    The source path is exactly ``abs_root / spec["path"]`` and the
    stored path is exactly
    ``abs_root / generation_rel / <category-dir> / <stored-tail>`` with
    the stored tail = the source basename and the category directory
    per the closed Step 01 schema envelope mapping.  The spec is already
    validated and routed ``"symlink"`` by Leaf 07.

    Semantics, in order:

    * closed input validation (usable ``abs_root``, mapping spec with a
      normalized relative path, normalized ``generation_rel``, allowlisted
      category) — every malformed input fails closed with
      ``SYMLINK_REFUSED`` and an empty ``write_set`` before any read or
      write;
    * the original link text is read exactly once with
      ``os.readlink(source_abs)`` — a non-symlink or missing source
      fails closed through the ``readlink`` error itself, and the target
      is never followed, opened, read, stat'ed, lstat'ed, resolved,
      verified, or repaired;
    * the link kind comes from the literal link text alone: an absolute
      text is preserved verbatim; a relative text is recomputed with
      lexical path arithmetic (``posixpath`` component math only) from
      the stored symlink's new directory so the relocated link names
      the same target path the original text named from its original
      parent — the recomputed text must remain relative;
    * a relative relocation whose recomputed text would name a path
      outside the authorized task root fails closed with
      ``SYMLINK_REFUSED`` before any write; target existence or
      readability is never a decision input, so dangling links are
      preserved;
    * exactly one write: the stored link's parent directory is created
      with ``mkdir(parents=True, exist_ok=True)`` and exactly one stored
      symlink object is created with ``os.symlink(relocated_text,
      stored_abs)`` — an existing stored object is never silently
      overwritten (the create fails closed) and evidence is left in
      place on refusal;
    * link-object readback: ``os.lstat(stored_abs)`` must be S_ISLNK and
      ``os.readlink(stored_abs)`` must equal the relocated text exactly;
    * source readback: the original source must still lstat S_ISLNK and
      its literal link text must still equal the text read at the
      start — the source link itself is never moved, deleted,
      rewritten, or re-pointed.

    On success the record is exactly the closed six-key
    ``RelocatedLink``::

        {"path": str, "category": str, "original_link_text": str,
         "relocated_link_text": str, "link_kind": "relative" | "absolute",
         "stored_rel": str}

    On refusal the return is ``(None, Failure)`` with the single
    member of this leaf's family, ``SYMLINK_REFUSED``: malformed
    inputs, an ``os.readlink`` failure on the source, an unsafe
    relative relocation escaping the authorized root, an existing
    stored object, or any mkdir/symlink/readback ``OSError``.  Every
    failure context carries ``write_set``: exactly ``[]`` before the
    stored symlink write was attempted, and exactly ``[stored_rel]``
    once it was.

    The write boundary is closed: exactly one stored link object plus
    its parent directory may be created — never a target copy, target
    verification, manifest or path-map entry, YAML view, event,
    receipt, projection, journal, or recovery marker.
    """
    # 0. Closed input validation before any filesystem access: the two
    #    absolute paths this leaf may touch stay under abs_root.
    try:
        root = Path(os.fspath(abs_root))
    except (TypeError, ValueError):
        return None, _failure(
            SYMLINK_REFUSED,
            "abs_root is not a usable path value",
            {"abs_root_type": type(abs_root).__name__, "write_set": []},
        )
    try:
        root_text = os.fspath(root)
    except (TypeError, ValueError):  # pragma: no cover - Path is str-based
        return None, _failure(
            SYMLINK_REFUSED,
            "abs_root is not a usable path value",
            {"abs_root_type": type(abs_root).__name__, "write_set": []},
        )
    if isinstance(root_text, str) and _NUL in root_text:
        return None, _failure(
            SYMLINK_REFUSED,
            "abs_root contains a NUL byte",
            {"write_set": []},
        )

    # The spec is already validated and routed "symlink" by Leaf 07;
    # its path is a plain normalized task-root-relative string.
    if not isinstance(spec, Mapping):
        return None, _failure(
            SYMLINK_REFUSED,
            "source spec is not a mapping",
            {"spec_type": type(spec).__name__, "write_set": []},
        )
    rel = spec.get("path")
    if not isinstance(rel, str) or not rel:
        return None, _failure(
            SYMLINK_REFUSED,
            "source spec does not carry a usable relative path",
            {"path": rel if isinstance(rel, str) else None, "write_set": []},
        )
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts) or _NUL in rel:
        return None, _failure(
            SYMLINK_REFUSED,
            "source spec path is not a normalized relative path",
            {"path": rel, "write_set": []},
        )

    # ``generation_rel`` must be a usable normalized relative path that
    # the stored link can safely live under; the design routes this in
    # from Leaf 05 as e.g. "upgrade-source/20261202-024013".
    if not isinstance(generation_rel, str) or not generation_rel.strip():
        return None, _failure(
            SYMLINK_REFUSED,
            "generation_rel is not a usable relative path value",
            {"generation_rel_type": type(generation_rel).__name__, "write_set": []},
        )
    gen_parts = generation_rel.strip().split("/")
    if any(
        part in ("", ".", "..") or part.startswith("\\") or _NUL in part
        for part in gen_parts
    ):
        return None, _failure(
            SYMLINK_REFUSED,
            "generation_rel is not a normalized relative path",
            {"generation_rel": generation_rel, "write_set": []},
        )

    # 1. Category directory: one closed mapping from the spec's
    #    (already allowlisted) category to its envelope directory name.
    category = spec.get("category")
    if not isinstance(category, str) or category not in _CATEGORY_DIRECTORY_NAMES:
        return None, _failure(
            SYMLINK_REFUSED,
            "source spec category has no category directory",
            {"category": category if isinstance(category, str) else None, "write_set": []},
        )
    stored_tail = parts[-1]
    stored_rel = "/".join(
        gen_parts + [_CATEGORY_DIRECTORY_NAMES[category], stored_tail]
    )
    stored_dir_rel = "/".join(gen_parts + [_CATEGORY_DIRECTORY_NAMES[category]])
    stored_abs = root / stored_rel
    source_abs = root / rel

    # 2. The one source link-text read.  A missing or non-symlink
    #    source fails closed through the readlink error itself (never
    #    through a target inspection), before any write happens (empty
    #    write set: no stored path was attempted).
    try:
        original_link_text = os.readlink(source_abs)
    except (OSError, ValueError) as original:
        return None, _failure(
            SYMLINK_REFUSED,
            "source link text could not be read",
            {"path": rel, "reason": str(original), "write_set": []},
        )
    if not isinstance(original_link_text, str) or not original_link_text:
        return None, _failure(
            SYMLINK_REFUSED,
            "source link text is not usable text",
            {"path": rel, "write_set": []},
        )

    # 3. Link kind from the literal link text alone.  Absolute text is
    #    preserved verbatim (never contained, never inspected).  A
    #    relative text is recomputed lexically from the stored link's
    #    new directory so it names the same target path the original
    #    text named from its original parent; a recomputed text that
    #    would escape the authorized task root fails closed before any
    #    write.
    if os.path.isabs(original_link_text):
        link_kind = _LINK_KIND_ABSOLUTE
        relocated_link_text = original_link_text
    else:
        link_kind = _LINK_KIND_RELATIVE
        source_dir_rel = posixpath.dirname(rel)
        target_rel = posixpath.normpath(
            posixpath.join(source_dir_rel, original_link_text)
        )
        relocated_link_text = _lexical_relative_text(target_rel, stored_dir_rel)
        named_rel = posixpath.normpath(
            posixpath.join(stored_dir_rel, relocated_link_text)
        )
        if _escapes_task_root(named_rel):
            return None, _failure(
                SYMLINK_REFUSED,
                "relative link text cannot be relocated without escaping "
                "the authorized task root",
                {
                    "path": rel,
                    "category": category,
                    "original_link_text": original_link_text,
                    "relocated_link_text": relocated_link_text,
                    "generation_rel": "/".join(gen_parts),
                    "write_set": [],
                },
            )

    # 4. Exactly one parent-directory creation, then exactly one
    #    stored symlink write.  A mkdir failure happens before the
    #    stored link write is attempted (empty write set); the symlink
    #    create itself is no-overwrite — an existing stored object
    #    refuses and its existing bytes are never replaced, and the
    #    partial object of a failed write is preserved as evidence.
    try:
        stored_abs.parent.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as original:
        return None, _failure(
            SYMLINK_REFUSED,
            "stored symlink parent directory could not be created",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [],
            },
        )
    try:
        os.symlink(relocated_link_text, stored_abs)
    except (OSError, ValueError) as original:
        return None, _failure(
            SYMLINK_REFUSED,
            "stored symlink could not be written",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )

    # 5. Link-object readback: the stored object must lstat S_ISLNK and
    #    its readback text must equal the relocated text exactly.  A
    #    mismatch (including a simulated tampered write) refuses with
    #    the evidence left in place — never deleted, never replaced.
    try:
        stored_lstat = os.lstat(stored_abs)
    except (OSError, ValueError) as original:
        return None, _failure(
            SYMLINK_REFUSED,
            "stored link cannot be inspected after write",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )
    if not stat.S_ISLNK(stored_lstat.st_mode):
        return None, _failure(
            SYMLINK_REFUSED,
            "stored object is not a symbolic link",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "mode_type": stat.S_IFMT(stored_lstat.st_mode),
                "write_set": [stored_rel],
            },
        )
    try:
        stored_link_text = os.readlink(stored_abs)
    except (OSError, ValueError) as original:
        return None, _failure(
            SYMLINK_REFUSED,
            "stored link text could not be read back",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )
    if stored_link_text != relocated_link_text:
        return None, _failure(
            SYMLINK_REFUSED,
            "stored link text does not equal the relocated link text",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "relocated_link_text": relocated_link_text,
                "readback_link_text": stored_link_text,
                "write_set": [stored_rel],
            },
        )

    # 6. Source readback: the original link object must still lstat
    #    S_ISLNK and its literal link text must still equal the text
    #    read at step 2.  A source mutated concurrently refuses rather
    #    than reporting success.  Only the link OBJECT is inspected —
    #    never the target it names.
    try:
        post_source_lstat = os.lstat(source_abs)
    except (OSError, ValueError) as original:
        return None, _failure(
            SYMLINK_REFUSED,
            "source link cannot be inspected after relocation",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )
    if not stat.S_ISLNK(post_source_lstat.st_mode):
        return None, _failure(
            SYMLINK_REFUSED,
            "source is no longer a symbolic link",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "mode_type": stat.S_IFMT(post_source_lstat.st_mode),
                "write_set": [stored_rel],
            },
        )
    try:
        unchanged_link_text = os.readlink(source_abs)
    except (OSError, ValueError) as original:
        return None, _failure(
            SYMLINK_REFUSED,
            "source link text could not be re-read",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "reason": str(original),
                "write_set": [stored_rel],
            },
        )
    if unchanged_link_text != original_link_text:
        return None, _failure(
            SYMLINK_REFUSED,
            "source link text changed during relocation",
            {
                "path": rel,
                "stored_rel": stored_rel,
                "original_link_text": original_link_text,
                "readback_link_text": unchanged_link_text,
                "write_set": [stored_rel],
            },
        )

    # 7. Closed success record: exactly the six RelocatedLink keys.
    return (
        {
            "path": rel,
            "category": category,
            "original_link_text": original_link_text,
            "relocated_link_text": relocated_link_text,
            "link_kind": link_kind,
            "stored_rel": stored_rel,
        },
        None,
    )


def build_symlink_manifest_entry(
    link: RelocatedLink,
    manifest_id: str,
    index: int,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None] | tuple[None, Failure]:
    """Build one manifest ``symlinks[]`` entry and its path-map binding.

    Input: one Leaf 11 ``RelocatedLink`` record — exactly the closed
    six-key shape ``{"path": str, "category": str, "original_link_text":
    str, "relocated_link_text": str, "link_kind": "relative" |
    "absolute", "stored_rel": str}`` — a ``manifest_id`` of the form
    ``sm-<8 lowercase hex digits>``, and a positive 1-based ``index``.
    On success the return is exactly ``(entry, binding)`` with the
    closed Step 01 schema shapes:

    * ``entry`` — ``symlinks[]`` keys ``entry_id``
      (``f"{manifest_id}-s{index:03d}"``), ``link_object_path`` (=
      ``link["path"]``, the original relative path of the link
      object), ``original_link_text``, ``relocated_link_text``
      (copied exactly), ``link_kind`` (copied exactly; "relative" or
      "absolute"), ``stored_relative_path`` (=
      ``link["stored_rel"]``), ``repair_reason`` (the Step 01/Leaf 09
      reason convention: the record carries no explicit reason
      field, so the per-category default migration reason applies),
      ``path_map_binding`` (= ``binding_id``), ``target_status``
      (exactly ``"UNKNOWN"``), ``target_checked`` (exactly
      ``False``), ``target_preserved`` (exactly ``True``), and
      ``note`` (a fixed literal recording that the link object is
      preserved while the target remains unchecked).
    * ``binding`` — symlink ``bindings[]`` keys ``binding_id``
      (``f"pm-{index:03d}"``), ``object_kind`` (exactly
      ``"symlink"``), ``original_relative_path`` (=
      ``link["path"]``), ``stored_relative_path`` (=
      ``link["stored_rel"]``), ``original_link_text``,
      ``relocated_link_text``, ``link_kind``, ``link_kind_preserved``
      (exactly ``True``), ``repair_reason``, ``target_status``
      (exactly ``"UNKNOWN"``), ``target_checked`` (exactly
      ``False``), and ``link_object_preserved`` (exactly ``True``).

    Coherence invariants hold by construction:
    ``entry["relocated_link_text"] == binding["relocated_link_text"]
    == link["relocated_link_text"]``; ``entry["path_map_binding"] ==
    binding["binding_id"]``; ``entry["link_object_path"] ==
    binding["original_relative_path"]``; and both records agree on
    link kind, text, stored path, reason, target status, and the
    preservation flags.  ``sNNN``/``pm-NNN`` numbering is dense and
    1-based.

    On invalid input the return is ``(None, Failure)`` with exactly
    one reason code, this leaf's single-member family
    ``SYMLINK_KIND_MISMATCH``:

    * a ``link`` record that is not a mapping, does not carry exactly
      the six ``RelocatedLink`` keys, or has a non-``str`` (or empty)
      ``path``/``category``/``original_link_text``/
      ``relocated_link_text``/``stored_rel``;
    * an unknown category (not in the Leaf 03 allowlist);
    * a ``manifest_id`` that is not a ``str`` of the form
      ``sm-<8 lowercase hex digits>``;
    * a ``link_kind`` that is neither ``"relative"`` nor
      ``"absolute"``;
    * a relative link whose relocated text is absolute (kind
      incoherence);
    * an absolute link whose original and relocated link text are not
      verbatim equal (kind incoherence — the absolute text must be
      preserved verbatim);
    * an absolute link whose original/relocated text is not actually
      absolute, or a relative link whose text is not actually
      relative (kind/text coherence);
    * a ``stored_rel`` that is not a normalized relative path under
      the generation envelope (``upgrade-source/``) — the same
      unsafe-form refusal Leaf 09 applies to file entries;
    * a ``path`` that is not a normalized task-root-relative path;
    * a non-positive, non-``int``, or ``bool`` ``index`` (must be
      1-based).

    The function is pure in-memory construction: it performs no
    filesystem access of any kind (no stat, lstat, readlink, open, or
    mkdir), no symlink creation, no target checking, no
    serialization, no manifest assembly, and no writes.  The input
    mapping is never mutated.
    """
    # 1. ``link`` must be exactly the closed RelocatedLink record.
    if not isinstance(link, Mapping):
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link record is not a mapping",
            {"link_type": type(link).__name__},
        )
    keys = set(link.keys())
    if keys != _RELOCATED_LINK_KEYS:
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link record does not carry exactly the "
            "RelocatedLink keys",
            {
                "link_keys": sorted(keys),
                "expected_keys": sorted(_RELOCATED_LINK_KEYS),
            },
        )
    path = link["path"]
    if not isinstance(path, str) or not path:
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link path must be a non-empty string",
            {"path": path if isinstance(path, str) else None},
        )
    category = link["category"]
    if not isinstance(category, str) or not category:
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link category must be a non-empty string",
            {"category": category if isinstance(category, str) else None},
        )
    if category not in _SOURCE_CATEGORIES:
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link category is not in the allowlist",
            {
                "category": category,
                "allowed_categories": sorted(_SOURCE_CATEGORIES),
            },
        )
    original_link_text = link["original_link_text"]
    if not isinstance(original_link_text, str) or not original_link_text:
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link original_link_text must be a non-empty string",
            {
                "original_link_text": (
                    original_link_text
                    if isinstance(original_link_text, str)
                    else None
                )
            },
        )
    relocated_link_text = link["relocated_link_text"]
    if not isinstance(relocated_link_text, str) or not relocated_link_text:
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link relocated_link_text must be a non-empty string",
            {
                "relocated_link_text": (
                    relocated_link_text
                    if isinstance(relocated_link_text, str)
                    else None
                )
            },
        )
    stored_rel = link["stored_rel"]
    if not isinstance(stored_rel, str) or not stored_rel:
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link stored_rel must be a non-empty string",
            {
                "stored_rel": (
                    stored_rel if isinstance(stored_rel, str) else None
                )
            },
        )

    # 2. ``manifest_id`` is the sm-<8hex> form (the same closed form
    #    Leaf 09 enforces for file entries).
    if not isinstance(manifest_id, str) or not _MANIFEST_ID_PATTERN.fullmatch(
        manifest_id
    ):
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "manifest_id must be the sm-<8hex> form",
            {
                "manifest_id": (
                    manifest_id if isinstance(manifest_id, str) else None
                )
            },
        )

    # 3. ``index`` is a positive 1-based non-bool integer.
    if isinstance(index, bool) or not isinstance(index, int):
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "index must be an int",
            {"index": index, "index_type": type(index).__name__},
        )
    if index <= 0:
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "index must be a positive 1-based integer",
            {"index": index},
        )

    # 4. ``link_kind`` is copied exactly and must be one of the two
    #    closed values.
    link_kind = link["link_kind"]
    if link_kind not in (_LINK_KIND_RELATIVE, _LINK_KIND_ABSOLUTE):
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "link_kind must be 'relative' or 'absolute'",
            {"link_kind": link_kind},
        )

    # 5. Link-kind/text coherence (defense-in-depth: Leaf 11 already
    #    guarantees these invariants on real records).  A relative link
    #    must have relative original and relocated text; an absolute
    #    link must have absolute text, preserved verbatim.
    if link_kind == _LINK_KIND_RELATIVE:
        if os.path.isabs(relocated_link_text) or os.path.isabs(
            original_link_text
        ):
            return None, _failure(
                SYMLINK_KIND_MISMATCH,
                "relative link kind with absolute link text",
                {
                    "path": path,
                    "link_kind": link_kind,
                    "original_link_text": original_link_text,
                    "relocated_link_text": relocated_link_text,
                },
            )
    else:
        if original_link_text != relocated_link_text:
            return None, _failure(
                SYMLINK_KIND_MISMATCH,
                "absolute link text was not preserved verbatim",
                {
                    "path": path,
                    "link_kind": link_kind,
                    "original_link_text": original_link_text,
                    "relocated_link_text": relocated_link_text,
                },
            )
        if not os.path.isabs(original_link_text):
            return None, _failure(
                SYMLINK_KIND_MISMATCH,
                "absolute link kind with non-absolute link text",
                {
                    "path": path,
                    "link_kind": link_kind,
                    "original_link_text": original_link_text,
                    "relocated_link_text": relocated_link_text,
                },
            )

    # 6. The stored path must remain strictly under the captured
    #    generation envelope: a normalized relative path of at least
    #    ``upgrade-source/<generation>/<tail>`` with no empty, dot, or
    #    parent component and no backslash component (the same closed
    #    unsafe-form refusal Leaf 09 applies to file entries).
    stored_parts = stored_rel.split("/")
    if (
        len(stored_parts) < 3
        or any(
            part in ("", ".", "..") or part.startswith("\\")
            for part in stored_parts
        )
        or stored_parts[0] != _GENERATION_PARENT_NAME
    ):
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link stored_rel is not under the generation envelope",
            {"stored_rel": stored_rel},
        )

    # 7. The link object's original path must be a normalized
    #    task-root-relative path (no empty, dot, or parent component).
    path_parts = path.split("/")
    if any(part in ("", ".", "..") for part in path_parts):
        return None, _failure(
            SYMLINK_KIND_MISMATCH,
            "relocated link path is not a normalized relative path",
            {"path": path},
        )

    # 8. Deterministic closed success pair.
    entry_id = f"{manifest_id}-s{index:03d}"
    binding_id = f"pm-{index:03d}"
    repair_reason = _DEFAULT_MIGRATION_REASONS[category]
    entry: dict[str, Any] = {
        "entry_id": entry_id,
        "link_object_path": path,
        "original_link_text": original_link_text,
        "relocated_link_text": relocated_link_text,
        "link_kind": link_kind,
        "stored_relative_path": stored_rel,
        "repair_reason": repair_reason,
        "path_map_binding": binding_id,
        "target_status": _TARGET_STATUS_UNKNOWN,
        "target_checked": False,
        "target_preserved": True,
        "note": _SYMLINK_ENTRY_NOTE,
    }
    binding: dict[str, Any] = {
        "binding_id": binding_id,
        "object_kind": "symlink",
        "original_relative_path": path,
        "stored_relative_path": stored_rel,
        "original_link_text": original_link_text,
        "relocated_link_text": relocated_link_text,
        "link_kind": link_kind,
        "link_kind_preserved": True,
        "repair_reason": repair_reason,
        "target_status": _TARGET_STATUS_UNKNOWN,
        "target_checked": False,
        "link_object_preserved": True,
    }
    return entry, binding


# Leaf 13 — preflight_capture_plan


def _load_identity_module() -> Any:
    """Load the sibling identity authority once, by file location.

    The module is located next to this file (``phase3/identity.py``)
    and executed once; the loaded module is cached in ``sys.modules``
    under ``_IDENTITY_MODULE_NAME`` so repeated preflight calls reuse
    the exact same module object the way a normal package import
    would.  The authority's own ``from schema.core import parse_yaml``
    import needs the framework root (this file's grandparent) on
    ``sys.path``; the path entry is added once, only when missing, and
    is the same entry the authority's own ``phase3`` package import
    requires.  Nothing is written and no file is created: this is a
    read-only code load of the existing authority.
    """
    framework_root = str(Path(__file__).resolve().parents[1])
    if framework_root not in sys.path:
        sys.path.insert(0, framework_root)
    cached = sys.modules.get(_IDENTITY_MODULE_NAME)
    if cached is not None and getattr(cached, "__file__", None) == str(
        _IDENTITY_MODULE_PATH
    ):
        return cached
    module_spec = importlib.util.spec_from_file_location(
        _IDENTITY_MODULE_NAME, _IDENTITY_MODULE_PATH
    )
    if module_spec is None or module_spec.loader is None:
        raise ImportError("identity authority module cannot be located")
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[_IDENTITY_MODULE_NAME] = module
    module_spec.loader.exec_module(module)
    return module


def _stored_tail_of(spec: Mapping[str, Any]) -> str:
    """Derive one spec's stored tail with the closed category/path convention.

    The convention is exactly the Leaf 08/11 envelope layout: a source
    ``docs/TASK.md`` of category ``task-document`` stores at
    ``<generation>/task-documents/TASK.md``, so its stored tail — the
    stored path relative to the future generation envelope — is
    ``task-documents/TASK.md``.  Two active specs collide exactly when
    they share a stored tail.
    """
    directory = _CATEGORY_DIRECTORY_NAMES[spec["category"]]
    basename = spec["path"].rsplit("/", 1)[-1]
    return f"{directory}/{basename}"


def _actor_missing_fields(actor: Mapping[str, Any]) -> list[str]:
    """Return the sorted authority-required fields absent or blank in ``actor``.

    A field is complete when it is present and non-blank after
    ``str()``-and-strip normalization, mirroring the authority's own
    ``_nonblank`` treatment of its scalar identity fields.
    ``provenance`` is complete when present and a mapping (the
    authority always builds it as a dict).
    """
    missing: list[str] = []
    for field in _ACTOR_REQUIRED_KEYS:
        if field == "provenance":
            if not isinstance(actor.get(field), Mapping):
                missing.append(field)
            continue
        value = actor.get(field)
        if value is None or not str(value).strip():
            missing.append(field)
            continue
    return sorted(missing)


def _plan_refusal(code: str, message: str, context: dict[str, Any]) -> Failure:
    """Build one preflight-owned refusal with an always-empty write set."""
    context = dict(context)
    context["write_set"] = []
    return _failure(code, message, context)


def _caller_excluded_records(
    excluded_paths: Sequence[str],
) -> tuple[list[dict[str, Any]] | None, Failure | None]:
    """Record caller-declared exclusions verbatim, classified per contract.

    Each declared path is normalized through Leaf 01 (the only
    normalization authority).  A plain declared path records
    ``{"path": ..., "reason_code": "UNREFERENCED", "marker": None}``
    verbatim; a secret-like declared path (Leaf 04 name-only
    classification) records ``"SECRET_REDACTED"`` with the fixed
    ``[REDACTED]`` marker.  No discovery happens: exactly the
    caller-declared entries are returned, in declaration order, with
    no filesystem access of any kind.
    """
    if excluded_paths is None or isinstance(excluded_paths, (str, bytes, Mapping)):
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "excluded_paths must be a sequence of path strings",
            {},
        )
    try:
        declared = list(excluded_paths)
    except TypeError:
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "excluded_paths must be an iterable of path strings",
            {},
        )

    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in declared:
        if not isinstance(raw, str):
            return None, _plan_refusal(
                PREFLIGHT_PLAN_INCONSISTENT,
                "excluded path entry must be a string",
                {"path": raw},
            )
        normalized = normalize_relative_path(raw)
        if normalized is None:
            # Leaf 01's None-refusal contract: the only code a caller
            # may emit for a refused normalization is PATH_ESCAPE with
            # the raw offending value in the message.
            return None, _plan_refusal(
                _PATH_ESCAPE,
                "excluded path is not a safe task-root-relative path",
                {"path": raw},
            )
        if normalized in seen:
            return None, _plan_refusal(
                PREFLIGHT_PLAN_INCONSISTENT,
                "duplicate declared excluded path",
                {"path": normalized},
            )
        seen.add(normalized)
        secret = classify_secret_like_source(normalized)
        if secret["secret_like"]:
            records.append(
                {
                    "path": normalized,
                    "reason_code": SECRET_REDACTED,
                    "marker": _REDACTED_MARKER,
                }
            )
        else:
            records.append(
                {
                    "path": normalized,
                    "reason_code": UNREFERENCED,
                    "marker": None,
                }
            )
    return records, None


def _preflight_order_failure(failure: Failure | None) -> Failure | None:
    """Annotate a pre-generation member refusal with an empty write set.

    The member leaf's failure dict is copied — never mutated — and its
    code and message are propagated verbatim with the owning leaf's
    code; only the empty ``write_set`` annotation is added, exactly as
    the design's pre-generation fail-closed statement requires.
    """
    if failure is None:
        return None
    propagated: Failure = {
        "code": failure["code"],
        "message": failure["message"],
        "context": failure["context"],
    }
    if isinstance(propagated["context"], dict):
        context = dict(propagated["context"])
        context["write_set"] = []
        propagated["context"] = context
    else:
        propagated["context"] = {"write_set": []}
    return propagated


def preflight_capture_plan(
    task_root: str | Path,
    *,
    source_files: Sequence[str | Mapping[str, Any]] = (),
    excluded_paths: Sequence[str] = (),
    authorized_roots: Sequence[str | Path] = (),
    input_dir: str = "input",
    input_digests: bool = True,
    actor: Mapping[str, Any] | None = None,
    captured_at: datetime | None = None,
) -> tuple[dict[str, Any] | None, Failure | None]:
    """Compose the read-only prechecks into one closed pre-generation plan.

    This is the final pre-generation gate (source-capture design Leaf
    13, the composition of stages A–C of the ordering invariant).  It
    composes the already-implemented read-only leaves — 02 (root
    resolution), 03 (spec validation), 04 (secret classification), 06
    (input inventory) and 07 (source routing) — in exactly the mandated
    order, then derives stored tails, checks their uniqueness, and
    validates the actor identity, before any generation allocation or
    envelope write exists.

    On success the return is ``(plan, None)`` where ``plan`` is the
    closed ``CapturePlan`` record with exactly these top-level keys:

    * ``abs_root`` — the absolute authorized task root (Leaf 02);
    * ``actor`` — the complete identity record (complete per the
      ``phase3/identity.build_identity()`` contract; supplied verbatim
      by the caller, or built once through the authority when not
      supplied);
    * ``specs`` — the ordered closed ``SourceSpec`` records (Leaf 03);
    * ``excluded_records`` — caller-declared exclusions recorded
      verbatim with ``reason_code`` ``UNREFERENCED`` or
      ``SECRET_REDACTED`` as applicable (Leaf 04 classification for
      secret-like names);
    * ``input_inventory`` — the lstat-only inventory record and
      ``input_present`` (Leaf 06, honoring ``input_dir`` and
      ``input_digests``);
    * ``routed`` — exactly ``{"spec": SourceSpec, "kind": "regular" |
      "symlink"}`` per active source (Leaf 07), preserving spec order;
    * ``stored_tails`` — each active spec's derived stored tail
      (``<category-dir>/<basename>``) mapped to exactly one original
      path (``stored_tails[stored_tail] == spec["path"]``);
    * ``moment`` — the supplied ``captured_at`` verbatim, or exactly
      one ``datetime.now(timezone.utc)`` value created once for the
      whole plan.

    On refusal the return is ``(None, Failure)``:

    * member-leaf failures (``ROOT_*``, ``INVALID_SOURCE_SPEC`` /
      ``PATH_ESCAPE``, ``INPUT_UNREADABLE``, ``SOURCE_*``) propagate
      verbatim with their owning leaf's code — never translated —
      annotated with an empty ``write_set``;
    * a secret-like *active* source refuses with the Leaf 04
      ``SECRET_REDACTED`` failure verbatim (secret-like active sources
      are never captured);
    * two active specs mapping to the same stored tail refuse with
      ``PREFLIGHT_STORED_PATH_COLLISION``;
    * a spec both active and excluded (or any other self-contradictory
      declaration) refuses with ``PREFLIGHT_PLAN_INCONSISTENT``;
    * a missing or incomplete actor identity refuses with
      ``PREFLIGHT_ACTOR_INCOMPLETE`` — a partial fallback identity is
      never constructed (Step 02A correction, design §6 item 2).

    The function is strictly read-only: the only filesystem operations
    are the read-only operations delegated to Leaves 02, 04, 06 and 07
    and their existing helpers.  No generation directory is allocated,
    no envelope is created, no source or input byte is mutated, no
    manifest, path-map, journal, event, receipt, projection,
    controller, or subtask record is built or written.
    """
    # ---- Stage 1: authorized root resolution (Leaf 02). -----------------
    abs_root, root_failure = resolve_authorized_task_root(
        task_root, authorized_roots
    )
    if root_failure is not None:
        return None, _preflight_order_failure(root_failure)
    if abs_root is None:
        # Defensive: a member leaf violating its (value, failure)
        # contract is an internally inconsistent plan, never a pass.
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "root resolution returned neither a root nor a failure",
            {},
        )

    # ---- Stage 2: source spec validation (Leaf 03). ----------------------
    specs, spec_failure = validate_source_spec(source_files)
    if spec_failure is not None:
        return None, _preflight_order_failure(spec_failure)
    if specs is None:
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "source spec validation returned neither specs nor a failure",
            {},
        )

    # ---- Stage 3: caller-declared exclusions (Leaves 01 + 04). -----------
    excluded_records, excluded_failure = _caller_excluded_records(excluded_paths)
    if excluded_failure is not None:
        return None, excluded_failure
    if excluded_records is None:
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "excluded record construction returned neither records nor a"
            " failure",
            {},
        )

    # ---- Stage 4: secret classification of active sources (Leaf 04). -----
    active_paths = {spec["path"] for spec in specs}
    excluded_paths_set = {record["path"] for record in excluded_records}
    overlap = sorted(active_paths & excluded_paths_set)
    if overlap:
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "a source is declared both active and excluded",
            {"paths": overlap},
        )
    for spec in specs:
        classification = classify_secret_like_source(
            spec["path"], override=spec["secret_like"]
        )
        if classification["secret_like"]:
            # Leaf 04 owns this refusal; propagate it verbatim.
            return None, _preflight_order_failure(classification["refusal"])

    # ---- Stage 5: input inventory (Leaf 06). -----------------------------
    # Leaf 06's contract: ``input_rel`` must not be ``upgrade-source``
    # or inside it, validated by this caller (Leaf 13).  A declared
    # input area that is the historical capture area is a
    # self-contradictory plan, refused with this leaf's own
    # plan-inconsistency code; every other input-area failure comes
    # from Leaf 06 itself and propagates verbatim.
    if not isinstance(input_dir, str) or not input_dir.strip():
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "input_dir must be a non-empty string",
            {"input_dir": input_dir},
        )
    normalized_input_dir = normalize_relative_path(input_dir)
    if normalized_input_dir is None:
        # Leaf 01's None-refusal contract: the only code a caller may
        # emit for a refused normalization is PATH_ESCAPE with the raw
        # offending value in the message.
        return None, _plan_refusal(
            _PATH_ESCAPE,
            "input_dir is not a safe task-root-relative directory",
            {"input_dir": input_dir},
        )
    if (
        normalized_input_dir == _GENERATION_PARENT_NAME
        or normalized_input_dir.startswith(f"{_GENERATION_PARENT_NAME}/")
    ):
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "input_dir is the reserved historical capture area",
            {"input_dir": input_dir},
        )
    input_inventory, input_failure, input_present = scan_input_lstat(
        abs_root, normalized_input_dir, digests_enabled=input_digests
    )
    if input_failure is not None:
        return None, _preflight_order_failure(input_failure)
    if input_inventory is None:
        return None, _plan_refusal(
            PREFLIGHT_PLAN_INCONSISTENT,
            "input inventory returned neither a record nor a failure",
            {},
        )

    # ---- Stage 6: source routing (Leaf 07). ------------------------------
    routed: list[dict[str, Any]] = []
    stored_tails: dict[str, str] = {}
    for spec in specs:
        kind, source_failure = precheck_regular_source(abs_root, spec)
        if source_failure is not None:
            return None, _preflight_order_failure(source_failure)
        if kind not in (_SOURCE_ROUTE_REGULAR, _SOURCE_ROUTE_SYMLINK):
            # Defensive: a member leaf violating its (value, failure)
            # contract is an internally inconsistent plan, never a pass.
            return None, _plan_refusal(
                PREFLIGHT_PLAN_INCONSISTENT,
                "source routing returned neither a kind nor a failure",
                {"path": spec["path"]},
            )
        routed.append({"spec": spec, "kind": kind})
        tail = _stored_tail_of(spec)
        if tail in stored_tails:
            return None, _plan_refusal(
                PREFLIGHT_STORED_PATH_COLLISION,
                "two active sources map to the same stored tail",
                {
                    "stored_tail": tail,
                    "paths": sorted((stored_tails[tail], spec["path"])),
                },
            )
        stored_tails[tail] = spec["path"]

    # ---- Stage 7: actor completeness (identity authority). ---------------
    actor_record: dict[str, Any] | None = None
    if actor is not None:
        if not isinstance(actor, Mapping):
            return None, _plan_refusal(
                PREFLIGHT_ACTOR_INCOMPLETE,
                "actor must be a mapping",
                {"actor_type": type(actor).__name__},
            )
        missing = _actor_missing_fields(actor)
        if missing:
            return None, _plan_refusal(
                PREFLIGHT_ACTOR_INCOMPLETE,
                "actor identity is missing required fields and no partial"
                " fallback identity is constructed",
                {"missing_fields": missing},
            )
        actor_record = dict(actor)
    else:
        try:
            identity_module = _load_identity_module()
            built = identity_module.build_identity()
        except Exception:
            # No partial fallback identity is ever recorded (Step 02A
            # correction, design §6 item 2); a failed identity build is
            # an incomplete-actor refusal, full stop.
            return None, _plan_refusal(
                PREFLIGHT_ACTOR_INCOMPLETE,
                "actor identity could not be established and no partial"
                " fallback identity is constructed",
                {"identity_error": True},
            )
        missing = _actor_missing_fields(built)
        if missing:
            return None, _plan_refusal(
                PREFLIGHT_ACTOR_INCOMPLETE,
                "built actor identity is missing required fields and no"
                " partial fallback identity is constructed",
                {"missing_fields": missing},
            )
        actor_record = dict(built)

    # ---- Stage 8: one moment for the whole plan. -------------------------
    if captured_at is not None:
        if not isinstance(captured_at, datetime):
            return None, _plan_refusal(
                PREFLIGHT_PLAN_INCONSISTENT,
                "captured_at must be a datetime",
                {"captured_at_type": type(captured_at).__name__},
            )
        moment = captured_at
    else:
        moment = datetime.now(timezone.utc)

    # ---- Stage 9: closed consistent plan. ---------------------------------
    plan: dict[str, Any] = {
        "abs_root": abs_root,
        "actor": actor_record,
        "specs": specs,
        "excluded_records": excluded_records,
        "input_inventory": input_inventory,
        "input_present": input_present,
        "routed": routed,
        "stored_tails": stored_tails,
        "moment": moment,
    }
    return plan, None


# Leaf 15 — readback_source_snapshot


def _readback_mismatch(
    predicate: str | None,
    message: str,
    context: dict[str, Any] | None = None,
) -> Failure:
    """Build this leaf's one closed ``READBACK_MISMATCH`` failure.

    ``predicate`` names the failing readback predicate — one of the
    nine closed ``ReadbackReport`` predicate names — or ``None`` when
    the refusal happened before any predicate could be evaluated (an
    unusable root or malformed facts).  ``write_set`` is always the
    empty list: this leaf performs no write of any kind, for success or
    for refusal, so no failure context may ever imply one.
    """
    merged: dict[str, Any] = {"failing_predicate": predicate, "write_set": []}
    if context:
        merged.update(context)
    return _failure(READBACK_MISMATCH, message, merged)


def _readback_is_normalized_rel(value: Any) -> bool:
    """True when ``value`` is a non-empty normalized relative POSIX path.

    The same closed form every other leaf enforces — no leading
    separator, no NUL byte, no backslash, and no empty, ``.`` or
    ``..`` component — so every path joined under the task root stays
    inside it by construction.
    """
    if not isinstance(value, str) or not value:
        return False
    if value.startswith("/") or _NUL in value or "\\" in value:
        return False
    return all(part not in ("", ".", "..") for part in value.split("/"))


def _readback_is_hex_digest(value: Any) -> bool:
    """True when ``value`` is a 64-character lowercase hex digest."""
    return isinstance(value, str) and bool(_SHA256_PATTERN.fullmatch(value))


def _readback_is_sequence(value: Any) -> bool:
    """True when ``value`` is a sequence, never a bare string/bytes."""
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _readback_is_nonempty_str(value: Any) -> bool:
    """True when ``value`` is a non-empty string."""
    return isinstance(value, str) and bool(value)


def _validate_snapshot_facts(facts: Any) -> str | None:
    """Validate the closed ``SnapshotFacts`` record, purely in memory.

    Returns ``None`` when the record carries exactly the closed shape,
    or one bounded error description when it does not; the caller then
    refuses with ``READBACK_MISMATCH`` before any filesystem access,
    and no fallback report is ever constructed from malformed facts.
    """
    if not isinstance(facts, Mapping):
        return "facts is not a mapping"
    if set(facts.keys()) != _SNAPSHOT_FACTS_KEYS:
        return "facts does not carry exactly the SnapshotFacts keys"
    if not _readback_is_normalized_rel(facts["generation_rel"]):
        return "generation_rel is not a normalized relative path"
    for name in ("manifest", "path_map"):
        summary = facts[name]
        if not isinstance(summary, Mapping):
            return f"{name} summary is not a mapping"
        if set(summary.keys()) != _AUTHORITY_FACT_KEYS:
            return f"{name} summary does not carry exactly the closed keys"
        if not _readback_is_normalized_rel(summary["relative_path"]):
            return f"{name} relative_path is not a normalized relative path"
        if not _readback_is_hex_digest(summary["digest"]):
            return (
                f"{name} digest is not a 64-character lowercase hex digest"
            )
        if not isinstance(summary["record"], Mapping):
            return f"{name} record is not a mapping"
    if not _readback_is_sequence(facts["captured_files"]):
        return "captured_files is not a sequence"
    for record in facts["captured_files"]:
        if not isinstance(record, Mapping) or set(record.keys()) != (
            _CAPTURED_FILE_KEYS
        ):
            return (
                "a captured_files record does not carry exactly the "
                "CapturedFile keys"
            )
        if not _readback_is_normalized_rel(record["path"]):
            return "a captured_files path is not a normalized relative path"
        if not _readback_is_normalized_rel(record["stored_rel"]):
            return (
                "a captured_files stored_rel is not a normalized relative "
                "path"
            )
        if not _readback_is_hex_digest(record["sha256"]):
            return (
                "a captured_files sha256 is not a 64-character lowercase "
                "hex digest"
            )
        if not _readback_is_nonempty_str(record["category"]):
            return "a captured_files category is not a non-empty string"
        if record["reason"] is not None and not isinstance(
            record["reason"], str
        ):
            return "a captured_files reason is neither a string nor None"
        size = record["size"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            return "a captured_files size is not a non-negative int"
    if not _readback_is_sequence(facts["relocated_links"]):
        return "relocated_links is not a sequence"
    for record in facts["relocated_links"]:
        if not isinstance(record, Mapping) or set(record.keys()) != (
            _RELOCATED_LINK_KEYS
        ):
            return (
                "a relocated_links record does not carry exactly the "
                "RelocatedLink keys"
            )
        fields = (
            "path",
            "category",
            "original_link_text",
            "relocated_link_text",
            "stored_rel",
        )
        for field in fields:
            if not _readback_is_nonempty_str(record[field]):
                return f"a relocated_links {field} is not a non-empty string"
        if record["link_kind"] not in (_LINK_KIND_RELATIVE, _LINK_KIND_ABSOLUTE):
            return (
                "a relocated_links link_kind is neither 'relative' nor "
                "'absolute'"
            )
        if not _readback_is_normalized_rel(record["path"]):
            return "a relocated_links path is not a normalized relative path"
        if not _readback_is_normalized_rel(record["stored_rel"]):
            return (
                "a relocated_links stored_rel is not a normalized relative "
                "path"
            )
    if not _readback_is_sequence(facts["manifest_file_entries"]):
        return "manifest_file_entries is not a sequence"
    for entry in facts["manifest_file_entries"]:
        if not isinstance(entry, Mapping) or set(entry.keys()) != set(
            _MANIFEST_FILE_ENTRY_KEYS
        ):
            return (
                "a manifest_file_entries record does not carry exactly the "
                "closed keys"
            )
        if not _readback_is_nonempty_str(entry["path_map_binding"]):
            return (
                "a manifest file entry path_map_binding is not a non-empty "
                "string"
            )
        if not _readback_is_normalized_rel(entry["original_relative_path"]):
            return (
                "a manifest file entry original_relative_path is not a "
                "normalized relative path"
            )
        if not _readback_is_normalized_rel(entry["stored_relative_path"]):
            return (
                "a manifest file entry stored_relative_path is not a "
                "normalized relative path"
            )
        if not _readback_is_hex_digest(entry["sha256"]):
            return (
                "a manifest file entry sha256 is not a 64-character "
                "lowercase hex digest"
            )
        if entry["file_type"] != "regular":
            return "a manifest file entry file_type is not 'regular'"
    if not _readback_is_sequence(facts["manifest_symlink_entries"]):
        return "manifest_symlink_entries is not a sequence"
    for entry in facts["manifest_symlink_entries"]:
        if not isinstance(entry, Mapping) or set(entry.keys()) != set(
            _SYMLINK_MANIFEST_ENTRY_KEYS
        ):
            return (
                "a manifest_symlink_entries record does not carry exactly "
                "the closed keys"
            )
        if not _readback_is_nonempty_str(entry["path_map_binding"]):
            return (
                "a manifest symlink entry path_map_binding is not a "
                "non-empty string"
            )
        if not _readback_is_normalized_rel(entry["link_object_path"]):
            return (
                "a manifest symlink entry link_object_path is not a "
                "normalized relative path"
            )
        if not _readback_is_normalized_rel(entry["stored_relative_path"]):
            return (
                "a manifest symlink entry stored_relative_path is not a "
                "normalized relative path"
            )
        if not _readback_is_nonempty_str(entry["relocated_link_text"]):
            return (
                "a manifest symlink entry relocated_link_text is not a "
                "non-empty string"
            )
        if entry["link_kind"] not in (_LINK_KIND_RELATIVE, _LINK_KIND_ABSOLUTE):
            return (
                "a manifest symlink entry link_kind is neither 'relative' "
                "nor 'absolute'"
            )
    if not _readback_is_sequence(facts["path_map_bindings"]):
        return "path_map_bindings is not a sequence"
    for binding in facts["path_map_bindings"]:
        if not isinstance(binding, Mapping):
            return "a path_map_bindings record is not a mapping"
        keys = set(binding.keys())
        if keys == set(_PATH_MAP_BINDING_KEYS):
            if binding["object_kind"] != "regular":
                return "a regular path-map binding object_kind is not 'regular'"
            if not _readback_is_hex_digest(binding["sha256"]):
                return (
                    "a regular path-map binding sha256 is not a "
                    "64-character lowercase hex digest"
                )
        elif keys == set(_SYMLINK_PATH_MAP_BINDING_KEYS):
            if binding["object_kind"] != "symlink":
                return "a symlink path-map binding object_kind is not 'symlink'"
            if not _readback_is_nonempty_str(binding["relocated_link_text"]):
                return (
                    "a symlink path-map binding relocated_link_text is not "
                    "a non-empty string"
                )
        else:
            return (
                "a path_map_bindings record does not carry exactly a closed "
                "binding key set"
            )
        if not _readback_is_nonempty_str(binding["binding_id"]):
            return "a path_map_bindings binding_id is not a non-empty string"
        if not _readback_is_normalized_rel(binding["original_relative_path"]):
            return (
                "a path_map_bindings original_relative_path is not a "
                "normalized relative path"
            )
        if not _readback_is_normalized_rel(binding["stored_relative_path"]):
            return (
                "a path_map_bindings stored_relative_path is not a "
                "normalized relative path"
            )
    if not _readback_is_normalized_rel(facts["input_rel"]):
        return "input_rel is not a normalized relative path"
    if not isinstance(facts["input_present"], bool):
        return "input_present is not a bool"
    return None


def _readback_read_regular(path: Path) -> tuple[bytes | None, str | None]:
    """Read one object's bytes as a regular file, strictly no-follow.

    Returns ``(bytes, None)`` only when the object lstats as a regular
    file, opens through a no-follow descriptor, and matches that same
    lstat identity after opening; otherwise ``(None, reason)`` with a
    bounded reason string.  Never writes, never follows a symlink final
    component, and never opens a non-regular object (a symlink, FIFO,
    or missing object fails at the lstat step before any open).
    """
    try:
        inspected = os.lstat(path)
    except (OSError, ValueError) as original:
        return None, f"lstat: {original}"
    if not stat.S_ISREG(inspected.st_mode):
        return None, "object is not a regular file"
    try:
        fd = os.open(path, _OPEN_READ_NOFOLLOW_FLAGS)
    except (OSError, ValueError) as original:
        return None, f"open: {original}"
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (
            opened.st_dev,
            opened.st_ino,
        ) != (inspected.st_dev, inspected.st_ino):
            return None, "opened object is not the inspected regular file"
        return _all_bytes(fd), None
    except OSError as original:
        return None, f"read: {original}"
    finally:
        os.close(fd)


def _readback_authority(
    root: Path,
    summary: Mapping[str, Any],
    digest_predicate: str,
    roundtrip_predicate: str,
) -> tuple[bool, bool, Failure | None]:
    """Verify one authority file's byte digest and JSON round-trip.

    Reads the stored bytes no-follow, requires their SHA-256 to equal
    ``summary["digest"]`` (the ``digest_predicate``), and requires
    ``json.loads`` of those bytes to equal ``summary["record"]`` (the
    ``roundtrip_predicate``).  Returns ``(True, True, None)`` when both
    hold; any read error or digest mismatch fails the digest predicate,
    and any parse failure or round-trip mismatch fails the round-trip
    predicate.  Never repairs, rewrites, or deletes the stored file.
    """
    relative_path = summary["relative_path"]
    stored_bytes, error = _readback_read_regular(root / relative_path)
    if stored_bytes is None:
        return False, False, _readback_mismatch(
            digest_predicate,
            f"readback predicate {digest_predicate} failed: "
            f"authority bytes could not be read ({error})",
            {"relative_path": relative_path, "reason": error},
        )
    stored_digest = hashlib.sha256(stored_bytes).hexdigest()
    if stored_digest != summary["digest"]:
        return False, False, _readback_mismatch(
            digest_predicate,
            f"readback predicate {digest_predicate} failed: "
            "stored digest does not equal the recorded digest",
            {
                "relative_path": relative_path,
                "recorded_sha256": summary["digest"],
                "stored_sha256": stored_digest,
            },
        )
    try:
        parsed = json.loads(stored_bytes)
    except (UnicodeDecodeError, ValueError) as original:
        return True, False, _readback_mismatch(
            roundtrip_predicate,
            f"readback predicate {roundtrip_predicate} failed: "
            f"stored bytes are not parseable JSON ({original})",
            {"relative_path": relative_path, "reason": str(original)},
        )
    if not _mapping_equal(parsed, summary["record"]):
        return True, False, _readback_mismatch(
            roundtrip_predicate,
            f"readback predicate {roundtrip_predicate} failed: "
            "parsed JSON does not equal the recorded mapping",
            {"relative_path": relative_path},
        )
    return True, True, None


def readback_source_snapshot(
    abs_root: Path,
    facts: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, Failure | None]:
    """Verify one completed source snapshot, strictly read-only.

    Input: ``abs_root`` — the authorized task root the snapshot lives
    under — and ``facts`` — the closed ``SnapshotFacts`` record produced
    by Leaf 14: ``{"generation_rel": str, "manifest": {"relative_path":
    str, "digest": str, "record": Mapping}, "path_map": {…same shape…},
    "captured_files": Sequence[CapturedFile], "relocated_links":
    Sequence[RelocatedLink], "manifest_file_entries":
    Sequence[Mapping], "manifest_symlink_entries": Sequence[Mapping],
    "path_map_bindings": Sequence[Mapping], "input_rel": str,
    "input_present": bool}``.  Malformed facts (or an unusable root)
    refuse before any filesystem access; no fallback report that
    claims success is ever constructed.

    On success the return is ``(report, None)`` where ``report`` is the
    closed ``ReadbackReport`` with exactly these ten keys:
    ``manifest_digest_verified``, ``manifest_roundtrip_verified``,
    ``path_map_digest_verified``, ``path_map_roundtrip_verified``,
    ``captured_files_verified``, ``source_files_unchanged``,
    ``symlink_objects_verified``, ``path_map_coherent``,
    ``input_retained_in_place``, and ``ok`` — where ``ok`` is exactly
    the conjunction of the nine predicates, all ``True`` on success.

    On refusal the return is ``(None, Failure)`` with exactly one code,
    this leaf's single-member family ``READBACK_MISMATCH``: any read
    error, missing object, digest mismatch, JSON round-trip mismatch,
    source mutation, link-text mismatch, missing binding, or removed
    input directory — with the failing predicate named in both the
    message and ``context["failing_predicate"]``.  Nothing is ever
    repaired, recaptured, deleted, overwritten, or written, and the
    mismatch is never translated to another family.

    The predicates, evaluated in this closed order:

    1. ``manifest_digest_verified`` — the SHA-256 of the stored
       ``source-manifest.json`` bytes equals the recorded digest;
    2. ``manifest_roundtrip_verified`` — ``json.loads`` of those bytes
       equals the recorded manifest mapping;
    3. ``path_map_digest_verified`` and 4.
       ``path_map_roundtrip_verified`` — the same two checks for
       ``path-map.json``;
    5. ``captured_files_verified`` — every ``CapturedFile`` stored path
       lstats S_ISREG, its byte digest equals the captured digest, and
       the corresponding manifest file entry agrees on digest and
       stored path;
    6. ``source_files_unchanged`` — every original regular source
       remains regular with unchanged size/digest, and every original
       symlink remains a symlink with unchanged literal link text;
    7. ``symlink_objects_verified`` — every relocated stored link
       lstats S_ISLNK and its ``readlink`` text equals the relocated
       link text;
    8. ``path_map_coherent`` — every manifest file/symlink entry's
       ``path_map_binding`` resolves to exactly one binding with
       matching stored path, digest or link text, and object kind;
    9. ``input_retained_in_place`` — the input directory still exists
       in place when the facts state an input was present.

    The read/write boundary is closed.  Allowed reads: ``lstat`` on the
    source, stored, authority, and input objects; ``readlink`` on the
    source and stored symlink objects; bounded no-follow byte reads and
    SHA-256 digest computation; JSON parsing of the two authority
    files; in-memory comparison of facts, entries, and bindings.
    Symlink targets are never followed, opened, stat'ed, resolved, or
    inspected — every object is checked as the object it is.  The
    input ``facts`` mapping is never mutated.
    """
    # 0. Closed input validation before any filesystem access.
    try:
        root = Path(os.fspath(abs_root))
    except (TypeError, ValueError):
        return None, _readback_mismatch(
            None,
            "abs_root is not a usable path value",
            {"abs_root_type": type(abs_root).__name__},
        )
    root_text = os.fspath(root)
    if _NUL in root_text:
        return None, _readback_mismatch(None, "abs_root contains a NUL byte")
    facts_error = _validate_snapshot_facts(facts)
    if facts_error is not None:
        return None, _readback_mismatch(
            None,
            f"snapshot facts are malformed: {facts_error}",
            {"facts_error": facts_error},
        )

    # 1–2. Manifest byte digest and JSON round-trip.
    (
        manifest_digest_verified,
        manifest_roundtrip_verified,
        authority_failure,
    ) = _readback_authority(
        root,
        facts["manifest"],
        "manifest_digest_verified",
        "manifest_roundtrip_verified",
    )
    if authority_failure is not None:
        return None, authority_failure

    # 3–4. Path-map byte digest and JSON round-trip.
    (
        path_map_digest_verified,
        path_map_roundtrip_verified,
        path_map_failure,
    ) = _readback_authority(
        root,
        facts["path_map"],
        "path_map_digest_verified",
        "path_map_roundtrip_verified",
    )
    if path_map_failure is not None:
        return None, path_map_failure

    # 5. Captured regular files: stored objects are real regular files
    #    whose digests equal both the captured record and its manifest
    #    file entry.
    file_entries = list(facts["manifest_file_entries"])
    for captured_record in facts["captured_files"]:
        original_rel = captured_record["path"]
        matches = [
            entry
            for entry in file_entries
            if entry["original_relative_path"] == original_rel
        ]
        if len(matches) != 1:
            return None, _readback_mismatch(
                "captured_files_verified",
                "readback predicate captured_files_verified failed: "
                "a captured file does not resolve to exactly one "
                "manifest file entry",
                {"path": original_rel, "matching_entries": len(matches)},
            )
        entry = matches[0]
        if (
            entry["sha256"] != captured_record["sha256"]
            or entry["stored_relative_path"] != captured_record["stored_rel"]
        ):
            return None, _readback_mismatch(
                "captured_files_verified",
                "readback predicate captured_files_verified failed: "
                "the manifest file entry disagrees with the captured "
                "record",
                {"path": original_rel},
            )
        stored_rel = captured_record["stored_rel"]
        stored_bytes, stored_error = _readback_read_regular(root / stored_rel)
        if stored_bytes is None:
            return None, _readback_mismatch(
                "captured_files_verified",
                "readback predicate captured_files_verified failed: "
                f"stored file could not be read ({stored_error})",
                {
                    "path": original_rel,
                    "stored_rel": stored_rel,
                    "reason": stored_error,
                },
            )
        stored_digest = hashlib.sha256(stored_bytes).hexdigest()
        if stored_digest != captured_record["sha256"]:
            return None, _readback_mismatch(
                "captured_files_verified",
                "readback predicate captured_files_verified failed: "
                "stored file digest does not equal the captured digest",
                {
                    "path": original_rel,
                    "stored_rel": stored_rel,
                    "recorded_sha256": captured_record["sha256"],
                    "stored_sha256": stored_digest,
                },
            )
    captured_files_verified = True

    # 6. Original source objects: regular sources keep their size and
    #    digest, symlink sources keep their literal link text.  Only the
    #    objects are inspected — never any target they name.
    for captured_record in facts["captured_files"]:
        source_rel = captured_record["path"]
        source_bytes, source_error = _readback_read_regular(
            root / source_rel
        )
        if source_bytes is None:
            return None, _readback_mismatch(
                "source_files_unchanged",
                "readback predicate source_files_unchanged failed: "
                f"an original regular source could not be read "
                f"({source_error})",
                {"path": source_rel, "reason": source_error},
            )
        source_digest = hashlib.sha256(source_bytes).hexdigest()
        if (
            source_digest != captured_record["sha256"]
            or len(source_bytes) != captured_record["size"]
        ):
            return None, _readback_mismatch(
                "source_files_unchanged",
                "readback predicate source_files_unchanged failed: "
                "an original regular source changed after capture",
                {
                    "path": source_rel,
                    "recorded_size": captured_record["size"],
                    "readback_size": len(source_bytes),
                    "recorded_sha256": captured_record["sha256"],
                    "readback_sha256": source_digest,
                },
            )
    for link_record in facts["relocated_links"]:
        source_rel = link_record["path"]
        source_abs = root / source_rel
        try:
            source_lstat = os.lstat(source_abs)
        except (OSError, ValueError) as original:
            return None, _readback_mismatch(
                "source_files_unchanged",
                "readback predicate source_files_unchanged failed: "
                f"an original symlink could not be inspected ({original})",
                {"path": source_rel, "reason": str(original)},
            )
        if not stat.S_ISLNK(source_lstat.st_mode):
            return None, _readback_mismatch(
                "source_files_unchanged",
                "readback predicate source_files_unchanged failed: "
                "an original source is no longer a symbolic link",
                {
                    "path": source_rel,
                    "mode_type": stat.S_IFMT(source_lstat.st_mode),
                },
            )
        try:
            source_text = os.readlink(source_abs)
        except (OSError, ValueError) as original:
            return None, _readback_mismatch(
                "source_files_unchanged",
                "readback predicate source_files_unchanged failed: "
                f"an original symlink text could not be read ({original})",
                {"path": source_rel, "reason": str(original)},
            )
        if source_text != link_record["original_link_text"]:
            return None, _readback_mismatch(
                "source_files_unchanged",
                "readback predicate source_files_unchanged failed: "
                "an original symlink changed its literal link text",
                {
                    "path": source_rel,
                    "recorded_link_text": link_record["original_link_text"],
                    "readback_link_text": source_text,
                },
            )
    source_files_unchanged = True

    # 7. Relocated stored symlink objects: real links with the exact
    #    relocated link text.
    for link_record in facts["relocated_links"]:
        stored_rel = link_record["stored_rel"]
        stored_abs = root / stored_rel
        try:
            stored_lstat = os.lstat(stored_abs)
        except (OSError, ValueError) as original:
            return None, _readback_mismatch(
                "symlink_objects_verified",
                "readback predicate symlink_objects_verified failed: "
                f"a stored link could not be inspected ({original})",
                {"stored_rel": stored_rel, "reason": str(original)},
            )
        if not stat.S_ISLNK(stored_lstat.st_mode):
            return None, _readback_mismatch(
                "symlink_objects_verified",
                "readback predicate symlink_objects_verified failed: "
                "a stored link object is not a symbolic link",
                {
                    "stored_rel": stored_rel,
                    "mode_type": stat.S_IFMT(stored_lstat.st_mode),
                },
            )
        try:
            stored_text = os.readlink(stored_abs)
        except (OSError, ValueError) as original:
            return None, _readback_mismatch(
                "symlink_objects_verified",
                "readback predicate symlink_objects_verified failed: "
                f"a stored link text could not be read ({original})",
                {"stored_rel": stored_rel, "reason": str(original)},
            )
        if stored_text != link_record["relocated_link_text"]:
            return None, _readback_mismatch(
                "symlink_objects_verified",
                "readback predicate symlink_objects_verified failed: "
                "a stored link text does not equal the relocated text",
                {
                    "stored_rel": stored_rel,
                    "recorded_link_text": link_record["relocated_link_text"],
                    "readback_link_text": stored_text,
                },
            )
    symlink_objects_verified = True

    # 8. Path-map coherence: every manifest entry's binding id resolves
    #    to exactly one binding with matching stored path, digest or
    #    link text, and object kind.
    bindings_by_id: dict[str, list[Mapping[str, Any]]] = {}
    for binding in facts["path_map_bindings"]:
        bindings_by_id.setdefault(binding["binding_id"], []).append(binding)
    for entry in file_entries:
        binding_id = entry["path_map_binding"]
        matches = bindings_by_id.get(binding_id, [])
        if len(matches) != 1:
            return None, _readback_mismatch(
                "path_map_coherent",
                "readback predicate path_map_coherent failed: "
                "a manifest file entry's path_map_binding does not "
                "resolve to exactly one path-map binding",
                {
                    "binding_id": binding_id,
                    "matching_bindings": len(matches),
                },
            )
        binding = matches[0]
        if (
            binding["object_kind"] != "regular"
            or binding["stored_relative_path"] != entry["stored_relative_path"]
            or binding["sha256"] != entry["sha256"]
        ):
            return None, _readback_mismatch(
                "path_map_coherent",
                "readback predicate path_map_coherent failed: "
                "a path-map binding disagrees with its manifest file "
                "entry",
                {"binding_id": binding_id},
            )
    for entry in facts["manifest_symlink_entries"]:
        binding_id = entry["path_map_binding"]
        matches = bindings_by_id.get(binding_id, [])
        if len(matches) != 1:
            return None, _readback_mismatch(
                "path_map_coherent",
                "readback predicate path_map_coherent failed: "
                "a manifest symlink entry's path_map_binding does not "
                "resolve to exactly one path-map binding",
                {
                    "binding_id": binding_id,
                    "matching_bindings": len(matches),
                },
            )
        binding = matches[0]
        if (
            binding["object_kind"] != "symlink"
            or binding["stored_relative_path"] != entry["stored_relative_path"]
            or binding["relocated_link_text"] != entry["relocated_link_text"]
        ):
            return None, _readback_mismatch(
                "path_map_coherent",
                "readback predicate path_map_coherent failed: "
                "a path-map binding disagrees with its manifest symlink "
                "entry",
                {"binding_id": binding_id},
            )
    path_map_coherent = True

    # 9. Input retention: the input directory still exists in place
    #    when the facts state an input was present; when the facts
    #    state none was present, no retention expectation exists.
    if facts["input_present"]:
        input_abs = root / facts["input_rel"]
        try:
            input_lstat = os.lstat(input_abs)
        except (OSError, ValueError) as original:
            return None, _readback_mismatch(
                "input_retained_in_place",
                "readback predicate input_retained_in_place failed: "
                f"the input directory could not be inspected ({original})",
                {"input_rel": facts["input_rel"], "reason": str(original)},
            )
        if not stat.S_ISDIR(input_lstat.st_mode):
            return None, _readback_mismatch(
                "input_retained_in_place",
                "readback predicate input_retained_in_place failed: "
                "the input path is no longer a real directory",
                {
                    "input_rel": facts["input_rel"],
                    "mode_type": stat.S_IFMT(input_lstat.st_mode),
                },
            )
    input_retained_in_place = True

    # 10. Closed success report: ok is exactly the conjunction of the
    #     nine predicates (every false path already refused above).
    ok = (
        manifest_digest_verified
        and manifest_roundtrip_verified
        and path_map_digest_verified
        and path_map_roundtrip_verified
        and captured_files_verified
        and source_files_unchanged
        and symlink_objects_verified
        and path_map_coherent
        and input_retained_in_place
    )
    report: dict[str, Any] = {
        "manifest_digest_verified": manifest_digest_verified,
        "manifest_roundtrip_verified": manifest_roundtrip_verified,
        "path_map_digest_verified": path_map_digest_verified,
        "path_map_roundtrip_verified": path_map_roundtrip_verified,
        "captured_files_verified": captured_files_verified,
        "source_files_unchanged": source_files_unchanged,
        "symlink_objects_verified": symlink_objects_verified,
        "path_map_coherent": path_map_coherent,
        "input_retained_in_place": input_retained_in_place,
        "ok": ok,
    }
    return report, None





# Leaf 14 — capture_source_snapshot


def _format_timezone(moment: datetime) -> str:
    """Format one moment's UTC offset as the schema's ``±HH:MM`` form.

    Kept verbatim from the audited Step 02A candidate (design Leaf 14):
    ``moment.strftime("%z")`` yields ``±HHMM`` on every supported
    platform, which is split into ``±HH:MM``; an empty or short offset
    falls back to the UTC literal.
    """
    offset = moment.strftime("%z")
    if len(offset) == 5:
        return f"{offset[:3]}:{offset[3:]}"
    return offset or "+00:00"


def _result_refusal(
    code: str,
    message: str,
    *,
    write_set: Sequence[str] = (),
    generation_preserved: Mapping[str, Any] | None = None,
    manifest: Mapping[str, Any] | None = None,
    path_map: Mapping[str, Any] | None = None,
    readback: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one closed ``legacy-upgrade-source-capture-result`` refusal.

    The base shape is exactly the audited public contract — ``ok``,
    ``code``/``error_code``, ``message``, ``mutation_applied``,
    ``write_set`` and ``exit_code``.  The evidence blocks are attached
    only when they exist: a post-allocation abort always carries
    ``generation_preserved`` and the exact ordered ``write_set``; a
    serialization or readback failure additionally preserves the
    manifest/path-map summaries and the readback report as applicable.
    """
    result: dict[str, Any] = {
        "schema": _RESULT_SCHEMA,
        "version": _RESULT_VERSION,
        "ok": False,
        "code": code,
        "error_code": code,
        "message": message,
        "mutation_applied": False,
        "write_set": list(write_set),
        "exit_code": _EXIT_FAILURE,
    }
    if generation_preserved is not None:
        result["generation_preserved"] = dict(generation_preserved)
    if manifest is not None:
        result["manifest"] = dict(manifest)
    if path_map is not None:
        result["path_map"] = dict(path_map)
    if readback is not None:
        result["readback"] = dict(readback)
    return result


def _propagated_refusal(failure: Failure) -> dict[str, Any]:
    """Convert one pre-generation member refusal into a closed result.

    The member leaf's ``code`` and ``message`` propagate verbatim —
    never translated into ``SOURCE_CAPTURE_ABORTED`` — with an empty
    write set: a pre-generation refusal leaves no ``upgrade-source/``
    tree because Leaf 05 never ran.
    """
    return {
        "schema": _RESULT_SCHEMA,
        "version": _RESULT_VERSION,
        "ok": False,
        "code": failure["code"],
        "error_code": failure["code"],
        "message": failure["message"],
        "mutation_applied": False,
        "write_set": [],
        "exit_code": _EXIT_FAILURE,
    }


def _jsonable(value: Any) -> Any:
    """Convert one internal value to its established external form.

    ``Path`` becomes ``str`` and ``datetime`` becomes ``isoformat()``
    so the closed result is JSON-serializable without changing any
    canonical manifest/path-map record; mappings and sequences convert
    recursively, and every other value passes through unchanged.
    """
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def capture_source_snapshot(
    task_root: str | Path,
    *,
    source_files: Sequence[str | Mapping[str, Any]] = (),
    excluded_paths: Sequence[str] = (),
    task_id: str | None = None,
    task_name: str | None = None,
    source_format: str = "legacy",
    actor: Mapping[str, Any] | None = None,
    authorized_roots: Sequence[str | Path] = (),
    input_dir: str = "input",
    input_digests: bool = True,
    captured_at: datetime | None = None,
    discovered_at: datetime | None = None,
) -> dict[str, Any]:
    """Capture one deterministic, fail-closed source snapshot generation.

    This is the one public orchestration of the source-capture design
    (Leaf 14).  It composes the already-tested leaves in the mandated
    order and performs no filesystem operation of its own:

    1. ``preflight_capture_plan`` (Leaf 13) with the public admission
       parameters — a refusal propagates the member leaf's code
       verbatim with ``write_set == []`` and leaves no
       ``upgrade-source/`` tree;
    2. ``allocate_generation_directory`` (Leaf 05) with the plan's
       ``abs_root`` and the plan's moment;
    3. per routed source, in deterministic plan order,
       ``capture_regular_source_file`` (Leaf 08) for ``"regular"`` and
       ``relocate_source_symlink`` (Leaf 11) for ``"symlink"`` — each
       successful record extends the ordered write set;
    4. dense 1-based manifest indexes through
       ``build_regular_manifest_entry`` (Leaf 09) and
       ``build_symlink_manifest_entry`` (Leaf 12);
    5. the canonical v2 manifest and path-map mappings, serialized
       exactly once through ``serialize_manifest_and_path_map``
       (Leaf 10);
    6. the closed ``SnapshotFacts`` record for Leaf 15;
    7. ``readback_source_snapshot`` (Leaf 15) exactly once — success is
       returned only when the report's ``ok`` is ``True``.

    Any failure after generation allocation — a bounded write, entry
    construction, serialization, or readback failure — returns
    ``SOURCE_CAPTURE_ABORTED`` with the exact ordered ``write_set`` and
    a complete ``generation_preserved`` block; the generation envelope
    and every partial stored object are preserved as evidence and
    never deleted, rolled back, or overwritten.  Original source files
    and ``input/`` always remain in place.

    The returned dictionary is the closed, JSON-serializable
    ``legacy-upgrade-source-capture-result`` v1 record: ``ok``,
    ``code``, ``message``, ``mutation_applied``, ``exit_code``,
    ``write_set``, ``generation``, ``manifest``, ``path_map``,
    ``input_inventory``, ``captured_entries``, ``symlink_entries``,
    ``excluded``, ``readback`` and ``actor``; failures add the
    applicable ``generation_preserved``, ``manifest``, ``path_map`` and
    ``readback`` blocks.
    """
    # ---- Stage A–C: the read-only preflight plan (Leaf 13). ----------
    plan, plan_failure = preflight_capture_plan(
        task_root,
        source_files=source_files,
        excluded_paths=excluded_paths,
        authorized_roots=authorized_roots,
        input_dir=input_dir,
        input_digests=input_digests,
        actor=actor,
        captured_at=captured_at,
    )
    if plan_failure is not None:
        return _propagated_refusal(plan_failure)
    assert plan is not None
    abs_root = plan["abs_root"]
    moment = plan["moment"]

    # ---- Stage D: generation allocation (Leaf 05). --------------------
    allocation, allocation_failure = allocate_generation_directory(
        abs_root, moment
    )
    if allocation_failure is not None:
        # Leaf 05's refusal carries its own established semantics
        # (``GENERATION_CREATE_FAILED``): no partial generation
        # directory was created, so the refusal propagates verbatim
        # with an empty write set, exactly like a pre-generation one.
        return _propagated_refusal(allocation_failure)
    assert allocation is not None
    generation_rel = allocation["generation_rel"]
    generation_id = allocation["generation_id"]
    write_set: list[str] = []
    preserved: dict[str, Any] = {
        "generation_id": generation_id,
        "directory": generation_rel,
        "path": str(allocation["directory"]),
    }

    # ---- Stage D: bounded writes (Leaves 08 and 11). ------------------
    captured_files: list[dict[str, Any]] = []
    relocated_links: list[dict[str, Any]] = []
    for routed in plan["routed"]:
        spec = routed["spec"]
        if routed["kind"] == _SOURCE_ROUTE_SYMLINK:
            link, link_failure = relocate_source_symlink(
                abs_root, spec, generation_rel
            )
            if link is None or link_failure is not None:
                message = (
                    link_failure["message"]
                    if link_failure is not None
                    else "relocate_source_symlink returned neither a"
                    " record nor a failure"
                )
                return _result_refusal(
                    SOURCE_CAPTURE_ABORTED,
                    f"source capture aborted during symlink relocation:"
                    f" {message}",
                    write_set=write_set,
                    generation_preserved=preserved,
                )
            relocated_links.append(link)
            write_set.append(link["stored_rel"])
        else:
            captured, capture_failure = capture_regular_source_file(
                abs_root, spec, generation_rel
            )
            if captured is None or capture_failure is not None:
                message = (
                    capture_failure["message"]
                    if capture_failure is not None
                    else "capture_regular_source_file returned neither a"
                    " record nor a failure"
                )
                return _result_refusal(
                    SOURCE_CAPTURE_ABORTED,
                    f"source capture aborted during regular capture:"
                    f" {message}",
                    write_set=write_set,
                    generation_preserved=preserved,
                )
            captured_files.append(captured)
            write_set.append(captured["stored_rel"])

    # ---- Stage E: entry construction (Leaves 09 and 12). --------------
    # Dense 1-based indexes: files first (in capture order), then
    # symlinks (in relocation order), so fNNN/sNNN and pm-NNN are dense
    # and deterministic for the manifest id below.
    manifest_id = "sm-" + hashlib.sha256(
        f"{abs_root}|{generation_id}".encode("utf-8")
    ).hexdigest()[:8]
    file_entries: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []
    for index, captured in enumerate(captured_files, start=1):
        entry, entry_or_failure = build_regular_manifest_entry(
            captured, manifest_id, index
        )
        if entry is None:
            # Leaf 09's contract: success is exactly ``(entry,
            # binding)``; refusal is ``(None, Failure)`` with the
            # failure on the second slot.
            failure = entry_or_failure
            message = (
                failure["message"]
                if isinstance(failure, Mapping)
                else "build_regular_manifest_entry returned neither an"
                " entry nor a failure"
            )
            return _result_refusal(
                SOURCE_CAPTURE_ABORTED,
                f"source capture aborted during manifest entry"
                f" construction: {message}",
                write_set=write_set,
                generation_preserved=preserved,
            )
        binding = entry_or_failure
        if binding is None:
            return _result_refusal(
                SOURCE_CAPTURE_ABORTED,
                "source capture aborted during manifest entry"
                " construction: binding missing",
                write_set=write_set,
                generation_preserved=preserved,
            )
        file_entries.append(entry)
        bindings.append(binding)
    symlink_entries: list[dict[str, Any]] = []
    for offset, link in enumerate(relocated_links, start=1):
        index = len(captured_files) + offset
        entry, entry_or_failure = build_symlink_manifest_entry(
            link, manifest_id, index
        )
        if entry is None:
            failure = entry_or_failure
            message = (
                failure["message"]
                if isinstance(failure, Mapping)
                else "build_symlink_manifest_entry returned neither an"
                " entry nor a failure"
            )
            return _result_refusal(
                SOURCE_CAPTURE_ABORTED,
                f"source capture aborted during symlink entry"
                f" construction: {message}",
                write_set=write_set,
                generation_preserved=preserved,
            )
        binding = entry_or_failure
        if binding is None:
            return _result_refusal(
                SOURCE_CAPTURE_ABORTED,
                "source capture aborted during symlink entry"
                " construction: binding missing",
                write_set=write_set,
                generation_preserved=preserved,
            )
        symlink_entries.append(entry)
        bindings.append(binding)

    # ---- Stage E: canonical manifest and path-map assembly. -----------
    # ``source_envelope_digest`` is derived from the captured
    # ``stored_rel:sha256`` facts, sorted by stored_rel (the audited
    # candidate's exact convention); ``manifest_readback_ok`` is
    # asserted after Leaf 10's write-time readback and Leaf 15's final
    # verification both succeed (the value below is written into the
    # manifest only because the serialization and readback stages —
    # which this assertion precedes and completes — are the design's
    # owners of its truth).
    envelope_payload = "\n".join(
        f"{item['stored_rel']}:{item['sha256']}"
        for item in sorted(captured_files, key=lambda e: e["stored_rel"])
    )
    source_envelope_digest = hashlib.sha256(
        envelope_payload.encode("utf-8")
    ).hexdigest()
    discovered_iso = (
        discovered_at.isoformat()
        if discovered_at is not None
        else moment.isoformat()
    )
    manifest: dict[str, Any] = {
        "schema": _MANIFEST_SCHEMA,
        "version": _MANIFEST_VERSION,
        "manifest_id": manifest_id,
        "generation": {
            "generation_id": generation_id,
            "directory": generation_rel,
            "captured_at": moment.isoformat(),
            "captured_at_timezone": _format_timezone(moment),
            "upgrade_kind": _UPGRADE_KIND,
            "append_only": True,
            "task_root_unchanged": True,
        },
        "source_task": {
            "task_id": task_id,
            "task_name": task_name or abs_root.name,
            "root": str(abs_root),
            "root_unmodified": True,
            "directory_name_preserved": True,
            "format": source_format,
            "discovered_at": discovered_iso,
        },
        "capture": {
            "actor": dict(plan["actor"]),
            "read_only_completed": True,
            "no_follow": True,
            "containment_verified": True,
            "readback": {
                "source_envelope_digest": source_envelope_digest,
                "manifest_readback_ok": True,
            },
        },
        "input_inventory": plan["input_inventory"],
        "files": file_entries,
        "symlinks": symlink_entries,
        "excluded": plan["excluded_records"],
        "subtask_inventory_ref": _SUBTASK_INVENTORY_REF,
        "path_map_ref": _PATH_MAP_FILE_NAME,
    }
    path_map: dict[str, Any] = {
        "schema": _PATH_MAP_SCHEMA,
        "version": _PATH_MAP_VERSION,
        "source_generation": generation_rel,
        "source_task_root": str(abs_root),
        "bindings": bindings,
    }

    # ---- Stage E: serialization (Leaf 10), exactly once. --------------
    serialization, serialization_failure = serialize_manifest_and_path_map(
        manifest, path_map, abs_root, generation_rel
    )
    if serialization is None or serialization_failure is not None:
        message = (
            serialization_failure["message"]
            if serialization_failure is not None
            else "serialize_manifest_and_path_map returned neither a"
            " record nor a failure"
        )
        return _result_refusal(
            SOURCE_CAPTURE_ABORTED,
            f"source capture aborted during serialization: {message}",
            write_set=write_set,
            generation_preserved=preserved,
        )
    manifest_summary = serialization["manifest"]
    path_map_summary = serialization["path_map"]
    # The two authority paths join the ordered write set after the
    # bounded object writes, in the deterministic manifest-then-map
    # order Leaf 10 performed them.
    write_set.append(manifest_summary["relative_path"])
    write_set.append(path_map_summary["relative_path"])

    # ---- Stage F: the closed SnapshotFacts record for Leaf 15. --------
    facts: dict[str, Any] = {
        "generation_rel": generation_rel,
        "manifest": {
            "relative_path": manifest_summary["relative_path"],
            "digest": manifest_summary["digest"],
            "record": manifest,
        },
        "path_map": {
            "relative_path": path_map_summary["relative_path"],
            "digest": path_map_summary["digest"],
            "record": path_map,
        },
        "captured_files": captured_files,
        "relocated_links": relocated_links,
        "manifest_file_entries": file_entries,
        "manifest_symlink_entries": symlink_entries,
        "path_map_bindings": bindings,
        "input_rel": normalize_relative_path(input_dir),
        "input_present": plan["input_present"],
    }
    report, readback_failure = readback_source_snapshot(abs_root, facts)
    if report is None or report.get("ok") is not True:
        message = (
            readback_failure["message"]
            if readback_failure is not None
            else "source capture readback verification failed"
        )
        return _result_refusal(
            SOURCE_CAPTURE_ABORTED,
            f"source capture aborted during readback: {message}",
            write_set=write_set,
            generation_preserved=preserved,
            manifest=manifest_summary,
            path_map=path_map_summary,
            readback=report,
        )

    # ---- Stage G: the closed success result. ---------------------------
    return {
        "schema": _RESULT_SCHEMA,
        "version": _RESULT_VERSION,
        "ok": True,
        "code": _SOURCE_CAPTURED,
        "message": (
            f"captured {len(file_entries)} source file(s) and"
            f" {len(symlink_entries)} symlink(s) into {generation_rel}"
        ),
        "mutation_applied": True,
        "exit_code": _EXIT_SUCCESS,
        "write_set": list(write_set),
        "generation": {
            "generation_id": generation_id,
            "directory": generation_rel,
            "path": str(allocation["directory"]),
            "collision_suffix": allocation["collision_suffix"],
            "captured_at": moment.isoformat(),
        },
        "manifest": dict(manifest_summary),
        "path_map": dict(path_map_summary),
        "input_inventory": dict(plan["input_inventory"]),
        "captured_entries": list(file_entries),
        "symlink_entries": list(symlink_entries),
        "excluded": list(plan["excluded_records"]),
        "readback": dict(report),
        "actor": _jsonable(plan["actor"]),
    }


# Closed public surface of this module (design Leaf 14): the 15 approved
# public leaves — one per design leaf, with Leaf 14 as the single public
# orchestration — plus the module's public reason-code and record-type
# names that are part of the established module contract.  No private
# helper is ever exported.
__all__ = [
    # The 15 approved public leaves (design §2).
    "normalize_relative_path",
    "resolve_authorized_task_root",
    "validate_source_spec",
    "classify_secret_like_source",
    "allocate_generation_directory",
    "scan_input_lstat",
    "precheck_regular_source",
    "capture_regular_source_file",
    "build_regular_manifest_entry",
    "serialize_manifest_and_path_map",
    "relocate_source_symlink",
    "build_symlink_manifest_entry",
    "preflight_capture_plan",
    "capture_source_snapshot",
    "readback_source_snapshot",
    # Closed record types (design §2 shared contract types).
    "Failure",
    "SourceSpec",
    "CapturedFile",
    "RelocatedLink",
    # Public reason codes owned by the individual leaves (design §2).
    "ROOT_MISSING",
    "ROOT_UNREADABLE",
    "ROOT_IS_SYMLINK",
    "ROOT_NOT_DIRECTORY",
    "ROOT_SYMLINK_ANCESTOR",
    "ROOT_AUTHORIZATION_MISSING",
    "ROOT_OUTSIDE_AUTHORIZED",
    "INVALID_SOURCE_SPEC",
    "SECRET_REDACTED",
    "UNREFERENCED",
    "INPUT_UNREADABLE",
    "SOURCE_MISSING",
    "SOURCE_UNREADABLE",
    "SOURCE_NOT_REGULAR",
    "SOURCE_SYMLINK_ANCESTOR",
    "GENERATION_CREATE_FAILED",
    "CAPTURE_WRITE_FAILED",
    "CAPTURE_DIGEST_MISMATCH",
    "ENTRY_INVALID",
    "SERIALIZE_WRITE_FAILED",
    "SERIALIZE_READBACK_MISMATCH",
    "SYMLINK_REFUSED",
    "SYMLINK_KIND_MISMATCH",
    "PREFLIGHT_ACTOR_INCOMPLETE",
    "PREFLIGHT_PLAN_INCONSISTENT",
    "PREFLIGHT_STORED_PATH_COLLISION",
    "SOURCE_CAPTURE_ABORTED",
    "READBACK_MISMATCH",
]

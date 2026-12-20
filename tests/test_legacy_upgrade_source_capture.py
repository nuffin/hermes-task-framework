"""Leaf tests for the legacy upgrade source-capture function split.

Each leaf of the source-capture design owns one section of this file.
This file now carries all fifteen leaf sections: Leaf 01 through Leaf
13, Leaf 15 (whose readback is independently tested first), and the
Leaf 14 composition, which landed last per the design.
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
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "skills" / "task-framework" / "phase3" / "legacy_upgrade.py"


def load_legacy_upgrade():
    spec = importlib.util.spec_from_file_location("task_framework_phase3_legacy_upgrade", MODULE)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


legacy_upgrade = load_legacy_upgrade()
normalize_relative_path = legacy_upgrade.normalize_relative_path
resolve_authorized_task_root = legacy_upgrade.resolve_authorized_task_root
validate_source_spec = legacy_upgrade.validate_source_spec
classify_secret_like_source = legacy_upgrade.classify_secret_like_source
allocate_generation_directory = legacy_upgrade.allocate_generation_directory


# Leaf 01 — normalize_relative_path


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a/b.md", "a/b.md"),
        ("a//b.md", "a/b.md"),
        ("./a/b.md", "a/b.md"),
        ("a/./b.md", "a/b.md"),
        ("a/b.md/.", "a/b.md"),
        ("a/", "a"),
        ("a", "a"),
        ("deeply/nested/directory/file.txt", "deeply/nested/directory/file.txt"),
    ],
)
def test_leaf01_accepts_nested_relative_path(raw, expected):
    assert normalize_relative_path(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "   ",
        "",
        "\t\n",
        None,
        12,
        3.5,
        b"a/b.md",
        ["a"],
        {"path": "a"},
        object(),
        True,
        "\x00",
        "a/\x00b",
        "/abs/path",
        "//abs/path",
        "a/../b",
        "..",
        "a/..",
        "../a",
        "../..",
        "a/../b.md",
        "a/../../b.md",
        ".",
        "./",
        "./.",
    ],
)
def test_leaf01_refuses_unsafe_or_non_string_input(raw):
    assert normalize_relative_path(raw) is None


def test_leaf01_output_is_canonical_posix_relative():
    for raw in ("a/./b//c.md", "./x/", "d/."):
        out = normalize_relative_path(raw)
        assert out is not None
        assert PurePosixPath(out).parts == tuple(out.split("/"))
        assert not out.startswith("/")
        assert ".." not in out.split("/")
        assert "." not in out.split("/")


def test_leaf01_performs_no_filesystem_access(monkeypatch):
    """The function must never touch the filesystem on any input form."""
    forbidden = (
        "os.stat",
        "os.lstat",
        "os.readlink",
        "os.mkdir",
        "os.open",
        "pathlib.Path.exists",
        "pathlib.Path.is_file",
        "pathlib.Path.is_dir",
        "pathlib.Path.resolve",
        "pathlib.Path.stat",
        "builtins.open",
    )
    calls: list[str] = []
    for target in forbidden:
        monkeypatch.setattr(target, lambda *a, **k: calls.append(target), raising=False)
    samples = (
        "a/b.md",
        "./a/b.md",
        "a//b/./c",
        "a/",
        "",
        "   ",
        "\x00",
        "a/\x00b",
        "/abs",
        "//abs",
        "a/../b",
        "..",
        ".",
        "./",
        None,
        12,
        b"a/b",
    )
    for value in samples:
        result = normalize_relative_path(value)
        assert result is None or (isinstance(result, str) and result)
    assert calls == []


def test_leaf01_dot_components_removed():
    assert normalize_relative_path("a/./b/./c.md") == "a/b/c.md"
    assert normalize_relative_path("././x") == "x"
    assert normalize_relative_path("a/./.") == "a"


# Leaf 02 — resolve_authorized_task_root


_ROOT_CODES = frozenset(
    {
        "ROOT_MISSING",
        "ROOT_UNREADABLE",
        "ROOT_IS_SYMLINK",
        "ROOT_NOT_DIRECTORY",
        "ROOT_SYMLINK_ANCESTOR",
        "ROOT_AUTHORIZATION_MISSING",
        "ROOT_OUTSIDE_AUTHORIZED",
    }
)


def _assert_closed_failure(failure) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] in _ROOT_CODES
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def _watch_forbidden_writes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record write-capable and symlink-following filesystem calls."""
    calls: list[str] = []
    for target in (
        "os.mkdir",
        "os.makedirs",
        "os.rename",
        "os.replace",
        "os.symlink",
        "os.link",
        "os.unlink",
        "os.remove",
        "os.rmdir",
        "os.write",
        "os.chmod",
        "os.utime",
        "os.truncate",
        "os.stat",
        "os.readlink",
        "builtins.open",
    ):
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    return calls


def test_leaf02_contained_real_task_root_succeeds(tmp_path):
    auth = tmp_path / "auth"
    task = auth / "nested" / "task"
    task.mkdir(parents=True)
    resolved, failure = resolve_authorized_task_root(task, [auth])
    assert failure is None
    expected = Path(os.path.abspath(task))
    assert resolved == expected
    assert resolved is not None
    assert resolved.is_absolute()
    root_st = os.lstat(resolved)
    assert stat.S_ISDIR(root_st.st_mode)
    assert not stat.S_ISLNK(root_st.st_mode)
    current = resolved.parent
    while current != current.parent:
        assert not stat.S_ISLNK(os.lstat(current).st_mode)
        current = current.parent
    assert Path(os.path.abspath(auth)) in resolved.parents


def test_leaf02_accepts_relative_task_root_and_string_roots(
    tmp_path, monkeypatch
):
    auth = tmp_path / "auth"
    (auth / "task").mkdir(parents=True)
    monkeypatch.chdir(auth)
    resolved, failure = resolve_authorized_task_root("task", [str(auth)])
    assert failure is None
    assert resolved == Path(os.path.abspath(auth / "task"))


def test_leaf02_succeeds_when_any_usable_root_contains(tmp_path):
    auth = tmp_path / "auth"
    task = auth / "task"
    task.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    resolved, failure = resolve_authorized_task_root(
        task,
        [tmp_path / "missing", elsewhere, auth],
    )
    assert failure is None
    assert resolved == Path(os.path.abspath(task))


@pytest.mark.parametrize("roots", [[], (), None])
def test_leaf02_empty_authorized_roots_refuses(tmp_path, roots):
    task = tmp_path / "task"
    task.mkdir()
    resolved, failure = resolve_authorized_task_root(task, roots)
    assert resolved is None
    assert failure is not None
    assert failure["code"] == "ROOT_AUTHORIZATION_MISSING"
    _assert_closed_failure(failure)


@pytest.mark.parametrize("roots", ["/not/a/sequence", b"/not/a/sequence"])
def test_leaf02_scalar_authorized_roots_never_mean_unrestricted(tmp_path, roots):
    task = tmp_path / "task"
    task.mkdir()
    resolved, failure = resolve_authorized_task_root(task, roots)
    assert resolved is None
    assert failure is not None
    assert failure["code"] == "ROOT_AUTHORIZATION_MISSING"
    _assert_closed_failure(failure)


def test_leaf02_only_unusable_authorized_roots_refuses(tmp_path):
    auth = tmp_path / "auth"
    task = auth / "task"
    task.mkdir(parents=True)
    plain = tmp_path / "plain.txt"
    plain.write_text("x", encoding="utf-8")
    link_root = tmp_path / "link-root"
    os.symlink(auth, link_root)
    resolved, failure = resolve_authorized_task_root(
        task,
        [tmp_path / "missing", plain, link_root],
    )
    assert resolved is None
    assert failure is not None
    assert failure["code"] == "ROOT_AUTHORIZATION_MISSING"
    _assert_closed_failure(failure)


def test_leaf02_task_root_outside_authorized_root(tmp_path):
    auth = tmp_path / "auth"
    (auth / "task").mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "task").mkdir(parents=True)
    resolved, failure = resolve_authorized_task_root(outside / "task", [auth])
    assert resolved is None
    assert failure is not None
    assert failure["code"] == "ROOT_OUTSIDE_AUTHORIZED"
    _assert_closed_failure(failure)


def test_leaf02_missing_task_root_refuses(tmp_path):
    auth = tmp_path / "auth"
    (auth / "task").mkdir(parents=True)
    resolved, failure = resolve_authorized_task_root(auth / "nope", [auth])
    assert resolved is None
    assert failure is not None
    assert failure["code"] == "ROOT_MISSING"
    _assert_closed_failure(failure)


def test_leaf02_task_root_symlink_refuses(tmp_path):
    auth = tmp_path / "auth"
    (auth / "task").mkdir(parents=True)
    link_task = auth / "link-task"
    os.symlink(auth / "task", link_task)
    resolved, failure = resolve_authorized_task_root(link_task, [auth])
    assert resolved is None
    assert failure is not None
    assert failure["code"] == "ROOT_IS_SYMLINK"
    _assert_closed_failure(failure)


def test_leaf02_task_root_not_directory_refuses(tmp_path):
    auth = tmp_path / "auth"
    auth.mkdir(parents=True)
    plain = auth / "plain.txt"
    plain.write_text("x", encoding="utf-8")
    resolved, failure = resolve_authorized_task_root(plain, [auth])
    assert resolved is None
    assert failure is not None
    assert failure["code"] == "ROOT_NOT_DIRECTORY"
    _assert_closed_failure(failure)


def test_leaf02_symlink_ancestor_refuses(tmp_path):
    auth = tmp_path / "auth"
    auth.mkdir(parents=True)
    real = tmp_path / "real"
    (real / "deep" / "sub").mkdir(parents=True)
    link_dir = auth / "link-dir"
    os.symlink(real, link_dir)
    for task_root in (link_dir / "deep", link_dir / "deep" / "sub"):
        resolved, failure = resolve_authorized_task_root(task_root, [auth])
        assert resolved is None
        assert failure is not None
        assert failure["code"] == "ROOT_SYMLINK_ANCESTOR"
        _assert_closed_failure(failure)


def test_leaf02_unreadable_task_root_refuses(tmp_path, monkeypatch):
    auth = tmp_path / "auth"
    task = auth / "task"
    task.mkdir(parents=True)
    calls = _watch_forbidden_writes(monkeypatch)
    denied = os.path.abspath(task)
    real_lstat = os.lstat

    def lstat_denied(path, *args, **kwargs):
        if os.fspath(path) == denied:
            raise PermissionError("simulated permission denial")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat_denied)
    resolved, failure = resolve_authorized_task_root(task, [auth])
    assert resolved is None
    assert failure is not None
    assert failure["code"] == "ROOT_UNREADABLE"
    _assert_closed_failure(failure)
    assert calls == []


def test_leaf02_every_refusal_returns_no_path_and_writes_nothing(
    tmp_path, monkeypatch
):
    auth = tmp_path / "auth"
    (auth / "task").mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "task").mkdir(parents=True)
    plain = tmp_path / "plain.txt"
    plain.write_text("x", encoding="utf-8")
    real = tmp_path / "real"
    (real / "deep").mkdir(parents=True)
    link_task = auth / "link-task"
    os.symlink(real, link_task)
    link_dir = auth / "link-dir"
    os.symlink(real, link_dir)

    calls = _watch_forbidden_writes(monkeypatch)
    refusals = (
        (auth / "nope", [auth], "ROOT_MISSING"),
        (plain, [auth], "ROOT_NOT_DIRECTORY"),
        (link_task, [auth], "ROOT_IS_SYMLINK"),
        (link_dir / "deep", [auth], "ROOT_SYMLINK_ANCESTOR"),
        (outside / "task", [auth], "ROOT_OUTSIDE_AUTHORIZED"),
        (auth / "task", [], "ROOT_AUTHORIZATION_MISSING"),
        (
            auth / "task",
            [tmp_path / "missing", plain, link_dir],
            "ROOT_AUTHORIZATION_MISSING",
        ),
    )
    for task_root, roots, code in refusals:
        resolved, failure = resolve_authorized_task_root(task_root, roots)
        assert resolved is None, f"{code}: expected no resolved path"
        assert failure is not None
        assert failure["code"] == code
        _assert_closed_failure(failure)
    assert calls == []


def test_leaf02_success_writes_nothing_and_never_follows_links(
    tmp_path, monkeypatch
):
    auth = tmp_path / "auth"
    task = auth / "task"
    task.mkdir(parents=True)
    expected = Path(os.path.abspath(task))
    calls = _watch_forbidden_writes(monkeypatch)
    resolved, failure = resolve_authorized_task_root(task, [auth])
    assert failure is None
    assert resolved == expected
    assert calls == []


def test_leaf02_root_code_family_is_closed():
    assert legacy_upgrade.ROOT_MISSING == "ROOT_MISSING"
    assert legacy_upgrade.ROOT_UNREADABLE == "ROOT_UNREADABLE"
    assert legacy_upgrade.ROOT_IS_SYMLINK == "ROOT_IS_SYMLINK"
    assert legacy_upgrade.ROOT_NOT_DIRECTORY == "ROOT_NOT_DIRECTORY"
    assert legacy_upgrade.ROOT_SYMLINK_ANCESTOR == "ROOT_SYMLINK_ANCESTOR"
    assert (
        legacy_upgrade.ROOT_AUTHORIZATION_MISSING == "ROOT_AUTHORIZATION_MISSING"
    )
    assert legacy_upgrade.ROOT_OUTSIDE_AUTHORIZED == "ROOT_OUTSIDE_AUTHORIZED"
    assert legacy_upgrade._ROOT_FAILURE_CODES == _ROOT_CODES


# Leaf 03 — validate_source_spec


_SOURCE_CATEGORIES = (
    "task-document",
    "step-brief",
    "completion-claim",
    "output-manifest",
)

_INVALID_CODE = "INVALID_SOURCE_SPEC"


def _assert_spec_failure(failure) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == _INVALID_CODE
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def _assert_path_escape_failure(failure) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == "PATH_ESCAPE"
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def test_leaf03_string_entry_defaults_to_task_document():
    specs, failure = validate_source_spec(["TASK.md"])
    assert failure is None
    assert specs == [
        {"path": "TASK.md", "category": "task-document", "reason": None, "secret_like": None}
    ]


def test_leaf03_mapping_preserves_explicit_category_and_reason():
    specs, failure = validate_source_spec(
        [{"path": "briefs/leaf.md", "category": "step-brief", "reason": "why"}]
    )
    assert failure is None
    assert specs == [
        {
            "path": "briefs/leaf.md",
            "category": "step-brief",
            "reason": "why",
            "secret_like": None,
        }
    ]


def test_leaf03_mapping_without_category_defaults_to_task_document():
    specs, failure = validate_source_spec([{"path": "docs/TASK.md"}])
    assert failure is None
    assert specs[0]["category"] == "task-document"


@pytest.mark.parametrize("secret_like", [True, False])
def test_leaf03_explicit_secret_like_bools_accepted(secret_like):
    # The path intentionally does not exist: acceptance must not touch it.
    specs, failure = validate_source_spec(
        [{"path": "never/lstat/ed.md", "secret_like": secret_like}]
    )
    assert failure is None
    assert specs[0]["secret_like"] is secret_like


def test_leaf03_path_normalization_removes_dot_components():
    specs, failure = validate_source_spec(["./a/./b.md", "c//d.md"])
    assert failure is None
    assert [spec["path"] for spec in specs] == ["a/b.md", "c/d.md"]


def test_leaf03_path_normalization_deduplicates_after_normalization():
    # Same normalized path supplied twice is a duplicate refusal, not two specs.
    specs, failure = validate_source_spec(["a/b.md", "./a/./b.md"])
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


@pytest.mark.parametrize("category", _SOURCE_CATEGORIES)
def test_leaf03_all_allowlisted_categories_accepted(category):
    specs, failure = validate_source_spec(
        [{"path": "x.md", "category": category}]
    )
    assert failure is None
    assert specs[0]["category"] == category


@pytest.mark.parametrize(
    "category", ["TASK-DOCUMENT", "", "secret", "manifest", "task_document", 5, None]
)
def test_leaf03_unknown_category_refuses(category):
    specs, failure = validate_source_spec([{"path": "x.md", "category": category}])
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


@pytest.mark.parametrize(
    "entry",
    [
        {"category": "step-brief"},
        {"reason": "why"},
        {"secret_like": True},
        {},
    ],
)
def test_leaf03_missing_path_refuses(entry):
    specs, failure = validate_source_spec([entry])
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


@pytest.mark.parametrize(
    "entry",
    [
        12,
        3.5,
        None,
        b"TASK.md",
        ["TASK.md"],
        ("TASK.md",),
        object(),
        True,
        False,
    ],
)
def test_leaf03_non_string_non_mapping_entry_refuses(entry):
    specs, failure = validate_source_spec([entry])
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


@pytest.mark.parametrize(
    "entries",
    [
        ["a.md", "a.md"],
        ["a/b.md", "./a/./b.md"],
        ["a/b.md", "a//b.md"],
        [{"path": "a.md"}, "a.md"],
        ["x.md", "y.md", "x.md"],
    ],
)
def test_leaf03_duplicate_normalized_paths_refuse(entries):
    specs, failure = validate_source_spec(entries)
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


@pytest.mark.parametrize(
    "path",
    [
        "input",
        "input/",
        "input/x.md",
        "./input/x.md",
        "input/sub/deeper/y.md",
        "upgrade-source",
        "upgrade-source/",
        "upgrade-source/g1/file.md",
        "./upgrade-source/g1",
    ],
)
def test_leaf03_input_and_upgrade_source_paths_refuse(path):
    specs, failure = validate_source_spec([path])
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


@pytest.mark.parametrize(
    "path",
    [
        "/abs/path.md",
        "//abs/path.md",
        "../esc.md",
        "..",
        "a/../../b.md",
        "\x00",
        "a/\x00b.md",
        "   ",
        "",
        ".",
        "./",
    ],
)
def test_leaf03_path_escape_refusals_propagate_path_escape(path):
    specs, failure = validate_source_spec([path])
    assert specs is None
    assert failure is not None
    _assert_path_escape_failure(failure)


def test_leaf03_mapping_path_escape_refuses_with_path_escape():
    specs, failure = validate_source_spec([{"path": "/abs/path.md"}])
    assert specs is None
    assert failure is not None
    _assert_path_escape_failure(failure)


@pytest.mark.parametrize(
    "secret_like", ["true", "yes", 1, 0, None, [True], {"x": True}]
)
def test_leaf03_non_bool_secret_like_refuses(secret_like):
    specs, failure = validate_source_spec(
        [{"path": "x.md", "secret_like": secret_like}]
    )
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


@pytest.mark.parametrize("reason", [5, None, 1.5, ["why"], {"why": "x"}, b"why"])
def test_leaf03_non_string_reason_refuses(reason):
    specs, failure = validate_source_spec([{"path": "x.md", "reason": reason}])
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


@pytest.mark.parametrize(
    "entry",
    [
        {"path": "x.md", "extra": 1},
        {"path": "x.md", "sha256": "…"},
        {"path": "x.md", "category": "step-brief", "note": "n"},
        {"secret_like": True, "path": "x.md", "tags": []},
        {"path": "x.md", "reason": "r", "size": 3},
    ],
)
def test_leaf03_unknown_mapping_key_refuses(entry):
    specs, failure = validate_source_spec([entry])
    assert specs is None
    assert failure is not None
    _assert_spec_failure(failure)


def test_leaf03_accepted_result_has_exactly_four_keys_and_preserves_order():
    entries = [
        "z.md",
        {"path": "a/f.md", "category": "completion-claim"},
        {"path": "m.md", "reason": "manifest"},
        {"path": "q.md", "secret_like": False},
        "b/c.md",
    ]
    specs, failure = validate_source_spec(entries)
    assert failure is None
    assert specs is not None
    assert len(specs) == 5
    assert [spec["path"] for spec in specs] == [
        "z.md",
        "a/f.md",
        "m.md",
        "q.md",
        "b/c.md",
    ]
    for spec in specs:
        assert set(spec) == {"path", "category", "reason", "secret_like"}
        assert isinstance(spec["path"], str)
        assert spec["category"] in _SOURCE_CATEGORIES
        assert spec["reason"] is None or isinstance(spec["reason"], str)
        assert spec["secret_like"] is None or isinstance(spec["secret_like"], bool)
    assert specs[1]["category"] == "completion-claim"
    assert specs[2]["reason"] == "manifest"
    assert specs[3]["secret_like"] is False
    # Distinct paths stay distinct; nothing is de-duplicated away.
    assert len({spec["path"] for spec in specs}) == 5


def test_leaf03_empty_source_list_succeeds_with_empty_ordered_specs():
    specs, failure = validate_source_spec([])
    assert failure is None
    assert specs == []


@pytest.mark.parametrize(
    "entries",
    [
        ["a.md", {"path": "b.md", "category": "nope"}],
        ["a.md", "input/b.md"],
        ["a.md", "a.md"],
        ["a.md", {"path": "b.md", "secret_like": "yes"}],
        ["a.md", {"path": "b.md", "reason": 5}],
        ["a.md", 12],
        ["a.md", {"path": "/abs"}],
    ],
)
def test_leaf03_refusal_returns_no_partial_list(entries):
    specs, failure = validate_source_spec(entries)
    assert specs is None
    assert failure is not None
    assert failure["code"] in (_INVALID_CODE, "PATH_ESCAPE")
    if failure["code"] == _INVALID_CODE:
        _assert_spec_failure(failure)
    else:
        _assert_path_escape_failure(failure)


def test_leaf03_accepts_non_list_sequences_and_mapping_types():
    specs, failure = validate_source_spec(("a.md", {"path": "b.md"}))
    assert failure is None
    assert [spec["path"] for spec in specs] == ["a.md", "b.md"]


def test_leaf03_does_not_mutate_caller_input_mapping():
    entry = {"path": "./a/./b.md", "category": "step-brief", "reason": "r"}
    before = dict(entry)
    specs, failure = validate_source_spec([entry])
    assert failure is None
    assert entry == before
    assert set(entry) == {"path", "category", "reason"}
    assert entry["path"] == "./a/./b.md"


def test_leaf03_rejects_scalar_source_files_container():
    for container in ("a.md", b"a.md", {"path": "a.md"}, None):
        specs, failure = validate_source_spec(container)
        assert specs is None
        assert failure is not None
        _assert_spec_failure(failure)


def test_leaf03_reason_code_family_is_closed():
    assert legacy_upgrade.INVALID_SOURCE_SPEC == "INVALID_SOURCE_SPEC"
    assert legacy_upgrade._SOURCE_CATEGORIES == frozenset(_SOURCE_CATEGORIES)
    assert legacy_upgrade._DEFAULT_SOURCE_CATEGORY == "task-document"


def test_leaf03_performs_no_filesystem_access(monkeypatch):
    """Leaf 03 must never touch the filesystem on accept or refusal paths."""
    forbidden = (
        "os.stat",
        "os.lstat",
        "os.readlink",
        "os.mkdir",
        "os.makedirs",
        "os.open",
        "os.scandir",
        "os.walk",
        "pathlib.Path.exists",
        "pathlib.Path.is_file",
        "pathlib.Path.is_dir",
        "pathlib.Path.is_symlink",
        "pathlib.Path.resolve",
        "pathlib.Path.stat",
        "pathlib.Path.lstat",
        "pathlib.Path.read_bytes",
        "pathlib.Path.open",
        "builtins.open",
    )
    calls: list[str] = []
    for target in forbidden:
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    cases = (
        # Acceptance cases.
        ["TASK.md"],
        ["./a/./b.md", "a//b.md"],
        [{"path": "x.md", "category": "step-brief", "reason": "r"}],
        [{"path": "y.md", "secret_like": True}],
        ["z.md", {"path": "w.md", "reason": "why"}],
        [],
        # Refusal cases covering every INVALID_SOURCE_SPEC branch and the
        # propagated PATH_ESCAPE branch.
        [12],
        [{"category": "step-brief"}],
        [{"path": "x.md", "category": "bogus"}],
        [{"path": "x.md", "reason": 5}],
        [{"path": "x.md", "secret_like": "yes"}],
        [{"path": "x.md", "extra": 1}],
        ["a.md", "a.md"],
        ["input", "input/x.md", "upgrade-source/g/f.md"],
        ["/abs/x.md"],
        ["../esc.md"],
    )
    for case in cases:
        specs, failure = validate_source_spec(case)
        assert (specs is None) == (failure is not None)
    assert calls == []


# Leaf 04 — classify_secret_like_source


_SECRET_CODE = "SECRET_REDACTED"

# The closed path-name marker list (design Leaf 04), verbatim.
_CLOSED_MARKERS = (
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

_PLAIN_NAMES = (
    "docs/README.md",
    "TASK.md",
    "briefs/leaf-04.md",
    "src/main.py",
    "notes.txt",
    "a/b/c.md",
)

# A 64-hex-char digest shape that must never appear in a classification.
_HEX64 = re.compile(r"\b[0-9a-fA-F]{64}\b")

# Fake secret-value shapes that must never leak into a classification.
_KNOWN_VALUE_STYLES = (
    "hunter2",
    "sk-12345",
    "AKIA1234567890",
    "-----BEGIN",
    "password=hunter2",
)


def _assert_secret_record(record) -> None:
    assert isinstance(record, dict)
    assert set(record) == {"secret_like", "markers", "refusal"}
    assert record["secret_like"] is True
    assert isinstance(record["markers"], tuple)
    assert all(isinstance(marker, str) for marker in record["markers"])
    refusal = record["refusal"]
    assert isinstance(refusal, dict)
    assert set(refusal) == {"code", "message", "context"}
    assert refusal["code"] == _SECRET_CODE
    assert isinstance(refusal["message"], str) and refusal["message"]
    assert refusal["context"] == {"marker": "[REDACTED]"}


def _assert_plain_record(record) -> None:
    assert record == {"secret_like": False, "markers": (), "refusal": None}


@pytest.mark.parametrize("path", [".env", "config/.env", "deep/nest/.env"])
def test_leaf04_env_basename_classifies_secret_like(path):
    record = classify_secret_like_source(path)
    _assert_secret_record(record)
    assert record["markers"] == ()


@pytest.mark.parametrize(
    "path",
    [
        ".env.local",
        "config/.env.local",
        ".env.production",
        "app/.env.staging",
        "prod.env",
        "settings/prod.env",
        "CONFIG/.ENV.LOCAL",
        "PROD.ENV",
    ],
)
def test_leaf04_env_family_names_classify_secret_like(path):
    record = classify_secret_like_source(path)
    _assert_secret_record(record)


@pytest.mark.parametrize(
    ("path", "marker"),
    [
        ("aws/credentials.txt", "credentials"),
        ("vault/credential.json", "credential"),
        ("oauth/client_secret.txt", "secret"),
        ("auth/token.txt", "token"),
        ("db/password.cfg", "password"),
        ("backup/my_passwd_file", "passwd"),
        ("cloud/service_apikey.txt", "apikey"),
        ("cloud/service_api_key.txt", "api_key"),
        ("ssh/id_rsa", "id_rsa"),
        ("ssh/id_ed25519", "id_ed25519"),
        ("ssh/id_ecdsa", "id_ecdsa"),
        ("web/basic_htpasswd", "htpasswd"),
        ("tls/private_key", "private_key"),
        ("tls/server.pem", ".pem"),
        ("pki/cert.p12", ".p12"),
        ("pki/bundle.pfx", ".pfx"),
        ("kerberos/krb5.keytab", ".keytab"),
        ("azure/blob_connectionstring.txt", "connectionstring"),
        ("pg/connection_string.txt", "connection_string"),
        ("deploy/secrets/token.bin", "token"),
        ("creds.PEM", ".pem"),
        ("ID_RSA", "id_rsa"),
        ("MY.Password.File", "password"),
        ("Server.KEYTAB", ".keytab"),
        ("secrets/APIKEY.txt", "apikey"),
    ],
)
def test_leaf04_marker_substring_classifies_secret_like(path, marker):
    record = classify_secret_like_source(path)
    _assert_secret_record(record)
    assert marker in record["markers"]
    assert all(m in _CLOSED_MARKERS for m in record["markers"])


@pytest.mark.parametrize("path", _PLAIN_NAMES)
def test_leaf04_plain_filename_classifies_non_secret(path):
    _assert_plain_record(classify_secret_like_source(path))


@pytest.mark.parametrize("path", ["xenvelope.txt", "notenv", "README.TXT"])
def test_leaf04_unrelated_substrings_are_not_secret_like(path):
    record = classify_secret_like_source(path)
    _assert_plain_record(record)


@pytest.mark.parametrize("path", _PLAIN_NAMES)
def test_leaf04_override_true_takes_precedence_over_plain_name(path):
    record = classify_secret_like_source(path, override=True)
    _assert_secret_record(record)
    assert record["markers"] == ()


def test_leaf04_override_true_refusal_is_redacted_only():
    record = classify_secret_like_source("docs/README.md", override=True)
    _assert_secret_record(record)
    refusal = record["refusal"]
    # Only the stable redaction marker and non-secret metadata: no path,
    # no basename, no content, no digest anywhere in the refusal.
    assert refusal["context"] == {"marker": "[REDACTED]"}
    assert "README.md" not in refusal["message"]
    assert "docs" not in refusal["message"]
    assert list(refusal["context"]) == ["marker"]


def test_leaf04_override_true_preserves_matched_markers():
    record = classify_secret_like_source("creds.pem", override=True)
    _assert_secret_record(record)
    assert record["markers"] == (".pem",)
    record = classify_secret_like_source("db/password.cfg", override=True)
    _assert_secret_record(record)
    assert record["markers"] == ("password",)


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "config/.env.local",
        "prod.env",
        "creds.pem",
        "secrets/token.txt",
        "ssh/id_rsa",
        "azure/connectionstring.txt",
    ],
)
def test_leaf04_override_false_takes_precedence_over_env_and_markers(path):
    record = classify_secret_like_source(path, override=False)
    _assert_plain_record(record)


@pytest.mark.parametrize(
    ("path", "expected_marker"),
    [
        ("CREDS.PEM", ".pem"),
        ("ID_RSA", "id_rsa"),
        ("Token.JSON", "token"),
        ("My.Secret.Vault", "secret"),
        ("CONFIG/.ENV.LOCAL", None),
        ("PROD.ENV", None),
        ("Server.P12", ".p12"),
        ("AZURE/ConnectionString.txt", "connectionstring"),
    ],
)
def test_leaf04_marker_matching_is_case_insensitive(path, expected_marker):
    record = classify_secret_like_source(path)
    _assert_secret_record(record)
    if expected_marker is None:
        assert record["markers"] == ()
    else:
        assert expected_marker in record["markers"]


@pytest.mark.parametrize(
    ("path", "override"),
    [
        (".env", None),
        ("config/.env.local", None),
        ("prod.env", None),
        ("creds.pem", None),
        ("secrets/token.txt", None),
        ("docs/README.md", None),
        ("docs/README.md", True),
        ("creds.pem", True),
        ("creds.pem", False),
        (".env", False),
        ("secrets/token.txt", False),
        ("plain", None),
        ("plain", True),
        ("plain", False),
    ],
)
def test_leaf04_output_keys_are_exactly_closed(path, override):
    record = classify_secret_like_source(path, override=override)
    assert isinstance(record, dict)
    assert set(record) == {"secret_like", "markers", "refusal"}
    assert isinstance(record["secret_like"], bool)
    if record["secret_like"]:
        _assert_secret_record(record)
    else:
        _assert_plain_record(record)


def test_leaf04_markers_are_stable_tuple_in_closed_list_order():
    # Multiple markers in one name keep the closed-list order.
    record = classify_secret_like_source("credentials.pem")
    _assert_secret_record(record)
    assert record["markers"] == ("credentials", "credential", ".pem")
    # Marker tuple contents always come from the closed list, verbatim.
    assert set(record["markers"]) <= set(_CLOSED_MARKERS)
    single = classify_secret_like_source("creds.pem")
    assert single["markers"] == (".pem",)
    assert isinstance(single["markers"], tuple)
    assert all(isinstance(m, str) for m in single["markers"])


def test_leaf04_non_secret_markers_are_empty_tuple_type():
    record = classify_secret_like_source("docs/README.md")
    assert record["markers"] == ()
    assert isinstance(record["markers"], tuple)


def test_leaf04_refusal_has_exactly_closed_failure_keys():
    for path in ("creds.pem", ".env", "ssh/id_rsa"):
        record = classify_secret_like_source(path)
        refusal = record["refusal"]
        assert set(refusal) == {"code", "message", "context"}
        assert refusal["code"] == _SECRET_CODE
        assert isinstance(refusal["message"], str) and refusal["message"]
        assert refusal["context"] is not None
        assert isinstance(refusal["context"], dict)
        assert set(refusal["context"]) == {"marker"}
        assert refusal["context"]["marker"] == "[REDACTED]"


def test_leaf04_output_contains_no_secret_values_or_digests():
    """No content bytes, digest, or secret value may appear anywhere."""
    secret_named = (
        "config/db_password.txt",
        "secrets/api_token.txt",
        "creds.pem",
        "ssh/id_rsa",
        ".env",
    )
    for path in secret_named:
        record = classify_secret_like_source(path)

        def walk(value):
            if isinstance(value, dict):
                for item in value.values():
                    yield from walk(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    yield from walk(item)
            else:
                yield value

        strings = [str(value) for value in walk(record)]
        blob = "\n".join(strings)
        # No digests, no hash labels, no hex-encoded content.
        assert "sha256" not in blob
        assert "digest" not in blob
        assert "bytes" not in blob
        for string in strings:
            assert not _HEX64.search(string)
        # No secret values: only closed markers and the redaction literal
        # may appear; nothing else is secret-derived.
        assert "[REDACTED]" in blob or record["secret_like"] is False
        for string in strings:
            if string in ("True", "False", "SECRET_REDACTED", "[REDACTED]"):
                continue
            assert string not in _KNOWN_VALUE_STYLES


def test_leaf04_marker_tuple_is_exactly_the_closed_list():
    assert legacy_upgrade._SECRET_NAME_MARKERS == _CLOSED_MARKERS
    assert isinstance(legacy_upgrade._SECRET_NAME_MARKERS, tuple)
    assert len(set(_CLOSED_MARKERS)) == len(_CLOSED_MARKERS)


def test_leaf04_reason_code_family_is_closed():
    assert legacy_upgrade.SECRET_REDACTED == "SECRET_REDACTED"


def _watch_all_filesystem(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every read or write capable filesystem call (incl. open)."""
    calls: list[str] = []
    for target in (
        "os.stat",
        "os.lstat",
        "os.readlink",
        "os.mkdir",
        "os.makedirs",
        "os.open",
        "os.scandir",
        "os.walk",
        "os.path.exists",
        "os.path.isfile",
        "os.path.isdir",
        "os.path.realpath",
        "pathlib.Path.exists",
        "pathlib.Path.is_file",
        "pathlib.Path.is_dir",
        "pathlib.Path.is_symlink",
        "pathlib.Path.resolve",
        "pathlib.Path.stat",
        "pathlib.Path.lstat",
        "pathlib.Path.read_bytes",
        "pathlib.Path.open",
        "builtins.open",
        "io.open",
    ):
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    return calls


@pytest.mark.parametrize(
    ("path", "override"),
    [
        (".env", None),
        (".env", True),
        (".env", False),
        ("config/.env.local", None),
        ("prod.env", None),
        ("creds.pem", None),
        ("creds.pem", False),
        ("secrets/token.txt", None),
        ("ssh/id_rsa", None),
        ("azure/connectionstring.txt", None),
        ("docs/README.md", None),
        ("docs/README.md", True),
        ("docs/README.md", False),
        ("plain", True),
        ("plain", False),
        ("plain", None),
    ],
)
def test_leaf04_performs_no_filesystem_access(path, override, monkeypatch):
    calls = _watch_all_filesystem(monkeypatch)
    record = classify_secret_like_source(path, override=override)
    assert isinstance(record, dict)
    assert set(record) == {"secret_like", "markers", "refusal"}
    assert calls == []


# Leaf 05 — allocate_generation_directory


_GENERATION_CODE = "GENERATION_CREATE_FAILED"

_TIMESTAMP_FORMAT = re.compile(r"^\d{8}-\d{6}(-\d+)?$")

_MOMENT = datetime(2026, 12, 2, 3, 4, 5, tzinfo=timezone.utc)

# 1000 candidate attempts: the base name plus suffixes -1 .. -999.
_MAX_ATTEMPTS = 1000


def _assert_generation_failure(failure) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == _GENERATION_CODE
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def _tree_snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_leaf05_first_allocation_has_exact_timestamp_name(tmp_path):
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert record is not None
    assert record["generation_id"] == "20261202-030405"
    assert _TIMESTAMP_FORMAT.match(record["generation_id"])
    assert record["directory"] == tmp_path / "upgrade-source" / "20261202-030405"
    assert record["directory"].is_dir()


def test_leaf05_naive_moment_is_localized(tmp_path):
    # Naive input is localized via .astimezone() — same stamp shape.
    naive = datetime(2026, 12, 2, 3, 4, 5)
    record, failure = allocate_generation_directory(tmp_path, naive)
    assert failure is None
    assert record is not None
    assert _TIMESTAMP_FORMAT.match(record["generation_id"])


def test_leaf05_success_record_has_exactly_four_keys_and_correct_values(tmp_path):
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert record is not None
    assert set(record) == {
        "generation_id",
        "directory",
        "generation_rel",
        "collision_suffix",
    }
    assert isinstance(record["generation_id"], str)
    assert isinstance(record["directory"], Path)
    assert isinstance(record["generation_rel"], str)
    assert record["collision_suffix"] is None


def test_leaf05_generation_rel_is_upgrade_source_prefixed(tmp_path):
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert record is not None
    assert (
        record["generation_rel"]
        == f"upgrade-source/{record['generation_id']}"
    )


def test_leaf05_first_allocation_collision_suffix_is_none(tmp_path):
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert record is not None
    assert record["collision_suffix"] is None


def test_leaf05_same_second_collision_creates_minus_one(tmp_path):
    first, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    first_snapshot = _tree_snapshot(tmp_path)
    second, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert second is not None
    assert second["generation_id"] == "20261202-030405-1"
    assert second["collision_suffix"] == "-1"
    assert second["directory"] != first["directory"]
    # The pre-existing generation is untouched, byte-for-byte.
    assert _tree_snapshot(tmp_path).keys() >= first_snapshot.keys()
    assert (tmp_path / "upgrade-source" / "20261202-030405").is_dir()
    assert (tmp_path / "upgrade-source" / "20261202-030405-1").is_dir()


def test_leaf05_repeated_collisions_allocate_next_free_suffix(tmp_path):
    ids = []
    for _ in range(4):
        record, failure = allocate_generation_directory(tmp_path, _MOMENT)
        assert failure is None
        assert record is not None
        ids.append(record["generation_id"])
    assert ids == [
        "20261202-030405",
        "20261202-030405-1",
        "20261202-030405-2",
        "20261202-030405-3",
    ]
    for expected in ids:
        assert (tmp_path / "upgrade-source" / expected).is_dir()


def test_leaf05_existing_generation_content_remains_unchanged(tmp_path):
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    existing = record["directory"]
    (existing / "sentinel.md").write_text(
        "# prior generation\n", encoding="utf-8"
    )
    before = _tree_snapshot(tmp_path)
    before_stat = os.lstat(existing)
    second, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert second is not None
    assert _tree_snapshot(tmp_path) == before
    after_stat = os.lstat(existing)
    assert before_stat.st_mtime_ns == after_stat.st_mtime_ns
    assert before_stat.st_mode == after_stat.st_mode


def test_leaf05_only_two_directories_are_created(tmp_path):
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert record is not None
    entries = sorted(
        path.relative_to(tmp_path).as_posix()
        for path in tmp_path.rglob("*")
    )
    assert entries == [
        "upgrade-source",
        f"upgrade-source/{record['generation_id']}",
    ]


def test_leaf05_no_files_or_category_subdirectories_created(tmp_path):
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert record is not None
    generation = record["directory"]
    assert list(generation.iterdir()) == []
    for path in tmp_path.rglob("*"):
        assert path.is_dir()
        assert not path.is_symlink()


def test_leaf05_readback_requires_real_directories_not_symlinks(tmp_path):
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert record is not None
    parent = tmp_path / "upgrade-source"
    for path in (parent, record["directory"]):
        mode = os.lstat(path).st_mode
        assert stat.S_ISDIR(mode)
        assert not stat.S_ISLNK(mode)


def test_leaf05_symlinked_parent_refuses(tmp_path):
    # upgrade-source itself is a symlink: the parent readback must
    # refuse it and nothing may be created through the link.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link_parent = tmp_path / "upgrade-source"
    os.symlink(elsewhere, link_parent)
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert record is None
    assert failure is not None
    _assert_generation_failure(failure)
    assert list(elsewhere.iterdir()) == []


def test_leaf05_parent_is_regular_file_refuses(tmp_path):
    plain = tmp_path / "upgrade-source"
    plain.write_text("x", encoding="utf-8")
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert record is None
    assert failure is not None
    _assert_generation_failure(failure)
    assert plain.read_text(encoding="utf-8") == "x"


def test_leaf05_mkdir_failure_returns_generation_create_failed(
    tmp_path, monkeypatch
):
    root = tmp_path / "task"
    root.mkdir()
    # Parent creation succeeds, but every candidate mkdir fails with a
    # plain OSError: the failure must be GENERATION_CREATE_FAILED and
    # no success record may be returned.
    real_mkdir = os.mkdir
    parent_path = os.path.abspath(root / "upgrade-source")

    def failing_mkdir(path, *args, **kwargs):
        target = os.fspath(path)
        if target == parent_path:
            return real_mkdir(path, *args, **kwargs)
        if target.startswith(parent_path + os.sep):
            raise PermissionError("simulated candidate mkdir failure")
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", failing_mkdir)
    record, failure = allocate_generation_directory(root, _MOMENT)
    assert record is None
    assert failure is not None
    _assert_generation_failure(failure)
    assert (root / "upgrade-source").is_dir()
    assert list((root / "upgrade-source").iterdir()) == []


def test_leaf05_collision_exhaustion_after_1000_attempts(tmp_path):
    parent = tmp_path / "upgrade-source"
    parent.mkdir()
    stamp = _MOMENT.strftime("%Y%m%d-%H%M%S")
    # Occupy the base name and suffixes -1 .. -999: 1000 candidates.
    (parent / stamp).mkdir()
    for n in range(1, _MAX_ATTEMPTS):
        (parent / f"{stamp}-{n}").mkdir()
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert record is None
    assert failure is not None
    _assert_generation_failure(failure)
    # No existing candidate was overwritten or created beyond the set.
    assert len(list(parent.iterdir())) == _MAX_ATTEMPTS
    assert not (parent / f"{stamp}-{_MAX_ATTEMPTS}").exists()
    # Every existing directory is still an empty real directory.
    for path in parent.iterdir():
        mode = os.lstat(path).st_mode
        assert stat.S_ISDIR(mode) and not stat.S_ISLNK(mode)


def test_leaf05_exhaustion_does_not_modify_existing_candidates(tmp_path):
    parent = tmp_path / "upgrade-source"
    parent.mkdir()
    stamp = _MOMENT.strftime("%Y%m%d-%H%M%S")
    (parent / stamp).mkdir()
    (parent / stamp / "keep.md").write_text("keep", encoding="utf-8")
    for n in range(1, _MAX_ATTEMPTS):
        (parent / f"{stamp}-{n}").mkdir()
    before = _tree_snapshot(tmp_path)
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert record is None
    assert failure is not None
    _assert_generation_failure(failure)
    assert _tree_snapshot(tmp_path) == before


def test_leaf05_mkdir_oserror_on_all_candidates_refuses(tmp_path, monkeypatch):
    root = tmp_path / "task"
    root.mkdir()
    real_mkdir = os.mkdir
    parent_path = os.path.abspath(root / "upgrade-source")

    def always_failing_mkdir(path, *args, **kwargs):
        if os.fspath(path).startswith(parent_path):
            raise PermissionError("simulated mkdir failure")
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", always_failing_mkdir)
    record, failure = allocate_generation_directory(root, _MOMENT)
    assert record is None
    assert failure is not None
    _assert_generation_failure(failure)
    assert not (root / "upgrade-source").exists()


def test_leaf05_unusable_moment_refuses(tmp_path):
    for moment in (None, 5, "not-a-datetime", object()):
        record, failure = allocate_generation_directory(tmp_path, moment)
        assert record is None
        assert failure is not None
        _assert_generation_failure(failure)


def test_leaf05_unusable_abs_root_refuses(tmp_path):
    for root in (12, object()):
        record, failure = allocate_generation_directory(root, _MOMENT)
        assert record is None
        assert failure is not None
        _assert_generation_failure(failure)
    # os.fspath accepts str; a 12-type root fails closed, not open.
    assert not (tmp_path / "upgrade-source").exists()


def test_leaf05_reason_code_family_is_closed():
    assert legacy_upgrade.GENERATION_CREATE_FAILED == "GENERATION_CREATE_FAILED"
    assert legacy_upgrade._GENERATION_PARENT_NAME == "upgrade-source"
    assert legacy_upgrade._MAX_GENERATION_ATTEMPTS == 1000


def test_leaf05_failure_contexts_stay_minimal_and_closed(tmp_path):
    parent = tmp_path / "upgrade-source"
    parent.mkdir()
    stamp = _MOMENT.strftime("%Y%m%d-%H%M%S")
    for n in range(0, _MAX_ATTEMPTS):
        (parent / (stamp if n == 0 else f"{stamp}-{n}")).mkdir()
    record, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert record is None
    assert failure is not None
    _assert_generation_failure(failure)
    # The exhaustion context carries only the base timestamp: no
    # secrets, no contents, no unrelated metadata.
    assert set(failure["context"]) == {"base_timestamp"}
    assert failure["context"]["base_timestamp"] == stamp


# Leaf 06 — scan_input_lstat

_INPUT_UNREADABLE = "INPUT_UNREADABLE"

scan_input_lstat = legacy_upgrade.scan_input_lstat


def _make_input(root: Path) -> Path:
    inp = root / "input"
    inp.mkdir()
    return inp


def _watch_write_capable(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record write-capable and symlink-following filesystem calls.

    ``open`` is guarded, not stubbed: read-only modes delegate to the real
    builtin so permitted digest reads keep working, while any write-mode
    open is recorded and refused.
    """
    calls: list[str] = []
    real_open = open

    def guarded_open(file, mode="r", *args, **kwargs):
        if any(flag in str(mode) for flag in ("w", "a", "x", "+")):
            calls.append("builtins.open")
            raise AssertionError(f"write-mode open forbidden: {file}")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", guarded_open)
    for target in (
        "os.mkdir",
        "os.makedirs",
        "os.rename",
        "os.replace",
        "os.symlink",
        "os.link",
        "os.unlink",
        "os.remove",
        "os.rmdir",
        "os.chmod",
        "os.chown",
        "os.utime",
        "os.truncate",
        "os.path.realpath",
        "pathlib.Path.resolve",
        "pathlib.Path.chmod",
        "pathlib.Path.write_text",
        "pathlib.Path.write_bytes",
        "pathlib.Path.unlink",
        "pathlib.Path.rename",
        "pathlib.Path.replace",
        "pathlib.Path.touch",
    ):
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    return calls


def _snapshot_tree(root: Path) -> dict[str, tuple]:
    """Map every path under root to (lstat mode, is_link, size)."""
    snap: dict[str, tuple] = {}
    for path in sorted(root.rglob("*")):
        st = os.lstat(path)
        snap[str(path.relative_to(root))] = (
            stat.S_IMODE(st.st_mode),
            stat.S_ISLNK(st.st_mode),
            st.st_size,
            stat.S_IFMT(st.st_mode),
        )
    return snap


def _assert_input_unreadable(failure) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == _INPUT_UNREADABLE
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def _walk_all_strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk_all_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_all_strings(item)
    else:
        yield value


def test_leaf06_nested_directories_produce_sorted_entry_paths(tmp_path):
    inp = _make_input(tmp_path)
    (inp / "z").mkdir()
    (inp / "z" / "alpha.txt").write_text("alpha", encoding="utf-8")
    (inp / "a").mkdir()
    (inp / "a" / "beta.md").write_text("beta", encoding="utf-8")
    (inp / "m.txt").write_text("m", encoding="utf-8")
    (inp / "a" / "nested").mkdir()
    (inp / "a" / "nested" / "deep.txt").write_text("deep", encoding="utf-8")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert present is True
    paths = [entry["path"] for entry in record["lstat_entries"]]
    assert paths == sorted(paths)
    assert paths == [
        "input/a",
        "input/a/beta.md",
        "input/a/nested",
        "input/a/nested/deep.txt",
        "input/m.txt",
        "input/z",
        "input/z/alpha.txt",
    ]
    assert set(record) == {"retained_in_place", "no_input_content_copied", "lstat_entries"}
    assert record["retained_in_place"] is True
    assert record["no_input_content_copied"] is True


def test_leaf06_regular_non_secret_file_has_digest_when_enabled(tmp_path):
    inp = _make_input(tmp_path)
    (inp / "data.csv").write_bytes(b"row1,row2\nrow3\n")
    import hashlib as _hashlib

    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert present is True
    (entry,) = [e for e in record["lstat_entries"] if e["path"] == "input/data.csv"]
    assert entry["file_type"] == "regular"
    assert entry["size"] == len(b"row1,row2\nrow3\n")
    assert entry["digest"] == _hashlib.sha256(b"row1,row2\nrow3\n").hexdigest()
    assert entry["digest_allowed"] is True
    assert set(entry) == {"path", "file_type", "size", "digest", "digest_allowed"}


def test_leaf06_regular_file_omits_digest_when_disabled(tmp_path):
    inp = _make_input(tmp_path)
    (inp / "data.csv").write_bytes(b"payload")
    record, failure, present = scan_input_lstat(tmp_path, "input", digests_enabled=False)
    assert failure is None
    assert present is True
    (entry,) = [e for e in record["lstat_entries"] if e["path"] == "input/data.csv"]
    assert entry["file_type"] == "regular"
    assert "digest" not in entry
    assert entry["digest_allowed"] is False
    assert set(entry) == {"path", "file_type", "size", "digest_allowed"}


def test_leaf06_secret_like_file_has_no_digest_or_content(tmp_path):
    inp = _make_input(tmp_path)
    secret_value = "SUPERSECRET-hunter2-value"
    (inp / "token.txt").write_text(secret_value, encoding="utf-8")
    (inp / ".env").write_text("password=hunter2", encoding="utf-8")
    (inp / "creds.pem").write_text("-----BEGIN PRIVATE KEY-----", encoding="utf-8")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert present is True
    for name in ("token.txt", ".env", "creds.pem"):
        (entry,) = [
            e for e in record["lstat_entries"] if e["path"] == f"input/{name}"
        ]
        assert entry["file_type"] == "regular"
        assert "digest" not in entry
        assert entry["secret_like"] is True
        assert entry["content_recorded"] is False
        assert entry["digest_allowed"] is False
        assert isinstance(entry["note"], str) and entry["note"]
        assert set(entry) == {
            "path",
            "file_type",
            "size",
            "secret_like",
            "content_recorded",
            "note",
            "digest_allowed",
        }
    # No content bytes, secret values, or digests anywhere in the record.
    blob = repr(record)
    assert secret_value not in blob
    assert "hunter2" not in blob
    assert "BEGIN PRIVATE" not in blob
    for value in _walk_all_strings(record):
        assert not re.match(r"^[0-9a-fA-F]{64}$", str(value))


def test_leaf06_relative_symlink_records_text_without_following(tmp_path):
    inp = _make_input(tmp_path)
    (inp / "real.txt").write_text("real", encoding="utf-8")
    os.symlink("../shared/linked.bin", inp / "linked.bin")
    elsewhere = tmp_path / "shared" / "linked.bin"
    elsewhere.parent.mkdir()
    elsewhere.write_text("linked", encoding="utf-8")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert present is True
    (entry,) = [e for e in record["lstat_entries"] if e["path"] == "input/linked.bin"]
    assert entry["file_type"] == "symlink"
    assert entry["link_text"] == "../shared/linked.bin"
    assert entry["link_kind"] == "relative"
    assert entry["followed"] is False
    assert entry["target_resolved"] is None
    assert isinstance(entry["size"], int)
    assert set(entry) == {
        "path",
        "file_type",
        "link_text",
        "link_kind",
        "size",
        "followed",
        "target_resolved",
    }
    # The dangling target was never followed: nothing was created there
    # through the link and only real input entries were inventoried.
    assert [e["path"] for e in record["lstat_entries"] if e["path"].endswith("linked.bin")] == [
        "input/linked.bin"
    ]


def test_leaf06_absolute_symlink_records_absolute_kind(tmp_path):
    inp = _make_input(tmp_path)
    os.symlink("/absolute/target/that/does/not/exist", inp / "abs-link")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert present is True
    (entry,) = [e for e in record["lstat_entries"] if e["path"] == "input/abs-link"]
    assert entry["file_type"] == "symlink"
    assert entry["link_text"] == "/absolute/target/that/does/not/exist"
    assert entry["link_kind"] == "absolute"
    assert entry["followed"] is False
    assert entry["target_resolved"] is None


def test_leaf06_symlink_directory_is_not_traversed(tmp_path):
    inp = _make_input(tmp_path)
    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    (real_dir / "inside.txt").write_text("inside", encoding="utf-8")
    os.symlink(real_dir, inp / "dir-link")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert present is True
    paths = [e["path"] for e in record["lstat_entries"]]
    assert paths == ["input/dir-link"]
    (entry,) = record["lstat_entries"]
    assert entry["file_type"] == "symlink"
    assert entry["followed"] is False
    assert entry["target_resolved"] is None


def test_leaf06_directory_entry_has_closed_shape(tmp_path):
    inp = _make_input(tmp_path)
    (inp / "sub").mkdir()
    (inp / "sub" / "f.txt").write_text("x", encoding="utf-8")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    (entry,) = [e for e in record["lstat_entries"] if e["path"] == "input/sub"]
    assert entry == {"path": "input/sub", "file_type": "directory", "size": entry["size"]}
    assert set(entry) == {"path", "file_type", "size"}
    assert isinstance(entry["size"], int)


def test_leaf06_other_file_type_entry_closed_shape(tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("platform cannot create a FIFO fixture for the other-file-type entry")
    inp = _make_input(tmp_path)
    os.mkfifo(inp / "pipe")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert present is True
    (entry,) = [e for e in record["lstat_entries"] if e["path"] == "input/pipe"]
    assert entry["file_type"] == "other"
    assert set(entry) == {"path", "file_type", "size"}
    assert isinstance(entry["size"], int)


def test_leaf06_missing_input_returns_empty_inventory_not_error(tmp_path):
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert record == {
        "retained_in_place": True,
        "no_input_content_copied": True,
        "lstat_entries": [],
    }
    assert failure is None
    assert present is False


def test_leaf06_input_rel_can_point_at_nested_input_dir(tmp_path):
    deep = tmp_path / "tasks" / "t1"
    deep.mkdir(parents=True)
    (deep / "input" / "f.txt").parent.mkdir()
    (deep / "input" / "f.txt").write_text("f", encoding="utf-8")
    record, failure, present = scan_input_lstat(tmp_path, "tasks/t1/input")
    assert failure is None
    assert present is True
    assert [e["path"] for e in record["lstat_entries"]] == ["tasks/t1/input/f.txt"]


def test_leaf06_every_entry_path_under_input_rel_and_sorted(tmp_path):
    inp = _make_input(tmp_path)
    for rel in ("b", "a/c", "a/b", "z", "a"):
        target = inp / rel
        if rel in ("a", "a/c"):
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(rel, encoding="utf-8")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    paths = [e["path"] for e in record["lstat_entries"]]
    assert paths == sorted(paths)
    for path in paths:
        assert path == "input" or path.startswith("input/")


def test_leaf06_scandir_oserror_maps_to_input_unreadable(tmp_path, monkeypatch):
    inp = _make_input(tmp_path)
    (inp / "sub").mkdir()
    (inp / "sub" / "f.txt").write_text("x", encoding="utf-8")
    (inp / "g.txt").write_text("g", encoding="utf-8")
    real_scandir = os.scandir
    blocked = os.fspath(inp / "sub")

    def failing_scandir(path, *args, **kwargs):
        if os.fspath(path) == blocked:
            raise PermissionError("simulated scandir failure")
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", failing_scandir)
    calls = _watch_write_capable(monkeypatch)
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert record is None
    assert failure is not None
    _assert_input_unreadable(failure)
    assert present is True
    assert calls == []


def test_leaf06_lstat_oserror_maps_to_input_unreadable(tmp_path, monkeypatch):
    inp = _make_input(tmp_path)
    (inp / "f.txt").write_text("x", encoding="utf-8")
    real_lstat = os.lstat
    blocked = os.fspath(inp / "f.txt")

    def failing_lstat(path, *args, **kwargs):
        if os.fspath(path) == blocked:
            raise PermissionError("simulated lstat failure")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing_lstat)
    calls = _watch_write_capable(monkeypatch)
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert record is None
    assert failure is not None
    _assert_input_unreadable(failure)
    assert present is True
    assert calls == []


def test_leaf06_readlink_oserror_maps_to_input_unreadable(tmp_path, monkeypatch):
    inp = _make_input(tmp_path)
    os.symlink("target", inp / "link")
    real_readlink = os.readlink
    blocked = os.fspath(inp / "link")

    def failing_readlink(path, *args, **kwargs):
        if os.fspath(path) == blocked:
            raise OSError("simulated readlink failure")
        return real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", failing_readlink)
    calls = _watch_write_capable(monkeypatch)
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert record is None
    assert failure is not None
    _assert_input_unreadable(failure)
    assert present is True
    assert calls == []


def test_leaf06_digest_read_oserror_maps_to_input_unreadable(tmp_path, monkeypatch):
    inp = _make_input(tmp_path)
    (inp / "f.txt").write_text("x", encoding="utf-8")
    real_open = open
    blocked = os.fspath(inp / "f.txt")

    def failing_open(file, mode="r", *args, **kwargs):
        if os.fspath(file) == blocked:
            raise PermissionError("simulated digest-read failure")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", failing_open)
    calls = _watch_write_capable(monkeypatch)
    # _watch_write_capable re-patches open with the guarded delegating
    # wrapper; layer the digest-read failure on top of it.
    guarded = open

    def failing_guarded(file, mode="r", *args, **kwargs):
        if os.fspath(file) == blocked:
            raise PermissionError("simulated digest-read failure")
        return guarded(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", failing_guarded)
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert record is None
    assert failure is not None
    _assert_input_unreadable(failure)
    assert present is True
    assert calls == []


def test_leaf06_no_write_capability_called(tmp_path, monkeypatch):
    inp = _make_input(tmp_path)
    (inp / "a.md").write_text("a", encoding="utf-8")
    (inp / "sub").mkdir()
    (inp / "sub" / "b.md").write_text("b", encoding="utf-8")
    (inp / "token.txt").write_text("sec", encoding="utf-8")
    os.symlink("a.md", inp / "link")
    calls = _watch_write_capable(monkeypatch)
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert present is True
    assert calls == []


def test_leaf06_no_writes_with_digests_disabled_or_missing(tmp_path, monkeypatch):
    inp = _make_input(tmp_path)
    (inp / "a.md").write_text("a", encoding="utf-8")
    calls = _watch_write_capable(monkeypatch)
    record, failure, present = scan_input_lstat(tmp_path, "input", digests_enabled=False)
    assert failure is None
    assert present is True
    calls.clear()
    record, failure, present = scan_input_lstat(tmp_path, "no-such-input")
    assert failure is None
    assert record is not None
    assert present is False
    assert calls == []


def test_leaf06_input_tree_unchanged_after_scan(tmp_path):
    inp = _make_input(tmp_path)
    (inp / "sub").mkdir()
    (inp / "sub" / "b.md").write_text("b", encoding="utf-8")
    (inp / "a.md").write_text("a", encoding="utf-8")
    (inp / "token.txt").write_text("sec", encoding="utf-8")
    os.symlink("../shared", inp / "link")
    before = _snapshot_tree(tmp_path)
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert failure is None
    assert _snapshot_tree(tmp_path) == before


def test_leaf06_symlinked_input_root_refuses_without_following(tmp_path):
    elsewhere = tmp_path / "elsewhere-input"
    elsewhere.mkdir()
    (elsewhere / "f.txt").write_text("x", encoding="utf-8")
    link_input = tmp_path / "input"
    os.symlink(elsewhere, link_input)
    before = _snapshot_tree(tmp_path)
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert record is None
    assert failure is not None
    _assert_input_unreadable(failure)
    assert present is True
    # The link was not followed and nothing was traversed or modified:
    # the elsewhere tree is byte-identical and the link still points at it.
    assert _snapshot_tree(tmp_path) == before
    assert os.readlink(tmp_path / "input") == os.fspath(elsewhere)


def test_leaf06_input_path_is_regular_file_refuses(tmp_path):
    plain = tmp_path / "input"
    plain.write_text("x", encoding="utf-8")
    record, failure, present = scan_input_lstat(tmp_path, "input")
    assert record is None
    assert failure is not None
    _assert_input_unreadable(failure)
    assert present is True


def test_leaf06_unusable_abs_root_refuses(tmp_path):
    record, failure, present = scan_input_lstat(12, "input")
    assert record is None
    assert failure is not None
    _assert_input_unreadable(failure)
    assert present is False


def test_leaf06_reason_code_family_is_closed():
    assert legacy_upgrade.INPUT_UNREADABLE == "INPUT_UNREADABLE"
    assert _INPUT_UNREADABLE == "INPUT_UNREADABLE"


def test_leaf06_private_scan_error_is_closed_private_exception(tmp_path):
    inp = _make_input(tmp_path)
    (inp / "f.txt").write_text("x", encoding="utf-8")
    error = legacy_upgrade._InputScanError(inp / "f.txt", OSError("boom"))
    assert isinstance(error, Exception)
    assert error.path == inp / "f.txt"
    assert isinstance(error.original, OSError)
    # Private, closed shape: exactly path and original attributes.
    assert vars(error) == {"path": inp / "f.txt", "original": error.original}


# Leaf 07 — precheck_regular_source

_SOURCE_CODES = frozenset(
    {
        "SOURCE_MISSING",
        "SOURCE_UNREADABLE",
        "SOURCE_NOT_REGULAR",
        "SOURCE_SYMLINK_ANCESTOR",
    }
)

precheck_regular_source = legacy_upgrade.precheck_regular_source


def _spec(path: str) -> dict:
    """One minimal validated SourceSpec for the given relative path."""
    return {
        "path": path,
        "category": "task-document",
        "reason": None,
        "secret_like": None,
    }


def _assert_source_failure(failure, code: str) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == code
    assert code in _SOURCE_CODES
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def test_leaf07_readable_regular_source_returns_regular(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "TASK.md").write_text("body", encoding="utf-8")
    route, failure = precheck_regular_source(tmp_path, _spec("docs/TASK.md"))
    assert failure is None
    assert route == "regular"


def test_leaf07_top_level_regular_source_returns_regular(tmp_path):
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    route, failure = precheck_regular_source(tmp_path, _spec("TASK.md"))
    assert failure is None
    assert route == "regular"


def test_leaf07_deeply_nested_regular_source_returns_regular(tmp_path):
    nested = tmp_path / "a" / "b" / "c"
    nested.mkdir(parents=True)
    (nested / "leaf.md").write_text("leaf", encoding="utf-8")
    route, failure = precheck_regular_source(
        tmp_path, _spec("a/b/c/leaf.md")
    )
    assert failure is None
    assert route == "regular"


def test_leaf07_missing_source_refuses_source_missing(tmp_path):
    (tmp_path / "docs").mkdir()
    route, failure = precheck_regular_source(tmp_path, _spec("docs/nope.md"))
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_MISSING")


def test_leaf07_missing_parent_directory_refuses_source_missing(tmp_path):
    route, failure = precheck_regular_source(tmp_path, _spec("no/such/file.md"))
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_MISSING")


def test_leaf07_directory_source_refuses_source_not_regular(tmp_path):
    (tmp_path / "adir").mkdir()
    route, failure = precheck_regular_source(tmp_path, _spec("adir"))
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_NOT_REGULAR")


def test_leaf07_fifo_source_refuses_source_not_regular(tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("platform cannot create a FIFO fixture for this precheck")
    os.mkfifo(tmp_path / "pipe")
    route, failure = precheck_regular_source(tmp_path, _spec("pipe"))
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_NOT_REGULAR")


def test_leaf07_non_regular_ancestor_file_refuses_source_missing(tmp_path):
    # A file where a directory component should be: the final source
    # cannot exist beneath it.
    (tmp_path / "plain.txt").write_text("x", encoding="utf-8")
    route, failure = precheck_regular_source(
        tmp_path, _spec("plain.txt/below.md")
    )
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_MISSING")


def test_leaf07_source_symlink_routes_symlink_without_refusal(tmp_path):
    target = tmp_path / "real.md"
    target.write_text("real", encoding="utf-8")
    os.symlink("real.md", tmp_path / "link.md")
    route, failure = precheck_regular_source(tmp_path, _spec("link.md"))
    assert failure is None
    assert route == "symlink"


def test_leaf07_dangling_source_symlink_routes_symlink(tmp_path):
    # The link itself is the source: routing happens without any
    # resolution or existence check of the target.
    os.symlink("does/not/exist", tmp_path / "dangling.md")
    route, failure = precheck_regular_source(tmp_path, _spec("dangling.md"))
    assert failure is None
    assert route == "symlink"


def test_leaf07_source_symlink_does_not_read_link_text(tmp_path, monkeypatch):
    target = tmp_path / "real.md"
    target.write_text("real", encoding="utf-8")
    os.symlink("real.md", tmp_path / "link.md")
    readlink_calls: list[str] = []
    real_readlink = os.readlink

    def watched_readlink(path, *args, **kwargs):
        readlink_calls.append(os.fspath(path))
        return real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", watched_readlink)
    route, failure = precheck_regular_source(tmp_path, _spec("link.md"))
    assert failure is None
    assert route == "symlink"
    assert readlink_calls == []


def test_leaf07_symlink_ancestor_refuses_source_symlink_ancestor(tmp_path):
    real_dir = tmp_path / "real-dir"
    (real_dir / "inner").mkdir(parents=True)
    (real_dir / "inner" / "file.md").write_text("x", encoding="utf-8")
    os.symlink(real_dir, tmp_path / "link-dir")
    route, failure = precheck_regular_source(
        tmp_path, _spec("link-dir/inner/file.md")
    )
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_SYMLINK_ANCESTOR")


def test_leaf07_deep_symlink_ancestor_refuses(tmp_path):
    real_dir = tmp_path / "real-tree"
    (real_dir / "a" / "b").mkdir(parents=True)
    os.symlink(real_dir / "a", tmp_path / "a-link")
    route, failure = precheck_regular_source(
        tmp_path, _spec("a-link/b/c.md")
    )
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_SYMLINK_ANCESTOR")


def test_leaf07_symlink_ancestor_checked_before_final_component(tmp_path):
    # Even a dangling final component under a symlinked parent must
    # report the ancestor, not SOURCE_MISSING.
    real_dir = tmp_path / "real-dir"
    real_dir.mkdir(parents=True)
    os.symlink(real_dir, tmp_path / "link-dir")
    route, failure = precheck_regular_source(
        tmp_path, _spec("link-dir/absent.md")
    )
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_SYMLINK_ANCESTOR")


def test_leaf07_regular_under_real_directories_not_link_ancestors(tmp_path):
    # A directory named like a link but real passes; only actual
    # symlinked ancestors refuse.
    (tmp_path / "pkg" / "nested").mkdir(parents=True)
    (tmp_path / "pkg" / "nested" / "f.md").write_text("f", encoding="utf-8")
    route, failure = precheck_regular_source(
        tmp_path, _spec("pkg/nested/f.md")
    )
    assert failure is None
    assert route == "regular"


def test_leaf07_unreadable_lstat_probe_refuses_source_unreadable(
    tmp_path, monkeypatch
):
    (tmp_path / "f.md").write_text("x", encoding="utf-8")
    real_lstat = os.lstat
    blocked = os.fspath(tmp_path / "f.md")

    def failing_lstat(path, *args, **kwargs):
        if os.fspath(path) == blocked:
            raise PermissionError("simulated lstat failure")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing_lstat)
    route, failure = precheck_regular_source(tmp_path, _spec("f.md"))
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_UNREADABLE")


def test_leaf07_unreadable_parent_lstat_refuses_source_unreadable(
    tmp_path, monkeypatch
):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "f.md").write_text("x", encoding="utf-8")
    real_lstat = os.lstat
    blocked = os.fspath(tmp_path / "d")

    def failing_lstat(path, *args, **kwargs):
        if os.fspath(path) == blocked:
            raise PermissionError("simulated parent lstat failure")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing_lstat)
    route, failure = precheck_regular_source(tmp_path, _spec("d/f.md"))
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_UNREADABLE")


def test_leaf07_unreadable_access_probe_refuses_source_unreadable(
    tmp_path, monkeypatch
):
    (tmp_path / "f.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(os, "access", lambda *a, **k: False)
    route, failure = precheck_regular_source(tmp_path, _spec("f.md"))
    assert route is None
    assert failure is not None
    _assert_source_failure(failure, "SOURCE_UNREADABLE")


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX permission bits are needed for a real unreadable fixture",
)
def test_leaf07_unreadable_permissions_refuse_source_unreadable(
    tmp_path,
):
    if os.geteuid() == 0:
        pytest.skip("root bypasses permission checks; simulated probe covers it")
    secret_dir = tmp_path / "locked"
    secret_dir.mkdir()
    locked = secret_dir / "f.md"
    locked.write_text("x", encoding="utf-8")
    os.chmod(secret_dir, 0o000)
    try:
        # A source under a directory we cannot search: os.access fails.
        route, failure = precheck_regular_source(tmp_path, _spec("locked/f.md"))
        assert route is None
        assert failure is not None
        assert failure["code"] == "SOURCE_UNREADABLE"
    finally:
        os.chmod(secret_dir, 0o755)


def test_leaf07_every_refusal_returns_no_route_and_closed_failure(tmp_path):
    (tmp_path / "dirsrc").mkdir()
    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    os.symlink(real_dir, tmp_path / "link-dir")
    (tmp_path / "gone.md").write_text("x", encoding="utf-8")
    os.unlink(tmp_path / "gone.md")
    refusals = (
        ("missing.md", "SOURCE_MISSING"),
        ("dirsrc", "SOURCE_NOT_REGULAR"),
        ("link-dir/x.md", "SOURCE_SYMLINK_ANCESTOR"),
    )
    for path, code in refusals:
        route, failure = precheck_regular_source(tmp_path, _spec(path))
        assert route is None, f"{code}: expected no route"
        assert failure is not None
        _assert_source_failure(failure, code)
    assert set(
        failure["code"] for failure in (
            precheck_regular_source(tmp_path, _spec(p))[1]
            for p, _ in refusals
        )
    ) <= _SOURCE_CODES


def test_leaf07_no_source_bytes_opened_or_read(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "TASK.md").write_text("body", encoding="utf-8")
    target = tmp_path / "real.md"
    target.write_text("real", encoding="utf-8")
    os.symlink("real.md", tmp_path / "link.md")
    open_calls: list[str] = []
    real_open = open

    def guarded_open(file, mode="r", *args, **kwargs):
        open_calls.append(os.fspath(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", guarded_open)
    for path in ("docs/TASK.md", "link.md"):
        route, failure = precheck_regular_source(tmp_path, _spec(path))
        assert failure is None
    # Nothing was ever opened: no read, no digest, no link text.
    assert open_calls == []
    # Bytes of the source never entered any result.
    route, failure = precheck_regular_source(tmp_path, _spec("docs/TASK.md"))
    assert "body" not in repr(route)


def test_leaf07_no_write_capable_operation_called(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "TASK.md").write_text("body", encoding="utf-8")
    os.symlink("real.md", tmp_path / "link.md")
    (tmp_path / "dirsrc").mkdir()
    calls: list[str] = []
    for target in (
        "os.mkdir",
        "os.makedirs",
        "os.rename",
        "os.replace",
        "os.symlink",
        "os.link",
        "os.unlink",
        "os.remove",
        "os.rmdir",
        "os.chmod",
        "os.chown",
        "os.utime",
        "os.truncate",
        "os.path.realpath",
        "pathlib.Path.resolve",
        "pathlib.Path.chmod",
        "pathlib.Path.write_text",
        "pathlib.Path.write_bytes",
        "pathlib.Path.unlink",
        "pathlib.Path.rename",
        "pathlib.Path.replace",
        "pathlib.Path.touch",
    ):
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    real_open = open

    def guarded_open(file, mode="r", *args, **kwargs):
        if any(flag in str(mode) for flag in ("w", "a", "x", "+")):
            calls.append("builtins.open:write")
            raise AssertionError(f"write-mode open forbidden: {file}")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", guarded_open)
    cases = (
        "docs/TASK.md",
        "link.md",
        "missing.md",
        "dirsrc",
    )
    for path in cases:
        route, failure = precheck_regular_source(tmp_path, _spec(path))
        assert (route is None) != (failure is None)
    assert calls == []


def test_leaf07_symlink_source_tree_unchanged(tmp_path):
    target = tmp_path / "real.md"
    target.write_text("real", encoding="utf-8")
    os.symlink("real.md", tmp_path / "link.md")
    before = _snapshot_tree(tmp_path)
    route, failure = precheck_regular_source(tmp_path, _spec("link.md"))
    assert failure is None
    assert route == "symlink"
    assert _snapshot_tree(tmp_path) == before
    # The link was not relocated or rewritten.
    assert os.readlink(tmp_path / "link.md") == "real.md"


def test_leaf07_unusable_abs_root_fails_closed(tmp_path):
    for root in (12, object()):
        route, failure = precheck_regular_source(root, _spec("f.md"))
        assert route is None
        assert failure is not None
        _assert_source_failure(failure, "SOURCE_UNREADABLE")


def test_leaf07_reason_code_family_is_closed():
    assert legacy_upgrade.SOURCE_MISSING == "SOURCE_MISSING"
    assert legacy_upgrade.SOURCE_UNREADABLE == "SOURCE_UNREADABLE"
    assert legacy_upgrade.SOURCE_NOT_REGULAR == "SOURCE_NOT_REGULAR"
    assert legacy_upgrade.SOURCE_SYMLINK_ANCESTOR == "SOURCE_SYMLINK_ANCESTOR"
    assert legacy_upgrade._SOURCE_FAILURE_CODES == _SOURCE_CODES
    assert legacy_upgrade._SOURCE_ROUTE_REGULAR == "regular"
    assert legacy_upgrade._SOURCE_ROUTE_SYMLINK == "symlink"


def test_leaf07_routing_values_are_exactly_regular_or_symlink(tmp_path):
    (tmp_path / "a.md").write_text("a", encoding="utf-8")
    os.symlink("a.md", tmp_path / "l.md")
    (tmp_path / "d").mkdir()
    results = [
        precheck_regular_source(tmp_path, _spec(p))
        for p in ("a.md", "l.md", "d", "nope.md")
    ]
    for route, failure in results:
        assert (route is None) != (failure is None)
        if route is not None:
            assert route in ("regular", "symlink")


# Leaf 08 — capture_regular_source_file

_CAPTURE_CODES = frozenset({"CAPTURE_WRITE_FAILED", "CAPTURE_DIGEST_MISMATCH"})

_GENERATION_REL = "upgrade-source/20261202-080909"

capture_regular_source_file = legacy_upgrade.capture_regular_source_file


def _generation(tmp_path: Path) -> str:
    (tmp_path / Path(_GENERATION_REL)).mkdir(parents=True, exist_ok=True)
    return _GENERATION_REL


def _capture_spec(path: str, category: str = "task-document", reason=None) -> dict:
    return {
        "path": path,
        "category": category,
        "reason": reason,
        "secret_like": None,
    }


def _assert_capture_failure(failure, code: str) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == code
    assert code in _CAPTURE_CODES
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _envelope_listing(tmp_path: Path) -> set[str]:
    """Generation-relative listing of everything under upgrade-source/."""
    envelope = tmp_path / "upgrade-source"
    if not envelope.is_dir():
        return set()
    return {
        str(p.relative_to(envelope)) for p in sorted(envelope.rglob("*"))
    }


def test_leaf08_copies_source_bytes_byte_for_byte(tmp_path):
    gen = _generation(tmp_path)
    payload = b"\x00\x01\xffbinary \xe2\x9c\x93 bytes\n" * 3
    (tmp_path / "TASK.md").write_bytes(payload)
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    assert failure is None
    assert record is not None
    stored = tmp_path / record["stored_rel"]
    assert stored.is_file()
    assert stored.read_bytes() == payload


def test_leaf08_source_and_stored_digests_match_returned_record(tmp_path):
    gen = _generation(tmp_path)
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    assert failure is None
    assert record is not None
    assert set(record) == {
        "path",
        "category",
        "reason",
        "size",
        "sha256",
        "stored_rel",
    }
    assert record["path"] == "TASK.md"
    assert record["category"] == "task-document"
    assert record["reason"] is None
    assert record["size"] == len(b"body")
    assert record["sha256"] == _sha256(tmp_path / "TASK.md")
    assert record["sha256"] == _sha256(tmp_path / record["stored_rel"])
    assert (
        record["stored_rel"]
        == f"{gen}/task-documents/TASK.md"
    )


def test_leaf08_source_content_and_mode_unchanged(tmp_path):
    gen = _generation(tmp_path)
    payload = b"keep me exactly\n"
    source = tmp_path / "TASK.md"
    source.write_bytes(payload)
    os.chmod(source, 0o640)
    before_mode = stat.S_IMODE(os.lstat(source).st_mode)
    before_digest = _sha256(source)
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    assert failure is None
    assert record is not None
    assert source.read_bytes() == payload
    assert _sha256(source) == before_digest
    assert stat.S_IMODE(os.lstat(source).st_mode) == before_mode
    assert stat.S_ISREG(os.lstat(source).st_mode)


def test_leaf08_two_distinct_specs_two_distinct_stored_files(tmp_path):
    gen = _generation(tmp_path)
    (tmp_path / "TASK.md").write_text("task", encoding="utf-8")
    (tmp_path / "STEP.md").write_text("step", encoding="utf-8")
    first, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    assert failure is None
    second, failure = capture_regular_source_file(
        tmp_path, _capture_spec("STEP.md", "step-brief"), gen
    )
    assert failure is None
    assert first["stored_rel"] != second["stored_rel"]
    assert (tmp_path / first["stored_rel"]).is_file()
    assert (tmp_path / second["stored_rel"]).is_file()
    assert (tmp_path / first["stored_rel"]).read_text(encoding="utf-8") == "task"
    assert (tmp_path / second["stored_rel"]).read_text(encoding="utf-8") == "step"


def test_leaf08_stored_path_under_requested_generation_prefix(tmp_path):
    gen = _generation(tmp_path)
    (tmp_path / "CLAIM.md").write_text("claim", encoding="utf-8")
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("CLAIM.md", "completion-claim"), gen
    )
    assert failure is None
    assert record is not None
    stored_rel = record["stored_rel"]
    assert stored_rel.startswith(f"{gen}/")
    parts = PurePosixPath(stored_rel).parts
    assert parts[:2] == PurePosixPath(gen).parts
    assert stored_rel == f"{gen}/completion-claims/CLAIM.md"
    stored_abs = tmp_path / stored_rel
    assert stored_abs.is_file()
    assert stored_abs.parent == tmp_path / gen / "completion-claims"


def test_leaf08_existing_generation_reused_no_unrelated_files(tmp_path):
    gen = _generation(tmp_path)
    gen_id = gen.split("/")[-1]
    preexisting = tmp_path / gen / "README.md"
    preexisting.write_text("preexisting", encoding="utf-8")
    before = _envelope_listing(tmp_path)
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    assert failure is None
    assert record is not None
    after = _envelope_listing(tmp_path)
    assert after - before == {
        f"{gen_id}/task-documents",
        f"{gen_id}/task-documents/TASK.md",
    }
    assert preexisting.read_text(encoding="utf-8") == "preexisting"


def test_leaf08_unwritable_envelope_parent_returns_capture_write_failed(tmp_path):
    gen = _generation(tmp_path)
    gen_id = gen.split("/")[-1]
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    category_dir = tmp_path / gen / "task-documents"
    category_dir.mkdir()
    os.chmod(category_dir, 0o500)
    try:
        record, failure = capture_regular_source_file(
            tmp_path, _capture_spec("TASK.md"), gen
        )
        assert record is None
        assert failure is not None
        _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")
        context = failure["context"]
        assert context is not None
        assert context["write_set"] == [f"{gen}/task-documents/TASK.md"]
        assert f"{gen_id}/task-documents/TASK.md" not in _envelope_listing(tmp_path)
    finally:
        os.chmod(category_dir, 0o700)


def test_leaf08_write_oserror_returns_capture_write_failed(tmp_path):
    gen = _generation(tmp_path)
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    real_open = os.open

    def failing_open(path, flags, *args, **kwargs):
        if os.fspath(path) == os.fspath(tmp_path / gen / "task-documents" / "TASK.md"):
            raise OSError(28, "simulated no space left on device")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(os, "open", failing_open)
    try:
        record, failure = capture_regular_source_file(
            tmp_path, _capture_spec("TASK.md"), gen
        )
    finally:
        monkeypatch.undo()
    assert record is None
    assert failure is not None
    _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")
    assert failure["context"]["write_set"] == [
        f"{gen}/task-documents/TASK.md"
    ]
    assert (tmp_path / gen / "task-documents").is_dir()
    assert not (tmp_path / gen / "task-documents" / "TASK.md").exists()


def test_leaf08_existing_stored_file_refused_not_overwritten(tmp_path):
    gen = _generation(tmp_path)
    (tmp_path / "TASK.md").write_text("new body", encoding="utf-8")
    stored = tmp_path / gen / "task-documents" / "TASK.md"
    stored.parent.mkdir(parents=True)
    stored.write_text("existing evidence", encoding="utf-8")
    before = stored.read_bytes()
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    assert record is None
    assert failure is not None
    _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")
    assert stored.read_bytes() == before
    assert (tmp_path / "TASK.md").read_text(encoding="utf-8") == "new body"


def test_leaf08_symlink_source_refused_without_following(tmp_path):
    gen = _generation(tmp_path)
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    os.symlink("real.md", tmp_path / "link.md")
    before = _envelope_listing(tmp_path)
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("link.md"), gen
    )
    assert record is None
    assert failure is not None
    _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")
    assert failure["context"]["write_set"] == []
    assert os.readlink(tmp_path / "link.md") == "real.md"
    assert (tmp_path / "real.md").read_text(encoding="utf-8") == "real"
    assert _envelope_listing(tmp_path) == before


def test_leaf08_symlink_race_between_lstat_and_open_refused(tmp_path):
    # Simulate the regular->symlink race: lstat sees a regular file but
    # by open time the path is a symlink.  O_NOFOLLOW makes the open
    # itself fail (ELOOP); the fallback path has no O_NOFOLLOW, so the
    # identity check catches it.  Either way the refusal is closed.
    gen = _generation(tmp_path)
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    raced = tmp_path / "raced.md"
    raced.write_text("original", encoding="utf-8")
    source_abs = tmp_path / "raced.md"

    if hasattr(os, "O_NOFOLLOW"):
        # With O_NOFOLLOW the open on a symlinked path raises ELOOP
        # directly: emulate the post-lstat swap.
        real_open = os.open

        def swap_open(path, flags, *args, **kwargs):
            if os.fspath(path) == os.fspath(source_abs) and not (
                flags & os.O_WRONLY
            ):
                os.unlink(raced)
                os.symlink("real.md", raced)
            return real_open(path, flags, *args, **kwargs)

        mp = pytest.MonkeyPatch()
        mp.setattr(os, "open", swap_open)
        try:
            record, failure = capture_regular_source_file(
                tmp_path, _capture_spec("raced.md"), gen
            )
        finally:
            mp.undo()
        assert record is None
        assert failure is not None
        _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")
        assert failure["context"]["write_set"] == []
        assert "raced.md" not in _envelope_listing(tmp_path)
    else:
        # Without O_NOFOLLOW: swap before open so the fstat identity
        # check must refuse the changed source.
        real_lstat = os.lstat
        state = {"swapped": False}

        def swap_lstat(path, *args, **kwargs):
            result = real_lstat(path, *args, **kwargs)
            if os.fspath(path) == os.fspath(source_abs) and not state["swapped"]:
                state["swapped"] = True
                os.unlink(raced)
                os.symlink("real.md", raced)
            return result

        mp = pytest.MonkeyPatch()
        mp.setattr(os, "lstat", swap_lstat)
        try:
            record, failure = capture_regular_source_file(
                tmp_path, _capture_spec("raced.md"), gen
            )
        finally:
            mp.undo()
        assert record is None
        assert failure is not None
        _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")


def test_leaf08_non_regular_source_refused(tmp_path):
    gen = _generation(tmp_path)
    (tmp_path / "adir").mkdir()
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("adir"), gen
    )
    assert record is None
    assert failure is not None
    _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")
    assert (tmp_path / gen / "task-documents").is_dir() is False


def test_leaf08_corrupted_stored_write_returns_capture_digest_mismatch(
    tmp_path, monkeypatch
):
    gen = _generation(tmp_path)
    (tmp_path / "TASK.md").write_text("honest bytes", encoding="utf-8")
    stored = tmp_path / gen / "task-documents" / "TASK.md"
    real_open = os.open
    real_write = os.write

    def corrupting_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if (
            os.fspath(path) == os.fspath(stored)
            and (flags & os.O_WRONLY)
            and (flags & os.O_CREAT)
        ):
            monkeypatch.setattr(os, "write", _corrupting_write_factory(fd))
        return fd

    def _corrupting_write_factory(stored_fd):
        def wrapped(fd, data, *args, **kwargs):
            data = bytes(data)
            if fd == stored_fd:
                return real_write(fd, b"X" * len(data))
            return real_write(fd, data, *args, **kwargs)

        return wrapped

    monkeypatch.setattr(os, "open", corrupting_open)
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    monkeypatch.undo()
    assert record is None
    assert failure is not None
    _assert_capture_failure(failure, "CAPTURE_DIGEST_MISMATCH")
    context = failure["context"]
    assert context["write_set"] == [f"{gen}/task-documents/TASK.md"]
    assert context["source_sha256"] == _sha256(tmp_path / "TASK.md")
    # The partial stored file is preserved as evidence, not deleted.
    assert stored.is_file()
    assert stored.read_bytes() == b"X" * len(b"honest bytes")
    assert (tmp_path / "TASK.md").read_text(encoding="utf-8") == "honest bytes"


def test_leaf08_no_manifest_or_path_map_files_written(tmp_path):
    gen = _generation(tmp_path)
    gen_id = gen.split("/")[-1]
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    assert failure is None
    listing = _envelope_listing(tmp_path)
    assert listing == {
        gen_id,
        f"{gen_id}/task-documents",
        f"{gen_id}/task-documents/TASK.md",
    }
    for forbidden in (
        "source-manifest.json",
        "path-map.json",
        "task-summary.json",
        "README.md",
    ):
        assert (tmp_path / gen / forbidden).exists() is False
    assert not any(p.is_symlink() for p in (tmp_path / gen).rglob("*"))


def test_leaf08_reason_code_family_is_closed():
    assert legacy_upgrade.CAPTURE_WRITE_FAILED == "CAPTURE_WRITE_FAILED"
    assert legacy_upgrade.CAPTURE_DIGEST_MISMATCH == "CAPTURE_DIGEST_MISMATCH"
    assert legacy_upgrade._CAPTURE_FAILURE_CODES == _CAPTURE_CODES
    assert legacy_upgrade.CapturedFile is not None


def test_leaf08_nested_source_stored_under_generation(tmp_path):
    gen = _generation(tmp_path)
    nested = tmp_path / "docs" / "deep"
    nested.mkdir(parents=True)
    (nested / "TASK.md").write_text("deep", encoding="utf-8")
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("docs/deep/TASK.md"), gen
    )
    assert failure is None
    assert record is not None
    assert record["path"] == "docs/deep/TASK.md"
    assert (
        record["stored_rel"] == f"{gen}/task-documents/TASK.md"
    )
    assert (tmp_path / record["stored_rel"]).read_text(encoding="utf-8") == "deep"


def test_leaf08_unusable_abs_root_fails_closed(tmp_path):
    gen = _generation(tmp_path)
    for root in (12, object()):
        record, failure = capture_regular_source_file(
            root, _capture_spec("TASK.md"), gen
        )
        assert record is None
        assert failure is not None
        _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")


def test_leaf08_missing_source_returns_capture_write_failed(tmp_path):
    gen = _generation(tmp_path)
    gen_id = gen.split("/")[-1]
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("nope.md"), gen
    )
    assert record is None
    assert failure is not None
    _assert_capture_failure(failure, "CAPTURE_WRITE_FAILED")
    assert f"{gen_id}/task-documents" not in _envelope_listing(tmp_path)


def test_leaf08_reason_from_spec_is_carried(tmp_path):
    gen = _generation(tmp_path)
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    record, failure = capture_regular_source_file(
        tmp_path,
        _capture_spec("TASK.md", "output-manifest", "referenced by a claim"),
        gen,
    )
    assert failure is None
    assert record is not None
    assert record["category"] == "output-manifest"
    assert record["reason"] == "referenced by a claim"
    assert record["stored_rel"] == f"{gen}/output-manifests/TASK.md"


# Leaf 09 — build_regular_manifest_entry

_ENTRY_CODES = frozenset({"ENTRY_INVALID"})

_MANIFEST_ID = "sm-3f2a9c1e"

build_regular_manifest_entry = legacy_upgrade.build_regular_manifest_entry

_ENTRY_KEYS = (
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
_BINDING_KEYS = (
    "binding_id",
    "original_relative_path",
    "stored_relative_path",
    "object_kind",
    "sha256",
)

_DIGEST = "0" * 63 + "1"  # any 64-character lowercase hex digest


def _captured(
    *,
    category: str = "task-document",
    reason=None,
    size: int = 4,
    sha256: str = _DIGEST,
    path: str = "TASK.md",
    stored_rel: str | None = None,
) -> dict:
    if stored_rel is None:
        directory = legacy_upgrade._CATEGORY_DIRECTORY_NAMES[category] if (
            category in legacy_upgrade._CATEGORY_DIRECTORY_NAMES
        ) else "task-documents"
        stored_rel = f"upgrade-source/20261202-024013/{directory}/{path}"
    return {
        "path": path,
        "category": category,
        "reason": reason,
        "size": size,
        "sha256": sha256,
        "stored_rel": stored_rel,
    }


def _assert_entry_invalid(failure) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == "ENTRY_INVALID"
    assert failure["code"] in _ENTRY_CODES
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def test_leaf09_entry_and_binding_pair_coherence():
    captured = _captured()
    entry, binding = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is not None and binding is not None
    assert entry["path_map_binding"] == binding["binding_id"]
    assert entry["sha256"] == binding["sha256"] == captured["sha256"]
    assert entry["original_relative_path"] == binding["original_relative_path"]
    assert entry["stored_relative_path"] == binding["stored_relative_path"]
    assert entry["entry_id"] == f"{_MANIFEST_ID}-f001"
    assert binding["binding_id"] == "pm-001"
    assert entry["stored_relative_path"].startswith("upgrade-source/")


def test_leaf09_exact_key_sets_for_both_objects():
    captured = _captured()
    entry, binding = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is not None and binding is not None
    assert tuple(entry) == _ENTRY_KEYS
    assert set(entry) == set(_ENTRY_KEYS)
    assert tuple(binding) == _BINDING_KEYS
    assert set(binding) == set(_BINDING_KEYS)
    # No extra keys ever appear in either object.
    assert "extra" not in entry and "extra" not in binding


def test_leaf09_deterministic_entry_and_binding_ids():
    captured = _captured()
    for index in (1, 2, 9, 10, 999):
        entry, binding = build_regular_manifest_entry(
            captured, _MANIFEST_ID, index
        )
        assert entry is not None and binding is not None
        assert entry["entry_id"] == f"{_MANIFEST_ID}-f{index:03d}"
        assert binding["binding_id"] == f"pm-{index:03d}"
    # Same inputs always produce identical outputs (pure determinism).
    first = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    second = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert first == second


def test_leaf09_default_migration_reason_per_category():
    defaults = legacy_upgrade._DEFAULT_MIGRATION_REASONS
    assert set(defaults) == set(legacy_upgrade._SOURCE_CATEGORIES)
    for category in sorted(legacy_upgrade._SOURCE_CATEGORIES):
        captured = _captured(category=category)
        entry, binding = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
        assert entry is not None and binding is not None
        assert entry["migration_reason"] == defaults[category]
        assert isinstance(entry["migration_reason"], str)
        assert entry["migration_reason"]


def test_leaf09_default_migration_reasons_kept_verbatim_from_candidate():
    # The design (Leaf 09) mandates the per-category defaults are kept
    # verbatim from the audited Step 02A candidate.
    assert legacy_upgrade._DEFAULT_MIGRATION_REASONS == {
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


def test_leaf09_explicit_captured_reason_overrides_default():
    captured = _captured(category="task-document", reason="custom reason")
    entry, binding = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is not None and binding is not None
    assert entry["migration_reason"] == "custom reason"
    assert entry["migration_reason"] != legacy_upgrade._DEFAULT_MIGRATION_REASONS[
        "task-document"
    ]
    # A None reason still falls back to the category default.
    none_reason = _captured(category="task-document", reason=None)
    entry_none, _ = build_regular_manifest_entry(none_reason, _MANIFEST_ID, 1)
    assert entry_none["migration_reason"] == (
        legacy_upgrade._DEFAULT_MIGRATION_REASONS["task-document"]
    )
    # An empty-string reason is treated as "no reason" (default applies).
    empty_reason = _captured(category="step-brief", reason="")
    entry_empty, _ = build_regular_manifest_entry(empty_reason, _MANIFEST_ID, 1)
    assert entry_empty["migration_reason"] == (
        legacy_upgrade._DEFAULT_MIGRATION_REASONS["step-brief"]
    )


def test_leaf09_regular_file_and_byte_preserving_fields():
    captured = _captured()
    entry, binding = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is not None and binding is not None
    assert entry["file_type"] == "regular"
    assert binding["object_kind"] == "regular"
    assert entry["byte_preserving"] is True
    assert entry["migration_disposition"] == "CAPTURED"
    assert entry["category"] == captured["category"]
    assert entry["original_relative_path"] == captured["path"]
    assert entry["stored_relative_path"] == captured["stored_rel"]


def test_leaf09_sha256_and_size_propagation():
    sha = "c" * 64
    captured = _captured(size=512, sha256=sha)
    entry, binding = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is not None and binding is not None
    assert entry["sha256"] == sha
    assert binding["sha256"] == sha
    assert entry["size"] == 512
    assert entry["size"] == captured["size"]
    assert "size" not in binding


def test_leaf09_stored_path_under_generation_prefix():
    captured = _captured(
        stored_rel="upgrade-source/20261202-024013/output-manifests/manifest.json"
    )
    entry, binding = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is not None and binding is not None
    prefix = "upgrade-source/20261202-024013/"
    assert entry["stored_relative_path"].startswith(prefix)
    assert binding["stored_relative_path"].startswith(prefix)


@pytest.mark.parametrize(
    "category",
    ["unknown", "", "TASK", "doc", "task_document", "task-documens"],
)
def test_leaf09_entry_invalid_on_unknown_category(category):
    captured = _captured(category=category)
    entry, failure = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is None
    assert failure is not None
    _assert_entry_invalid(failure)


@pytest.mark.parametrize(
    "sha256",
    [
        "",
        "zz",
        "0" * 63,
        "0" * 65,
        "A" * 64,
        "g" * 64,
        42,
        None,
        ["0" * 64],
        {"hex": "0" * 64},
    ],
)
def test_leaf09_entry_invalid_on_malformed_or_missing_digest(sha256):
    captured = _captured(sha256=sha256)
    entry, failure = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is None
    assert failure is not None
    _assert_entry_invalid(failure)


@pytest.mark.parametrize("index", [0, -1, -100, 1.5, "1", None, True, False])
def test_leaf09_entry_invalid_on_non_positive_index(index):
    captured = _captured()
    entry, failure = build_regular_manifest_entry(captured, _MANIFEST_ID, index)
    assert entry is None
    assert failure is not None
    _assert_entry_invalid(failure)


@pytest.mark.parametrize(
    "manifest_id",
    [
        "",
        "sm-",
        "sm-0123456",
        "sm-012345678",
        "sm-0123456g",
        "SM-01234567",
        "sm-01234567\n",
        "01234567",
        "sm_01234567",
        "pm-01234567",
        12,
        None,
        ["sm-01234567"],
    ],
)
def test_leaf09_entry_invalid_on_malformed_manifest_id(manifest_id):
    captured = _captured()
    entry, failure = build_regular_manifest_entry(
        captured, manifest_id, 1
    )
    assert entry is None
    assert failure is not None
    _assert_entry_invalid(failure)


@pytest.mark.parametrize("size", [-1, -100, 3.5, "4", None, True])
def test_leaf09_entry_invalid_on_size_mismatch(size):
    captured = _captured(size=size)
    entry, failure = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is None
    assert failure is not None
    _assert_entry_invalid(failure)


@pytest.mark.parametrize(
    "captured",
    [
        "not a mapping",
        12,
        None,
        ["path"],
        {"path": "TASK.md"},
        {
            "path": "TASK.md",
            "category": "task-document",
            "reason": None,
            "size": 4,
            "sha256": "0" * 64,
            "stored_rel": "upgrade-source/g/d/TASK.md",
            "extra": "no",
        },
        {
            "path": "TASK.md",
            "category": "task-document",
            "reason": None,
            "size": 4,
            "sha256": "0" * 64,
        },
        {
            "path": 12,
            "category": "task-document",
            "reason": None,
            "size": 4,
            "sha256": "0" * 64,
            "stored_rel": "upgrade-source/g/d/TASK.md",
        },
        {
            "path": "TASK.md",
            "category": "task-document",
            "reason": 12,
            "size": 4,
            "sha256": "0" * 64,
            "stored_rel": "upgrade-source/g/d/TASK.md",
        },
        {
            "path": "TASK.md",
            "category": "task-document",
            "reason": None,
            "size": 4,
            "sha256": "0" * 64,
            "stored_rel": "task-documents/TASK.md",
        },
        {
            "path": "TASK.md",
            "category": "task-document",
            "reason": None,
            "size": 4,
            "sha256": "0" * 64,
            "stored_rel": "upgrade-source//TASK.md",
        },
        {
            "path": "TASK.md",
            "category": "task-document",
            "reason": None,
            "size": 4,
            "sha256": "0" * 64,
            "stored_rel": "upgrade-source/20261202-024013",
        },
        {
            "path": "TASK.md",
            "category": "task-document",
            "reason": None,
            "size": 4,
            "sha256": "0" * 64,
            "stored_rel": "upgrade-source/./x/TASK.md",
        },
        {
            "path": "TASK.md",
            "category": "task-document",
            "reason": None,
            "size": 4,
            "sha256": "0" * 64,
            "stored_rel": "upgrade-source/g/../TASK.md",
        },
    ],
)
def test_leaf09_entry_invalid_on_malformed_captured_record(captured):
    entry, failure = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is None
    assert failure is not None
    _assert_entry_invalid(failure)


def test_leaf09_entry_invalid_family_is_closed():
    assert legacy_upgrade.ENTRY_INVALID == "ENTRY_INVALID"
    assert _ENTRY_CODES == frozenset({"ENTRY_INVALID"})


def test_leaf09_reason_code_family_is_closed():
    assert legacy_upgrade.ENTRY_INVALID == "ENTRY_INVALID"
    codes = {
        "ROOT_*": {
            "ROOT_MISSING", "ROOT_UNREADABLE", "ROOT_IS_SYMLINK",
            "ROOT_NOT_DIRECTORY", "ROOT_SYMLINK_ANCESTOR",
            "ROOT_AUTHORIZATION_MISSING", "ROOT_OUTSIDE_AUTHORIZED",
        },
        "ENTRY_INVALID": {"ENTRY_INVALID"},
    }
    assert legacy_upgrade.ENTRY_INVALID in codes["ENTRY_INVALID"]
    # ENTRY_INVALID is owned by Leaf 09 alone: no other leaf family
    # contains it, and this leaf owns no other code.
    for code in (
        "CAPTURE_WRITE_FAILED",
        "CAPTURE_DIGEST_MISMATCH",
        "INVALID_SOURCE_SPEC",
        "SECRET_REDACTED",
        "GENERATION_CREATE_FAILED",
        "INPUT_UNREADABLE",
        "SOURCE_MISSING",
        "SOURCE_UNREADABLE",
        "SOURCE_NOT_REGULAR",
        "SOURCE_SYMLINK_ANCESTOR",
        "ROOT_MISSING",
        "PATH_ESCAPE",
    ):
        assert code != legacy_upgrade.ENTRY_INVALID


def test_leaf09_does_not_mutate_input_mapping():
    captured = _captured(reason="keep me")
    before = dict(captured)
    entry, binding = build_regular_manifest_entry(captured, _MANIFEST_ID, 1)
    assert entry is not None and binding is not None
    assert captured == before
    assert set(captured) == set(before)


def test_leaf09_performs_no_filesystem_access(monkeypatch):
    """Leaf 09 must never touch the filesystem on valid or invalid input."""
    forbidden = (
        "os.stat",
        "os.lstat",
        "os.readlink",
        "os.mkdir",
        "os.makedirs",
        "os.open",
        "os.scandir",
        "os.walk",
        "pathlib.Path.exists",
        "pathlib.Path.is_file",
        "pathlib.Path.is_dir",
        "pathlib.Path.is_symlink",
        "pathlib.Path.resolve",
        "pathlib.Path.stat",
        "pathlib.Path.lstat",
        "pathlib.Path.read_bytes",
        "pathlib.Path.open",
        "builtins.open",
    )
    calls: list[str] = []
    for target in forbidden:
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    valid = _captured()
    invalid_samples = (
        _captured(category="unknown"),
        _captured(sha256="bad"),
        _captured(size=-1),
        _captured(stored_rel="task-documents/TASK.md"),
        "not a mapping",
    )
    for captured in (valid, *invalid_samples):
        entry, failure = build_regular_manifest_entry(
            captured, _MANIFEST_ID, 1
        )
        assert entry is not None or failure is not None
    for bad in (0, -1, 1.5, "1"):
        entry, failure = build_regular_manifest_entry(valid, _MANIFEST_ID, bad)
        assert entry is None
        assert failure is not None
    for bad_id in ("", "sm-xyz", "SM-01234567", "sm-0123456789"):
        entry, failure = build_regular_manifest_entry(valid, bad_id, 1)
        assert entry is None
        assert failure is not None
    assert calls == []


def test_leaf09_no_write_calls_on_valid_and_invalid_input(monkeypatch):
    """No write-related call may ever fire — pure in-memory construction."""
    write_targets = (
        "os.open",
        "os.mkdir",
        "os.makedirs",
        "os.rename",
        "os.replace",
        "os.remove",
        "os.unlink",
        "os.rmdir",
        "os.write",
        "builtins.open",
        "pathlib.Path.write_bytes",
        "pathlib.Path.write_text",
        "pathlib.Path.open",
    )
    calls: list[str] = []
    for target in write_targets:
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    valid = _captured()
    entry, binding = build_regular_manifest_entry(valid, _MANIFEST_ID, 1)
    assert entry is not None and binding is not None
    invalid = _captured(category="unknown")
    entry, failure = build_regular_manifest_entry(invalid, _MANIFEST_ID, 1)
    assert entry is None and failure is not None
    assert calls == []


def test_leaf09_accepts_capture_record_from_leaf08_shape(tmp_path):
    """A real Leaf 08 record (from capture_regular_source_file) round-trips."""
    gen = _generation(tmp_path)
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    record, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), gen
    )
    assert failure is None
    assert record is not None
    entry, binding = build_regular_manifest_entry(
        record, "sm-00000001", 1
    )
    assert entry is not None and binding is not None
    assert entry["entry_id"] == "sm-00000001-f001"
    assert entry["path_map_binding"] == binding["binding_id"] == "pm-001"
    assert entry["sha256"] == binding["sha256"] == record["sha256"]
    assert entry["size"] == record["size"]
    assert entry["stored_relative_path"] == record["stored_rel"]


def test_leaf09_reason_code_family_members():
    """ENTRY_INVALID is single-member; no sibling codes defined here."""
    assert legacy_upgrade.ENTRY_INVALID == "ENTRY_INVALID"
    assert not hasattr(legacy_upgrade, "ENTRY_MISSING")
    assert not hasattr(legacy_upgrade, "ENTRY_MALFORMED")


def test_leaf09_module_key_set_constants_match_contracts():
    assert legacy_upgrade._MANIFEST_FILE_ENTRY_KEYS == _ENTRY_KEYS
    assert legacy_upgrade._PATH_MAP_BINDING_KEYS == _BINDING_KEYS
    assert legacy_upgrade._CAPTURED_FILE_KEYS == frozenset(
        ("path", "category", "reason", "size", "sha256", "stored_rel")
    )
    assert set(legacy_upgrade._DEFAULT_MIGRATION_REASONS) == set(
        legacy_upgrade._SOURCE_CATEGORIES
    )


def test_leaf09_index_ids_dense_1_based():
    captured = _captured()
    entry_ids = []
    binding_ids = []
    for index in (1, 2, 3):
        entry, binding = build_regular_manifest_entry(
            captured, _MANIFEST_ID, index
        )
        assert entry is not None and binding is not None
        entry_ids.append(entry["entry_id"])
        binding_ids.append(binding["binding_id"])
    assert entry_ids == [
        f"{_MANIFEST_ID}-f001",
        f"{_MANIFEST_ID}-f002",
        f"{_MANIFEST_ID}-f003",
    ]
    assert binding_ids == ["pm-001", "pm-002", "pm-003"]


# Leaf 10 — serialize_manifest_and_path_map

_SERIALIZE_CODES = frozenset(
    {"SERIALIZE_WRITE_FAILED", "SERIALIZE_READBACK_MISMATCH"}
)

serialize_manifest_and_path_map = legacy_upgrade.serialize_manifest_and_path_map

# A representative already-assembled manifest: schema header, a capture
# block whose readback sub-block carries the assembly-owned
# ``source_envelope_digest`` (this leaf must not compute or rewrite it),
# and one assembled files[] entry in the Leaf 09 shape.
_MANIFEST = {
    "manifest_id": "sm-3f2a9c1e",
    "schema": "task-framework/legacy-upgrade-source-manifest",
    "schema_version": 2,
    "capture": {
        "actor": "recorded elsewhere",
        "readback": {"source_envelope_digest": "0" * 63 + "1"},
    },
    "files": [
        {
            "entry_id": "sm-3f2a9c1e-f001",
            "category": "task-document",
            "original_relative_path": "TASK.md",
            "stored_relative_path": (
                "upgrade-source/20261202-080909/task-documents/TASK.md"
            ),
            "file_type": "regular",
            "size": 4,
            "sha256": "0" * 63 + "1",
            "byte_preserving": True,
            "migration_disposition": "CAPTURED",
            "migration_reason": "legacy task-level material captured "
            "byte-preserving before in-place rebuild",
            "path_map_binding": "pm-001",
        }
    ],
}

# A representative already-assembled path map: schema header plus one
# bindings[] entry in the Leaf 09 shape.
_PATH_MAP = {
    "path_map_id": "pm-3f2a9c1e",
    "schema": "task-framework/legacy-upgrade-path-map",
    "schema_version": 2,
    "bindings": [
        {
            "binding_id": "pm-001",
            "original_relative_path": "TASK.md",
            "stored_relative_path": (
                "upgrade-source/20261202-080909/task-documents/TASK.md"
            ),
            "object_kind": "regular",
            "sha256": "0" * 63 + "1",
        }
    ],
}


def _assert_serialize_failure(failure, code) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == code
    assert code in _SERIALIZE_CODES
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def _readback_digest(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _authority_listing(root: Path, generation_rel: str) -> set[str]:
    """Generation-relative listing of everything under the generation."""
    generation = root / generation_rel
    if not generation.is_dir():
        return set()
    return {str(p.relative_to(generation)) for p in sorted(generation.rglob("*"))}


def test_leaf10_canonical_byte_form_is_sorted_compact_utf8(tmp_path):
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert failure is None
    assert result is not None
    manifest = tmp_path / _GENERATION_REL / "source-manifest.json"
    path_map = tmp_path / _GENERATION_REL / "path-map.json"
    manifest_bytes = manifest.read_bytes()
    path_map_bytes = path_map.read_bytes()
    # The exact canonical form the design fixes: sorted keys, compact
    # separators, literal UTF-8, no ASCII escaping, no trailing newline.
    assert manifest_bytes == json.dumps(
        _MANIFEST, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    assert path_map_bytes == json.dumps(
        _PATH_MAP, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    # Compact separators: no separator whitespace between tokens.
    assert b", " not in path_map_bytes and b": " not in path_map_bytes
    assert manifest_bytes.count(b"{") >= 3  # nested objects stay objects
    assert not manifest_bytes.endswith(b"\n")


def test_leaf10_equal_mappings_serialize_identical_bytes(tmp_path):
    other_root = tmp_path / "other"
    other_root.mkdir()
    first, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert failure is None
    second, failure = serialize_manifest_and_path_map(
        json.loads(json.dumps(_MANIFEST)),  # key-order-shuffled copy
        json.loads(json.dumps(_PATH_MAP)),
        other_root,
        _GENERATION_REL,
    )
    assert failure is None
    assert first is not None and second is not None
    assert (
        tmp_path / _GENERATION_REL / "source-manifest.json"
    ).read_bytes() == (
        other_root / _GENERATION_REL / "source-manifest.json"
    ).read_bytes()
    assert (
        tmp_path / _GENERATION_REL / "path-map.json"
    ).read_bytes() == (
        other_root / _GENERATION_REL / "path-map.json"
    ).read_bytes()
    # Key insertion order is irrelevant: canonical bytes are stable.
    reordered = {key: _MANIFEST[key] for key in reversed(list(_MANIFEST))}
    reordered["files"] = [
        {k: entry[k] for k in reversed(list(entry))}
        for entry in _MANIFEST["files"]
    ]
    third, failure = serialize_manifest_and_path_map(
        reordered, _PATH_MAP, tmp_path, "upgrade-source/other-generation"
    )
    assert failure is None
    assert (
        tmp_path / "upgrade-source" / "other-generation" / "source-manifest.json"
    ).read_bytes() == (
        tmp_path / _GENERATION_REL / "source-manifest.json"
    ).read_bytes()


def test_leaf10_success_writes_exactly_two_files_under_generation(tmp_path):
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert failure is None
    assert result is not None
    listing = _authority_listing(tmp_path, _GENERATION_REL)
    assert listing == {"source-manifest.json", "path-map.json"}


def test_leaf10_success_record_paths_and_digests(tmp_path):
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert failure is None
    assert result is not None
    manifest = tmp_path / _GENERATION_REL / "source-manifest.json"
    path_map = tmp_path / _GENERATION_REL / "path-map.json"
    assert set(result) == {"manifest", "path_map"}
    assert set(result["manifest"]) == {"path", "relative_path", "digest"}
    assert set(result["path_map"]) == {"path", "relative_path", "digest"}
    assert result["manifest"]["path"] == str(manifest)
    assert result["path_map"]["path"] == str(path_map)
    assert result["manifest"]["relative_path"] == (
        f"{_GENERATION_REL}/source-manifest.json"
    )
    assert result["path_map"]["relative_path"] == (
        f"{_GENERATION_REL}/path-map.json"
    )
    assert result["manifest"]["digest"] == _readback_digest(manifest)
    assert result["path_map"]["digest"] == _readback_digest(path_map)
    assert re.fullmatch(r"[0-9a-f]{64}", result["manifest"]["digest"])
    assert re.fullmatch(r"[0-9a-f]{64}", result["path_map"]["digest"])
    # The digests are real SHA-256 of the canonical bytes, not of a
    # stable placeholder.
    import hashlib

    assert result["manifest"]["digest"] == hashlib.sha256(
        json.dumps(
            _MANIFEST, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()


def test_leaf10_json_readback_equals_input_mappings(tmp_path):
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert failure is None
    manifest_bytes = (tmp_path / _GENERATION_REL / "source-manifest.json").read_bytes()
    path_map_bytes = (tmp_path / _GENERATION_REL / "path-map.json").read_bytes()
    assert json.loads(manifest_bytes) == _MANIFEST
    assert json.loads(path_map_bytes) == _PATH_MAP


@pytest.mark.parametrize(
    "deep",
    [1, 2, 3],
)
def test_leaf10_unicode_and_nested_round_trip_without_ascii_escapes(tmp_path, deep):
    note = "ünïcode-🔒-value-日本語"
    nested = {"leaf": note}
    for _ in range(deep):
        nested = {"deeper": nested, "list": [note, 1, None, True]}
    manifest = {"z": nested, "a": note, "m": 0}
    result, failure = serialize_manifest_and_path_map(
        manifest, {"b": nested}, tmp_path, _GENERATION_REL
    )
    assert failure is None
    assert result is not None
    raw = (tmp_path / _GENERATION_REL / "source-manifest.json").read_bytes()
    assert note.encode("utf-8") in raw  # literal UTF-8, no \uXXXX
    assert b"\\u" not in raw
    assert json.loads(raw) == manifest
    assert json.loads(
        (tmp_path / _GENERATION_REL / "path-map.json").read_bytes()
    ) == {"b": nested}


def test_leaf10_existing_generation_directory_reused(tmp_path):
    generation = tmp_path / _GENERATION_REL
    generation.mkdir(parents=True)
    preexisting = generation / "unrelated.txt"
    preexisting.write_text("untouched", encoding="utf-8")
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert failure is None
    assert result is not None
    assert preexisting.read_text(encoding="utf-8") == "untouched"
    assert _authority_listing(tmp_path, _GENERATION_REL) == {
        "source-manifest.json",
        "path-map.json",
        "unrelated.txt",
    }
    # No category subdirectories or other envelopes are created.
    assert not (tmp_path / _GENERATION_REL / "task-documents").exists()


def test_leaf10_write_failure_returns_write_failed_with_ordered_write_set(
    tmp_path, monkeypatch
):
    generation = tmp_path / _GENERATION_REL
    generation.mkdir(parents=True)
    real_open = os.open

    def failing_open(path, flags, *args, **kwargs):
        if os.fspath(path) == os.fspath(
            generation / "source-manifest.json"
        ) and (flags & os.O_WRONLY):
            raise OSError(28, "simulated no space left on device")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", failing_open)
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    monkeypatch.undo()
    assert result is None
    assert failure is not None
    _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")
    assert failure["context"]["write_set"] == [
        f"{_GENERATION_REL}/source-manifest.json"
    ]
    # Neither authority file exists; nothing partial was left behind.
    assert not (generation / "source-manifest.json").exists()
    assert not (generation / "path-map.json").exists()

    # A failure on the second file carries the full ordered set.
    (tmp_path / "second-generation").mkdir()

    def failing_open_second(path, flags, *args, **kwargs):
        if os.fspath(path) == os.fspath(
            tmp_path / "second-generation" / "path-map.json"
        ) and (flags & os.O_WRONLY):
            raise OSError(28, "simulated no space left on device")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", failing_open_second)
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, "second-generation"
    )
    monkeypatch.undo()
    assert result is None
    _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")
    assert failure["context"]["write_set"] == [
        "second-generation/source-manifest.json",
        "second-generation/path-map.json",
    ]
    # The manifest file was written; the path map was not.
    assert (tmp_path / "second-generation" / "source-manifest.json").is_file()
    assert not (tmp_path / "second-generation" / "path-map.json").exists()


def test_leaf10_mkdir_oserror_returns_write_failed(tmp_path, monkeypatch):
    real_mkdir = Path.mkdir

    def failing_mkdir(self, parents=False, exist_ok=False):
        if self == tmp_path / _GENERATION_REL:
            raise OSError(13, "simulated permission denied")
        return real_mkdir(self, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    monkeypatch.undo()
    assert result is None
    _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")
    assert failure["context"]["write_set"] == [
        f"{_GENERATION_REL}/source-manifest.json"
    ]
    assert not (tmp_path / _GENERATION_REL).exists()


def test_leaf10_existing_authority_file_not_overwritten(tmp_path):
    generation = tmp_path / _GENERATION_REL
    generation.mkdir(parents=True)
    existing = generation / "source-manifest.json"
    existing.write_text("prior authority evidence", encoding="utf-8")
    before = existing.read_bytes()
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert result is None
    assert failure is not None
    _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")
    assert failure["context"]["write_set"] == [
        f"{_GENERATION_REL}/source-manifest.json"
    ]
    assert existing.read_bytes() == before
    # The path-map file was never attempted (manifest comes first).
    assert not (generation / "path-map.json").exists()

    # Existing path-map only: the manifest is written, then the
    # no-overwrite boundary refuses the second file.
    generation2 = tmp_path / "upgrade-source" / "second"
    generation2.mkdir(parents=True)
    existing_map = generation2 / "path-map.json"
    existing_map.write_text("prior map evidence", encoding="utf-8")
    before_map = existing_map.read_bytes()
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, "upgrade-source/second"
    )
    assert result is None
    _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")
    assert failure["context"]["write_set"] == [
        "upgrade-source/second/source-manifest.json",
        "upgrade-source/second/path-map.json",
    ]
    assert existing_map.read_bytes() == before_map
    assert (generation2 / "source-manifest.json").is_file()


def test_leaf10_tampered_write_returns_readback_mismatch(tmp_path, monkeypatch):
    generation = tmp_path / _GENERATION_REL
    real_open = os.open
    real_write = os.write
    real_close = os.close
    state: dict[str, Any] = {}

    def tampering_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fspath(path) == os.fspath(
            generation / "source-manifest.json"
        ) and (flags & os.O_WRONLY):
            state["manifest_fd"] = fd
        return fd

    def tampering_write(fd, data, *args, **kwargs):
        data = bytes(data)
        if state.get("manifest_fd") == fd:
            return real_write(fd, b"X" * len(data))
        return real_write(fd, data, *args, **kwargs)

    def tracking_close(fd):
        # Descriptor numbers are reused after close; stop tampering once
        # the manifest descriptor is closed so the path-map write (which
        # may receive the same fd number) stays honest.
        if state.get("manifest_fd") == fd:
            state["manifest_fd"] = None
        return real_close(fd)

    monkeypatch.setattr(os, "open", tampering_open)
    monkeypatch.setattr(os, "write", tampering_write)
    monkeypatch.setattr(os, "close", tracking_close)
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    monkeypatch.undo()
    assert result is None
    assert failure is not None
    _assert_serialize_failure(failure, "SERIALIZE_READBACK_MISMATCH")
    context = failure["context"]
    assert context["relative_path"] == (
        f"{_GENERATION_REL}/source-manifest.json"
    )
    assert context["returned_sha256"] != context["stored_sha256"]
    assert _readback_digest(generation / "source-manifest.json") == context[
        "stored_sha256"
    ]
    # The tampered file is preserved as evidence, not deleted or fixed.
    tampered = (generation / "source-manifest.json").read_bytes()
    assert tampered == b"X" * len(
        json.dumps(
            _MANIFEST, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    )
    # The honest second file was still written and is complete.
    assert json.loads((generation / "path-map.json").read_bytes()) == _PATH_MAP


def test_leaf10_readback_json_corruption_returns_mismatch(
    tmp_path, monkeypatch
):
    # Corrupt the bytes streaming back from the readback of path-map.json
    # only (its readback descriptor is recorded by the patched open), so
    # the manifest readback stays honest and the refusal is attributed
    # to the path map.
    generation = tmp_path / _GENERATION_REL
    generation.mkdir(parents=True)
    original = json.dumps(
        _PATH_MAP, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")

    real_open = os.open
    real_read = os.read
    state: dict[str, Any] = {"readback_fd": None}

    def tracking_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if (
            os.fspath(path) == os.fspath(generation / "path-map.json")
            and not (flags & os.O_WRONLY)
            and state["readback_fd"] is None
        ):
            state["readback_fd"] = fd
        return fd

    def corrupting_read(fd, size, *args, **kwargs):
        data = real_read(fd, size, *args, **kwargs)
        if state["readback_fd"] == fd and data:
            return b"{corrupted json"
        return data

    monkeypatch.setattr(os, "open", tracking_open)
    monkeypatch.setattr(os, "read", corrupting_read)
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    monkeypatch.undo()
    assert result is None
    assert failure is not None
    _assert_serialize_failure(failure, "SERIALIZE_READBACK_MISMATCH")
    assert failure["context"]["relative_path"] == (
        f"{_GENERATION_REL}/path-map.json"
    )
    # The on-disk file is intact canonical JSON (the corruption was only
    # in the readback stream) and is preserved as evidence.
    assert (generation / "path-map.json").read_bytes() == original
    # The manifest read back clean before the path-map corruption hit.
    assert json.loads((generation / "source-manifest.json").read_bytes()) == _MANIFEST


def test_leaf10_readback_json_semantic_mismatch_returns_mismatch(
    tmp_path, monkeypatch
):
    # Digest-level check passes but the parsed JSON no longer equals the
    # input mapping: a narrow json.loads patch swaps only the path-map
    # payload, exercising the round-trip branch of the readback.
    generation = tmp_path / _GENERATION_REL
    path_map_bytes = json.dumps(
        _PATH_MAP, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    real_loads = json.loads

    def swapping_loads(data, *args, **kwargs):
        if isinstance(data, (bytes, bytearray)) and bytes(data) == path_map_bytes:
            return {"bindings": []}
        return real_loads(data, *args, **kwargs)

    monkeypatch.setattr(json, "loads", swapping_loads)
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    monkeypatch.undo()
    assert result is None
    _assert_serialize_failure(failure, "SERIALIZE_READBACK_MISMATCH")
    assert failure["context"]["relative_path"] == (
        f"{_GENERATION_REL}/path-map.json"
    )
    # On-disk evidence is preserved byte-for-byte.
    assert (generation / "path-map.json").read_bytes() == path_map_bytes
    assert json.loads(
        (generation / "source-manifest.json").read_bytes()
    ) == _MANIFEST


def test_leaf10_non_regular_authority_target_returns_mismatch(tmp_path):
    # A stored authority target that became a directory: the write
    # itself fails (O_EXCL on a directory name), which is the closed
    # no-overwrite refusal, not a readback case; the readback-level
    # non-regular check is exercised via a fifo on the manifest path.
    generation = tmp_path / _GENERATION_REL
    generation.mkdir(parents=True)
    manifest_target = generation / "source-manifest.json"
    if hasattr(os, "mkfifo"):
        os.mkfifo(manifest_target)
        result, failure = serialize_manifest_and_path_map(
            _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
        )
        assert result is None
        _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")
        assert failure["context"]["write_set"] == [
            f"{_GENERATION_REL}/source-manifest.json"
        ]
        # The fifo (the pre-existing non-regular evidence) is untouched.
        assert stat.S_ISFIFO(os.lstat(manifest_target).st_mode)
    else:
        # No fifo support: a directory at the manifest target is the
        # equivalent non-regular refusal.
        (tmp_path / _GENERATION_REL / "source-manifest.json").mkdir()
        result, failure = serialize_manifest_and_path_map(
            _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
        )
        assert result is None
        _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")


@pytest.mark.parametrize(
    "generation_rel",
    [
        "..",
        "../escape",
        "a/../b",
        "/absolute/path",
        "//leading",
        "",
        "   ",
        "a/./b",
        "a//b",
        "a/",
        "./a",
        "a\\b",
        "a\x00b",
    ],
)
def test_leaf10_traversal_and_absolute_generation_fail_closed(
    tmp_path, generation_rel
):
    before = _authority_listing(tmp_path, ".")
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, generation_rel
    )
    assert result is None
    assert failure is not None
    _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")
    # ``write_set`` is mandated for OSError refusals; validation refusals
    # carry no attempted path, so any write_set present must be empty.
    context = failure["context"]
    if context is not None and "write_set" in context:
        assert context["write_set"] == []
    # Nothing was created anywhere under the root.
    assert _authority_listing(tmp_path, ".") == before


@pytest.mark.parametrize(
    ("manifest", "path_map"),
    [
        ("not a mapping", {}),
        ({}, "not a mapping"),
        (None, {}),
        ([{"a": 1}], {}),
        (12, {}),
        ({}, None),
    ],
)
def test_leaf10_non_mapping_inputs_fail_closed(tmp_path, manifest, path_map):
    result, failure = serialize_manifest_and_path_map(
        manifest, path_map, tmp_path, _GENERATION_REL
    )
    assert result is None
    assert failure is not None
    _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")
    assert _authority_listing(tmp_path, ".") == set()


def test_leaf10_unusable_abs_root_fails_closed(tmp_path):
    for bad_root in (12, None, object(), b"bytes"):
        result, failure = serialize_manifest_and_path_map(
            _MANIFEST, _PATH_MAP, bad_root, _GENERATION_REL
        )
        assert result is None
        assert failure is not None
        _assert_serialize_failure(failure, "SERIALIZE_WRITE_FAILED")


def test_leaf10_inputs_not_mutated(tmp_path):
    manifest = json.loads(json.dumps(_MANIFEST))
    path_map = json.loads(json.dumps(_PATH_MAP))
    result, failure = serialize_manifest_and_path_map(
        manifest, path_map, tmp_path, _GENERATION_REL
    )
    assert failure is None
    assert manifest == _MANIFEST
    assert path_map == _PATH_MAP


def test_leaf10_source_envelope_digest_not_computed_or_rewritten(tmp_path):
    manifest = json.loads(json.dumps(_MANIFEST))
    manifest["capture"]["readback"]["source_envelope_digest"] = "f" * 64
    result, failure = serialize_manifest_and_path_map(
        manifest, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert failure is None
    stored = json.loads(
        (tmp_path / _GENERATION_REL / "source-manifest.json").read_bytes()
    )
    # The assembly-owned field is serialized exactly as given, never
    # recomputed, and manifest_readback_ok is never added.
    assert (
        stored["capture"]["readback"]["source_envelope_digest"] == "f" * 64
    )
    assert "manifest_readback_ok" not in stored["capture"]["readback"]
    # A manifest without any readback block gains no invented fields.
    bare = {"schema": "task-framework/legacy-upgrade-source-manifest"}
    result, failure = serialize_manifest_and_path_map(
        bare, {"bindings": []}, tmp_path, "upgrade-source/bare"
    )
    assert failure is None
    assert json.loads(
        (tmp_path / "upgrade-source" / "bare" / "source-manifest.json").read_bytes()
    ) == bare


def test_leaf10_no_yaml_journal_receipt_projection_or_derived_view(tmp_path):
    result, failure = serialize_manifest_and_path_map(
        _MANIFEST, _PATH_MAP, tmp_path, _GENERATION_REL
    )
    assert failure is None
    # Everything under the whole root, not only the generation: this
    # leaf writes exactly the two files plus the generation directory.
    everything = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")}
    assert everything == {
        "upgrade-source",
        _GENERATION_REL,
        f"{_GENERATION_REL}/source-manifest.json",
        f"{_GENERATION_REL}/path-map.json",
    }
    for forbidden in (
        "source-manifest.yaml",
        "source-manifest.yml",
        "path-map.yaml",
        "path-map.yml",
        "journal.json",
        "recovery.json",
        "events.jsonl",
        "receipt.json",
        "projection.json",
        "README.md",
        "task-summary.json",
        "transaction-journal",
        "recovery-marker",
    ):
        assert not any(
            p.name == forbidden for p in tmp_path.rglob("*")
        )
    # No YAML-style bytes ever appear: canonical JSON has no "key:" at
    # line starts and no "---" document separator.
    raw = (tmp_path / _GENERATION_REL / "source-manifest.json").read_bytes()
    assert b"---" not in raw


def test_leaf10_reason_code_family_is_closed():
    assert legacy_upgrade.SERIALIZE_WRITE_FAILED == "SERIALIZE_WRITE_FAILED"
    assert (
        legacy_upgrade.SERIALIZE_READBACK_MISMATCH == "SERIALIZE_READBACK_MISMATCH"
    )
    assert legacy_upgrade._SERIALIZE_FAILURE_CODES == _SERIALIZE_CODES
    # This leaf owns no other code, and no other leaf's family contains
    # a SERIALIZE_* member.
    for code in (
        "CAPTURE_WRITE_FAILED",
        "CAPTURE_DIGEST_MISMATCH",
        "INVALID_SOURCE_SPEC",
        "SECRET_REDACTED",
        "GENERATION_CREATE_FAILED",
        "INPUT_UNREADABLE",
        "SOURCE_MISSING",
        "SOURCE_UNREADABLE",
        "SOURCE_NOT_REGULAR",
        "SOURCE_SYMLINK_ANCESTOR",
        "ROOT_MISSING",
        "PATH_ESCAPE",
        "ENTRY_INVALID",
    ):
        assert code not in _SERIALIZE_CODES


def test_leaf10_module_constant_file_names_match_design():
    assert legacy_upgrade._MANIFEST_FILE_NAME == "source-manifest.json"
    assert legacy_upgrade._PATH_MAP_FILE_NAME == "path-map.json"


def test_leaf10_only_one_public_function_added():
    """Leaf 10 adds exactly serialize_manifest_and_path_map as its public unit."""
    public = {
        name
        for name in dir(legacy_upgrade)
        if not name.startswith("_")
        and callable(getattr(legacy_upgrade, name))
        and getattr(legacy_upgrade, name).__module__
        == legacy_upgrade.__name__
    }
    expected = {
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
        "readback_source_snapshot",
        "capture_source_snapshot",
    }
    assert public == expected


def test_leaf10_works_with_leaf05_generation_and_leaf09_entries(tmp_path):
    """Integration within the leaf chain: real generation, real entries."""
    allocation, failure = allocate_generation_directory(
        tmp_path, _MOMENT
    )
    assert failure is None
    assert allocation is not None
    generation_rel = allocation["generation_rel"]
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    captured, failure = capture_regular_source_file(
        tmp_path, _capture_spec("TASK.md"), generation_rel
    )
    assert failure is None
    entry, binding = build_regular_manifest_entry(captured, "sm-00000001", 1)
    assert entry is not None and binding is not None
    manifest = {
        "manifest_id": "sm-00000001",
        "schema": "task-framework/legacy-upgrade-source-manifest",
        "schema_version": 2,
        "capture": {"readback": {}},
        "files": [entry],
    }
    path_map = {
        "path_map_id": "pm-00000001",
        "schema": "task-framework/legacy-upgrade-path-map",
        "schema_version": 2,
        "bindings": [binding],
    }
    result, failure = serialize_manifest_and_path_map(
        manifest, path_map, tmp_path, generation_rel
    )
    assert failure is None
    assert result is not None
    assert json.loads(
        (tmp_path / generation_rel / "source-manifest.json").read_bytes()
    ) == manifest
    # The captured file from Leaf 08 is untouched next to the new files.
    assert (
        tmp_path / generation_rel / "task-documents" / "TASK.md"
    ).read_text(encoding="utf-8") == "body"
    listing = _authority_listing(tmp_path, generation_rel)
    assert listing == {
        "source-manifest.json",
        "path-map.json",
        "task-documents",
        "task-documents/TASK.md",
    }


# Leaf 11 — relocate_source_symlink

_SYMLINK_CODES = frozenset({"SYMLINK_REFUSED"})

relocate_source_symlink = legacy_upgrade.relocate_source_symlink

_GENERATION_REL_11 = "upgrade-source/20261202-110917"


def _gen11(tmp_path: Path) -> str:
    """Create (or reuse) the Leaf 11 generation envelope in tmp_path."""
    (tmp_path / Path(_GENERATION_REL_11)).mkdir(parents=True, exist_ok=True)
    return _GENERATION_REL_11


def _link_spec(path: str, category: str = "task-document") -> dict:
    """One minimal validated SourceSpec whose source is a symlink."""
    return {
        "path": path,
        "category": category,
        "reason": None,
        "secret_like": None,
    }


def _assert_symlink_failure(failure, code: str = "SYMLINK_REFUSED") -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == code
    assert code in _SYMLINK_CODES
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def _make_source_link(
    tmp_path: Path, rel: str, text: str, create_target: bool = True
) -> Path:
    """Create one source symlink at ``rel`` with the literal link text.

    The target is optionally created for lstat-readback convenience
    only; the leaf never inspects it either way.  Parent directories of
    the link (not of the target) are created as needed.
    """
    source = tmp_path / rel
    source.parent.mkdir(parents=True, exist_ok=True)
    if create_target:
        target = (source.parent / text).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text("target", encoding="utf-8")
    os.symlink(text, source)
    return source


def _watch_target_inspection(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, list[str]]:
    """Record target-inspecting calls on the symlink's target path.

    ``os.stat``/``os.lstat``/``os.open``/``os.readlink``/``os.getcwd`` are
    guarded, not stubbed: lstat/readlink on the SOURCE LINK OBJECT (the
    only permitted link-object probes) delegate to the real functions,
    while every call naming anything else is recorded.  ``os.stat``,
    ``Path.resolve``, and ``os.path.realpath`` are recorded unconditionally
    — this leaf must never call them at all.
    """
    calls: dict[str, list[str]] = {
        "stat": [],
        "lstat": [],
        "open": [],
        "readlink": [],
        "resolve": [],
        "realpath": [],
        "getcwd": [],
    }
    real_stat = os.stat
    real_lstat = os.lstat
    real_open = os.open
    real_readlink = os.readlink
    real_getcwd = os.getcwd

    def guarded_stat(path, *args, **kwargs):
        calls["stat"].append(os.fspath(path))
        return real_stat(path, *args, **kwargs)

    def guarded_lstat(path, *args, **kwargs):
        calls["lstat"].append(os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    def guarded_open(path, *args, **kwargs):
        calls["open"].append(os.fspath(path))
        return real_open(path, *args, **kwargs)

    def guarded_readlink(path, *args, **kwargs):
        calls["readlink"].append(os.fspath(path))
        return real_readlink(path, *args, **kwargs)

    def guarded_resolve(self, strict=False):
        calls["resolve"].append(os.fspath(self))
        return real_getcwd()  # never used: recorded only

    def guarded_realpath(path, *args, **kwargs):
        calls["realpath"].append(os.fspath(path))
        return real_getcwd()

    monkeypatch.setattr(os, "stat", guarded_stat)
    monkeypatch.setattr(os, "lstat", guarded_lstat)
    monkeypatch.setattr(os, "open", guarded_open)
    monkeypatch.setattr(os, "readlink", guarded_readlink)
    monkeypatch.setattr(os, "getcwd", lambda: calls["getcwd"].append("x") or "")
    monkeypatch.setattr("pathlib.Path.resolve", guarded_resolve)
    monkeypatch.setattr(os.path, "realpath", guarded_realpath)
    return calls


def test_leaf11_relative_link_relocates_relative_same_target(tmp_path):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "docs/TASK.md", "../real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/TASK.md"), gen
    )
    assert failure is None
    assert record is not None
    # Exactly the six closed keys, all strings.
    assert set(record) == {
        "path",
        "category",
        "original_link_text",
        "relocated_link_text",
        "link_kind",
        "stored_rel",
    }
    assert record["path"] == "docs/TASK.md"
    assert record["category"] == "task-document"
    assert record["original_link_text"] == "../real.md"
    assert record["link_kind"] == "relative"
    assert (
        record["stored_rel"] == f"{gen}/task-documents/TASK.md"
    )
    stored = tmp_path / record["stored_rel"]
    # The stored object is a real symlink on disk with the recomputed
    # relative text — not a copy, not a regular file.
    assert stat.S_ISLNK(os.lstat(stored).st_mode)
    # Lexical identity: from the stored directory, the recomputed text
    # names the same target path the original text named from its
    # original parent (both under the authorized root).
    stored_dir = posixpath.dirname(record["stored_rel"])
    original_dir = posixpath.dirname(record["path"])
    original_named = posixpath.normpath(
        posixpath.join(original_dir, record["original_link_text"])
    )
    relocated_named = posixpath.normpath(
        posixpath.join(stored_dir, record["relocated_link_text"])
    )
    assert relocated_named == original_named
    # The recomputed text is genuinely relative (never absolute).
    assert not os.path.isabs(record["relocated_link_text"])
    # The stored link, from its own directory, really names real.md.
    assert (stored.parent / record["relocated_link_text"]).resolve() == (
        tmp_path / "real.md"
    )


def test_leaf11_absolute_link_text_preserved_verbatim(tmp_path):
    gen = _gen11(tmp_path)
    # An absolute link to a path that does not exist at all: the text
    # is still preserved verbatim and the target is never inspected.
    literal = "/definitely/not/a/real/target.md"
    _make_source_link(tmp_path, "docs/abs.md", literal, create_target=False)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/abs.md"), gen
    )
    assert failure is None
    assert record is not None
    assert record["link_kind"] == "absolute"
    assert record["original_link_text"] == literal
    assert record["relocated_link_text"] == literal
    stored = tmp_path / record["stored_rel"]
    assert stat.S_ISLNK(os.lstat(stored).st_mode)
    assert os.readlink(stored) == literal
    assert (stored.parent / literal).is_absolute()


def test_leaf11_dangling_relative_link_preserved_target_unchecked(tmp_path):
    gen = _gen11(tmp_path)
    # The named target does not exist and is never probed: the link is
    # still relocated (dangling links are preserved).
    _make_source_link(tmp_path, "docs/dangling.md", "../no-such-target.md", create_target=False)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/dangling.md"), gen
    )
    assert failure is None
    assert record is not None
    assert record["link_kind"] == "relative"
    assert record["relocated_link_text"] == "../../../no-such-target.md"
    stored = tmp_path / record["stored_rel"]
    assert stat.S_ISLNK(os.lstat(stored).st_mode)
    assert not (tmp_path / "no-such-target.md").exists()


def test_leaf11_dangling_absolute_link_preserved_target_unchecked(tmp_path):
    gen = _gen11(tmp_path)
    literal = "/nonexistent/absolute/target.md"
    _make_source_link(tmp_path, "docs/absent.md", literal, create_target=False)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/absent.md"), gen
    )
    assert failure is None
    assert record is not None
    assert record["link_kind"] == "absolute"
    assert record["relocated_link_text"] == literal
    assert not Path(literal).exists()


def test_leaf11_original_link_unchanged(tmp_path):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "docs/TASK.md", "../real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    source = tmp_path / "docs" / "TASK.md"
    before_lstat = os.lstat(source)
    before_text = os.readlink(source)
    before_mode = stat.S_IMODE(before_lstat.st_mode)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/TASK.md"), gen
    )
    assert failure is None
    after_lstat = os.lstat(source)
    assert stat.S_ISLNK(after_lstat.st_mode)
    assert os.readlink(source) == before_text == "../real.md"
    assert stat.S_IMODE(after_lstat.st_mode) == before_mode
    assert after_lstat.st_size == before_lstat.st_size
    assert (tmp_path / "real.md").read_text(encoding="utf-8") == "real"


def test_leaf11_stored_object_is_real_symlink_with_matching_text(tmp_path):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "TASK.md", "real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("TASK.md"), gen
    )
    assert failure is None
    stored = tmp_path / record["stored_rel"]
    stored_lstat = os.lstat(stored)
    assert stat.S_ISLNK(stored_lstat.st_mode)
    assert not stat.S_ISREG(stored_lstat.st_mode)
    assert os.readlink(stored) == record["relocated_link_text"]
    # The stored link resolves (lexically, from its directory) to the
    # same target the source link names from the root.
    assert (stored.parent / os.readlink(stored)).resolve() == (
        tmp_path / "real.md"
    )
    # Only one link object exists under the envelope: no extra copies.
    gen_dir = tmp_path / gen
    links = [p for p in gen_dir.rglob("*") if p.is_symlink()]
    assert [p.relative_to(gen_dir).as_posix() for p in links] == [
        "task-documents/TASK.md"
    ]


def test_leaf11_top_level_relative_link_and_dot_target(tmp_path):
    gen = _gen11(tmp_path)
    # A link whose text is "." (the directory itself) from a top-level
    # link: source dir ".", target ".", stored dir
    # <gen>/task-documents — the relocated text climbs back to the root.
    os.symlink(".", tmp_path / "self.md")
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("self.md"), gen
    )
    assert failure is None
    assert record is not None
    assert record["link_kind"] == "relative"
    assert record["relocated_link_text"] == "../../.."
    stored = tmp_path / record["stored_rel"]
    # From the stored directory, "../../.." is exactly the task root.
    assert (stored.parent / record["relocated_link_text"]).resolve() == tmp_path


def test_leaf11_unsafe_escaping_relative_link_refused_no_partial(tmp_path):
    gen = _gen11(tmp_path)
    # The original text already escapes the root from the source
    # directory; no safe relocated text exists, so the leaf refuses
    # before writing anything.
    _make_source_link(tmp_path, "docs/escape.md", "../../outside.md", create_target=False)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/escape.md"), gen
    )
    assert record is None
    _assert_symlink_failure(failure)
    context = failure["context"]
    assert context["write_set"] == []
    assert context["original_link_text"] == "../../outside.md"
    # No partial stored link, no category directory, nothing written.
    assert not (tmp_path / gen / "task-documents").exists()
    assert _envelope_listing(tmp_path) == {gen.split("/")[-1]}
    # The source link itself is untouched.
    assert os.readlink(tmp_path / "docs" / "escape.md") == "../../outside.md"


def test_leaf11_unsafe_escaping_link_target_exists_still_refused(tmp_path):
    gen = _gen11(tmp_path)
    # The escaping target path exists on disk: still refused.  Target
    # existence must never turn an unsafe relocation into a success
    # (and is never checked).
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    root_rel_escape = tmp_path / "docs" / "escape.md"
    root_rel_escape.parent.mkdir(parents=True, exist_ok=True)
    os.symlink("../../outside.md", root_rel_escape)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/escape.md"), gen
    )
    assert record is None
    _assert_symlink_failure(failure)
    assert failure["context"]["write_set"] == []
    assert not (tmp_path / gen / "task-documents").exists()
    assert outside.read_text(encoding="utf-8") == "outside"


def test_leaf11_readlink_failure_refused_no_write(tmp_path):
    gen = _gen11(tmp_path)
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    os.symlink("real.md", tmp_path / "TASK.md")
    real_readlink = os.readlink
    blocked = os.fspath(tmp_path / "TASK.md")

    def failing_readlink(path, *args, **kwargs):
        if os.fspath(path) == blocked:
            raise OSError("simulated readlink failure")
        return real_readlink(path, *args, **kwargs)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(os, "readlink", failing_readlink)
    try:
        record, failure = relocate_source_symlink(
            tmp_path, _link_spec("TASK.md"), gen
        )
    finally:
        monkeypatch.undo()
    assert record is None
    _assert_symlink_failure(failure)
    context = failure["context"]
    assert context["path"] == "TASK.md"
    assert context["write_set"] == []
    # Nothing was written: no stored link, no category directory.
    assert not (tmp_path / gen / "task-documents").exists()
    assert _envelope_listing(tmp_path) == {gen.split("/")[-1]}
    # The source link is untouched.
    assert real_readlink(tmp_path / "TASK.md") == "real.md"


def test_leaf11_missing_source_is_readlink_failure_no_write(tmp_path):
    gen = _gen11(tmp_path)
    # A missing source never enters the write path: readlink fails
    # first, before any mkdir or symlink.
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("missing.md"), gen
    )
    assert record is None
    _assert_symlink_failure(failure)
    assert failure["context"]["write_set"] == []
    assert not (tmp_path / gen / "task-documents").exists()


def test_leaf11_regular_file_source_refused_not_followed(tmp_path):
    gen = _gen11(tmp_path)
    (tmp_path / "plain.md").write_text("body", encoding="utf-8")
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("plain.md"), gen
    )
    assert record is None
    _assert_symlink_failure(failure)
    assert failure["context"]["write_set"] == []
    assert not (tmp_path / gen / "task-documents").exists()
    # The regular file is untouched.
    assert (tmp_path / "plain.md").read_text(encoding="utf-8") == "body"


def test_leaf11_existing_stored_link_not_overwritten(tmp_path):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "TASK.md", "real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    stored = tmp_path / gen / "task-documents" / "TASK.md"
    stored.parent.mkdir(parents=True, exist_ok=True)
    os.symlink("existing-evidence.md", stored)
    before_text = os.readlink(stored)
    before_lstat = os.lstat(stored)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("TASK.md"), gen
    )
    assert record is None
    _assert_symlink_failure(failure)
    context = failure["context"]
    assert context["write_set"] == [f"{gen}/task-documents/TASK.md"]
    # The existing stored object is preserved byte-for-byte.
    assert stat.S_ISLNK(os.lstat(stored).st_mode)
    assert os.readlink(stored) == before_text
    assert os.lstat(stored).st_ino == before_lstat.st_ino
    # The source link is untouched too.
    assert os.readlink(tmp_path / "TASK.md") == "real.md"


def test_leaf11_symlink_write_failure_refused_with_exact_write_set(
    tmp_path, monkeypatch
):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "TASK.md", "real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    stored = tmp_path / gen / "task-documents" / "TASK.md"
    real_symlink = os.symlink

    def failing_symlink(text, path, *args, **kwargs):
        if os.fspath(path) == os.fspath(stored):
            raise OSError(28, "simulated no space left on device")
        return real_symlink(text, path, *args, **kwargs)

    monkeypatch.setattr(os, "symlink", failing_symlink)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("TASK.md"), gen
    )
    monkeypatch.undo()
    assert record is None
    _assert_symlink_failure(failure)
    context = failure["context"]
    # Once the stored object write was attempted, the write set is
    # exactly the one stored_rel.
    assert context["write_set"] == [f"{gen}/task-documents/TASK.md"]
    # The parent directory was created; no stored link exists.
    assert (tmp_path / gen / "task-documents").is_dir()
    assert not stored.exists()
    assert not stored.is_symlink()
    # The source link is untouched.
    assert os.readlink(tmp_path / "TASK.md") == "real.md"


def test_leaf11_readback_text_mismatch_preserves_evidence(tmp_path, monkeypatch):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "TASK.md", "real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    stored = tmp_path / gen / "task-documents" / "TASK.md"

    # Simulate a tampered write: the object lands on disk with the
    # wrong link text, and the readback catches it.
    real_symlink = os.symlink

    def tampering(text, path, *args, **kwargs):
        if os.fspath(path) == os.fspath(stored):
            return real_symlink("tampered-evidence.md", path)
        return real_symlink(text, path, *args, **kwargs)

    monkeypatch.setattr(os, "symlink", tampering)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("TASK.md"), gen
    )
    monkeypatch.undo()
    assert record is None
    _assert_symlink_failure(failure)
    context = failure["context"]
    assert context["write_set"] == [f"{gen}/task-documents/TASK.md"]
    assert context["relocated_link_text"] == "../../../real.md"
    assert context["readback_link_text"] == "tampered-evidence.md"
    # The evidence stays in place: never deleted, never replaced.
    assert stat.S_ISLNK(os.lstat(stored).st_mode)
    assert os.readlink(stored) == "tampered-evidence.md"
    # The source link is untouched.
    assert os.readlink(tmp_path / "TASK.md") == "real.md"


def test_leaf11_target_never_inspected_or_followed(tmp_path, monkeypatch):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "docs/TASK.md", "../real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    target = os.fspath(tmp_path / "real.md")
    source = os.fspath(tmp_path / "docs" / "TASK.md")
    calls = _watch_target_inspection(monkeypatch)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/TASK.md"), gen
    )
    monkeypatch.undo()
    assert failure is None
    assert record is not None
    stored = tmp_path / record["stored_rel"]
    # os.stat and Path.resolve are never called at all.
    assert calls["stat"] == []
    assert calls["resolve"] == []
    assert calls["realpath"] == []
    assert calls["getcwd"] == []
    # os.open is never called (no target bytes, no source bytes).
    assert calls["open"] == []
    # lstat/readlink touch only the two LINK OBJECTS: the source and
    # the stored symlink — never the target path.
    for probed in calls["lstat"] + calls["readlink"]:
        assert probed in (source, os.fspath(stored))
    assert target not in calls["lstat"]
    assert target not in calls["readlink"]


def test_leaf11_mkdir_failure_refused_empty_write_set(tmp_path, monkeypatch):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "TASK.md", "real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    real_mkdir = Path.mkdir

    def failing_mkdir(self, parents=False, exist_ok=False):
        if self == tmp_path / gen / "task-documents":
            raise OSError(13, "simulated permission denied")
        return real_mkdir(self, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("TASK.md"), gen
    )
    monkeypatch.undo()
    assert record is None
    _assert_symlink_failure(failure)
    context = failure["context"]
    assert context["write_set"] == []
    assert context["stored_rel"] == f"{gen}/task-documents/TASK.md"
    assert not (tmp_path / gen / "task-documents").exists()
    assert os.readlink(tmp_path / "TASK.md") == "real.md"


def test_leaf11_malformed_inputs_fail_closed_without_writes(tmp_path):
    gen = _gen11(tmp_path)
    (tmp_path / "TASK.md").write_text("body", encoding="utf-8")
    os.symlink("real.md", tmp_path / "link.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    bad_specs = (
        _link_spec("../escape.md"),
        _link_spec("./TASK.md"),
        _link_spec("a//link.md"),
        _link_spec("a/../link.md"),
        _link_spec(""),
        _link_spec("link.md", "unknown-category"),
        {"path": None, "category": "task-document", "reason": None, "secret_like": None},
        {"category": "task-document", "reason": None, "secret_like": None},
        ["not", "a", "mapping"],
        object(),
    )
    for spec in bad_specs:
        record, failure = relocate_source_symlink(tmp_path, spec, gen)
        assert record is None, spec
        _assert_symlink_failure(failure)
        context = failure["context"]
        assert context is not None
        assert context["write_set"] == []
    # Malformed generation_rel values refuse without writes too.
    bad_gens = (
        "",
        "   ",
        "/absolute/gen",
        "gen/../escape",
        "gen//nested",
        "./gen",
        None,
        12,
    )
    for bad_gen in bad_gens:
        record, failure = relocate_source_symlink(
            tmp_path, _link_spec("link.md"), bad_gen
        )
        assert record is None, bad_gen
        _assert_symlink_failure(failure)
        assert failure["context"]["write_set"] == []
    # Non-path abs_root refuses without filesystem access.
    for bad_root in (12, object()):
        record, failure = relocate_source_symlink(
            bad_root, _link_spec("link.md"), gen
        )
        assert record is None
        _assert_symlink_failure(failure)
        assert failure["context"]["write_set"] == []
    # Nothing was ever created under the envelope.
    assert _envelope_listing(tmp_path) == {gen.split("/")[-1]}
    # The real source link is untouched.
    assert os.readlink(tmp_path / "link.md") == "real.md"


def test_leaf11_no_manifest_path_map_or_other_files_produced(tmp_path):
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "TASK.md", "real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("TASK.md"), gen
    )
    assert failure is None
    gen_id = gen.split("/")[-1]
    # The envelope listing is exactly the one category directory and
    # the one stored link object — nothing else.
    assert _envelope_listing(tmp_path) == {
        gen_id,
        f"{gen_id}/task-documents",
        f"{gen_id}/task-documents/TASK.md",
    }
    for forbidden in (
        "source-manifest.json",
        "path-map.json",
        "task-summary.json",
        "README.md",
    ):
        assert (tmp_path / gen / forbidden).exists() is False
    # No regular-file bytes were produced under the envelope: every
    # entry is a directory or a symlink, never a regular file.
    for path in (tmp_path / gen).rglob("*"):
        assert not stat.S_ISREG(os.lstat(path).st_mode), path


def test_leaf11_source_tree_never_mutated(tmp_path):
    gen = _gen11(tmp_path)
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    os.symlink("real.md", tmp_path / "TASK.md")
    (tmp_path / "docs").mkdir()
    os.symlink("../real.md", tmp_path / "docs" / "NESTED.md")
    before = _snapshot_tree(tmp_path)
    for rel in ("TASK.md", "docs/NESTED.md"):
        record, failure = relocate_source_symlink(
            tmp_path, _link_spec(rel), gen
        )
        assert failure is None
    # Only additions under upgrade-source/ appeared; every pre-existing
    # tree entry (mode, link-ness, size, type) is unchanged.
    after = _snapshot_tree(tmp_path)
    for path, snapshot in before.items():
        assert after[path] == snapshot, path


def test_leaf11_reason_code_family_is_closed():
    assert legacy_upgrade.SYMLINK_REFUSED == "SYMLINK_REFUSED"
    assert legacy_upgrade._SYMLINK_FAILURE_CODES == _SYMLINK_CODES
    assert legacy_upgrade.RelocatedLink is not None
    # This leaf owns no other code, and no other leaf's family contains
    # a SYMLINK_REFUSED member.
    for codes in (
        legacy_upgrade._ROOT_FAILURE_CODES,
        legacy_upgrade._SOURCE_FAILURE_CODES,
        legacy_upgrade._CAPTURE_FAILURE_CODES,
        legacy_upgrade._SERIALIZE_FAILURE_CODES,
    ):
        assert "SYMLINK_REFUSED" not in codes
    assert "SYMLINK_REFUSED" not in {
        "INVALID_SOURCE_SPEC",
        "SECRET_REDACTED",
        "GENERATION_CREATE_FAILED",
        "INPUT_UNREADABLE",
        "PATH_ESCAPE",
        "ENTRY_INVALID",
    }


def test_leaf11_module_link_kind_constants_match_design():
    assert legacy_upgrade._LINK_KIND_RELATIVE == "relative"
    assert legacy_upgrade._LINK_KIND_ABSOLUTE == "absolute"


def test_leaf11_only_one_public_function_added():
    """Leaf 11 adds exactly relocate_source_symlink as its public unit."""
    public = {
        name
        for name in dir(legacy_upgrade)
        if not name.startswith("_")
        and callable(getattr(legacy_upgrade, name))
        and getattr(legacy_upgrade, name).__module__
        == legacy_upgrade.__name__
    }
    expected = {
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
        "readback_source_snapshot",
        "capture_source_snapshot",
    }
    assert public == expected


def test_leaf11_works_with_leaf05_generation_and_leaf07_routing(tmp_path):
    """Integration within the leaf chain: real generation, real routing."""
    allocation, failure = allocate_generation_directory(tmp_path, _MOMENT)
    assert failure is None
    assert allocation is not None
    generation_rel = allocation["generation_rel"]
    _make_source_link(tmp_path, "docs/TASK.md", "../real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    # Leaf 07 routes the source as "symlink" before relocation.
    route, route_failure = precheck_regular_source(
        tmp_path, _link_spec("docs/TASK.md")
    )
    assert route_failure is None
    assert route == "symlink"
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/TASK.md"), generation_rel
    )
    assert failure is None
    assert record is not None
    stored = tmp_path / record["stored_rel"]
    assert record["stored_rel"].startswith(generation_rel + "/")
    assert stat.S_ISLNK(os.lstat(stored).st_mode)
    assert (stored.parent / record["relocated_link_text"]).resolve() == (
        tmp_path / "real.md"
    )


# Leaf 12 — build_symlink_manifest_entry

_ENTRY12_CODES = frozenset({"SYMLINK_KIND_MISMATCH"})

build_symlink_manifest_entry = legacy_upgrade.build_symlink_manifest_entry

_MANIFEST_ID_12 = "sm-3f2a9c1e"

_ENTRY12_KEYS = (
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

_BINDING12_KEYS = (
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


def _link12(
    *,
    category: str = "task-document",
    path: str = "docs/TASK.md",
    original_link_text: str = "../real.md",
    relocated_link_text: str = "../../../real.md",
    link_kind: str = "relative",
    stored_rel: str | None = None,
) -> dict:
    """One minimal closed RelocatedLink record (Leaf 11 output shape)."""
    if stored_rel is None:
        directory = legacy_upgrade._CATEGORY_DIRECTORY_NAMES[category] if (
            category in legacy_upgrade._CATEGORY_DIRECTORY_NAMES
        ) else "task-documents"
        stored_rel = f"upgrade-source/20261202-024013/{directory}/TASK.md"
    return {
        "path": path,
        "category": category,
        "original_link_text": original_link_text,
        "relocated_link_text": relocated_link_text,
        "link_kind": link_kind,
        "stored_rel": stored_rel,
    }


def _assert_symlink_entry_failure(failure) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == "SYMLINK_KIND_MISMATCH"
    assert failure["code"] in _ENTRY12_CODES
    assert isinstance(failure["message"], str) and failure["message"]
    assert failure["context"] is None or isinstance(failure["context"], dict)


def test_leaf12_entry_and_binding_pair_coherence():
    link = _link12()
    entry, binding = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is not None and binding is not None
    assert entry["path_map_binding"] == binding["binding_id"]
    assert entry["link_object_path"] == binding["original_relative_path"]
    assert entry["original_link_text"] == binding["original_link_text"]
    assert entry["relocated_link_text"] == binding["relocated_link_text"]
    assert entry["relocated_link_text"] == link["relocated_link_text"]
    assert entry["original_link_text"] == link["original_link_text"]
    assert entry["link_kind"] == binding["link_kind"] == link["link_kind"]
    assert entry["stored_relative_path"] == binding["stored_relative_path"]
    assert entry["stored_relative_path"] == link["stored_rel"]
    assert entry["repair_reason"] == binding["repair_reason"]
    assert entry["target_status"] == binding["target_status"] == "UNKNOWN"
    assert entry["target_checked"] is binding["target_checked"] is False
    assert entry["entry_id"] == f"{_MANIFEST_ID_12}-s001"
    assert binding["binding_id"] == "pm-001"
    assert entry["link_object_path"] == link["path"]
    assert entry["stored_relative_path"].startswith("upgrade-source/")


def test_leaf12_exact_key_sets_for_both_objects():
    link = _link12()
    entry, binding = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is not None and binding is not None
    assert tuple(entry) == _ENTRY12_KEYS
    assert set(entry) == set(_ENTRY12_KEYS)
    assert tuple(binding) == _BINDING12_KEYS
    assert set(binding) == set(_BINDING12_KEYS)
    # No extra keys ever appear in either object.
    assert "extra" not in entry and "extra" not in binding
    # No file-entry keys leak into the symlink entry.
    assert "file_type" not in entry
    assert "sha256" not in entry
    assert "size" not in entry
    assert "category" not in entry


def test_leaf12_deterministic_entry_and_binding_ids():
    link = _link12()
    for index in (1, 2, 9, 10, 999):
        entry, binding = build_symlink_manifest_entry(
            link, _MANIFEST_ID_12, index
        )
        assert entry is not None and binding is not None
        assert entry["entry_id"] == f"{_MANIFEST_ID_12}-s{index:03d}"
        assert binding["binding_id"] == f"pm-{index:03d}"
    # Same inputs always produce identical outputs (pure determinism).
    first = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    second = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert first == second


def test_leaf12_dense_1_based_numbering():
    link = _link12()
    entry_ids = []
    binding_ids = []
    for index in (1, 2, 3):
        entry, binding = build_symlink_manifest_entry(
            link, _MANIFEST_ID_12, index
        )
        assert entry is not None and binding is not None
        entry_ids.append(entry["entry_id"])
        binding_ids.append(binding["binding_id"])
    assert entry_ids == [
        f"{_MANIFEST_ID_12}-s001",
        f"{_MANIFEST_ID_12}-s002",
        f"{_MANIFEST_ID_12}-s003",
    ]
    assert binding_ids == ["pm-001", "pm-002", "pm-003"]


def test_leaf12_relative_link_kind_preserved_and_target_unchecked():
    link = _link12(
        original_link_text="../shared/old-run.log",
        relocated_link_text="../../../shared/old-run.log",
    )
    entry, binding = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is not None and binding is not None
    assert entry["link_kind"] == "relative"
    assert binding["link_kind"] == "relative"
    assert binding["link_kind_preserved"] is True
    # Target-unchecked fields: the target status is UNKNOWN — never
    # MISSING or PRESENT — and was never checked.
    assert entry["target_status"] == "UNKNOWN"
    assert entry["target_checked"] is False
    assert entry["target_preserved"] is True
    assert binding["target_status"] == "UNKNOWN"
    assert binding["target_checked"] is False
    assert binding["link_object_preserved"] is True
    # The relocated text of a relative link is genuinely relative.
    assert not os.path.isabs(entry["relocated_link_text"])
    assert not os.path.isabs(binding["relocated_link_text"])


def test_leaf12_absolute_link_text_preserved_verbatim():
    literal = "/definitely/not/a/real/target.md"
    link = _link12(
        original_link_text=literal,
        relocated_link_text=literal,
        link_kind="absolute",
    )
    entry, binding = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 4)
    assert entry is not None and binding is not None
    assert entry["link_kind"] == "absolute"
    assert entry["original_link_text"] == literal
    assert entry["relocated_link_text"] == literal
    assert binding["original_link_text"] == literal
    assert binding["relocated_link_text"] == literal
    assert binding["link_kind_preserved"] is True
    assert binding["link_object_preserved"] is True
    assert entry["entry_id"] == f"{_MANIFEST_ID_12}-s004"
    assert binding["binding_id"] == "pm-004"


def test_leaf12_dangling_link_record_target_unknown_and_unchecked():
    # A dangling link (target does not exist) is still recorded with
    # target UNKNOWN and unchecked: existence is never a decision input.
    link = _link12(
        original_link_text="../no-such-target.md",
        relocated_link_text="../../../no-such-target.md",
    )
    entry, binding = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is not None and binding is not None
    assert entry["target_status"] == "UNKNOWN"
    assert entry["target_checked"] is False
    assert entry["target_preserved"] is True
    assert binding["target_status"] == "UNKNOWN"
    assert binding["target_checked"] is False
    assert binding["link_object_preserved"] is True
    # The note records preserved-object + unchecked-target semantics.
    assert isinstance(entry["note"], str) and entry["note"]
    assert "preserv" in entry["note"]
    assert "unchecked" in entry["note"]


def test_leaf12_preservation_flags_exactly_as_specified():
    link = _link12()
    entry, binding = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is not None and binding is not None
    # Exact boolean identity — never truthy lookalikes.
    assert entry["target_preserved"] is True
    assert entry["target_checked"] is False
    assert binding["link_kind_preserved"] is True
    assert binding["link_object_preserved"] is True
    assert binding["target_checked"] is False
    # target_status is exactly the UNKNOWN literal.
    assert entry["target_status"] == "UNKNOWN"
    assert binding["target_status"] == "UNKNOWN"
    # object_kind is exactly "symlink".
    assert binding["object_kind"] == "symlink"


def test_leaf12_repair_reason_uses_per_category_default_convention():
    # RelocatedLink carries no explicit reason field, so the existing
    # Step 01/Leaf 09 per-category default convention applies verbatim
    # (no new reason family is invented).
    for category in sorted(legacy_upgrade._SOURCE_CATEGORIES):
        link = _link12(category=category)
        entry, binding = build_symlink_manifest_entry(
            link, _MANIFEST_ID_12, 1
        )
        assert entry is not None and binding is not None
        expected = legacy_upgrade._DEFAULT_MIGRATION_REASONS[category]
        assert entry["repair_reason"] == expected
        assert binding["repair_reason"] == expected
        assert isinstance(entry["repair_reason"], str)
        assert entry["repair_reason"]


@pytest.mark.parametrize(
    ("link", "why"),
    [
        # Relative kind whose relocated text is absolute.
        (
            _link12(
                original_link_text="../real.md",
                relocated_link_text="/abs/target.md",
            ),
            "relative kind, absolute relocated text",
        ),
        # Relative kind whose original text is absolute.
        (
            _link12(
                original_link_text="/abs/target.md",
                relocated_link_text="../../../real.md",
            ),
            "relative kind, absolute original text",
        ),
        # Absolute kind whose text was not preserved verbatim.
        (
            _link12(
                original_link_text="/etc/hosts",
                relocated_link_text="/etc/other",
                link_kind="absolute",
            ),
            "absolute text not verbatim",
        ),
        # Absolute kind with non-absolute text.
        (
            _link12(
                original_link_text="relative.md",
                relocated_link_text="relative.md",
                link_kind="absolute",
            ),
            "absolute kind, relative text",
        ),
        # Invalid link_kind value.
        (
            _link12(link_kind="symlink"),
            "invalid link kind",
        ),
        (
            _link12(link_kind="Relative"),
            "case-mangled link kind",
        ),
    ],
)
def test_leaf12_symlink_kind_mismatch_on_fabricated_inputs(link, why):
    entry, failure = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is None, why
    assert failure is not None
    _assert_symlink_entry_failure(failure)


@pytest.mark.parametrize(
    "manifest_id",
    ["", "sm-xyz", "SM-01234567", "sm-0123456789", "pm-01234567", 42, None],
)
def test_leaf12_invalid_manifest_id_fails_closed(manifest_id):
    link = _link12()
    entry, failure = build_symlink_manifest_entry(link, manifest_id, 1)
    assert entry is None
    assert failure is not None
    _assert_symlink_entry_failure(failure)


@pytest.mark.parametrize(
    "index",
    [0, -1, 1.5, "1", None, True, False],
)
def test_leaf12_invalid_index_fails_closed(index):
    link = _link12()
    entry, failure = build_symlink_manifest_entry(link, _MANIFEST_ID_12, index)
    assert entry is None
    assert failure is not None
    _assert_symlink_entry_failure(failure)


@pytest.mark.parametrize(
    "link",
    [
        # Wrong key set: missing key.
        {
            "path": "docs/TASK.md",
            "category": "task-document",
            "original_link_text": "../real.md",
            "relocated_link_text": "../../../real.md",
            "link_kind": "relative",
        },
        # Wrong key set: extra key.
        {
            "path": "docs/TASK.md",
            "category": "task-document",
            "original_link_text": "../real.md",
            "relocated_link_text": "../../../real.md",
            "link_kind": "relative",
            "stored_rel": "upgrade-source/20261202-024013/task-documents/TASK.md",
            "reason": "extra key",
        },
        # Reason-shaped file record (Leaf 08 shape) is not a RelocatedLink.
        _captured(),
    ],
)
def test_leaf12_malformed_record_wrong_key_set_fails_closed(link):
    entry, failure = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is None
    assert failure is not None
    _assert_symlink_entry_failure(failure)


@pytest.mark.parametrize(
    "link",
    [
        _link12(path="../escape.md"),
        _link12(path="./docs/TASK.md"),
        _link12(path="docs//TASK.md"),
        _link12(path="docs/../TASK.md"),
        _link12(path=""),
        _link12(category="unknown-category"),
        _link12(category=""),
        _link12(stored_rel="task-documents/TASK.md"),
        _link12(stored_rel="upgrade-source/20261202-024013/task-documents/../TASK.md"),
        _link12(stored_rel="upgrade-source/20261202-024013/task-documents/\\TASK.md"),
        _link12(stored_rel="upgrade-source/20261202-024013/task-documents/."),
        _link12(stored_rel="/absolute/task-documents/TASK.md"),
        _link12(stored_rel="upgrade-source/20261202-024013/task-documents/"),
    ],
)
def test_leaf12_unsafe_paths_and_unknown_category_fail_closed(link):
    entry, failure = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is None
    assert failure is not None
    _assert_symlink_entry_failure(failure)


def test_leaf12_non_mapping_input_fails_closed():
    for bad in ("not a mapping", ["list"], 42, object(), None):
        entry, failure = build_symlink_manifest_entry(bad, _MANIFEST_ID_12, 1)
        assert entry is None
        assert failure is not None
        _assert_symlink_entry_failure(failure)


def test_leaf12_non_string_link_fields_fail_closed():
    for field in (
        "path",
        "category",
        "original_link_text",
        "relocated_link_text",
        "stored_rel",
    ):
        link = _link12()
        link[field] = 42
        entry, failure = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
        assert entry is None, field
        assert failure is not None
        _assert_symlink_entry_failure(failure)


def test_leaf12_empty_link_text_fields_fail_closed():
    for field in ("original_link_text", "relocated_link_text"):
        link = _link12()
        link[field] = ""
        entry, failure = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
        assert entry is None, field
        assert failure is not None
        _assert_symlink_entry_failure(failure)


def test_leaf12_does_not_mutate_input_mapping():
    link = _link12()
    before = dict(link)
    entry, binding = build_symlink_manifest_entry(link, _MANIFEST_ID_12, 1)
    assert entry is not None and binding is not None
    assert link == before
    assert set(link) == set(before)


def test_leaf12_performs_no_filesystem_access(monkeypatch):
    """Leaf 12 must never touch the filesystem on valid or invalid input."""
    forbidden = (
        "os.stat",
        "os.lstat",
        "os.readlink",
        "os.mkdir",
        "os.makedirs",
        "os.open",
        "os.scandir",
        "os.walk",
        "os.symlink",
        "pathlib.Path.exists",
        "pathlib.Path.is_file",
        "pathlib.Path.is_dir",
        "pathlib.Path.is_symlink",
        "pathlib.Path.resolve",
        "pathlib.Path.stat",
        "pathlib.Path.lstat",
        "pathlib.Path.read_bytes",
        "pathlib.Path.read_text",
        "pathlib.Path.open",
        "builtins.open",
        "os.path.realpath",
    )
    calls: list[str] = []
    for target in forbidden:
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    valid = _link12()
    invalid_samples = (
        _link12(link_kind="symlink"),
        _link12(stored_rel="task-documents/TASK.md"),
        _link12(category="unknown"),
        "not a mapping",
    )
    for link in (valid, *invalid_samples):
        entry, failure = build_symlink_manifest_entry(
            link, _MANIFEST_ID_12, 1
        )
        assert entry is not None or failure is not None
    for bad in (0, -1, 1.5, "1"):
        entry, failure = build_symlink_manifest_entry(valid, _MANIFEST_ID_12, bad)
        assert entry is None
        assert failure is not None
    for bad_id in ("", "sm-xyz", "SM-01234567", "sm-0123456789"):
        entry, failure = build_symlink_manifest_entry(valid, bad_id, 1)
        assert entry is None
        assert failure is not None
    assert calls == []


def test_leaf12_no_target_or_serialization_calls(monkeypatch):
    """No target-inspecting or serializing call may ever fire."""
    watched = (
        "os.stat",
        "os.lstat",
        "os.readlink",
        "os.open",
        "os.path.realpath",
        "os.getcwd",
        "json.dumps",
        "json.dump",
        "json.loads",
    )
    calls: list[str] = []
    for target in watched:
        monkeypatch.setattr(
            target,
            lambda *args, _target=target, **kwargs: calls.append(_target),
            raising=False,
        )
    valid = _link12()
    entry, binding = build_symlink_manifest_entry(valid, _MANIFEST_ID_12, 1)
    assert entry is not None and binding is not None
    invalid = _link12(
        original_link_text="/etc/hosts",
        relocated_link_text="/etc/other",
        link_kind="absolute",
    )
    entry, failure = build_symlink_manifest_entry(invalid, _MANIFEST_ID_12, 1)
    assert entry is None and failure is not None
    assert calls == []


def test_leaf12_reason_code_family_is_closed():
    assert legacy_upgrade.SYMLINK_KIND_MISMATCH == "SYMLINK_KIND_MISMATCH"
    assert legacy_upgrade._SYMLINK_ENTRY_FAILURE_CODES == _ENTRY12_CODES
    # This leaf owns no other code, and no other leaf's family contains
    # a SYMLINK_KIND_MISMATCH member.
    for codes in (
        legacy_upgrade._ROOT_FAILURE_CODES,
        legacy_upgrade._SOURCE_FAILURE_CODES,
        legacy_upgrade._CAPTURE_FAILURE_CODES,
        legacy_upgrade._SERIALIZE_FAILURE_CODES,
        legacy_upgrade._SYMLINK_FAILURE_CODES,
    ):
        assert "SYMLINK_KIND_MISMATCH" not in codes
    assert "SYMLINK_KIND_MISMATCH" not in {
        "INVALID_SOURCE_SPEC",
        "SECRET_REDACTED",
        "GENERATION_CREATE_FAILED",
        "INPUT_UNREADABLE",
        "PATH_ESCAPE",
        "ENTRY_INVALID",
        "SYMLINK_REFUSED",
    }


def test_leaf12_module_key_set_constants_match_contracts():
    assert legacy_upgrade._SYMLINK_MANIFEST_ENTRY_KEYS == _ENTRY12_KEYS
    assert legacy_upgrade._SYMLINK_PATH_MAP_BINDING_KEYS == _BINDING12_KEYS
    assert legacy_upgrade._RELOCATED_LINK_KEYS == frozenset(
        (
            "path",
            "category",
            "original_link_text",
            "relocated_link_text",
            "link_kind",
            "stored_rel",
        )
    )


def test_leaf12_only_one_public_function_added():
    """Leaf 12 adds exactly build_symlink_manifest_entry as its public unit."""
    public = {
        name
        for name in dir(legacy_upgrade)
        if not name.startswith("_")
        and callable(getattr(legacy_upgrade, name))
        and getattr(legacy_upgrade, name).__module__
        == legacy_upgrade.__name__
    }
    expected = {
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
        "readback_source_snapshot",
        "capture_source_snapshot",
    }
    assert public == expected


def test_leaf12_accepts_real_leaf11_relocated_link_record(tmp_path):
    """A real Leaf 11 RelocatedLink record round-trips through Leaf 12."""
    gen = _gen11(tmp_path)
    _make_source_link(tmp_path, "docs/TASK.md", "../real.md")
    (tmp_path / "real.md").write_text("real", encoding="utf-8")
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/TASK.md"), gen
    )
    assert failure is None
    assert record is not None
    entry, binding = build_symlink_manifest_entry(
        record, "sm-00000001", 1
    )
    assert entry is not None and binding is not None
    assert entry["entry_id"] == "sm-00000001-s001"
    assert entry["path_map_binding"] == binding["binding_id"] == "pm-001"
    assert entry["link_object_path"] == record["path"]
    assert entry["original_link_text"] == record["original_link_text"]
    assert entry["relocated_link_text"] == record["relocated_link_text"]
    assert entry["relocated_link_text"] == binding["relocated_link_text"]
    assert entry["link_kind"] == binding["link_kind"] == record["link_kind"]
    assert entry["stored_relative_path"] == record["stored_rel"]
    assert entry["target_status"] == "UNKNOWN"
    assert entry["target_checked"] is False
    assert binding["link_object_preserved"] is True


def test_leaf12_accepts_real_leaf11_dangling_absolute_record(tmp_path):
    """A dangling absolute link from Leaf 11 is still UNKNOWN/unchecked."""
    gen = _gen11(tmp_path)
    literal = "/nonexistent/absolute/target.md"
    _make_source_link(tmp_path, "docs/absent.md", literal, create_target=False)
    record, failure = relocate_source_symlink(
        tmp_path, _link_spec("docs/absent.md"), gen
    )
    assert failure is None
    assert record is not None
    assert record["link_kind"] == "absolute"
    entry, binding = build_symlink_manifest_entry(
        record, "sm-00000001", 2
    )
    assert entry is not None and binding is not None
    assert entry["link_kind"] == "absolute"
    assert entry["relocated_link_text"] == literal
    assert entry["target_status"] == "UNKNOWN"
    assert entry["target_checked"] is False
    assert entry["target_preserved"] is True
    assert binding["link_object_preserved"] is True


# Leaf 13 — preflight_capture_plan

preflight_capture_plan = legacy_upgrade.preflight_capture_plan

_PLAN13_CODES = frozenset(
    {
        "PREFLIGHT_ACTOR_INCOMPLETE",
        "PREFLIGHT_PLAN_INCONSISTENT",
        "PREFLIGHT_STORED_PATH_COLLISION",
    }
)

_PLAN13_KEYS = (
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

_ACTOR13_FULL = {
    "session_id": "session-13",
    "dispatch_id": "dispatch-13",
    "process_id": "424242",
    "process_start_time": "1700000000000000000",
    "boot_generation": "boot-13",
    "provider": "provider-13",
    "model": "model-13",
    "resolver": "manual-authorized",
    "budget_snapshot": {"source": "manual-authorized"},
    "identity_source": "manual-authorized",
    "provenance": {"kind": "manual-authorized", "config_sources": []},
    "identity_id": "identity-13",
    "invocation_provenance_id": "session-13",
}

_MOMENT13 = datetime(2026, 12, 2, 2, 40, 13, tzinfo=timezone.utc)


def _task13(tmp_path: Path) -> tuple[Path, Path]:
    """One authorized task root with regular, symlink, and input fixtures."""
    auth = tmp_path / "auth"
    task = auth / "task"
    (task / "docs").mkdir(parents=True)
    (task / "TASK.md").write_text("task", encoding="utf-8")
    (task / "docs" / "brief.md").write_text("brief", encoding="utf-8")
    (task / "evidence").mkdir()
    os.symlink("../real.md", task / "evidence" / "link.md")
    inp = task / "input"
    inp.mkdir()
    (inp / "data.csv").write_text("a,b\n", encoding="utf-8")
    (inp / "token.txt").write_text("secret-value", encoding="utf-8")
    return task, auth


def _sources13() -> list[dict[str, Any]]:
    return [
        "TASK.md",
        {"path": "docs/brief.md", "category": "step-brief"},
        {"path": "evidence/link.md", "category": "completion-claim"},
    ]


def _assert_plan13_refusal(failure, code: str) -> None:
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == code
    assert isinstance(failure["message"], str) and failure["message"]
    context = failure["context"]
    assert isinstance(context, dict)
    assert context.get("write_set") == []


def _assert_member13_refusal(failure, code: str) -> None:
    """A propagated member-leaf refusal keeps its owning code verbatim."""
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == code
    assert isinstance(failure["message"], str) and failure["message"]
    context = failure["context"]
    assert isinstance(context, dict)
    assert context.get("write_set") == []


def _no_write13(root: Path) -> None:
    """No generation, envelope, manifest, journal, or derived artifact."""
    assert not (root / "upgrade-source").exists()
    for path in root.rglob("*"):
        assert path.name not in {
            "source-manifest.json",
            "path-map.json",
            "task-summary.json",
            "README.md",
        }


def test_leaf13_happy_plan_composes_all_member_leaves(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=_sources13(),
        excluded_paths=["cache/tmp-01", "old.env"],
        authorized_roots=[auth],
        input_dir="input",
        input_digests=True,
        actor=_ACTOR13_FULL,
        captured_at=_MOMENT13,
    )
    assert failure is None
    assert plan is not None
    assert tuple(plan) == _PLAN13_KEYS
    assert set(plan) == set(_PLAN13_KEYS)
    assert plan["abs_root"] == Path(os.path.abspath(task))
    assert plan["actor"] == dict(_ACTOR13_FULL)
    assert [spec["path"] for spec in plan["specs"]] == [
        "TASK.md",
        "docs/brief.md",
        "evidence/link.md",
    ]
    assert plan["routed"] == [
        {"spec": plan["specs"][0], "kind": "regular"},
        {"spec": plan["specs"][1], "kind": "regular"},
        {"spec": plan["specs"][2], "kind": "symlink"},
    ]
    assert plan["stored_tails"] == {
        "task-documents/TASK.md": "TASK.md",
        "step-briefs/brief.md": "docs/brief.md",
        "completion-claims/link.md": "evidence/link.md",
    }
    assert plan["excluded_records"] == [
        {"path": "cache/tmp-01", "reason_code": "UNREFERENCED", "marker": None},
        {
            "path": "old.env",
            "reason_code": "SECRET_REDACTED",
            "marker": "[REDACTED]",
        },
    ]
    assert plan["input_present"] is True
    assert set(plan["input_inventory"]) == {
        "retained_in_place",
        "no_input_content_copied",
        "lstat_entries",
    }
    paths = [entry["path"] for entry in plan["input_inventory"]["lstat_entries"]]
    assert paths == ["input/data.csv", "input/token.txt"]
    secret_entry = plan["input_inventory"]["lstat_entries"][1]
    assert secret_entry["secret_like"] is True
    assert "digest" not in secret_entry
    assert plan["moment"] is _MOMENT13
    _no_write13(task)


def test_leaf13_default_actor_is_built_once_and_complete(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
    )
    assert failure is None
    assert plan is not None
    actor = plan["actor"]
    for field in (
        "session_id",
        "process_id",
        "process_start_time",
        "boot_generation",
        "provider",
        "model",
        "provenance",
        "identity_source",
    ):
        assert actor.get(field) not in (None, ""), field
    # The default moment is one shared, timezone-aware value.
    assert isinstance(plan["moment"], datetime)
    assert plan["moment"].tzinfo is not None
    _no_write13(task)


def test_leaf13_root_failure_propagates_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=_sources13(),
        authorized_roots=[],
    )
    assert plan is None
    _assert_member13_refusal(failure, "ROOT_AUTHORIZATION_MISSING")
    _no_write13(task)


def test_leaf13_missing_root_failure_propagates_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        auth / "absent",
        source_files=_sources13(),
        authorized_roots=[auth],
    )
    assert plan is None
    _assert_member13_refusal(failure, "ROOT_MISSING")
    _no_write13(auth)


def test_leaf13_spec_validation_failure_propagates_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=[{"path": "x.md", "category": "bogus"}],
        authorized_roots=[auth],
    )
    assert plan is None
    _assert_member13_refusal(failure, "INVALID_SOURCE_SPEC")
    _no_write13(task)


def test_leaf13_spec_path_escape_propagates_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["../escape.md"],
        authorized_roots=[auth],
    )
    assert plan is None
    _assert_member13_refusal(failure, "PATH_ESCAPE")
    _no_write13(task)


def test_leaf13_secret_like_active_source_refuses_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "cred.env").write_text("value", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=["cred.env"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_member13_refusal(failure, "SECRET_REDACTED")
    assert failure["context"]["marker"] == "[REDACTED]"
    _no_write13(task)


def test_leaf13_secret_override_true_refuses_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "plain.md").write_text("plain", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=[{"path": "plain.md", "secret_like": True}],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_member13_refusal(failure, "SECRET_REDACTED")
    _no_write13(task)


def test_leaf13_secret_override_false_captures_secret_named_file(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "token.md").write_text("v", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=[{"path": "token.md", "secret_like": False}],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
        captured_at=_MOMENT13,
    )
    assert failure is None
    assert plan is not None
    assert plan["routed"] == [{"spec": plan["specs"][0], "kind": "regular"}]
    _no_write13(task)


def test_leaf13_input_failure_propagates_verbatim(tmp_path, monkeypatch):
    task, auth = _task13(tmp_path)
    real_lstat = os.lstat
    input_root = task / "input"

    def failing_lstat(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(input_root):
            raise OSError("boom")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing_lstat)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_member13_refusal(failure, "INPUT_UNREADABLE")
    _no_write13(task)


def test_leaf13_input_symlink_root_refuses_verbatim(tmp_path):
    auth = tmp_path / "auth"
    task = auth / "task"
    task.mkdir(parents=True)
    (task / "TASK.md").write_text("task", encoding="utf-8")
    (task / "real-input").mkdir()
    os.symlink("real-input", task / "input")
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_member13_refusal(failure, "INPUT_UNREADABLE")
    _no_write13(task)


def test_leaf13_source_routing_failure_propagates_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["missing.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_member13_refusal(failure, "SOURCE_MISSING")
    assert failure["context"]["path"] == "missing.md"
    _no_write13(task)


def test_leaf13_source_not_regular_failure_propagates_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "adir").mkdir()
    plan, failure = preflight_capture_plan(
        task,
        source_files=["adir"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_member13_refusal(failure, "SOURCE_NOT_REGULAR")
    _no_write13(task)


def test_leaf13_duplicate_stored_tail_refuses_collision(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "a").mkdir()
    (task / "b").mkdir()
    (task / "a" / "TASK.md").write_text("a", encoding="utf-8")
    (task / "b" / "TASK.md").write_text("b", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=["a/TASK.md", "b/TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PREFLIGHT_STORED_PATH_COLLISION")
    assert failure["context"]["stored_tail"] == "task-documents/TASK.md"
    assert failure["context"]["paths"] == ["a/TASK.md", "b/TASK.md"]
    _no_write13(task)


def test_leaf13_distinct_categories_same_basename_do_not_collide(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "x.md").write_text("x", encoding="utf-8")
    (task / "y.md").write_text("y", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=[
            "x.md",
            {"path": "y.md", "category": "step-brief"},
        ],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert failure is None
    assert plan is not None
    assert plan["stored_tails"] == {
        "task-documents/x.md": "x.md",
        "step-briefs/y.md": "y.md",
    }
    _no_write13(task)


def test_leaf13_default_actor_supplied_moment_builds_complete_plan(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=None,
        captured_at=_MOMENT13,
    )
    # With no caller identity the authority builds a complete record;
    # a broken authority is covered separately below.
    assert failure is None
    assert plan is not None
    assert plan["moment"] is _MOMENT13
    for field in legacy_upgrade._ACTOR_REQUIRED_KEYS:
        assert plan["actor"].get(field) not in (None, ""), field
    _no_write13(task)


def test_leaf13_partial_actor_refuses_incomplete_no_fallback(tmp_path):
    task, auth = _task13(tmp_path)
    partial = {
        "session_id": "session-13",
        "process_id": "424242",
        "provider": "provider-13",
    }
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=partial,
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PREFLIGHT_ACTOR_INCOMPLETE")
    missing = failure["context"]["missing_fields"]
    assert "model" in missing
    assert "provenance" in missing
    assert "boot_generation" in missing
    # No partial fallback identity was recorded anywhere.
    _no_write13(task)


def test_leaf13_blank_actor_fields_refuse_incomplete(tmp_path):
    task, auth = _task13(tmp_path)
    blank = dict(_ACTOR13_FULL)
    blank["provider"] = "   "
    blank["model"] = None
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=blank,
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PREFLIGHT_ACTOR_INCOMPLETE")
    assert failure["context"]["missing_fields"] == ["model", "provider"]
    _no_write13(task)


def test_leaf13_actor_build_failure_refuses_never_falls_back(
    tmp_path, monkeypatch
):
    task, auth = _task13(tmp_path)

    class _BrokenIdentity:
        @staticmethod
        def build_identity(**kwargs):
            raise ValueError("identity authority unavailable")

    def broken_loader():
        return _BrokenIdentity

    monkeypatch.setattr(legacy_upgrade, "_load_identity_module", broken_loader)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=None,
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PREFLIGHT_ACTOR_INCOMPLETE")
    # No fallback session/process-only identity leaked into the refusal
    # or the tree.
    assert "session_id" not in failure["context"]
    _no_write13(task)


def test_leaf13_active_and_excluded_contradiction_refuses(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        excluded_paths=["TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PREFLIGHT_PLAN_INCONSISTENT")
    assert failure["context"]["paths"] == ["TASK.md"]
    _no_write13(task)


def test_leaf13_secret_exclusion_and_secret_source_contradiction(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "cred.env").write_text("v", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        excluded_paths=["cred.env"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert failure is None
    assert plan is not None
    assert plan["excluded_records"] == [
        {
            "path": "cred.env",
            "reason_code": "SECRET_REDACTED",
            "marker": "[REDACTED]",
        }
    ]
    _no_write13(task)


def test_leaf13_exclusions_are_verbatim_no_discovery(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "orphan-1.md").write_text("o1", encoding="utf-8")
    (task / "orphan-2").mkdir()
    (task / "orphan-2" / "deep.md").write_text("o2", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        excluded_paths=["orphan-1.md", "orphan-2"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
        captured_at=_MOMENT13,
    )
    assert failure is None
    assert plan is not None
    assert [record["path"] for record in plan["excluded_records"]] == [
        "orphan-1.md",
        "orphan-2",
    ]
    assert all(
        record["reason_code"] == "UNREFERENCED"
        for record in plan["excluded_records"]
    )
    # Undeclared orphans are NOT discovered.
    assert "orphan-2/deep.md" not in {
        record["path"] for record in plan["excluded_records"]
    }
    _no_write13(task)


def test_leaf13_excluded_record_shapes_are_closed(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        excluded_paths=["cache/tmp-01", "old.env", "./norm//al.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert failure is None
    assert plan is not None
    for record in plan["excluded_records"]:
        assert set(record) == {"path", "reason_code", "marker"}
        assert record["reason_code"] in {"UNREFERENCED", "SECRET_REDACTED"}
    by_path = {record["path"]: record for record in plan["excluded_records"]}
    assert by_path["norm/al.md"]["reason_code"] == "UNREFERENCED"
    assert by_path["cache/tmp-01"]["marker"] is None
    assert by_path["old.env"]["marker"] == "[REDACTED]"
    _no_write13(task)


def test_leaf13_supplied_moment_preserved_default_is_one_value(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
        captured_at=_MOMENT13,
    )
    assert failure is None
    assert plan is not None
    assert plan["moment"] is _MOMENT13
    plan2, failure2 = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert failure2 is None
    assert plan2 is not None
    assert plan2["moment"] is not _MOMENT13
    assert isinstance(plan2["moment"], datetime)
    assert plan2["moment"].tzinfo is not None


def test_leaf13_naive_supplied_moment_is_kept_verbatim(tmp_path):
    task, auth = _task13(tmp_path)
    naive = datetime(2026, 12, 2, 2, 40, 13)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
        captured_at=naive,
    )
    assert failure is None
    assert plan is not None
    assert plan["moment"] is naive


def test_leaf13_non_datetime_captured_at_refuses(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
        captured_at="2026-12-02T02:40:13+08:00",
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PREFLIGHT_PLAN_INCONSISTENT")


def test_leaf13_routed_items_have_exact_closed_shape(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=_sources13(),
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert failure is None
    assert plan is not None
    for item in plan["routed"]:
        assert set(item) == {"spec", "kind"}
        assert item["kind"] in ("regular", "symlink")
        assert set(item["spec"]) == {
            "path",
            "category",
            "reason",
            "secret_like",
        }
    kinds = [item["kind"] for item in plan["routed"]]
    assert kinds == ["regular", "regular", "symlink"]
    # Each active source appears exactly once in specs and once in routed.
    assert [item["spec"] for item in plan["routed"]] == plan["specs"]


def test_leaf13_plan_key_sets_are_exact(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=_sources13(),
        excluded_paths=["old.env"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert failure is None
    assert plan is not None
    assert tuple(plan) == _PLAN13_KEYS
    assert set(plan) == set(_PLAN13_KEYS)
    assert "write_set" not in plan
    assert "generation" not in plan


def test_leaf13_no_write_of_any_kind_happy_and_refused(tmp_path, monkeypatch):
    task, auth = _task13(tmp_path)
    calls = _watch_write_capable(monkeypatch)
    plan, failure = preflight_capture_plan(
        task,
        source_files=_sources13(),
        excluded_paths=["old.env"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
        captured_at=_MOMENT13,
    )
    assert failure is None
    assert plan is not None
    assert calls == []
    _no_write13(task)


def test_leaf13_task_root_and_input_tree_unchanged(tmp_path):
    task, auth = _task13(tmp_path)
    before = _snapshot_tree(task)
    plan, failure = preflight_capture_plan(
        task,
        source_files=_sources13(),
        excluded_paths=["old.env"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
        captured_at=_MOMENT13,
    )
    assert failure is None
    assert plan is not None
    assert _snapshot_tree(task) == before
    # A refused preflight (unreadable input member) also leaves the
    # task root and input tree byte- and mode-identical.
    # Record the mode first: the fixture file is created under the process
    # umask (0o664 under umask 0002), so a literal restore would not match.
    data_csv_mode = stat.S_IMODE(os.lstat(task / "input" / "data.csv").st_mode)
    (task / "input" / "data.csv").chmod(0o000)
    try:
        before_denied = _snapshot_tree(task)
        plan2, failure2 = preflight_capture_plan(
            task,
            source_files=["TASK.md"],
            authorized_roots=[auth],
            actor=_ACTOR13_FULL,
        )
        assert plan2 is None
        _assert_member13_refusal(failure2, "INPUT_UNREADABLE")
        assert _snapshot_tree(task) == before_denied
    finally:
        (task / "input" / "data.csv").chmod(data_csv_mode)
    assert _snapshot_tree(task) == before


def test_leaf13_missing_input_dir_yields_empty_inventory_present_false(
    tmp_path,
):
    auth = tmp_path / "auth"
    task = auth / "task"
    task.mkdir(parents=True)
    (task / "TASK.md").write_text("task", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert failure is None
    assert plan is not None
    assert plan["input_present"] is False
    assert plan["input_inventory"] == {
        "retained_in_place": True,
        "no_input_content_copied": True,
        "lstat_entries": [],
    }


def test_leaf13_input_dir_honors_custom_name_and_digests_off(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "sources").mkdir()
    (task / "sources" / "a.txt").write_text("a", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        input_dir="sources",
        input_digests=False,
        actor=_ACTOR13_FULL,
    )
    assert failure is None
    assert plan is not None
    assert plan["input_present"] is True
    entry = plan["input_inventory"]["lstat_entries"][0]
    assert entry["path"] == "sources/a.txt"
    assert "digest" not in entry
    assert entry["digest_allowed"] is False


def test_leaf13_input_dir_reserved_area_refuses(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        input_dir="upgrade-source",
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PREFLIGHT_PLAN_INCONSISTENT")


def test_leaf13_input_dir_escape_refuses_path_escape(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        authorized_roots=[auth],
        input_dir="../outside",
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PATH_ESCAPE")
    assert failure["context"]["input_dir"] == "../outside"


def test_leaf13_excluded_path_escape_refuses_path_escape(tmp_path):
    task, auth = _task13(tmp_path)
    plan, failure = preflight_capture_plan(
        task,
        source_files=["TASK.md"],
        excluded_paths=["../escape"],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert plan is None
    _assert_plan13_refusal(failure, "PATH_ESCAPE")
    assert failure["context"]["path"] == "../escape"


def test_leaf13_reason_code_family_is_closed():
    assert legacy_upgrade._PREFLIGHT_FAILURE_CODES == frozenset(
        {
            "PREFLIGHT_ACTOR_INCOMPLETE",
            "PREFLIGHT_PLAN_INCONSISTENT",
            "PREFLIGHT_STORED_PATH_COLLISION",
        }
    )
    assert legacy_upgrade.PREFLIGHT_ACTOR_INCOMPLETE == (
        "PREFLIGHT_ACTOR_INCOMPLETE"
    )
    assert legacy_upgrade.PREFLIGHT_PLAN_INCONSISTENT == (
        "PREFLIGHT_PLAN_INCONSISTENT"
    )
    assert legacy_upgrade.PREFLIGHT_STORED_PATH_COLLISION == (
        "PREFLIGHT_STORED_PATH_COLLISION"
    )
    # Record-data reason codes stay in the Step 01 closed set.
    assert legacy_upgrade._EXCLUDED_REASON_CODES == frozenset(
        {"UNREFERENCED", "SECRET_REDACTED"}
    )
    assert (
        legacy_upgrade.UNREFERENCED
        not in legacy_upgrade._PREFLIGHT_FAILURE_CODES
    )


def test_leaf13_member_codes_are_never_translated():
    """Preflight composes; it never rewrites a member leaf's code."""
    member_codes = {
        "ROOT_MISSING",
        "ROOT_UNREADABLE",
        "ROOT_IS_SYMLINK",
        "ROOT_NOT_DIRECTORY",
        "ROOT_SYMLINK_ANCESTOR",
        "ROOT_AUTHORIZATION_MISSING",
        "ROOT_OUTSIDE_AUTHORIZED",
        "INVALID_SOURCE_SPEC",
        "PATH_ESCAPE",
        "SECRET_REDACTED",
        "INPUT_UNREADABLE",
        "SOURCE_MISSING",
        "SOURCE_UNREADABLE",
        "SOURCE_NOT_REGULAR",
        "SOURCE_SYMLINK_ANCESTOR",
    }
    assert not (member_codes & _PLAN13_CODES)


def test_leaf13_module_key_set_constants_match_contracts():
    assert legacy_upgrade._PLAN_KEYS == _PLAN13_KEYS
    assert legacy_upgrade._ROUTED_ITEM_KEYS == frozenset(("spec", "kind"))
    assert legacy_upgrade._EXCLUDED_RECORD_KEYS == frozenset(
        ("path", "reason_code", "marker")
    )


def test_leaf13_only_one_public_function_added():
    """Leaf 13 adds exactly preflight_capture_plan as its public unit."""
    public = {
        name
        for name in dir(legacy_upgrade)
        if not name.startswith("_")
        and callable(getattr(legacy_upgrade, name))
        and getattr(legacy_upgrade, name).__module__
        == legacy_upgrade.__name__
    }
    expected = {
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
        "readback_source_snapshot",
        "capture_source_snapshot",
    }
    assert public == expected


def test_leaf13_stored_tails_match_leaf08_envelope_convention(tmp_path):
    task, auth = _task13(tmp_path)
    (task / "output").mkdir()
    (task / "output" / "manifest.json").write_text("{}", encoding="utf-8")
    plan, failure = preflight_capture_plan(
        task,
        source_files=[
            "TASK.md",
            {"path": "output/manifest.json", "category": "output-manifest"},
        ],
        authorized_roots=[auth],
        actor=_ACTOR13_FULL,
    )
    assert failure is None
    assert plan is not None
    assert plan["stored_tails"] == {
        "task-documents/TASK.md": "TASK.md",
        "output-manifests/manifest.json": "output/manifest.json",
    }
    # Each stored tail maps to exactly one original path.
    assert len(plan["stored_tails"]) == len(plan["specs"])
    assert set(plan["stored_tails"].values()) == {
        spec["path"] for spec in plan["specs"]
    }


# Leaf 15 — readback_source_snapshot

readback_source_snapshot = legacy_upgrade.readback_source_snapshot

_GENERATION_REL_15 = "upgrade-source/20261202-150000"
_INPUT_REL_15 = "input"


def _digest_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _assert_readback_failure(failure, predicate: str | None = None) -> dict:
    """One closed READBACK_MISMATCH failure naming the failing predicate."""
    assert isinstance(failure, dict)
    assert set(failure) == {"code", "message", "context"}
    assert failure["code"] == "READBACK_MISMATCH"
    assert isinstance(failure["message"], str) and failure["message"]
    assert isinstance(failure["context"], dict)
    if predicate is not None:
        assert failure["context"]["failing_predicate"] == predicate
        assert predicate in failure["message"]
    else:
        assert failure["context"]["failing_predicate"] is None
    # Read-only leaf: no failure may ever claim a write.
    assert failure["context"]["write_set"] == []
    return failure


def _fixture15(tmp_path: Path) -> tuple[Path, dict[str, Any], dict[str, Path]]:
    """Build one complete untampered snapshot fixture and its facts.

    Uses the real Leaf 05/08/09/10/11/12 primitives so the facts carry
    real bytes, real digests, and the exact closed record shapes Leaf
    14 will one day assemble.  Returns ``(root, facts, objects)`` where
    ``objects`` maps a few interesting paths for tampering in tests.
    """
    root = tmp_path
    (root / _GENERATION_REL_15).mkdir(parents=True)
    generation_rel = _GENERATION_REL_15

    # Two regular sources (one nested) and one source symlink.
    (root / "TASK.md").write_text("task body", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "brief.md").write_text("brief body", encoding="utf-8")
    (root / "evidence").mkdir()
    os.symlink("../TASK.md", root / "evidence" / "link.md")
    # Input directory present in place.
    (root / _INPUT_REL_15).mkdir()
    (root / _INPUT_REL_15 / "data.csv").write_text("a,b\n", encoding="utf-8")

    captured_files = []
    file_entries = []
    bindings = []
    for index, (rel, category) in enumerate(
        [("TASK.md", "task-document"), ("docs/brief.md", "step-brief")],
        start=1,
    ):
        spec = {
            "path": rel,
            "category": category,
            "reason": None,
            "secret_like": None,
        }
        captured, failure = capture_regular_source_file(
            root, spec, generation_rel
        )
        assert failure is None and captured is not None
        entry, binding = build_regular_manifest_entry(
            captured, "sm-00000001", index
        )
        assert entry is not None and binding is not None
        captured_files.append(captured)
        file_entries.append(entry)
        bindings.append(binding)

    relocated_links = []
    symlink_entries = []
    next_index = len(captured_files)
    for offset, rel in enumerate(["evidence/link.md"]):
        index = next_index + offset + 1
        spec = {
            "path": rel,
            "category": "task-document",
            "reason": None,
            "secret_like": None,
        }
        link, failure = relocate_source_symlink(root, spec, generation_rel)
        assert failure is None and link is not None
        entry, binding = build_symlink_manifest_entry(
            link, "sm-00000001", index
        )
        assert entry is not None and binding is not None
        relocated_links.append(link)
        symlink_entries.append(entry)
        bindings.append(binding)

    manifest = {
        "manifest_id": "sm-00000001",
        "schema": "task-framework/legacy-upgrade-source-manifest",
        "schema_version": 2,
        "capture": {"readback": {}},
        "files": file_entries,
        "symlinks": symlink_entries,
    }
    path_map = {
        "path_map_id": "pm-00000001",
        "schema": "task-framework/legacy-upgrade-path-map",
        "schema_version": 2,
        "bindings": bindings,
    }
    result, failure = serialize_manifest_and_path_map(
        manifest, path_map, root, generation_rel
    )
    assert failure is None and result is not None

    facts: dict[str, Any] = {
        "generation_rel": generation_rel,
        "manifest": {
            "relative_path": f"{generation_rel}/source-manifest.json",
            "digest": result["manifest"]["digest"],
            "record": manifest,
        },
        "path_map": {
            "relative_path": f"{generation_rel}/path-map.json",
            "digest": result["path_map"]["digest"],
            "record": path_map,
        },
        "captured_files": captured_files,
        "relocated_links": relocated_links,
        "manifest_file_entries": file_entries,
        "manifest_symlink_entries": symlink_entries,
        "path_map_bindings": bindings,
        "input_rel": _INPUT_REL_15,
        "input_present": True,
    }
    objects = {
        "manifest": root / generation_rel / "source-manifest.json",
        "path_map": root / generation_rel / "path-map.json",
        "stored_file": root / captured_files[0]["stored_rel"],
        "stored_link": root / relocated_links[0]["stored_rel"],
        "source_file": root / "TASK.md",
        "source_link": root / "evidence" / "link.md",
        "input": root / _INPUT_REL_15,
    }
    return root, facts, objects


def test_leaf15_all_predicates_true_on_untampered_snapshot(tmp_path):
    root, facts, _objects = _fixture15(tmp_path)
    report, failure = readback_source_snapshot(root, facts)
    assert failure is None
    assert report is not None
    assert set(report) == set(legacy_upgrade._READBACK_PREDICATE_KEYS)
    assert report["ok"] is True
    for key in set(report) - {"ok"}:
        assert report[key] is True, key


def test_leaf15_tampered_stored_file_fails_captured_files(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    objects["stored_file"].write_bytes(b"tampered bytes")
    before = _snapshot_tree(root)
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    failure = _assert_readback_failure(failure, "captured_files_verified")
    assert "stored_sha256" in failure["context"]
    # The tampered evidence is left in place, never repaired.
    assert _snapshot_tree(root) == before


def test_leaf15_modified_original_source_fails_source_unchanged(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    objects["source_file"].write_text("mutated after capture", encoding="utf-8")
    before = _snapshot_tree(root)
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    failure = _assert_readback_failure(failure, "source_files_unchanged")
    assert failure["context"]["readback_sha256"] != (
        failure["context"]["recorded_sha256"]
    )
    assert _snapshot_tree(root) == before


def test_leaf15_tampered_manifest_bytes_fail_manifest_digest(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    objects["manifest"].write_bytes(b'{"tampered": true}')
    before = _snapshot_tree(root)
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    _assert_readback_failure(failure, "manifest_digest_verified")
    assert _snapshot_tree(root) == before


def test_leaf15_changed_manifest_json_fails_roundtrip(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    # Same digest contract impossible: rewrite the record mapping with a
    # semantic change and re-serialize so only the JSON content differs.
    changed = dict(facts["manifest"]["record"])
    changed["schema_version"] = 99
    tampered_bytes = json.dumps(
        changed, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    objects["manifest"].write_bytes(tampered_bytes)
    facts["manifest"]["digest"] = _digest_bytes(tampered_bytes)
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    _assert_readback_failure(failure, "manifest_roundtrip_verified")


def test_leaf15_tampered_path_map_digest_fails_path_map(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    facts["path_map"]["digest"] = "0" * 64
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    _assert_readback_failure(failure, "path_map_digest_verified")


def test_leaf15_changed_path_map_json_fails_roundtrip(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    changed = dict(facts["path_map"]["record"])
    changed["schema_version"] = 99
    tampered_bytes = json.dumps(
        changed, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    objects["path_map"].write_bytes(tampered_bytes)
    facts["path_map"]["digest"] = _digest_bytes(tampered_bytes)
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    _assert_readback_failure(failure, "path_map_roundtrip_verified")


def test_leaf15_missing_binding_fails_path_map_coherent(tmp_path):
    root, facts, _objects = _fixture15(tmp_path)
    # Remove one binding id so a manifest entry's binding no longer
    # resolves to exactly one binding.
    facts["path_map_bindings"] = [
        b for b in facts["path_map_bindings"]
        if b["binding_id"] != facts["manifest_file_entries"][0]["path_map_binding"]
    ]
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    _assert_readback_failure(failure, "path_map_coherent")


def test_leaf15_stored_link_text_mismatch_fails_symlink_objects(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    # Replace the stored link object with one pointing elsewhere.  The
    # original on-disk object is replaced by the test itself (a write
    # the leaf must never perform) to simulate tampering.
    stored = objects["stored_link"]
    stored.unlink()
    os.symlink("elsewhere.md", stored)
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    failure = _assert_readback_failure(failure, "symlink_objects_verified")
    assert failure["context"]["readback_link_text"] == "elsewhere.md"


def test_leaf15_source_link_text_mutation_fails_source_unchanged(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    source = objects["source_link"]
    source.unlink()
    os.symlink("../docs/brief.md", source)
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    failure = _assert_readback_failure(failure, "source_files_unchanged")
    assert failure["context"]["readback_link_text"] == "../docs/brief.md"


def test_leaf15_removed_input_fails_input_retained(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    for child in objects["input"].iterdir():
        child.unlink()
    objects["input"].rmdir()
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    _assert_readback_failure(failure, "input_retained_in_place")


def test_leaf15_absent_input_when_facts_say_absent_is_true(tmp_path):
    root, facts, _objects = _fixture15(tmp_path)
    # No input-retention expectation exists when the facts state no
    # input was present, even though an input directory physically
    # exists (the predicate must rely on the facts, never on guessing).
    facts["input_present"] = False
    report, failure = readback_source_snapshot(root, facts)
    assert failure is None
    assert report is not None
    assert report["input_retained_in_place"] is True
    assert report["ok"] is True


@pytest.mark.parametrize(
    "mutate",
    [
        lambda f: f.pop("input_present"),
        lambda f: f.update({"unexpected": 1}),
        lambda f: f.update({"input_present": "yes"}),
        lambda f: f.update({"generation_rel": "/absolute"}),
        lambda f: f.update({"input_rel": "../escape"}),
        lambda f: f.update({"captured_files": "TASK.md"}),
        lambda f: f["manifest"].update({"digest": "not-a-digest"}),
        lambda f: f["manifest"].update({"record": []}),
        lambda f: f["path_map"].update({"relative_path": "a/../b"}),
    ],
)
def test_leaf15_malformed_facts_refuse_before_filesystem(tmp_path, mutate):
    root, facts, _objects = _fixture15(tmp_path)
    mutate(facts)
    report, failure = readback_source_snapshot(root, facts)
    assert report is None
    _assert_readback_failure(failure, None)


def test_leaf15_non_mapping_facts_and_unusable_root_refuse(tmp_path):
    root, _facts, _objects = _fixture15(tmp_path)
    report, failure = readback_source_snapshot(root, [])
    assert report is None
    _assert_readback_failure(failure, None)
    report, failure = readback_source_snapshot(None, {"x": 1})
    assert report is None
    _assert_readback_failure(failure, None)


def test_leaf15_target_is_never_followed_or_inspected(tmp_path, monkeypatch):
    root, facts, objects = _fixture15(tmp_path)
    calls = _watch_target_inspection(monkeypatch)
    report, failure = readback_source_snapshot(root, facts)
    assert failure is None
    assert report is not None and report["ok"] is True
    # No target-resolution of any kind.
    assert calls["resolve"] == []
    assert calls["realpath"] == []
    assert calls["getcwd"] == []
    assert calls["stat"] == []
    # os.stat is never called; only lstat/readlink/open on objects.
    stored_link = os.fspath(objects["stored_link"])
    source_link = os.fspath(objects["source_link"])
    for path in calls["open"]:
        assert Path(path).name not in ("TASK.md",) or path not in (
            stored_link,
            source_link,
        )


def test_leaf15_no_write_capable_operation_for_success_or_failure(
    tmp_path, monkeypatch
):
    root, facts, objects = _fixture15(tmp_path)
    calls = _watch_write_capable(monkeypatch)
    before = _snapshot_tree(root)
    report, failure = readback_source_snapshot(root, facts)
    assert failure is None
    assert report is not None and report["ok"] is True
    assert calls == []
    # A failing readback is equally write-free: one narrow monkeypatch
    # makes the stored file unreadable without touching the filesystem.
    stored = os.fspath(objects["stored_file"])
    real_open = os.open

    def denying_open(path, flags, *args, **kwargs):
        if os.fspath(path) == stored:
            raise PermissionError(errno.EACCES, "Permission denied", stored)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", denying_open)
    report2, failure2 = readback_source_snapshot(root, facts)
    assert report2 is None
    failure2 = _assert_readback_failure(failure2, "captured_files_verified")
    assert "Permission denied" in failure2["context"]["reason"]
    assert calls == []
    monkeypatch.setattr(os, "open", real_open)
    assert _snapshot_tree(root) == before


def test_leaf15_input_facts_are_not_mutated(tmp_path):
    root, facts, _objects = _fixture15(tmp_path)
    frozen = json.loads(json.dumps(facts, default=str))
    report, failure = readback_source_snapshot(root, facts)
    assert failure is None
    assert report is not None
    after = json.loads(json.dumps(facts, default=str))
    assert after == frozen
    # A refusal must not mutate the facts either.
    tampered = dict(facts)
    tampered["path_map"] = dict(facts["path_map"])
    tampered["path_map"]["digest"] = "0" * 64
    frozen_tampered = json.loads(json.dumps(tampered, default=str))
    report2, failure2 = readback_source_snapshot(root, tampered)
    assert report2 is None
    assert json.loads(json.dumps(tampered, default=str)) == frozen_tampered


def test_leaf15_filesystem_unchanged_for_success_and_failure(tmp_path):
    root, facts, objects = _fixture15(tmp_path)
    before = _snapshot_tree(root)
    report, failure = readback_source_snapshot(root, facts)
    assert failure is None
    assert _snapshot_tree(root) == before
    objects["stored_file"].write_bytes(b"tampered")
    tampered_state = _snapshot_tree(root)
    report2, failure2 = readback_source_snapshot(root, facts)
    assert report2 is None
    _assert_readback_failure(failure2, "captured_files_verified")
    assert _snapshot_tree(root) == tampered_state


def test_leaf15_reason_code_family_is_closed():
    assert legacy_upgrade.READBACK_MISMATCH == "READBACK_MISMATCH"
    assert legacy_upgrade._READBACK_FAILURE_CODES == frozenset(
        {"READBACK_MISMATCH"}
    )
    assert legacy_upgrade._READBACK_PREDICATE_KEYS == (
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
    assert legacy_upgrade._SNAPSHOT_FACTS_KEYS == frozenset(
        {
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
        }
    )


def test_leaf15_empty_snapshot_with_absent_input_is_ok(tmp_path):
    """A zero-object snapshot with no input present verifies cleanly."""
    root = tmp_path
    generation_rel = _GENERATION_REL_15
    (root / generation_rel).mkdir(parents=True)
    manifest = {
        "manifest_id": "sm-00000002",
        "schema": "task-framework/legacy-upgrade-source-manifest",
        "schema_version": 2,
        "capture": {"readback": {}},
        "files": [],
        "symlinks": [],
    }
    path_map = {
        "path_map_id": "pm-00000002",
        "schema": "task-framework/legacy-upgrade-path-map",
        "schema_version": 2,
        "bindings": [],
    }
    result, failure = serialize_manifest_and_path_map(
        manifest, path_map, root, generation_rel
    )
    assert failure is None and result is not None
    facts: dict[str, Any] = {
        "generation_rel": generation_rel,
        "manifest": {
            "relative_path": f"{generation_rel}/source-manifest.json",
            "digest": result["manifest"]["digest"],
            "record": manifest,
        },
        "path_map": {
            "relative_path": f"{generation_rel}/path-map.json",
            "digest": result["path_map"]["digest"],
            "record": path_map,
        },
        "captured_files": [],
        "relocated_links": [],
        "manifest_file_entries": [],
        "manifest_symlink_entries": [],
        "path_map_bindings": [],
        "input_rel": _INPUT_REL_15,
        "input_present": False,
    }
    report, failure = readback_source_snapshot(root, facts)
    assert failure is None
    assert report is not None
    assert report["ok"] is True
    assert report["input_retained_in_place"] is True


def test_leaf15_stored_file_replaced_by_symlink_refuses(tmp_path):
    """A stored regular file swapped for a symlink never gets followed."""
    root, facts, objects = _fixture15(tmp_path)
    stored = objects["stored_file"]
    real_bytes = stored.read_bytes()
    stored.unlink()
    os.symlink(objects["source_file"], stored)
    try:
        report, failure = readback_source_snapshot(root, facts)
        assert report is None
        failure = _assert_readback_failure(
            failure, "captured_files_verified"
        )
        assert "not a regular file" in failure["context"]["reason"]
    finally:
        stored.unlink()
        stored.write_bytes(real_bytes)


def test_leaf15_only_one_public_function_added():
    """Leaf 15 adds exactly readback_source_snapshot as its public unit."""
    public = {
        name
        for name in dir(legacy_upgrade)
        if not name.startswith("_")
        and callable(getattr(legacy_upgrade, name))
        and getattr(legacy_upgrade, name).__module__
        == legacy_upgrade.__name__
    }
    expected = {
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
        "readback_source_snapshot",
        "capture_source_snapshot",
    }
    assert public == expected


# Leaf 14 — capture_source_snapshot

capture_source_snapshot = legacy_upgrade.capture_source_snapshot

_RESULT14_KEYS = (
    "schema",
    "version",
    "ok",
    "code",
    "error_code",
    "message",
    "mutation_applied",
    "exit_code",
    "write_set",
)

_ACTOR14_FULL = dict(_ACTOR13_FULL)

_MOMENT14 = datetime(2026, 12, 2, 2, 40, 13, tzinfo=timezone.utc)
_DISCOVERED14 = datetime(2026, 12, 2, 2, 40, 10, tzinfo=timezone.utc)

_TASK14_ROOT_ENTRIES = {
    "TASK.md",
    "docs",
    "evidence",
    "input",
    "upgrade-source",
}


def _task14(tmp_path: Path) -> tuple[Path, Path]:
    """One authorized task root with regular, symlink, and input fixtures."""
    auth = tmp_path / "auth"
    task = auth / "task"
    (task / "docs").mkdir(parents=True)
    (task / "TASK.md").write_text("task body", encoding="utf-8")
    (task / "docs" / "brief.md").write_text("brief body", encoding="utf-8")
    (task / "evidence").mkdir()
    os.symlink("../TASK.md", task / "evidence" / "link.md")
    inp = task / "input"
    inp.mkdir()
    (inp / "data.csv").write_text("a,b\n", encoding="utf-8")
    (inp / "token.txt").write_text("secret-value", encoding="utf-8")
    return task, auth


def _sources14() -> list[Any]:
    return [
        "TASK.md",
        {"path": "docs/brief.md", "category": "step-brief"},
        {"path": "evidence/link.md", "category": "completion-claim"},
    ]


def _capture14(task: Path, auth: Path, **overrides: Any) -> dict[str, Any]:
    """Run one capture with the section's standard happy-path arguments."""
    kwargs: dict[str, Any] = {
        "source_files": _sources14(),
        "excluded_paths": ["cache/tmp-01", "old.env"],
        "task_id": "20260801-120000.report-d4e5f6",
        "task_name": "report",
        "authorized_roots": [auth],
        "actor": _ACTOR14_FULL,
        "captured_at": _MOMENT14,
        "discovered_at": _DISCOVERED14,
    }
    kwargs.update(overrides)
    return capture_source_snapshot(task, **kwargs)


def _assert_success14(result: dict[str, Any]) -> None:
    assert result["ok"] is True
    assert result["code"] == "SOURCE_CAPTURED"
    assert result["mutation_applied"] is True
    assert result["exit_code"] == 0
    assert result["schema"] == "legacy-upgrade-source-capture-result"
    assert result["version"] == "v1"
    for key in (
        "generation",
        "manifest",
        "path_map",
        "input_inventory",
        "captured_entries",
        "symlink_entries",
        "excluded",
        "readback",
        "actor",
        "write_set",
    ):
        assert key in result, key


def _assert_aborted14(result: dict[str, Any]) -> dict[str, Any]:
    """One closed SOURCE_CAPTURE_ABORTED refusal with preservation facts."""
    for key in _RESULT14_KEYS:
        assert key in result, key
    assert result["ok"] is False
    assert result["code"] == "SOURCE_CAPTURE_ABORTED"
    assert result["error_code"] == "SOURCE_CAPTURE_ABORTED"
    assert result["mutation_applied"] is False
    assert result["exit_code"] == 1
    assert isinstance(result["message"], str) and result["message"]
    assert isinstance(result["write_set"], list)
    preserved = result["generation_preserved"]
    assert set(preserved) == {"generation_id", "directory", "path"}
    assert preserved["directory"].startswith("upgrade-source/")
    return result


def _tree14(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*")}


def test_leaf14_end_to_end_happy_path(tmp_path):
    task, auth = _task14(tmp_path)
    result = _capture14(task, auth)
    _assert_success14(result)
    # Ordered write set: two regular writes, one symlink relocation,
    # then the manifest and path map (Leaf 10's deterministic order).
    generation_rel = result["generation"]["directory"]
    assert result["write_set"] == [
        f"{generation_rel}/task-documents/TASK.md",
        f"{generation_rel}/step-briefs/brief.md",
        f"{generation_rel}/completion-claims/link.md",
        f"{generation_rel}/source-manifest.json",
        f"{generation_rel}/path-map.json",
    ]
    # Final readback: every predicate true, success gated on ok.
    for key, value in result["readback"].items():
        assert value is True, key
    assert result["readback"]["ok"] is True
    # Dense indexes and coherent bindings.  The manifest id is the
    # deterministic sm-<8hex> of "<abs_root>|<generation_id>".
    manifest_id = "sm-" + hashlib.sha256(
        f"{Path(os.path.abspath(task))}|20261202-024013".encode("utf-8")
    ).hexdigest()[:8]
    assert [e["entry_id"] for e in result["captured_entries"]] == [
        f"{manifest_id}-f001",
        f"{manifest_id}-f002",
    ]
    assert [e["entry_id"] for e in result["symlink_entries"]] == [
        f"{manifest_id}-s003"
    ]
    manifest = json.loads(
        (task / generation_rel / "source-manifest.json").read_bytes()
    )
    path_map = json.loads(
        (task / generation_rel / "path-map.json").read_bytes()
    )
    assert manifest["manifest_id"] == manifest_id
    assert [b["binding_id"] for b in path_map["bindings"]] == [
        "pm-001",
        "pm-002",
        "pm-003",
    ]
    for entry in result["captured_entries"]:
        matches = [
            b
            for b in path_map["bindings"]
            if b["binding_id"] == entry["path_map_binding"]
        ]
        assert len(matches) == 1
        assert matches[0]["stored_relative_path"] == (
            entry["stored_relative_path"]
        )
    for entry in result["symlink_entries"]:
        matches = [
            b
            for b in path_map["bindings"]
            if b["binding_id"] == entry["path_map_binding"]
        ]
        assert len(matches) == 1
        assert matches[0]["stored_relative_path"] == (
            entry["stored_relative_path"]
        )
    # Manifest bytes: canonical digest and round-trip.
    manifest_bytes = (task / generation_rel / "source-manifest.json").read_bytes()
    assert hashlib.sha256(manifest_bytes).hexdigest() == (
        result["manifest"]["digest"]
    )
    assert json.loads(manifest_bytes) == manifest
    # Manifest facts: moment, actor, source metadata, input inventory.
    assert manifest["generation"]["generation_id"] == (
        result["generation"]["generation_id"]
    )
    assert manifest["generation"]["captured_at"] == (
        _MOMENT14.isoformat()
    )
    assert manifest["source_task"]["task_id"] == (
        "20260801-120000.report-d4e5f6"
    )
    assert manifest["source_task"]["task_name"] == "report"
    assert manifest["source_task"]["format"] == "legacy"
    assert manifest["source_task"]["discovered_at"] == (
        _DISCOVERED14.isoformat()
    )
    assert manifest["capture"]["actor"] == dict(_ACTOR14_FULL)
    assert manifest["capture"]["readback"]["manifest_readback_ok"] is True
    assert manifest["input_inventory"]["lstat_entries"] == (
        result["input_inventory"]["lstat_entries"]
    )
    # Excluded records: caller-declared, verbatim.
    assert result["excluded"] == [
        {"path": "cache/tmp-01", "reason_code": "UNREFERENCED", "marker": None},
        {"path": "old.env", "reason_code": "SECRET_REDACTED", "marker": "[REDACTED]"},
    ]
    assert manifest["excluded"] == result["excluded"]
    # Actor propagated consistently.
    assert result["actor"] == dict(_ACTOR14_FULL)


def test_leaf14_pregeneration_refusal_leaves_no_envelope(tmp_path):
    task, auth = _task14(tmp_path)
    before = _tree14(task)
    # Root outside the authorized roots: a member refusal that must
    # propagate verbatim with an empty write set.
    result = capture_source_snapshot(
        task,
        source_files=_sources14(),
        authorized_roots=[tmp_path / "elsewhere"],
        actor=_ACTOR14_FULL,
    )
    assert result["ok"] is False
    assert result["code"] == "ROOT_AUTHORIZATION_MISSING"
    assert result["write_set"] == []
    assert "generation_preserved" not in result
    assert _tree14(task) == before
    assert not (task / "upgrade-source").exists()


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        # Member-leaf refusal: secret-like active source (Leaf 04).
        (
            {"source_files": ["token.env"], "excluded_paths": []},
            "SECRET_REDACTED",
        ),
        # Preflight-owned refusal: incomplete actor identity (Leaf 13).
        ({"actor": {"session_id": "only"}}, "PREFLIGHT_ACTOR_INCOMPLETE"),
        # Preflight-owned refusal: duplicate stored tail (Leaf 13).
        (
            {
                "source_files": ["TASK.md", "docs/TASK.md"],
                "excluded_paths": [],
            },
            "PREFLIGHT_STORED_PATH_COLLISION",
        ),
        # Member-leaf refusal: missing source (Leaf 07).
        ({"source_files": ["missing.md"], "excluded_paths": []}, "SOURCE_MISSING"),
        # Preflight-owned refusal: excluded = active overlap.
        (
            {"excluded_paths": ["TASK.md", "cache/tmp-01"]},
            "PREFLIGHT_PLAN_INCONSISTENT",
        ),
    ],
)
def test_leaf14_pregeneration_refusals_propagate_verbatim(
    tmp_path, kwargs, code
):
    task, auth = _task14(tmp_path)
    (task / "docs" / "TASK.md").write_text("also task", encoding="utf-8")
    result = _capture14(task, auth, **kwargs)
    assert result["ok"] is False
    assert result["code"] == code
    assert result["error_code"] == code
    assert result["write_set"] == []
    assert result["mutation_applied"] is False
    assert result["exit_code"] == 1
    assert "generation_preserved" not in result
    assert not (task / "upgrade-source").exists()
    assert (task / "TASK.md").read_text(encoding="utf-8") == "task body"


def test_leaf14_generation_allocation_failure_uses_leaf05_semantics(
    tmp_path, monkeypatch
):
    task, auth = _task14(tmp_path)
    # A narrow monkeypatch on Leaf 05's allocation: the allocation
    # leaf's established refusal semantics (code verbatim, empty write
    # set, no partial generation) without touching the filesystem.
    real_allocate = legacy_upgrade.allocate_generation_directory

    def refusing(abs_root, moment):
        return None, legacy_upgrade._failure(
            "GENERATION_CREATE_FAILED", "simulated allocation refusal", {}
        )

    monkeypatch.setattr(
        legacy_upgrade, "allocate_generation_directory", refusing
    )
    result = _capture14(task, auth)
    monkeypatch.setattr(
        legacy_upgrade, "allocate_generation_directory", real_allocate
    )
    assert result["ok"] is False
    assert result["code"] == "GENERATION_CREATE_FAILED"
    assert result["write_set"] == []
    assert "generation_preserved" not in result
    assert not (task / "upgrade-source").exists()
    assert real_allocate is legacy_upgrade.allocate_generation_directory


def test_leaf14_midwrite_regular_failure_preserves_generation(tmp_path):
    task, auth = _task14(tmp_path)
    real_capture = legacy_upgrade.capture_regular_source_file
    calls = {"count": 0}

    def failing_second(abs_root, spec, generation_rel):
        calls["count"] += 1
        if calls["count"] == 2:
            return None, legacy_upgrade._failure(
                "CAPTURE_WRITE_FAILED",
                "simulated mid-write failure",
                {"path": spec["path"], "write_set": []},
            )
        return real_capture(abs_root, spec, generation_rel)

    legacy_upgrade.capture_regular_source_file = failing_second
    try:
        result = _capture14(task, auth)
    finally:
        legacy_upgrade.capture_regular_source_file = real_capture
    _assert_aborted14(result)
    generation_rel = result["generation_preserved"]["directory"]
    # Exact ordered write set: only the first capture's stored file.
    assert result["write_set"] == [
        f"{generation_rel}/task-documents/TASK.md"
    ]
    # The generation envelope and the partial stored object survive.
    assert (task / generation_rel).is_dir()
    assert (task / generation_rel / "task-documents" / "TASK.md").is_file()
    # No manifest, path map, or other object was written.
    assert not (task / generation_rel / "source-manifest.json").exists()
    assert not (task / generation_rel / "path-map.json").exists()
    # Sources are untouched.
    assert (task / "TASK.md").read_text(encoding="utf-8") == "task body"
    assert (task / "docs" / "brief.md").read_text(encoding="utf-8") == (
        "brief body"
    )


def test_leaf14_midwrite_symlink_failure_preserves_generation_and_link(
    tmp_path,
):
    task, auth = _task14(tmp_path)
    real_relocate = legacy_upgrade.relocate_source_symlink

    def refusing(abs_root, spec, generation_rel):
        return None, legacy_upgrade._failure(
            "SYMLINK_REFUSED",
            "simulated symlink refusal",
            {"path": spec["path"], "write_set": []},
        )

    legacy_upgrade.relocate_source_symlink = refusing
    try:
        result = _capture14(task, auth)
    finally:
        legacy_upgrade.relocate_source_symlink = real_relocate
    _assert_aborted14(result)
    generation_rel = result["generation_preserved"]["directory"]
    # Both regular captures completed before the symlink refusal.
    assert result["write_set"] == [
        f"{generation_rel}/task-documents/TASK.md",
        f"{generation_rel}/step-briefs/brief.md",
    ]
    # The source symlink object is preserved unchanged.
    assert os.path.islink(task / "evidence" / "link.md")
    assert os.readlink(task / "evidence" / "link.md") == "../TASK.md"
    # No serialization happened.
    assert not (task / generation_rel / "source-manifest.json").exists()


def test_leaf14_serialization_failure_preserves_generation(tmp_path):
    task, auth = _task14(tmp_path)
    real_serialize = legacy_upgrade.serialize_manifest_and_path_map

    def refusing(manifest, path_map, abs_root, generation_rel):
        return None, legacy_upgrade._failure(
            "SERIALIZE_WRITE_FAILED",
            "simulated serialization failure",
            {"write_set": []},
        )

    legacy_upgrade.serialize_manifest_and_path_map = refusing
    try:
        result = _capture14(task, auth)
    finally:
        legacy_upgrade.serialize_manifest_and_path_map = real_serialize
    _assert_aborted14(result)
    generation_rel = result["generation_preserved"]["directory"]
    # All bounded writes happened; neither authority file did.
    assert result["write_set"] == [
        f"{generation_rel}/task-documents/TASK.md",
        f"{generation_rel}/step-briefs/brief.md",
        f"{generation_rel}/completion-claims/link.md",
    ]
    assert (task / generation_rel).is_dir()
    assert not (task / generation_rel / "source-manifest.json").exists()
    assert not (task / generation_rel / "path-map.json").exists()


def test_leaf14_entry_construction_failure_preserves_generation(tmp_path):
    task, auth = _task14(tmp_path)
    real_build = legacy_upgrade.build_regular_manifest_entry

    def refusing(captured, manifest_id, index):
        return None, legacy_upgrade._failure(
            "ENTRY_INVALID", "simulated entry refusal", {}
        )

    legacy_upgrade.build_regular_manifest_entry = refusing
    try:
        result = _capture14(task, auth)
    finally:
        legacy_upgrade.build_regular_manifest_entry = real_build
    _assert_aborted14(result)
    generation_rel = result["generation_preserved"]["directory"]
    assert result["write_set"] == [
        f"{generation_rel}/task-documents/TASK.md",
        f"{generation_rel}/step-briefs/brief.md",
        f"{generation_rel}/completion-claims/link.md",
    ]
    assert not (task / generation_rel / "source-manifest.json").exists()


def test_leaf14_readback_mismatch_preserves_generation(tmp_path):
    task, auth = _task14(tmp_path)
    real_readback = legacy_upgrade.readback_source_snapshot

    def failing_predicate(abs_root, facts):
        report, failure = real_readback(abs_root, facts)
        if report is not None:
            report = dict(report)
            report["ok"] = False
            report["captured_files_verified"] = False
        return report, failure

    legacy_upgrade.readback_source_snapshot = failing_predicate
    try:
        result = _capture14(task, auth)
    finally:
        legacy_upgrade.readback_source_snapshot = real_readback
    _assert_aborted14(result)
    generation_rel = result["generation_preserved"]["directory"]
    # The full write set is reported: bounded writes plus authorities.
    assert result["write_set"] == [
        f"{generation_rel}/task-documents/TASK.md",
        f"{generation_rel}/step-briefs/brief.md",
        f"{generation_rel}/completion-claims/link.md",
        f"{generation_rel}/source-manifest.json",
        f"{generation_rel}/path-map.json",
    ]
    # The readback block carries the failing predicate; the manifest
    # and path-map evidence blocks are preserved.
    assert result["readback"]["ok"] is False
    assert result["readback"]["captured_files_verified"] is False
    assert result["manifest"]["digest"] == hashlib.sha256(
        (task / generation_rel / "source-manifest.json").read_bytes()
    ).hexdigest()
    assert result["path_map"]["relative_path"] == (
        f"{generation_rel}/path-map.json"
    )
    # The envelope is fully preserved on disk.
    assert (task / generation_rel / "source-manifest.json").is_file()
    assert (task / generation_rel / "path-map.json").is_file()


def test_leaf14_success_is_gated_on_real_readback_ok(tmp_path, monkeypatch):
    """A readback report with ok False (no exception) still refuses."""
    task, auth = _task14(tmp_path)
    real_readback = legacy_upgrade.readback_source_snapshot
    reports: list[dict[str, Any]] = []

    def recording(abs_root, facts):
        report, failure = real_readback(abs_root, facts)
        reports.append(dict(report) if report is not None else None)
        return report, failure

    monkeypatch.setattr(
        legacy_upgrade, "readback_source_snapshot", recording
    )
    result = _capture14(task, auth)
    _assert_success14(result)
    # Leaf 15 was called exactly once and the success mirrors its ok.
    assert len(reports) == 1
    assert reports[0]["ok"] is True
    assert result["readback"] == reports[0]


def test_leaf14_indexes_are_dense_and_bindings_coherent(tmp_path):
    task, auth = _task14(tmp_path)
    result = _capture14(task, auth)
    _assert_success14(result)
    # Dense 1-based regular indexes.
    manifest_id = "sm-" + hashlib.sha256(
        f"{Path(os.path.abspath(task))}|20261202-024013".encode("utf-8")
    ).hexdigest()[:8]
    file_ids = [e["entry_id"] for e in result["captured_entries"]]
    assert file_ids == [
        f"{manifest_id}-f{index:03d}"
        for index in range(1, len(file_ids) + 1)
    ]
    # Dense 1-based symlink indexes continuing after the files.
    symlink_ids = [e["entry_id"] for e in result["symlink_entries"]]
    assert symlink_ids == [f"{manifest_id}-s003"]
    # The path-map binding ids are dense and 1-based across both.
    path_map = json.loads(
        (task / result["generation"]["directory"] / "path-map.json")
        .read_bytes()
    )
    binding_ids = [b["binding_id"] for b in path_map["bindings"]]
    assert binding_ids == ["pm-001", "pm-002", "pm-003"]
    # Every entry's binding resolves to exactly one coherent binding.
    entries = list(result["captured_entries"]) + list(
        result["symlink_entries"]
    )
    for entry in entries:
        matches = [
            b
            for b in path_map["bindings"]
            if b["binding_id"] == entry["path_map_binding"]
        ]
        assert len(matches) == 1
        binding = matches[0]
        assert binding["stored_relative_path"] == (
            entry["stored_relative_path"]
        )
        assert binding["original_relative_path"] in (
            entry.get("original_relative_path"),
            entry.get("link_object_path"),
        )


def test_leaf14_input_remains_in_place(tmp_path):
    task, auth = _task14(tmp_path)
    result = _capture14(task, auth)
    _assert_success14(result)
    # The input directory and its content are untouched.
    assert (task / "input" / "data.csv").read_text(encoding="utf-8") == (
        "a,b\n"
    )
    assert (task / "input" / "token.txt").read_text(encoding="utf-8") == (
        "secret-value"
    )
    # No input content was copied into the envelope: no stored object
    # carries the input bytes (files only; directories cannot be read).
    generation_rel = result["generation"]["directory"]
    input_bytes = {
        b"secret-value",
        (task / "input" / "data.csv").read_bytes(),
    }
    for path in (task / generation_rel).rglob("*"):
        if path.is_file() and not path.is_symlink():
            assert path.read_bytes() not in input_bytes


def test_leaf14_excluded_records_are_caller_declared_and_verbatim(tmp_path):
    task, auth = _task14(tmp_path)
    result = _capture14(task, auth)
    _assert_success14(result)
    assert result["excluded"] == [
        {
            "path": "cache/tmp-01",
            "reason_code": "UNREFERENCED",
            "marker": None,
        },
        {
            "path": "old.env",
            "reason_code": "SECRET_REDACTED",
            "marker": "[REDACTED]",
        },
    ]
    # The excluded paths never existed on disk: nothing was captured
    # from them and nothing was written for them.
    assert not (task / "cache").exists()
    assert not (task / "old.env").exists()


def test_leaf14_result_is_json_serializable(tmp_path):
    task, auth = _task14(tmp_path)
    result = _capture14(task, auth)
    serialized = json.dumps(result, sort_keys=True, separators=(",", ":"))
    assert json.loads(serialized) == result
    # Failure results are equally JSON-serializable.
    failing = capture_source_snapshot(
        task,
        source_files=_sources14(),
        authorized_roots=[auth],
        actor={"session_id": "only"},
    )
    assert failing["ok"] is False
    assert json.loads(json.dumps(failing, sort_keys=True)) == failing


def test_leaf14_actor_and_moment_propagated_consistently(tmp_path):
    task, auth = _task14(tmp_path)
    result = _capture14(task, auth)
    _assert_success14(result)
    # The moment: one value, propagated to generation id, captured_at,
    # and the manifest's generation block.
    assert result["generation"]["generation_id"] == "20261202-024013"
    assert result["generation"]["captured_at"] == _MOMENT14.isoformat()
    manifest = json.loads(
        (task / result["generation"]["directory"] / "source-manifest.json")
        .read_bytes()
    )
    assert manifest["generation"]["captured_at"] == _MOMENT14.isoformat()
    assert manifest["generation"]["captured_at_timezone"] == "+00:00"
    assert manifest["source_task"]["discovered_at"] == (
        _DISCOVERED14.isoformat()
    )
    # The actor: one complete record propagated verbatim to both the
    # manifest and the result.
    assert result["actor"] == dict(_ACTOR14_FULL)
    assert manifest["capture"]["actor"] == dict(_ACTOR14_FULL)
    # A default actor (no caller-supplied record) is also complete.
    task2, auth2 = _task14(tmp_path / "second")
    result2 = _capture14(task2, auth2, actor=None)
    _assert_success14(result2)
    assert result2["actor"] is not None
    assert result2["actor"]["session_id"]
    assert result2["actor"]["model"]


def test_leaf14_no_forbidden_writes_or_artifacts(tmp_path):
    task, auth = _task14(tmp_path)
    result = _capture14(task, auth)
    _assert_success14(result)
    # Every write stays under the generation envelope.
    assert all(w.startswith("upgrade-source/") for w in result["write_set"])
    forbidden = [
        w
        for w in result["write_set"]
        if any(
            token in w
            for token in (
                "events",
                "receipts",
                "projections",
                "runtime-state",
                "state.yaml",
                "INDEX",
                "metadata",
                "journal",
                "recovery",
                "task-summary",
                "README",
                "subtask-inventory",
            )
        )
    ]
    assert forbidden == []
    # The only new top-level entry in the task root is upgrade-source/.
    top = {p.name for p in task.iterdir()}
    assert top - _TASK14_ROOT_ENTRIES == set()
    # No derived views, journals, or controller artifacts exist anywhere.
    for path in task.rglob("*"):
        assert path.name not in {
            "task-summary.json",
            "README.md",
            "subtask-inventory.json",
        }
    serialized = json.dumps(result, sort_keys=True)
    for term in ('"receipt', '"projection', '"controller', '"journal'):
        assert term not in serialized


def test_leaf14_composes_only_approved_leaves_in_order(
    tmp_path, monkeypatch
):
    """Assert call ordering with spies over the approved primitives."""
    task, auth = _task14(tmp_path)
    order: list[str] = []
    real_preflight = legacy_upgrade.preflight_capture_plan
    real_allocate = legacy_upgrade.allocate_generation_directory
    real_capture = legacy_upgrade.capture_regular_source_file
    real_relocate = legacy_upgrade.relocate_source_symlink
    real_build_file = legacy_upgrade.build_regular_manifest_entry
    real_build_link = legacy_upgrade.build_symlink_manifest_entry
    real_serialize = legacy_upgrade.serialize_manifest_and_path_map
    real_readback = legacy_upgrade.readback_source_snapshot

    def spy_preflight(*args, **kwargs):
        order.append("preflight")
        return real_preflight(*args, **kwargs)

    def spy_allocate(*args, **kwargs):
        order.append("allocate")
        return real_allocate(*args, **kwargs)

    def spy_capture(*args, **kwargs):
        order.append("capture_regular")
        return real_capture(*args, **kwargs)

    def spy_relocate(*args, **kwargs):
        order.append("relocate_symlink")
        return real_relocate(*args, **kwargs)

    def spy_build_file(*args, **kwargs):
        order.append("build_file_entry")
        return real_build_file(*args, **kwargs)

    def spy_build_link(*args, **kwargs):
        order.append("build_symlink_entry")
        return real_build_link(*args, **kwargs)

    def spy_serialize(*args, **kwargs):
        order.append("serialize")
        return real_serialize(*args, **kwargs)

    def spy_readback(*args, **kwargs):
        order.append("readback")
        return real_readback(*args, **kwargs)

    for name, spy in (
        ("preflight_capture_plan", spy_preflight),
        ("allocate_generation_directory", spy_allocate),
        ("capture_regular_source_file", spy_capture),
        ("relocate_source_symlink", spy_relocate),
        ("build_regular_manifest_entry", spy_build_file),
        ("build_symlink_manifest_entry", spy_build_link),
        ("serialize_manifest_and_path_map", spy_serialize),
        ("readback_source_snapshot", spy_readback),
    ):
        monkeypatch.setattr(legacy_upgrade, name, spy)
    result = _capture14(task, auth)
    _assert_success14(result)
    # The mandated order: preflight → allocation → bounded writes (in
    # plan order: regular, regular, symlink) → entries → serialization
    # → readback.  Entry construction interleaves per source kind after
    # every bounded write completes.
    assert order == [
        "preflight",
        "allocate",
        "capture_regular",
        "capture_regular",
        "relocate_symlink",
        "build_file_entry",
        "build_file_entry",
        "build_symlink_entry",
        "serialize",
        "readback",
    ]
    # Each composed leaf is called exactly its mandated number of times.
    assert order.count("preflight") == 1
    assert order.count("allocate") == 1
    assert order.count("serialize") == 1
    assert order.count("readback") == 1


def test_leaf14_deterministic_source_order_preserved(tmp_path):
    task, auth = _task14(tmp_path)
    result = _capture14(task, auth)
    _assert_success14(result)
    assert [e["original_relative_path"] for e in result["captured_entries"]] == [
        "TASK.md",
        "docs/brief.md",
    ]
    assert [e["link_object_path"] for e in result["symlink_entries"]] == [
        "evidence/link.md"
    ]
    # The manifest preserves the same deterministic order.
    manifest = json.loads(
        (task / result["generation"]["directory"] / "source-manifest.json")
        .read_bytes()
    )
    assert [e["original_relative_path"] for e in manifest["files"]] == [
        "TASK.md",
        "docs/brief.md",
    ]
    assert [e["link_object_path"] for e in manifest["symlinks"]] == [
        "evidence/link.md"
    ]


def test_leaf14_second_capture_is_append_only_new_generation(tmp_path):
    task, auth = _task14(tmp_path)
    first = _capture14(task, auth)
    _assert_success14(first)
    before = _snapshot_tree(task)
    second = _capture14(task, auth)
    _assert_success14(second)
    # A new generation directory (collision suffix) is created; the
    # first generation is untouched, never overwritten.
    assert second["generation"]["generation_id"] != (
        first["generation"]["generation_id"]
    )
    assert second["generation"]["collision_suffix"] == "-1"
    first_prefix = first["generation"]["directory"] + "/"
    first_tree = {
        path: value
        for path, value in _snapshot_tree(task).items()
        if path.startswith(first_prefix)
    }
    first_before = {
        path: value
        for path, value in before.items()
        if path.startswith(first_prefix)
    }
    assert first_tree == first_before


def test_leaf14_reason_code_family_is_closed():
    assert legacy_upgrade.SOURCE_CAPTURE_ABORTED == "SOURCE_CAPTURE_ABORTED"
    assert legacy_upgrade._SOURCE_CAPTURE_FAILURE_CODES == frozenset(
        {"SOURCE_CAPTURE_ABORTED"}
    )
    # The single-member family never leaks a second code.
    assert not (
        legacy_upgrade._SOURCE_CAPTURE_FAILURE_CODES
        & legacy_upgrade._PREFLIGHT_FAILURE_CODES
    )
    assert not (
        legacy_upgrade._SOURCE_CAPTURE_FAILURE_CODES
        & legacy_upgrade._ROOT_FAILURE_CODES
    )


def test_leaf14_public_signature_is_unchanged():
    """The audited public signature is preserved exactly."""
    import inspect

    signature = inspect.signature(capture_source_snapshot)
    parameters = list(signature.parameters.values())
    assert [p.name for p in parameters] == [
        "task_root",
        "source_files",
        "excluded_paths",
        "task_id",
        "task_name",
        "source_format",
        "actor",
        "authorized_roots",
        "input_dir",
        "input_digests",
        "captured_at",
        "discovered_at",
    ]
    assert parameters[0].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    for parameter in parameters[1:]:
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters[1].default == ()
    assert parameters[2].default == ()
    assert parameters[3].default is None
    assert parameters[4].default is None
    assert parameters[5].default == "legacy"
    assert parameters[6].default is None
    assert parameters[7].default == ()
    assert parameters[8].default == "input"
    assert parameters[9].default is True
    assert parameters[10].default is None
    assert parameters[11].default is None


def test_leaf14_only_one_public_function_added():
    """Leaf 14 adds exactly capture_source_snapshot as its public unit."""
    public = {
        name
        for name in dir(legacy_upgrade)
        if not name.startswith("_")
        and callable(getattr(legacy_upgrade, name))
        and getattr(legacy_upgrade, name).__module__
        == legacy_upgrade.__name__
    }
    expected = {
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
    }
    assert public == expected


def test_leaf14_all_is_the_closed_public_surface():
    """The module ``__all__`` is exactly the approved public surface."""
    assert legacy_upgrade.__all__ == [
        # The 15 approved public leaves.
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
        # Closed record types.
        "Failure",
        "SourceSpec",
        "CapturedFile",
        "RelocatedLink",
        # Public reason codes.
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
    # No private helper is ever exported.
    assert not any(name.startswith("_") for name in legacy_upgrade.__all__)
    # Every exported name exists.
    for name in legacy_upgrade.__all__:
        assert hasattr(legacy_upgrade, name), name


def test_leaf14_no_write_orchestrated_outside_composed_leaves(
    tmp_path, monkeypatch
):
    """Leaf 14 adds no filesystem behavior of its own.

    With every envelope-writing leaf (05, 08, 11, 10) replaced by
    narrow stubs that never touch the filesystem, the orchestration
    performs no write-capable call at all.
    """
    task, auth = _task14(tmp_path)
    real_preflight = legacy_upgrade.preflight_capture_plan
    plan, _failure = real_preflight(
        task,
        source_files=["TASK.md"],
        excluded_paths=[],
        authorized_roots=[auth],
        actor=_ACTOR14_FULL,
        captured_at=_MOMENT14,
    )
    assert plan is not None
    calls = _watch_write_capable(monkeypatch)
    # Stubs that answer the composed leaves' contracts without any
    # filesystem operation: allocation returns a real plan-relative
    # directory name, capture/relocate return closed records, and
    # serialization returns closed summaries.
    monkeypatch.setattr(
        legacy_upgrade,
        "allocate_generation_directory",
        lambda abs_root, moment: (
            {
                "generation_id": "20261202-024013",
                "directory": abs_root / "upgrade-source" / "20261202-024013",
                "generation_rel": "upgrade-source/20261202-024013",
                "collision_suffix": None,
            },
            None,
        ),
    )
    captured_stub = {
        "path": "TASK.md",
        "category": "task-document",
        "reason": None,
        "size": 9,
        "sha256": "0" * 64,
        "stored_rel": "upgrade-source/20261202-024013/task-documents/TASK.md",
    }
    monkeypatch.setattr(
        legacy_upgrade,
        "capture_regular_source_file",
        lambda abs_root, spec, generation_rel: (dict(captured_stub), None),
    )
    monkeypatch.setattr(
        legacy_upgrade,
        "relocate_source_symlink",
        lambda abs_root, spec, generation_rel: (None, None),
    )
    monkeypatch.setattr(
        legacy_upgrade,
        "build_regular_manifest_entry",
        lambda captured, manifest_id, index: (
            {
                "entry_id": f"{manifest_id}-f{index:03d}",
                "category": "task-document",
                "original_relative_path": "TASK.md",
                "stored_relative_path": captured["stored_rel"],
                "file_type": "regular",
                "size": 9,
                "sha256": "0" * 64,
                "byte_preserving": True,
                "migration_disposition": "CAPTURED",
                "migration_reason": "reason",
                "path_map_binding": f"pm-{index:03d}",
            },
            {
                "binding_id": f"pm-{index:03d}",
                "original_relative_path": "TASK.md",
                "stored_relative_path": captured["stored_rel"],
                "object_kind": "regular",
                "sha256": "0" * 64,
            },
        ),
    )
    monkeypatch.setattr(
        legacy_upgrade,
        "serialize_manifest_and_path_map",
        lambda manifest, path_map, abs_root, generation_rel: (
            {
                "manifest": {
                    "path": str(abs_root / generation_rel / "source-manifest.json"),
                    "relative_path": f"{generation_rel}/source-manifest.json",
                    "digest": "0" * 64,
                },
                "path_map": {
                    "path": str(abs_root / generation_rel / "path-map.json"),
                    "relative_path": f"{generation_rel}/path-map.json",
                    "digest": "0" * 64,
                },
            },
            None,
        ),
    )
    monkeypatch.setattr(
        legacy_upgrade,
        "readback_source_snapshot",
        lambda abs_root, facts: (dict.fromkeys(
            legacy_upgrade._READBACK_PREDICATE_KEYS, True
        ), None),
    )
    result = capture_source_snapshot(
        task,
        source_files=["TASK.md"],
        excluded_paths=[],
        authorized_roots=[auth],
        actor=_ACTOR14_FULL,
        captured_at=_MOMENT14,
    )
    # The stubbed readback reports every predicate true, so the result
    # is a success built entirely from the stubs' records.
    assert result["ok"] is True
    # No write-capable call happened: Leaf 14 wrote nothing itself.
    assert calls == []

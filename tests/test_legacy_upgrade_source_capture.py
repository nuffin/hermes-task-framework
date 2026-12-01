"""Leaf tests for the legacy upgrade source-capture function split.

Each leaf of the source-capture design owns one section of this file.
This commit carries only the Leaf 01 section.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path, PurePosixPath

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

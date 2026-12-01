"""Leaf tests for the legacy upgrade source-capture function split.

Each leaf of the source-capture design owns one section of this file.
This commit carries the Leaf 01 and Leaf 02 sections.
"""
from __future__ import annotations

import importlib.util
import os
import stat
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
resolve_authorized_task_root = legacy_upgrade.resolve_authorized_task_root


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

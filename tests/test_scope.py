from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "task-framework"))

from phase2.runtime import bootstrap_task, readback_runtime  # noqa: E402
from symlink_policy import SCOPE_OUTSIDE, inspect_task, list_task_links  # noqa: E402
from scope import (  # noqa: E402
    EXTERNAL_CHECKOUT_DIRS,
    TRANSIENT_DIRECTORY_NAMES,
    TRANSIENT_FILE_SUFFIXES,
    iter_scoped_paths,
)


def scoped_names(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in iter_scoped_paths(root)}


def test_transient_directories_are_pruned_before_symlinks_are_scanned(tmp_path: Path):
    root = tmp_path / "task"
    root.mkdir()
    (root / "canonical.txt").write_text("canonical\n", encoding="utf-8")
    target = root / "canonical.txt"

    for directory_name in TRANSIENT_DIRECTORY_NAMES:
        directory = root / directory_name / "nested"
        directory.mkdir(parents=True)
        (directory / "package-file.txt").write_text("transient\n", encoding="utf-8")
        (directory / "package-link").symlink_to(target)

    names = scoped_names(root)

    assert names == {"canonical.txt"}
    assert not any(
        path == directory_name or path.startswith(f"{directory_name}/")
        for path in names
        for directory_name in TRANSIENT_DIRECTORY_NAMES
    )


def test_only_runtime_scratch_and_lane_logs_are_volatile(tmp_path):
    from test_guarded_repair_apply import make_service
    from phase2.repair import repair_check

    root = tmp_path / "task"
    make_service(root)
    for name in ("runtime/scratch/job/report.txt", "runtime/lanes/one/lane.log", "tmp/trace.log"):
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("volatile")
        assert name not in scoped_names(root)
    assert repair_check(root)["valid"]
    readback_runtime(root)
    for name in ("runtime/lanes/one/evidence.json", "runtime/evidence/lane.log",
                 "output/scratch/log.txt", "runtime/steps/one/LOG.md"):
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("durable")
        assert name in scoped_names(root)
    assert not repair_check(root)["valid"]


def test_lane_log_alias_remains_visible_to_explicit_link_audit(tmp_path):
    root = tmp_path / "task"
    log = root / "runtime/lanes/live/lane.log"
    log.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.write_text("outside")
    log.symlink_to(outside)
    assert "runtime/lanes/live/lane.log" in scoped_names(root)
    assert inspect_task(root)["rejected"][0]["path"] == "runtime/lanes/live/lane.log"


def test_transient_file_suffixes_are_ignored(tmp_path: Path):
    root = tmp_path / "task"
    root.mkdir()
    (root / "kept.txt").write_text("kept\n", encoding="utf-8")
    for suffix in TRANSIENT_FILE_SUFFIXES:
        (root / f"generated{suffix}").write_text("transient\n", encoding="utf-8")

    assert scoped_names(root) == {"kept.txt"}


@pytest.mark.parametrize("relative", ["output/output-link", "runtime/receipts/receipt-link"])
def test_canonical_artifact_symlinks_stay_visible_are_listed_and_audited(tmp_path: Path, relative: str):
    # A link elsewhere in the task is not a reason to refuse a read.  The
    # readback never touches that link, so it reports no link and asks
    # nothing; the explicit whole-tree audit lists and rejects it.
    root = tmp_path / "task"
    bootstrap_task(root, task_id="scope-task")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    link = root / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)

    assert relative in scoped_names(root)
    snapshot = readback_runtime(root)
    assert relative not in snapshot["files"]
    assert snapshot["symlinks"] == [] and snapshot["symlink_question"] is None
    listed = list_task_links(root)
    assert [entry["path"] for entry in listed] == [relative]
    assert listed[0]["scope"] == SCOPE_OUTSIDE
    assert inspect_task(root)["rejected"][0]["path"] == relative


def test_git_and_external_checkout_trees_remain_excluded(tmp_path: Path):
    root = tmp_path / "task"
    root.mkdir()
    for directory_name in (".git", *EXTERNAL_CHECKOUT_DIRS):
        directory = root / directory_name / "checkout"
        directory.mkdir(parents=True)
        (directory / "foreign.txt").write_text("foreign\n", encoding="utf-8")
        (directory / "foreign-link").symlink_to(root, target_is_directory=True)

    names = scoped_names(root)

    assert names == set()

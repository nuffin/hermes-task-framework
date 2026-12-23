"""Exercise private copy staging. No test moves or removes the original tree."""
from __future__ import annotations

import errno
import os

import pytest

from test_child_create_integration import ACTOR, contract
from phase2.mutation import MutationService
from phase2.runtime import readback_runtime
from phase2 import transfer


@pytest.fixture
def pair(tmp_path):
    base = tmp_path / "global"
    work = tmp_path / "work"
    base.mkdir()
    work.mkdir()
    source = base / "item"
    MutationService(source, authorized_root=base).bootstrap(contract("item"), actor=ACTOR)
    scratch = source / "tmp"
    scratch.mkdir(exist_ok=True)
    data = scratch / "data"
    data.write_bytes(b"binary\x00" * 1024)
    data.chmod(0o640)
    (scratch / "alias").hardlink_to(data)
    (scratch / "link").symlink_to("data")
    return source, work / source.name


def test_stage_is_verified_private_and_not_published(pair):
    source, dest = pair
    before = transfer.inventory(source)
    with transfer.staged_copy(source, dest, expected_digest=before.digest) as verified:
        stage = verified.path
        assert not dest.exists() and source.exists()
        assert stage.parent.parent == dest.parent and stage.parent.name.startswith(".reparent-")
        assert stage.parent.stat().st_mode & 0o777 == 0o700
        assert transfer.inventory(stage).digest == before.digest
        assert (stage / "tmp/alias").samefile(stage / "tmp/data")
        assert not (stage / "tmp/data").samefile(source / "tmp/data")
        assert os.readlink(stage / "tmp/link") == "data"
        assert readback_runtime(stage)["snapshot_id"] == readback_runtime(source)["snapshot_id"]
        assert not (stage.parent / "TASK.md").exists()
    assert not stage.parent.exists() and not dest.exists()
    assert transfer.inventory(source) == before


@pytest.mark.parametrize("failure", ["copy-error", "short-copy", "source-drift", "conflict"])
def test_interrupted_staging_never_publishes_or_clobbers(pair, monkeypatch, failure):
    source, dest = pair
    before = transfer.inventory(source)
    real_copy = transfer._copy_archive

    def interrupt(src, stage):
        real_copy(src, stage)
        if failure == "copy-error":
            raise OSError(errno.ENOSPC, "injected full destination")
        if failure == "short-copy":
            (stage / "tmp/data").write_bytes(b"short")
        if failure == "source-drift":
            (source / "late").write_text("another writer")
        if failure == "conflict":
            dest.mkdir()
            (dest / "other").write_text("do not replace")

    monkeypatch.setattr(transfer, "_copy_archive", interrupt)
    with pytest.raises((OSError, transfer.TransferError)):
        with transfer.staged_copy(source, dest, expected_digest=before.digest):
            pytest.fail("unverified stage was returned")
    assert not list(dest.parent.glob(".reparent-*"))
    assert source.is_dir()
    if failure == "conflict":
        assert (dest / "other").read_text() == "do not replace"
    else:
        assert not dest.exists()
    if failure != "source-drift":
        assert transfer.inventory(source) == before


def test_link_and_special_file_refusals_before_staging(pair):
    source, dest = pair
    external = source.parent / "other"
    external.hardlink_to(source / "tmp/data")
    with pytest.raises(transfer.TransferError, match="external hard link"):
        transfer.inventory(source)
    external.unlink()
    os.mkfifo(source / "tmp/pipe")
    with pytest.raises(transfer.TransferError, match="special file"):
        transfer.inventory(source)
    assert not list(dest.parent.iterdir())


def test_verified_publish_never_uses_replace_or_removes_source(pair):
    source, dest = pair
    before = transfer.inventory(source)
    with transfer.staged_copy(source, dest, expected_digest=before.digest) as verified:
        stage = verified.path
        dest.mkdir()
        with pytest.raises(FileExistsError):
            transfer.publish_stage(verified, dest, expected_digest=before.digest)
        assert stage.exists() and dest.is_dir()
        dest.rmdir()
        transfer.publish_stage(verified, dest, expected_digest=before.digest)
        assert not stage.exists()
    assert transfer.inventory(source) == transfer.inventory(dest) == before
    assert readback_runtime(dest)["snapshot_id"] == readback_runtime(source)["snapshot_id"]


def test_publisher_rechecks_stage_after_return_to_caller(pair):
    source, dest = pair
    before = transfer.inventory(source)
    with transfer.staged_copy(source, dest, expected_digest=before.digest) as verified:
        stage = verified.path
        (stage / "tmp/data").write_text("tampered")
        with pytest.raises(transfer.TransferError):
            transfer.publish_stage(verified, dest, expected_digest=before.digest)
    assert not dest.exists() and transfer.inventory(source) == before


@pytest.mark.parametrize("change", ["different-target", "source-edited"])
def test_publish_is_bound_to_original_source_and_target(pair, change):
    source, dest = pair
    before = transfer.inventory(source)
    with transfer.staged_copy(source, dest, expected_digest=before.digest) as verified:
        stage = verified.path
        target = dest
        if change == "different-target":
            target = dest.with_name("other")
        else:
            (source / "tmp/data").write_text("late write")
        with pytest.raises(transfer.TransferError):
            transfer.publish_stage(verified, target, expected_digest=before.digest)
        assert not target.exists() and stage.exists()
    assert not dest.exists()


def test_unapproved_change_of_symlink_target_never_creates_stage(pair):
    source, dest = pair
    (source.parent / "external").write_text("original")
    (dest.parent / "external").write_text("different")
    (source / "tmp/relative").symlink_to("../../external")
    before = transfer.inventory(source)
    with pytest.raises(transfer.TransferError, match="link target"):
        with transfer.staged_copy(source, dest, expected_digest=before.digest):
            pytest.fail("silent retargeting")
    assert transfer.inventory(source) == before and not dest.exists()


def test_interrupt_after_rename_keeps_both_recoverable_trees(pair, monkeypatch):
    source, dest = pair
    before = transfer.inventory(source)
    flush = transfer._flush

    def interrupt(path):
        if path == dest.parent and dest.exists():
            raise OSError(errno.EIO, "simulated post-publication I/O failure")
        flush(path)

    monkeypatch.setattr(transfer, "_flush", interrupt)
    with pytest.raises(OSError, match="post-publication"):
        with transfer.staged_copy(source, dest, expected_digest=before.digest) as verified:
            transfer.publish_stage(verified, dest, expected_digest=before.digest)
    assert transfer.inventory(source) == transfer.inventory(dest) == before
    assert readback_runtime(dest)["snapshot_id"] == readback_runtime(source)["snapshot_id"]


def test_ordinary_directory_is_not_a_stage(pair):
    source, dest = pair
    with pytest.raises(transfer.TransferError):
        transfer.publish_stage(source, dest, expected_digest=transfer.inventory(source).digest)
    assert source.exists() and not dest.exists()


def test_stale_manifest_and_preexisting_destination(pair):
    source, dest = pair
    digest = transfer.inventory(source).digest
    (source / "tmp/data").chmod(0o600)
    with pytest.raises(transfer.TransferError, match="source changed"):
        with transfer.staged_copy(source, dest, expected_digest=digest):
            pytest.fail("stale manifest accepted")
    dest.symlink_to(source, target_is_directory=True)
    with pytest.raises((ValueError, RuntimeError, OSError)):
        with transfer.staged_copy(source, dest, expected_digest=transfer.inventory(source).digest):
            pytest.fail("occupied path accepted")
    assert dest.is_symlink() and source.is_dir()

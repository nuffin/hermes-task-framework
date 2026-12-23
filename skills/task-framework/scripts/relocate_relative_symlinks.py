"""Preview link relocation. Never move a task or edit its existing links.

Usage: python3 relocate_relative_symlinks.py SOURCE DEST [--stage-rewrites NEW_DIR]
Both roots must be disjoint, canonical paths. DEST must be absent, its parent
must exist. Exit 0: unchanged or explicitly staged; 2: attention/error.
The optional NEW_DIR is a fresh private overlay containing only replacement
links, with text relative to their *final* locations (not to the overlay).
The caller owns the locks on the source tree and the destination namespace.
Dangling links, indirect targets and absolute links needing change require review.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path


def anchor(value: Path) -> Path:
    path = value.absolute()
    if path != path.resolve(strict=False):
        raise ValueError(f'noncanonical or symlinked root: {value}')
    return path


def disjoint(a: Path, b: Path) -> bool:
    return not (a.is_relative_to(b) or b.is_relative_to(a))


def endpoint(parent, text, physical):
    """Walk components in lookup order: missing/../file is not file."""
    current = Path('/') if os.path.isabs(text) else parent
    parts = text.split('/')
    for part in parts:
        disk = physical(current)
        if disk is None or not disk.is_dir():
            raise ValueError(f'missing directory: {current}')
        if part in ('', '.'):
            continue
        current = current.parent if part == '..' else current / part
        disk = physical(current)
        if disk is None or not os.path.lexists(disk):
            raise ValueError(f'missing target component: {current}')
        if disk.is_symlink():
            raise ValueError(f'indirect target via symlink: {current}')
    return current


def scan(src, dst, *, planned_parent=False):
    def after(path):
        if planned_parent and path == dst.parent:
            # Only this directory is planned. A child of it must still exist
            # at the actual projected location, not below the stand-in.
            return dst.parent.parent
        if path.is_relative_to(dst):
            return src / path.relative_to(dst)
        return None if path.is_relative_to(src) else path

    def fail(exc):
        raise exc

    rows = []
    for directory, dirs, files in os.walk(src, followlinks=False, onerror=fail):
        for name in sorted(dirs + files):
            link = Path(directory) / name
            if not link.is_symlink():
                continue
            rel = link.relative_to(src)
            text = os.readlink(link)
            row = {'link': str(rel), 'old_text': text}
            rows.append(row)
            try:
                old = endpoint(link.parent, text, lambda path: path)
                want = dst / old.relative_to(src) if old.is_relative_to(src) else old
                row.update(old_target=str(old), intended_target=str(want))
                parent = (dst / rel).parent
                try:
                    observed = endpoint(parent, text, after)
                    row['unchanged_text_target'] = str(observed)
                except ValueError as exc:
                    observed = None
                    row['unchanged_text_error'] = str(exc)
                if observed == want:
                    row['action'] = 'keep'
                elif os.path.isabs(text):
                    raise ValueError('absolute link needs relocation; not a relative-link rewrite')
                else:
                    new = os.path.relpath(want, parent)
                    if text.endswith('/') and not new.endswith('/'):
                        new += '/'
                    if endpoint(parent, new, after) != want:
                        raise ValueError('replacement target does not verify')
                    row.update(action='rewrite', new_text=new)
            except (OSError, ValueError) as exc:
                row.update(action='manual', reason=str(exc))
    return sorted(rows, key=lambda row: row['link'])


def run(source, destination, stage=None):
    src, dst = anchor(source), anchor(destination)
    if not src.is_dir() or not dst.parent.is_dir() or os.path.lexists(dst) or not disjoint(src, dst):
        raise ValueError('expected existing source and unused destination under a separate existing parent')
    rows = scan(src, dst)
    changes = [row for row in rows if row['action'] == 'rewrite']
    manual = any(row['action'] == 'manual' for row in rows)
    result = {'source': str(src), 'destination': str(dst), 'links': rows, 'staged': False}
    if manual or (changes and stage is None):
        return result, 2
    if changes and stage is not None:
        out = anchor(stage)
        if not disjoint(out, src) or not disjoint(out, dst):
            raise ValueError('overlay must be outside source and destination')
        out.mkdir(mode=0o700)  # exclusive creation, never adopt existing output
        try:
            for row in changes:
                target = out / row['link']
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(row['new_text'])
                if os.readlink(target) != row['new_text']:
                    raise ValueError(f'overlay readback failed: {target}')
        except BaseException:
            shutil.rmtree(out)
            raise
        result.update(staged=True, overlay=str(out))
    return result, 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--stage-rewrites', metavar='NEW_DIR', type=Path)
    args = parser.parse_args()
    try:
        report, code = run(args.source, args.destination, args.stage_rewrites)
    except (OSError, ValueError, RuntimeError) as exc:
        report, code = {'error': str(exc), 'staged': False}, 2
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == '__main__':
    raise SystemExit(main())

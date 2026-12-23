"""Public CLI: preview, opt-in relative-link overlay and fail-closed cases."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'skills/task-framework/scripts/relocate_relative_symlinks.py'


def cli(src, dst, *args):
    proc = subprocess.run([sys.executable, SCRIPT, src, dst, *args], capture_output=True, text=True)
    return proc.returncode, json.loads(proc.stdout)


@pytest.fixture
def layout(tmp_path):
    src = tmp_path / 'global' / 'task'
    dst = tmp_path / 'work' / 'tasks' / 'task'
    src.mkdir(parents=True)
    dst.parent.mkdir(parents=True)
    return src, dst, tmp_path / 'overlay'


@pytest.mark.parametrize('shadow', [True, False])
def test_target_is_preserved_not_just_still_resolvable(layout, shadow):
    src, dst, out = layout
    (src.parent / 'shared').write_text('original')
    if shadow:
        (dst.parent / 'shared').write_text('different')
    (src / 'outside').symlink_to('../shared')
    (src / 'data').write_text('internal')
    (src / 'inside').symlink_to('data')
    code, preview = cli(src, dst)
    assert code == 2 and not preview['staged'] and not dst.exists() and not out.exists()
    rows = {r['link']: r for r in preview['links']}
    assert rows['inside']['action'] == 'keep' and rows['outside']['action'] == 'rewrite'
    code, result = cli(src, dst, '--stage-rewrites', out)
    assert code == 0 and result['staged'] and os.readlink(src / 'outside') == '../shared'
    assert not (out / 'inside').exists() and not dst.exists()
    shutil.copytree(src, dst, symlinks=True)
    os.replace(out / 'outside', dst / 'outside')
    assert (dst / 'outside').resolve(strict=True) == src.parent / 'shared'
    assert (dst / 'inside').resolve(strict=True) == dst / 'data'


@pytest.mark.parametrize('case', ['dangling', 'cycle', 'chain', 'missing-dotdot', 'absolute-internal'])
def test_ambiguous_target_blocks_whole_overlay(layout, case):
    src, dst, out = layout
    (src.parent / 'shared').write_text('original')
    (src / 'good').symlink_to('../shared')
    (src / 'data').touch()
    text = {'dangling': 'absent', 'cycle': 'odd', 'chain': 'good',
            'missing-dotdot': 'absent/../data', 'absolute-internal': str(src / 'data')}[case]
    (src / 'odd').symlink_to(text)
    code, result = cli(src, dst, '--stage-rewrites', out)
    assert code == 2 and {r['link']: r['action'] for r in result['links']}['odd'] == 'manual'
    assert os.readlink(src / 'odd') == text and not os.path.lexists(out)


def test_directory_link_is_not_followed_and_existing_overlay_untouched(layout):
    src, dst, out = layout
    real = src.parent / 'external-dir'
    real.mkdir()
    (real / 'broken').symlink_to('missing')
    (src / 'ref').symlink_to('../external-dir/')
    out.mkdir()
    (out / 'marker').write_text('keep')
    assert cli(src, dst, '--stage-rewrites', out)[0] == 2
    assert (out / 'marker').read_text() == 'keep'
    code, preview = cli(src, dst)
    assert code == 2 and [r['link'] for r in preview['links']] == ['ref']
    assert preview['links'][0]['new_text'].endswith('/')


def test_internal_only_requires_no_rewrite(layout):
    src, dst, out = layout
    (src / 'value').touch()
    (src / 'read').symlink_to('value')
    code, result = cli(src, dst, '--stage-rewrites', out)
    assert code == 0 and not result['staged'] and not out.exists()

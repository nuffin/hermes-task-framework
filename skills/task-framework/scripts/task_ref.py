"""Task reference resolution utilities.

Usage:
    from task_ref import resolve_ref, check_cycles, create_task_meta
"""
import os, json, secrets, datetime, re, sys, subprocess, shutil
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from task_discovery import hash_index, lookup


# ── config resolution (shared with manage_task.py) ──

def _read_config_yaml(config_path):
    if not config_path or not os.path.exists(str(config_path)):
        return {}
    try:
        import yaml
        with open(config_path) as fh:
            return yaml.safe_load(fh) or {}
    except Exception:
        return {}


def _resolve_tasks_root() -> str:
    """Priority chain: env → profile config → global config → fallback."""
    # 1. Env var: HERMES_TASKS_ROOT (preferred) or HERMES_TASKS_DIR (legacy)
    env = os.environ.get("HERMES_TASKS_ROOT", "").strip()
    if not env:
        env = os.environ.get("HERMES_TASKS_DIR", "").strip()
    if env:
        return os.path.expanduser(env)

    # 2. Per-profile config
    hermes_home = os.environ.get("HERMES_HOME", "").strip()
    if hermes_home:
        cfg = _read_config_yaml(Path(hermes_home) / "config.yaml")
        tasks_cfg = cfg.get("tasks", {})
        if isinstance(tasks_cfg, dict):
            val = tasks_cfg.get("data_dir")
            if val and isinstance(val, str):
                return os.path.expanduser(val)

    # 3. Global config
    global_cfg_path = Path(os.path.expanduser("~/.hermes/config.yaml"))
    if hermes_home:
        profile_cfg_path = (Path(hermes_home) / "config.yaml").resolve()
    else:
        profile_cfg_path = None
    if profile_cfg_path is None or global_cfg_path.resolve() != profile_cfg_path.resolve():
        cfg = _read_config_yaml(global_cfg_path)
        tasks_cfg = cfg.get("tasks", {})
        if isinstance(tasks_cfg, dict):
            val = tasks_cfg.get("data_dir")
            if val and isinstance(val, str):
                return os.path.expanduser(val)

    # 4. Canonical fallback. Never create a separate ~/.hermes/tasks root.
    return os.path.expanduser("~/studio/hermes/tasks")


TASKS_ROOT = _resolve_tasks_root()


def _hash6():
    """Generate a cryptographically-secure 6-char hex hash."""
    return secrets.token_hex(3)

def resolve_ref(ref_str):
    """Resolve ref:hash/output_name to a contained absolute path."""
    if not ref_str.startswith('ref:'):
        return ref_str
    parts = ref_str[4:].split('/', 1)
    hash_id = parts[0]
    output_name = parts[1] if len(parts) > 1 else None
    root_dir = Path(TASKS_ROOT)
    task_dir = lookup(hash_index(root_dir), hash_id, root_dir)
    if task_dir is None:
        raise FileNotFoundError(f'Task with hash {hash_id} not found in {TASKS_ROOT}')
    meta = _metadata(task_dir, hash_id)
    if output_name:
        if output_name not in meta.get('outputs', {}):
            raise KeyError(f'Output "{output_name}" not declared in {task_dir}/.hermes-task.json. '
                           f'Available: {list(meta.get("outputs", {}).keys())}')
        output = (task_dir / str(meta['outputs'][output_name])).resolve()
        root = task_dir.resolve()
        try:
            output.relative_to(root)
        except ValueError:
            raise ValueError(f'Output "{output_name}" escapes task directory')
        return str(output)
    return str(task_dir)

def _metadata(task_dir, key):
    path = task_dir / '.hermes-task.json'
    if path.is_symlink():
        raise ValueError(f'unsafe metadata link in {task_dir}')
    if not path.exists():
        # Guarded child-create does not require the legacy projection.
        contract = task_dir / 'task-contract.yaml'
        if not contract.is_symlink() and contract.is_file():
            return {}
        raise FileNotFoundError(f'.hermes-task.json not found in {task_dir}')
    if not path.is_file():
        raise ValueError(f'invalid task metadata in {task_dir}')
    meta = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(meta, dict) or meta.get('hash', key) != key:
        raise ValueError(f'task hash mismatch in {task_dir}')
    return meta


def check_cycles(meta):
    """Only a back edge into the active path is a cycle, not a shared dependency."""
    root = Path(TASKS_ROOT)
    index = hash_index(root)
    active = {meta['hash']: None}
    done = set()
    stack = [(meta['hash'], iter(meta.get('dependencies', [])))]
    while stack:
        current, children = stack[-1]
        try:
            key = next(children)
        except StopIteration:
            done.add(current)
            del active[current]
            stack.pop()
            continue
        if not isinstance(key, str):
            raise ValueError('invalid dependency hash')
        if key in active:
            raise ValueError('Cycle detected: ' + ' → '.join([*active, key]))
        if key in done:
            continue
        task_dir = lookup(index, key, root)
        if task_dir is not None:
            dependency = _metadata(task_dir, key)
            active[key] = None
            stack.append((key, iter(dependency.get('dependencies', []))))
    return True


def create_task_meta(task_dir, name, dependencies=None, related=None, supersedes=None, board="default"):
    """Create .hermes-task.json in a task directory. Returns the hash.

    Optionally creates an external task manager card if the ``hermes kanban``
    command is available (guarded — failures are non-fatal).
    """
    h = _hash6()
    meta = {
        "hash": h,
        "name": name,
        "created_at": datetime.datetime.now().isoformat(),
        "outputs": {},
        "dependencies": dependencies or [],
        "related": related or [],
        "supersedes": supersedes or [],
        "kanban_card_id": "",
    }
    
    # Check cycles before writing
    if meta['dependencies']:
        check_cycles(meta)
    
    meta_path = os.path.join(task_dir, '.hermes-task.json')
    with open(meta_path, 'w') as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    
    # Optional: create external task manager card (kanban). Guarded — skips silently if unavailable.
    _try_create_kanban_card(task_dir, name, meta, meta_path, board)

    return h


def _try_create_kanban_card(task_dir, name, meta, meta_path, board):
    """Attempt to create a kanban card via ``hermes kanban``. No-op on any failure."""
    if not shutil.which("hermes"):
        return
    dirname = os.path.basename(task_dir)
    title = f"{name} [task:{dirname}]"
    env = {**os.environ}
    env.pop("HERMES_KANBAN_BOARD", None)  # Avoid env leak override
    try:
        subprocess.run(
            ["hermes", "kanban", "boards", "switch", board],
            capture_output=True, text=True, timeout=10, env=env,
        )
        result = subprocess.run(
            ["hermes", "kanban", "create", title, "--assignee", "default"],
            capture_output=True, text=True, timeout=15, env=env,
        )
        if result.returncode == 0:
            out = result.stdout.strip()
            m = re.search(r'Created (t_[a-f0-9]+)', out)
            if m:
                card_id = m.group(1)
                meta["kanban_card_id"] = card_id
                with open(meta_path, 'w') as f:
                    json.dump(meta, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"  ⚠ optional kanban card creation failed (non-fatal): {e}", file=sys.stderr)

def set_output(task_dir, name, path):
    """Register a named output in .hermes-task.json."""
    meta_path = os.path.join(task_dir, '.hermes-task.json')
    if not os.path.exists(meta_path):
        raise FileNotFoundError(f'No .hermes-task.json in {task_dir}')
    with open(meta_path) as f:
        meta = json.load(f)
    meta['outputs'][name] = path
    with open(meta_path, 'w') as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)

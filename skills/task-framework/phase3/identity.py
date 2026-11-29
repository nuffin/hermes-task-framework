"""Shared runtime identity and model provenance adapter.

Dispatch IDs are optional invocation metadata.  They are never used as an
authorization, lock, CAS, continuation, or replay gate.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

from schema.core import parse_yaml

_SCRIPT_TIMEOUT_SECONDS = 2.0
_MARKER_NAME = ".task-framework-active-process.json"


def _nonblank(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _read_config(path: Path) -> tuple[dict[str, Any], str | None, str | None]:
    try:
        raw = path.read_bytes()
    except OSError:
        return {}, None, None
    digest = hashlib.sha256(raw).hexdigest()
    try:
        value = parse_yaml(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"invalid model configuration: {path}: {exc}") from exc
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError(f"invalid model configuration: {path}: root must be an object")
    return value, str(path), digest


def _config_candidates() -> list[tuple[Path, str]]:
    paths: list[tuple[Path, str]] = []
    hermes_home = _nonblank(os.environ.get("HERMES_HOME"))
    if hermes_home:
        paths.append((Path(hermes_home) / "config.yaml", "profile_config"))
    paths.append((Path.home() / ".hermes" / "config.yaml", "global_config"))
    seen: set[Path] = set()
    return [(path, source) for path, source in paths if not (path.resolve() in seen or seen.add(path.resolve()))]


def _model_provider_from_config(config: Mapping[str, Any]) -> tuple[str | None, str | None]:
    model_config = config.get("model")
    if isinstance(model_config, Mapping):
        model = _nonblank(model_config.get("default") or model_config.get("model"))
        provider = _nonblank(model_config.get("provider"))
    else:
        model = _nonblank(model_config)
        provider = _nonblank(config.get("provider"))
    return model, provider


def _allowlisted_script(path: str) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute() or any(part in path for part in ("\x00", "|", ";", "&&", "||", "`", "$")):
        raise ValueError("model resolver script must be an allowlisted absolute path")
    try:
        candidate = candidate.resolve(strict=True)
    except OSError as exc:
        raise ValueError("model resolver script path does not exist") from exc
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        raise ValueError("model resolver script is not an executable regular file")
    raw_allowlist = _nonblank(os.environ.get("HERMES_MODEL_RESOLVER_ALLOWLIST"))
    allowed = {Path(item).expanduser().resolve() for item in (raw_allowlist or "").split(os.pathsep) if item.strip()}
    hermes_home = _nonblank(os.environ.get("HERMES_HOME"))
    if hermes_home:
        # The profile directory is a conventional location, not an implicit
        # wildcard. The executable still must be named in the exact allowlist.
        config_allowlist = Path(hermes_home) / "resolver-allowlist.txt"
        try:
            allowed.update(Path(line.strip()).expanduser().resolve() for line in config_allowlist.read_text(encoding="utf-8").splitlines() if line.strip())
        except OSError:
            pass
    if candidate not in allowed:
        raise ValueError("model resolver script is not on the exact allowlist")
    return candidate


def _script_resolver(path_value: str) -> dict[str, Any]:
    path = _allowlisted_script(path_value)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        completed = subprocess.run(
            [str(path)], shell=False, check=False, capture_output=True, text=True,
            timeout=_SCRIPT_TIMEOUT_SECONDS, cwd=str(path.parent),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"model resolver script failed: {path}: {exc}") from exc
    if completed.returncode != 0:
        raise ValueError(f"model resolver script failed: {path}: exit {completed.returncode}")
    try:
        result = json.loads(completed.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("model resolver script must return one JSON object") from exc
    if not isinstance(result, dict):
        raise ValueError("model resolver script must return one JSON object")
    provider = _nonblank(result.get("provider"))
    model = _nonblank(result.get("model"))
    if not provider or not model:
        raise ValueError("model resolver script output requires non-empty provider and model")
    return {
        "provider": provider,
        "model": model,
        "script_path": str(path),
        "script_digest": digest,
        "result_digest": hashlib.sha256(json.dumps({"provider": provider, "model": model}, sort_keys=True).encode()).hexdigest(),
    }


def build_identity(*, root: str | Path | None = None, session_id: str | None = None,
                   dispatch_id: str | None = None, process_id: str | None = None,
                   process_start_time: str | None = None, boot_generation: str | None = None,
                   provider: str | None = None, model: str | None = None,
                   resolver: str | None = None, model_source: str | None = None,
                   provider_source: str | None = None,
                   explicit_authorized: bool = False) -> dict[str, Any]:
    """Build one actor identity with explicit > runtime > config/env precedence."""
    try:
        process_start = process_start_time or str(os.stat("/proc/self").st_ctime_ns)
    except OSError:
        process_start = process_start_time or str(time.time_ns())
    try:
        boot = boot_generation or Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        boot = boot_generation or "unknown-boot"

    invocation = _nonblank(session_id) or _nonblank(os.environ.get("HERMES_SESSION_ID"))
    if not invocation:
        invocation = f"local-invocation-{os.getpid()}-{uuid.uuid4().hex[:12]}"
    dispatch = _nonblank(dispatch_id) or _nonblank(os.environ.get("HERMES_DISPATCH_ID"))
    pid = _nonblank(process_id) or _nonblank(os.environ.get("HERMES_PROCESS_ID")) or str(os.getpid())

    config_provenance: list[dict[str, str]] = []
    config_values: list[tuple[str | None, str | None, str | None]] = []
    for path, source in _config_candidates():
        config, source_path, digest = _read_config(path)
        if source_path:
            config_provenance.append({"source": source, "path": source_path, "config_digest": digest or ""})
            cfg_model, cfg_provider = _model_provider_from_config(config)
            config_values.append((cfg_model, cfg_provider, source))

    script_value = _nonblank(resolver) or _nonblank(os.environ.get("HERMES_MODEL_RESOLVER"))
    script_result: dict[str, Any] | None = None
    if script_value and ("/" in script_value or "\\" in script_value or Path(script_value).suffix == ".py"):
        script_result = _script_resolver(script_value)

    runtime_model = (_nonblank(os.environ.get("HERMES_RUNTIME_MODEL"))
                     or _nonblank(os.environ.get("HERMES_CURRENT_MODEL"))
                     or _nonblank(os.environ.get("HERMES_MODEL"))
                     or _nonblank(os.environ.get("HERMES_INFERENCE_MODEL")))
    runtime_provider = (_nonblank(os.environ.get("HERMES_RUNTIME_PROVIDER"))
                        or _nonblank(os.environ.get("HERMES_CURRENT_PROVIDER"))
                        or _nonblank(os.environ.get("HERMES_INFERENCE_PROVIDER")))
    config_model = next((item[0] for item in config_values if item[0]), None)
    config_provider = next((item[1] for item in config_values if item[1]), None)
    resolved_model = _nonblank(model) or (script_result or {}).get("model") or runtime_model or config_model
    resolved_provider = _nonblank(provider) or (script_result or {}).get("provider") or runtime_provider or config_provider
    if script_result:
        provenance_kind = "resolver-script"
    elif explicit_authorized:
        # This flag is supplied by the caller only for actual explicit CLI
        # authorization.  Resolved model/provider strings are not enough.
        provenance_kind = "manual-authorized"
    elif model_source == "explicit" or provider_source == "explicit":
        provenance_kind = "explicit"
    elif {model_source, provider_source} & {"launch_env", "runtime"}:
        provenance_kind = "runtime-default"
    elif {model_source, provider_source} & {"profile_config", "global_config", "config", "env"}:
        provenance_kind = "config-env"
    elif (model is not None and _nonblank(model)) or (provider is not None and _nonblank(provider)):
        provenance_kind = "explicit"
    elif runtime_model or runtime_provider:
        provenance_kind = "runtime-default"
    elif config_model or config_provider:
        provenance_kind = "config-env"
    elif not resolved_model and not resolved_provider:
        provenance_kind = "runtime-default"
    else:
        # Preserve the existing explicit-input classification for service
        # callers that provide values without an authorization marker.
        provenance_kind = "explicit"

    provenance: dict[str, Any] = {
        "kind": provenance_kind,
        "config_sources": config_provenance,
        "resolver": {"kind": provenance_kind},
    }
    if script_result:
        provenance["resolver"] = {
            "kind": "resolver-script",
            "digest": script_result["script_digest"],
            "result_digest": script_result["result_digest"],
        }

    value: dict[str, Any] = {
        "session_id": invocation,
        "process_id": pid,
        "process_start_time": str(process_start),
        "boot_generation": str(boot),
        "provider": resolved_provider,
        "model": resolved_model,
        "resolver": provenance_kind if script_result or not script_value else script_value,
        "budget_snapshot": {"source": provenance_kind},
        "identity_source": provenance_kind,
        "provenance": provenance,
    }
    if dispatch:
        value["dispatch_id"] = dispatch
    if root is not None:
        value["task_root"] = str(Path(root).expanduser().resolve())
    value["invocation_provenance_id"] = invocation
    value["identity_id"] = "identity-" + hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
    return value


def record_active_process(root: str | Path, identity: Mapping[str, Any]) -> dict[str, Any] | None:
    """Best-effort advisory marker; never raises and never changes canonical state."""
    try:
        directory = Path(root) / "tmp"
        directory.mkdir(parents=True, exist_ok=True)
        marker = directory / _MARKER_NAME
        prior = None
        if marker.is_file():
            try:
                prior = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, TypeError, json.JSONDecodeError):
                prior = None
        warning = None
        if isinstance(prior, dict) and int(prior.get("pid", -1)) > 0:
            old_pid = int(prior["pid"])
            if old_pid == os.getpid():
                return None
            try:
                os.kill(old_pid, 0)
            except OSError:
                pass
            else:
                warning = {"pid": old_pid, "command_prefix": prior.get("command_prefix", ""), "advisory_only": True}
                print(f"WARNING: active task process marker for live PID {old_pid}; advisory only", file=sys.stderr)
        try:
            command = Path("/proc/self/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")[:120]
        except OSError:
            command = " ".join(sys.argv)[:120]
        payload = {"pid": os.getpid(), "process_start_time": identity.get("process_start_time"), "command_prefix": command, "invocation_id": identity.get("invocation_provenance_id"), "updated_at": time.time()}
        temporary = marker.with_suffix(marker.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, marker)
        return warning
    except (OSError, TypeError, ValueError):
        return None


__all__ = ["build_identity", "record_active_process"]

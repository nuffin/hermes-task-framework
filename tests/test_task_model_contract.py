import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANAGE = ROOT / "skills" / "task-framework" / "scripts" / "manage_task.py"


class TaskModelContractTests(unittest.TestCase):
    def create_task(self, env, *extra, resolver=None, dispatch_id=None):
        env = env.copy()
        env.update({
            "HERMES_SESSION_ID": "test-session",
            "HERMES_REPOSITORY_BOOTSTRAP_POLICY": "create-authorized",
        })
        env.pop("HERMES_DISPATCH_ID", None)
        env.pop("HERMES_MODEL_RESOLVER", None)
        if dispatch_id is not None:
            env["HERMES_DISPATCH_ID"] = dispatch_id
        if resolver is not None:
            env["HERMES_MODEL_RESOLVER"] = resolver
        steps_file = Path(env["HERMES_TASKS_ROOT"]).parent / "structured-steps.json"
        steps_file.write_text(json.dumps([{
            "step_id": "step-1", "title": "Model step",
            "objective": "exercise model metadata capture", "execution_mode": "FLAT",
            "brief_role": {"unit_kind": "deliverable", "terminal": True},
            "work_type": "code", "assigned_level": "L1",
            "inputs": ["model configuration"],
            "outputs": ["captured metadata"], "acceptance": ["captured metadata is readable"],
        }]))
        subprocess.run(
            [sys.executable, str(MANAGE), "create", "model-contract", *extra,
             "--steps-file", str(steps_file)],
            env=env, check=True, capture_output=True, text=True,
        )
        task_dir = next(Path(env["HERMES_TASKS_ROOT"]).glob("*.model-contract-*"))
        return json.loads((task_dir / ".hermes-task.json").read_text(encoding="utf-8"))

    def canonical_actor(self, env):
        task_dir = next(Path(env["HERMES_TASKS_ROOT"]).glob("*.model-contract-*"))
        event_path = task_dir / "runtime" / "state" / "events.jsonl"
        events = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(events), 1)
        return events[0]["actor"]

    def test_explicit_model_is_persisted_and_wins_over_launch_environment(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = temporary
            env["HERMES_INFERENCE_MODEL"] = "openai/env-model"
            metadata = self.create_task(env, "--model", "openai/explicit-model", "--provider", "openai-codex")
            execution = metadata["extensions"]["remote_execution"]
            self.assertEqual(execution, {
                "model": "openai/explicit-model", "model_source": "explicit",
                "provider": "openai-codex", "provider_source": "explicit",
            })

    def test_launch_model_is_captured_when_no_explicit_model_is_given(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = temporary
            env["HERMES_INFERENCE_MODEL"] = "openai/launch-model"
            env["HERMES_INFERENCE_PROVIDER"] = "openai-codex"
            metadata = self.create_task(env)
            execution = metadata["extensions"]["remote_execution"]
            self.assertEqual(execution, {
                "model": "openai/launch-model", "model_source": "launch_env",
                "provider": "openai-codex", "provider_source": "launch_env",
            })

    def test_profile_config_default_is_captured_when_no_launch_model_exists(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary) / "profile"
            profile.mkdir()
            (profile / "config.yaml").write_text(
                "model:\n  default: openai/config-model\n  provider: openai-codex\n", encoding="utf-8"
            )
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = str(Path(temporary) / "tasks")
            env["HERMES_HOME"] = str(profile)
            env.pop("HERMES_MODEL", None)
            env.pop("HERMES_INFERENCE_MODEL", None)
            env.pop("HERMES_TUI_PROVIDER", None)
            env.pop("HERMES_INFERENCE_PROVIDER", None)
            metadata = self.create_task(env)
            execution = metadata["extensions"]["remote_execution"]
            self.assertEqual(execution, {
                "model": "openai/config-model", "model_source": "profile_config",
                "provider": "openai-codex", "provider_source": "profile_config",
            })

    def test_launch_env_identity_uses_runtime_default_without_dispatch_or_resolver(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = temporary
            env["HERMES_INFERENCE_MODEL"] = "openai/launch-model"
            env["HERMES_INFERENCE_PROVIDER"] = "openai-codex"
            self.create_task(env)
            actor = self.canonical_actor(env)
            self.assertEqual(actor["identity_source"], "runtime-default")
            self.assertEqual(actor["resolver"], "runtime-default")
            self.assertEqual(actor["provenance"]["kind"], "runtime-default")
            self.assertEqual(actor["provenance"]["resolver"], {"kind": "runtime-default"})
            self.assertNotIn("dispatch_id", actor)

    def test_explicit_cli_identity_uses_manual_authorized(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = temporary
            env["HERMES_INFERENCE_MODEL"] = "openai/launch-model"
            env["HERMES_INFERENCE_PROVIDER"] = "openai-codex"
            self.create_task(env, "--model", "openai/explicit-model", "--provider", "openai-codex")
            actor = self.canonical_actor(env)
            self.assertEqual(actor["identity_source"], "manual-authorized")
            self.assertEqual(actor["resolver"], "manual-authorized")
            self.assertEqual(actor["provenance"]["kind"], "manual-authorized")
            self.assertEqual(actor["provenance"]["resolver"], {"kind": "manual-authorized"})

    def test_config_identity_uses_config_env_without_config_values_in_provenance(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary) / "profile"
            profile.mkdir()
            (profile / "config.yaml").write_text(
                "model:\n  default: openai/config-model\n  provider: openai-codex\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = str(Path(temporary) / "tasks")
            env["HERMES_HOME"] = str(profile)
            for key in ("HERMES_MODEL", "HERMES_INFERENCE_MODEL", "HERMES_TUI_PROVIDER", "HERMES_INFERENCE_PROVIDER"):
                env.pop(key, None)
            self.create_task(env)
            actor = self.canonical_actor(env)
            self.assertEqual(actor["identity_source"], "config-env")
            self.assertEqual(actor["resolver"], "config-env")
            self.assertEqual(actor["provenance"]["kind"], "config-env")
            self.assertEqual(actor["provenance"]["resolver"], {"kind": "config-env"})
            self.assertNotIn("openai/config-model", json.dumps(actor["provenance"], sort_keys=True))
            self.assertNotIn("openai-codex", json.dumps(actor["provenance"], sort_keys=True))

    def test_allowlisted_script_identity_uses_resolver_script_without_script_output_leak(self):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "resolve-model"
            script.write_text(
                "#!/bin/sh\nprintf '%s\\n' '{\"provider\":\"openai-codex\",\"model\":\"openai/script-model\"}'\n",
                encoding="utf-8",
            )
            script.chmod(0o755)
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = str(Path(temporary) / "tasks")
            env["HERMES_MODEL_RESOLVER_ALLOWLIST"] = str(script)
            for key in ("HERMES_MODEL", "HERMES_INFERENCE_MODEL", "HERMES_TUI_PROVIDER", "HERMES_INFERENCE_PROVIDER"):
                env.pop(key, None)
            self.create_task(env, resolver=str(script))
            actor = self.canonical_actor(env)
            self.assertEqual(actor["identity_source"], "resolver-script")
            self.assertEqual(actor["resolver"], "resolver-script")
            self.assertEqual(actor["provenance"]["kind"], "resolver-script")
            self.assertEqual(actor["provenance"]["resolver"]["kind"], "resolver-script")
            self.assertNotIn(str(script), json.dumps(actor["provenance"], sort_keys=True))


if __name__ == "__main__":
    unittest.main()
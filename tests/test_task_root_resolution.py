import importlib.util
import json
import ntpath
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "task-framework"
    / "scripts"
    / "manage_task.py"
)


def load_manage_task():
    spec = importlib.util.spec_from_file_location("manage_task_under_test", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TaskRootResolutionTests(unittest.TestCase):
    def setUp(self):
        self.original = {
            "HERMES_TASKS_ROOT": os.environ.get("HERMES_TASKS_ROOT"),
            "HERMES_TASKS_DIR": os.environ.get("HERMES_TASKS_DIR"),
            "HERMES_HOME": os.environ.get("HERMES_HOME"),
            "HERMES_SESSION_ID": os.environ.get("HERMES_SESSION_ID"),
            "HERMES_DISPATCH_ID": os.environ.get("HERMES_DISPATCH_ID"),
            "HERMES_INFERENCE_MODEL": os.environ.get("HERMES_INFERENCE_MODEL"),
            "HERMES_INFERENCE_PROVIDER": os.environ.get("HERMES_INFERENCE_PROVIDER"),
            "HERMES_MODEL_RESOLVER": os.environ.get("HERMES_MODEL_RESOLVER"),
        }
        os.environ["HERMES_HOME"] = "/tmp/hermes-task-framework-test-profile"
        os.environ.update({
            "HERMES_SESSION_ID": "test-session",
            "HERMES_DISPATCH_ID": "test-dispatch",
            "HERMES_INFERENCE_MODEL": "test/model",
            "HERMES_INFERENCE_PROVIDER": "test-provider",
            "HERMES_MODEL_RESOLVER": "test-resolver",
        })

    def tearDown(self):
        for key, value in self.original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_root_is_canonical_when_both_variables_are_set(self):
        os.environ["HERMES_TASKS_ROOT"] = "/tmp/canonical-tasks"
        os.environ["HERMES_TASKS_DIR"] = "/tmp/legacy-tasks"
        module = load_manage_task()
        self.assertEqual(module.TASKS_ROOT, "/tmp/canonical-tasks")

    def test_legacy_dir_is_used_as_fallback(self):
        os.environ.pop("HERMES_TASKS_ROOT", None)
        os.environ["HERMES_TASKS_DIR"] = "/tmp/legacy-tasks"
        module = load_manage_task()
        self.assertEqual(module.TASKS_ROOT, "/tmp/legacy-tasks")

    def test_canonical_root_is_used_when_no_override_or_config_exists(self):
        os.environ.pop("HERMES_TASKS_ROOT", None)
        os.environ.pop("HERMES_TASKS_DIR", None)
        module = load_manage_task()
        self.assertEqual(module.TASKS_ROOT, str(Path.home() / "studio" / "hermes" / "tasks"))

    def test_create_command_uses_root_without_legacy_alias(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = temp_dir
            env.pop("HERMES_TASKS_DIR", None)
            steps_file = Path(temp_dir).parent / "root-steps.json"
            steps_file.write_text(json.dumps([{"step_id": "step-1", "title": "Root step",
                                               "objective": "exercise root resolution",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["root input"], "outputs": ["root output"],
                                               "acceptance": ["root output is readable"]}]))
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "create", "root-only-test", "--steps-file", str(steps_file),
                 "--repository-policy", "create-authorized"],
                cwd=SCRIPT.parent,
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn(temp_dir, result.stdout)
            created = list(Path(temp_dir).glob("*.root-only-test-*"))
            self.assertEqual(len(created), 1)
            self.assertTrue((created[0] / ".hermes-task.json").exists())
            for required in ("TASK.md", "README.md", "MEMORY.md", "CHANGELOG.md"):
                self.assertTrue((created[0] / required).is_file(), required)
            memory = (created[0] / "MEMORY.md").read_text(encoding="utf-8")
            self.assertIn("Task identity: root-only-test", memory)
            self.assertNotIn("# MEMORY", memory)

    def test_create_rejects_exact_duplicate_unless_explicitly_allowed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env = os.environ.copy()
            env["HERMES_TASKS_ROOT"] = temp_dir
            steps_file = Path(temp_dir).parent / "duplicate-steps.json"
            steps_file.write_text(json.dumps([{"step_id": "step-1", "title": "Duplicate step",
                                               "objective": "exercise duplicate resolution",
             "execution_mode": "FLAT",
             "brief_role": {"unit_kind": "deliverable", "terminal": True},
             "work_type": "code", "assigned_level": "L1",
             "inputs": ["duplicate input"], "outputs": ["duplicate output"],
                                               "acceptance": ["duplicate output is readable"]}]))
            first = subprocess.run(
                [sys.executable, str(SCRIPT), "create", "duplicate-test", "--steps-file", str(steps_file),
                 "--repository-policy", "create-authorized"],
                check=False, env=env, capture_output=True, text=True,
            )
            self.assertEqual(first.returncode, 0)
            rejected = subprocess.run(
                [sys.executable, str(SCRIPT), "create", "duplicate-test", "--repository-policy", "create-authorized"],
                check=False, env=env, capture_output=True, text=True,
            )
            # v1.7.8 (TF-G13): CAS_CONFLICT is an invalid request (2), no longer an internal error (70).
            self.assertEqual(rejected.returncode, 2)
            self.assertIn("already exists", rejected.stdout)
            allowed = subprocess.run(
                [sys.executable, str(SCRIPT), "create", "duplicate-test", "--allow-duplicate",
                 "--steps-file", str(steps_file), "--repository-policy", "create-authorized"],
                check=False, env=env, capture_output=True, text=True,
            )
            self.assertEqual(allowed.returncode, 0)
            self.assertEqual(len(list(Path(temp_dir).glob("*.duplicate-test-*"))), 2)

    def test_import_is_structured_legacy_refusal(self):
        module = load_manage_task()
        with tempfile.TemporaryDirectory() as temp_dir:
            module.__dict__["TASKS_ROOT"] = temp_dir
            task_name = "20260813-120000.zip-import-a1b2c3"
            task_dir = Path(temp_dir) / task_name
            staging = Path(temp_dir) / "staging" / task_name
            staging.mkdir(parents=True)
            (staging / "TASK.md").write_text("# Task: ZIP import\n", encoding="utf-8")
            (staging / ".hermes-task.json").write_text(
                '{"hash": "a1b2c3", "name": "zip-import"}', encoding="utf-8"
            )
            archive_path = Path(temp_dir) / f"{task_name}.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                for path in staging.rglob("*"):
                    archive.write(path, path.relative_to(staging.parent))

            self.assertFalse(module.cmd_import(str(archive_path)))
            self.assertFalse(task_dir.exists())

    def test_rebuild_is_structured_legacy_refusal(self):
        module = load_manage_task()
        with tempfile.TemporaryDirectory() as temp_dir:
            module.__dict__["TASKS_ROOT"] = temp_dir
            task_name = "20260813-120000.zip-rebuild-d4e5f6"
            archive_path = Path(temp_dir) / f"{task_name}.zip"
            staging = Path(temp_dir) / "staging" / task_name
            staging.mkdir(parents=True)
            (staging / "TASK.md").write_text("# Task: ZIP rebuild\n", encoding="utf-8")
            (staging / ".hermes-task.json").write_text(
                '{"hash": "d4e5f6", "name": "zip-rebuild"}', encoding="utf-8"
            )
            with zipfile.ZipFile(archive_path, "w") as archive:
                for path in staging.rglob("*"):
                    archive.write(path, path.relative_to(staging.parent))

            self.assertFalse(module.cmd_rebuild("d4e5f6"))
            self.assertFalse((Path(temp_dir) / task_name / "TASK.md").exists())
    def test_windows_drive_and_case_insensitive_containment_seam(self):
        module = load_manage_task()
        self.assertTrue(module._paths_within(r"C:\\Tasks", r"c:\\tasks\\20260903.job-a1b2c3", ntpath))
        self.assertFalse(module._paths_within(r"C:\\Tasks", r"C:\\Tasks-evasion\\child", ntpath))
        self.assertFalse(module._paths_within(r"C:\\Tasks", r"D:\\Tasks\\child", ntpath))

    def test_python_entrypoint_uses_windows_venv_layout(self):
        template = (SCRIPT.parent.parent / "templates" / "run.py").read_text(encoding="utf-8")
        self.assertIn('"Scripts" if os.name == "nt" else "bin"', template)
        self.assertIn('"python.exe" if os.name == "nt" else "python"', template)

    def test_import_rejects_zip_path_traversal(self):
        module = load_manage_task()
        with tempfile.TemporaryDirectory() as temp_dir:
            module.__dict__["TASKS_ROOT"] = temp_dir
            archive_path = Path(temp_dir) / "unsafe.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("../../outside.txt", "must not extract")
            self.assertFalse(module.cmd_import(str(archive_path)))
            self.assertFalse((Path(temp_dir).parent / "outside.txt").exists())


if __name__ == "__main__":
    unittest.main()

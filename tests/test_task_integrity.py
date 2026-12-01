import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANAGE = ROOT / "skills" / "task-framework" / "scripts" / "manage_task.py"
INTEGRITY = ROOT / "skills" / "task-artifact-integrity" / "scripts" / "task_integrity.py"


class TaskIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.tasks_root = Path(self.temp.name) / "tasks"
        self.tasks_root.mkdir()
        self.env = os.environ.copy()
        self.env["HERMES_TASKS_ROOT"] = str(self.tasks_root)
        self.env.update({
            "HERMES_SESSION_ID": "test-session",
            "HERMES_DISPATCH_ID": "test-dispatch",
            "HERMES_INFERENCE_MODEL": "test/model",
            "HERMES_INFERENCE_PROVIDER": "test-provider",
            "HERMES_MODEL_RESOLVER": "test-resolver",
        })
        self.steps_file = self.tasks_root / "structured-steps.json"
        self.steps_file.write_text(json.dumps([{
            "step_id": "step-1", "title": "Integrity step",
            "objective": "exercise task artifact integrity", "execution_mode": "FLAT",
            "brief_role": {"unit_kind": "deliverable", "terminal": True},
            "work_type": "code", "assigned_level": "L1",
            "inputs": ["integrity fixture"],
            "outputs": ["integrity result"], "acceptance": ["integrity result is readable"],
        }]))
        subprocess.run(
            [sys.executable, str(MANAGE), "create", "integrity-test", "--desc", "Integrity fixture",
             "--steps-file", str(self.steps_file), "--repository-policy", "create-authorized"],
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        )
        self.task_dir = next(self.tasks_root.glob("*.integrity-test-*"))
        self.task_hash = json.loads((self.task_dir / ".hermes-task.json").read_text())["hash"]

    def tearDown(self):
        self.temp.cleanup()

    def run_integrity(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(INTEGRITY), *args],
            env=self.env,
            check=check,
            capture_output=True,
            text=True,
        )

    def assert_structured_refusal(self, process: subprocess.CompletedProcess[str]) -> dict:
        self.assertNotEqual(process.returncode, 0)
        refusal = json.loads(process.stdout)
        self.assertEqual(refusal["schema"], "error-result")
        self.assertEqual(refusal["version"], "v1")
        self.assertFalse(refusal["ok"])
        self.assertIn(refusal["code"], {"BLOCKED", "LEGACY_ONLY", "LEGACY_NOT_CANONICAL", "NOT_IMPLEMENTED"})
        self.assertEqual(refusal["error_code"], refusal["code"])
        self.assertEqual(refusal["write_set"], [])
        self.assertFalse(refusal["mutation_applied"])
        self.assertNotIn("path", refusal)
        self.assertEqual(refusal["exit_code"], process.returncode)
        return refusal

    def test_audit_accepts_complete_task(self):
        result = json.loads(self.run_integrity("audit", self.task_hash).stdout)
        self.assertTrue(result["ok"])
        self.assertEqual(result["errors"], [])

    def test_audit_rejects_missing_canonical_file(self):
        (self.task_dir / "MEMORY.md").unlink()
        process = self.run_integrity("audit", self.task_hash, check=False)
        self.assert_structured_refusal(process)

    def test_audit_flags_runtime_index_mismatch(self):
        runtime = self.task_dir / "runtime"
        item = runtime / "20260928-demo-item"
        item.mkdir(parents=True)
        (item / "TODO.md").write_text("- [ ] x（验收）\n", encoding="utf-8")
        (runtime / "INDEX.md").write_text(
            "# runtime/ 执行状态总索引\n\n"
            "| 条目 | 状态 | 说明 | 最近更新 |\n"
            "|------|------|------|----------|\n"
            "| 20260928-demo-item | todo | demo | 2026-09-28 12:00 |\n"
            "| 20260928-orphan-entry | done | orphan | 2026-09-28 12:00 |\n",
            encoding="utf-8",
        )
        unregistered = runtime / "20260928-unregistered"
        unregistered.mkdir()
        self.assert_structured_refusal(self.run_integrity("audit", self.task_hash, check=False))

    def test_audit_accepts_consistent_runtime_index(self):
        runtime = self.task_dir / "runtime"
        item = runtime / "20260928-demo-item"
        item.mkdir(parents=True)
        (runtime / "INDEX.md").write_text(
            "| item | status | notes | last updated |\n"
            "|------|--------|-------|--------------|\n"
            "| 20260928-demo-item | done | demo | 2026-09-28 12:00 |\n",
            encoding="utf-8",
        )
        self.assert_structured_refusal(self.run_integrity("audit", self.task_hash, check=False))

    def test_manifest_compare_detects_changes(self):
        destination = Path(self.temp.name) / "destination"
        shutil.copytree(self.task_dir, destination)
        equal = json.loads(self.run_integrity("compare", str(self.task_dir), str(destination)).stdout)
        self.assertTrue(equal["equal"])
        (destination / "README.md").write_text("changed\n", encoding="utf-8")
        process = self.run_integrity("compare", str(self.task_dir), str(destination), check=False)
        self.assertEqual(process.returncode, 1)
        changed = json.loads(process.stdout)
        self.assertIn("README.md", changed["changed"])
    def test_symlink_and_post_flight_cli_allow_relative_contained_input_alias(self):
        (self.task_dir / "input" / "payload").mkdir()
        (self.task_dir / "input" / "alias").symlink_to("payload")
        symlinks = json.loads(self.run_integrity("symlinks", self.task_hash).stdout)
        self.assertTrue(symlinks["ok"])
        self.assertEqual(symlinks["symlinks"][0]["reason"], "relative contained target")
        post_flight = json.loads(self.run_integrity("post-flight", self.task_hash).stdout)
        self.assertTrue(post_flight["ok"])
        self.assertEqual(post_flight["scope"], "task")
        self.assertEqual(post_flight["phase"], "post-flight")

    def test_symlink_cli_rejects_absolute_target(self):
        outside = Path(self.temp.name) / "outside"
        outside.write_text("outside\n", encoding="utf-8")
        (self.task_dir / "input" / "external").symlink_to(outside)
        process = self.run_integrity("symlinks", self.task_hash, check=False)
        self.assert_structured_refusal(process)


if __name__ == "__main__":
    unittest.main()

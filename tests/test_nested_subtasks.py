import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANAGE = ROOT / "skills/task-framework/scripts/manage_task.py"
API = ROOT / "skills/task-framework/scripts/task_api.py"

class NestedSubtaskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.env = os.environ | {"HERMES_TASKS_ROOT": str(self.root)}
        self.env.pop("HERMES_TASKS_DIR", None)
        self.env.update({
            "HERMES_SESSION_ID": "test-session",
            "HERMES_DISPATCH_ID": "test-dispatch",
            "HERMES_INFERENCE_MODEL": "test/model",
            "HERMES_INFERENCE_PROVIDER": "test-provider",
            "HERMES_MODEL_RESOLVER": "test-resolver",
            "HERMES_REPOSITORY_BOOTSTRAP_POLICY": "create-authorized",
        })
        self.steps_file = self.root / "structured-steps.json"
        self.steps_file.write_text(json.dumps([{
            "step_id": "step-1", "title": "Execute task step",
            "objective": "execute the task step",
            "execution_mode": "FLAT",
            "brief_role": {"unit_kind": "deliverable", "terminal": True},
            "work_type": "code", "assigned_level": "L1",
            "inputs": ["task input"],
            "outputs": ["task output"], "acceptance": ["task output is readable"],
        }]))
        subprocess.run([sys.executable, str(MANAGE), "create", "parent", "--desc", "Parent",
                        "--steps-file", str(self.steps_file)], env=self.env, check=True,
                       capture_output=True, text=True)
        self.parent = next(self.root.glob("*.parent-*"))
        self.phash = json.loads((self.parent / ".hermes-task.json").read_text())["hash"]

    def tearDown(self):
        self.temp.cleanup()

    def run_manage(self, *args, check=True):
        return subprocess.run([sys.executable, str(MANAGE), *args], env=self.env, check=check, capture_output=True, text=True)

    def run_api(self, *args, check=True):
        return subprocess.run([sys.executable, str(API), *args], env=self.env, check=check, capture_output=True, text=True)

    def create_task(self, name, description=None, parent=None, check=True):
        args = ["create", name, "--steps-file", str(self.steps_file)]
        if description:
            args.extend(["--desc", description])
        if parent:
            args.extend(["--parent", parent])
        return self.run_manage(*args, check=check)

    def test_create_describe_and_root_index_containment(self):
        result = self.create_task("child", "Child", self.phash)
        child = next((self.parent / "subtasks").glob("*.child-*"))
        self.assertRegex(child.name, r"^\d{8}-\d{6}\.child-[a-z0-9]{6}$")
        meta = json.loads((child / ".hermes-task.json").read_text())
        self.assertEqual(meta["parent_hash"], self.phash)
        self.assertEqual(meta["parent_path"], self.parent.name)
        self.assertTrue(meta["is_subtask"])
        chash = meta["hash"]
        described = json.loads(self.run_api("describe", chash).stdout)
        self.assertEqual(described["parent"]["hash"], self.phash)
        parent_view = json.loads(self.run_api("describe", self.phash).stdout)
        self.assertEqual(parent_view["children"][0]["hash"], chash)
        root_list = self.run_manage("list").stdout
        self.assertIn("parent-", root_list)
        self.assertNotIn(child.name, root_list)
        # Phase 3 keeps root indexes as guarded projections; the legacy
        # TASKS.md writer is deliberately not invoked by bootstrap.
        self.assertFalse((self.root / "TASKS.md").exists())
        self.assertEqual(result.returncode, 0)

    def test_invalid_or_nested_parent_rejected_without_writes(self):
        bad = self.run_manage("create", "orphan", "--parent", "ffffff", check=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(list(self.root.glob("*.orphan-*")))
        self.create_task("child", parent=self.phash)
        child = next((self.parent / "subtasks").glob("*.child-*"))
        chash = json.loads((child / ".hermes-task.json").read_text())["hash"]
        nested = self.run_manage("create", "grandchild", "--parent", chash, check=False)
        self.assertNotEqual(nested.returncode, 0)
        self.assertFalse(list(child.glob("subtasks/*.grandchild-*")))

    def test_status_and_reset_preserve_input(self):
        self.create_task("child", parent=self.phash)
        child = next((self.parent / "subtasks").glob("*.child-*"))
        chash = json.loads((child / ".hermes-task.json").read_text())["hash"]
        (child / "input/source.txt").write_text("keep")
        (child / "output/logs/generated.txt").write_text("remove")
        status = self.run_manage("status", chash, "done", check=False)
        self.assertNotEqual(status.returncode, 0)
        self.assertEqual(json.loads(status.stdout)["code"], "BLOCKED")
        before = (child / "TASK.md").read_bytes()
        reset = self.run_manage("reset", chash, check=False)
        self.assertNotEqual(reset.returncode, 0)
        self.assertEqual(json.loads(reset.stdout)["code"], "NOT_IMPLEMENTED")
        self.assertEqual((child / "TASK.md").read_bytes(), before)
        self.assertEqual((child / "input/source.txt").read_text(), "keep")
        self.assertTrue((child / "output/logs/generated.txt").exists())

    def test_parent_view_and_scoped_list_discover_children(self):
        self.create_task("child", parent=self.phash)
        child = next((self.parent / "subtasks").glob("*.child-*"))
        self.assertIn(child.name, self.run_manage("view", self.phash).stdout)
        self.assertIn(child.name, self.run_manage("list", self.phash).stdout)

    def test_legacy_child_name_is_migrated_and_resolved_without_touching_input(self):
        child = self.parent / "subtasks" / "oidc-client-error-diagnostics-5283c1"
        child.mkdir(parents=True)
        (child / "TASK.md").write_text(
            "# Task: oidc-client-error-diagnostics\n\n"
            "## Status\n\ncompleted\n\n## Goal\n\nLegacy child\n"
        )
        (child / "input").mkdir()
        source = child / "input" / "fixture.txt"
        source.write_text("must remain unchanged")
        (child / ".hermes-task.json").write_text(json.dumps({
            "hash": "5283c1", "name": "oidc-client-error-diagnostics",
        }))

        def snapshot(root):
            return {
                str(path.relative_to(root)): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }

        before = snapshot(self.root)
        for identifier in ("5283c1", "oidc-client-error-diagnostics", str(child)):
            process = self.run_api("describe", identifier, check=False)
            self.assertNotEqual(process.returncode, 0)
            refusal = json.loads(process.stdout)
            self.assertEqual(refusal["schema"], "error-result")
            self.assertEqual(refusal["version"], "v1")
            self.assertFalse(refusal["ok"])
            self.assertIn(refusal["code"], {"LEGACY_ONLY", "BLOCKED", "LEGACY_NOT_CANONICAL", "NOT_IMPLEMENTED"})
            self.assertEqual(refusal["error_code"], refusal["code"])
            self.assertEqual(refusal["write_set"], [])
            self.assertFalse(refusal["mutation_applied"])
            self.assertNotIn("path", refusal)
            self.assertEqual(refusal["exit_code"], process.returncode)
            self.assertEqual(snapshot(self.root), before)

        self.assertIn(child.name, self.run_manage("view", self.phash).stdout)
        self.assertIn(child.name, self.run_manage("list", self.phash).stdout)

        input_before = source.read_bytes()
        parent_task = (self.parent / "TASK.md").read_text()
        (self.parent / "TASK.md").write_text(
            parent_task + f"\nLegacy child: subtasks/{child.name}\n")
        (self.parent / "README.md").write_text(f"legacy={child.name}\n")
        (child / "MEMORY.md").write_text(f"legacy={child.name}\n")
        (child / "CHANGELOG.md").write_text(f"legacy={child.name}\n")
        before_reindex = snapshot(self.root)
        result = self.run_manage("reindex", check=False)
        self.assertNotEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "runtime-result")
        self.assertEqual(payload["version"], "v1")
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["readback"])
        self.assertFalse(payload["mutation_applied"])
        self.assertEqual(payload["write_set"], [])
        self.assertNotEqual(payload["exit_code"], 0)
        self.assertEqual(payload["mode"], "Q")
        self.assertTrue(child.exists())
        self.assertEqual(snapshot(self.root), before_reindex)
        self.assertEqual((child / "input" / "fixture.txt").read_bytes(), input_before)
        self.assertFalse((self.root / "TASKS.md").exists())
        self.assertIn(f"subtasks/{child.name}", (self.parent / "TASK.md").read_text())
        for artifact in (self.parent / "README.md", child / "MEMORY.md", child / "CHANGELOG.md"):
            self.assertIn(child.name, artifact.read_text())

    def test_symlinked_legacy_child_is_not_discovered(self):
        outside = Path(tempfile.mkdtemp())
        try:
            (outside / "TASK.md").write_text("# Task: outside")
            link = self.parent / "subtasks" / "legacy-link-aaaaaa"
            link.parent.mkdir(parents=True, exist_ok=True)
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            self.assertNotIn("legacy-link-aaaaaa", self.run_manage("list", self.phash).stdout)
            result = self.run_api("describe", str(link), check=False)
            self.assertNotEqual(result.returncode, 0)
        finally:
            import shutil
            shutil.rmtree(outside)

if __name__ == "__main__":
    unittest.main()

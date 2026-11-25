import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "skills/task-framework/scripts/todo_lifecycle.py"
spec = importlib.util.spec_from_file_location("todo_lifecycle", MODULE)
todo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(todo)


class TodoLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.task = Path(self.temp.name)
        (self.task / "TASK.md").write_text(
            "# Task: example\n\n## TODO\n\n"
            "| ID | Requirement | Source | Timestamp | Status | Scope decision | Routed task / checklist |\n"
            "|---|---|---|---|---|---|---|\n\n"
            "## Checklist\n\n- [ ] Phase 1 — existing work\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def assert_refused(self, result):
        self.assertFalse(result["ok"])
        self.assertFalse(result["mutation_applied"])
        self.assertNotEqual(result["exit_code"], 0)
        self.assertIn(result["code"], {"NOT_IMPLEMENTED", "LEGACY_BYPASS", "LEGACY_ONLY"})

    def test_intake_records_required_fields_and_open_state(self):
        before = (self.task / "TASK.md").read_bytes()
        item = todo.add_todo(self.task, "Support a newly discovered case", "phase 1 post-flight")
        self.assert_refused(item)
        self.assertEqual((self.task / "TASK.md").read_bytes(), before)

    def test_continuous_route_decomposes_into_checklist(self):
        before = (self.task / "TASK.md").read_bytes()
        item = todo.update_todo(self.task, "todo-1", "continuous", "Phase 1b — refine validation")
        self.assert_refused(item)
        self.assertEqual((self.task / "TASK.md").read_bytes(), before)

    def test_nested_and_top_level_route_are_explicit(self):
        for scope, outcome in (("nested", "subtasks/child-123456"), ("top-level", "20260903-new-task-123456")):
            item = todo.update_todo(self.task, f"todo-{1 if scope == 'nested' else 2}", scope, outcome)
            self.assert_refused(item)

    def test_cancelled_and_blocked_require_explicit_outcome(self):
        item = todo.set_terminal(self.task, "todo-1", "cancelled", "")
        self.assert_refused(item)
        item = todo.set_terminal(self.task, "todo-1", "cancelled", "Duplicate of existing requirement")
        self.assert_refused(item)

    def test_open_todo_is_not_silently_finalized(self):
        before = (self.task / "TASK.md").read_bytes()
        self.assert_refused(todo.add_todo(self.task, "Still needs classification", "phase 2"))
        text = (self.task / "TASK.md").read_text()
        self.assertEqual(todo.parse_todos(text), [])
        self.assertNotIn("completed", text)
        self.assertEqual((self.task / "TASK.md").read_bytes(), before)

    def test_pipe_values_round_trip_and_finalized_rows_cannot_change(self):
        before = (self.task / "TASK.md").read_bytes()
        self.assert_refused(todo.add_todo(self.task, "Requirement | with a pipe", "review | post-flight"))
        parsed = todo.parse_todos((self.task / "TASK.md").read_text())
        self.assertEqual(parsed, [])
        self.assert_refused(todo.set_terminal(self.task, "todo-1", "blocked", "Waiting for API decision"))
        self.assert_refused(todo.update_todo(self.task, "todo-1", "continuous", "Phase 2"))
        self.assertEqual((self.task / "TASK.md").read_bytes(), before)

    def test_malformed_rows_are_reported(self):
        text = (self.task / "TASK.md").read_text()
        text = text.replace("|---|---|---|---|---|---|---|", "|---|---|---|---|---|---|---|\n| todo-1 | incomplete | source | timestamp | open |")
        self.assertTrue(todo.validate_todos(text))

    def test_reconcile_repeated_return_is_idempotent_and_routes_new_todo(self):
        result = {"result_id": "l1-1", "status": "completed", "discovered_todos": [
            {"requirement": "New checklist work", "source": "L1 post-flight", "scope": "continuous", "outcome": "Phase 2b"}
        ]}
        first = todo.reconcile_return(self.task, result)
        self.assert_refused(first)
        second = todo.reconcile_return(self.task, result)
        self.assert_refused(second)
        self.assertEqual(len(todo.parse_todos((self.task / "TASK.md").read_text())), 0)

    def test_reconcile_does_not_complete_with_pending_checklist(self):
        waiting = todo.reconcile_return(self.task, {"result_id": "l1-checklist-pending", "status": "completed"})
        self.assert_refused(waiting)


        result = {"result_id": "l1-2", "discovered_todos": [
            {"requirement": "Waiting work", "source": "review", "scope": "nested", "depends_on": ["Phase 9"]}
        ]}
        waiting = todo.reconcile_return(self.task, result)
        self.assert_refused(waiting)
        self.assertEqual(todo.parse_todos((self.task / "TASK.md").read_text()), [])

    def test_reconcile_terminal_states_are_explicit(self):
        blocked = todo.reconcile_return(self.task, {"result_id": "l1-block", "status": "blocked", "reason": "decision needed"})
        self.assert_refused(blocked)
        (self.task / "TASK.md").write_text((self.task / "TASK.md").read_text().replace("- [ ] Phase 1", "- [x] Phase 1"))
        complete = todo.reconcile_return(self.task, {"result_id": "l1-done", "status": "completed"})
        self.assert_refused(complete)

    def test_reconcile_classifier_can_route_nested_and_top_level(self):
        result = {"result_id": "l1-classify", "discovered_todos": [
            {"requirement": "Related child", "source": "worker"},
            {"requirement": "Unrelated task", "source": "worker"},
        ]}
        routed = todo.reconcile_return(self.task, result, lambda item: "nested" if item["requirement"] == "Related child" else "top-level")
        self.assert_refused(routed)


if __name__ == "__main__":
    unittest.main()

# Changelog — task-nested-subtask-lifecycle

## 2026-12-02 00:54:30 — v1.3.0

- feat: add DIRECT, FLAT, and HIERARCHICAL child-admission modes.
- feat: require independent execution-mode and brief dimensions before child creation.
- fix: separate task-DAG nesting from conversation depth.
- fix: require L0 confirmation for HIERARCHICAL L2 child creation and prohibit L3/deeper conversations.
- fix: reject invalid brief/work-type combinations before child, receipt, event, or projection writes.

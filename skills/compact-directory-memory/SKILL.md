---
author: Hauzer S. Lee
category: software-development
description: Own directory memory and changelog formats without owning task runtime state.
license: MIT
metadata:
  hermes:
    scenes:
    - hermes
    - coding
    tags:
    - memory
    - changelog
    - directory-context
    - hierarchical-memory
    - task-framework
    relations:
    - type: complemented_by
      target: task-context-storage
      properties:
        reason: task-context-storage routes facts among persistence layers; this skill owns directory formats and hierarchy
        strength: strong
    - type: complemented_by
      target: task-framework
      properties:
        reason: task-framework owns task lifecycle and control-plane facts; this skill owns memory/changelog/context representation
        strength: strong
name: compact-directory-memory
platforms:
- linux
- macos
version: 3.1.0
---

# Compact Directory Memory

Use this skill for the format, hierarchy, read/write timing, and fact-compression rules of directory context: `MEMORY.md`, `CHANGELOG.md`, and nested `memories/` directories. It keeps durable context compact without turning context files into task runtime state.

`task-framework` owns task lifecycle and control-plane operations. Canonical runtime facts are the task contract, accepted events, reducer output, receipts, and evidence; this skill does not replace or reproduce that pipeline.

## Scope and ownership boundary

This skill owns only:

- `MEMORY.md` and `CHANGELOG.md` content formats;
- flat and hierarchical directory layout, including `memories/`;
- when context is read and when stable facts or history are written;
- compression and routing of durable facts versus chronological observations.

This skill does not own task creation, lifecycle, canonical status, checklists, runtime indexes, event appends, reducers, receipts, evidence, authorization, CAS, journals, recovery, or final acceptance. It does not treat `MEMORY.md`, `CHANGELOG.md`, `TASK.md`, `TASKS.md`, metadata, `INDEX`, or inbox views as canonical runtime facts. Human-facing files are context or projections unless an explicitly cited runtime contract says otherwise.

For lifecycle, projection, guarded mutation, receipt/readback, and recovery rules, load [`task-framework/SKILL.md`](../task-framework/SKILL.md) and the applicable references:

- [`canonical-runtime-contract.md`](../task-framework/references/canonical-runtime-contract.md)
- [`lifecycle-and-state-machine.md`](../task-framework/references/lifecycle-and-state-machine.md)
- [`command-and-legacy-reference.md`](../task-framework/references/command-and-legacy-reference.md)

## Context pair

| File | Meaning | Update mode |
|------|---------|-------------|
| `MEMORY.md` | Stable expected-state facts, constraints, paths, interfaces, and conventions | Replace stale facts; keep compact |
| `CHANGELOG.md` | Chronological operations, decisions, observed verification, failures, and next steps | Append; never rewrite history |

Transient runtime status never belongs in `MEMORY.md`. Execution history belongs in `CHANGELOG.md`, but a changelog entry is context history, not a runtime state transition, receipt, or completion claim.

## `MEMORY.md` format

```text
<one declarative fact paragraph>

§

<another declarative fact paragraph>

§

🔴 <critical invariant>
```

Rules:

- Write one fact per paragraph, separated by `§` on its own line.
- Use no headings, tables, tags, or frontmatter.
- Use declarative facts, not instructions.
- Use `🔴` only for enforced invariants.
- Remove or replace stale facts instead of retaining historical versions.
- Prefer expected configuration and durable constraints over transient observations.
- Keep reusable procedures in skills, not `MEMORY.md`.
- Do not write transient status, checklist progress, event claims, receipt claims, or acceptance claims here.

## `CHANGELOG.md` format

Append chronological entries with the newest entry at the bottom:

```markdown
## YYYY-MM-DD HH:MM:SS

**Operation:** What happened.
**Reason:** Why this approach was selected.
**Artifacts:** Files, repositories, or outputs changed.
**Verification:** Commands/checks and real results.
**Blockers:** Unresolved problems, if any.
**Next step:** Exact continuation point for another session.
```

Raw command output belongs in `output/logs/` or another log directory, not in `CHANGELOG.md`. A `CHANGELOG.md` entry records observed work; it does not authorize a mutation or establish canonical task status.

## Flat layout

```text
<entity>/
├── MEMORY.md
└── CHANGELOG.md
```

Use this for one project, task, subsystem, or other cohesive context entity. The layout does not grant this skill ownership of the entity's task lifecycle.

## Hierarchical layout

Use this when multiple sessions modify distinct subsystems under one long-running task or project:

```text
<entity>/
├── MEMORY.md
├── CHANGELOG.md
└── memories/
    └── <sub-system>/
        ├── MEMORY.md
        └── CHANGELOG.md
```

Subsystem names are lowercase kebab-case. Every subsystem directory contains both files.

### Root versus subsystem context

- Root `MEMORY.md`: entity identity, context map, cross-subsystem facts, and shared interfaces.
- Root `CHANGELOG.md`: concise cross-subsystem history with references to affected subsystem logs.
- Subsystem `MEMORY.md`: facts owned only by that subsystem.
- Subsystem `CHANGELOG.md`: detailed work history for that subsystem.

Root files summarize and synthesize context; they are not a canonical task index, status store, checklist, event log, receipt, or evidence store. A `memories/` directory is a context hierarchy, not a second task control plane.

## Read protocol

Before changing a hierarchical context entity:

1. Read root `MEMORY.md` completely.
2. Read recent relevant root `CHANGELOG.md` entries.
3. Identify the target subsystem without expanding the task scope.
4. Read that subsystem's `MEMORY.md` completely.
5. Read recent relevant entries from its `CHANGELOG.md`.

If the requested operation concerns task status, lifecycle, scope authorization, completion, reset, cleanup, or recovery, resolve the task-framework contract and event state before editing context files.

## Write protocol

After a verified context change:

1. Update subsystem `MEMORY.md` only when stable facts changed.
2. Append subsystem `CHANGELOG.md` with the operation, reason, artifacts, verification, blockers, and exact next step.
3. Update root `MEMORY.md` only when cross-subsystem context changed.
4. Append a concise root `CHANGELOG.md` summary naming affected subsystem logs.
5. Do not infer task completion, canonical status, or lifecycle transition from these writes.

Keep the two channels distinct: stable expected state goes to `MEMORY.md`; chronological observed work goes to `CHANGELOG.md`. Do not copy transient runtime status into either file.

## Reset and cleanup boundary

Preserving `MEMORY.md`, `CHANGELOG.md`, and `memories/` is the context-retention principle when an authorized task-framework operation performs reset or cleanup. This skill does not provide a reset writer, cleanup command, direct deletion procedure, or migration/archive behavior.

Any reset or cleanup must first pass task-framework's guarded mutation, authorization and target-scope checks, expected-state/CAS checks, and journal/recovery rules; it must produce the required receipt/evidence and read back the resulting bytes and projections. On a partial write or readback conflict, preserve available event/receipt evidence, mark the required recovery state, and do not silently retry, delete, roll back facts, or claim success.

Never use direct cleanup, recursive deletion such as `rm -rf`, the old reset writer, a legacy status writer, or an implicit index writer as a substitute for the task-framework contract. Context preservation does not authorize bypassing the control plane.

## Execution Focus and Convergence

Keep context整理 and memory compression to one bounded objective, one explicit acceptance boundary, and one evidence artifact. Do not enlarge the task scope, redesign the task pipeline, or treat a follow-up as completed work. Record an unresolved adjacent issue as a follow-up in the appropriate changelog/context record and route lifecycle or control-plane work to task-framework.

For detailed scope, budget, finding classification, continuation, and convergence rules, load [Execution Focus and Convergence](../task-framework/references/lifecycle-and-state-machine.md#execution-focus-and-convergence). For guarded status or mutation questions, use the task-framework references above rather than copying their full pipeline here.

## Relationship to `task-context-storage`

`task-context-storage` routes facts among global memory, task `MEMORY.md`, task `CHANGELOG.md`, and raw logs. This skill supplies the concrete directory formats and hierarchy it references. The routing rule remains:

- stable expected state → `MEMORY.md`;
- chronological observed work, decisions, verification, blockers, and next step → `CHANGELOG.md`;
- raw output and traces → the task's log area.

## Relationship to `changelog`

The continuous `CHANGELOG.md` in this skill preserves cross-session context. The separate `changelog` skill creates immutable `changelog/<timestamp>.<topic>.md` delivery records. They are complementary and must not replace each other.

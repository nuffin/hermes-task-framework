---
author: Hermes Agent
category: software-development
description: 'Task directory naming conventions — timestamp representation, timezone and
  parsing boundaries, plus self-explanatory task-name guidance. Timestamp strings are
  projections and never a substitute for canonical lifecycle evidence.'
license: MIT
metadata:
  hermes:
    relations:
    - properties:
        reason: Called during task creation for representation and naming guidance
        strength: strong
      target: task-framework
      type: used_in_workflow
    scenes:
    - hermes
    tags:
    - task-management
    - naming-convention
    - timestamp
    - timezone
    - hermes
    - directory
    - workflow
name: task-timestamp-convention
platforms:
- linux
- macos
version: 1.2.0
---

# Task Timestamp and Naming Conventions

This skill governs timestamp/date/timezone representation, parsing, display,
comparability, and task-name content. It does not define a second lifecycle
authority. Canonical event ordering, epoch, attempt, receipt, and readback are
owned by the task-framework contract and its evidence path; consult the
[canonical runtime contract](../task-framework/references/canonical-runtime-contract.md)
and [lifecycle/state reference](../task-framework/references/lifecycle-and-state-machine.md)
for those questions.

## 1. Filename timestamp: local display convention

For task-directory names, retain the existing local wall-clock convention:
`YYYYMMDD-HHMMSS` in the configured local timezone (the suite's documented
example is UTC+8), followed by a descriptive name and, where required by the
framework, the task identity suffix:

```text
YYYYMMDD-HHMMSS.<system-or-domain>-<deliverable-type>-<hash6>/
```

```bash
# Local display timestamp; this is not a canonical lifecycle event time.
TS=$(date +"%Y%m%d-%H%M%S")
```

Do not replace the filename convention with UTC merely to make a directory name
look canonical, and do not treat the local filename timestamp as an event,
completion, acceptance, or release timestamp. If the intended local timezone is
unknown or unavailable, do not silently substitute another zone: use
`UNKNOWN`/`PENDING` for the unresolved interpretation and obtain the configured
zone before relying on the display value.

## 2. Name: self-explanatory content

The task name after the timestamp must describe both the system/domain and the
deliverable type. Generic terms such as `architecture-diagram`, `analysis`, or
`research` alone are not acceptable.

### Pattern

```text
<system-or-domain>-<deliverable-type>
```

### Good vs bad examples

| Bad (too generic) | Good (self-explanatory) |
|---|---|
| `system-architecture-diagram` | `<system-name>-architecture` |
| `api-design` | `eir-health-data-api-design` |
| `bug-fix` | `user-service-login-500-error-fix` |
| `code-review` | `heart-health-backend-PR-42-review` |
| `research` | `memory-retrieval-trigger-mechanisms-research` |

Task names appear in directory listings and index/navigation views. The name
should provide useful routing context without pretending to contain lifecycle
state. A simple one-off action that lives in the task root for less than 24
hours may use a short name; anything expected to persist longer should follow
the pattern above.

## 3. Time vocabulary and boundaries

Use the following distinctions instead of calling every time value a
'timestamp':

| Term | Meaning and safe use |
|---|---|
| `instant` | A point on the UTC timeline, represented with `Z` or an explicit UTC offset. It is a representation of a point, not proof of a lifecycle transition. |
| `observed_at` | When an observer measured or saw a value. It describes observation context; it does not rewrite when the source event occurred. |
| `occurred_at` | When the source/domain event is asserted to have occurred. Treat it as canonical only when the task contract/event evidence binds and validates it. |
| `recorded_at` | When a writer recorded a fact. It is distinct from the fact's occurrence and cannot replace the event ordering contract. |
| `received_at` | When a receiver accepted the bytes or message. It is transport context, not source occurrence. |
| `receipt_time` | When a receipt/result was materialized or persisted. Receipt identity, bindings, and readback evidence—not this value alone—establish operation success. |
| `wall-clock time` | Calendar time from a system clock. It can jump, drift, or move backwards; use it for display only unless the contract explicitly binds it. |
| `monotonic elapsed duration` | A non-decreasing duration measured by a monotonic clock. It is suitable for elapsed-time budgets, never for a calendar instant or cross-process event ordering. |
| `filesystem mtime` | Filesystem metadata for a path's last modification observation. It is not task state, event time, completion evidence, acceptance, or release evidence. |
| `Git commit time` | Commit author/committer metadata. It records Git history metadata and does not equal task event time, receipt time, acceptance time, or release time. |

Canonical ordering is established by the task-framework contract/evidence:
event facts and their accepted ordering, epoch and attempt bindings, receipts,
and readback evidence. Timestamp convention supplies only representation,
parsing, display, and comparability rules. Equal or out-of-order wall-clock
values do not create, reorder, or complete lifecycle events.

## 4. Representation and parsing rules

- For standalone instants, use ISO-8601/RFC-3339 style with `T` and either
  `Z` or an explicit numeric UTC offset, for example
  `2026-11-26T12:34:56.123Z` or `2026-11-26T20:34:56.123+08:00`.
- Preserve the supplied offset and stated precision when retaining source
  facts. Convert to UTC only as a derived comparison/display operation; do not
  overwrite the source spelling or change an asserted fact silently.
- The directory display convention is second precision (`YYYYMMDD-HHMMSS`).
  Event, receipt, and evidence precision remains contract-defined; do not
  invent fractional digits or infer ordering from omitted precision.
- Compare instants only after their timezone/offset is known and parsing has
  succeeded. Compare local filename displays as local displays, not as
  canonical instants, unless a separate authoritative timezone binding exists.
- Missing timezone on a value that is meant to be an instant, parse failure,
  impossible calendar value, clock skew, time going backwards, or conflicting
  duplicate timestamps must fail closed or remain explicitly `UNKNOWN`/
  `PENDING`. Do not silently assume local time, add an offset, clamp a value,
  sort by appearance, or otherwise normalize away the uncertainty.
- Repeated timestamps can be displayed as repeated values, but they do not
  establish order. If canonical event identity/order is absent or conflicts
  with the timestamp, preserve the conflict and block any completion,
  acceptance, or release conclusion that depends on time ordering.
- A monotonic duration may be reported with its measurement origin and scope;
  never serialize it as an ISO instant or use it as a cross-machine timestamp.

## 5. Projections, navigation, and evidence priority

Timestamps embedded in filenames/directories, `CHANGELOG.md`, `README.md`,
`INDEX`/`TASKS.md`, or task metadata are navigation, projection, or context.
They may help a reader locate material, but they cannot establish canonical
state. Canonical events, receipts, evidence bindings, and readback take
priority; a projection that disagrees with them is stale, invalid, or
unresolved. The same rule applies to filesystem mtime and Git commit time.

Never infer any of the following from a local clock, filename string, mtime,
Git time, lexical filename order, or log display order:

- event ordering, epoch, attempt, or causal precedence;
- task completion, acceptance, review, or release;
- that a receipt exists, is complete, or binds the expected artifact;
- that a projection is coherent or has been read back successfully.

When time data conflicts with canonical contract/evidence, retain the original
values and report the conflict as `UNKNOWN`/`PENDING` or a failed validation;
do not repair the fact by rewriting timestamps.

## Execution Focus

- **Problem Kernel:** Keep timestamp and filename rules useful for human
  navigation and safe comparison without allowing them to become lifecycle
  state or completion proof.
- **Bounded normalization/validation:** Preserve source values; validate
  timezone, ISO-8601/offset syntax, precision, parseability, and comparability.
  Normalize only as an explicitly derived view and fail closed on ambiguity.
- **No scope expansion:** Do not change task lifecycle, event schema, runtime,
  CLI, indexing, storage, Git, or release behavior here.
- **Blocker-only remediation:** Correct only in-scope timestamp, timezone,
  parsing, display, or naming blockers; record unresolved conflicts instead of
  inventing ordering.
- **Handoff/closeout:** State the changed convention, unresolved
  `UNKNOWN`/`PENDING` items, and the authoritative contract/evidence path for
  the next operator. A filename or mtime is not a closeout receipt.

## Related

- [task-framework](../task-framework/SKILL.md) — lifecycle and container owner
- [task-directory-layout](../task-framework/references/task-directory-layout.md) —
  projection and path boundaries
- [command-and-legacy-reference](../task-framework/references/command-and-legacy-reference.md) —
  command and legacy-writer boundaries

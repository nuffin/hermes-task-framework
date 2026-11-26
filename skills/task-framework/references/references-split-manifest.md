# References split manifest

This manifest records the Phase 2 split outputs. Each semantic ID is assigned exactly once below; the entry-point file retains routing for its assigned disposition and references retain detailed authority for theirs. `references-split-manifest.md` and `references-split-verification.md` are excluded from this table’s self-referential file hash inventory.

| File | Semantic IDs | Authority | Applicable scenes / minimum loading | Bytes | Lines | SHA-256 |
|---|---|---|---|---:|---:|---|
| `SKILL.md` | SEM-009 | Phase 2 entry point; route-only authority for compact contract and minimum command index | ordinary task/query; all scenes; load references only when routed | 13180 | 139 | `4d9e39e45967f84c6a5ffdb6025a1ca5022ec8314ecd46e9d27a4f9887afbaef` |
| `references/canonical-runtime-contract.md` | SEM-005, SEM-019, SEM-027, SEM-031, SEM-034 | normative documentation of implementation-backed canonical ownership, guarded mutation, receipt/readback, and fail-closed recovery | lifecycle mutation; evidence/readback; projection conflict | 2794 | 25 | `2aa03e3c23639761f446d1f5d42a9a7e3c74fed9556d9360c20de9ee41c0e927` |
| `references/lifecycle-and-state-machine.md` | SEM-013, SEM-014, SEM-015, SEM-017, SEM-024, SEM-025, SEM-032, SEM-033 | normative documentation of evidenced lifecycle events, completion/review, continuation, TASK/TODO projections, and bounded creation | lifecycle/review; completion; continuation; TODO/creation | 15662 | 193 | `8fb8887196d03116ce6666a81b9d6d380b4062ef42c3119eee9039d6de8bbdcd` |
| `references/command-and-legacy-reference.md` | SEM-006, SEM-008, SEM-016, SEM-018, SEM-021, SEM-022 | implementation-backed exact command/event/receipt index and legacy refusal boundary | command selection; Q/W/refusal; legacy wrapper questions | 3804 | 41 | `a6d03c403448173bf65d65590e906ad57c3cbe6fd24f3fee2cda2372b54a807b` |
| `references/execution-and-runner.md` | SEM-010, SEM-011, SEM-012, SEM-020 | methodology plus implementation-backed structured NOT_IMPLEMENTED runner boundary | runner; execution strategy; unsupported phases | 1780 | 17 | `f0f229cca63eeba32cd9d23009b63266f5b9396c8acb09b112eac6c2395597d0` |
| `references/task-directory-layout.md` | SEM-001, SEM-002, SEM-004, SEM-007 | bounded path/layout and projection description with unresolved policy explicitly pending | root/path/layout; task directory questions | 2122 | 21 | `1a7dd20b0894c170b9cbc2a624cccbec7930d95b3d89a742443c3b4e58f1e8b2` |
| `references/task-memory-and-subtasks.md` | SEM-028, SEM-029 | bounded correction and pending boundary for memory/changelog ownership and nested-task automation | memory; changelog; nested task; automatic triggers | 1700 | 15 | `bde9d9e4dbefbdfa0c1b90075d4009b71db934749864cf8c2ada1bdfa671b265` |
| `references/migration-and-archive.md` | SEM-003, SEM-023, SEM-026, SEM-035 | refusal/pending boundary for relocation, rename, archive, import/export, phase-directory moves, and refs | migration; archive; relocation; named outputs/refs | 1613 | 15 | `2f4dbc950e338f3a035b95855958f53beeef786e7c23eecba2b58a52e981a03d` |
| `references/pitfalls.md` | SEM-030 | normative fail-closed safety guidance and historical correction boundaries | workaround review; authority conflicts; safety checks | 1967 | 21 | `db9b152ddbba364b63a06a91aac7b78df3b82848077be504cf79b33b8b4e1819` |
| `references/references-split-verification.md` | — | static/read-only evidence record for this split | verification only; do not load as task guidance | 5099 | 52 | `3c1bf190196f9cf63b7f0f63e77a8306033eb2bb73374719b1cfd75ee7abbaf2` |

## Minimum loading sets

- ordinary task/query: `SKILL.md` only.
- lifecycle/review task: `SKILL.md` + `references/canonical-runtime-contract.md` + `references/lifecycle-and-state-machine.md`.
- video/domain task: `SKILL.md` only plus the explicit pending note; no Phase 2 video-domain reference was created or routed.
- migration/archive task: `SKILL.md` + `references/migration-and-archive.md`.

Pre-existing reference files outside this Phase 2 set are preserved unchanged and are not normative routes of this split. The source disposition remains the authority for material marked pending, unknown, historical, or second-stage. This manifest does not claim release approval.

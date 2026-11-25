Before-edit SHA256
bb1f008537e08ee9e0da5a874972e0835c1171bb43f8361d558b173bfcac4948  skills/task-framework/SKILL.md
26c54e13f9868121452fbc68b69c4913a2eeb47b2874039b92a58e1c7d188ef5  skills/task-framework/references/lifecycle-and-state-machine.md

Change summary: Added the concise Execution Focus and Convergence methodology section and routed it from the task-framework lifecycle/reference table. Preserved canonical contract/event ownership, Q-mode recovery markers, repair-check/repair-fill-plan, reconcile, canonical status, and legacy-writer prohibitions. No runtime, CLI, schema, registry, or test implementation claim was added.
Runtime claim: Methodology documentation only; no runtime, CLI, schema, registry, test, deploy, or release claim.
Iterations: 1 bounded editing iteration; no blocker-only rework.
Time: single bounded execution window; hard cap 25 iterations / 30 minutes.
Review rounds: 0 derived reviewer rounds; max 1 bounded self-check, performed below.
Allowed paths: skills/task-framework/SKILL.md; skills/task-framework/references/lifecycle-and-state-machine.md; task-framework-execution-focus-fix.md.
Deliverable: task-framework-execution-focus-fix.md plus the two authorized documentation edits.
Findings: OUT_OF_SCOPE: The supplied command blocks name references/lifecycle-and-state-machine.md at the worktree root, while the authorized file is skills/task-framework/references/lifecycle-and-state-machine.md; no extra path was created. OUT_OF_SCOPE: Pre-existing unrelated worktree changes make the only-allowed-paths and forbidden-added-diff gates fail; no rework was applied to those paths. IN_SCOPE_SHOULD_FIX: none. FOLLOW_UP: none. UNKNOWN: none.
Evidence: Before/after SHA256 records and bounded verification status are maintained in this artifact.
Verification: The requested before-edit command emitted the SKILL hash and failed to resolve its root-level lifecycle path; the lifecycle baseline hash above was recovered from the unchanged pre-edit bytes. Corrected-path checks: Problem Kernel fields PASS; scope/non-goals and no-expansion wording PASS; bounded budget fields PASS; no-architecture-expansion wording PASS; blocker-only review and structured handoff wording PASS; requirements-separation wording PASS; exact heading count PASS; balanced fences PASS; git diff --check PASS. Only-allowed-paths FAIL and whole-worktree forbidden-added-diff FAIL solely because of pre-existing unrelated worktree changes; the authorized new documentation content contains no runtime/CLI/schema implementation claim.
After-edit SHA256
94e52aebd14baff27b16e2b52eb4943df1f088a59e71f6f4fb1770397969e8fc  skills/task-framework/SKILL.md
ec1e42d83dd407bce2df78663a69e276270a26d4520908df4f782e98c03e8813  skills/task-framework/references/lifecycle-and-state-machine.md

# Scope manifest: task-creation-child-dispatch-preflight-clarification-gate

Status: REMEDIATION_READY_FOR_REVIEW
Lane: 8a786f / task-creation-child-dispatch-preflight-clarification-gate

## Blocker-3 exact scope

Actual worktree (the only worktree for this lane):

`/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/`

Allowed paths for this blocker-3 provenance remediation, and no others:

1. `artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md`
2. `artifacts/task-creation-child-dispatch-preflight-clarification-gate-scope-manifest.md`

The implementation and reconciliation files listed later are a separate
historical/preceding change inventory. They are not allowed blocker-3 paths.
No task creation, child creation, dispatch, runtime-fact write, commit, push,
remote operation, deployment, or final review was performed.

## Phase-separated provenance inventory

### A. Preceding implementation lane

The preceding implementation lane modified these three implementation files.
This phase is not blocker-3 remediation:

| implementation file | before SHA-256 | preceding-lane after SHA-256 |
|---|---|---|
| `skills/task-framework/SKILL.md` | `94e52aebd14baff27b16e2b52eb4943df1f088a59e71f6f4fb1770397969e8fc` | `94f2e387c3f435963c7c024d468fd8fb25cb913c255678b705b078fbfd694e4a` |
| `skills/task-framework/references/lifecycle-and-state-machine.md` | `ec1e42d83dd407bce2df78663a69e276270a26d4520908df4f782e98c03e8813` | `c62ec5a9a895208ce7cd881611ec08de1761e6a31b257da9841e8f0439069148` |
| `skills/task-requirement-intake/SKILL.md` | `64352ab159ba848911aeeceea8cc72489f4c6b4d951818e577134d0252764f4b` | `1f6cb688f22433936bdaba3c4e02bf07f63989166c6edcf1d8a8a45148d21fd8` |

### B. Final-review blocker-1 remediation

Blocker 1 separately modified `skills/task-aware-project-work/SKILL.md` and
`skills/task-framework/SKILL.md`, and updated
`skills/task-aware-project-work/RECONCILIATION.md`. None is blocker-3
implementation scope. The before/after values are preserved from the current
blocker-1 reconciliation record:

| blocker-1 file | before SHA-256 | blocker-1 after / current SHA-256 |
|---|---|---|
| `skills/task-aware-project-work/SKILL.md` | `7a83686b7d966e3a9993344eeedecf3f09c993bccbd8c1be741cbacbbd6b2a0a` | `94b5810deb4bf5ebfc932e9d060482f7391f6e6a7895dabeb28c70cd29fc424e` |
| `skills/task-framework/SKILL.md` | `94f2e387c3f435963c7c024d468fd8fb25cb913c255678b705b078fbfd694e4a` | `4d9e39e45967f84c6a5ffdb6025a1ca5022ec8314ecd46e9d27a4f9887afbaef` |

Current hash of the blocker-1 reconciliation record:
`10b3a405efa821c4d53781a3bc1e950ded08f558465ee790317ca251adb3db65`.

### C. Final-review blocker-2 remediation

Blocker 2 separately modified
`skills/task-framework/references/lifecycle-and-state-machine.md` and
updated `skills/task-framework/references/references-split-manifest.md`.
Neither file is blocker-3 implementation scope.

The lifecycle reference moved from the preceding-lane after value
`c62ec5a9a895208ce7cd881611ec08de1761e6a31b257da9841e8f0439069148` to the
current value
`8fb8887196d03116ce6666a81b9d6d380b4062ef42c3119eee9039d6de8bbdcd`.
The references-split manifest moved from tracked baseline
`db6820653676f4e462e1bf9c48c34f98dd0eaa013c3c7b348b6a737598c76089` to current
value `b84257c47119fb626571ebe26a7959d0501945864c0236ff85f8f5deb1db239c`.

## Current hash table after A/B/C

These are final current values after all A/B/C phases. They are historical
inventory values and do not expand the two-path blocker-3 scope:

| phase inventory file | current SHA-256 after A/B/C |
|---|---|
| `skills/task-framework/SKILL.md` | `4d9e39e45967f84c6a5ffdb6025a1ca5022ec8314ecd46e9d27a4f9887afbaef` |
| `skills/task-framework/references/lifecycle-and-state-machine.md` | `8fb8887196d03116ce6666a81b9d6d380b4062ef42c3119eee9039d6de8bbdcd` |
| `skills/task-requirement-intake/SKILL.md` | `1f6cb688f22433936bdaba3c4e02bf07f63989166c6edcf1d8a8a45148d21fd8` |
| `skills/task-aware-project-work/SKILL.md` | `94b5810deb4bf5ebfc932e9d060482f7391f6e6a7895dabeb28c70cd29fc424e` |
| `skills/task-aware-project-work/RECONCILIATION.md` | `10b3a405efa821c4d53781a3bc1e950ded08f558465ee790317ca251adb3db65` |
| `skills/task-framework/references/references-split-manifest.md` | `b84257c47119fb626571ebe26a7959d0501945864c0236ff85f8f5deb1db239c` |

## Report linkage and hash handoff

The paired report is:

`artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md`

After the report was finalized, its SHA-256 was calculated as:

`fb1b32988dcf3d4cd7ccaa997dfeb99f6febe76986d82d1292c3c9169cf990ef`

The report records this manifest's current SHA-256 at the report-write
boundary as `a40c68000d06a6e5aad1bb1dcbea964fb18df3a61edd89fb339801022fc3d98f`.
This manifest then recorded the final report hash above. The manifest does not
record its own SHA-256, by design; its hash is not self-referenced.

## Shared-worktree and pre-existing-WIP boundary

Before this remediation, the shared worktree status showed these unrelated or
preceding paths. They remain excluded from blocker-3 scope:

- `skills/task-archaeology/SKILL.md`
- `skills/task-artifact-integrity/SKILL.md`
- `skills/task-artifact-integrity/references/task-root-relocation.md`
- `skills/task-aware-project-work/SKILL.md`
- `skills/task-context-storage/SKILL.md`
- `skills/task-external-repos-pattern/SKILL.md`
- `skills/task-framework/SKILL.md`
- `skills/task-framework/references/lifecycle-and-state-machine.md`
- `skills/task-framework/references/references-split-manifest.md`
- `skills/task-lifecycle-portability/SKILL.md`
- `skills/task-nested-subtask-lifecycle/SKILL.md`
- `skills/task-requirement-intake/SKILL.md`
- `skills/task-timestamp-convention/SKILL.md`
- `skills/task-archaeology/RECONCILIATION.md`
- `skills/task-artifact-integrity/RECONCILIATION.md`
- `skills/task-aware-project-work/RECONCILIATION.md`
- `skills/task-context-storage/RECONCILIATION.md`
- `skills/task-external-repos-pattern/RECONCILIATION.md`
- `skills/task-lifecycle-portability/RECONCILIATION.md`
- `skills/task-nested-subtask-lifecycle/RECONCILIATION.md`
- `skills/task-requirement-intake/RECONCILIATION.md`
- `skills/task-timestamp-convention/RECONCILIATION.md`

The report artifact existed as a pre-existing untracked lane artifact before
this remediation and was updated in place. This scope manifest is the second
allowed blocker-3 artifact. No pre-gate full-tree hash was captured. The
shared-worktree status/diff is not lane-only proof, and this manifest makes no
lane-only full-tree claim. The historical inventory above does not assert
content ownership for those pre-existing paths.

## Exact verification commands and expected outputs

Run from the exact worktree above.

1. Read back exactly the two blocker-3 artifacts:

```sh
for f in \
  artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md \
  artifacts/task-creation-child-dispatch-preflight-clarification-gate-scope-manifest.md; do
  test -r "$f" && printf 'READBACK_OK %s\n' "$f"
done
```

Expected output:

```text
READBACK_OK artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md
READBACK_OK artifacts/task-creation-child-dispatch-preflight-clarification-gate-scope-manifest.md
```

2. Calculate both artifact hashes. The manifest hash is output for verification
only and is intentionally not written into the manifest:

```sh
sha256sum \
  artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md \
  artifacts/task-creation-child-dispatch-preflight-clarification-gate-scope-manifest.md
```

Expected report output:

```text
fb1b32988dcf3d4cd7ccaa997dfeb99f6febe76986d82d1292c3c9169cf990ef  artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md
```

3. Check whitespace only for the two blocker-3 artifacts:

```sh
git diff --check -- \
  artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md \
  artifacts/task-creation-child-dispatch-preflight-clarification-gate-scope-manifest.md
```

Expected output: no output and exit status `0`.

4. Check Markdown headings, fences, and relative link targets in the two
artifacts. Expected output is `LINK_FENCE_HEADING_SCAN_OK` and exit status 0.

5. Confirm the blocker-3 path boundary. The status may include historical WIP;
only the two paths below are allowed as this remediation's paths:

```text
artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md
artifacts/task-creation-child-dispatch-preflight-clarification-gate-scope-manifest.md
```

This is a path-boundary check, not a full-tree ownership proof. It does not
replace the historical/preceding inventory or invent a pre-gate full-tree hash.

The final disposition is `REMEDIATION_READY_FOR_REVIEW`, not `PASS`.

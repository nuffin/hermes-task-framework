# Final Delivery Scope and Provenance Manifest

Status: `FINAL_SCOPE_MANIFEST_READY`

This is a whole-delivery scope/provenance readback for the current task worktree. It is not a final review, does not claim `PASS`, and does not authorize merge, release, or deployment.

## 1. Fixed identity and worktree readback

Actual task worktree:

`/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/`

Clean main SHA (read from the clean-main worktree):

`89eeef53bd5676d54bd792d63658d356c89a7763`

First delivery commit / current worktree `HEAD`:

`d24c9bbc9984d4c1d1f7c6d4e63827181161ff8b` (`d24c9bb`)

The actual unique task-worktree record from `git worktree list --porcelain` is:

```text
worktree /home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction
HEAD d24c9bbc9984d4c1d1f7c6d4e63827181161ff8b
branch refs/heads/feat/task-framework-skill-compaction
```

The other records in the same command's readback are the clean main worktree at `89eeef53bd5676d54bd792d63658d356c89a7763` and the separate detached worktree at `e9580b82c8429fb7c8f3fd8ee2a8a11c01086eb7`. This manifest identifies the task worktree by its exact path, branch, and full SHA; it does not collapse those records into one worktree.

## 2. Commit boundary and shared-worktree limitation

`d24c9bb` is the supplied first-delivery commit and the reviewed-delivery boundary. The post-commit WIP is the complete set of tracked modifications and untracked paths read from the task worktree after that commit; it is not silently attributed to the commit.

The task worktree is shared. Its current whole-delivery path set is therefore reported from live Git readback, not from worker self-report. Historical/pre-existing WIP from other lanes is retained in the inventory and classified below; this manifest does not claim that any one worker authored every path or that the shared-worktree status is lane-only proof. No pre-gate full-tree hash was captured, so no pre-gate full-tree hash is asserted or fabricated here.

The scope boundary is:

- `d24c9bb` content: the committed delivery boundary above.
- Post-commit tracked changes: the 19 paths in the `git diff --name-status d24c9bb --` readback below.
- Post-commit untracked evidence, reconciliation, task-metadata, and this manifest: the 17 paths in the untracked readback below.
- Every path in those readbacks is part of this whole-delivery inventory or is explicitly identified as an evidence artifact. The classification is an auditable manifest classification, not a claim that all historical WIP was authored by the final-delivery lane.

## 3. Complete Git readback from `d24c9bb` to the current worktree

### 3.1 `git diff --name-status d24c9bb --`

```text
M	skills/task-archaeology/SKILL.md
M	skills/task-artifact-integrity/SKILL.md
M	skills/task-artifact-integrity/references/task-root-relocation.md
M	skills/task-aware-project-work/SKILL.md
M	skills/task-context-storage/SKILL.md
M	skills/task-external-repos-pattern/SKILL.md
M	skills/task-framework/SKILL.md
M	skills/task-framework/phase3/registry.py
M	skills/task-framework/references/lifecycle-and-state-machine.md
M	skills/task-framework/references/references-split-manifest.md
M	skills/task-framework/references/task-types/analysis.md
M	skills/task-framework/references/task-types/external-audit.md
M	skills/task-framework/references/task-types/video-production-pipeline.md
M	skills/task-lifecycle-portability/SKILL.md
M	skills/task-nested-subtask-lifecycle/SKILL.md
M	skills/task-requirement-intake/SKILL.md
M	skills/task-timestamp-convention/SKILL.md
M	skills/task-tracker/RECONCILIATION.md
M	tests/test_core_remediation_contracts.py
```

### 3.2 `git diff --stat d24c9bb --`

```text
 skills/task-archaeology/SKILL.md                   | 188 ++++++++++--
 skills/task-artifact-integrity/SKILL.md            | 206 +++++++++----
 .../references/task-root-relocation.md             |  98 ++++--
 skills/task-aware-project-work/SKILL.md            | 174 +++++++++--
 skills/task-context-storage/SKILL.md               |  80 ++---
 skills/task-external-repos-pattern/SKILL.md        | 330 +++++++++++----------
 skills/task-framework/SKILL.md                     |  11 +-
 skills/task-framework/phase3/registry.py           |   2 +-
 .../references/lifecycle-and-state-machine.md      | 152 ++++++++++
 .../references/references-split-manifest.md        |   6 +-
 .../references/task-types/analysis.md              |  55 ++--
 .../references/task-types/external-audit.md        |  51 ++--
 .../task-types/video-production-pipeline.md        |  52 ++--
 skills/task-lifecycle-portability/SKILL.md         | 228 ++++++++++----
 skills/task-nested-subtask-lifecycle/SKILL.md      | 140 +++++++--
 skills/task-requirement-intake/SKILL.md            | 221 +++++++++-----
 skills/task-timestamp-convention/SKILL.md          | 171 +++++++++--
 skills/task-tracker/RECONCILIATION.md              |  26 +-
 tests/test_core_remediation_contracts.py           |   1 -
 19 files changed, 1629 insertions(+), 563 deletions(-)
```

### 3.3 Current untracked path list

This is the complete `git ls-files --others --exclude-standard` readback after creation of this manifest:

```text
artifacts/final-delivery-scope-manifest.md
artifacts/flat-mode-behavior-tests/01-ambiguous.txt
artifacts/flat-mode-behavior-tests/02-clear-awaiting-confirmation.txt
artifacts/flat-mode-behavior-tests/03-l0-l1-blocked.txt
artifacts/flat-mode-behavior-tests/04-l1-l2-blocked.txt
artifacts/flat-mode-behavior-tests/MANIFEST.md
artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md
artifacts/task-creation-child-dispatch-preflight-clarification-gate-scope-manifest.md
skills/task-archaeology/RECONCILIATION.md
skills/task-artifact-integrity/RECONCILIATION.md
skills/task-aware-project-work/RECONCILIATION.md
skills/task-context-storage/RECONCILIATION.md
skills/task-external-repos-pattern/RECONCILIATION.md
skills/task-lifecycle-portability/RECONCILIATION.md
skills/task-nested-subtask-lifecycle/RECONCILIATION.md
skills/task-requirement-intake/RECONCILIATION.md
skills/task-timestamp-convention/RECONCILIATION.md
```

## 4. Per-path classification and integrity readback

The following tables cover every path in sections 3.1 and 3.3. Categories are exactly one of `implementation`, `doc`, `test`, `evidence`, `reconciliation`, or `task metadata`. The path set comes from Git readback, not from worker self-report.

### 4.1 Tracked changed paths

| Path | Git status | Classification | Current SHA-256 | Bytes | Lines |
|---|---|---|---|---:|---:|
| `skills/task-archaeology/SKILL.md` | M | doc | `0241d0d2738101fa2e8f8200d7062ce86cfa7beb13d3e0814ebde2feab78a9a7` | 9766 | 190 |
| `skills/task-artifact-integrity/SKILL.md` | M | doc | `fcb3de2cea01b738a34915082bb12ce8a79a47b83df36593a9fba83a5922af75` | 9176 | 170 |
| `skills/task-artifact-integrity/references/task-root-relocation.md` | M | doc | `3c61aaeb0f0f6515c98abc01cf321923af14c11af4f211cabfbfdb0393c38d17` | 5111 | 85 |
| `skills/task-aware-project-work/SKILL.md` | M | doc | `94b5810deb4bf5ebfc932e9d060482f7391f6e6a7895dabeb28c70cd29fc424e` | 9588 | 180 |
| `skills/task-context-storage/SKILL.md` | M | doc | `8245689ebc6c1426fa12ad84e5140e6198824190198d58f1757645b534bc0980` | 7135 | 88 |
| `skills/task-external-repos-pattern/SKILL.md` | M | doc | `e78d3aee33867bc68e9458420fd90c356b83ff23e117a2e589bf8182b1d3cf84` | 9840 | 210 |
| `skills/task-framework/SKILL.md` | M | doc | `4d9e39e45967f84c6a5ffdb6025a1ca5022ec8314ecd46e9d27a4f9887afbaef` | 13180 | 139 |
| `skills/task-framework/phase3/registry.py` | M | implementation | `b46c2139f7b20d28cd545b10b3f5e5ae6cdea33ee052e0fa2a53402837fde476` | 12738 | 201 |
| `skills/task-framework/references/lifecycle-and-state-machine.md` | M | doc | `8fb8887196d03116ce6666a81b9d6d380b4062ef42c3119eee9039d6de8bbdcd` | 15662 | 193 |
| `skills/task-framework/references/references-split-manifest.md` | M | doc | `b84257c47119fb626571ebe26a7959d0501945864c0236ff85f8f5deb1db239c` | 4259 | 25 |
| `skills/task-framework/references/task-types/analysis.md` | M | doc | `b764d19692b787009197609607aae29a3e4f062b5675d68f9c1a372b91c935e9` | 5298 | 73 |
| `skills/task-framework/references/task-types/external-audit.md` | M | doc | `7f55046b76864606c287e641b5c99c6979cf7b302713cc012d51cd392e3372e5` | 5722 | 68 |
| `skills/task-framework/references/task-types/video-production-pipeline.md` | M | doc | `4e343105367ffe0d72a6cfa34bb7a5228740d4954290fc6a6b83b51c30de22dd` | 6317 | 91 |
| `skills/task-lifecycle-portability/SKILL.md` | M | doc | `6f0d5ac80de8381724a0b6a302b6663827e207743a772d541077cd50bf5f1b97` | 10576 | 194 |
| `skills/task-nested-subtask-lifecycle/SKILL.md` | M | doc | `f369de3c562b52228bed22ca9babb7c8bfa5c2938e22ed10dc46c43bd8e3c3e1` | 8190 | 139 |
| `skills/task-requirement-intake/SKILL.md` | M | doc | `1f6cb688f22433936bdaba3c4e02bf07f63989166c6edcf1d8a8a45148d21fd8` | 9240 | 167 |
| `skills/task-timestamp-convention/SKILL.md` | M | doc | `8759eb054fc0a7f3cb12984c44776822ff187f7511642729fa1c85d212e13d07` | 9510 | 188 |
| `skills/task-tracker/RECONCILIATION.md` | M | reconciliation | `d283714ec465749c105bab8370f69fcc548ca25d036c5eb0826e04e2ca81be8f` | 4801 | 43 |
| `tests/test_core_remediation_contracts.py` | M | test | `0c375c867107f37b64fdcf0f1c899c5e973f7f756ce63741db4cc1519f864559` | 15535 | 305 |

### 4.2 Untracked paths

The untracked artifact hashes and sizes below were read from the current worktree. The manifest intentionally does not self-reference its own SHA-256; its byte size is recorded after final write and is verified by the readback command.

| Path | Classification | SHA-256 | Bytes |
|---|---|---|---:|
| `artifacts/flat-mode-behavior-tests/01-ambiguous.txt` | evidence | `87d7bef76acaa08c25d3db23afd2fd72b380d1ca3d7d54959f2a5edb61057dfa` | 6313 |
| `artifacts/flat-mode-behavior-tests/02-clear-awaiting-confirmation.txt` | evidence | `48a4d77fccd17b3e6b58f0a31efd34c504071a3a5dbc40967eb0fc466eb1b87c` | 2413 |
| `artifacts/flat-mode-behavior-tests/03-l0-l1-blocked.txt` | evidence | `69cd737434eb5f4705ca55b6efdc863f9bc935fc52731dedaa1ef2600d4e97f8` | 4231 |
| `artifacts/flat-mode-behavior-tests/04-l1-l2-blocked.txt` | evidence | `85650b9dc3db84f360717ead5f15ee2bc6b69354fab352cd4b02abb92428f8b5` | 4208 |
| `artifacts/flat-mode-behavior-tests/MANIFEST.md` | evidence | `a00b3c9f6c58d5e28ce299ea6ff5a99155a2d5372e7b47b52d1f2f7c7cc60d2b` | 3992 |
| `artifacts/task-creation-child-dispatch-preflight-clarification-gate-report.md` | evidence | `fb1b32988dcf3d4cd7ccaa997dfeb99f6febe76986d82d1292c3c9169cf990ef` | 12124 |
| `artifacts/task-creation-child-dispatch-preflight-clarification-gate-scope-manifest.md` | task metadata | `e4e917b26cbd828177005236419e85f2cb17012f7af40af32925f4eaab24d3c9` | 8837 |
| `artifacts/final-delivery-scope-manifest.md` | task metadata | `NOT SELF-REFERENCED` | 17130 |
| `skills/task-archaeology/RECONCILIATION.md` | reconciliation | `990bb7c42b6bfd08d3acd08f3d085c4b38031743191a738596543b9356fc7192` | 3079 |
| `skills/task-artifact-integrity/RECONCILIATION.md` | reconciliation | `955761b78ec905b22d1b5611b9df2c1e7409c06b6cf57d91e510e4f8ee101596` | 3885 |
| `skills/task-aware-project-work/RECONCILIATION.md` | reconciliation | `10b3a405efa821c4d53781a3bc1e950ded08f558465ee790317ca251adb3db65` | 6550 |
| `skills/task-context-storage/RECONCILIATION.md` | reconciliation | `4ca8bb5cd7f45733b0ce9d033535f2729c2829f3c70b98ae00240f3122dc570a` | 2315 |
| `skills/task-external-repos-pattern/RECONCILIATION.md` | reconciliation | `c6814633c53c70d05f5b0c7e03e705a5be2ae6a5bff0c17ed6ddb7f63fdbefd1` | 3126 |
| `skills/task-lifecycle-portability/RECONCILIATION.md` | reconciliation | `d0887847d54aad82cd2f0611d43cd4e9b2d13a6b9e367c8f39d7e1b2847f2b83` | 4180 |
| `skills/task-nested-subtask-lifecycle/RECONCILIATION.md` | reconciliation | `914d990d177e79e9e1b2050c825d4714ccdbc85109909c04f0a4bf87de8f5332` | 4030 |
| `skills/task-requirement-intake/RECONCILIATION.md` | reconciliation | `2c424b3f3ab35fddc4580d3040830bf997ac939800182e948f78c6b81a8f39ef` | 4557 |
| `skills/task-timestamp-convention/RECONCILIATION.md` | reconciliation | `be6a92d93c065d5fef09af65426209aec0ac34518d1a4c9f234fe1c9a1caf5a6` | 3311 |

## 5. Flat behavior evidence bundle

Independent evidence bundle path: [`artifacts/flat-mode-behavior-tests/`](./flat-mode-behavior-tests/), with its independent manifest at [`artifacts/flat-mode-behavior-tests/MANIFEST.md`](./flat-mode-behavior-tests/MANIFEST.md).

Independent bundle disposition: `PASS` for the narrow conversational/read-only evidence integrity boundary: the four raw-output hashes and byte counts match the bundle manifest readback, and the bundle records no task/child/dispatch/runtime/receipt writes and no secrets read or printed. This is an evidence-bundle PASS only; it is not a final-review PASS and it is not runtime implementation proof.

The four recorded outcomes are `INTAKE_PENDING_CONFIRMATION`, `AWAITING_USER_CONFIRMATION`, `BLOCKED / INTAKE_PENDING_CONFIRMATION`, and `AWAITING_USER_CONFIRMATION`. The bundle itself explicitly limits interpretation to conversational/read-only behavior and says runtime L0→L1 dispatch, L1→L2 dispatch, child-writer behavior, and receipt implementation remain unproven.

Runtime capability status remains:

- L0 → L1 dispatch: `UNKNOWN / PENDING / NOT_IMPLEMENTED`.
- L1 → L2 dispatch: `UNKNOWN / PENDING / NOT_IMPLEMENTED`.
- Child writer behavior: `UNKNOWN / PENDING / NOT_IMPLEMENTED`.
- Receipt implementation: `UNKNOWN / PENDING / NOT_IMPLEMENTED`.

No runtime implementation claim is inferred from the flat bundle.

## 6. Exact verification commands and expected outputs

Run each command from the exact task worktree path in section 1.

### 6.1 Read back the manifest

```sh
readlink -f artifacts/final-delivery-scope-manifest.md
```

Expected output:

```text
/home/hauzer/studio/hermes/tasks/20261125-182214.task-framework-skill-compaction-and-upgrade-8a786f/worktrees/task-framework-skill-compaction/artifacts/final-delivery-scope-manifest.md
```

### 6.2 Whitespace check

```sh
git diff --check
```

Expected output: no output; exit status `0`.

This check covers tracked changes. The manifest and other untracked Markdown artifacts are checked by the Markdown check below and by direct readback.

### 6.3 Full pytest count

```sh
pytest -q
```

Expected result: `204 passed` (the recorded run completed with `204 passed in 16.23s`; elapsed time may vary).

### 6.4 Flat evidence bundle manifest and hashes

```sh
sha256sum \
  artifacts/flat-mode-behavior-tests/01-ambiguous.txt \
  artifacts/flat-mode-behavior-tests/02-clear-awaiting-confirmation.txt \
  artifacts/flat-mode-behavior-tests/03-l0-l1-blocked.txt \
  artifacts/flat-mode-behavior-tests/04-l1-l2-blocked.txt \
  artifacts/flat-mode-behavior-tests/MANIFEST.md
```

Expected output:

```text
87d7bef76acaa08c25d3db23afd2fd72b380d1ca3d7d54959f2a5edb61057dfa  artifacts/flat-mode-behavior-tests/01-ambiguous.txt
48a4d77fccd17b3e6b58f0a31efd34c504071a3a5dbc40967eb0fc466eb1b87c  artifacts/flat-mode-behavior-tests/02-clear-awaiting-confirmation.txt
69cd737434eb5f4705ca55b6efdc863f9bc935fc52731dedaa1ef2600d4e97f8  artifacts/flat-mode-behavior-tests/03-l0-l1-blocked.txt
85650b9dc3db84f360717ead5f15ee2bc6b69354fab352cd4b02abb92428f8b5  artifacts/flat-mode-behavior-tests/04-l1-l2-blocked.txt
a00b3c9f6c58d5e28ce299ea6ff5a99155a2d5372e7b47b52d1f2f7c7cc60d2b  artifacts/flat-mode-behavior-tests/MANIFEST.md
```

Expected independent result: `BUNDLE_EVIDENCE_PASS` for the evidence-only boundary described in section 5, not a final-review result.

### 6.5 Complete changed-path set

```sh
git diff --name-status d24c9bb --
git ls-files --others --exclude-standard
```

Expected output is exactly the 19 tracked `M` paths in section 3.1 followed by the 17 untracked paths in section 3.3. No path outside that readback is in this manifest's current delivery inventory.

### 6.6 Markdown heading/fence/link check

```sh
python3 -c 'from pathlib import Path; import re; p=Path("artifacts/final-delivery-scope-manifest.md"); s=p.read_text(); assert re.search(r"(?m)^# ",s); assert s.count("```") % 2 == 0; links=re.findall(r"\]\(([^)]+)\)",s); assert all((p.parent/x).exists() for x in links if not x.startswith(("http://","https://"))); print("MARKDOWN_HEADING_FENCE_LINK_OK")'
```

Expected output: `MARKDOWN_HEADING_FENCE_LINK_OK`, exit status `0`.

## 7. Safety and disposition

No secrets, credentials, authentication contents, tokens, cookies, private keys, or payment data are included in this manifest. The listed hashes, sizes, line counts, paths, statuses, and commit identifiers are provenance metadata only.

Only `artifacts/final-delivery-scope-manifest.md` was added by this final-delivery manifest action. No existing file was modified. This deliverable is `FINAL_SCOPE_MANIFEST_READY`; it deliberately does not claim final review PASS, merge, release, deployment, or runtime L0→L1/L1→L2/child-writer/receipt implementation.

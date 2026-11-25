---
author: Hermes Agent
category: software-development
description: 任务跟踪协调 — 接收 phase tracking data，并将完成/回写请求路由到 task-framework 的 canonical guarded contract；不把 projection 当 runtime fact
license: MIT
metadata:
  hermes:
    scenes:
    - hermes
    - writing
    tags:
    - software-development
    - task-framework
    - hermes
    - tracking
    - bookkeeping
    relations:
    - type: depends_on
      target: task-framework
      properties:
        reason: owns canonical task events, reducers, receipts, projections, and readback
        strength: strong
name: task-tracker
platforms:
- linux
- macos
tags:
- task
- tracking
- task-framework
- checklist
- memory
version: 1.2.0
---

# Task Tracker

## 定位与边界

`task-tracker` 是 bookkeeping/coordination skill。它保留稳定的 tracking 参数接口，接收编排器传入的 phase 进度、发现和产出，并把这些内容路由为受 task-framework 约束的 tracking/projection request。

它不是 task-framework runtime、event writer、reducer、receipt store 或 index writer。`task_dir`、tracking data 或编排器 brief 的存在都不是写权限或完成授权。task-framework 的 contract、event log、guarded service、reducer、receipt/evidence 和 readback contract 是唯一 canonical authority；本 skill 不复制那条完整 pipeline。

## 参数接口

| 参数 | 必须 | 类型 | 说明 |
|------|------|------|------|
| `task_dir` | ✅ | path | 请求关联的 task 目录；必须先由 task-framework 解析、校验并授权，不能据此获得任意 root 写权限 |
| `phase` | ✅ | string | 当前 phase 标识，如 `Phase 0: scrutiny-pipeline`；是 tracking 输入，不等于已完成事实 |
| `executor` | ✅ | string | 执行者名称，如 `my-agent`；是身份/归因输入，不替代 canonical identity contract |
| `findings` | ❌ | list | 关键发现行；用于 context/projection request，不直接写入事实日志 |
| `outputs` | ❌ | list | 产出文件路径（相对 `task_dir`）；必须通过 canonical scope、artifact/evidence 和 readback 约束验证 |
| `next` | ❌ | string | 后续 phase；是导航/编排上下文，不授权扩展当前任务 scope |

这些参数是输入/投影请求，不是授权本身。缺少 tracking data 不得扩展任务范围；提供 `task_dir` 也不得绕过 root、identity、scope、CAS、receipt/evidence 或 readback 要求。

## Canonical authority and projection rule

- `task-contract.yaml`、concrete step brief 和 `runtime/state/events.jsonl` 的职责、以及 guarded service/reducer 的 ownership，遵循 [task-framework](../task-framework/SKILL.md) 与 [canonical runtime contract](../task-framework/references/canonical-runtime-contract.md)。
- `TASK.md`、TODO/checklist、`TASKS.md`、`CHANGELOG.md`、`MEMORY.md`、`INDEX`/`runtime/INDEX.md` 以及 README-like views 都是 projection、context 或 navigation surface，除非 task-framework 明确引用的 runtime contract 另有规定；它们不是 runtime fact source。
- 读取这些文件只能帮助定位 tracking context。不能把直接读取到的文字、checkbox、changelog 行或旧 index 内容当成 canonical state，也不能以它们替代 event replay、receipt/evidence 或 readback。
- canonical event 被接受、receipt/evidence 绑定并完成 guarded readback 后，projection 才能由 task-framework 生成或更新。tracker 不直接改 projection 来“追平”事实。

## Execution Focus and Convergence

每次 tracking 只处理一个有界的 phase bookkeeping objective、一个明确 acceptance boundary 和一份 evidence/context payload。执行前沿用 task-framework 的 `Execution Focus and Convergence` 规则：保持 `objective`、`in-scope`、`non-goals`、`unchanged behavior`、`deliverable` 和 `acceptance/stop condition` 明确；后来发现不自动扩展 scope。

- `IN_SCOPE_BLOCKER` 才能触发当前范围内的修复；`IN_SCOPE_SHOULD_FIX`、`FOLLOW_UP`、`OUT_OF_SCOPE` 和 `UNKNOWN` 必须保持其分类。
- tracker 不得把 `SHOULD_FIX` 或 follow-up 自动勾成完成，不得把 `next` 当成当前 phase 已通过 acceptance 的证据。
- tracking data 缺失只产生缺失字段、`PENDING`/`UNKNOWN` 或 structured refusal；不得因此扩大任务 scope、伪造默认身份或补写事实。
- 复杂 lifecycle、review、completion 或 refusal 问题只引用 task-framework 的对应 reference，不在这里重述完整 guarded pipeline。

参考：[lifecycle and state machine](../task-framework/references/lifecycle-and-state-machine.md) 的 `Execution Focus and Convergence`、completion 和 TASK/TODO projection 规则。

## Phase completion bookkeeping

phase 完成的 bookkeeping 不是“找到一行 checkbox 并改掉”。按以下顺序处理：

1. 先解析 task-framework 的 canonical task/step、授权 root、scope、identity、当前 event state 和 CAS；具体要求引用 [canonical runtime contract](../task-framework/references/canonical-runtime-contract.md)，不要在 tracker 内复制。
2. 根据真实 outcome 选择当前 registry/schema/CLI/test 已证据支持的 canonical guarded surface。适用时使用 guarded `status`、`execution-record`、`review-record`、`accept` 或 `reconcile`；`status` 只表示其受支持的 canonical status transition（当前事件边界为 `DISPATCHED`），本身不等于 phase completion；`completion-check` 只判断 eligibility，不代表成功。每个 W operation 都必须获得 canonical event、receipt/evidence、guarded projection 和 readback。
3. 只有 canonical operation 成功并完成 readback 后，才把 `phase`、`findings`、`outputs` 和 `next` 作为 projection/context bookkeeping 关联到该结果。`outputs` 不能替代 artifact digest/readback，`executor` 不能替代完整 actor identity。
4. 如果当前 source/schema/registry/CLI/test 没有证明 tracker 所需的具体写入路径，返回 `NOT_IMPLEMENTED`、`PENDING`、`UNKNOWN` 或 structured refusal，并保持 `mutation_applied: false`（或等价 non-success）。不得提供直接写 TASK/TODO/CHANGELOG/INDEX 的 fallback。
5. 读取 back the canonical result、receipt/evidence 和相关 projection；不以一个成功解析的参数、一个改过的 checkbox 或旧 index 输出宣称 phase completed。

`reconcile` 是 task-framework 的受保护 delegation surface：成功时记录实际 execution/review outcome，失败时 quarantine；它不是 tracker 自定义的“完成事件”。严格采用 task-framework 当前实现/契约的 literal command name 和 disposition，不自行发明 tracker writer。

## Projection/context bookkeeping

编排器可以从 task context 的 `## Tracking` 段取得 tracker 名称和上述参数，并把 tracking data 注入 phase card 或 worker brief。tracker 接收这些数据后只负责协调、分类和路由：

- `findings`、`outputs` 和 `next` 可以作为 canonical operation 的输入上下文、evidence 引用或后续 navigation payload，但不是事实来源；
- phase completion 的状态、时间、actor、scope、receipt 和 readback 以 canonical result 为准；
- `TASK.md`、`CHANGELOG.md`、`MEMORY.md`、`INDEX` 等人读 projection 的生成/同步若未被当前 canonical contract 明确支持，状态为 `NOT_IMPLEMENTED`/`PENDING`/`UNKNOWN`，不在这里提供 direct writer；
- session 收尾、跨领域记录或 phase 之外的连续操作也只能作为待投影 context request，不得借 tracker 直接追加账本或改变 runtime state。

## Legacy and prohibited semantics

以下路径不能作为 canonical mutation，也不能被 tracker 恢复为可执行 fallback：

- 直接读取 `TASK.md` 后修改 `- [ ]`/`- [x]` checkbox；
- 直接追加 `CHANGELOG.md`、`MEMORY.md`、TODO 或任何 INDEX；
- 调用旧 `scripts/update-index.py`、legacy `status` 或 legacy reindex writer，把 projection 当成状态写入；
- 以 reset、cleanup、迁移/migration、archive、raw writer 或 destructive `rm-rf` 语义补救 tracking；
- 修改旧 task-framework code、schema、registry、CLI 或 tests 以制造 tracker 支持。

`update-index.py` 和旧 writer 只能按 task-framework 的明确 compatibility/refusal 语义理解；不能由本 skill 赋予写权限。当前 command/legacy 细节以 [command and legacy reference](../task-framework/references/command-and-legacy-reference.md) 为准，其中 `reindex --mode Q` 是 read-only surface，任何未证实的 apply/writer path 必须拒绝。

## 与 task-framework 的关系

`task-tracker` 保留“phase completion bookkeeping”和 tracking injection 的接口，但不封装或隐藏 task-framework 的内部 authority。它只消费 canonical operation 的受约束结果，并把参数化的 bookkeeping request 保持为 projection/context；task-framework 才负责 event/reducer/receipt/projection/readback contract。

当 task-framework 没有为某个 tracker write path 提供完整 source/schema/CLI/test 证据时，本 skill 的正确行为是明确标记 `NOT_IMPLEMENTED`、`PENDING`、`UNKNOWN` 或 structured refusal，而不是猜测 direct writer、修改旧代码或声称完成。

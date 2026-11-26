# external-audit 任务生命周期

本参考只保留 external-audit 的精确外部目标、只读审计、分析产出和证据流程。task-framework 的 canonical contract、guarded service、event/replay、receipt/evidence 和 projection/readback 仍是唯一运行时权威；本文件不创建第二套 runtime authority，也不声称 runtime、schema、CLI 或具体 writer 已实现。

## Execution Focus

- objective：对明确授权的外部目标执行可复核的只读审计，并把审计结果写入 task-local output。
- scope：当前用户明确指名或 `Authorized External Targets` 逐项登记的精确绝对路径，以及本 task 的审计文档、日志和证据。
- non-goals：不推断仓库/项目/目录关联范围，不修改外部目标，不扩大到 task 状态/索引 writer 或未登记迁移。
- bounded cleanup/validation：task-local 清理或验证也必须使用 implementation-backed guarded service、typed target/write-set、CAS/journal/recovery、receipt/evidence 和 readback；外部审计目标保持 read-only。
- no scope expansion：新目标、新写入、新迁移和相邻修复必须另行登记/授权，不在审计过程中隐式加入。
- blocker-only：只处理当前审计 objective 的 blocker；其他发现作为有边界的 follow-up。
- handoff/closeout：交付 exact targets、只读操作、审计产物、测试/readback 证据、剩余 blocker 和下一条验证命令；closeout 由 task-framework completion/accept/review 边界处理。

## 创建

1. 创建 `tasks/<ts>.<name>-<hash6>/` 目录，含 `input/` `output/` `cache/` `scripts/`
2. 在 `TASK.md` 的 `## Authorized External Targets` 表中列出每个**外部源文件路径**（精确绝对路径，如 `/home/example/project/docs/overview.md`）、允许的只读操作和授权来源；不得使用 `~`、glob 或目录通配符代替一个明确目标
3. 写入 `TASK.md`，注明外部目标默认不可修改；不得由仓库名称或关联关系推断额外范围；`TASK.md` 是 projection，不是事实源
4. 写入 `.hermes-task.json`

## 执行

1. 只读取当前用户明确指名的外部目标，或 `## Authorized External Targets` 中逐项列出的精确绝对路径（`read_file`, `search_files` 工具）
2. 将分析产出写入 `output/docs/`
3. 执行日志仍写入 `output/logs/`（日志始终在 task 目录）
4. 最终交付物在 `output/docs/`，除非用户或任务要求明确登记了另一个外部交付目标；该目标仍须经过 canonical guarded write/readback boundary

**核心纪律：外部路径必须逐项显式授权。** 未被当前用户明确指名、也未在任务表中登记的路径一律不得读取或操作；已授权的审计源默认只读，不允许 `write_file`、`patch`、`terminal(mv/cp/rm)` 等修改操作触及外部路径。任何例外都必须有 exact target、typed write-set、guarded service、receipt/evidence 和 readback；否则为 `NOT_IMPLEMENTED`/structured refusal。

示例目录结构：

```
tasks/<ts>.<name>-<hash6>/
├── output/
│   ├── docs/
│   │   ├── 01-platform-audit.md
│   │   └── 02-recommendations.md
│   └── logs/
│       └── output.20260610-152823.log
├── cache/
│   └── reproducible-work-state/
├── TASK.md
├── README.md
└── .hermes-task.json
```

## 修改

- 只读重新分析时重新读取已经授权的精确外部文件；外部文件绝不由本 task type 修改
- task-local 产出可以按领域流程更新，但不直接编辑 `TASK.md` checkbox/status 或其他 projection
- 外部目标的新增、删除、迁移和写入不是审计默认能力，缺少实现证据时标为 `NOT_IMPLEMENTED`/`PENDING`/`UNKNOWN`

## 清理、删除与迁移（canonical guarded boundary）

- `output/`、`cache/` 或 task-local 其他内容的清理，必须经 implementation-backed guarded service，使用 exact authorized root、typed target/write-set、identity、contract/CAS、append-only journal/event、recovery marker（如有）、receipt/evidence、projection 和 readback。
- `task_reset --hard` 是历史 legacy/reset 语义，当前应视为 `NOT_IMPLEMENTED`/structured refusal，不得执行；外部审计目标不因 reset 获得任何写权限。
- 原始 `rm -rf output/` 是禁止的 destructive fallback，不是可执行清理步骤；不得以 raw deletion 替代 guarded boundary。
- 直接重置 `TASK.md` checkbox/status 或直接运行 `update-index.py` 都不是 canonical mutation；不得借此伪造重置、完成或索引事实。
- 外部目标始终 exact-path/read-only；不得用 pipeline 参数、脚本、仓库关联或当前目录推断授权。没有清理/迁移实现证据时，必须返回 structured refusal 并标为 `NOT_IMPLEMENTED`、`PENDING` 或 `UNKNOWN`。

## 完成与交付

1. `output/docs/` 中存在交付物只构成候选 artifact evidence，不等于 success、acceptance 或 task completion
2. 通过 task-framework `completion-check` 进行只读 eligibility 检查；它不替代成功事件或 acceptance
3. 交付物、测试/readback、artifact digest、exact scope、receipt/evidence 和 reviewer identity 由 task-framework 的 `accept`/guarded review 流程处理；不得直接把 `TASK.md` 状态改为 `completed`，不得直接勾选完成
4. 不得直接运行 `update-index.py`；legacy index writer 是 refusal/compatibility surface。projection/index 只能由已验证的 canonical guarded projection/readback 路径产生
5. 若 runtime/CLI/schema/test 没有证明某条能力，明确写 `NOT_IMPLEMENTED`/`PENDING`/`UNKNOWN`，不得把审计文件存在或脚本返回当作完成凭据

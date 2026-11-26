# analysis 任务生命周期

本参考只保留 analysis task type 的输入、分析、产出和交付领域流程。task-framework 的 canonical contract、guarded service、event/replay、receipt/evidence 和 projection/readback 仍是唯一运行时权威；本文件不创建第二套 runtime authority，也不声称 runtime、schema、CLI 或具体 writer 已实现。

## Execution Focus

- objective：在不改变原始输入的前提下，生成可核验的分析文档和相关日志。
- scope：`input/` 中的源文件、analysis 文档、日志及本 task type 明确列出的交付证据。
- non-goals：不扩大到未授权的外部目标、任务状态/索引写入、共享目录清理或新的 runtime/CLI 能力。
- bounded cleanup/validation：只做有明确 typed target/write-set、guarded service、CAS/journal/recovery、receipt/evidence 和 readback 的清理/校验；缺证据即拒绝。
- no scope expansion：新发现的相邻修复、迁移或自动化需求转为 follow-up，不在本 task type 内隐式扩展。
- blocker-only：只处理当前 objective 的 blocker；非 blocker 记录为 follow-up。
- handoff/closeout：交付 scope、生成物、测试/readback 证据、剩余 blocker 和下一条验证命令；closeout 由 task-framework completion/accept/review 边界处理。

## 创建

1. 创建 `tasks/<ts>.<name>-<hash6>/` 目录，含 `input/` `output/` `cache/` `scripts/`
2. 从 external source 复制源文件（PDF、DOCX、图片等）到 `input/`；复制/迁移必须遵守 canonical target、scope 和 readback 边界
3. 写入 `TASK.md`，Data Flow 中将源文件路径写为 `input/<filename>`；`TASK.md` 是 projection，不是事实源
4. 写入 `.hermes-task.json`

## 执行

1. 从 `input/` 读取源文件，并保留原始 input 不被 analysis 流程改写
2. 生成分析文档写入 `output/docs/`
3. 分析文档写入 `output/docs/`；只有当前用户指名的外部交付目标，或 `## Authorized External Targets` 中逐项登记了写入操作的外部目标，才能作为例外写入，并仍须通过 canonical guarded boundary
4. 执行日志仍写入 `output/logs/`（日志始终在 task 目录）
5. 最终交付物默认在 `output/docs/`

示例目录结构：

```
tasks/<ts>.<name>-<hash6>/
├── input/
│   └── source.pdf
├── output/
│   ├── docs/
│   │   ├── 01-pdf-analysis.md
│   │   ├── 02-prd-overview.md
│   │   └── 03-prd-modules.md
│   └── logs/
│       └── output.20260610-152823.log
├── cache/
│   └── reproducible-work-state/
├── TASK.md
├── README.md
├── CHANGELOG.md
└── .hermes-task.json
```

## 修改

- analysis 可以更新自己的产出和日志；`input/` 源文件保持不变
- 修改对应输入后才需要重跑受影响的 phase；不把已有输出存在视为 completion
- 不直接编辑 `TASK.md` checkbox/status；人类可读文件由 canonical projection 路径派生

## 清理、删除与迁移（canonical guarded boundary）

- 任何 output/cache 清理、文件删除或目录迁移，都必须由 implementation-backed guarded service 处理：解析 authorized root/scope，校验完整 identity、contract/CAS，并提交 typed target 与 typed write-set。
- 成功路径必须产生 append-only event 或 mutation journal、CAS 结果、recovery 状态（如有）、receipt/evidence，以及 projection 和字节/摘要/readback；partial write 不是成功，恢复必须另行授权。
- `task_reset --hard` 是历史 legacy/reset 语义，当前应视为 `NOT_IMPLEMENTED`/structured refusal，不得执行；不得把脚本、文档或旧 wrapper 当作授权。
- 原始 `rm -rf output/` 是禁止的 destructive fallback，不是可执行清理步骤；不得用 raw recursive deletion 替代 guarded write-set。
- 直接重置 `TASK.md` checkbox/status，或直接运行 `update-index.py`，都不是 canonical mutation；它们只能作为历史/legacy writer 语境被拒绝，不能产生状态或索引事实。
- 自定义 `scripts/clean.sh` 不能提升授权；没有上述实现证据时，清理路径必须标为 `NOT_IMPLEMENTED`、`PENDING` 或 `UNKNOWN` 并返回 structured refusal。
- `input/` 默认保留且不可被清理触及；任何例外迁移也必须单独声明 typed target/write-set 并完成 readback。

## 完成与交付

1. `output/docs/` 中存在交付物、测试结果和 readback 只构成候选证据，不等于 success、acceptance 或 task completion
2. 通过 task-framework `completion-check` 进行只读 eligibility 检查；它不替代成功事件或 acceptance
3. 交付物、测试/readback、artifact digest、scope、receipt/evidence 和 reviewer identity 由 task-framework 的 `accept`/guarded review 流程处理；不得直接把 `TASK.md` 状态改为 `completed`，不得直接勾选完成
4. 不得直接运行 `update-index.py`；旧 index writer 是 legacy/refusal surface。任何索引或其他 projection 只能由已验证的 canonical guarded projection/readback 路径产生
5. 若缺少 runtime/CLI/schema/test 对某条能力的证据，明确标为 `NOT_IMPLEMENTED`/`PENDING`/`UNKNOWN`，不得从 output 存在、脚本参数或本参考文本推断实现

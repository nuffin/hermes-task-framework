# video-pipeline 任务生命周期

本参考只保留 video pipeline 的输入保护、五阶段媒体流程和产出证据。task-framework 的 canonical contract、guarded service、event/replay、receipt/evidence 和 projection/readback 仍是唯一运行时权威；本文件不创建第二套 runtime authority，也不声称 runtime、schema、CLI 或具体 writer 已实现。

## Execution Focus

- objective：在保护 `REQUIREMENTS.md` 与 `images/` 的前提下，按五阶段 pipeline 生成可播放且可复核的媒体产出。
- scope：`input/` 中的需求与图片、pipeline phases、task-local output、测试和播放/readback 证据。
- non-goals：不扩大到未授权输入迁移、共享目录清理、task 状态/索引 writer 或新的 runtime/CLI 能力。
- bounded cleanup/validation：清理、删除、迁移和播放/产出验证都必须有明确边界；删除/迁移须经 guarded service、typed target/write-set、CAS/journal/recovery、receipt/evidence 和 readback。
- no scope expansion：pipeline 中发现的相邻剪辑、脚本、配置或基础设施问题转为 follow-up，不隐式改变 task scope。
- blocker-only：只处理当前视频交付 blocker；非 blocker 记录为 follow-up。
- handoff/closeout：交付 phase 状态、最终 artifact、ffprobe/测试/readback 证据、剩余 blocker 和下一条验证命令；closeout 由 task-framework completion/accept/review 边界处理。

## 创建

1. 通过 `task_create --skill <video-skill>` 创建
2. 创建 `tasks/<ts>.<name>.<hash6>/` 目录，含 `input/` `output/` `scripts/`
3. 用户填写的 `REQUIREMENTS.md` 和 `images/`（封面图片）放在 `input/`
4. `<video-skill>` 的 `scripts/create_task.py` 生成初始 `TASK.md`
5. 写入 `.hermes-task.json`

## 执行

完整的 5 阶段流水线，使用 `pipeline.py` 驱动：

| Phase | 生成到 | 说明 |
|-------|--------|------|
| 0 | 自身 | 解析 REQUIREMENTS.md → 翻译（如需要） |
| 1a | `output/tts-<hash6>/` | TTS 音频 |
| 1b | `output/image-slideshow-<hash6>/` | 封面视频 |
| 1c | `output/subtitle-gen-<hash6>/` | 字幕 |
| 2 | `output/` | 计算时间线 → RECORDING.md + COMPOSITING.md |
| 3 | `output/browser-video-recording-<hash6>/` | 浏览器录屏 |
| 4 | `output/compositing-<hash6>/` | 合成最终视频 |

阶段输出、ffprobe 结果和 pipeline 日志都是 artifact/test/readback evidence；输出存在本身不是 task completion。

示例目录结构（执行后）：

```
tasks/<ts>.<name>-<hash6>/
├── input/
│   ├── REQUIREMENTS.md
│   └── images/
│       └── cover.png
├── output/
│   ├── tts-a3f8c2/
│   │   ├── audio_000001.mp3
│   │   └── audio_manifest.json
│   ├── image-slideshow-a3f8c2/
│   │   └── slideshow.mp4
│   ├── subtitle-gen-a3f8c2/
│   │   └── subtitle_0001.mp4
│   ├── browser-video-recording-a3f8c2/
│   │   └── video.mp4
│   ├── compositing-a3f8c2/
│   │   └── output.mp4
│   ├── RECORDING.md
│   └── COMPOSITING.md
├── TASK.md
├── README.md
├── CHANGELOG.md
└── .hermes-task.json
```

> **迁移说明：** 现有 pipeline 任务可能还把 `REQUIREMENTS.md` 和 `images/` 放在根目录。迁移到 `input/` + `output/` 模型前，必须先解析 authorized root/scope 和 exact typed target/write-set，再由 implementation-backed guarded service 执行，并取得 CAS/journal/recovery、receipt/evidence、projection 和 readback；没有这些证据时标为 `PENDING`/`NOT_IMPLEMENTED`，不得用 raw move/copy/delete 推进。

## 修改

- **禁止修改 `input/REQUIREMENTS.md` 和 `input/images/`** — 需要改时告知用户，让用户自己在授权边界内改
- 修改后需要重新执行受影响的 pipeline phases，并重新生成测试/readback 证据
- 不直接编辑 `TASK.md` checkbox/status；它是 projection，不是 pipeline 事实源

## 清理、删除与迁移（canonical guarded boundary）

- 所有 output/cache 清理、阶段产物删除或根目录到 `input/` 的迁移，必须由 implementation-backed guarded service 处理，携带 exact typed target/write-set、完整 identity、contract/CAS、append-only journal/event、recovery marker（如有）、receipt/evidence、projection 和字节/摘要/readback。
- `pipeline.py --clean` 只是 pipeline 参数，不能自动取得 task-framework authorization；除非有上述实现证据，它只能标为 `PENDING`/`NOT_IMPLEMENTED`，不得当作安全清理契约。
- 原始 `rm -rf output/` 是禁止的 destructive fallback，不是可执行步骤；不得以 raw recursive deletion 替代 guarded write-set。
- `task_reset --hard` 是历史 legacy/reset 语义，当前应视为 `NOT_IMPLEMENTED`/structured refusal，不得执行。
- 直接重置 `TASK.md` checkbox/status 或直接运行 `update-index.py` 都不是 canonical mutation；不得由此制造完成或索引事实。
- 任何 partial write、CAS/readback 冲突或缺失 evidence 都不是成功；保留可用 receipt/journal/recovery 信息，后续恢复需单独授权。
- `input/REQUIREMENTS.md` 与 `input/images/` 默认必须保留；任何例外都需要独立的 exact target/write-set 和 guarded readback。

## 完成与交付

1. 确认 `output/compositing-<hash6>/output.mp4` 存在且可播放（ffprobe 验证）只提供 artifact/test/readback evidence，不等于 success、acceptance 或 task completion
2. 通过 task-framework `completion-check` 进行只读 eligibility 检查；它不替代成功事件或 acceptance
3. 交付物、测试/readback、artifact digest、scope、receipt/evidence 和 reviewer identity 由 task-framework 的 `accept`/guarded review 流程处理；不得直接把 `TASK.md` 状态改为 `completed`，不得直接勾选完成
4. 不得直接运行 `update-index.py`；legacy index writer 是 refusal/compatibility surface。projection/index 只能由已验证的 canonical guarded projection/readback 路径产生
5. 若 runtime/CLI/schema/test 没有证明某条 pipeline 清理、迁移、完成或索引能力，明确标为 `NOT_IMPLEMENTED`/`PENDING`/`UNKNOWN`，不得把输出存在、pipeline 参数或脚本完成当作实现或完成凭据

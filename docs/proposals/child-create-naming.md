# 方案：child-create 目录命名与创建路径统一（含守卫改名操作设计）

- 状态：提案（步骤 `0.1-proposal`，只读源码 + 写文档，**未改任何代码**）
- **已实现（1.7.0，2026-12-30；D46 · D86=a · D87=b）**：(A)+(B) 全部落地并对既有套件绿（基线 v1.6.15 = 1364 passed + 7 subtests / 0 failed → 1.7.0 = 1388 passed + 7 subtests / 0 failed，与 `skills/task-framework/CHANGELOG.md` 1.7.0 条目一致），`child-rename` 未对任何存量目录执行。实现偏差（以实现为准，本文其余内容保持提案原貌）：
  1. §2.3-3 / A-7 的字面片段 `task_directory_name(f"{slug}-{h}", h)` 会产出 `{slug}-{h}-{h}`，与"字节不变"及回归守卫 `test_nested_subtasks.py:63` 矛盾；实际为 `task_directory_name(slug, h)`（产出 `{ts}.{slug}-{h}`，字节不变）。
  2. §3.4 日志阶段名未采用：复用 `.reparent-journal.jsonl` 既有状态机，使 `reparent-resume/rollback` 无需分叉即可识别改名事务。
  3. §3.4「父侧 receipt」改为子侧 `kind: child-rename` receipt 携带 `parent_cas`（父流无事件可绑定）。
  4. 新增守卫：目录名**形态**已符合规则（`phase2/reparent.py` `_RENAME_NAME.fullmatch(child.name)`，形态 `YYYYmmdd-HHMMSS.<task_id>-<hash6>`）→ `REPARENT_PRECONDITION`「directory already follows the current naming rule」，否则 (A) 之后新建子任务会退化为 in-place 并被事件 schema 拒绝。按形态而非「派生名 == 现名」判定（tf1c 偏差 9）：规则下创建的子任务目录名可能比其 `CREATED` 时间差一秒（目录在事件采样前命名），不构成改名理由；「派生名 == 现名」的相等比较仅作不可达的防御性守卫保留（`reparent.py:426-430`）。
  5. B-3 需放宽 `_verify_child_receipt` 的 `child_snapshot_id` 相等，本文未提及；实现为**精确清单**而非整体放宽（`phase2/mutation.py` `_verify_rename_only`，仅在子流经 `readback_child_binding` 验证过改名链、`allow_relocated` 时调用，调用点 `:648-651`）：子事件流恰为 `CREATED` + 改名的 `SUBTREE_RELOCATED`（`operation: child-rename`）、receipts 恰为 `bootstrap` + `child-rename` 且绑定该事件（`source_digest`、`request_id`）、改名 receipt 记录的 `state_digest` / `contract_digest` 仍等于当前值、无 `needs_recovery` 与 recovery history；其余任一事件、receipt 或恢复标记一律 `BLOCKED`，与未改名子任务「不再等于创建快照即 BLOCKED」对称；`parent_snapshot_id` 与创建事实链保持原样严格。
  6. 已提交的 `child-rename` 无逆向（新名服务端派生，"改回旧名"不可表达）；`reparent-rollback` 仅允许**提交前**回退——含发布后（phase=`published`）、提交事件落地前的崩溃（`tests/test_child_rename.py` `[reparent-rollback]` 用例：旧目录逐字节还原、journal `aborted`；发布后硬崩溃由 `reparent-resume` 从旧地址完成或由 `reparent-rollback` 回退）；提交事件落地后 `reparent-rollback` 以 `REPARENT_PRECONDITION`「a derived child-rename has no inverse placement」拒绝（`phase2/placement_recovery.py` `_validate_inverse`；未提交事务在其之前已由 `_undo_uncommitted` 回退）。
  7. `phase2/placement_recovery.py` 需改动（`_check_paths` 原要求 `old.name == new.name`），不在 §4.1 清单内但为 §3.4「由 resume/rollback 识别」所必需。
- 已知残余（1.7.0；rv35 F2 💡，只读重放路径、零写入，不阻断；本轮不实现）：`_verify_rename_only` 只比对 events / receipts / recovery / state / contract，不比对 `source_manifest` 与 `index`——改名后（含改名前引入）在子目录带外新增 source 文件（如 `notes.txt`）并 `_refresh_index` 后，重放仍 `replay: True`，而未改名子任务同样操作会 `BLOCKED`「child-create receipt readback digest mismatch」（rv35 探针 P4：范围比作者自述「仅改名后」更宽）；`TASK.md` 带外编辑仍被 canonical readback 以「projection manifest drift detected」拒绝（探针 P5：作者自述「仅改投影文件 TASK.md/INDEX」中 TASK.md 一项不成立，实际残余是 source 文件 / INDEX 维度）。闭合另立项：改名 receipt `readback` 增记 `part["sources"]` digest 并在 `_verify_rename_only` 比对（小修），或 journal verified 行记录子 snapshot id（持久锚点）。
- 日期：2026-12-29
- 基线：`main` v1.6.15 = `8bf9956`；worktree 分支 `fix/child-create-naming-20261229`
- 范围：(A) `child-create` 目录命名与创建路径统一 + (B) 守卫改名操作设计（D46「A+B」）。
  按 STEER-02：现有目录 `child-eir538-silence-period-reminders-d80297` **现在不改名、不计划改名**；
  本文只写 (B) 的操作设计，不含"改好后用它改名"的执行步骤。
- 用户原话（2026-12-29）：「在一个任务里创建子任务，就是"以父任务的 subtasks/ 目录为任务根，创建一个任务"，和创建一个主任务完全没有区别，就是一个可以递归进行的操作。」「子任务的目录名前面没有 YYYYmmdd-HHMMSS 的日期时间前缀」。

---

## 0. 一句话结论

1. **目录初始化其实已经统一**：`child-create` 在 `phase2/mutation.py:679` 直接调用 `bootstrap_task()`——与顶层任务同一个函数。"独立的脚本"只是 **一行命名代码**（`mutation.py:651`）自己拼了个 `child-<task_id>-<hash6>`，而顶层命名由调用方 `scripts/manage_task.py:773` 拼 `{YYYYmmdd-HHMMSS}.{slug}-{hash6}`。两者都没有一个共享的"命名函数"。
2. 方案 (A)：引入**唯一**命名函数 `task_directory_name(task_id, hash6, moment=None)`，顶层与子任务都调它；子任务目录变为 `<parent>/subtasks/YYYYmmdd-HHMMSS.<task_id>-<hash6>/`；**去掉 `child-` 前缀**（源码中没有任何读路径依赖该前缀，见 §2.2）。改动面：1 个新函数 + 2 处调用 + 2 个测试文件 + 文档。
3. 方案 (B)：新增守卫操作 `child-rename`（不扩展 `child-move`），本质是"同父、换 basename、不改边"的子树原地迁移，复用已有的 `SUBTREE_RELOCATED` 级联与回读分支。用户点出的"目录内大量完整路径"问题经逐文件核实：**绝对路径只出现在出处字段（`actor.task_root`、config path），从不被框架当作定位依据，也从不重写**；真正受影响的只有 append-only 事件/receipt 里的**相对** `root_relpath`，框架已有覆盖机制。风险可控但收益有限（新命名生来带前缀，改名只剩存量用途）——**(B) 是否实现取决于用户是否仍要改名存量目录**；若不改，(A) 可单独发布。

---

## 1. 源码事实表（基线 `8bf9956`，全部 path:line 实读）

| # | 事实 | 位置 |
|---|---|---|
| F1 | 顶层任务目录名在**调用方**拼：`directory = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.{slug}-{h}"`，`h = hash6()` = `secrets.token_hex(3)`（**随机**）；`--parent` 时落到 `<parent>/subtasks/<directory>`；`task_id = f"{slug}-{h}"`，故顶层目录 ≡ `{ts}.{task_id}` | `scripts/manage_task.py:742-774`, `:219-221` |
| F2 | Phase 3 `bootstrap` **不命名目录**：CLI 接 `contract_json`，`--root` 由调用方给出，只初始化给定根 | `phase3/cli.py:239-245`；`phase3/service.py:428-466` |
| F3 | 目录骨架由 `bootstrap_task()` 唯一生成：`task-contract.yaml`、`TASK.md`、`metadata`、`runtime/state.yaml`、`runtime/state/events.jsonl`、`runtime/receipts/`、`runtime/evidence/`、`runtime/INDEX.md`、`runtime/steps/<id>/{BRIEF.yaml,TODO.md,LOG.md,MEMORY.md}`、`_write_source_manifest`、aux 目录（`input`、`output/docs`、`output/logs`、`cache`、`scripts`、`tmp`）、aux 文件、inbox 拷贝 | `phase2/runtime.py:1816-1915` |
| F4 | `child-create` **已复用** `bootstrap_task(child_root, child_contract, steps=request["child_step_briefs"])`——未传 `auxiliary_dirs/auxiliary_files/inbox_source` | `phase2/mutation.py:679` |
| F5 | `child-create` 目录命名：`child_name = "child-" + child_contract["task_id"].replace("/", "-").replace("\\", "-") + "-" + link_id[-6:]`；`child_root = self.root / "subtasks" / child_name` | `phase2/mutation.py:651-652` |
| F6 | `link_id = "child-link-" + content_digest({request_id, parent_task_id, child_task_id})[:24]`——**确定性**，同请求重放得同名 | `phase2/mutation.py:639` |
| F7 | `child-create` 重放分支**不重算目录名**：`child_root = self.authorized_root / event_child["root_relpath"]`（按父事件记录定位） | `phase2/mutation.py:558-582` |
| F8 | 子任务身份识别**只靠 `task-contract.yaml`**：`_children()` 枚举 `subtasks/` 下全部目录（不看前缀）；`_matching_tasks()`/`_locate()`/`_canonical_child_task_id_exists()` 都读 contract `task_id` | `phase2/reparent.py:71-78, 81-113`；`phase2/mutation.py:202-230` |
| F9 | `active_edges()` 注释："Fold edges by identity, never by the historical directory name" | `phase2/runtime.py:435-436` |
| F10 | `_location()` 只做结构校验（相对根奇数层深、偶数位分量全是 `subtasks`），**不校验 basename** | `phase2/reparent.py:60-68` |
| F11 | `child-move`/`child-adopt`/`child-promote`/`task-relocate` 目的地**保留 basename**：`destination = (target / "subtasks" if target else dest_root) / child.name` | `phase2/reparent.py:401` |
| F12 | 顶层发现：`folder == root and dated_only and not task.name.startswith(("2", "child-"))`；`hash6()` 从尾部 `-([a-z0-9]{6})` 提取；`_marked()` 要 `TASK.md` 或 `.hermes-task.json`；`lookup()` 偏好嵌套候选（"stale top-level copy of a migrated child"） | `scripts/task_discovery.py:7-14, 33-39, 51-60` |
| F13 | 父子绑定回读：子合同 `parent_root_relpath`、父 `CHILD_CREATED.child.root_relpath` 都是**相对 `authorized_root`** 的路径；回读把子目录**实际** relpath 与 `recorded` 比对，`recorded` = `CHILD_CREATED` 记录值，或子流最近一条 `SUBTREE_RELOCATED.new_root_relpath` | `phase2/runtime.py:2615-2624` |
| F14 | `SUBTREE_RELOCATED` 事件 schema：payload 键集固定 `{operation, request_id, reason, moving_task_id, old_binding, new_binding, old_root_relpath, new_root_relpath}`；`operation` 枚举只有四个 placement 操作；`top = moving_task_id == task_id` 时要求 binding 为**空集**且 `operation == "task-relocate"`；非 top 要求 binding 可变字段仅 `depth`/`parent_root_relpath` | `schema/core.py:426-454` |
| F15 | reducer 对 `SUBTREE_RELOCATED`：校验 `old_binding == 当前 binding`，然后替换为 `new_binding`（`old == new` 天然合法） | `phase2/runtime.py:1150-1153` |
| F16 | 回读校验：合同 binding 必须等于最近一条 `REPARENTED`/`SUBTREE_RELOCATED` 的 `new_binding` | `phase2/runtime.py:2282-2284` |
| F17 | `_old_edge` 显式声明："An out-of-band rename is not a second valid edge. Only preflight checks this narrowly defined case; ordinary readback stays strict." | `phase2/reparent.py:180-194` |
| F18 | `_verify_child_creation_facts`：有 `SUBTREE_RELOCATED` 时用 `CREATED` payload 的 binding 快照比对原始边，并跳过 contract_digest 比对（"Compare the original edge with CREATED, not the descendant's new location"） | `phase2/runtime.py:2655-2677` |
| F19 | 命令注册：`bootstrap` writes 含 `TASK.md`/`.gitignore`；`child-create` writes `subtasks/<child>/`，`legacy="refuse"` | `phase3/registry.py:152-153` |
| F20 | actor 身份含 `task_root`（= service root 绝对路径）；`_identity` 校验 `task_root.resolve() == self.root`；迟到结果 `task_root != str(self.root)` 即隔离 | `phase3/service.py:285-292, 1125-1126` |
| F21 | 重放比对**整个 actor**（含 `task_root`）：不等即 `REPLAY_CONFLICT` | `phase2/mutation.py:567` |
| F22 | `_event()` 的 `occurred_at` 取自 `_now()`，不可注入；`occurred_at` 是 transport metadata，不进 replay 内容 | `phase2/mutation.py:99-106`；`phase2/runtime.py:1084` |
| F23 | `_scope_root()` 按 `subtasks` 结构向上找顶层树；`_canonical_parent_depth` 算深度；depth>1 需 confirmation | `phase2/mutation.py:163-168, 615-632` |
| F24 | `upgrade-source/YYYYMMDD-HHMMSS` 是升级**代际目录**，与任务命名无关（避免误判为第三套命名） | `phase3/legacy_upgrade.py:38-50, 1280-1339` |
| F25 | placement 事务骨架：`place()` + `.reparent-journal.json`；receipt kinds `REPARENTED→reparent`、`CHILD_ATTACHED→child-attach`、`CHILD_DETACHED→child-detach`、`SUBTREE_RELOCATED→subtree-relocate` | `phase2/placement.py:1-18`；`phase2/reparent.py:55-57` |

### 1.1 实测抽样（现有子任务，只读）

对象：`/home/hauzer/studio/hermes/works/eir/tasks/20261228-234800.tx1-test-bug-intake-desk-2d122c/subtasks/child-eir538-silence-period-reminders-d80297`（23 个文件；顶层条目 `INDEX TASK.md cache input metadata output runtime scripts task-contract.yaml tmp`，**无 `.hermes-task.json`**——canonical child-create 不写 legacy 投影，`runtime.py:1861-1862` 仅在 metadata 含 `legacy_hash/legacy_name` 时写）。

`grep -rl "/home/hauzer"` 命中（相对子目录）：

| 文件 | 绝对路径字段 | 指向 |
|---|---|---|
| `runtime/state/events.jsonl`（1 条 `CREATED`） | `actor.task_root`、`identity.task_root`、`identity.provenance.config_sources[].path` | `task_root` = **父任务根**（child-create 以 `--root <parent>` 执行），**不是子任务自身路径**；config path = `~/.hermes/.../config.yaml` |
| `runtime/state.yaml` | `identity.task_root`、`provenance.config_sources[].path` | 同上（events 归约出的投影） |
| `runtime/receipts/receipt-970146abf6f101e32af2.json` | identity 同上 | 同上 |
| `tmp/.task-framework-active-process.json` | 活动进程记录 | 运行时文件 |

不含任务路径：`task-contract.yaml`（只有 `parent_root_relpath: "20261228-234800.tx1-test-bug-intake-desk-2d122c"`，相对）、`runtime/state/source-manifest.json`（相对路径 + digest）、`INDEX`（`_index_value` 用 `p.relative_to(root)`，`runtime.py:1612-1613`）、`runtime/steps/*/BRIEF.yaml`。

父树中含子目录**名**的文件（7）：`runtime/state/events.jsonl`（`CHILD_CREATED.payload.child.root_relpath`）、`runtime/receipts/receipt-2da1fa276ee5749bfb49.json`（child-create receipt）、`desk/ledger.md`、`desk/.ledger.md.swp`、`lanes/20261229-213303.proptf-871b4b/input/STEER-01-d46.md`、`.../input/STEER-02-d46-correction.md`、`.../runtime/lane-proptf.log`（后五个是人工/代理文档，非框架事实）。

---

## 2. (A) 目标：命名与创建路径统一

### 2.1 命名规则

```text
<parent>/subtasks/YYYYmmdd-HHMMSS.<task_id>-<hash6>/
```

- `YYYYmmdd-HHMMSS`：本地时区墙钟、秒精度（PS `task-timestamp-convention` §1）。它是**导航投影**，不是生命周期时间（convention §5）；来源与顶层一致：`datetime.now()`（F1）。
- `<task_id>`：子合同 `task_id`，`/`、`\` 替换为 `-`（保留 F5 的防御）。
- `<hash6>`：`link_id[-6:]`（不变，F6；确定性 → 同请求重放同名）。
- 示例：`subtasks/20261229-212216.eir538-silence-period-reminders-d80297/`。

与顶层的关系：顶层 `task_id = f"{slug}-{h}"`、目录 = `{ts}.{task_id}`（F1）；子任务目录 = `{ts}.{task_id}-{hash6}`。两者都以 `-<6 hex>` 结尾 → `task_discovery.hash6()` 正则兼容（F12）。

### 2.2 `child-` 前缀：**推荐去掉**

| 论点 | 证据 |
|---|---|
| 用户定义就是"与主任务无区别" | 去掉后目录名与顶层同构 |
| 源码零依赖 | F8（识别靠 contract）、F9（边按身份折叠）、F10（结构校验不看名）、F11（移动保留 basename）。全仓 grep `"child-`/`'child-` 在 `phase2/phase3/schema/scripts` 中命中的全是命令名（`child-create`/`child-move`/…）、journal 文件名、`child-link-` 前缀、`child-depth-confirmation`，**没有一处用目录前缀判定"这是子任务"** |
| 唯一的 `startswith(("2","child-"))` 在**根层**发现过滤（F12） | 其 `child-` 分支是为"迁移后残留的顶层 child 副本"兜底（`task_discovery.py:55` 注释），子任务本就位于 `subtasks/` 下、不在根层；新命名以 `2` 开头，被 `child-promote` 提到顶层后**自然通过** `dated_only` 过滤，反而不再需要特例 |
| 保留的唯一好处"肉眼可辨" | 目录已在 `subtasks/` 下，位置本身表达层级；前缀正是用户指出的不一致 |
| 保留的代价 | 两套格式并存 → 文档/测试/工具维护两种正则 |

不采用的变体：`YYYYmmdd-HHMMSS.child-<hash6>`（legacy `create --parent` 的风格，`tests/test_nested_subtasks.py:63`）——那是调用方把 slug 传成 `"child"` 的结果，不是框架规则。

### 2.3 创建路径统一

**现状**（纠正"独立脚本"的感知）：

| 环节 | 顶层（Phase 3 `bootstrap`） | 顶层（legacy `create`） | `child-create` |
|---|---|---|---|
| 目录名谁拼 | 调用方（人/agent 按 convention） | `manage_task.py:773` | **`mutation.py:651` 自己拼** |
| 目录初始化 | `bootstrap_task`（service.py:460） | 同（经 Phase 3） | **`bootstrap_task`（mutation.py:679）——已复用** |
| aux 文件 | 调用方可传 `auxiliary_files`/`inbox_source` | `README.md`/`MEMORY.md`/`CHANGELOG.md`（manage_task.py:790-794） | 不传 |
| 仓库策略 | `prepare_repository` → `.gitignore`（service.py:452-457） | 同 | 无（子目录不是仓库根） |
| 父子绑定 | — | 仅写 legacy metadata | 先把 binding 并入子合同（`child_contract.update(binding)`，mutation.py:640-646）再 bootstrap；bootstrap 后 append 子 `CREATED`（681-682） |

即：**初始化已统一，分叉只有"名字"一行**。

**方案（最小改动）**：

1. 新增唯一命名函数（建议放 `phase2/runtime.py`，与 `bootstrap_task` 同模块）：
   `task_directory_name(task_id: str, hash6: str, moment: datetime | None = None) -> str`
   → `f"{moment or datetime.now():%Y%m%d-%H%M%S}.{task_id.replace('/', '-').replace('\\', '-')}-{hash6}"`。`moment` 可注入供测试固定时间。
2. `mutation.py:651` 改为 `child_name = task_directory_name(child_contract["task_id"], link_id[-6:])`。
3. `manage_task.py:773` 改为 `directory = task_directory_name(f"{slug}-{h}", h)`——输出**字节不变**（F1：`task_id == f"{slug}-{h}"`），`tests/test_nested_subtasks.py:63` 成为回归守卫。
4. `bootstrap_task` 签名不动；它已接受任意 `root`，父子绑定通过合同进入（646），不需要"父事件"参数。

**不需要参数化的点（已核实）**：`bootstrap_task(root, contract, steps)` 的 `root` 已是参数；子 `CREATED` 事件在 bootstrap 之后由 `EventStore(child_root).append` 写入（682），父 `CHILD_CREATED` 在子事实落地后写入（694-695）——顺序正确，无需改。

**保留的差异（不在本方案内统一，见待确认 5）**：子任务默认不写 `README.md`/`MEMORY.md`/`CHANGELOG.md`；无 `.gitignore`/仓库策略。

### 2.4 递归

孙子任务同理：`<child>/subtasks/{ts}.{task_id}-{hash6}/`。命名函数与深度无关；`_scope_root`（F23）按 `subtasks` 结构找顶层；`_canonical_parent_depth` 算深度；depth>1 走既有 confirmation/authorization（617-632）。`_location()` 的奇数深度结构校验（F10）对任意深度成立——**无深度假设**。

### 2.5 兼容

- 既有 `child-*` 目录：识别靠 contract（F8），`describe`/`repair-check` 不读目录名 → **零改动**继续工作。不改名、不迁移（STEER-02）。
- `child-move`/`task-relocate`：basename 保留（F11），对新旧命名一视同仁。
- `task_discovery.discover(dated_only=True)`：子任务不在根层，不受影响；`lookup()` 偏好嵌套候选的逻辑不变。
- 同一父目录下新旧命名并存：`_children()` 按字典序枚举，无顺序语义依赖（F9 按身份折叠）。
- 重放（F7）：按父事件记录的 relpath 定位，**不重算名字** → 时间戳命名对重放安全。

---

## 3. (B) 守卫改名操作 `child-rename` 设计

### 3.1 推荐：新增 `child-rename`，不扩展 `child-move`

| 候选 | 否决理由（源码） |
|---|---|
| 扩展 `child-move` 接受新 basename | ① `child-move` preflight **拒绝源/目标父相同**（`reparent.py:405-406` "source and target parent are identical"），改名正是同父，扩展需放松一条安全检查；② `child-move` 改边：写 `CHILD_DETACHED`+`CHILD_ATTACHED`、生成**新** `parent_link_id`（`core.py:403`）、改 `parent_epoch/revision`；改名不改任何绑定字段。借用会使原 `CHILD_CREATED` 边被 detach，`_verify_child_creation_facts` 走 `CHILD_ATTACHED` 分支（`runtime.py:2641-2654`）——语义错误 |
| 复用 `task-relocate` | 仅接受**顶层**源（`reparent.py:409-410` "a top-level source is required"），不能用于嵌套子任务 |
| out-of-band `mv` | F17：框架明确视为无效边（"not a second valid edge"） |
| **新增 `child-rename`** | 改名 = "同父、换 basename、不改边"的子树原地迁移，与 `SUBTREE_RELOCATED` 语义完全吻合（F14/F15/F16），可复用其级联（descendant 事件、合同 `parent_root_relpath` 改写、INDEX 重建）、回读分支（F13 已识别 `SUBTREE_RELOCATED.new_root_relpath`）与事务骨架（F25）；新 request schema + 新命令 spec = 显式审计、边界清晰 |

### 3.2 路径引用清单（STEER-02 必答题：哪些文件/字段含路径，改名怎么处理）

**A. 规范事实（append-only，不可重写；重写会改 digest、毁掉全部 receipt/重放）**

| 文件 / 字段 | 路径形式 | 含什么 | 改名后处理 |
|---|---|---|---|
| 父 `runtime/state/events.jsonl` → `CHILD_CREATED.payload.child.root_relpath` | 相对 `authorized_root` | 子目录**旧**名 | 不重写；由子流 `SUBTREE_RELOCATED.new_root_relpath` 覆盖——**已有机制**（F13） |
| 父 `runtime/receipts/<child-create receipt>.result.child.root_relpath` | 相对 | 同上 | 历史证据，保留；`_verify_child_receipt` 仅在 child-create/resume 调用 |
| 子 `runtime/state/events.jsonl` 每条 `actor.task_root`/`identity.task_root` | **绝对** | 执行该命令时的 `--root`：`CREATED` 为父根；从子任务内执行的命令为子任务**旧**绝对路径 | **出处（provenance）**，不是定位依据（框架按 contract `task_id` 定位，F8）；保留不重写 |
| 子 events `identity.provenance.config_sources[].path` | 绝对 | `~/.hermes/.../config.yaml` | 与任务路径无关 |
| 子 `runtime/receipts/*.json` 的 identity | 绝对 | 同 `task_root` | 保留 |
| 孙辈 events `actor.task_root`（若从被改名任务内创建） | 绝对 | 被改名任务**旧**绝对路径 | 出处，保留 |

**B. 投影（可重建）**

| 文件 | 路径形式 | 改名后 |
|---|---|---|
| 子 `runtime/state.yaml` `identity.task_root` | 绝对 | 由 events 归约，重建后仍是历史值；无需改 |
| `TASK.md`、`metadata`、`runtime/INDEX.md`、`runtime/steps/*/TODO.md|LOG.md|MEMORY.md` | 无路径 | INDEX 重建即可 |
| `.hermes-task.json`（仅 legacy 子任务）`parent_path` | 相对（**父**名） | 子改名不影响；只有父改名才需更新 |

**C. 不含任务路径**：`task-contract.yaml`（只有 `parent_root_relpath` = 父的相对路径，无自身路径）、`runtime/state/source-manifest.json`（相对 + digest）、`runtime/steps/*/BRIEF.yaml`（抽样不含 `/home/hauzer`；若作者手写绝对路径属内容问题，不在框架处理范围）。

**D. 非框架文档（会过期，不构成完整性失败）**：`desk/ledger.md`、`desk/.ledger.md.swp`、`lanes/*/input/STEER-*.md`、`lanes/*/runtime/*.log`——抽样中 5 个文件含旧目录名，改名后为陈旧引用，需人工/后续文档更新。

### 3.3 路径是事实还是投影

- **相对 `root_relpath` 是事实**（写在 append-only 事件与 receipt 里，参与 digest），但它是"创建/迁移**当时**为此值"的事实；**当前值 = 事实链上最近一条位置事件**（`CHILD_CREATED` → `SUBTREE_RELOCATED`…）。这是框架既有模型（F13、F18）。
- **绝对 `task_root` 是出处**：谁从哪里执行；不参与定位。
- **目录名本身是投影**（F9 注释；`docs/SUBTASKS.md:36-38` "Keep the directory name and `ref:<hash6>` intact" 是对 out-of-band 操作的禁令，不是否定守卫改名的可能）。

### 3.4 操作设计

**请求 `child-rename-request/v1`**
`{schema, version, request_id, child_task_id, expected_child_epoch, expected_child_revision, expected_parent_epoch, expected_parent_revision, reason, subtree_confirmation?}`
——**不接受自定义 basename**：新名由服务端派生（避免第二套命名进入请求面）。`subtree_confirmation` = 后代计数（与 placement 一致，`reparent.py:458-461`）。

**新名派生**：`task_directory_name(child_task_id, hash6, moment)`，其中 `hash6` = 现目录名尾部 6 位（保持 `ref:<hash6>` 与 `task_discovery.lookup` 稳定），`moment` = 子 `CREATED.occurred_at`（UTC）→ `astimezone()` 本地显示（convention §4 允许"derived display"）。**时间戳取 CREATED 时间，不是改名时刻**（STEER-01）。`occurred_at` 不可解析 → 拒绝（`BLOCKED`），不猜（convention §1 fail-closed）。

**守卫前置（全部在独占锁下重做）**
- 父/子无 recovery marker / journal（`MARKERS`，`reparent.py:56-57`；`_assert_no_child_recovery`）。
- 子任务**无活动进程**（`tmp/.task-framework-active-process.json` 存在即拒）、无在途 attempt（`execution_state == DISPATCHED` 或未终结 attempt）——否则 F20/F21 会让在途进程的迟到结果被隔离、重放变 `REPLAY_CONFLICT`。
- 新名目标不存在；新旧名不等；新名匹配 `^\d{8}-\d{6}\..+-[0-9a-f]{6}$`。
- 符号链接：`scan()`（`reparent.py:473-476`）——指向旧路径的绝对链接会变 → 拒绝（与 task-relocate 一致）；hardlink 审计同 `_hardlinks`。
- 锁：父 + 子 + 全部后代（`_descendants`）按 `_scope_root(p).parent` 排序加读锁（`reparent.py:368-372` 模式）。

**CAS**：子 epoch/revision（子事件 append）+ 父 epoch/revision（父侧 receipt 读回绑定）。

**事件（append-only）**
- 子流：`SUBTREE_RELOCATED`（F14 键集）——`operation: "child-rename"`，`moving_task_id == child_task_id`，`old_binding == new_binding`（**全部字段相等**，改名不改边），`old_root_relpath`/`new_root_relpath`。
- 直接子辈流：`SUBTREE_RELOCATED`——`moving_task_id = <被改名任务>`，`old_binding.parent_root_relpath = 旧`，`new_binding.parent_root_relpath = 新`，其余相等；合同 `parent_root_relpath` 改写（与 task-relocate 级联一致，`SUBTASKS.md:30-31`）。
- 更深后代：`SUBTREE_RELOCATED`，binding 不变，仅 `root_relpath` 变。
- **父流不新增事件**：边未变（F9 按身份折叠；F13 回读经子流覆盖）。审计由父侧 receipt 承担。**不新增 `RENAMED` 事件类型**（避免新 reducer/schema 面；若用户要求父流可见，可加 `CHILD_RENAMED`，见待确认 9）。

**schema 改动**（`core.py:426-454`）：`operation` 枚举加 `"child-rename"`；`top` 分支增加 `operation == "child-rename"` 时允许 `moving_task_id == task_id` 且 binding 为完整 `_BINDING_FIELDS`、`old_binding == new_binding`（全部字段）、`old/new_root_relpath` 的父前缀均等于 `parent_root_relpath` 且二者不等。新增 `child-rename-request` schema（`core.py:791-811` 同类）与 receipt 校验（`core.py:532-573` 同类）。

**receipt**：子侧 `kind: "child-rename"`（绑定子 `SUBTREE_RELOCATED` digest）；父侧 `kind: "child-rename"`（绑定子事件 digest + 父 CAS 读回）；后代 `kind: "subtree-relocate"`（`KINDS` 已有，`placement.py:17-18`）。

**日志**：复用 `.reparent-journal.json`（F25），`operation: "child-rename"`，阶段 `rename-prepared → child_committed → descendants_committed → committed`；失败 → `needs_recovery`，由 `reparent-resume`/`reparent-rollback` 识别。

**readback**：子树每棵树 `readback_runtime` 严格通过；父子边 `readback_child_binding(parent, new_child_root, CHILD_CREATED)` 通过（F13：`recorded` 取子流最新 `SUBTREE_RELOCATED.new_root_relpath` = 新 relpath）；`_verify_child_creation_facts` 走 relocated 分支（F18）；F16：合同 binding == `new_binding`（未变）。

**重放一致性（关键风险点，逐条）**
1. **`child-create` 重放**（`mutation.py:581-582`）按 `CHILD_CREATED.child.root_relpath` 定位**旧路径** → 改名后目录不存在 → `BLOCKED`。**必须改**：重放定位改为"先按记录 relpath；不存在则按 `child_task_id` 经 `_matching_tasks(authorized_root, {child_task_id})` 定位（`reparent.py:81-106`），再由 `readback_child_binding` 验证 `SUBTREE_RELOCATED` 链"。`child-create-resume` 读 journal 的绝对 `child_root`（`mutation.py:670`）——rename 前置守卫要求 journal 不存在，故无需处理。
2. **改名自身的重放**：同 `request_id` → 找子流 `SUBTREE_RELOCATED(operation=child-rename, request_id)` → 比对 actor（F21：`task_root` = 执行改名时的 root，重放时同 root ✓）、CAS 字段、派生新名 → 返回原 receipt，零写入。
3. **改名前从子任务内执行的其它命令的重放**（如 `dispatch`/`status` 同 `result_id`）：actor `task_root` 旧 ≠ 新 → `REPLAY_CONFLICT`（F21）；迟到结果被隔离（F20）。这是**预期行为**（出处不同即不是同一执行）。文档明示：改名后旧 `result_id` 不可重放，需新 `request_id`。

### 3.5 对现有操作的影响

- `_children()`：不变（枚举目录）。
- `child-move`/`child-promote`/`child-adopt`：`_old_edge`（`reparent.py:184-186`）用 `previous/subtasks/child.name` 推历史位置——改名后 `child.name` 即新名，仍在 `previous/subtasks/` 下 ✓；`destination` 保留 basename（F11）✓。
- `task-relocate`：顶层整树迁移，相对结构不变 ✓。
- `task_discovery.hash6()`：新名仍以 `-<6hex>` 结尾且 hash6 不变 ✓。
- `repair-check`/`describe`：按 contract 识别 ✓；INDEX 重建后无差异。

### 3.6 风险 vs 收益结论

| 维度 | 评估 |
|---|---|
| 绝对路径 | **可控且有限**：只出现在出处字段，从不重写。代价：(a) 改名必须在该任务无活动进程、无在途 attempt 时进行；(b) 历史事件中的旧绝对路径成为陈旧出处（文档说明） |
| 相对路径 | **已有机制覆盖**（`SUBTREE_RELOCATED` 级联 + 回读分支 F13/F18）。代价：schema 扩一个 operation、`child-create` 重放定位改一处 |
| 收益 | 新命名的任务生来带前缀，改名需求趋近于零；实际价值 = 处理存量 `child-*` 目录（目前 1 个，且用户已裁定现在不改） |
| 结论 | **风险不大于收益，但收益也很小**。推荐：先实现 (A)；(B) 仅当用户仍要改名存量目录时实现。若要改，(B) 是唯一不破坏规范事实的路径（out-of-band `mv` 被 F17 视为无效边）。本设计可随时实现 |

---

## 4. 影响面清单

### 4.1 代码 — (A)

| 文件 | 改动 |
|---|---|
| `skills/task-framework/phase2/runtime.py` | 新增 `task_directory_name(task_id, hash6, moment=None)` |
| `skills/task-framework/phase2/mutation.py:651` | `child_name = task_directory_name(child_contract["task_id"], link_id[-6:])`（删 F5 的手拼） |
| `skills/task-framework/scripts/manage_task.py:773` | `directory = task_directory_name(f"{slug}-{h}", h)`（字节不变） |
| `schema/core.py` | 无需改（目录名不进 schema） |

### 4.1 代码 — (B，若实现)

| 文件 | 改动 |
|---|---|
| `schema/core.py:426-454, 532-573, 791-811` | `_placement_event` 加 `child-rename` 分支；`child-rename-request` schema；receipt 校验 |
| `phase2/reparent.py` | `_inspect` 增 rename 预检（新名派生、目标不存在、活动进程/在途 attempt 守卫） |
| `phase2/placement.py` | `place()` 增 `child-rename` 事务（同父 rename + 级联）；`KINDS` 加 `"SUBTREE_RELOCATED"` 已有、receipt kind `child-rename` |
| `phase2/mutation.py:581-582` | `child-create` 重放定位改为身份查找 + `SUBTREE_RELOCATED` 链验证 |
| `phase3/registry.py` | `"child-rename"` spec（W；event `SUBTREE_RELOCATED`；receipt `child-rename`） |
| `phase3/service.py` | `child_rename()` 转发 `place()` |
| `phase3/cli.py:162-171, 221, 260` | 子命令注册、actor 命令集、dispatch |

### 4.2 测试

| 文件 | 现状 | 改动 |
|---|---|---|
| `tests/test_symlink_scope_by_operation.py:95, 102-103` | 断言 `child-<task_id>-<hash6>` | 改为按 `result["event"]["payload"]["child"]["root_relpath"]` 定位目录，断言名匹配新正则 |
| `tests/test_child_create_integration.py:203-211` | 预置符号链接到**可预测**的 `child-child-<hash6>` 目标 | 名含墙钟不可预测 → monkeypatch `task_directory_name` 的 `moment`，或在 `subtasks/` 下预置任意名符号链接并断言拒绝 |
| `tests/test_nested_subtasks.py:62-63, 86, 90, 94, 111` | legacy `create --parent`：`*.child-*` / `^\d{8}-\d{6}\.child-[a-z0-9]{6}$` | legacy 行为不变（slug="child"）→ 无需改；`cmd_create` 切到统一函数后此测试即回归守卫 |
| `tests/test_todo_lifecycle.py:47` | 仅作被拒字符串 `"subtasks/child-123456"` | 无需改 |
| `tests/test_scan_scope_and_source_rebaseline.py:160` | fixture 名 `child-{index}` | 无需改（识别靠 contract） |
| **新增** `tests/test_child_create_naming.py` | — | 新命名正则；固定 `moment` 注入精确断言；hash6 == `link_id[-6:]`；`task_id` 含 `/` 的替换；bootstrap 与 child-create 骨架一致（文件集合差集仅绑定字段/aux）；旧 `child-*` fixture 目录 `describe`/`repair-check` OK；同 `request_id` 重放同名零写入；孙辈命名；`cmd_create --parent` 与 `task_directory_name` 字节一致 |
| **新增** `tests/test_child_rename.py`（B） | — | 见 §5 B-1…B-8 |

### 4.3 文档与版本

| 文件 | 改动 |
|---|---|
| `skills/task-framework/CHANGELOG.md` | 新条目（v1.6.16 含 A；若含 B 则 v1.7.0） |
| `skills/task-framework/SKILL.md:48` | `version: 1.6.15 → 1.6.16`；child-create 段（line 103 附近）补一句目录命名规则 |
| `skills/task-framework/docs/SUBTASKS.md:5-7` | `<parent>/subtasks/<child>/` → `<parent>/subtasks/YYYYmmdd-HHMMSS.<task_id>-<hash6>/`；补"目录名是投影，识别靠 contract" |
| `skills/task-framework/references/task-directory-layout.md` | 补子任务目录命名示例（当前无命名示例） |
| `skills/task-framework/docs/COMMAND-MATRIX.md`、`references/migration-and-archive.md`、`references/command-and-legacy-reference.md` | (B) 加 `child-rename` 行 / request 文件 |

---

## 5. 验收用例（可独立判定）

**(A)**
- A-1 `child-create` 后目录名匹配 `^\d{8}-\d{6}\..+-[0-9a-f]{6}$`；尾 6 位 == `parent_link_id[-6:]`；中间段 == `task_id`（`/`、`\` 已替换）。
- A-2 时间戳：注入固定 `moment` 时目录名精确等于该 moment 的本地 `%Y%m%d-%H%M%S`；生产路径与子 `CREATED.occurred_at` 本地渲染**秒级一致**（F22：`_event` 的 `_now()` 不可注入，二者在同一 `child_create` 调用内取样，允许跨秒边界）。
- A-3 骨架一致：对 `bootstrap` 产物与 `child-create` 产物分别列文件集合，差集仅允许：父子绑定字段（contract `parent_*`/`depth`、CREATED payload 绑定键）、顶层 aux 文件（`README.md`/`MEMORY.md`/`CHANGELOG.md`，若顶层传入）、`.gitignore`。
- A-4 既有 `child-*` 目录（fixture：手工建 `subtasks/child-x-abc123/` + 合法 contract）→ `describe`、`repair-check` 两树 OK。
- A-5 同 `request_id` 重放 `child-create` → `replay: True`，目录不变，零写入。
- A-6 孙辈：在子任务内 `child-create`（带 `depth_confirmation`）→ `<child>/subtasks/{ts}.{id}-{hash6}/`，`readback_child_binding` 通过。
- A-7 `manage_task.py create X --parent <hash>` 产物名与 `task_directory_name(f"{slug}-{h}", h)` 字节一致（回归 `test_nested_subtasks.py:63`）。
- A-8 全量 pytest 通过（基线 v1.6.15：1364 passed + 7 subtests）。

**(B)**
- B-1 改名后：目录为新名；子流新增一条 `SUBTREE_RELOCATED`（`operation=child-rename`，`old_binding == new_binding`）；父流无新事件；两树 `describe`/`repair-check` OK。
- B-2 `readback_child_binding(parent, new_root, CHILD_CREATED)` 通过；对旧路径调用失败。
- B-3 改名后重放原 `child-create` 请求 → `replay: True`，零写入。
- B-4 有后代：直接子辈合同 `parent_root_relpath` 更新、各后代各一条 `SUBTREE_RELOCATED`、所有树 INDEX 重建、`repair-check` 全 OK。
- B-5 拒绝：活动进程标记存在；在途 `DISPATCHED`；目标名已存在；`subtasks/` 内绝对符号链接指向旧路径；父/子 CAS 过期；有 recovery marker。
- B-6 同 `request_id` 重放 `child-rename` → 原 receipt，零写入。
- B-7 新名时间戳 == `CREATED.occurred_at` 本地渲染（不是改名时刻）。
- B-8 out-of-band `mv` 后 `child-move` preflight 仍拒绝（`_old_edge`，回归）。

---

## 6. 待确认项（只列实现默认值）

| # | 事项 | 默认 |
|---|---|---|
| 1 | 去不去 `child-` 前缀 | **去掉** |
| 2 | hash6 来源 | `link_id[-6:]`（不变） |
| 3 | 时间戳来源 | 创建时 `datetime.now()` 本地；与 `CREATED.occurred_at` 秒级一致。(B) 改名用 `CREATED.occurred_at` 本地渲染 |
| 4 | `cmd_create` 是否也切到统一函数 | **是**（输出字节不变） |
| 5 | 子任务是否也写 `README.md`/`MEMORY.md`/`CHANGELOG.md`（与顶层完全一致） | **否**（保持现状，避免无谓文件） |
| 6 | 是否补 `CHANGELOG` | **是**，v1.6.16 |
| 7 | (B) 操作命名 | `child-rename`（新操作，不扩展 `child-move`） |
| 8 | (B) 是否实现 | **仅当用户仍要改名存量目录**；否则 (A) 单独发布 |
| 9 | (B) 父流是否加 `CHILD_RENAMED` 事件 | **否**（receipt 审计足够） |
| 10 | 版本号 | A：1.6.16；含 B：1.7.0 |

---

## 7. 建议（范围外，**不实现**，仅记录）

- `_suggest_dir_name`（`manage_task.py:309-347`）与 `cmd_create` 各有一套 slug/ts 逻辑，后续可收敛到 `task_directory_name`（本方案只统一 `cmd_create` 与 `child-create`）。
- `tests/test_symlink_scope_by_operation.py:97, 113` 硬编码 `subtasks/existing-child/` 与实际目录名不一致（靠 `link()` 的 mkdir 行为通过），顺手可修。
- `task_discovery.discover` 的 `"child-"` 特例在所有存量 child 目录消失后可删除。
- 目录名 hash6（digest 派生）与 legacy 随机 hash6 共存，`lookup()` 歧义概率约 6e-8/对；现状是歧义即报错，可接受。

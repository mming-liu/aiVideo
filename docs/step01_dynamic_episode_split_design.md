# Step01 大纲按内容自动预估时长与动态分集（轻量设计）

> 状态：阶段 2 实施中（2026-12-08：§2 已由「规划前纯正则硬切」修订为「事件边界确定性装箱」）。
> 范围：`step01_script_gen` 规划/分集/交接与 `tools/episode_run.py`；Step02a/02b/03/04 **源码零改动**。
> 默认关闭：`EPISODE_SPLIT_ENABLED=0` 时行为与现状逐字节一致。

## 1. 目标与判据

- 输入仍是「一章小说原文」；输出按内容自动决定拍 **1..N 集**，每集是一条完整的 Step01→Step04 流水线。
- 时长带（每集，生效值可由配置覆盖）：舒适区 **90–150s**，合法区 **60s – 硬上限 180s**；默认单集时沿用现有 `DURATION_TARGET_MIN=85 / MAX=110 / DURATION_MAX_SEC=170`。
- 判定在**生成规划之前**完成，只读原文与既有配置；5 条规划硬门、声音合同、`chapter_handoff_state.json` 接力语义都不变。
- 判据：短章 N=1 与现状产物等价；长章 N≥2 且每集估时/实测时长落在合法区；下游四阶段用现有命令即可跑通（通过兼容视图根，见 §3.2）。

## 2. 事件边界确定性装箱（新增 `step01_script_gen/episode_split.py`，纯函数，无额外 LLM）

输入：`lightweight_plan` 产出的全章有序 `events`（含每事件下的 `beats`、`voice_units`、对应 `facts` 与 `characters`），复用 `timecode._estimate_duration` 与 `plan_feasibility.find_legal_split`。

1. **逐事件估时**（纯代码计算，不再额外调模型）：
   - 对每个事件内带对白/旁白的 `beat` 复用 `timecode._estimate_duration(voice_text)` 计算发声秒数，并叠加静默画面节拍基础时长与场景边界衔接余量，得到单个完整事件的预估时长 `event_est_sec`。
2. **总时长与分集判定**：
   - 整章估时 `<= EPISODE_TARGET_COMFORT_SEC`（默认 `150s`）→ `N=1`（完全走现状单集原路径，零额外分支）；
   - 超出 `150s` → **按完整 `events` 边界**顺序贪心装箱成 `2..N` 集：每集目标 **90–150s**、硬上限 `EPISODE_HARD_MAX_SEC`（默认 `180s`）、总集数受 `EPISODE_MAX_COUNT`（默认 `4`）约束；
   - 过短尾段（`< EPISODE_MIN_SEC`，默认 `60s`）优先并回前一集（或在不超 `180s` 硬上限前提下前借边界事件平衡），确保切点永远落在完整事件边界上、**不腰斩单场戏**；
   - 仅当**单个事件自身**预估超过 `180s` 时，才在该事件内部先按节拍边界、再必要时按 `plan_feasibility.find_legal_split` 合法句末边界切分为 `<= 180s` 的子单元再装箱。
3. **同源子计划投影**：通过 `shared.presentation_contract.plan_from_view` 将每集事件切片重新投影为完整合法的 `sub_plan`（自动重排 `B/D/N/F` 编号、`voice_units` 与 `causal_chain`），并通过 `plan_acceptance_problems` 验收，避免后续每集重复调用规划模型。
4. **产物**：`chapter_NNN/episode_plan.json`（含 `schema`、原文 sha256、`episode_count`、`total_est_sec` 与每集事件切片/边界/估时），只读事实源；同输入同输出（确定性、可回放）。预估只决定分集与每集目标带，不参与创作质量裁决。

## 3. 产物目录与流水线

### 3.1 权威目录（同一小说同一章）

```text
output/<小说>/part_01_<部名>/chapter_002/
  episode_plan.json
  ep_01/  script_result.json  step01_commit.json  chapter_handoff_state.json
          images/ clips/ audio/ final.mp4 …     # 下游全部产物落在这里
  ep_02/  …
```

- 每集一条完整 Step01 运行：新增 `step01_script_gen.main --episode k`（仅 Step01 内参数），以 `chapter_002/ep_0k` 为章目录写产物；每条运行内部仍是一章的正常流程（规划→生成→审计→修复→提交）。
- 每集配置由外层启动器以环境变量注入：`DURATION_TARGET_MIN=90`、`DURATION_TARGET_MAX=150`、`DURATION_MAX_SEC=180`（沿用既有配置名，不新增语义）；规划 5 条硬门不变。

### 3.2 分集接力（`chapter_handoff_state.json`）

- `ep_01` 正常写出交接；`ep_02` 起新增**显式前集目录**（启动器注入 `STEP01_PRIOR_EPISODE_DIR=…/ep_01`），`load_prior_handoff` 优先读它，身份校验用「同源章节 + 前集序号」而不是"章号-1"；无显式目录时行为完全不变。
- 交接内容（在世/已故、持有/失落道具、章末场景）与现有 `handoff_prompt_block`、`handoff_gate_problems` 完全复用：每集都有"上一集已确立事实"，跨集不得矛盾；第 1 集读上一**章**交接（若存在）。
- 每个 ep 目录天然独立，重复跑某集只影响该集，不影响其它集（幂等/可回滚边界更小）。

### 3.3 下游 Step02a/02b/03/04 零改动

四阶段只用 `shared.paths.chapter_dir()`（由 `OUTPUT_BASE` + `--chapter/--book/--book-name` 解析），因此**不改它们一行代码**：

```text
output/_work/episodes/<小说>/part_01_<部名>/chapter_002  ← 指向 chapter_002/ep_0k 的 junction（Linux 用 symlink）
```

- 每个 ep 一个**兼容视图根**（启动器 `tools/episode_run.py` 生成/刷新），命令形如：
  `OUTPUT_BASE=<compat_ep_root> python -m step02a_frame_gen.main --chapter 2 --book 1 --book-name <部名>`，随后 02b→03→04 同理。
- `chapter_dir()` 解析到 junction 目标（ep 目录），产物写回权威目录；`_work/runtime`、日志、快照按 compat 根隔离，各集互不覆盖。
- 稿件身份字段（`book_name`/`chapter_index`）仍写源书/源章，`ensure_script_identity` 不冲突；质量门/提交/审计按现有路径读取，不新增分支。
- 被否决的替代方案：把集重编号为虚拟章/虚拟部——会与身份校验、输出布局治理和人工操作惯例冲突，成本高于 junction 投影。

## 4. 最小实施清单（按依赖排序）

1. `shared/config.py`：新增 `EPISODE_SPLIT_ENABLED`（默认 `0`）、`EPISODE_TARGET_COMFORT_SEC=150`、`EPISODE_HARD_MAX_SEC=180`、`EPISODE_MIN_SEC=60`、`EPISODE_MAX_COUNT=4`。
2. 新增 `step01_script_gen/episode_split.py` + 单测：短章→1 集（与现状等价）、长章→按完整 `events` 边界顺序装箱 `2..N` 集（90–150s / ≤180s）、单事件超 180s 时按 `find_legal_split` 合法句末切分、短尾并回前集、确定性幂等与子计划同源投影。
3. `step01_script_gen/main.py`：规划阶段产出全章 `lightweight_plan` 后由 `episode_split` 生成 `episode_plan.json`；`N>1` 时逐集注入 `--episode k`、`EPISODE_DIR` 与 `STEP01_PRIOR_EPISODE_DIR` 顺序运行，落盘 `chapter_NNN/ep_0k/`；`N=1` 走原路径。
4. Step01 内路径/交接：`shared/paths.py` 支持 `EPISODE_DIR`，`step01_script_gen/chapter_handoff.py` 支持 `STEP01_PRIOR_EPISODE_DIR` 与 `ep_01` 读上章 / `ep_02+` 读 `ep_01/chapter_handoff_state.json`（沿用 0 秒 fail-fast）。不改动 `validation_parts/`、`audit.py`、`shared/speech_execution.py`。
5. `tools/episode_run.py`（薄启动器，Step02a–04 源码零改动）：按 §3.3 建 junction compat 根（含 `global/` 映射）并驱动 `step02a → step04`；支持 `--episodes 1,2` 与 `--plan-only`。
6. 治理配套：`docs/repo-hygiene/output-layout.md`、`shared/test_scratch.py`、`tools/workspace_size_audit.py` 白名单放行 `chapter_NNN/ep_0k/`、`episode_plan.json` 与 `_work/episodes/` 目录结构，确保卫生门禁全绿。
7. 验证：`tests/step01_script_gen` 全量 + 新增单测；离线用短/长两章样本跑 N=1 与 N≥2 的 Step01（可桩）；下游四阶段用同一样本在 compat 根各跑一次 `--plan-only`/dry-run 证明零改动可达；全流程一次真实运行按费用规则单独授权。

## 5. 风险与未决

- **身份/缓存**：若某阶段缓存键含输出根相对路径，junction 根变化可能造成一次 cache miss（需核实 `_work/runtime` 与候选缓存键实现，必要时在 compat 根保持同一相对层级）。
- **跨集叙事质量**：拆分点只看场景/合法句末，可能把强冲突切在集间；需在预估报告里输出"边界置信度"，低置信时优先向前合并（宁少分一集）。
- **声音与时长**：对白跨集拆分需复用 `find_legal_split`（单句 ≤15s、声音窗口合同不变）；每集 90s 下限靠动作/环境镜头补足而不是截断对白。
- **治理与工具**：output 布局审计、章发现、备份/快照、人工按章操作的脚本都要认识 ep 层级；未登记前默认关闭，避免旧工具误扫。
- **费用**：N 集≈N 条 Step01 主链调用；必须先离线估价、按章试跑并记录 token/时长台账，再决定是否全量启用。
- 未决：集数上限（建议 `N≤4`，超出走人工）；是否允许跨集共享角色/场景资产（建议先各自生成、后续再做资产复用优化）。

## 6. 验收（评审通过后按此执行）

1. 关闭开关：既有 `tests/step01_script_gen` 全绿，任一短章 N=1 产物与现状一致（diff 空）。
2. 打开开关：长章产出 `episode_plan.json` + `ep_01..ep_N`；每集 `est_sec`/实测总时长在 90–150（硬上限 180）；5 条硬门与声音合同全过。
3. 至少一章用兼容视图根跑通 Step02a→Step04 的 `--plan-only`/dry-run（零源码改动证据）；真实全链各集按费用规则单独授权后验证。
4. 台账：每集调用数、input/output/reasoning tokens、8 项阶段耗时；预估 `est_sec` 与实测时长误差 <15%（不达标先调算法，不先加模型）。

# Step01 大纲按内容自动预估时长与动态分集（轻量设计）

> 状态：设计稿（Phase 4-2 交付，只写方案不改代码；供后续评审拍板）。
> 范围：`step01_script_gen` 规划/生成入口；Step02a/02b/03/04 **源码零改动**。
> 默认关闭：`EPISODE_SPLIT_ENABLED=0` 时行为与现状逐字节一致。

## 1. 目标与判据

- 输入仍是「一章小说原文」；输出按内容自动决定拍 **1..N 集**，每集是一条完整的 Step01→Step04 流水线。
- 时长带（每集，生效值可由配置覆盖）：舒适区 **90–150s**，合法区 **60s – 硬上限 180s**；默认单集时沿用现有 `DURATION_TARGET_MIN=85 / MAX=110 / DURATION_MAX_SEC=170`。
- 判定在**生成规划之前**完成，只读原文与既有配置；5 条规划硬门、声音合同、`chapter_handoff_state.json` 接力语义都不变。
- 判据：短章 N=1 与现状产物等价；长章 N≥2 且每集估时/实测时长落在合法区；下游四阶段用现有命令即可跑通（通过兼容视图根，见 §3.2）。

## 2. 时长预估与分集算法（新增 `step01_script_gen/episode_estimate.py`，纯函数，无 LLM）

输入：本章原文（复用 `shared/chapter_reader` 已读正文）、现有配置读数（`shared/config.voice_allocation_limits()`、`timecode._estimate_duration`、`plan_feasibility.find_legal_split`）。

1. **抽取三类量**（正则/结构解析，不调模型）：
   - `dialogue_chars`：引号内对白字符数（`「…」`/`“…”` 与「说话人道：」行）；
   - `narration_chars`：其余正文有效字符数；
   - `scene_count` / `action_paras`：段落切场景数（换段 + 地点/时间词变化启发式）与非对白动作段数。
2. **语音秒数**：`speech_sec = timecode._estimate_duration(逐条对白文本)` 求和 —— 语速/停顿口径只认既有权威实现，不写第二套语速。
3. **镜头数估计**：`shots_est = clamp(ceil(speech_sec / 4.5) + ceil(narration_chars / 80) + 2×scene_count, 8, 30)`（只作估时中间量，不约束生成）。
4. **总时长估计**：`est_sec = max(60, speech_sec + 1.2×shots_est + 2.0×scene_count)`。
5. **裁决**：
   - `est_sec ≤ 150` → `N=1`（现状路径，零额外分支）；
   - 否则 `N = ceil(est_sec / 135)`，按场景边界切分为 N 段；逐段重算 `est_i`，若某段 > 150 则在 `find_legal_split` 允许的句末继续切，直到 ≤150；
   - 任何一段 `>180` 必须先合法切分再产出（硬上限，不允许靠"生成时再说"）；
   - 每段 `est_i < 60` 时并向相邻段（尾段允许 60–90，宁可少分一集）。
6. **产物**：`chapter_002/episode_plan.json`（schema/version、原文摘要 sha256、N、每段 `{index, char_range, est_sec, boundaries}`），只读事实源；同输入同输出（确定性、可回放）。预估只决定分集与每集目标带，不参与创作质量裁决。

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

1. `shared/config.py`：新增 `EPISODE_SPLIT_ENABLED`、`EPISODE_TARGET_COMFORT_SEC=150`、`EPISODE_HARD_MAX_SEC=180`、`EPISODE_TARGET_SPLIT_REF=135`（默认关）。
2. 新增 `step01_script_gen/episode_estimate.py` + 单测：短章→1 集（与现状等价）、长对白章→N 集且每段 ≤150、单场超长→`find_legal_split` 合法切分且每段 ≤180、确定性/幂等。
3. `step01_script_gen/main.py`：进入 `lightweight_plan` 之前先算 `episode_plan.json`；N>1 时按 ep 子进程自调用（`--episode k`），汇总退出码；N=1 走原路径。
4. Step01 内路径/参数：`--episode`、`EPISODE_DIR` 注入、`STEP01_PRIOR_EPISODE_DIR`（只影响 `load_prior_handoff` 的读取目录，身份校验同源章+集序号）。只动 Step01，不动 `validation_parts/`、`audit.py`、`shared/speech_execution.py` 等并行负责区。
5. `tools/episode_run.py`（薄封装、非 Step02a–04 改动）：按 §3.3 建 junction compat 根并依次调 02a→04；支持 `--episodes 1,2` 单集重跑。
6. 治理配套：`docs/repo-hygiene/output-layout.md` 补 `chapter_NNN/ep_0k/` 与 `_work/episodes/` 白名单；`tools/workspace_size_audit.py discover` 分类加 episode 规则（避免误判散落文件）；文档索引登记。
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

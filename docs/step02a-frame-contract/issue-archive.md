# Step02a 问题档案

记录 Step02a（帧图片生成）在本次画风切换与第 6 镜首帧小样过程中遇到的问题。每条注明现象、证据位置、当前状态。状态只分三类：**已解决**（有复核证据）、**未解决**（待决策或待修）、**待核实**（有现象但根因未查清）。

记录起始：2026-11-29。后续新问题追加到末尾，不改写已有条目的事实，状态变化另起一行注明日期。

---

## A. 运行与工具

### A1. 控制台编码导致报告打印失败（已解决，规避方式已确定）
- 现象：`python -m step02a_frame_gen.main --plan-only` 在 Windows GBK 控制台打印 JSON 时抛 `UnicodeEncodeError: 'gbk' codec can't encode character '\u26a0'`，退出码 1。
- 规避：统一使用 `python -X utf8 -m ...`。
- 证据：本次会话 plan-only 第一次运行。

### A2. 日志与报告的中文乱码（已解决，规避方式已确定）
- 现象：PowerShell 把输出重定向为 UTF-16；直接 `Get-Content` 中文显示为乱码；JSON 解析因此失败。
- 规避：用 `Out-File -Encoding utf8`，或让 Python 自己写文件并指定 utf-8；读取时用字节判断 BOM。
- 证据：`.tmp/s05_plan_ff6.txt`（UTF-16）。

### A3. 前台长任务返回退出码 -1，日志为空（已解决，规避方式已确定）
- 现象：`--frames ff` 的真实运行在前台执行时，工具返回 `Exit Code: -1`，日志 0 字节，且没有生成进程残留。
- 规避：真实生成一律用后台启动（`control_pwsh_process`），输出写入日志文件后轮询。
- 证据：`.tmp/s05_gen2.log`（空）。

### A4. 占用 `step02.log` 的 Python 进程（未解决，已查明来源）
- 现象：`output/.../chapter_001/step02.log` 无法读取，报“正由另一进程使用”。
- 来源：PID 1864，命令行 `tools\studio_server.py --receipt ... --port 8765`，即审片服务。
- 状态：服务仍在运行，且带写入端点。本次未向它发请求。是否停止由你决定。

---

## B. 资产与门禁

### B1. 旧 anime 杨旭肖像被门禁拒收，运行在 ASSET-GATE 停止（已解决）
- 现象：切到 `VIDEO_STYLE=gufeng` 后，第 6 镜首帧运行退出码 2，报 `出镜命名角色尚缺肖像建库，禁止继续抽分镜帧`，明细为 `legacy_unstamped`。
- 原因：全局 `characters_bank` 里杨旭条目是旧流程生成的，没有画风标记。`shared/vimax_bridge_parts/paths_and_cache.py` 明确拒绝复用这类旧肖像，也不允许把它补盖成当前画风。
- 处理：经你批准，将旧条目及图片完整备份到 `.tmp/s05_backup/characters_bank_20261129_224325/`，再重建。重建后 `video_style` 与 5 个视图标记均为 `gufeng`。
- 遗留：备份仍在 `.tmp/`，属于临时目录，按治理规范需迁入受控位置。

### B2. 预检张数表述有误（已解决）
- 现象：先前把预检中的 `portraits: 4` 说成“4 个角色”。
- 更正：这 4 张是杨旭一个角色的 4 个视图（base/side/back/face）。
- 证据：`.tmp/s05_plan_ff6.txt` 中 `portraits` 列表。

### B3. `--verify-only` 报“首帧未锁定”（已确认，非缺陷）
- 现象：`verify_failed: shot 6 first_frame not locked`。
- 原因：验收要求锁保帧，本次未锁。锁保帧是人工动作，未经授权不执行。
- 状态：正常门禁行为，等待你决定是否锁定。

---

## C. 生成与产物一致性

### C1. 同一次运行中门禁与文件状态矛盾（待核实）
- 现象：日志末尾输出 `[IMAGE-PRODUCT] BLOCK：缺帧或不可解码`，但 `first_frame.png` 已写入且可正常解码（2.6 MB）。随后 `first_frame_qc_log.json` 记录 `qc_passed`，仅有 1 条 warning。
- 初步判断：产品检查与文件写入的先后顺序可能不一致。未查明具体代码路径。
- 证据：`.tmp/s05_gen3.log`；`shots/6/first_frame_hallucination.json`。

### C2. 旧首帧被直接覆盖，仅余哈希历史（已确认，需改进）
- 现象：第 6 镜 `first_frame.png` 在重建时被覆盖；旧文件无副本，只剩 `first_frame_hallucination.json` 里的历史 sha256 记录。
- 影响：无法直接做新旧对比。本次为预览另建了隔离副本，但正式目录的旧首帧仍不可恢复。
- 建议：覆盖前把旧帧移入带时间戳的备份目录。

### C3. `visual_plan.json` 每次运行都会从脚本重建（已确认）
- 现象：直接编辑 `vimax_working/visual_plan.json` 的改动，会在下一次运行中被覆盖。
- 证据：`verify_acceptance.py` 与 `main.py` 第 857 行调用 `write_visual_plan`。
- 结论：要改构图，只能改脚本副本，或改上游的画面规格。

### C4. 船小人大：构图被“特写”文本触发（已确认现象，根因部分查明）
- 现象：第 6 镜首帧中杨旭占画面大部分，小舟被挤满。
- 已查明：`shot_description.json` 的 `visual_desc` 以 `[特写]` 开头，而脚本中该字段为 null，说明标签由运行时派生。`shared/vimax_bridge.py` 中 `_closeup_directive` 会在文本含“特写”时注入特写构图指令。
- 未查明：`[特写]` 的具体派生位置。
- 处理：仅在隔离副本里改写构图字段（景别、`frame_layouts` 的 position/pose/gaze），并避免“特写”“面部”等触发词。

### C5. 隔离副本改脚本后质量门失效（未解决，当前阻塞预览）
- 现象：隔离预览运行在 `require_semantic_gate` 处失败：`step01 quality gate is stale: report=e916207d…, current=a4425a5e…`。
- 原因：脚本内容改变后，修订号变化，但质量门报告仍指向旧修订号。
- 含义：Step02a 启动时会校验质量门与脚本一致。隔离副本中的改动要生效，必须重签质量门，或另走正式的采纳流程。
- 状态：待你决定。在正式采纳前，不应直接绕过该校验。
- 证据：`.tmp/s05_preview/run.log`。

---

## D. 流程与纪律

### D1. 门禁未通过不得采纳（纪律，持续有效）
- 第 1 章候选稿已通过计划内容核验，但脚本替换需要完整的采纳流程与门禁重签。
- `--refresh-gate` 要求采纳凭据的修订号已与新稿一致，因此不能直接用于改动旁白的新稿。
- 当前正式脚本未改动。

### D2. 小样生图的预算与张数需事先确认（纪律，持续有效）
- 本次每次付费调用前，均已列明张数与模型，并取得确认。

---

## 状态汇总

| 编号 | 状态 | 一句话 |
|---|---|---|
| A1 | 已解决 | GBK 控制台导致报告打印失败，用 `-X utf8` 规避 |
| A2 | 已解决 | UTF-16 重定向与乱码，改用 utf8 写盘 |
| A3 | 已解决 | 前台长任务返回 -1，改后台运行 |
| A4 | 未解决 | PID 1864 占用 `step02.log`，待你决定是否停止审片服务 |
| B1 | 已解决 | 旧杨旭肖像拒收，已备份并重建为 gufeng |
| B2 | 已解决 | 预检“4 张”口径更正为杨旭 4 个视图 |
| B3 | 已确认 | 首帧未锁定属正常门禁，待人工决定 |
| C1 | 待核实 | 日志 BLOCK 与文件状态矛盾，根因未查 |
| C2 | 已确认 | 旧首帧被覆盖，建议覆盖前备份 |
| C3 | 已确认 | `visual_plan.json` 每次重建，不能直接改 |
| C4 | 部分查明 | 船小人大由 `[特写]` 派生触发，派生位置待查 |
| C5 | 未解决 | 隔离副本改脚本后质量门过期，阻塞预览 |
| D1 | 纪律 | 门禁未通过不采纳 |
| D2 | 纪律 | 付费调用前列明张数与模型并确认 |

---

## E. 状态更新（2026-11-29，SC1–SC4 落地）

本节只追加变化，历史条目保持不变。

### 更正
- **C4 的根因更正**：`[特写]` 不是 Step02a 运行时派生的。它直接写在 Step01 生成的分镜 `prompt` 开头（正式脚本第 6 镜 `prompt` 以 `[特写]` 开头，`visual_desc` 为 null）。C4 原文“派生位置待查”作废。

### 状态变化

| 编号 | 原状态 | 新状态 | 说明 |
|---|---|---|---|
| A4 | 未解决 | **已解决** | 停止 PID 1864（审片服务）前核实：服务启动（20:50）后，正式章的 `script_result.json`、`chapter_outline.cache.json`、`step01_adoption.json`、`step01_commit.json`、`step01_quality.json`、`step01_audit.json` 均未变化，仅日志与账本有写入。停止后 `step02.log` 锁已释放。 |
| C4 | 部分查明 | **代码已修复，待预览验证** | SC1 解析 + SC2 冲突拦截 + SC3 模板与视线豁免已实现；预览待 B4 解决后再出图。 |
| C5 | 未解决 | **部分解决** | SC4 隔离刷新已实现并实测：副本的质量门 PASS，新修订号 `483a7895…`。语义审计仍过期，见 B4。 |

### 新增问题

#### A5. 隔离运行的日志仍写入正式章（未解决）
- 现象：`OUTPUT_BASE` 指向 `.tmp/s05_preview/output` 时，`step02.log` 仍在正式章目录更新（最后写入 23:06:44）。
- 影响：隔离预览会污染正式日志目录，违反“正式 output/ 零写入”的预览约束。
- 待办：日志路径需跟随 `OUTPUT_BASE` 或由隔离运行显式指定。

#### B4. 语义审计过期阻断隔离预检（待你决定）
- 现象：隔离副本的质量门已 PASS，但 `require_semantic_gate` 报 `step01 semantic audit is stale: audit=e916207d…, current=483a7895…`。
- 原因：审计结论绑定旧修订号。现有离线重签（`build_refreshed_gate`）也要求审计修订号已与新稿一致，因此不能仅靠重签通过。
- 可选做法：
  - **(a)** 对隔离副本的新稿做一次真实语义审计（文本模型调用，需授权与费用确认）；
  - **(b)** 在副本内直接改写审计的修订号。此做法不做真实审计，属于掩盖，不建议。

#### E1. 景别冲突会阻断整章运行（需知晓影响）
- 正式脚本经 `scale_plan_issues` 校验，共 3 个 `SCALE_ENTITY_CONFLICT` 错误：第 6、7、10 镜。
- 按 SC2 设计，Step02a 预检会阻断这些镜头的出图，因此整章运行会在出图前被拦下，直到这些镜头补上 `shot_scale` 或改写描述。
- 这是预期行为，但会改变整章运行的结果，需要你确认是否接受。

### SC1–SC4 实施范围与待办

| 模块 | 已完成 | 未完成 |
|---|---|---|
| SC1 | `shared/frame_spec.py`：`SHOT_SCALES`、`resolve_shot_scale`（显式字段 → prompt 头 → visual_desc 头 → medium）、非法值检测 | **Step01 分镜生成提示词与输出 schema 尚未加入 `shot_scale`**；新生成的脚本仍不会输出该字段。实体相容规则也未写入 Step01 提示词。 |
| SC2 | `scale_entity_issues`：`SCALE_ENTITY_CONFLICT`（error）、`SCALE_MICRO_WIDE`（warning）；已接入 Step02a 出图前预检 | **未接入 Step01 本地校验与 `--verify-only`**，只在 Step02a 预检生效。 |
| SC3 | `SHOT_SCALE_9x16_TEMPLATES`；模板只注入显式 `shot_scale` 镜头（历史镜头不变，帧哈希不失效）；QC 对 wide / medium_long 豁免视线问句（历史镜头默认 medium，行为不变） | 无 |
| SC4 | `tools/production_context.py::refresh_isolated_quality`：只允许 `.tmp/` 下章节，改写副本凭据到隔离路径后真实重算质量门，PASS 才写回副本 | 无 CLI 入口（仅函数）；语义审计过期仍需 B4 决策。 |

### 测试与验收（离线，零模型调用）
- `tests/shared/test_shot_scale.py`：29 项通过。覆盖解析优先级、枚举与非法值、第 6 镜旧版字面量必报 `SCALE_ENTITY_CONFLICT`、远景微表情 warning、向后兼容（历史镜头无模板、无景别问题）、9:16 模板、QC 视线豁免（显式远景豁免、历史镜头保留）、隔离刷新路径守卫（拒绝 `.tmp/` 外与正式 output）。
- 回归：`tests/step02a_frame_gen`、`tests/integration/test_s05_content_chain.py` 共 249 项通过，4 项因外部数据集缺失跳过（既有跳过，非本次引起）。
- 正式章 `script_result.json`、`chapter_outline.cache.json`、`step01_adoption.json`、`step01_commit.json`、`step01_quality.json`、`step01_audit.json` 哈希与基线一致。
- 隔离预览副本：第 6 镜设为显式 `medium_long`，`ff_desc` 压到 74 字（预算 120 字）；质量门重算 PASS。预检因 B4 尚未通过，**未出图**。

### 当前停止点
按要求停在这里。出第 6 镜新首帧预览需要先决定 B4（语义审计）。A5 应在出图前修复，否则隔离运行仍会写正式日志。

---

## F. 复核后修正（2026-11-29）

按复核意见修正 SC 包的误拦截，未完成的部分如下。

### 已修正
- **词表硬阻断撤回**：`SCALE_ENTITY_CONFLICT` 改为 `review`，不再阻断出图。只有非法 `shot_scale` 枚举（`SHOT_SCALE_INVALID`）为阻断级。误中示例：「握住船舷的手部特写」「背景不出现街道」「他马上抬眼」。
- **QC 视线豁免撤回**：`shared/image_qc.py` 恢复为 HEAD 行为。景别不改变 QC 问句，直到 QC 身份与校准一并绑定。
- **模板去掉硬性要求**：不再写 `9:16`，载具入画改为「若输入含全身或载具」。
- **预演包含景别校验**：`_plan_only_report` 输出 `scale_issues`，与实跑使用同一判据。

### 未完成（本轮不做）
- **S05 说话人归属误判**（`lightweight_voice_repair._resolve_speaker`）：未修改。
- **S04 旁白候选编译**（`compile_reallocated_plan`、候选编辑扩展、回放与 `build_speech_units` 验证）：未执行。
- **A5 日志隔离**：未复现。复核指出 `resolve_log_file()` 与 `isolated_log_context()` 已存在，需先冻结写入的具体命令与进程，再判断根因。
- **B4 真实语义审计**：未执行。按计划，审计只在候选稳定后、并由获授权的执行端通道执行。
- **SC1 Step01 提示与 schema 接线**：未做。
- **SC4 隔离刷新入口**（`tools/production_context.py::refresh_isolated_quality`）：函数保留在工作树，但该文件的头部 docstring 含他人未提交改动，本次不提交。

### 提交说明
- 本次提交只包含本包改动的文件。工作树中他人暂存的改动（如 `shared/paths.py`、`tools/output_index/`、`docs/repo-hygiene/`）未纳入。
- `master` 本地比远端多一个他人提交 `fb45624`（资产页）。推送 `master` 时会一并推送该提交。

---

## G. 修复记录（2026-11-30）

### A5 隔离日志写入（已修复代码路径，复现结论需更正）
- **更正**：此前认为隔离预检会写正式 `step02.log`。本次复现（隔离 `OUTPUT_BASE` 下 `--plan-only`，前后比对正式日志大小与修改时间）未观察到写入，`chapter_dir()` 与 `resolve_log_file()` 在隔离环境下都指向副本。
- **已确认的根因**：7 处直接写 `chapter_dir()/stepXX.log` 的调用绕过了 `resolve_log_file()`，因此不受 `isolated_log_context()` 约束（`style_prefix.py`、`_image_gen/agnes_provider.py`、`step02a_frame_gen/asset_gen.py`（5 处）、`step02a_frame_gen/main.py`、`step02b_video_gen/main.py`）。已统一改走 `resolve_log_file`，生产行为不变（无上下文时仍落章目录）。
- **未解释的写入**：正式 `step02.log` 在 `2026-11-30 00:04–00:07` 有 `[bridge]` 记录（镜头 2/6/7 的参考图选择）。这些消息经 `resolve_log_file` 写入，说明当时是**未隔离**的真实运行，发起方未知。需由执行者确认该时段的运行记录；本次不能归因于隔离预检。
- **验证**：`tests/shared/test_log_routing.py`（静态扫描无残留直接写入 + 隔离上下文重定向）。

### S05 说话人归属误判（已修复）
- **根因**：`_resolve_speaker` 在唯一出现一个已知姓名时直接判为说话人，即使该姓名只是背景、原因或前一动作中的人物。
- **实测案例**：d02 的归属片段为「随着听香的惊叫……有人……扬声问道：」，`听香的惊叫` 中的「叫」被误当成言语动词，把背景人物判为说话人，与计划声明的说话人冲突。
- **修复**：唯一姓名必须紧接言语动词（至多 4 个非标点、非助词字符），否则返回 `unresolved`，交独立内容核验。助词（的、得、地、了、着、过）与标点阻断匹配。
- **验证**：`tests/step01_script_gen/test_lightweight_speaker_binding.py`（6 项，匿名角色）。只读复跑未修改的正式计划视图经 `compile_reallocated_plan` 编译，结果 `compiled=True`、无问题（需提供 `voice_speakers`，且仅限视图中存在的台词 uid）。N1/N2 候选视图同样编译通过。

### S04 候选（部分完成）
- 已完成：候选视图（N1/N2 文本与来源）经 `compile_reallocated_plan` 编译通过（只读，未写文件）。
- 未完成：`candidate_edit` 的受验证计划身份迁移、`verify_candidate_delivery` 回放、`build_speech_units` 对 N1/N2 的单元验证、以及隔离候选文件产出。此前候选脚本是手工清空 `plan_id` 后重绑，不符合计划要求，**不应作为交付物**。

### 未完成
- **SC1 Step01 提示与 schema 接线**：未做。
- **B4 真实语义审计**：未执行，需获授权的执行端通道。
- **SC4 刷新入口**：函数仍在工作树中，未提交（`tools/production_context.py` 含他人未提交改动）。

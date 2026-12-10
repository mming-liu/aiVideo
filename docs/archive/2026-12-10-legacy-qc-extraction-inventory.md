# legacy QC 抽离清单（只读盘点）：`build_repair_plan` 与 23 个测试迁移

- 基线：`master @ 61ab865`（含 WP2b/WP3/WP5 与 QC 默认切 compare_v2）
- 性质：**只读盘点，本轮不改代码、不删 `shared/image_qc_parts/legacy_rules.py`**
- 用途：为 WS4 Batch 4 清退 legacy 规则层提供可执行的剥离/迁移清单
- 结论速览：
  - `build_repair_plan` 有**生产调用**（`_try_qc_repair`，ff/lf/kf 主流程都会走到），不能随 legacy QC 路径一起删；
  - 直接或间接依赖 legacy 符号的测试 **23 个**（早期统计 22，本轮新增 `test_wp2b_qc_vehicle_props.py` 后为 23）；
  - 建议先把 `build_repair_plan`（+ `_LOCALIZED_FIX_PATTERNS`）原样迁出到独立模块，再分批迁移测试，最后再评估删除 `legacy_rules.py` 其余部分。

## 1. `build_repair_plan` 剥离清单

### 1.1 定义与依赖

| 项 | 位置 | 说明 |
|---|---|---|
| `build_repair_plan(shot, frame_kind, result)` | `shared/image_qc_parts/legacy_rules.py:205-301`（约 97 行） | QC critical → `edit`（bbox+红框指令）或 `regenerate` |
| `_LOCALIZED_FIX_PATTERNS` | `legacy_rules.py:159-202` | 10 个模式（pattern/instruction/selector）；修复计划唯一数据源 |
| `_select_bboxes_for_pattern` / `_union_bboxes` / `_bbox_area_pct` / `_bbox_valid` | `shared/image_qc_parts/deterministic_probes.py` | 纯 bbox 几何，可被新模块复用 |
| `shared.image_edit.snap_bbox_to_borders` | 运行时 import（函数体内） | 贴边吸附 |
| `re` | 标准库 | 模式匹配 |

### 1.2 生产调用链（**删除阻断点**）

| 位置 | 角色 |
|---|---|
| `shared/image_qc.py:117` | facade 从 `legacy_rules` 重导出 `build_repair_plan`（`# noqa: F401`） |
| `shared/vimax_bridge_parts/paths_and_cache.py:535-560` | `_try_qc_repair`：`from shared.image_qc import build_repair_plan` → 取 bbox → doodle 红框局部修复 → 复检 |
| `shared/vimax_bridge_parts/paths_and_cache.py:106` / `shared/vimax_bridge.py:134` | `_try_qc_repair` 导出与重导出 |
| `shared/vimax_bridge.py:3432 / 3762 / 4322` | ff / lf / kf 生成流程在 QC critical 后调用 `_try_qc_repair`（与 QC 模式无关，compare_v2 也走） |
| `shared/image_qc_parts/contract_and_sidecar.py:43-48`、`deterministic_probes.py:206` | 注释级引用（bbox 决策/主体识别） |

### 1.3 直接引用 `build_repair_plan` 的测试（剥离时必须同步改 import）

`tests/shared/test_image_edit_universal.py`、`tests/shared/test_image_qc_v6541.py`、`tests/shared/test_vimax_bridge_v6321.py`、`tests/step02a_frame_gen/test_step02a_offline_fixups.py`（monkeypatch）、`tests/step02a_frame_gen/test_wp3_58c1b6bd_doodle_and_qc.py`（文档链）、`tests/step02a_frame_gen/test_image_retry_cap.py`（经 `_try_qc_repair`）。

### 1.4 建议剥离步骤（Batch 4 施工顺序）

1. 新建 `shared/image_qc_parts/repair_plan.py`：原样迁入 `build_repair_plan` + `_LOCALIZED_FIX_PATTERNS`，仅作为**代码移动**（逐字节行为等价；`deterministic_probes`/`image_edit` 依赖不变）。
2. `shared/image_qc.py` facade 改为从新模块重导出；`paths_and_cache.py::_try_qc_repair` 直接 import 新模块（保留旧路径一层 re-export 兼容期）。
3. 迁移 §1.3 测试 import；跑 `tests/shared/test_image_edit_universal.py test_image_qc_v6541.py test_vimax_bridge_v6321.py tests/step02a_frame_gen` 全绿。
4. **再**评估 `legacy_rules.py` 剩余符号（人数/复制/动作对账、claim 检查、targeted questions）：
   - `_expected_persons` / `_adjust_expected_for_shadow` / `_threat_shadow_not_counted` 仍被 `image_qc.py` 的 compare_v2 期望人数链使用（WP1-2 修正），不能直接删；
   - `build_targeted_questions` / `build_claim_checks*` 仅 legacy 三层路径使用，可随 legacy 路径一起退役，但需先解决 §2 测试迁移；
   - `prompting.py`（612 行）中的 `build_qc_prompt`/`parse_verdict`/`_semantic_qc`/`apply_issue_policy` 与 `frame_narrative_desc` 被 legacy_rules 依赖，需符号级拆分（`frame_narrative_desc`、`_shot_characters` 仍被非 legacy 消费方使用）。
5. 删除前须确认：`video_qc.py`（VIDEO_QC_MODE 抽帧 QC）、`asset_gen.py` 资产 QC、`tools/*` 是否仍走 legacy 分支；compare_v2 issues 是否足以驱动 `build_repair_plan` 的模式匹配（当前 compare_v2 描述文案与 legacy 正则不完全对齐，迁移后需实图校准，否则会退化为全 `regenerate`）。

## 2. legacy QC 符号依赖的测试迁移清单（23 个）

口径：`git grep` 全仓 `tests/**/*.py`，命中 `legacy_rules.py` 定义/重导出符号，或 legacy 三层路径符号（`build_qc_prompt`/`parse_verdict`/`_semantic_qc`/`apply_issue_policy`/`_detect_entities`/`_ask_yes_no`/`_shot_characters`/`_map_category`/`_severity_of`）。

### 2.1 修复计划 / 局部修复（3 个，随 §1 一起迁移）

| 测试文件 | 依赖 | 迁移动作 |
|---|---|---|
| `tests/shared/test_image_edit_universal.py` | `build_repair_plan` | import 改新模块；断言不动 |
| `tests/shared/test_image_qc_v6541.py` | `build_repair_plan` | 同上 |
| `tests/shared/test_vimax_bridge_v6321.py` | `build_repair_plan` + `_LOCALIZED_FIX_PATTERNS` | import 改新模块；`_try_qc_repair` 相关断言保留 |

### 2.2 legacy 三层 QC 行为/解析（10 个，退役 legacy 时迁移或改为显式 legacy 标记专测）

| 测试文件 | 依赖 | 迁移动作 |
|---|---|---|
| `tests/shared/test_image_qc_compare_v2.py` | `_semantic_qc`/`apply_issue_policy`/`_detect_entities`/`_ask_yes_no` | 默认已 compare_v2；legacy 对照用例显式 `QC_IMAGE_MODE=legacy` 或改用 compare_v2 等价断言 |
| `tests/shared/test_image_qc_kf_prompt.py` | `build_qc_prompt`/`_detect_entities`/`_shot_characters`/`build_targeted_questions` | 显式 legacy 夹具或迁 compare_v2 提示词断言 |
| `tests/shared/test_image_qc_style_drift_gate.py` | `build_qc_prompt`/`parse_verdict`/`apply_issue_policy`/`_map_category`/`_severity_of` | 同上 |
| `tests/shared/test_image_qc_v653.py` | `_semantic_qc`/`_detect_entities`/`_ask_yes_no`/`_expected_persons`/`_CLAIM_KEY_WORDS`/`_assert_duplicate_chars` | 显式 legacy；人数类断言可迁 `_expected_persons`（仍保留） |
| `tests/shared/test_image_qc_v655.py` | `build_claim_checks`/`_claim_*`/`_LOW_TRIGGERS`/`_CLAIM_KEY_WORDS`/`_expected_persons`/`_semantic_qc` | claim 机制随 legacy 退役；人数断言保留 |
| `tests/shared/test_qc_policy_and_gates.py` | `build_targeted_questions`/`_semantic_qc`/`apply_issue_policy`/`_detect_entities` | 显式 legacy 或迁 compare_v2 gate 断言 |
| `tests/shared/test_image_qc_false_positives.py` | `build_qc_prompt`/`_assert_action_consistency`/`_assert_duplicate_chars`/`_build_text_watermark_question`/`build_claim_checks_spec` | 冻结响应夹具迁 compare_v2 或显式 legacy |
| `tests/shared/test_prompt_facts_g01.py` | `build_qc_prompt`/`build_claim_checks_spec` | 显式 legacy |
| `tests/shared/test_style_follows_video_style.py` | `build_qc_prompt` | 显式 legacy |
| `tests/shared/test_frame_prompt_v652.py` | `build_qc_prompt`/`_map_category` | 显式 legacy |

### 2.3 人数/威胁源/claim 纯函数（4 个，函数保留则测试迁移 import 即可）

| 测试文件 | 依赖 | 迁移动作 |
|---|---|---|
| `tests/shared/test_hook_shot0_v661.py` | `_expected_persons`/`_adjust_expected_for_shadow`/`_threat_shadow_not_counted` | 这些函数被 compare_v2 期望人数链使用，**不应删**；import 位置可保留/后续随函数迁模块 |
| `tests/shared/test_shot_scale.py` | `build_claim_checks_spec` | claim 退役时迁/删 |
| `tests/step02a_frame_gen/test_stage1_closure.py` | `_expected_persons` | 保留函数即可 |
| `tests/shared/test_wp2b_qc_vehicle_props.py` | `apply_issue_policy`（仅 needs_review 投影断言） | 改断 `qc_policy` 新 API 或显式 legacy |

### 2.4 step02a / step02b 运行链（6 个）

| 测试文件 | 依赖 | 迁移动作 |
|---|---|---|
| `tests/step02a_frame_gen/test_phase2a_fix_f1_f7.py` | `build_qc_prompt`/`parse_verdict`/`_semantic_qc`/`_detect_entities`/`_ask_yes_no`/`build_targeted_questions` | 显式 legacy 夹具（该文件测 legacy 路径修复） |
| `tests/step02a_frame_gen/test_phase2a_governance.py` | `parse_verdict`/`_detect_entities`/`_ask_yes_no` | 同上 |
| `tests/step02a_frame_gen/test_phase2b_qc_budget_and_refs.py` | `parse_verdict`/`_detect_entities`/`build_targeted_questions` | 同上 |
| `tests/step02a_frame_gen/test_step02a_offline_fixups.py` | `build_repair_plan`（monkeypatch）/`build_targeted_questions`/`_detect_entities` | `build_repair_plan` 随新模块；legacy 部分显式标记 |
| `tests/step02a_frame_gen/test_wp3_58c1b6bd_doodle_and_qc.py` | `build_repair_plan`（文档链） | 随新模块更新引用 |
| `tests/step02b_video_gen/test_prompt_contract_wp4.py` | `build_qc_prompt` | 显式 legacy |

## 3. 不可删/暂缓项（本轮明确未动）

- `shared/image_qc_parts/legacy_rules.py`：**本轮禁止删除**（生产 `build_repair_plan` + 上述测试）。
- `steps` 之外的 `scoring.py`/`regen.py`/`prompting.py`/video QC/`chapter_001` 脚本与 handoff：属执行者 A 本轮范围，本清单只读引用，未改。
- 删除 `legacy_rules.py` 前置条件（按依赖顺序）：① repair plan 迁出且生产切换；② legacy 三层路径下线（默认 compare_v2 已切）；③ `prompting.py` 符号拆分；④ 23 个测试迁移完成；⑤ 全仓 `git grep legacy_rules` 归零；⑥ 跑通 `tests/shared`、`tests/step02a_frame_gen`、`tests/step02_video_gen` 与卫生门禁。

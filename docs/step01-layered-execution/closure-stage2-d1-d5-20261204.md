# 阶段二（Commit 4 / D1–D5）交付记录

分支 `fix/closure-step01`（工作树 `C:/myFloders/git/aiVideo-closure`），基线 `master@9d264f7`。
本文件只记录**已落地**部分；E1–E4（Commit 5）尚未开始。

## 1. 逐项落地

| 项 | 修法核心 | 责任位置 | 用例 |
|---|---|---|---|
| D1 | 死亡证据从「只扫 `frame_layouts.pose/states`」扩到 `prompt`/`ff_desc`/`lf_desc`/`motion_desc`/`subtitle`/`keyframes[*].desc`；字面标记补 8 词 + 4 条模式（覆盖「刺入角色甲心口」这类名字夹在中间的真实句式）；归因三段优先（区间内 → 区间前最近 → 区间后唯一）；否定窗口补「险些/差点/几乎/假装」；后续复活撤销；支持 `fatal_victims`/`fatal_victim` | `chapter_handoff.py` | `test_d1_cross_chapter_death.py`（8） |
| D2 | `context_bridge`/`clip_transition` 已含跨场动词时不追加「空间关系不变」；新增 `scene_location_mismatch`（场所族互斥，同族/未收录场所不判） | `constraints/bridge_words.py`、`cross_field_checks.py` | `test_d2_d5_consistency_fixes.py`（4） |
| D3 | Layer 1 新增 `_normalize_lf_exit_removal`（已离场者从 `lf` 剔除，仅一人时改 `on_screen=false`）与 `_normalize_static_subject_frames`（静止主体在 `ff/lf` 蒸发时按最近 kfs 补回，姿态有变化则不猜）+ 新码 `static_subject_frame_gap` | `orchestrator/finalize.py`、`cross_field_checks.py` | 同上（3） |
| D4 | 新码 `unique_prop_dual_owner`：同帧两名角色持同一单件道具；酒盏/灯笼/长剑/弓箭等白名单豁免 | `cross_field_checks.py` | 同上（2） |
| D5 | 新增单源清洗 `transient_states.py`（按分句剥离赤足/衣襟敞开/血污/湿身，顿号并列常服不拆散）；落库前 + 拼前缀时各洗一次（后者覆盖历史角色卡） | `transient_states.py`、`character_extractor.py`、`prompts.py` | 同上（2） |

三条新码在 `repair_fields._REPAIR_CODE_FIELDS` 登记为**空授权**：检测器自带精确成对
`repair_targets`，留空可防结构码放宽授权面（与 `weapon_hand_conflict` / `support_pose_conflict` 同口径）。

## 2. 验证读数（离线；零真实模型调用）

| 范围 | 读数 |
|---|---|
| `pytest tests/step01_script_gen` | 全量进度条**无 `F`/`E`**（仅 1 个 `s`）；命令 rc=1 与末尾 `[safe-delete]` 均为宿主删除门拦住 teardown 清理，非断言失败 |
| `pytest tests/step01_script_gen/test_cross_field_checks.py test_m22_cross_field_continuity.py test_kf_frame_identity.py tests/step01_script_gen/constraints` | 316 passed, 1 xfailed |
| `pytest tests/step01_script_gen/test_d1_cross_chapter_death.py test_d2_d5_consistency_fixes.py` | 19 passed |
| `python tools/workspace_size_audit.py gates` | `ok / hygiene / thresholds / ruff_gate` 全 True（F401 188、F811 12，与改动前一致） |
| `git diff --check` | 零输出 |

实现期踩到并修掉的一个真问题：`frame_entries()` 返回的是**过滤后的新列表**，
在它上面 `remove` 不会改动布局——首版 D3 统计报「改了 1 处」而 `frame_layouts.lf`
原封不动。已改为操作真实桶，并在用例里断言布局内容而不只看统计值。

## 3. 指纹漂移（阶段二一次性升级，Commit 5 后刷新金值）

| 节点 | `RULE_SOURCE_FINGERPRINT` | `PROMPT_SOURCE_FINGERPRINT` |
|---|---|---|
| `master@9d264f7` | `f223eb0c4aff9c5c` | — |
| 阶段一（A1/A3） | `91e1d098c8c14c45` | `54d6a6224a38cbb6` |
| 阶段一 + C2 空白清理 | `28bc675a6daa576d` | 同上 |
| 阶段二 D1（`chapter_handoff.py`） | `e8a9936bf0788992` | `986481eddf8754a3` |
| 阶段二 D1–D5（原分支 HEAD） | `bf99f9d88af1a857` | `d4425eb7186c9da3` |

> **本表是历史链条，不是现行口径。** 上表全部实测于**原分支**（基线 `9d264f7`，A/B/C 由本分支
> 自行实现）。D1–D5 与 E1–E4 随后被 rebase 到新 master `261822a`——它用并行会话的另一份
> A/B/C 实现，`quality_gate.py` / `chapter_handoff.py` 的 AST 摘要不同，整链取值随之改变，
> 且 `63cfd33..c812e7e` 这批与本轮重复的 A/B/C 提交已全部丢弃。
> **现行口径以 `closure-stage2-e1-e4-20261205.md` §3.1 的 rebase 后表格为准。**

影响面：已采纳章的旧审计记录在重跑/重签时会被判「规则源变更」需重审一次，历史产物
不被改写。`PROMPT_SOURCE_FINGERPRINT` 只作诊断，不参与门禁。

## 4. 后续（均已在 Commit 5 关闭）

- **E1–E4** 已随 Commit 5 落地，见 `closure-stage2-e1-e4-20261205.md`。
- 指纹已在同一处定版（rebase 后重新实测，见该书 §3.1），两个指纹单测是重算比对，无金值可刷。
- `tests/enhancements` 已按文件逐一复验全绿，读数写回 `closure-stage2-e1-e4-20261205.md` §4。

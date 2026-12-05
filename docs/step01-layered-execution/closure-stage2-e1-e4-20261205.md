# 阶段二（Commit 5 / E1–E4）交付记录

分支 `fix/closure-step01`（工作树 `C:/myFloders/git/aiVideo-closure`），基线 `master@9d264f7`。
本文件覆盖 Commit 5 的 E1–E4 与**指纹定版**；D1–D5 见 `closure-stage2-d1-d5-20261204.md`，
Commit 1–3 见 `closure-stage1-20261204.md`。

## 0. 一句话结论

E1–E4 全部落地，**没有改任何判定语义**（只补生成面文本与报错口径），因此
`RULE_SOURCE_FINGERPRINT` 的漂移只来自 `audit.py` 的规则模板文本与一处未用导入清理；
两个指纹按用户裁决**在此一次性定版**（§3）。

## 1. 逐项落地

| 项 | 修法核心 | 责任位置 | 守卫用例 |
|---|---|---|---|
| E1 | `dynamic_features` 三处定义统一为「本章常服基线与常规发饰，严禁写入单镜瞬态、伤口、手持道具或动作」；`doubao_system.md` 四个示例值原先写的是单镜动作（质问群臣/怒喝回击/自暗处暴起一击/仰卧被刺），模型会直接照抄，已全改为常服/发饰 | `character_extractor.py`、`prompts/main.md`、`prompts/doubao_system.md` | `test_e1_e4_prompt_and_voice_contract.py::TestDynamicFeaturesDefinitionIsUnified`（4） |
| E2 | `main.md` 补齐四条反面铁律：①离场必删（`lf_desc` 明确离场者必须从 `frame_layouts.lf` 移除或 `on_screen=false`）②在画必留（静止主体/尸体在 `ff`/`lf` 必须全程有条目）③跨场所禁合并（判据：是否需要走/骑马/乘车才能到达；超 3 个场所时精简剧情而非改名合并）④动静分级运镜（静景可固定机位，动作戏必须推/拉/跟/环绕择一）；并消除「`scene == location` 视同未填」的误导 | `prompts/main.md` | 同上 `TestMainTemplateCarriesTheFourHardRules`（5） |
| E3 | `_AUDIT_RULES_TEMPLATE` 严重度段新增「必须判 `blocking` 的四类硬穿帮」：强地标与 `location` 互斥 / 主体·尸体在首尾帧消失或已离场仍留 `lf` / 同帧单件唯一道具双人持有 / 明确致死角色后续按存活处理；并写明「不许降级成 warning」与 warning 的正确边界 | `audit.py` | 同上 `TestAuditSeverityScaleIsTightened`（3） |
| E4 | 声音清单对 `deletable=false` 输出显式 `policy`（禁删项：只能从本条 `replacements` 逐字复制一条替换，禁止空串）；`apply()` 把笼统的「不允许此替换或删除」拆成两类精确报错（不可删除 / 替换文本不在候选列表内），精准回喂重试轮 | `lightweight_voice_repair.py` | 同上 `TestVoiceSlimmingFeedbackIsPrecise`（5） |

**顺带修掉的一处测试基建缺口**：`conftest.py` 的 `_getbasetemp` 对 `--basetemp=.tmp/scratch/run`
这类多层路径直接 `mkdir`，父目录被清理后会把**所有**用 `tmp_path` 的用例打成 setup ERROR
（本次实测 42 条）。已补 `basetemp.parent.mkdir(parents=True, exist_ok=True)`。
另：pytest basetemp 落在 `.tmp/scratch/` 下会触发 `scratch_leftover` 卫生门（判据扫脚本扩展名，
不分来源），本轮改用 `.tmp/pytemp/run`，避免与「回合末调试脚本残留」门禁互相误伤。

## 2. 验证读数（离线；零真实模型调用）

| 范围 | 读数 |
|---|---|
| `pytest tests/step01_script_gen/test_e1_e4_prompt_and_voice_contract.py` | 17 passed |
| `pytest test_lightweight_plan / retry_routing / wiring / audit_rules_duration_and_frames` | 70 passed |
| `pytest test_rule_fingerprint_canonical / hygiene / fingerprint_split / rule_source_compat / generation_kf_contract / model_prompt_profile / prompt_provider_selection` | 55 passed |
| `pytest test_audit_adjudication / content_identity / literal_evidence / authorization_guard / compliance_and_target_cap / narrative_context` | 51 passed, 14 skipped（外部冻结数据集缺失，既有） |
| `pytest test_d1_cross_chapter_death / d2_d5_consistency_fixes / e1_e4_* / content_agnostic_guard` | 57 passed |
| `pytest tests/tools/test_workspace_hygiene.py` | 16 passed |
| **`pytest tests/step01_script_gen`（全量）** | **3194 passed, 73 skipped, 1 xfailed**；另有 2 failed + 555 errors，**全部为宿主删除门噪声**（见 §2.2 逐条归因，单跑复验 5 passed） |
| `python -m tools.workspace_size_audit --gates` | `hygiene / thresholds / ruff_gate` 全 True（ruff added=0） |
| `git diff --check` | 零输出 |

改了两条**既有**用例的断言口径（不是放宽，是跟随契约变更）：

- `test_trim_refuses_deleting_must_keep_voice`：`match="不允许"` → `match="不可删除"`；
- `test_cross_speaker_evidence_is_not_a_replacement_source`：`match="不允许"` → `match="不在 replacements"`。

两条原本都匹配那句笼统报错，现在分别精确命中 E4 拆出来的两条新文案——**测试的判别力变强了**。

## 2.1 全量跑抓到的两处 Commit 4 遗留欠账（已修）

分组跑（上一轮「逐目录实测」）漏掉的两条**真实**失败，只有跑 `tests/step01_script_gen` 全量才暴露：

| 欠账 | 症状 | 根因 | 修法 |
|---|---|---|---|
| D2/D3/D4 三条新码未登记 | `test_no_orphan_blocking_rules_across_step01`：`Orphan rule codes: {'unique_prop_dual_owner','scene_location_mismatch','static_subject_frame_gap'}` | Commit 4 只往 `cross_field_checks.CROSS_FIELD_CODES` 里加了码，**忘了同步 `rule_registry.py`**；孤儿检测扫全部 `Issue(...)` 构造与 `CROSS_FIELD_CODES`，逐目录跑不到这个用例 | 三条按 `visual_risk` + `llm_repair` + **空 `default_repair_targets`** 登记（检测器自带精确成对 targets，留空授权面更安全，与 `weapon_state_prop_gap` 同口径） |
| D3 用了非法的导入形式 | `test_orchestrator_modules_only_import_earlier_modules_by_alias`：`repair_round: from-import 迁出符号 step01_script_gen.orchestrator.finalize` | `repair_round.py` 函数内写了 `from ...orchestrator.finalize import apply_layer1_deterministic_sync`；编排层守卫要求一律 `from ...orchestrator import finalize as _mfz`（绑定名字会让 `main.X` 打桩失效） | 顶部补 `from ... import finalize as _mfz`（`finalize` 在 `MODULE_ORDER` 中排 6 < `repair_round` 8，依赖方向合法），函数内改调 `_mfz.apply_layer1_deterministic_sync` |

**教训**：这两条都是「新增检测码/新增跨模块调用」的标准配套动作没做全，而分组跑恰好绕开了守卫用例。
Commit 5 因此把「全量 `tests/step01_script_gen`」作为收口必跑项，不再只跑分组。

## 2.2 全量跑里的「假失败」归因（避免把噪声当回归）

第一次全量跑出 `771 errors`，第二次 `554 errors` + `42 failed`，**两类不同性质**，必须分开看：

- **`errors`（假失败）**：`conftest.py:45 _getbasetemp` 里 `_pytest_pathlib.rm_rf(basetemp)` 撞上宿主
  安全删除门（`[safe-delete] threshold=50, scope=turn`，本次实测待删 106 个文件）。第一条抛
  `SystemExit(1)` 后 `self._basetemp` 没被设置，**后续每个用 `tmp_path` 的用例都会重试同一次删除**，
  于是整轮连锁成 setup ERROR。根因是**复用了同一个 `--basetemp` 路径**（上一轮遗留 100+ 文件）。
  → 处置：每轮用**全新目录名**（`run` / `run2` / `run3`），不清理旧目录即不触发删除门。
  已在 `conftest.py` 补 `basetemp.parent.mkdir(parents=True, exist_ok=True)`（多层路径不再 setup 崩），
  但**没有**绕过删除门——那是宿主策略，不该由测试改。
- **`failed`（真失败）**：全部收敛到 5 个审计入口测试、共 42 例，同一根因 `audit_prompt_version`
  不符（见 §3 末条）。改夹具后逐个复跑：`27 passed` + `52 passed`，全绿。

## 3. 指纹定版（用户裁决：接受新值，Commit 5 后一次性锁定）

| 节点 | `RULE_SOURCE_FINGERPRINT` | `PROMPT_SOURCE_FINGERPRINT` |
|---|---|---|
| `master@9d264f7` | `f223eb0c4aff9c5c` | `da46b106a2339626` |
| 阶段一（A1–A4） | `91e1d098c8c14c45` | `54d6a6224a38cbb6` |
| 阶段一 + C2 空白清理 | `28bc675a6daa576d` | 同上 |
| 阶段二 D1–D5 | `bf99f9d88af1a857` | `d4425eb7186c9da3` |
| **阶段二 E1–E4（定版）** | **`0a86b1be67747dd4`** | **`5a0f0df60b2ee4ab`** |

口径说明（供后续维护者判断「这算不算又漂了」）：

- `RULE` 本次漂移来自三处**文本/登记**改动：`audit.py` 的 `_AUDIT_RULES_TEMPLATE`
  字符串常量（docstring 之外的字符串字面量也进 AST 摘要）、`rule_registry.py` 补登
  D2/D3/D4 三条新码（见 §2.1）、以及 `prompt_semantic/entities.py` 清理未使用的
  `dataclasses.replace`（该目录按整体纳入指纹）。**没有任何门禁条件、阈值、正则或词表
  发生变化**——旧报告失效的答案是「审计提示词与规则登记表变了」，不是「判定口径变了」。
- `PROMPT` 每次改 `prompts/` 或 `orchestrator/*.py` 都会变（后者含修复提示与接受判据），
  属预期；它只进诊断元数据（`step01_audit.json` / `step01_commit.json` / 每轮审计台账），
  不参与门禁与复用判定。
- 两个指纹单测都是**重算比对**（`assert RULE_SOURCE_FINGERPRINT == _compute_...()`），
  没有硬编码金值，因此无需改测试；上一版文档里「刷新指纹单测金值」的说法据此更正为
  「记录新值 + 单测本就自校验」。
- **另有一个独立的 `audit_prompt_version`**（`sha1(system + schema + rules + 送审字段 +
  时长带)[:12]`），本次由 `e8f4a8d95d50` → **`16cb4cd828f9`**。它比 `RULE_SOURCE_FINGERPRINT`
  更严格：一经变化，**旧审计包直接拒绝运行**（不是「需重审」而是「不得复用」）。
  夹具 `tests/step01_script_gen/fixtures/step01_audit_min/audit_package.json` 已同步为
  新值，否则 5 个审计入口测试（42 例）全部红——这是改审计提示词的**必做动作**，不是可选清理。

影响面：已采纳章的旧审计记录在重跑/重签时会被判「规则源变更」需重审一次；历史产物不被改写。
业务上这正好与「合入 master 后重跑第 1、2 章 Step01」的排期重合，不额外增加成本。

### 3.1 rebase 到新 master `261822a` 后的定版（以此表为准）

上表的中间链条实测于**原分支**（基线 `9d264f7`，A/B/C 由本分支自行实现）。合入时发现
master 已被并行会话推进到 `261822a`，且它自带另一份 A/B/C 实现；遂将 D1–D5 / E1–E4
**只挑这 7 个提交** rebase 到 `261822a`，丢弃与本轮重复的 `63cfd33..c812e7e` 共 13 个提交。
基线变了（`quality_gate.py` / `chapter_handoff.py` 的 AST 摘要不同），整链取值随之改变：

| 节点 | `RULE_SOURCE_FINGERPRINT` | `PROMPT_SOURCE_FINGERPRINT` | `audit_prompt_version` |
|---|---|---|---|
| `master@261822a`（rebase 基线） | `1091894a4e38ad17` | `a7333f68ad210f20` | `6a226317b35e` |
| **D1–D5 + E1–E4（rebase 后 HEAD）** | **`d5567ee63e569062`** | **`86837565b907e598`** | **`16cb4cd828f9`** |

三点口径不变：

1. `RULE` 的漂移仍只来自文本与登记表（`audit.py` 规则模板、`rule_registry.py` 补登三条码、
   `prompt_semantic/entities.py` 清未用导入），**门禁条件、阈值、正则、词表一处未动**。
2. 单测是重算比对，无金值可刷；这里记的是**取证值**，用于事后判断某份旧报告为何失效。
3. `audit_prompt_version` 变了就必须同步夹具 `fixtures/step01_audit_min/audit_package.json`
   （已同步为 `16cb4cd828f9`）；不同步则 5 个审计入口 42 例全红，这是改审计规则模板的必做动作。

## 4. 未完成 / 待办（合入 master 前）

1. ~~`tests/enhancements` 读数仍缺~~ —— **已补（本回合）**。整目录一次跑得
   `238 passed / 29 failed / 64 errors`，但失败与 error 全部落在宿主删除门的
   `count == threshold == 50` 边界上（`txn-video-*/attempts/*/.lock/owner.json`、
   basetemp 编号目录清理）。按文件 / 按用例缩小范围复验，**全部绿**：

   | 复跑范围 | 读数 |
   |---|---|
   | `test_video_reroll.py`（整文件） | 36 passed |
   | `test_motion_revise.py`（整文件） | 18 passed |
   | `test_subtitle_alignment.py` + `test_transaction_cli.py` | 41 passed / 6 failed（6 个均撞锁删除门） |
   | `test_transaction_cli.py` 上述 6 条分 4 批单跑 | 2 + 2 + 1 + 1 全 passed |

   结论：`enhancements` 无与本轮改动相关的回归；这个目录的整批读数在本机**不可得**，
   因为单文件内部的锁删除次数本身就够触发阈值。要拿到整批数字，只能在没有该删除门的机器上跑。

2. **落地方式已变更**：master 已由 `9d264f7` 快进到 `261822a`（轨道 A/B/C，来自并行会话），
   因此本分支不再是「整支合入」，而是把 **D1–D5 / E1–E4 这 7 个提交 rebase 到 `261822a`**，
   丢弃与本轮重复的 A/B/C 提交（`63cfd33..c812e7e`，共 13 个）。rebase 结果见 §5。
3. 合入后按计划顺序重跑**第 1 章 Step01**（验证杨旭 `alive: false`、多场景地点、
   首尾帧尸体、无赤脚穿帮）→ 紧接**第 2 章 Step01** 至 `COMMITTED`。
4. 第 1、2 章联合内容审稿通过后，才决定启动 Step02a / 02b / 03 / 04。
5. **内容无关性欠账（master 侧，非本分支引入）**：`261822a` 的
   `tests/step01_script_gen/test_k02_effective_kf_consumption.py` 仍含真实作品词
   （杨旭 / 照月湾），而 `tests/fixtures/content_binding_baseline.json` 未豁免该文件。
   rebase 时保留了 master 版本（不改他人已采纳实现），该棘轮在 master 树上预计为红，
   需要单独一次提交修掉——**登记在案，本分支未擅自动手**。

## 5. rebase 结果（`rebase/on-261822a`）

7 个提交 cherry-pick 到 `261822a`，**5 个零冲突**，仅 1 处冲突：

| 冲突文件 | 原因 | 处置 |
|---|---|---|
| `tests/step01_script_gen/test_g1_cross_round_tracking.py` | 该提交原本要删掉「本包新用例里的重复计时器重置」，而 master 版根本没有那 7 行 | 取 master 版（`--ours`），提交退化为只改 `test_step01_commit.py` |

真正需要小心的是 `step01_script_gen/chapter_handoff.py`——master 的 A2/G1 与我的 D1 改同一文件，
git 三方合并**自动成功**，因此必须靠全量测试证明两套逻辑共存而不是互相覆盖（见 §5 读数）。

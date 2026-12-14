# docs/archive

历史单次交付记录、阶段排查报告与过时专题方案归档目录。现役规范、入口索引及长期规则见 [AGENTS.md](../../AGENTS.md) 与 [文件治理专题规范](../repo-hygiene/README.md)。

## 1. 保留在 `docs/` 根目录的现役总规划（H4 最小保留方案：2 份）

- **Git 跟踪（1 份，受 `docs_root_md_ratchet = 1` 守卫）**：
  `aivideo_medium_long_term_plan.md`（无日期中长期架构总纲）。
- **本地忽略（1 份，`AGENTS.md` 长期增强入口）**：
  `aiVideo-enhancement-master-plan-2026-10-03.md`（内部相关专题链接已同步指向 `archive/...`）。

## 2. 源码/冻结证据中的历史原路径对照（保留原路径作为溯源标签）

统一保留历史原路径而不逐处改写：`RULE_SOURCE_FINGERPRINT` 的 AST 归一化只免疫 `#` 注释，docstring 与字符串字面量仍计入指纹，改写可能让已采纳章节的旧报告失效；冻结证据改写会破坏其自身完整性。本节承接这些原路径与归档位置的对照（同类历史引用不止下表，按同一口径处理）。

| 源码 / 记录中的历史原路径 | 当前归档位置 | 备注 |
|---|---|---|
| `docs/step01-ten-run-problem-report-2026-09-27.md` | `docs/archive/step01-ten-run-problem-report-2026-09-27.md` | `problems.md` 链接已更新；`final_audit.py` 注释保留原路径作为溯源标签 |
| `docs/step01-ten-run-report-2026-09-28-p1p6-retest.md` | `docs/archive/step01-ten-run-report-2026-09-28-p1p6-retest.md` | `problems.md` 链接已更新；目录内复测相互引用直接指向同级文件名 |
| `docs/step01-s06-contract-ab-2026-11-12.md` | `docs/archive/step01-s06-contract-ab-2026-11-12.md` | `tools/build_step01_call_index.py` / `artifacts/m01/call_index.json` 保留原溯源标签 |
| `docs/step01-plan-carrier-contract-2026-09-30.md` | `docs/archive/step01-plan-carrier-contract-2026-09-30.md` | `problems.md` 与 `todolist.md` 链接已更新 |
| `docs/aiVideo-screen-hybrid-plan-2026-10-04.md` | `docs/archive/aiVideo-screen-hybrid-plan-2026-10-04.md` | `aiVideo-enhancement-master-plan-2026-10-03.md` 链接已更新 |
| `docs/aiVideo-step01-planning-closure-2026-10-04.md` | `docs/archive/aiVideo-step01-planning-closure-2026-10-04.md` | `aiVideo-enhancement-master-plan-2026-10-03.md` 链接已更新 |
| `docs/aivideo_step01_outline-governance-v9-2026-10-24.md` | `docs/archive/aivideo_step01_outline-governance-v9-2026-10-24.md` | `shared/fact_split.py` 注释保留原路径作为溯源标签 |

## 3. 2026-11-29 H4 归档清单（36 份 Git 跟踪 + 29 份本地忽略 = 65 份）

### 3.1 Git 跟踪迁移（`git mv docs/<file> docs/archive/<file>`，36 份）

- **第一批（33 份，无引用历史单次文档）**：
  `downstream-safe-delivery-2026-11-27.md`、`pkg1-offline-hygiene-20261119.md`、`s14-b-fixes-20261123.md`、`s14-cmp-result-20261122.md`、`s14-exec-20261122.md`、`s14-longfix-20261124.md`、`s14-lw20-real-run-20261123.md`、`s14-lw20b-real-run-20261123.md`、`s14-mainline-continuation-20261123.md`、`s14-offline-acceptance-20261123.md`、`s14-run-order-2026-11-01.md`、`s14-s15-run-record-2026-11-01.md`、`s14-scope-fix-20261122.md`、`s14-slim-joint-20261122.md`、`s19-s25-ch2-completion-20261125.md`、`s26-s34-unified-production-20261125.md`、`s35-s42-delivery-20261126.md`、`s43-cleanup-inventory-20261126.md`、`s44-review-closeout-20261126.md`、`s45-s52-completion-20261126.md`、`shot01-motion-revision-candidate-2026-11-01.md`、`shot01-patch-application-2026-11-01.md`、`slim-20261121.md`、`step01-constraint-slim-candidates-20261121.md`、`step01-main-split-20261119.md`、`step01-motion-governance-plan-2026-11-01.md`、`step01-planning-failure-corpus-2026-11-21.md`、`step01-r06-r03-r05-r08-closeout-2026-10-30.md`、`step01-s01-audit-baseline-2026-11-11.md`、`step03-zero-call-check-2026-11-01.md`、`studio-ui-x5-20261117.md`、`tests-inventory-20261122.md`、`tools-inventory-20261121.md`
- **第二批（3 份，按最小保留方案归档）**：
  `step01-s06-contract-ab-2026-11-12.md`、`step01-ten-run-problem-report-2026-09-27.md`、`step01-ten-run-report-2026-09-28-p1p6-retest.md`

### 3.2 本地忽略迁移（`.gitignore` 显式保持本地忽略，不入库，29 份）

- **第一批（25 份）**：
  `aiVideo-enhancement-delivery-2026-10-03.md`、`aivideo_governance_plan-1.md`、`aivideo_governance_plan-3.md`、`aivideo_p3_split-wiring-2026-10-24.md`、`awesome-ai-motion-adoption-plan-2026-10-02.md`、`awesome-ai-motion-research.md`、`github-enhancement-implementation-plan-2026-10-03.md`、`github-enhancement-report-2026-10-03.md`、`github-enhancement-research-2026-10-03.md`、`kiro-pending-log.md`、`p01-p04-step01-calibration-2026-11-10.md`、`production-chapter001-p02-p05-2026-10-31.md`、`step01-delivery-execution-record-2026-10-27.md`、`step01-delivery-execution-record-2026-10-28.md`、`step01-long-term-delivery-plan-2026-10-27.md`、`step01-plan-revision-work-package-2026-10-01.md`、`step01_realtime_run_failure_20261114.md`、`step03-external-comparison-2026-10-03.md`、`u0-u5-closeout-2026-11-10.md`、`u1-u5-delivery-2026-11-09.md`、`u6-audit-and-adoption-plan-2026-11-10.md`、`video-observability-audit-2026-10-31.md`、`video-reroll-github-research-2026-10-03.md`、`video-reroll-implementation-plan-2026-10-03.md`、`video-reroll-reduction-report-2026-10-03.md`
- **第二批（4 份，按最小保留方案归档）**：
  `aiVideo-screen-hybrid-plan-2026-10-04.md`、`aiVideo-step01-planning-closure-2026-10-04.md`、`aivideo_step01_outline-governance-v9-2026-10-24.md`、`step01-plan-carrier-contract-2026-09-30.md`

## 4. 早前已归档条目（48 项，保留原位）

`agent-role-and-work-boundary-2026-09-25.md`、`aivideo_governance_plan.md`、`awesome-seedance-comparison-adoption-plan-2026-09-22.md`、`awesome-seedance-non-step01-adoption-plan-2026-09-23.md`、`claude-md-rule3-autonomy-and-archive-2026-09-25.md`、`claude-md-stage-authorization-2026-09-25.md`、`code-review-2026-08-06.md`、`code-review-2026-08-14.md`、`codex-claude-role-split-2026-09-25.md`、`skill_character_asset.txt`、`skill_spy.txt`、`step01-and-awesome-seedance-master-plan-2026-09-23.md`、`step01-audit-parse-failed-attribution-2026-09-26.md`、`step01-audit-payload-fixture-and-identity-rerun-2026-09-25.md`、`step01-badres-diag-2026-10-22.md`、`step01-contract-positioning-and-replan-semantics-2026-09-25.md`、`step01-convergence-fixes-2026-09-22.md`、`step01-convergence-fixes-review-2026-09-22.md`、`step01-dramaskills-mapping-audit-2026-09-26.md`、`step01-execution-contract-and-replan-scope-2026-09-25.md`、`step01-failure-analysis-2026-10-22.md`、`step01-grading-inventory-2026-09-26.md`、`step01-handoff-2026-10-21.md`、`step01-handoff-2026-10-22-deepseek.md`、`step01-narrow-auth-and-bestguard-guard-2026-09-25.md`、`step01-pending-work-2026-09-26.md`、`step01-plan-boundary-closure-2026-09-25.md`、`step01-plan-feasibility-gate-2026-09-25.md`、`step01-plan-infeasibility-baseline-2026-09-25.md`、`step01-plan-reselection-and-cross-model-anchor-2026-09-25.md`、`step01-prop-anchor-prompt-experiment-verdict-2026-09-25.md`、`step01-prop-anchor-prompt-wiring-2026-09-25.md`、`step01-prop-anchor-switch-and-scope-halt-2026-09-25.md`、`step01-prop-state-cause-vs-release-and-advisory-defense-2026-09-25.md`、`step01-prop-state-timing-and-readonly-diff-2026-09-25.md`、`step01-r1prime-2026-10-21.md`、`step01-regression-delivery-boundary-2026-09-25.md`、`step01-repair-truncation-and-call-failure-observability-2026-09-25.md`、`step01-scoped-content-repair-plan-2026-10-22.md`、`step01-selection-ledger-identity-boundary-2026-09-25.md`、`step01-temporal-contract-and-quality-gate-plan-2026-09-27.md`、`step01-temporal-writers-audit-2026-09-19.md`、`step01-temporal-writers-implementation-review-2026-09-19.md`、`step01-temporal-writers-postrun-review-2026-09-21.md`、`step01-temporal-writers-rereview-2026-09-20.md`、`step01-verification-baseline-2026-10-17.md`、`sunny-kindling-wilkinson.md`、`video-voice-eval-keep-1.md`。

## 5. AI 工具退役归档（2026-12-05，2 份 Git 跟踪）

ZCode 与 OpenCode 已于 2026-12-05 从本机卸载，其在项目内遗留的目录按「工具痕迹不留、产物保留」口径处理：目录删除，已生成的执行计划先迁入本目录再删原位。

| 原路径 | 当前归档位置 | 备注 |
|---|---|---|
| `.zcode/plans/plan-sess_673de571-2bf6-4a5a-a065-6127e8cda31d.md` | `docs/archive/weekly-cleanup-plan-2026-12-05.md` | 项目级建议「本周清单」执行计划（状态审计修订后 6 项，全部低风险）；内容未改写 |
| `.zcode/plans/plan-sess_f969b0ac-45cc-49c9-a890-edb43e1fb766.md` | `docs/archive/qc-local-repair-integration-2026-12-05.md` | QC 驱动局部修复接入方案（v6.54.1 先修后抽）；内容未改写 |

同时删除 `.opencode/plugins/claude-code-bridge.ts`（OpenCode 已卸载，且其依赖的 `~/.claude/projects` 会话数据已随 Claude Code 一并清理，插件双重失效）。该文件已由 git 跟踪，删除记录保留在版本历史中。

`.zcode/` 与 `.opencode/` 两个目录整体移除，不再保留于工作区；`.gitignore` 中既有的 `.zcode/` 忽略规则保留（防止工具复活后重新产生未跟踪痕迹）。`.dsh/`（DeepSeek Harness 仍在用）、`.agents/skills/`（全局 `~/.bailian` 技能本体来源）、`.codex/`（Codex 仍在运行）均不属退役范围，未作改动。

## 6. 2026-12-06 Wave 2.3：根目录历史文件与 `references/` 归档

按「根目录仅留 `README.md` 与精简 `AGENTS.md`、`references/` 收敛到 `.aiVideo/references/`」口径，以下文件由根目录迁入本目录（内容未改写，文首加时效提示）：

| 原路径 | 当前归档位置 | 备注 |
|---|---|---|
| `problems.md` | `docs/archive/problems-ledger-2026-11-08.md` | 历史问题账本，非现状依据 |
| `todolist.md` | `docs/archive/todolist-ledger-2026-11-08.md` | 历史待办账本，非现状依据 |
| `DOCUMENTATION.md` | `docs/archive/documentation-pipeline-snapshot-2026-07-15.md` | 2026-07-15 实现快照 |
| `references/agents-project-reference.md` | `docs/archive/agents-project-reference.md` | 旧 AGENTS 项目资料快照；与下份约 75% 重叠，保留两来源便于溯源 |
| `references/claude-project-reference.md` | `docs/archive/claude-project-reference.md` | 旧 CLAUDE 项目资料快照 |
| `references/SKILL_SOURCES.md` | `docs/archive/SKILL_SOURCES.md` | 过期导航：其 `reference_skills/` 已不存在 |
| `references/ai-face-deplastic-library.md` | `docs/archive/ai-face-deplastic-library.md` | 第三方素材，整份归档；现行角色/场景方法论见 `.aiVideo/references/` |
| `references/ai-face-shapes-library.md` | `docs/archive/ai-face-shapes-library.md` | 已废止：X 系脸词被 `character_extractor.py` 禁止 |
| `references/minimax-h3-prompt-structure.md` | `docs/archive/minimax-h3-prompt-structure.md` | 2026-08-12 评估记录（不接入） |
| `references/short-drama-frame-in-motion.md` | `docs/archive/short-drama-frame-in-motion.md` | 2026-08-12 评估记录（不接入） |
| `references/from_waoowaoo/**`（7 份） | `docs/archive/from_waoowaoo/**` | 第三方素材/溯源，整目录迁移 |

现行方法论文档已迁入 `.aiVideo/references/`：`ai-character-asset-creation-guide.md`、`ai-scene-prop-asset-guide.md`、`decision-tree-qc-repair.md`、`qc-reliability-calibration.md`。根目录 `references/` 整体移除；`step01_script_gen/asset_extractor.py` 等禁区源码的 docstring 保留原路径作为溯源标签，对照关系见 §2。

| 源码/记录中的历史原路径 | 当前归档/新位置 | 备注 |
|---|---|---|
| `references/ai-scene-prop-asset-guide.md` | `.aiVideo/references/ai-scene-prop-asset-guide.md` | `step01_script_gen/asset_extractor.py` docstring 保留原路径作溯源标签 |
| `references/ai-character-asset-creation-guide.md` | `.aiVideo/references/ai-character-asset-creation-guide.md` | `docs/archive/skill_character_asset.txt` 保留原路径 |
| `references/decision-tree-qc-repair.md`、`references/qc-reliability-calibration.md` | `.aiVideo/references/` 同名文件 | 原 `problems.md`/`docs/memory-archive/README.md` 历史记录保留原路径 |

## 7. Step01 冻结稿恢复核验

- [2026-12-14：cd0f7faf 禁网核验](step01-cd0f7faf-offline-restore-2026-12-14.md)：同稿 WP8 请求可构建，原生断点恢复身份未闭合。

- [2026-12-15：架构减法第 4–6 步](step01-architecture-reduction-offline-2026-12-15.md)：发声候选与交付分离、根因调度、候选恢复投影对齐。

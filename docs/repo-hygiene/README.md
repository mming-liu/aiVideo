# aiVideo 文件膨胀治理与安全清理专题规范（H0–H4）

> 长期规则单源见 [AGENTS.md「文件与运行产物治理」](../../AGENTS.md#文件与运行产物治理)；执行条款见 [CLAUDE.md「文件治理的执行与交付」](../../CLAUDE.md#文件治理的执行与交付)。本专题文档维护通用底座职责边界、唯一新增文件登记、H2 工具收敛裁决、H3 干跑清单索引及 H4 根目录文档分类清单。

---

## 1. 通用底座与现役维护入口（先复用、后扩展、最后才新建）

| 底座 / 入口 | 落位 | 职责边界 |
|---|---|---|
| 临时生命周期、完整性校验与清理引擎 | [shared/test_scratch.py](../../shared/test_scratch.py) | `WorkspaceTempManager`（受控临时根、异常留痕、TTL 清理）、`IntegrityGuard`（SHA-256 保护快照与零变动核验）、`discover_workspace_candidates`（零硬编码动态 T0–T3 分类）、`build_cleanup_manifest`（`workspace.cleanup/1`）、`apply_cleanup_manifest`（清单 SHA-256 绑定 + 断点续跑回执 `workspace.cleanup.receipt/1`）、`check_repo_hygiene`（H2 防膨胀硬门禁） |
| 统一 CLI 与原子报告写盘骨架 | [shared/json_io.py](../../shared/json_io.py) | `StandardCliTool`、`ReportWriter`（JSON/Markdown 渲染与 dry-run 零写入）、`atomic_dump_json` / `atomic_write_text`（同卷 `.tmp` 原子替换，不迁入统一临时根）、`safe_read_json` / `safe_read_jsonl`（损坏行容错） |
| 探针隔离与进程外传输阻断 | [tools/probe_isolation.py](../../tools/probe_isolation.py) | `isolated_probe`、`block_external_transport`、正式产物摘要核验；协同 [tests/conftest.py](../../tests/conftest.py) 在 `pytest_configure` 初始化期即阻断非回环连接（零豁免文件） |
| 受控测试夹具与传输替身工厂 | [tests/support/factory.py](../../tests/support/factory.py) | `ControlledTestFactory`（匿名最小剧本、隔离章节目录、合成 PNG/WAV、临时资产库、socket 受控替身）；由 [tools/run_tests_grouped.py](../../tools/run_tests_grouped.py) 排除出收集目标 |
| 空间盘点、动态发现与防膨胀门禁 CLI | [tools/workspace_size_audit.py](../../tools/workspace_size_audit.py) | 统一子命令 `audit` / `thresholds` / `discover`（`--discover-temp`）/ `hygiene`（`--check-hygiene`）/ `gates` / `cleanup` |
| 安全清理执行 CLI | [tools/cleanup_test_artifacts.py](../../tools/cleanup_test_artifacts.py) | 默认只读干跑；`--manifest-out` 冻结清单；`--apply` **强制绑定** `--manifest` + `--expect-sha256`（禁用旧式无清单 `--apply --permanent`） |
| 防文件膨胀与卫生门禁回归 | [tests/tools/test_workspace_hygiene.py](../../tests/tools/test_workspace_hygiene.py) | `.gitattributes` LF 规范、`.py` 无 CRLF、`!tests/` 白名单清零、`tools/*.py` 与 `docs/*.md` 棘轮上限、根目录/核心代码目录散落临时文件检测、治理文档断链检测 |

### 新增文件合理性登记

| 文件 | 生命周期 | 复用检索与不能复用原因 |
|---|---|---|
| [tests/support/__init__.py](../../tests/support/__init__.py)、[tests/support/factory.py](../../tests/support/factory.py) | 永久（受控测试支撑） | 已检索 `tests/verification_helpers.py`（专职 v3 核验义务夹具）与 `tests/fixtures/`（仅静态 JSON/媒体数据），均不适合承载通用合成媒体、匿名剧本与传输替身；故最小化新建并纳入 `_NOT_TARGETS` |
| `docs/repo-hygiene/README.md` 与 `runs/20261129_0812/*` | 永久（专题规范与台账） | `.gitignore` 已精确放行 `!/docs/repo-hygiene/**`，避免在 `docs/` 根目录平铺散落单次文档 |
| `shared/test_scratch.py`、`shared/json_io.py`、`tools/probe_isolation.py`、`tests/tools/test_workspace_hygiene.py` | 既有模块扩展 | 均在既有职责一致模块内直接扩展，**未新增** `temp_lifecycle.py` / `integrity_guard.py` / `cli_kit.py` / `test_repo_hygiene_gate.py` |

---

## 2. H2 `tools/` 收敛与归档裁决（基线 `702ddf6` 受控顶层 57 → 55 `.py`）

全量代码（含 `tools/` 自身与生产包）、`tests/`、`tests_local/` 与规则文档整词引用盘点结论：

### 2.1 已迁入 `tools/archive/`（仅历史文档引用，0 代码/测试/`tests_local`/规则引用）

| 原路径 | 归档路径 | 原用途 | 说明 |
|---|---|---|---|
| `tools/build_s08_report.py` | [tools/archive/build_s08_report.py](../../tools/archive/build_s08_report.py) | S08 离线差异报告一次性生成 | 同步经 `ruff_gate.py --moved-from` 抵消更新 `tools/ruff_baseline.json` |
| `tools/frame_source_table.py` | [tools/archive/frame_source_table.py](../../tools/archive/frame_source_table.py) | S02–S06 帧来源表一次性导出 | 同步经 `ruff_gate.py --moved-from` 抵消更新 `tools/ruff_baseline.json` |

> 注：`tools/freeze_step01_evidence.py` 虽仅被历史文档引用，但目前 [tests/tools/test_json_artifact_serialization.py](../../tests/tools/test_json_artifact_serialization.py) 棘轮断言 `tools/build_*.py` + `tools/freeze_*.py` 不少于 5 个（当前恰好 5 个），暂保留或待后续同步迁入该棘轮时一并归档；`diag_prop_anchor_generation.py` 与 `inspect_video.py` 仍被 `tests_local/` 引用，予以保留。

### 2.2 现役高频工具领域分组（保留兼容性调用入口）

1. **清理维护与空间巡检组**（主入口 [tools/workspace_size_audit.py](../../tools/workspace_size_audit.py) 子命令：`audit` / `thresholds` / `discover` / `hygiene` / `cleanup`）：涵盖 `workspace_size_audit.py`、`cleanup_test_artifacts.py`。
2. **报表统计组**（主入口 [tools/chapter_pipeline_report.py](../../tools/chapter_pipeline_report.py) 已复用 `shared.json_io.safe_read_json` / `safe_read_jsonl`）：涵盖 `chapter_pipeline_report.py`、`step02a_metrics_report.py`、`step02b_metrics_report.py`、`step01_fire_stats.py`、`voice_unit_report.py`、`voice_tier_audit.py`、`cache_bill.py`。
3. **验证门禁组**（可通过 `workspace_size_audit.py gates` 统一联检卫生/水位/ruff）：涵盖 `ruff_gate.py`、`scan_import_swallow.py`、`compare_junit.py`、`diff_step01_gate.py`、`run_tests_grouped.py`、`verify_frozen_candidate.py`、`verify_candidate_delivery.py`、`verify_enhancement_transaction.py`、`verify_merge_timeline.py`。
4. **诊断、重放与预览组**（均被现役测试或生产调用，保留原入口）：涵盖 `probe_isolation.py`、`print_effective_config.py`、`production_context.py`、`diagnose_video_gaps.py`、`diag_prop_anchor_generation.py`、`replay_*`、`build_plan_preview.py`、`build_step01_call_index.py`、`build_storyboard_contact_sheet.py`、`build_timeline_sample.py`、`studio_server.py` 等。

---

## 3. H3 主工作区只读干跑清单与获批执行记录（`T2` 过期窗口 `168h` / 7 天）

- 发现报告：[h0_discovery.json](runs/20261129_0812/h0_discovery.json)
- 冻结清单：[h3_dryrun_manifest.json](runs/20261129_0812/h3_dryrun_manifest.json)
- 清单 SHA-256：`569a72df8216252054db9e68cfdd10506503dc1f3577f9b9c1b8b2e660f4f0fd`
- 保护快照：`3,194` 文件 / `989,153,712` 字节（`output/` + `.env.content` + `.env.keys` + `KICKOFF.json`，`unreadable=0`，`snapshot_sha256=6a085efa9a1edaf67a261d04569e55adbe9fa6dd26316c888adbe204499846a6`）
- 本轮工作根 `.tmp/repo-hygiene/20261129_0812` 已纳入 `T0` 排除统计。
- **获批执行回执**：[h3_apply_receipt.json](runs/20261129_0812/h3_apply_receipt.json)（`--mode recycle` 全部进入系统回收站；`removed=48`，`freed_bytes=45,609,969`，`skipped=0`，`failed=[]`；执行后 `IntegrityGuard.verify` `ok=True`，`unchanged_count=3,194`）。另已按 `git worktree remove --force` 安全移除 `T3` 中遗留旧 worktree `.tmp/repo-hygiene/20261128_2233/worktree`（其 diff 均已被本包完全覆盖，目录移入系统回收站）。

| 级别 | 判定 | 对象数 | 体积 | 文件数 | 典型路径与处置 |
|---|---|---:|---:|---:|---|
| **T0** | 绝对保护区（物理跳过） | 17 | 1,570,606,353 B | 14,948 | `output/`、`.git/`、`baselines/`、`.dsh/`、`.p1a_exp/`、`docs/`、`tests_local/`、`.env*`、`.claude/`（含 junction/reparse）、本包工作根 `20261129_0812` |
| **T1** | 可再生运行缓存（进清单） | 47 | 42,266,595 B | 1,301 | 各目录 `__pycache__`、`.pytest_cache` |
| **T2** | 过期运行产物 `>=168h`（进清单） | 1 | 3,343,374 B | 35 | `.tmp/step01_plan_corpus_20261121`（172.16h） |
| **T3** | 人工待裁决（**不入自动清单**） | 117 | 2,409,183,690 B | 7,748 | 46 项 `<168h` 近期临时物（含 `.pytest_tmp/motion_revise_6908` 1.44 GB、`.tmp/s45_s52` 等）；51 项 ACL 权限拒绝目录（`.tmp/codex_*`）；18 项未知归属忽略项（含 `锦衣夜行_77119小说.txt`、`.archive`、`.pytest_bt_m06`）；1 项旧 `S01–S08` 已注册 worktree `.tmp/repo-hygiene/20261128_2233/worktree`（须人工确认后走 `git worktree remove`）；1 项未跟踪未知项 |

---

## 4. H4 `docs/` 根目录 67 份文档分类裁决与归档完成台账（最小保留方案已执行）

原主工作区 `docs/*.md` 共 **67** 份（其中 **37** 份为 Git 跟踪文件，**30** 份受 `.gitignore` `/docs/*` 忽略）。按用户指定**最小保留方案**执行后，根目录受控 `.md` 由 **37 降至 1**（棘轮上限 `docs_root_md_ratchet = 1`），主工作区根目录总数由 **67 降至 2**（仅留 [aivideo_medium_long_term_plan.md](../aivideo_medium_long_term_plan.md) 与本地总纲 `docs/aiVideo-enhancement-master-plan-2026-10-03.md`）；其余 **65** 份（36 跟踪 + 29 本地忽略）均已迁入 `docs/archive/` 并登记于 [docs/archive/README.md](../archive/README.md)（[problems.md](../../problems.md)、[todolist.md](../../todolist.md) 及总规划内部链接已同步更新，指纹覆盖源码注释保留原路径并通过索引映射）。

### 4.1 建议保留在 `docs/` 根目录（现役规范 / 入口直接引用，共 2–8 份）

| 文件名 | Git 状态 | 引用来源 | 保留理由 |
|---|---|---|---|
| `aivideo_medium_long_term_plan.md` | TRACKED | — | 无日期后缀的中长期架构演进总规划 |
| `aiVideo-enhancement-master-plan-2026-10-03.md` | IGNORED | `AGENTS.md` | `AGENTS.md`「按任务查阅」直接链接的增强总计划（建议保留原位或迁移后同步更新 `AGENTS.md`） |
| `step01-ten-run-problem-report-2026-09-27.md` | TRACKED | `problems.md`、`final_audit.py` | 被现役源码注释与 `problems.md` 直接引用（若迁入 `docs/archive/` 需同步更新 `problems.md` 链接） |
| `step01-ten-run-report-2026-09-28-p1p6-retest.md` | TRACKED | `problems.md` | 被 `problems.md` 链接引用（同上） |
| `step01-s06-contract-ab-2026-11-12.md` | TRACKED | `tools/build_step01_call_index.py` | 工具注释直接引用原路径（同上） |
| `step01-plan-carrier-contract-2026-09-30.md` | IGNORED | `problems.md`、`todolist.md` | 被现役待办与问题清单链接引用（同上） |
| `aiVideo-screen-hybrid-plan-2026-10-04.md` | IGNORED | `presentation_contract.py`、`screen_cards/__init__.py` | 源码注释引用（若归档仅更新源码注释或索引映射即可） |
| `aiVideo-step01-planning-closure-2026-10-04.md` | IGNORED | `presentation_contract.py`、`outline_structure.py` | 源码注释引用（同上） |
| `aivideo_step01_outline-governance-v9-2026-10-24.md` | IGNORED | `shared/fact_split.py`、`test_fact_split.py` | 源码与测试注释引用（同上） |

> 最小保留方案：根目录保留 `aivideo_medium_long_term_plan.md` 与 `aiVideo-enhancement-master-plan-2026-10-03.md`（2 份），其余 65 份迁入 `docs/archive/` 并同步更新 `problems.md` / `todolist.md` 链接与 `docs/archive/README.md` 对照表；保守方案：保留上述全部 9 份有直接引用或无日期总纲，归档其余 58 份。

### 4.2 建议迁入 `docs/archive/`（共 58 份无代码/规则引用历史单次文档，按 Git 状态分组）

- **Git 跟踪（33 份，迁入 `docs/archive/` 后同步删除 `.gitignore` 中对应单行放行规则）**：
  `downstream-safe-delivery-2026-11-27.md`、`pkg1-offline-hygiene-20261119.md`、`s14-b-fixes-20261123.md`、`s14-cmp-result-20261122.md`、`s14-exec-20261122.md`、`s14-longfix-20261124.md`、`s14-lw20-real-run-20261123.md`、`s14-lw20b-real-run-20261123.md`、`s14-mainline-continuation-20261123.md`、`s14-offline-acceptance-20261123.md`、`s14-run-order-2026-11-01.md`、`s14-s15-run-record-2026-11-01.md`、`s14-scope-fix-20261122.md`、`s14-slim-joint-20261122.md`、`s19-s25-ch2-completion-20261125.md`、`s26-s34-unified-production-20261125.md`、`s35-s42-delivery-20261126.md`、`s43-cleanup-inventory-20261126.md`、`s44-review-closeout-20261126.md`、`s45-s52-completion-20261126.md`、`shot01-motion-revision-candidate-2026-11-01.md`、`shot01-patch-application-2026-11-01.md`、`slim-20261121.md`、`step01-constraint-slim-candidates-20261121.md`、`step01-main-split-20261119.md`、`step01-motion-governance-plan-2026-11-01.md`、`step01-planning-failure-corpus-2026-11-21.md`、`step01-r06-r03-r05-r08-closeout-2026-10-30.md`、`step01-s01-audit-baseline-2026-11-11.md`、`step03-zero-call-check-2026-11-01.md`、`studio-ui-x5-20261117.md`、`tests-inventory-20261122.md`、`tools-inventory-20261121.md`。
- **本地忽略（25 份无引用历史文档，按人工批准迁入 `docs/archive/` 并决定是否入库或留本地）**：
  `aiVideo-enhancement-delivery-2026-10-03.md`、`aivideo_governance_plan-1.md`、`aivideo_governance_plan-3.md`、`aivideo_p3_split-wiring-2026-10-24.md`、`awesome-ai-motion-adoption-plan-2026-10-02.md`、`awesome-ai-motion-research.md`、`github-enhancement-implementation-plan-2026-10-03.md`、`github-enhancement-report-2026-10-03.md`、`github-enhancement-research-2026-10-03.md`、`kiro-pending-log.md`、`p01-p04-step01-calibration-2026-11-10.md`、`production-chapter001-p02-p05-2026-10-31.md`、`step01-delivery-execution-record-2026-10-27.md`、`step01-delivery-execution-record-2026-10-28.md`、`step01-long-term-delivery-plan-2026-10-27.md`、`step01-plan-revision-work-package-2026-10-01.md`、`step01_realtime_run_failure_20261114.md`、`step03-external-comparison-2026-10-03.md`、`u0-u5-closeout-2026-11-10.md`、`u1-u5-delivery-2026-11-09.md`、`u6-audit-and-adoption-plan-2026-11-10.md`、`video-observability-audit-2026-10-31.md`、`video-reroll-github-research-2026-10-03.md`、`video-reroll-implementation-plan-2026-10-03.md`、`video-reroll-reduction-report-2026-10-03.md`。

# aiVideo 文件膨胀治理与安全清理专题规范（H0–H4）

> `output/` 目录白名单、例外与防回退守护见 [output-layout.md](output-layout.md)。

> 长期规则单源见 [AGENTS.md「文件与运行产物治理」](../../AGENTS.md#文件与运行产物治理)。本专题文档维护通用底座职责边界、唯一新增文件登记、H2 工具收敛裁决、H3 干跑清单索引及 H4 根目录文档分类清单。

---

## 1. 通用底座与现役维护入口（先复用、后扩展、最后才新建）

| 底座 / 入口 | 落位 | 职责边界 |
|---|---|---|
| 临时生命周期、完整性校验与清理引擎 | [shared/test_scratch.py](../../shared/test_scratch.py) | `WorkspaceTempManager`（受控临时根、异常留痕、TTL 清理）、`IntegrityGuard`（SHA-256 保护快照与零变动核验）、`discover_workspace_candidates`（零硬编码动态 T0–T3 分类）、`build_cleanup_manifest`（`workspace.cleanup/1`）、`apply_cleanup_manifest`（清单 SHA-256 绑定 + 断点续跑回执 `workspace.cleanup.receipt/1`）、`check_repo_hygiene`（H2 防膨胀硬门禁） |
| 统一 CLI 与原子报告写盘骨架 | [shared/json_io.py](../../shared/json_io.py) | `StandardCliTool`、`ReportWriter`（JSON/Markdown 渲染与 dry-run 零写入）、`atomic_dump_json` / `atomic_write_text`（同卷 `.tmp` 原子替换，不迁入统一临时根）、`safe_read_json` / `safe_read_jsonl`（损坏行容错） |
| 探针隔离与进程外传输阻断 | [tools/probe_isolation.py](../../tools/probe_isolation.py) | `isolated_probe`、`block_external_transport`、正式产物摘要核验；协同 [tests/conftest.py](../../tests/conftest.py) 在 `pytest_configure` 初始化期即阻断非回环连接（零豁免文件） |
| 受控测试夹具与传输替身工厂 | [tests/support/factory.py](../../tests/support/factory.py) | `ControlledTestFactory`（匿名最小剧本、隔离章节目录、合成 PNG/WAV、临时资产库、socket 受控替身）；由 [tools/run_tests_grouped.py](../../tools/run_tests_grouped.py) 排除出收集目标 |
| 空间盘点、动态发现、output 治理与门禁 CLI | [tools/workspace_size_audit.py](../../tools/workspace_size_audit.py) | 统一子命令 `audit` / `thresholds` / `discover`（`--discover-temp` / `--include-system-temp`）/ `hygiene`（`--check-hygiene`）/ `gates` / `output-audit` / `output-migrate` / `output-prune` / `cleanup` |
| 安全清理执行 CLI | [tools/cleanup_test_artifacts.py](../../tools/cleanup_test_artifacts.py) | 默认只读干跑；`--manifest-out` 冻结清单；`--apply` **强制绑定** `--manifest` + `--expect-sha256`（禁用旧式无清单 `--apply --permanent`） |
| 防文件膨胀与卫生门禁回归 | [tests/tools/test_workspace_hygiene.py](../../tests/tools/test_workspace_hygiene.py) | `.gitattributes` LF 规范、`.py` 无 CRLF、`!tests/` 白名单清零、`tools/*.py` 与 `docs/*.md` 棘轮上限、根目录/核心代码目录散落临时文件检测、治理文档断链检测 |

### 新增文件合理性登记

| 文件 | 生命周期 | 复用检索与不能复用原因 |
|---|---|---|
| [tests/support/__init__.py](../../tests/support/__init__.py)、[tests/support/factory.py](../../tests/support/factory.py) | 永久（受控测试支撑） | 已检索 `tests/verification_helpers.py`（专职 v3 核验义务夹具）与 `tests/fixtures/`（仅静态 JSON/媒体数据），均不适合承载通用合成媒体、匿名剧本与传输替身；故最小化新建并纳入 `_NOT_TARGETS` |
| `docs/repo-hygiene/README.md` 与 `runs/20261129_0812/*` | 永久（专题规范与台账） | `.gitignore` 已精确放行 `!/docs/repo-hygiene/**`，避免在 `docs/` 根目录平铺散落单次文档 |
| `shared/test_scratch.py`、`shared/json_io.py`、`tools/probe_isolation.py`、`tests/tools/test_workspace_hygiene.py` | 既有模块扩展 | 均在既有职责一致模块内直接扩展，**未新增** `temp_lifecycle.py` / `integrity_guard.py` / `cli_kit.py` / `test_repo_hygiene_gate.py` |

---

## 2. H2 `tools/` 收敛与归档裁决（2026-12-06 Wave 2.4 后：受控顶层 55 → 33 `.py`）

全量代码（含 `tools/` 自身与生产包）、`tests/` 与规则文档整词引用盘点结论：

### 2.1 Wave 2.4 清仓结果（22 个顶层 `.py`、4 份 `junit_allow_*.txt`、`tools/archive/` 与孤儿测试）

- **删除**（零生产/零核心测试引用，或仅被自身一次性测试引用；每个候选均经全仓 `git grep` 核对）：`bench_reasoning.py`、`bench_video_prompt_patterns.py`、`compact_plan_visual_beats.py`、`minimal_real_run.py`、`p3_split_real_run.py`、`p4_admission_check.py`、`p4_stability_observe.py`、`reparse_final_audit.py`、`replay_duration_budget.py`、`replay_plan_revision.py`、`replay_step01_repair.py`、`step01_fire_stats.py`、`tts_candidate.py`、`vision_check.py`、`verify_frozen_candidate.py`、`diag_prop_anchor_generation.py`、`shadow_compare_step01_blockers.py`、`compare_junit.py`、`scan_import_swallow.py`、`voice_tier_audit.py`、`diagnose_video_gaps.py`、`verify_candidate_delivery.py`。同时删除 `tools/archive/`（8 文件）、`tools/samples/p2_create_voice.json`、4 份过期 `junit_allow_*.txt`，以及 15 个孤儿测试/辅助文件、`tests/fixtures/video_prompt_benchmark.json` 与 `tests/tools/fixtures/p4_admission/`。
- **保留**（有生产代码、核心测试或现役入口引用）：`probe_isolation.py`、`cleanup_test_artifacts.py`、`audit_frozen_candidate.py`、`run_step01_final_audit.py`、`build_plan_preview.py`、`build_timeline_sample.py`、`chapter_continuity.py`、`migrate_asset_style.py`、`motion_lab.py`、`diff_step01_gate.py`、`step02a_metrics_report.py`、`step02b_metrics_report.py`、`voice_unit_report.py`、`align_subtitles.py`、`build_step01_call_index.py`、`freeze_step01_evidence.py`（`tests/tools/test_json_artifact_serialization.py` 的 build/freeze 棘轮）、`run_step01_from_verified_plan.py`、`split_step01_main.py`（step01 orchestrator 一致性测试与生成来源说明，受禁区约束）、`verify_enhancement_transaction.py`、`verify_merge_timeline.py`、`video_ab_experiment.py` 等，逐文件引用证据见 Wave 2.4 审计记录。
- 删除的原工具可从 git 历史取回；历史交付记录（`docs/step01-layered-execution/`、`docs/offline-optimization/`）保留原路径作为溯源标签。

### 2.2 现役高频工具领域分组（保留兼容性调用入口）

1. **清理维护与空间巡检组**（主入口 [tools/workspace_size_audit.py](../../tools/workspace_size_audit.py)）：`workspace_size_audit.py`（`audit` / `thresholds` / `discover` / `hygiene` / `cleanup` / `gates` / `output-*`）、`cleanup_test_artifacts.py`、`probe_isolation.py`。
2. **报表统计组**（主入口 [tools/chapter_pipeline_report.py](../../tools/chapter_pipeline_report.py)）：`chapter_pipeline_report.py`、`step02a_metrics_report.py`、`step02b_metrics_report.py`、`voice_unit_report.py`、`cache_bill.py`。
3. **验证门禁组**（可通过 `workspace_size_audit.py gates` 统一联检卫生/水位/ruff）：`ruff_gate.py`、`diff_step01_gate.py`、`run_tests_grouped.py`、`verify_enhancement_transaction.py`、`verify_merge_timeline.py`、`audit_frozen_candidate.py`、`run_step01_final_audit.py`。
4. **诊断、预览与入口组**：`print_effective_config.py`、`production_context.py`、`build_plan_preview.py`、`build_storyboard_contact_sheet.py`、`build_timeline_sample.py`、`inspect_video.py`、`script_preflight.py`、`video_reroll.py`、`studio_server.py`、`motion_lab.py`、`chapter_continuity.py` 等。

> `tools/` 顶层 `.py` 棘轮默认上限随本轮由 55 收紧到 33（`shared/test_scratch.py` 与 `tools/workspace_size_audit.py` 同源），存量只降不增。

## 3. H3 主工作区只读干跑清单与获批执行记录（`T2` 过期窗口 `168h` / 7 天）

- 发现报告：`docs/repo-hygiene/runs/20261129_0812/h0_discovery.json`（本地忽略产物，不入库）
- 冻结清单：`docs/repo-hygiene/runs/20261129_0812/h3_dryrun_manifest.json`（本地忽略产物，不入库）
- 清单 SHA-256：`569a72df8216252054db9e68cfdd10506503dc1f3577f9b9c1b8b2e660f4f0fd`
- 保护快照：`3,194` 文件 / `989,153,712` 字节（`output/` + `.env.content` + `.env.keys` + `KICKOFF.json`，`unreadable=0`，`snapshot_sha256=6a085efa9a1edaf67a261d04569e55adbe9fa6dd26316c888adbe204499846a6`）
- 本轮工作根 `.tmp/repo-hygiene/20261129_0812` 已纳入 `T0` 排除统计；交付前按同一清单机制回收（工作根 `3,039,236` B + 扫描临时文件 `.tmp/gates_main.json` `6,530` B，`--mode recycle`，结束复核 `IntegrityGuard.verify ok=True`）。工作根内由测试合成的 KEEP 夹具首次被保护规则拒绝（回执 `docs/repo-hygiene/runs/20261129_0812/h4_workroot_receipt_attempt1.json`），按测试临时子树清除后重跑完成（回执 `docs/repo-hygiene/runs/20261129_0812/h4_workroot_receipt.json`）；过程清单含 3,194 条保护快照（约 1.3 MB），未入库以免重复快照体积，其 SHA-256 记录在回执中。
- **获批执行回执**：`docs/repo-hygiene/runs/20261129_0812/h3_apply_receipt.json`（`--mode recycle` 全部进入系统回收站；`removed=48`，`freed_bytes=45,609,969`，`skipped=0`，`failed=[]`；执行后 `IntegrityGuard.verify` `ok=True`，`unchanged_count=3,194`）。另已按 `git worktree remove --force` 安全移除 `T3` 中遗留旧 worktree `.tmp/repo-hygiene/20261128_2233/worktree`（其 diff 均已被本包完全覆盖，目录移入系统回收站）。

| 级别 | 判定 | 对象数 | 体积 | 文件数 | 典型路径与处置 |
|---|---|---:|---:|---:|---|
| **T0** | 绝对保护区（物理跳过） | 17 | 1,570,606,353 B | 14,948 | `output/`、`.git/`、`baselines/`、`.dsh/`、`.p1a_exp/`、`docs/`、`tests_local/`、`.env*`、`.claude/`（含 junction/reparse）、本包工作根 `20261129_0812`（交付后已回收） |
| **T1** | 可再生运行缓存（进清单） | 47 | 42,266,595 B | 1,301 | 各目录 `__pycache__`、`.pytest_cache` |
| **T2** | 过期运行产物 `>=168h`（进清单） | 1 | 3,343,374 B | 35 | `.tmp/step01_plan_corpus_20261121`（172.16h） |
| **T3** | 人工待裁决（**不入自动清单**） | 117 | 2,409,183,690 B | 7,748 | 46 项 `<168h` 近期临时物（含 `.pytest_tmp/motion_revise_6908` 1.44 GB、`.tmp/s45_s52` 等）；51 项 ACL 权限拒绝目录（`.tmp/codex_*`）；18 项未知归属忽略项（含 `锦衣夜行_77119小说.txt`、`.archive`、`.pytest_bt_m06`）；1 项旧 `S01–S08` 已注册 worktree `.tmp/repo-hygiene/20261128_2233/worktree`（须人工确认后走 `git worktree remove`）；1 项未跟踪未知项。交付后追加清理见 §3.1 |

### 3.1 交付后追加清理（2026-11-29 10:50，T1 + `.pytest_tmp`）

用户批准「合并完成后按照当前要求做下清理」后，对 T1 可再生缓存与 `.pytest_tmp` 测试暂存执行第二轮清单绑定回收：

- 清单 SHA-256：`864477862f37395a810896bba5d5e54f58a9ad6ea4c565e235bdef0ca8f23633`；回执：`docs/repo-hygiene/runs/20261129_1050/h3b_apply_receipt.json`（清单含 3,194 条保护快照、约 1.3 MB，按前例不入库；其 SHA-256 记录在回执中）。
- 结果：`status=completed`，`removed=61`，`failed=0`，`freed_bytes=8,948,819,579`（T1 48 项 `32,235,406` B + `.pytest_tmp` 13 项 `8,916,584,173` B，全部进入系统回收站）。该值是**清单表观字节**：硬链接共享同一份数据、回收站保留期间也不释放磁盘，真实释放量远小于此（见本条末）。结束复核 `IntegrityGuard.verify ok=True`、`unchanged_count=3,194`。
- 备注：`.pytest_tmp/锦衣夜行`（清单中记为 `0 B` 测试目录）因 PowerShell 重定向按 GBK 解码把目录名写成 `U+FFFD`，清单路径失配被记为 `absent`；该目录随后人工删除，`.pytest_tmp` 已整体移除。
- 现状：`workspace_size_audit.py gates` 的 `duplicate_large_files` 已归零、`core_code_size` 由 `52.4 MB` 降至 `20.96 MB`；仍红项仅 `tmp_stale_dirs`——51 个 `.tmp/codex_*` 目录被 ACL 拒绝访问（`icacls` 无法读取），**内容未知**，不能称为空目录、也不能沿用旧删除结论。恢复读取权限后必须重新盘点、重新冻结清单并经人工审批；本轮不执行批量取得所有权或删除。
- 说明：本节 `8.95 GB` 是**表观字节**，不是可释放磁盘量——字体等文件是硬链接（同一 inode 被多条目录项引用），且回收站保留期间数据仍在盘上；清空回收站也不等于释放 8.95 GB。实测 `motion_revise_5620` 表观 `1,443,171,291 B`，唯一 inode 仅 `45,165,203 B`（约 45 MB/轮），即真实可释放量按轮计。`.tmp/offline-closure-r1`（并行会话工作目录）与未知归属项（小说输入、`.archive`、`.pytest_bt_m06` 等）均未触碰。

---

## 4. H4 `docs/` 根目录 67 份文档归档完成台账（最小保留方案已执行）

原主工作区 `docs/*.md` 共 **67** 份（其中 **37** 份为 Git 跟踪文件，**30** 份受 `.gitignore` `/docs/*` 忽略）。按用户指定**最小保留方案**执行后：

- 根目录实际保留 **2** 份：Git 跟踪的 [aivideo_medium_long_term_plan.md](../aivideo_medium_long_term_plan.md)（受 `docs_root_md_ratchet = 1` 守卫）与本地忽略的 `aiVideo-enhancement-master-plan-2026-10-03.md`（历史增强总纲本地保留，内部专题链接已改指 `archive/...`；精简版 AGENTS.md 不再直接链接）。
- 其余 **65** 份（36 跟踪 + 29 本地忽略）已全部迁入 [`docs/archive/`](../archive/README.md)，逐文件名清单见 [docs/archive/README.md §3](../archive/README.md)。
- 原根目录 [problems.md](../archive/problems-ledger-2026-11-08.md)、[todolist.md](../archive/todolist-ledger-2026-11-08.md) 已于 2026-12-06 Wave 2.3 迁入 `docs/archive/`（历史链接保留，仅溯源）；`final_audit.py`、`shared/fact_split.py` 等源码注释与 `docs/step01-layered-execution/artifacts/m01/call_index.json` 等冻结产物保留历史原路径作为溯源标签，对照关系见 [docs/archive/README.md §2](../archive/README.md)。
- `.gitignore` 已删除 7 条归档文档对应的逐条放行规则（「计划边界」四份、十次跑批两份、S06 有限对照一份），并显式保持 29 份本地忽略文档在 `docs/archive/` 下继续忽略（不入库、不污染 `git status`）。
- 执行前的保守方案分类（9 份保留 / 58 份归档）已被本方案取代，仅作为决策历史留在提交记录中；现行事实以本节与 archive 索引为准。


### 4.1 最终保留（2 份）

| 文件名 | Git 状态 | 保留理由 |
|---|---|---|
| `aivideo_medium_long_term_plan.md` | TRACKED | 无日期后缀的中长期架构演进总规划 |
| `aiVideo-enhancement-master-plan-2026-10-03.md` | IGNORED（本地） | 历史增强总纲本地保留；精简版 AGENTS.md 不再直接链接，内部专题链接已改指 `docs/archive/` |

> `docs_root_md_ratchet` 只统计 Git 跟踪的根目录 `.md`，因此上限为 `1`；本地忽略的总纲不改变棘轮读数，但仍在盘面上保留。

### 4.2 归档明细（65 份）

逐文件名清单、两批迁移顺序与 `.gitignore` 本地忽略登记见 [docs/archive/README.md](../archive/README.md) §3；源码/冻结证据仍引用历史原路径的对照表见同文 §2。

### 4.3 执行前的保守方案分类（已被最小保留方案取代）

执行前曾按「9 份保留 / 58 份归档」分类（保留 9 份含直接引用或无日期总纲的文档）。该分类仅作为决策历史保留在提交记录与 H3/H4 评审往来中，不再作为现行口径；任何新的根目录文档增量都受 `docs_root_md_ratchet = 1` 约束。

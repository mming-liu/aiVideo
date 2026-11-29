# O14 正式章门禁刷新（含 O9 场景/道具隔离、BGM 配置收口、motion 字体实测复测）

> 基线 `135c779`（双远端一致），执行解释器 Python 3.14.2，全程**零模型调用**；本包只改代码/测试/文档与两章 Step01 门禁产物，未触碰 Step02a/02b/03/04 正式产物与 `script_result.json`。

## 1. 目标与完成状态

| 模块 | 交付 | 状态 |
|---|---|---|
| S01 场景/道具库画风隔离 | `shared/assets_bank.py` 只读装载 + 画风判据 + registry 过滤 + 消费者接线 + 迁移扫描候选 | 完成 |
| S02 BGM 进 `env_guard` | `_check_bgm` 五类规则 + step04 必核键 + 回归 | 完成 |
| S03 `motion_*` 字体拷贝 | 单跑实测 nlink + 重复文件按 inode 去重 + conftest 结论修正 | 完成（结论修正：字体已是硬链接，表观体积非真实占用） |
| S04 O14 正式章门禁刷新 | chapter_001/002 四份门禁重签（工具同时刷新快照与发布台账） | 完成 |

## 2. S01 场景/道具库画风隔离

- **装载边界**：`SceneAssetsBank.load(read_only=...)` / `PropAssetsBank.load(read_only=...)` 复用角色库 `_bank_load`：只读不建目录、缺失返回空库 + `load_state="missing"`、损坏/非法结构抛 `BankLoadError`；默认写路径保持历史容错与建目录语义。
- **条目标记**：新建场景/道具条目在 `register_scene` / `register_prop` 时盖 `video_style`（当前 `VIDEO_STYLE`）+ `asset_contract_version=2`；**历史条目一律不回填**（缺标记 ⇒ `legacy_unstamped`）。
- **判据复用**：`resolve_scene()` / `resolve_prop()` 复用 `shared.character_bank.resolve_style_state()` 与 `style_strict()`；`style_mismatch` / `legacy_unstamped` 默认拒收，`ASSET_STYLE_STRICT=0` 降级放行但返回 `strict=False` 与原因；`style_unknown` / 合同版本过高 / 结构非法任何开关都不放行。
- **注入面收口**：`get_all_assets_as_registry(*, style=...)` 只返回可复用条目；`step02_video_gen/prompt_builder.py`（场景/道具 registry 与 r2v 场景/道具参考图收集）与 `shared/vimax_bridge.py` 道具参考图收集均加同一判据；`step02a_frame_gen/main.py` 预检改只读装载。`step01_script_gen/asset_extractor.py` 只取文本描述，不加画风门槛（不改变提取语义）。
- **迁移候选**：`tools/migrate_asset_style.py --scan-scene-prop --global-dir <book>/global --target-style gufeng [--out x.json]` 只读扫描并输出 `scene_prop_style_scan/1` 候选（当前标记/判定/是否有图/建议标记），**不写正式库**。
- **正式库现状（只读扫描，2026-11-29）**：`output/锦衣夜行/global` 的 2 个场景 + 6 个道具全部为 `legacy_unstamped`（场景 `照月湾荷塘` 有图；道具 `油纸伞`/`酒壶` 有图），候选报告见 `.tmp/o14_scene_prop_scan.json`。写入正式库仍需按 S10 §7 人工逐资产声明来源与操作者；未迁移期间这些资产不会进入 prompt（隔离生效，属预期）。
- **回归**：`tests/shared/test_scene_prop_style_isolation.py`（10 项：只读装载、损坏、legacy/mismatch/unknown、`STRICT=0`、新条目盖章不回填、扫描只读）；`tests/tools/test_migrate_asset_style.py` 增加 CLI 扫描用例。

## 3. S02 BGM 配置收口（`shared/env_guard.py`）

新增 `_check_bgm(env)` 并注册到 `_CHECKS`（仅 `step04` 阶段）：

| 错误码 | 级别 | 判据 |
|---|---|---|
| `BGM_ENABLED_WITHOUT_PATH` | error | `MERGE_BGM_ENABLED=1` 且路径为空 |
| `BGM_GAIN_ORDER` | error | `DUCK_GAIN_DB > BASE_GAIN_DB` |
| `BGM_INVALID_NUMERIC` | error | 非有限数字；四类时长键为负（增益为 dB，允许负值） |
| `BGM_PATH_MISSING` | warning | 开启且路径文件不存在 |
| `BGM_DISABLED_WITH_PATH` | warning | 关闭但配置了路径 |

`tools/print_effective_config.py` 的 step04 必核键补齐 `MERGE_BGM_*`（含增益与三类时长）。默认 `MERGE_BGM_ENABLED=0` 不变；渲染期仍由 `BgmConfig.validate(require_file=True)` 硬失败。回归：`tests/shared/test_env_guard_consistency.py` 新增 7 项（含阶段作用域）。

## 4. S03 `motion_*` 字体拷贝实测复测

单跑 `tests/enhancements/test_motion_revise.py`（18 passed，隔离 TMP/TEMP）后实测：

| 指标 | 实测 |
|---|---|
| `motion_revise_<pid>` 表观字节 | `1,443,171,291` |
| 唯一 inode 字节 | `45,165,203` |
| 字体 | `NotoSerifSC-VF.ttf` nlink=35、`NotoSansSC-VF.ttf` nlink=34 |
| 文件/唯一 inode | 1,599 文件 / 1,534 个 inode |

**结论修正**：字体已由 `tests/enhancements/build_fixtures.py:_link_or_copy()` 与 `tools/motion_lab.py:_freeze_assets()` 硬链接到 `%TEMP%/aivideo_asset_cache` 的一次性缓存（跨盘才回退复制），「每 attempt 一份 24 MB 字体」已不成立；1.44 GB 是硬链接的表观体积，真实占用约 45 MB。`tests/conftest.py` 的旧结论已更正。

**根治误报**：`tools/workspace_size_audit.py` 的 `duplicate_large_files` 改为按 `(st_dev, st_ino)` 去重——硬链接不再算重复副本；`tests/tools/test_workspace_hygiene.py` 增加硬链接回归。当前主工作区该检查 `ok=true`（`count=0`）。

## 5. S04 O14 正式章门禁刷新

- **范围**：`output/锦衣夜行/part_01_杀青州/chapter_001`、`chapter_002`。
- **备份与基线**：`.tmp/o14_backup_20261129_115314/`（8 份门禁 + `backup_manifest.json` + `protection_before.json`/`protection_after.json`）。刷新前保护快照：**607 文件 / 324,994,895 B**（`snapshot_sha256=052cc29f0f7413de22d3eb7b60cbfbd8e978059a12bc54030c28877767b84a22`）。
- **dry-run 对照 S10 候选**：两章的 `step01_quality.json` 与 `.tmp/offline-closure-r1/S10/refresh_candidate_chapter_00{1,2}.json` **逐字节相同**；`step01_audit.json` / `step01_commit.json` / `step01_adoption.json` 仅 `reverified_at`/`at` 时间戳与由其派生的 sha1/`formal_sha256` 不同，无实质差异。
- **执行**：`python tools/production_context.py --receipt <章节>/step01_adoption.json --expect-chapter N --refresh-gate`，两章均 `rc=0`，`model_sends=0`，写入 `step01_quality.json` / `step01_audit.json` / `step01_commit.json` / `step01_adoption.json`（工具同时刷新 `snapshots/step01_previous.zip` 与 `step01_publish_journal.json`）。
- **复核**：

| 项 | chapter_001 | chapter_002 |
|---|---|---|
| `step01_commit.rule_source_fingerprint` | `4fba3d45a6851f41` | `4fba3d45a6851f41` |
| `step01_commit.prompt_source_fingerprint` | `a0f207f8297d88a7`（沿用原审计，非规则指纹） | `a0f207f8297d88a7` |
| `step01_audit.status` | `ok` | `ok` |
| `step01_quality.status / blocking` | `PASS` / `false` | `PASS` / `false` |
| `step01_adoption.status` | `adopted_and_verified` | `adopted_and_verified` |
| `script_result.json` | 未变（sha1 `50b2047a…`） | 未变（sha1 `74c943df…`） |

- **变更面**：两章合计 **12 个文件**（每章 4 份门禁 + `snapshots/step01_previous.zip` + `step01_publish_journal.json`），无新增/删除；刷新后保护快照 **607 文件 / 324,994,909 B**（`snapshot_sha256=66ebc17e…`），`IntegrityGuard.verify` 报 `changed=12`、`added=[]`、`removed=[]`。
- **回滚**：`.tmp/o14_backup_20261129_115314/chapter_00N/` 原位覆盖即可（`backup_manifest.json` 含逐文件 sha256）。

## 6. 验证与证据

- `tools/ruff_gate.py`：`rc=0`（`F401: 189, F811: 12`）。
- `tools/workspace_size_audit.py hygiene --json`：`ok=true`（`tools 55/55`、`docs 1/1`、散落/临时/文档链接全绿）。
- `tools/workspace_size_audit.py thresholds --json`：`duplicate_large_files ok=true (count=0)`、`core_code_size ok=true`；仍红仅 `tmp_stale_dirs`（51 个 `.tmp/codex_*` ACL 拒绝空目录，需管理员，见 `docs/repo-hygiene/README.md` §3.1）。
- `tools/run_tests_grouped.py --fast`：189 passed。
- 受影响套件：`tests/shared`、`tests/tools`、`tests/step02_video_gen`、`tests/step02a_frame_gen`、`tests/step04_merge/test_bgm_ducking.py` 全绿。
- 全量 8 组（离线、零模型；`step04` 组因合并运行时子进程假死，拆成 `step04_merge` 与 `enhancements` 单独跑）：

| 组 | 结果 |
|---|---|
| step01 | 3,495 passed / 175 skipped，0 failed |
| shared | 1,348 / 1 skipped，0 failed |
| step02a | 218 / 4 skipped，0 failed |
| step02b | 205 / 4 skipped，0 failed |
| step03 | 124，0 failed |
| step04_merge | 105 / 2 skipped，0 failed |
| enhancements | 331，0 failed |
| tools_text_integration | 421 / 1 skipped，0 failed |
| rest | 53，0 failed |

合计 **6,299 passed / 0 failed**（跳过项为外部语料、正式稿缺失等显式声明项）。
- 门禁：`workspace_size_audit.py gates` 的 `hygiene/ruff/duplicate_large_files/core_code_size` 全绿；仍红仅 `tmp_stale_dirs`（51 个 ACL 拒绝空目录，需管理员）。
- 指纹：`RULE_SOURCE_FINGERPRINT=4fba3d45a6851f41`（未变）；`PROMPT_SOURCE_FINGERPRINT=d4b00c5de503ec5a`（仅诊断字段；门禁 commit 内保留原审计值，属历史字段语义）。

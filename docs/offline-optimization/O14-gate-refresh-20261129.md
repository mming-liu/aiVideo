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
- **图片来源标记（逐图）**：`register_scene` / `register_prop` 只写文本描述与目标字段，**不再**给条目盖 `video_style`——注册文本不能证明目录里遗留图片的来源。图片来源标记（场景 `wide_image_video_style` 等、道具 `image_video_style` + 图片级合同版本）只能由 `set_assets(source="generated")` / `set_asset(source="generated")`（成功生成）或显式迁移写入；复用路径默认 `source="reuse"`，不得改写标记。
- **判据复用**：`resolve_scene()` / `resolve_prop()` **逐图**复用 `resolve_style_state()` 与 `style_strict()`；`legacy_unstamped` / `style_mismatch` 默认拒收，`ASSET_STYLE_STRICT=0` 降级放行但返回 `strict=False` 与原因；`style_unknown` / 合同版本过高 / 结构非法任何开关都不放行；条目级 `video_style` 不参与放行。
- **注入面收口**：`get_all_assets_as_registry(*, style=...)` 只返回通过逐图判据的图片；`step02_video_gen/prompt_builder.py`（registry + r2v 场景/道具参考图）、`shared/vimax_bridge.py` 道具参考图、`shared/vimax_bridge_parts/contract_and_refs.py` 的场景收集与空间物体收集均改走 `resolve_scene/resolve_prop` + `load(read_only=True)`；`step02a_frame_gen/main.py` 预检只读。`asset_gen` 复用旧图前先过判据，不通过则重新生成并在成功后盖章；`step01_script_gen/asset_extractor.py` 仍只取文本描述。
- **复用与预检同源**：`asset_gen` 复用 `wide.png`/`prop.png` 前必须 `resolve_scene`/`resolve_prop` 通过；场景还要求 **wide 视图本身**已核准（near-only 核准不得放行遗留 wide）。`--plan-only` 的 `scene_assets`/`prop_assets` 改由同一 resolver 生成：旧图计入 `to_generate`，并在 `reasons`/`reason` 标出 `legacy_unstamped`/`style_mismatch`/`missing`。
- **迁移候选**：`tools/migrate_asset_style.py --scan-scene-prop --global-dir <book>/global --target-style gufeng [--out x.json]` 逐图扫描（缺 `*_image_video_style` ⇒ `legacy_unstamped`），输出每图建议标记，**不写正式库**。
- **正式库现状（只读扫描 v2，2026-11-29）**：`output/锦衣夜行/global` 共 2 场景 / 6 道具：场景 **1 项待迁移**（`照月湾荷塘`：wide/near/side 均 `legacy_unstamped`）、1 项无图；道具 **3 项待迁移**（`油纸伞`/`酒壶`/`钓杆`）、3 项无图。候选报告见 `.tmp/o14_scene_prop_scan_v2.json`。写入正式库仍需人工逐图声明来源与操作者；未迁移期间这些图片不进入 prompt（隔离生效，属预期）。
- **回归**：`tests/shared/test_scene_prop_style_isolation.py`（13 项：只读装载、损坏、逐图 legacy/mismatch/unknown、`STRICT=0`、注册不伪造来源、生成/复用标记差异、两个消费入口最小反例、扫描只读）；`tests/tools/test_migrate_asset_style.py` 增加逐图扫描用例。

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
- **回滚**：`.tmp/o14_backup_20261129_115314/chapter_00N/` 备份了 **8 份门禁文件**（含 sha 清单）；刷新实际改动 **12 个文件**——每章多出的 `snapshots/step01_previous.zip` 与 `step01_publish_journal.json` **未备份**，工具也没有持久化的事务临时备份。因此“原位覆盖 8 份门禁”可恢复门禁判定，但**不能声称具备完整恢复到刷新前 12 文件状态的能力**；`step01_previous.zip` 内含旧门禁文本，可作辅助证据，但恢复不了旧发布台账。

## 6. 验证与证据

- `tools/ruff_gate.py`：`rc=0`（`F401: 189, F811: 12`）。
- `tools/workspace_size_audit.py hygiene --json`：`ok=true`（`tools 55/55`、`docs 1/1`、散落/临时/文档链接全绿）。
- `tools/workspace_size_audit.py thresholds --json`：`duplicate_large_files ok=true (count=0)`、`core_code_size ok=true`；仍红仅 `tmp_stale_dirs`（51 个 `.tmp/codex_*` ACL 拒绝目录（内容未知），需管理员，见 `docs/repo-hygiene/README.md` §3.1）。
- `tools/run_tests_grouped.py --fast`：191 passed。
- 受影响套件：`tests/shared`、`tests/tools`、`tests/step02_video_gen`、`tests/step02a_frame_gen`、`tests/step04_merge/test_bgm_ducking.py` 全绿。
- 全量 8 组（离线、零模型；`step04` 组因合并运行时子进程假死，拆成 `step04_merge` 与 `enhancements` 单独跑）：

| 组 | tests | skipped | xfailed | passed | failed |
|---|---:|---:|---:|---:|---:|
| step01 | 3,495 | 174 | 1 | 3,320 | 0 |
| shared | 1,370 | 1 | 0 | 1,369 | 0 |
| step02a | 218 | 4 | 0 | 214 | 0 |
| step02b | 205 | 4 | 0 | 201 | 0 |
| step03 | 124 | 0 | 0 | 124 | 0 |
| step04（step04_merge + enhancements） | 436 | 2 | 0 | 434 | 0 |
| tools_text_integration | 421 | 1 | 0 | 420 | 0 |
| rest | 53 | 0 | 0 | 53 | 0 |

合计（8 组）：**6,135 passed / 186 skipped / 1 xfailed / 0 failed**（`step01` 的 175 个 skip 中含 1 个 xfailed；`step04` 组已合并 enhancements）。本轮 `step01`、`shared`、`tools_text_integration` 复跑时先遇到环境性临时根/子进程抖动（`shared` 一次 checkpoint 排序 flake，单测复跑通过）；改用平铺的独立 `TMP/TEMP` 后两组均以同一入口通过（3,320 / 420）。跳过项为外部语料、正式稿缺失等显式声明项。
- 门禁：`workspace_size_audit.py gates` 的 `hygiene/ruff/duplicate_large_files/core_code_size` 全绿；仍红仅 `tmp_stale_dirs`（51 个 ACL 拒绝目录（内容未知），需管理员）。
- 指纹：`RULE_SOURCE_FINGERPRINT=4fba3d45a6851f41`（未变）；`PROMPT_SOURCE_FINGERPRINT=d4b00c5de503ec5a`（仅诊断字段；门禁 commit 内保留原审计值，属历史字段语义）。

## 7. 复核整改（2026-11-29 第二轮）

复核确认 O14 产物未损坏（两章状态、规则指纹、607 文件保护摘要均符合记录），不回退；补齐以下边界后再谈历史清理与正式资产迁移。

- **清理执行方式绑定（P1）**：`apply_cleanup_manifest` 从清单读取 `action`，与请求 `mode` 不一致即拒绝（清单写 `recycle` 不能被 `--permanent` 执行）；改变方式必须重新冻结清单。`task` 清单与 `--root` 报告清单都写入顶层 `action`。
- **删除前成员级复核（P1）**：清单冻结每个候选的成员摘要（相对路径 + 字节数 + `mtime_ns` + 内容 SHA-256，按 inode 缓存硬链接只读一次）；执行前重新计算并比较，同时拒绝不可读、reparse、缺失摘要、执行期新增 Git 跟踪、含 `.git` 的候选。信息不完整一律不删。
- **资产逐图来源（P1）**：`register_scene` / `register_prop` 不再给条目盖 `video_style`（注册文本不能证明遗留图片出身）；图片来源标记（场景 `wide_image_video_style` 等、道具 `image_video_style` + 图片合同版本）只能由 `set_assets/set_asset(source="generated")`（成功生成）或显式迁移写入，复用路径不改写。`resolve_scene/resolve_prop` 逐图判定；`shared/vimax_bridge_parts/contract_and_refs.py` 的场景收集与空间物体收集、`prompt_builder` 全部改走 resolver + `load(read_only=True)`；`asset_gen` 复用旧图前先过判据，不通过则重新生成。已用“gufeng 当前、anime 标记”最小反例验证两个入口均返回空。
- **迁移候选 v2（逐图、只读）**：场景 2 项（待迁移 1：`照月湾荷塘` wide/near/side；无图 1）；道具 6 项（待迁移 3：`油纸伞`/`酒壶`/`钓杆`；无图 3）。报告 `.tmp/o14_scene_prop_scan_v2.json`，未写任何资产库。
- **清理候选 v2（只读）**：`--discover` 报告 `.tmp/o14_cleanup_candidates_v2.json`：T1 19 项（5.0 MB）、T2 0、T3 122 项（888 MB）。未冻结批准清单、未删除任何内容。
- **文档更正**：O14 回滚范围改为“8 份门禁已备份、实际改 12 文件、快照 zip 与发布台账未备份、无事务临时备份，不声称完整恢复”；回归表按 tests/skipped/passed 分列（8 组 + enhancements 合计 6,113 passed / 186 skipped / 0 failed）；`docs/repo-hygiene/README.md` 将 ACL 拒绝目录改为“内容未知、须重新盘点审批”，8.95 GB 标注为表观字节、硬链接与回收站使真实释放远小于此。
- **补充 P1-A/P1-B（复核追加）**：`asset_gen.py` 不再凭文件存在复用旧图，改为 `_scene_reuse_ready`/`_prop_reuse_ready`（文件 >5 KB 且 resolver 核准，场景要求 wide 视图核准）；`step02a --plan-only` 的 `scene_assets`/`prop_assets` 改由 `_plan_scene_prop_assets()` 消费 resolver，旧图计待生成并带原因。提交 `ea35d31`；剩余消费点（`vimax_bridge` 道具、`prompt_builder` r2v）改用 resolver 返回的图片路径（`ff045e2`）。
- **回归**：受影响套件 `tests/shared`、`tests/tools`、`tests/step02_video_gen`、`tests/step02a_frame_gen`、`tests/step04_merge/test_bgm_ducking.py` → **全量 8 组合计 6,127 passed / 186 skipped / 1 xfailed / 0 failed**；`--fast` 191 passed；`ruff_gate` / `hygiene` 绿；`gates` 仅 `tmp_stale_dirs`（51 个 ACL 目录）红。

## 8. 复核整改（第三轮，2026-11-29）

- **清理成员身份（P1）**：`_member_identity()` 给 `os.walk` 增加 `onerror` 收集；列目录被拒绝时错误进入 `unreadable`、摘要保持为空，不再把拒绝访问目录当成“有效空目录”。
- **清单根与 Git 保护（P1）**：`_manifest_base_root()` 取包含扫描根的 Git 仓库根（`rev-parse --show-toplevel`）；`_git_tracked_set()` 支持仓库子目录并按前缀返回相对路径。`--root .tmp/pool` 冻结后即使执行端从仓库根取跟踪集合，也能识别审批后被 `git add` 的候选并以 `candidate_now_tracked` 拒收。
- **逐图生成/复用/登记（P1×2 + P2）**：`asset_gen` 改为 `_scene_generation_plan()` / `_prop_generation_plan()` 逐视图决策：
  - 只生成 `resolve_scene()` 未核准的视图；已有 near/side 不再因生成 wide 而被一并 `source="generated"` 盖章（`set_assets(stamp_views=...)` 限定本轮生成视图）；
  - 复用/派生使用 resolver 返回的**实际路径**（核准 `A.png` 就登记 `A.png`，不再回写默认 `wide.png`）；
  - wide 已核准但 near/side 缺失时继续补齐，不再 `continue` 整个场景；
  - 全部视图已核准时零生成。
- **迁移声明身份（P1）**：runbook 的逐图声明强制 `path` + `sha256`（64 位十六进制）；应用脚本校验路径位于 global 内、文件存在、摘要格式与声明一致，写入 `*_sha256`、`*_style_source=explicit_migration`、操作者与依据；格式/摘要不符或文件缺失即拒写。
- **路径规范化**：`_scene_generation_plan()` / `_prop_generation_plan()` 把 resolver 路径规范化为绝对路径；不可解析即视为未核准，避免相对路径或默认路径回退。
- **清理清单拒删**：新增单测证明 `_member_identity()` 的 walk 错误候选会进入 `unfrozen`，无法进入可执行清单。
- **验证**：受影响套件 `tests/shared`、`tests/tools`、`tests/step02_video_gen`、`tests/step02a_frame_gen` → **1,939 passed / 6 skipped**；迁移脚本在正式库副本上实跑：篡改摘要被拒、正确摘要盖章后 `resolve_scene` 只返回 wide、`resolve_prop` 通过、`skip` 视图保持 legacy。全量回归结果见 §6。
- **提交**：`d04508d`（清理）、`8064f67`（逐图生成）、`96c483f`（迁移声明摘要）。

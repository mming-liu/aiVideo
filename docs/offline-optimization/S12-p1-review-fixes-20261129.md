# S12 复核 7 条问题修复（2026-11-29）

> 对象：`702ddf6` 复核指出的 3 处边界问题，以及随后全量深扫补充的 4 处问题
> （1 P1 / 2 P2 / 1 P3）。均为真实缺陷，按最小修法修复并补最小反例单测；
> 零真实模型调用、正式 `output/` 零写入、指纹不变。

## 1. Bank 已核准路径被旧派生注册表覆盖

**位置**：`shared/vimax_bridge.py` `resolve_character_portrait_assets()`

**原行为**：Bank `resolve_portraits()` 放行后，合并循环先取旧
`character_portraits_registry.json` 的 `existing`；只有旧记录缺 `path` 时才用
Bank 的 `rec`。旧注册表因此可以用上一版画风的路径顶掉 Bank 已核准的新路径，
并被补上 Bank 的 `video_style`/`asset_contract_version` 标签。

**修复**：Bank 放行后 `item = dict(rec)`，`path`/`video_style`/
`asset_contract_version` 以 Bank 为唯一权威；旧注册表只允许补
`description`/`note`/`caption`/`label` 这类非路径、非身份元数据。

**反例单测**：`tests/step02a_frame_gen/test_portrait_style_guard.py::
test_bank_approved_path_wins_over_stale_registry_path`
——Bank 古风 `base.png` + 旧注册表动漫 `old.png`，断言
`selected_path`/`resolved_views` 均为 Bank 路径。

## 2. 未知版本 schema 被当成无版本旧格式放行

**位置**：`tools/voice_unit_report.py` `load_report_plan()`

**原行为**：`is_legacy = payload.get("schema") != SCHEMA`，任何与当前
`SCHEMA` 不等的非空 schema（v3/未来/拼错）都被判为 legacy，打 WARN 后放行
`outline`，与 S04“只对无版本旧 schema 降级”的承诺相反。

**修复**：`is_legacy` 只认缺失/空白 schema：
`not str(payload.get("schema") or "").strip()`；任何非空 schema 继续抛
`PlanCacheError`。

**反例单测**：`tests/tools/test_voice_unit_report_plan.py::
test_load_report_plan_rejects_unknown_schema_instead_of_downgrading`
——`step01.plan_cache.v99` / `v3` / `v2-typo` 都必须抛错。

## 3. 直跑 `step04_merge/main.py` 时 parts 与 CLI 状态分裂

**位置**：`step04_merge/main.py` 入口；`step04_merge/parts/*` 的 `_pv()`

**根因**：`python step04_merge/main.py` 只把文件注册为 `__main__`，没有
`sys.modules["step04_merge.main"]`。parts 在调用点
`importlib.import_module("step04_merge.main")` 读取 `_logger`/`_AUDIO_MODE`
等运行状态，会把主文件二次导入为独立模块对象，候选 logger 与运行状态分裂。

**修复**：在 `if __name__ == "__main__":` 块内、`parse_bootstrap()` 之后、
任何 `parts` 导入之前登记：
`sys.modules.setdefault("step04_merge.main", sys.modules[__name__])`。

**反例单测**：`tests/step04_merge/test_main_script_alias.py`
——子进程按 `__main__` 执行入口头部（去掉真正跑合并的尾块），断言
`importlib.import_module("step04_merge.main") is sys.modules["__main__"]`。

## 4. `filter_portrait_registry` 同源路径覆盖与拒收漏项

**位置**：`shared/character_bank.py` `filter_portrait_registry()`

**原行为**：`resolved["ok"]` 时 `effective = {旧注册表里且在 Bank 放行集内的视图}
or dict(bank_views)`，旧注册表同名视图的 `path` 仍会覆盖 Bank 已核准路径；且只拦
`style_mismatch`/`legacy_unstamped`，`style_unknown`、非法字段、合同版本不支持等
not-ok 原因会继续进入逐视图过滤。

**修复**：以 `bank_views` 的 `path`/画风/合同版本为权威，旧注册表只补
`description`/`note`/`caption`/`label`；除 `not_found`（未登记，仍走逐视图判据）
外，任何 not-ok 原因整条剔除。

**反例单测**：`tests/shared/test_bank_read_only_load.py::
test_filter_portrait_registry_uses_bank_path_over_registry` 与
`test_filter_portrait_registry_rejects_every_non_not_found_bank_reason`。

## 5. StyleBank 损坏/画风未知被伪装成“锚点图片缺失”

**位置**：`step02a_frame_gen/execution_plan.py` `check_pre_shot_asset_gate()`

**原行为**：`_style_rejected` 只认 `style_mismatch`/`legacy_unstamped`；
`bank_invalid_json`、`style_unknown`、合同版本不支持等都会被归成
`style_anchor_missing` 并提示“style_anchor.png 缺失”；StyleBank 的
`BankLoadError` 也只产生 warn，预检仍可 `ok`。

**修复**：除 `not_found` 外所有锚点拒收原因走 `style_anchor_rejected`；
StyleBank 的 `BankLoadError` 显式产出 `asset_bank_load_error` 并使预检 `blocked`。

**反例单测**：`tests/step02a_frame_gen/test_portrait_style_guard.py::
test_precheck_blocks_on_corrupt_style_bank` 与
`test_precheck_reports_style_unknown_as_rejection_not_missing`。

## 6. 显式登记的锚点失效时静默回退默认同名文件

**位置**：`shared/character_bank.py` `StyleBank.get_anchor_for_style()`

**原行为**：`style_anchor_image` 已配置但文件不存在时，回退到同目录
`style_anchor.png`，并套用 `style_bank.json` 的 `video_style` 标签放行——可能把
残留旧图当新画风锚点。

**修复**：显式配置存在但文件不存在时返回 `anchor_file_missing`，不再回退默认文件；
只有从未配置 `style_anchor_image` 时才允许默认同目录文件。

**反例单测**：`tests/shared/test_bank_read_only_load.py::
test_explicit_missing_anchor_does_not_fall_back_to_default`。

## 7. 拆分子模块的 `from __future__` 机械缺陷

**位置**：`step02_video_gen/parts/frozen.py`；
`step01_script_gen/orchestrator/outline_structure.py`/`outline_ops.py`/
`outline_feedback.py`

**原行为**：frozen.py 的 future import 被写进模块 docstring（实际不生效）；
三个 outline helper 重复写了两行。

**修复**：future import 移到 docstring 之后且仅保留一行。

**守卫**：`tests/tools/test_workspace_hygiene.py::
test_split_modules_future_imports_are_effective` 扫描全部拆分子模块，要求 future
import 位于 docstring 之后且最多一行；四个曾出问题的模块必须存在。

## 8. 验证

- 受影响套件：`tests/shared` 1,330 passed / 1 skipped；
  `tests/step02a_frame_gen` + `tests/step02b_video_gen` + `tests/step02_video_gen`
  + orchestrator guards 425 passed / 8 skipped；新增反例/守卫单测全部通过。
- 整包分组回归：**6,281 收集 / 6,094 passed / 0 failed / 0 error / 187 skipped**，
  八组全部 `rc=0`（`.tmp/offline-closure-r1/S13/junit/`）。新增反例/守卫单测全部通过。
- `ruff_gate`：PASS（F401 189 / F811 12 / F821 0）；`workspace_size_audit
  --check-hygiene`：ok。
- `RULE_SOURCE_FINGERPRINT`：`4fba3d45a6851f41`（不变）；
  `PROMPT_SOURCE_FINGERPRINT`：`6ef3ebdb49d4e0ce` → **`d4b00c5de503ec5a`**
  （P3 删除 orchestrator 辅助模块里重复的 `from __future__` 行，提示指纹按设计
  覆盖新源码；该字段为诊断项，不参与门禁/复用判定）。
- 正式 `output/锦衣夜行/`：656 文件 / 401,740,834 字节，未写入。

# S12 复核三条 P1 修复（2026-11-29）

> 对象：`702ddf6` 复核指出的三处边界问题。均为真实缺陷，按最小修法修复并补
> 最小反例单测；零真实模型调用、正式 `output/` 零写入、指纹不变。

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

## 4. 验证

- 受影响套件：`tests/step02a_frame_gen` + `tests/step04_merge` +
  `tests/tools/test_voice_unit_report_plan.py`：321 passed / 6 skipped。
- 整包分组回归：**6,264 收集 / 6,079 passed / 0 failed / 0 error / 185 skipped**，
  八组全部 `rc=0`（`.tmp/offline-closure-r1/S12c/junit/`）。新增 5 个反例用例。
- `ruff_gate`：PASS（F401 189 / F811 12 / F821 0）。
- `RULE_SOURCE_FINGERPRINT`：`4fba3d45a6851f41`（不变）；
  `PROMPT_SOURCE_FINGERPRINT`：`6ef3ebdb49d4e0ce`（不变）。
- 正式 `output/锦衣夜行/`：656 文件 / 401,740,834 字节，未写入。

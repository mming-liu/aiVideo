# WS4 清退挂账清单（2026-12-10）

> 目的：登记 Batch 3A 验收通过后**暂不处理**的零引用项与挂起项，
> 触发条件为「执行者 A 把主线合并回 master」之后，下一轮统一清扫再动。
> 记账人：执行者 B（WorkBuddy 会话）。本轮 Batch 3A 已交付，收工。

## 一、已交付基线

- 分支 `refactor/ws4-batch3-dead-path-cleanup`，执行者 B 提交：
  - `af105cf` — 清退 `plan_revision.delta.v1` 死路径（Batch 3A 主提交，13 文件 +22/−6391）
  - `d513882` — 清退 e07 对已删 `DELTA_FORBIDDEN_KEYS` 的永真占位断言（−3 行）
- 期间执行者 A 在同一分支叠加 `deab2e0`（WP1+WP2）、`4f3f568`（WP3），归属 A。
- 验收：2026-12-10 用户确认通过。

## 二、零引用项（记账，本轮不删）

| 项 | 位置 | 2026-12-10 复验现状 |
|---|---|---|
| `entity_identity` | `shared/presentation_contract.py` | 生产与测试零调用；`step02_video_gen/reroll_decision.py:33` 的命中是 reroll 字段名单里的**字符串字面量**，非函数调用 |
| `normalize_entity_identity` | `shared/presentation_contract.py` | 同上，零调用 |
| `shared/revision_request_evidence.py` | 整文件 33 行 | 全仓（py/md/toml，排除 output/.dsh/archive）零引用 |

处置：等 A 主线合并后，与 Batch 3B 扫荡一并做**全量复扫再删**；删除前须按符号全集
（含 `DELTA_FORBIDDEN_KEYS` 式漏网教训）重新 grep，不按旧名单。

## 三、Batch 4 挂起项（本轮严禁动，保持原样）

| 项 | 位置 | 2026-12-10 复验现状 |
|---|---|---|
| `legacy_rules.py` | `shared/image_qc_parts/legacy_rules.py` | **当前有活跃引用**：`shared/image_qc.py:113` facade import（含 `# noqa: F401`）+ `tests/shared/test_image_qc_false_positives.py` 直接调用多个内部函数。裸删会断 facade 契约与测试 |
| `_legacy_space_object_refs` | `shared/vimax_bridge_parts/contract_and_refs.py:929`（定义） | 当前在 `contract_and_refs.py:916` 有 1 个活跃调用点。删除须连同调用分支一起处理，且涉及 `shared/vimax_bridge.py`（**执行者 A 锁定文件**） |

处置：前提在 A 的 WP 主线（image_qc/vimax 重构）合并就绪后，按其合并后的
facade/调用形态再做清退；A 推进期间这些文件一律锁定不碰。

## 四、本轮遗留的已知残余（如实留档，不属本轮责任）

- docs/ 下 4 个带日期历史交付记录共 7 处 delta 协议记述性命中
  （`docs/step01-layered-execution/` ×3 + `docs/dsh-handoff/m07_two_chapter_run_20261122.md`）：
  叙述已发生事实，不改写；后续如清退按治理规范归档 `docs/archive/` 并登记索引。
- 主树门禁现存 `output_layout` 4 项（output/ 生产运行残留，属 T3 人工裁决）
  与执行者 A 活跃 scratch（`.tmp/scratch/wp0–wp3`，其回合结束自清）。
- 环境注意：本沙箱会把 pytest 子进程 git 命令参数落盘成 cwd 下的文件
  （实测 `init`/`-q`/`t@example.com`/`merged`/`--show-toplevel` 等），
  audit_subprocess/integration 等重度 git/临时目录测试在沙箱内假失败，
  归因前先排查此类干扰物。

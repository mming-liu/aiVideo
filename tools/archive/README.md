# tools/archive

已完成工作包的一次性脚本。只供查口径，**不保证还能运行**：多数脚本按
`Path(__file__).parent.parent` 定位仓库根，移到本目录后根目录会偏一层。
确需重跑时，用 `git show <提交>:tools/<文件名>` 取回原位置的版本。

历史文档里写的仍是原路径 `tools/<文件名>`。文档是当时的运行记录，保持原样，
路径对照见下表。

## 2026-11-21 精简包 S03

分类规则：只被历史文档引用、不被代码、测试或规则文件（AGENTS / CLAUDE / README）
引用的脚本移到这里；任何地方都没有引用的脚本直接删除（git 历史可取回）。
分类表见 [docs/archive/tools-inventory-20261121.md](../../docs/archive/tools-inventory-20261121.md)。

| 原路径 | 现路径 | 用途（来自引用文档） |
|---|---|---|
| `tools/build_m02_u6_candidate.py` | 已删除（2026-11-23，见下） | M02 U6 冻结候选构造 |
| `tools/build_m03_issue_status.py` | `tools/archive/build_m03_issue_status.py` | M03 问题台账状态 |
| `tools/build_s03_identity_shadow_diff.py` | `tools/archive/build_s03_identity_shadow_diff.py` | S03 身份影子比对 |
| `tools/build_s06_decision_samples.py` | `tools/archive/build_s06_decision_samples.py` | S06 G1/G2/G6 裁决样本 |
| `tools/build_s06_g3_isolated_diff.py` | `tools/archive/build_s06_g3_isolated_diff.py` | S06 G3 隔离请求差异 |
| `tools/build_s06_g7_samples.py` | `tools/archive/build_s06_g7_samples.py` | S06 G7 裁决样本 |

更早归档的 `apply_738fa_audit_patch.py`、`apply_final_audit_patch.py` 不在本表。

## 2026-11-23 作品内容清理

`build_m02_u6_candidate.py`、`apply_738fa_audit_patch.py`、`apply_final_audit_patch.py` 三个一次性
脚本写死了测试小说的人名、台词和输出路径，已删除。取回：

    git show f952bab2:tools/archive/build_m02_u6_candidate.py
    git show f952bab2:tools/archive/apply_738fa_audit_patch.py
    git show f952bab2:tools/archive/apply_final_audit_patch.py

## 2026-11-29 H2 工具收敛归档

经全仓代码、测试、`tests_local/` 与规则文件引用盘点，确认仅在历史文档中引用、无任何代码/测试消费的一次性脚本迁入本目录（受控 `tools/` 顶层 `.py` 57 → 55，同步更新 `tools/ruff_baseline.json`）：

| 原路径 | 现路径 | 用途（来自引用文档） |
|---|---|---|
| `tools/build_s08_report.py` | `tools/archive/build_s08_report.py` | S08 离线收益评阅产物一次性生成 |
| `tools/frame_source_table.py` | `tools/archive/frame_source_table.py` | S02–S06 帧资产来源一次性制表 |


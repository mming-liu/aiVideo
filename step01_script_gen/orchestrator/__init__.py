# -*- coding: utf-8 -*-
"""step01_script_gen.orchestrator —— Step 01 编排实现（2026-11-19 自 main.py 按职责拆出）.

入口仍是 `step01_script_gen/main.py`。**不要**绕过它直接导入本包的子模块：
`runtime` 在导入期计算章节目录、日志与运行上下文，必须在 `main.py` 的
运行范围 bootstrap（`--chapter/--book/--book-name`）之后才能导入。

本文件刻意不导入任何子模块。
"""

#: 子模块的依赖顺序（每个模块只依赖排在它前面的模块；tools/split_step01_main.py 与
#: tests 的静态守卫共用这份顺序）。
MODULE_ORDER = (
    "runtime", "scoring", "regen", "repair_apply", "final_audit", "repair_accept",
    "finalize", "repair_targets",
    # R4-2.5（2026-12-06）：repair_round 的提示词拼装/回滚记账辅助，先于 repair_round
    "repair_prompt", "repair_feedback", "repair_round", "persist", "blocked_ledger",
    "generation", "local_contract_repair", "commit", "best_guard",
)

#: `outline.py` 的辅助模块（2026-11-28 S09）：不导入本包任何模块，也不进入
#: `MODULE_ORDER`（不由 `tools/split_step01_main.py` 生成）；只允许 outline.py 导入。
#: Phase 2（2026-12-07）：`outline_ops` / `outline_feedback` 随旧重规划分支退役。
OUTLINE_HELPERS = ("outline_structure",)

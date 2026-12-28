# -*- coding: utf-8 -*-
"""step01_script_gen.outline —— 规划层门面（Phase 2 收拢）.

Phase 2（2026-12-07）：规划主线收敛为**单一** `lightweight_plan` 生成 + 确定性验收。
本模块只保留生产链路仍消费的小件：

- 结果骨架 / 失败收口：`_outline_result_skeleton` / `_fail`（`concurrent_extract`、
  `lightweight_plan` 消费）；
- 规划请求的系统提示与强制重跑开关：`_OUTLINE_SYSTEM_PROMPT` / `FORCE_REPLAN_ENV`；
- 修订轮留档写入器：`round_archive_writer`（`lightweight_plan` 消费）；
- 结构校验 / 计划验收 / 锚点渲染 / 呈现模式：直接转发
  `orchestrator.outline_structure` 的**唯一实现**（不复制第二份）。

已退役（不得重新引入）：`outline_parts/` 的旧生成入口、重规划/修订分支、
`content_verify` 内容核验链、`unified_plan` 外壳。`plan_verification` 记录不再产生、
不再参与验收；规划层只做确定性校验，语义覆盖核查统一留给终审。

`_pv`/`_pc` 中介名语义保留：`outline_structure` 在调用点经本门面取函数，
测试对 `step01_script_gen.outline.X` 的打桩仍然生效。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from _text_gen import create_service  # noqa: F401 —— 通道工厂（工具/拆镜判官按门面 patch）

from .orchestrator.outline_structure import (  # noqa: F401
    PRESENTATION_MODE_ENV,
    _POSITIONAL_FIELDS,
    _POSITIONAL_NAMES,
    _SENTENCE_RE,
    _brief_value,
    _outline_max_tokens,
    _parse_outline_json,
    _render_outline_anchor,
    _validate_outline,
    _voice_carrier_truncation_records,
    outline_structure_problems,
    outline_to_anchor,
    plan_acceptance_problems,
    presentation_mode,
)

#: 规划请求的系统提示（"只输出纯 JSON" = 硬门①的提示侧）。
_OUTLINE_SYSTEM_PROMPT = "你是短视频编剧，擅长从小说章节提炼叙事大纲，供分镜参考。只输出纯JSON。"
#: 强制重跑规划重选的开关名；重选分支已退役，保留常量供诊断文案引用。
FORCE_REPLAN_ENV = "STEP01_FORCE_REPLAN"


def _outline_result_skeleton(source: str = "initial") -> dict:
    """结构化大纲结果的**空骨架**：每个键**永远都在**，缺省即"没成".

    下游只按这些键读（`executable` / `source` / `plan` / `acceptance` / `revision` /
    `failure` / `cache`），不猜内部结构，也不靠 `plan is not None` 判断能不能下发。
    """
    return {
        "executable": False,
        "source": source,
        "plan": None,
        "acceptance": {"problems": [], "codes": [], "residual_class": "none",
                       "verdict": "blocked"},
        "revision": {"stop_reason": "", "problems": [], "residual_class": "none",
                     "calls": 0, "rounds": 0, "history": [],
                     "deadline_exhausted": False, "plan_level_conclusion": False,
                     "rejections": [], "quota_exhausted": False},
        "failure": {"code": "", "detail": "", "source": source},
        "cache": {"hit": False, "written": False, "write_error": None,
                  "backup": None, "backup_error": None, "key": None},
    }


def _fail(res: dict, code: str, detail: str, problems=None, attempts=None,
          budget=None) -> dict:
    """结构化失败：`failure` 与 `revision.stop_reason` **同一键位**给同一个码.

    早停在调用/解析/结构这一层时控制器根本没跑——这里**仍然**把码写进
    `revision.stop_reason`：下游读"为什么停"只有一处口径，细节与来源由 `failure` 给。
    """
    _f = {"code": str(code), "detail": str(detail), "source": res["source"]}
    if problems:
        _f["problems"] = [x for x in problems]
    if attempts:
        _f["attempts"] = list(attempts)
    res["failure"] = _f
    # 失败结果必须显式不可执行：缓存/内层入口可能已经把 executable 置 True，
    # 只写 failure 会让消费方按 executable 继续下发（S29 实测）。
    res["executable"] = False
    res["revision"]["stop_reason"] = str(code)
    if str(code) == "deadline_exhausted":
        res["revision"]["deadline_exhausted"] = True
    if budget is not None:
        res["revision"]["calls"] = int(getattr(budget, "calls_used", 0) or 0)
        res["revision"]["quota_exhausted"] = bool(getattr(budget, "calls_left", 1) <= 0)
    return res


def round_archive_writer(path=None):
    """规划尝试的**留档写入器**（`<台账目录>/step01_replan_rounds.jsonl`）.

    每轮记录带 `call_id`、输入计划本体与指纹、候选指纹、拒收记录与完整验收结果；
    没设台账路径 ⇒ 返回 `None`（不留档）。
    """
    from shared.call_ledger import ledger_path
    _lp = Path(path) if path else ledger_path()
    if _lp is None:
        return None
    _p = Path(_lp).parent / "step01_replan_rounds.jsonl"

    def _write(rec: dict) -> None:
        _p.parent.mkdir(parents=True, exist_ok=True)
        with open(_p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + chr(10))

    return _write

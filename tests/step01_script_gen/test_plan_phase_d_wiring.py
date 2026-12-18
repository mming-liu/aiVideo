# -*- coding: utf-8 -*-
"""**D 阶段验收矩阵**（工作包 §4 D / §7.7）：首版、缓存、控制器、生成前门用**同一份**上下文.

逐条覆盖 §7.1 的五个缺口：

- G1 修订控制器进生产（首版未通过统一验收 ⇒ 走 `run_plan_revision`，不再是"直接停下"）；
- G2 结构化结果（`executable` / `source` / `plan` / `acceptance` / `revision` / `failure` / `cache`）；
- G3 生成前门接**同一个**绝对截止时刻（`check_plan_before_generation(deadline_monotonic=)`）；
- G4 截止算一次并贯穿并发入口；预提取大纲不再降级成裸计划（失败原因保真到 main）；
- G5 并发层不再把失败吞成 None。

判据只用**真入口**（`generate_outline_result` / `extract_all_concurrent` /
`_stop_if_outline_unavailable`），模型调用由本地桩替代，不发网络请求。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen import outline as o                                    # noqa: E402
from step01_script_gen import plan_feasibility as pf                          # noqa: E402
from tests.verification_helpers import step01_getsource  # noqa: E402

#: 规划额度**单一来源**（2026-11-15 用户批准 4→6；测试不再写字面量 3/4）
_N = 6  # Phase 2：额度单源在 plan_revision.DEFAULT_MAX_CALLS
_LINE = "甲板上有风，帆布猎猎作响。"
_SRC = "开头。%s事件乙。事件丙。" % _LINE


def _legal_plan(**over):
    """**完整验收通过**的计划（夹具；与 C 阶段矩阵同一形状）."""
    p = {"main_events": ["甲", "乙", "丙"], "climax": "丙", "causal_chain": ["甲→乙→丙"],
         "required_facts": ["甲板上有风，帆布猎猎作响｜原文证据：“%s”｜承载：B1/台词1" % _LINE],
         "hook_spoken": [], "hook_carrier": "", "narration_lines": [],
         "dialogue_lines": [_LINE],
         "shot_beats": ["节拍：甲板上有风｜本镜信息目的：推进｜原文依据：“%s”｜载体：台词1" % _LINE,
                        "节拍：乙｜本镜信息目的：推进｜原文依据：“%s”｜载体：画面" % _LINE,
                        "节拍：丙｜本镜信息目的：推进｜原文依据：“%s”｜载体：画面" % _LINE]}
    p.update(over)
    return p


def _broken_plan():
    """承载错位（F1 声明由 B3/台词1 承载，而 B3 是画面节拍）⇒ 统一验收报 `carrier_fact_line_mismatch`."""
    return _legal_plan(required_facts=[
        "甲板上有风，帆布猎猎作响｜原文证据：“%s”｜承载：B3/台词1" % _LINE])


class _Svc:
    """本地服务桩：按顺序回放给定响应（payload 用尽即失败）."""

    def __init__(self, payloads=(), error="stub: 没有更多响应"):
        self.payloads = list(payloads)
        self.error = error
        self.reqs: list = []

    def generate(self, request):
        from _text_gen.models import TextGenerationResult
        self.reqs.append(request)
        if not self.payloads:
            return TextGenerationResult(success=False, error=self.error)
        _p = self.payloads.pop(0)
        if isinstance(_p, str):
            return TextGenerationResult(success=True, text=_p)
        return TextGenerationResult(success=True, text=json.dumps(_p, ensure_ascii=False))


def _patch(monkeypatch, payloads=(), error="stub: 没有更多响应"):
    _svc = _Svc(payloads, error=error)
    monkeypatch.setattr(o, "create_service", lambda *a, **k: _svc)
    # 2026-10（核验协议迁移）：本文件的 `payloads` 只按**规划**调用配量。核验协议演化后
    # 核验也要发请求，若它也走 `create_service` 就会把顺序回放列表耗光 ⇒
    # `核验调用失败：stub: 没有更多响应` → `executable=False` → 缓存不写，成片误红。
    # 经 `generate_outline_result` 的 `verify=` 覆盖缝注入**合法**核验记录
    # （`verification_helpers.legal_record_for`，四轴齐全、身份随 `digest` 绑定）。
    from tests import verification_helpers as _vh
    _gor_orig = o.generate_outline_result

    def _gor_with_verify(*a, **k):
        # 2026-10：原文取**本次调用**传进去的那一份——用模块常量猜会在
        # "本文件传 `_WIDE_NOVEL`、常量里却先命中 `_SRC`"这类情形下把记录
        # 绑到**另一份原文**上 ⇒ `核验记录违约` ⇒ "核验记录无法复核"。
        _novel = (a[0] if a else None) or k.get("novel_text") or _SRC
        k.setdefault("verify",
                     lambda view, digest: _vh.legal_record_for(view, _novel,
                                                              plan_digest=digest))
        return _gor_orig(*a, **k)

    monkeypatch.setattr(o, "generate_outline_result", _gor_with_verify)
    return _svc


def _write_cache(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# D01 首版 → 验收 → 缓存 → 复用
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# D02 缓存分支表（§7.5）
# ---------------------------------------------------------------------------










# ---------------------------------------------------------------------------
# D03 缓存原子写失败
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# D04 同一份截止 + 并发失败保真
# ---------------------------------------------------------------------------






def test_d04_an_unavailable_outline_writes_a_diagnostic_and_stops(tmp_path, monkeypatch):
    """§7.6：main 拿到结构化失败 ⇒ 按 `failure.code` 写诊断并**停止**（不冒充内容结论）."""
    from step01_script_gen import main as _m
    monkeypatch.setattr(_m, "CHAPTER_DIR", tmp_path)
    _res = {"executable": False, "plan": None,
            "failure": {"code": "call_failed", "detail": "RuntimeError: 通道炸了"}}
    with pytest.raises(pf.PlanInfeasibleError) as _e:
        _m._stop_if_outline_unavailable(_res, _SRC, None)
    assert "call_failed" in str(_e.value)
    _d = json.loads((tmp_path / "step01_plan_infeasible.json").read_text(encoding="utf-8"))
    assert _d["verdict"] == "unevaluable" and _d["conclusion"] == "call_failed", _d
    assert "call_failed" in _d["reasons"][0]
    # 有基线 ⇒ 交给**生成前统一入口**（同一份验收链、同一份诊断）
    _res2 = {"executable": False, "plan": _broken_plan(),
             "failure": {"code": "contract_unclosed", "detail": "承载没闭合"}}
    with pytest.raises(pf.PlanContractInvalidError):
        _m._stop_if_outline_unavailable(_res2, _SRC, None)
    assert (tmp_path / "step01_plan_contract_invalid.json").exists()
    # 可执行 ⇒ 什么都不做（不写诊断、不抛）
    _res3 = {"executable": True, "plan": _legal_plan(), "failure": None}
    _m._stop_if_outline_unavailable(_res3, _SRC, None)


def test_d04_the_deadline_is_computed_once_and_checked_before_candidates():
    """§7.4 / D04：`_planning_deadline_at()` 在 main 里**只算一次**；判"能不能下发"在
    **候选生成之前**（⇒ executable=False 时候选生成调用次数为 0）."""
    from step01_script_gen import main as _m
    _src = step01_getsource(_m.main)
    _pre_src = step01_getsource(_m._run_pre_extraction_and_subplan)
    _sel_src = step01_getsource(_m._select_initial_candidate)
    assert _src.count("_planning_deadline_at()") == 1, (
        "同一次运行只许算一次绝对截止时刻（各处不得重算 now+cap）")
    assert _src.count("_deadline_monotonic = _planning_deadline_at()") == 1
    assert "_planning_deadline_at()" not in _pre_src
    assert "_planning_deadline_at()" not in _sel_src
    # 两条消费路径都**显式**带上它。注意不能用子串 `deadline_monotonic=_deadline_monotonic`：
    # `outline_deadline_monotonic=...` 也包含这段，撤掉候选入口的传参照样能"通过"。
    assert "deadline_monotonic=_deadline_monotonic" in _src
    assert "outline_deadline_monotonic=deadline_monotonic" in _pre_src
    assert re.search(
        r"_generate_script_candidates\([^)]*deadline_monotonic=deadline_monotonic",
        _sel_src, re.S), "候选生成入口必须接同一份绝对截止"
    _i_stop = _sel_src.index("_stop_if_outline_unavailable(outline_result")
    _i_cand = _sel_src.index("_candidates = _generate_script_candidates(")
    assert _i_stop < _i_cand, "不可执行时必须**先停**，再谈候选生成"


def test_d04_the_pre_generation_gate_takes_the_same_deadline(tmp_path, monkeypatch):
    """G3：生成前门接同一份截止；截止已到 ⇒ `deadline_exhausted` 诊断（不是"故事不可行"）."""
    from step01_script_gen import main as _m
    _src = step01_getsource(_m._generate_script_candidates)
    assert "deadline_monotonic=deadline_monotonic" in _src
    _past = 1.0                       # 远早于现在的单调钟 ⇒ 必定已过
    with pytest.raises(pf.PlanInfeasibleError) as _e:
        pf.check_plan_before_generation(_legal_plan(), chapter_dir=tmp_path,
                                        novel_text=_SRC, deadline_monotonic=_past)
    _msg = str(_e.value)
    assert "deadline_exhausted" in _msg and "时间" in _msg, _msg
    assert "不是「故事装不下" in _msg, "错误文本必须把「时间用尽」与「故事不可行」分开：%s" % _msg
    _d = json.loads((tmp_path / "step01_plan_infeasible.json").read_text(encoding="utf-8"))
    assert _d["conclusion"] == "deadline_exhausted" and _d["verdict"] == "unevaluable", _d
    # 合法对照：不设截止 ⇒ 判定与旧行为一致（这份计划通过）
    _rep = pf.check_plan_before_generation(_legal_plan(), chapter_dir=tmp_path,
                                           novel_text=_SRC)
    assert _rep["verdict"] == "feasible"






# ---------------------------------------------------------------------------
# D05 复核 2026-10-02（之三）P1：**调用类失败就是主终局**（有基线也不许被内容门顶替）
# 旧写法：控制器返回 `call_failed`/`illegal_response` 且还有基线计划时，main 又去跑
# 生成前内容门 ⇒ 终局变成 `PlanContractInvalidError`/`plan_contract_invalid`，
# 真实的调用失败只剩在修订历史里（归因反了）。
# ---------------------------------------------------------------------------
_D05 = [("call_failed", []),                       # 桩的响应被用尽 ⇒ TextGenerationResult(success=False)
        # 修订连续三轮都回不可解析的文本 ⇒ 额度耗尽，主终局仍是**响应违约**
        ("illegal_response", ["不是 JSON"] * _N)]




def test_d05_a_plan_level_stop_still_goes_through_the_content_gate(tmp_path, monkeypatch):
    """**对照**：计划层结论候选（如 `contract_unclosed`）**仍然**交给生成前统一入口——
    那份计划的真实结论就是内容问题，不许被降级成"这一轮没跑成".
    """
    from step01_script_gen import main as _m
    monkeypatch.setattr(_m, "CHAPTER_DIR", tmp_path)
    _res = {"executable": False, "plan": _broken_plan(),
            "failure": {"code": "contract_unclosed", "detail": "承载没闭合"}}
    with pytest.raises(pf.PlanContractInvalidError):
        _m._stop_if_outline_unavailable(_res, _SRC, None)
    assert (tmp_path / "step01_plan_contract_invalid.json").exists()
    assert not (tmp_path / "step01_plan_infeasible.json").exists()


# ---------------------------------------------------------------------------
# D06 复核 2026-10-02（之三）P2：**留档失败不许声称"已留档"、更不许照旧覆盖**
# 三条路（契约版本失效 / 验收拒收 / 常规轮转）共用一处留档；写不成就**不覆盖**
# （旧稿是唯一副本），失败如实上报。
# ---------------------------------------------------------------------------
def _backup_boom(suffix):
    """**只让指定后缀**的留档失败（其它路径照常）——这样注入的故障就是被测的那一条，
    不会被另一条留档路径顺手兜住（兜住本身是对的，但会让判别性实验分不清是谁挡下的）.

    签名跟 `_cache_backup(cache_path, suffix)` 一致：留档**自己读盘**（复核之四 D-2）。
    """
    _real = o._cache_backup

    def _f(cache_path, suf):
        if suf == suffix:
            raise OSError("备份盘写不进去（注入 %s）" % suf)
        return _real(cache_path, suf)
    return _f








# ---------------------------------------------------------------------------
# D07 复核 2026-10-02（之四）D-1：**主原因取修订失败的真实详情**，基线问题是**另列**附栏
# 旧写法：`failure.detail` 填的是基线自己的内容问题（F1 承载），真实的
# `call_failed: transport reset at gateway` 只剩在 `revision.history` 里；而 main 的
# "另列基线问题"这一步自己抛异常时，兜底项是**字符串**，随后被 `.get()` 调用 ⇒
# `AttributeError`，诊断一次也没写成。两处修在**同一个终局出口**。
# ---------------------------------------------------------------------------


def test_d07_mixed_record_types_in_the_appendix_do_not_crash_the_terminal(tmp_path, monkeypatch):
    """附栏**类型稳定**：记录可能是字典也可能是字符串——旧写法对兜底项调 `.get()` 抛
    `AttributeError`，诊断一次也没写（复核实证）.

    判别性：把 main 的 `record_text` 换回 `x.get("reason") or x.get("code")` ⇒ 转红。
    """
    from step01_script_gen import main as _m
    monkeypatch.setattr(_m, "CHAPTER_DIR", tmp_path)
    _res = {"executable": False, "plan": _broken_plan(),
            "failure": {"code": "call_failed", "detail": "transport reset at gateway"},
            "acceptance": {"problems": ["一整条字符串记录（回退项）",
                                        {"code": "carrier_fact_line_mismatch",
                                         "reason": "字典记录：F1 承载错位"}]}}
    with pytest.raises(pf.PlanInfeasibleError):
        _m._stop_if_outline_unavailable(_res, _SRC, None)
    _d = json.loads((tmp_path / "step01_plan_infeasible.json").read_text(encoding="utf-8"))
    assert _d["baseline_problems"] == ["一整条字符串记录（回退项）",
                                       "字典记录：F1 承载错位"], _d["baseline_problems"]
    assert _d["conclusion"] == "call_failed"


def test_d07_a_failing_baseline_listing_still_writes_the_diagnostic(tmp_path, monkeypatch):
    """**复核的实际回放**：另列基线问题的那一步**自己抛异常**时，终局仍要写成诊断
    （旧写法：兜底项是字符串 → `.get()` → `AttributeError` → 诊断一次也没写）.
    """
    from step01_script_gen import main as _m
    monkeypatch.setattr(_m, "CHAPTER_DIR", tmp_path)

    def _boom(*a, **k):
        raise RuntimeError("验收链自身抛异常（注入）")
    monkeypatch.setattr(o, "plan_acceptance_problems", _boom)
    _res = {"executable": False, "plan": _broken_plan(),
            "failure": {"code": "call_failed", "detail": "transport reset at gateway"}}
    with pytest.raises(pf.PlanInfeasibleError) as _e:
        _m._stop_if_outline_unavailable(_res, _SRC, None)
    assert "AttributeError" not in str(_e.value)
    _d = json.loads((tmp_path / "step01_plan_infeasible.json").read_text(encoding="utf-8"))
    assert _d["conclusion"] == "call_failed" and "transport reset at gateway" in _d["detail"]
    assert _d["baseline_problems"] and "无法列出" in _d["baseline_problems"][0], _d["baseline_problems"]


def test_d07_the_appendix_accepts_a_single_string(tmp_path):
    """`dump_plan_unavailable` 的 `baseline_problems` **收单条字符串**（不是逐字符拆开）."""
    pf.dump_plan_unavailable(tmp_path, code="call_failed", detail="d",
                             plan=_broken_plan(), baseline_problems="一整条记录")
    _d = json.loads((tmp_path / "step01_plan_infeasible.json").read_text(encoding="utf-8"))
    assert _d["baseline_problems"] == ["一整条记录"], _d["baseline_problems"]


def test_d07_the_problem_record_helpers_tolerate_non_dict_records():
    """同一处归一：`problem_records` / `record_text` / `residual_class` 都不假设记录是字典.

    判别性：把 `residual_class` 改回 `str((p or {}).get("code") or "")` ⇒ 第一段转红
    （字符串记录上 `.get()` 抛 `AttributeError`）。
    """
    from step01_script_gen import plan_revision as pr
    assert pr.problem_records(None) == [] and pr.problem_records("一条") == ["一条"]
    assert pr.problem_records([{"code": "x"}]) == [{"code": "x"}]
    assert pr.record_text("一条") == "一条"
    assert pr.record_text({"code": "c", "reason": "r"}) == "r"
    assert pr.residual_class([]) == "none"
    # 字符串记录没有 `code`：**不许崩**，也不许被读成"没有问题"——按**非预算**一类算
    # （与旧实现给"没有 code 的记录"的归类一致：有记录就说明还有问题）
    assert pr.residual_class(["字符串记录"]) == "contract"
    assert pr.residual_class([{"code": "budget_over"}]) == "budget"


# ---------------------------------------------------------------------------
# D08 复核 2026-10-02（之四）D-2：**旧缓存读不出** ⇒ 留档做不成 ⇒ **不许覆盖**
# 旧实现：首读失败转首版；轮转函数再读失败便当"没有旧稿"直接 return，随后照旧覆盖
# （离线实测：`written=True`、无备份、旧文件被换掉）。留档现在**自己读盘**，读不出与
# 写不成同一条出口。
# ---------------------------------------------------------------------------
def _break_reads(monkeypatch, target):
    """让 `target` 的**读**（文本与字节两条）都抛 `OSError`——模拟"旧文件读不出"."""
    _rt, _rb = Path.read_text, Path.read_bytes

    def _t(self, *a, **k):
        if Path(self) == target:
            raise OSError("磁盘读失败（注入）")
        return _rt(self, *a, **k)

    def _b(self, *a, **k):
        if Path(self) == target:
            raise OSError("磁盘读失败（注入）")
        return _rb(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", _t)
    monkeypatch.setattr(Path, "read_bytes", _b)





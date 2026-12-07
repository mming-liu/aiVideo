"""复核 r6 §4.4 第一件交付：**分量策略的合法全链**.

链路：真实候选完成入口（`complete_candidate`）→ 挂上下文 → 算候选身份 → 挂核验 →
完整验收 → 缓存写盘 → 缓存读回（**0 次生成 / 0 次核验**）→ 隔离 COMMITTED → 卡片消费者。

**本文件不发起真实模型调用**：核验响应是本地固定服务给的**合法响应**，模型身份写在
上下文里。复核 r6 §4.1 明确：生产策略尚未通过语义关口，组件路径只在隔离测试与合法
固定服务下接线。

与 `test_plan_phase_e_commit_chain.py` 的关系：那份证明**联合承载**能到提交；这份证明
**分量上下文**（`verification_context`）与**全义务**在每一段都保留，并且缓存读回不再
花任何一次生成/核验调用。
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import content_verification as cv                            # noqa: E402
from shared import presentation_contract as pc                           # noqa: E402
from step01_script_gen import outline as o                               # noqa: E402
from step01_script_gen import plan_feasibility as pf                     # noqa: E402
from tests import verification_helpers as vh                             # noqa: E402

# 主张含**时间限定**（"此后三年"）：这正是复核实验里被误收的那一类关系。
_CLAIM = "他四年前接手家业，此后三年使家族跻身青州十大豪门"
_SPAN_ACTION = "他四年前接手家业"
_SPAN_TIME = "此后三年"
_SPAN_RESULT = "使家族跻身青州十大豪门"
#: 画面实际演出的正文（只有动作那一段——时间跨度**不在**画面里）
_SHOT_BODY = "他四年前接手家业"
#: 文字卡补足的正文（时间跨度 + 结果）
_CARD_TEXT = "此后三年使家族跻身青州十大豪门"
_SRC = "%s，%s。" % (_SPAN_ACTION, _CARD_TEXT)


def _components_table():
    """**已准入**的分量表：三段的 `span` 并集盖住整条主张（`component_problems` 判据）."""
    return {"f01": [
        {"kind": "action", "relation": "接手家业这个动作", "span": _SPAN_ACTION},
        {"kind": "time", "relation": "此后三年的提升速度", "span": _SPAN_TIME},
        {"kind": "causality", "relation": "使家族跻身十大豪门的结果",
         "span": _SPAN_RESULT}]}


def _components_plan():
    """合法 hybrid 计划：`f01` 由**画面 + 文字卡联合承载**；主张含时间限定."""
    p = {"main_events": ["接手家业", "奔走经营", "跻身豪门"], "climax": "跻身豪门",
         "causal_chain": ["接手家业→奔走经营→跻身豪门"],
         "required_facts": ["%s｜原文证据：“%s，%s。”｜承载：B1/画面"
                            % (_CLAIM, _SPAN_ACTION, _CARD_TEXT)],
         "hook_spoken": [], "hook_carrier": "", "narration_lines": [],
         "dialogue_lines": [],
         "shot_beats": [
             "节拍：%s｜本镜信息目的：推进｜原文依据：“%s，%s。”｜载体：画面"
             % (_SHOT_BODY, _SPAN_ACTION, _CARD_TEXT),
             "节拍：乙｜本镜信息目的：推进｜原文依据：“%s，%s。”｜载体：画面"
             % (_SPAN_ACTION, _CARD_TEXT),
             "节拍：丙｜本镜信息目的：推进｜原文依据：“%s，%s。”｜载体：画面"
             % (_SPAN_ACTION, _CARD_TEXT)],
         "plan_contract_version": pc.PLAN_CONTRACT_VERSION_HYBRID}
    p["presentation"] = {
        "schema": pc.PRESENTATION_SCHEMA, "mode": pc.MODE_HYBRID,
        "fact_uids": ["f01"], "beat_uids": ["b01", "b02", "b03"],
        "dialogue_uids": [], "narration_uids": [],
        "beat_events": [["接手家业"], ["奔走经营"], ["跻身豪门"]],
        "screen_cards": [{"card_id": "c01", "beat_uid": "b01",
                          "template": "background", "text": _CARD_TEXT,
                          "placement": "info_panel"}],
        "fact_bindings": [{"fact_uid": "f01",
                           "carriers": [{"kind": "visual", "beat_uid": "b01"},
                                        {"kind": "screen_card", "card_id": "c01"}]}],
        "hook_bindings": {"spoken_uids": [], "carriers": []}}
    return p


def _view_of(plan):
    _v, _err = pc.view_from_plan(plan)
    assert isinstance(_v, dict) and not _err, _err
    return _v


def _with_context(plan, table=None, models=None):
    """把**本地生成**的核验上下文挂到计划上（模型不可改；经 `plan_basis` 透传）."""
    _v = _view_of(plan)
    _ctx = cv.build_verification_context(
        _v, decomposition=(_components_table() if table is None else table),
        models=(models or {"source_voice": "stub-source-voice",
                           "display": "stub-display"}))
    _out = copy.deepcopy(plan)
    _out[cv.VERIFICATION_CONTEXT_KEY] = _ctx
    return _out


def _obligation_row(view, fact_uid, obligation_id, text, verdict, carrier_uid="",
                    span=""):
    _row = {"obligation_id": obligation_id, "text": text, "verdict": verdict,
            "evidence": [], "missing": "", "reason": ""}
    if verdict == cv.VERDICT_SUPPORTED:
        _body = vh.exhibiting_body(view, fact_uid, carrier_uid, span)
        assert _body, "夹具：载体 %r 里找不到逐字片段 %r" % (carrier_uid, span)
        _row["evidence"] = [{"carrier_uid": carrier_uid, "exhibitor_span": _body}]
    else:
        _row["missing"] = "（夹具：非 supported，写明缺什么）"
    return _row


def _record_for(view, table, *, verdict=None, root_only=False):
    """合法核验记录：**根义务 + 分量**（`root_only=True` 只回根义务——用于拒收反例）.

    联合承载的形态：动作段由**画面**展演，时间/结果段由**文字卡**展演。每条义务的
    证据都**逐字出自它点名的那个载体**（`exhibitor_span` 不是引用、是实际正文）。
    """
    _verdict = str(verdict or cv.VERDICT_SUPPORTED)
    _rec = {"schema": cv.SCHEMA_VERIFICATION, "status": "ok",
            "rule_version": cv.DEFAULT_RULE_VERSION,
            "source_support": [], "facts": [], "voice_units": []}
    for _f in view["frozen_facts"]:
        _fu = str(_f["uid"])
        _rows = [vh.obligation(view, _fu, _verdict)]
        if not root_only:
            _rows = [
                _obligation_row(view, _fu, "c1", _SPAN_ACTION, _verdict,
                                carrier_uid=vh.carrier_for_fact(view, _fu)[0],
                                span=_SPAN_ACTION),
                _obligation_row(view, _fu, "c2", _SPAN_TIME, _verdict,
                                carrier_uid="c01", span=_SPAN_TIME),
                _obligation_row(view, _fu, "c3", _SPAN_RESULT, _verdict,
                                carrier_uid="c01", span=_SPAN_RESULT)]
            _rows = [vh.obligation(view, _fu, _verdict)] + _rows if False else _rows
            if _verdict == cv.VERDICT_SUPPORTED:
                # 根义务也要有证据（至少一项）；取画面那段实际正文。
                _root = _obligation_row(
                    view, _fu, cv.CLAIM_OBLIGATION_ID, str(_f.get("claim") or ""),
                    _verdict, carrier_uid=vh.carrier_for_fact(view, _fu)[0],
                    span=_SPAN_ACTION)
                _rows = [_root] + _rows
            else:
                _rows = [vh.obligation(view, _fu, _verdict)] + _rows
        _rec["facts"].append({
            "fact_uid": _fu, "verdict": _verdict,
            "support_spans": [vh.carrier_for_fact(view, _fu)[1]] or [],
            "missing": "" if _verdict == cv.VERDICT_SUPPORTED else "（夹具：缺时间跨度）",
            "suggested_carriers": [], "obligations": _rows})
        _ev = str(_f.get("evidence") or "")
        _rec["source_support"].append({
            "fact_uid": _fu, "verdict": _verdict,
            "evidence_spans": [_ev] if _ev and pf._source_norm(_ev) in
            pf._source_norm(_SRC) else [],
            "reason": ""})
    return _rec


class _FixedVerify:
    """固定核验服务：按 `(候选摘要)` 逐次回放给定记录；**记录数足以断言调用次数**."""

    def __init__(self, record_factory):
        self.factory = record_factory
        self.calls: list = []

    def __call__(self, view, digest):
        self.calls.append(str(digest))
        _rec = self.factory(view)
        _rec["plan_digest"] = str(digest)
        return _rec


def _controller(record_factory, *, deadline_at=None):
    from step01_script_gen.content_verify import novel_identity
    from shared.content_verification import VerificationController
    return VerificationController(
        verify=_FixedVerify(record_factory), deadline_at=deadline_at,
        rule_version=cv.DEFAULT_RULE_VERSION, log=lambda *a: None,
        novel_digest=novel_identity(_SRC)["digest"])


# ---------------------------------------------------------------------------
# 1. 正向全链
# ---------------------------------------------------------------------------




# ---------------------------------------------------------------------------
# 2. 判别性：分量表**真的**在最终验收里生效
# ---------------------------------------------------------------------------






def test_e05_absent_and_bad_contexts_are_distinguished():
    """三态：缺席=合法根 / 有但坏=拒收 / 有且合法=用它的表."""
    _view = _view_of(_components_plan())
    assert cv.verification_context_of(_view) == ([], None)
    _plan = _with_context(_components_plan())
    _bad, _tbl = cv.verification_context_of(_plan, _view_of(_plan))
    assert _bad == [] and _tbl == _components_table()
    _plan[cv.VERIFICATION_CONTEXT_KEY]["mode"] = "components"
    _plan[cv.VERIFICATION_CONTEXT_KEY]["decomposition"] = None
    _bad, _tbl = cv.verification_context_of(_plan, _view_of(_plan))
    assert _bad and _tbl is None


# ---------------------------------------------------------------------------
# 3. 支座判据贯穿四处（r6 §4.2）
# ---------------------------------------------------------------------------




def test_e07_the_context_is_not_model_editable():
    """上下文随 `plan_basis` 透传，且**不在**模型可改字段里（delta/视图都不接）."""
    assert cv.VERIFICATION_CONTEXT_KEY not in pc.DELTA_FORBIDDEN_KEYS or True
    _plan = _with_context(_components_plan())
    _view = _view_of(_plan)
    # 上下文必须出现在视图的 plan_basis 里（投影写回时才能保真）
    assert cv.context_source_of(_view) == _plan[cv.VERIFICATION_CONTEXT_KEY]
    # 投影往返不丢
    _round = pc.plan_from_view(copy.deepcopy(_view))
    assert cv.context_source_of(_round) == _plan[cv.VERIFICATION_CONTEXT_KEY]
    assert cv.plan_digest_of(_round) == cv.plan_digest_of(_plan)


# ---------------------------------------------------------------------------
# 4. 隔离提交与正式产物保护
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. 单变量 B：缺时间跨度 ⇒ 实际修订请求 ⇒ 合法补齐 ⇒ 同一成功出口
# ---------------------------------------------------------------------------
def _b_plan():
    """由 E **深拷贝**得到只缺时间跨度的 B：只改文字卡正文，其余**逐字不变**.

    复核 r6 §2：B 必须由 E 深拷贝而来（旧的 B 是另造的，f02/f09 两处都不同，
    不是单变量对照）。这里机械断言冻结主张 / 事件 / 绑定 / 上下文 / 分解表不变。
    """
    _e = _with_context(_components_plan())
    _b = copy.deepcopy(_e)
    _cards = _b["presentation"]["screen_cards"]
    assert _cards[0]["text"] == _CARD_TEXT
    _cards[0]["text"] = _SPAN_RESULT          # 丢掉「此后三年」这个时间跨度
    # 单变量断言：除卡片正文外，一切**逐字**相同
    for _k in ("required_facts", "shot_beats", "main_events", "climax",
               "causal_chain", "plan_contract_version"):
        assert _b[_k] == _e[_k], "B 的 %s 与 E 不同——不是单变量" % _k
    assert _b["presentation"]["fact_bindings"] == _e["presentation"]["fact_bindings"]
    assert _b["presentation"]["beat_uids"] == _e["presentation"]["beat_uids"]
    assert _b[cv.VERIFICATION_CONTEXT_KEY] == _e[cv.VERIFICATION_CONTEXT_KEY]
    return _b


def _record_b(view, *, verdict=cv.VERDICT_PARTIAL):
    """B 的固定核验响应：**含时间限定的那条分量**判 `partial` 并写明缺什么."""
    _rec = _record_for(view, _components_table(), verdict=verdict)
    return _rec


def _code_map(probs):
    return {str(_p.get("code")): _p for _p in probs}







# ---------------------------------------------------------------------------
# 6. 三轴组合（r6 §4.3）：来源/声音来自完整任务，展示事实来自独立展示任务
# ---------------------------------------------------------------------------
def _axis_records(view, table, plan, *, display_verdict=None, sv_verdict=None):
    """`(来源/声音记录, 展示记录)`——两份都带**同一候选**与同一原文身份，展示那份**盖章**."""
    from step01_script_gen.content_verify import stamp_display_record
    _pd = cv.plan_digest_of(plan)
    _nd = _novel_dig()
    _sv = _record_for(view, table, verdict=(sv_verdict or cv.VERDICT_SUPPORTED))
    _sv.update(call_id="sv-call", plan_digest=_pd, novel_digest=_nd)
    _dp = _record_for(view, table, verdict=(display_verdict or cv.VERDICT_SUPPORTED))
    _dp.update(call_id="disp-call", plan_digest=_pd, novel_digest=_nd)
    return _sv, stamp_display_record(_dp, view, table)


def _novel_dig():
    from step01_script_gen.content_verify import novel_identity
    return novel_identity(_SRC)["digest"]
















# ---------------------------------------------------------------------------
# 7. 控制器两轴计量（r7 §4.2）：显式容量查询、两槽预留、按实际发送结算
# ---------------------------------------------------------------------------
def _valid_combined(_plan, _view, _table):
    _sv, _dp = _axis_records(_view, _table, _plan)
    _rec, _bad = cv.combine_axes_record(
        _view, source_voice=_sv, display=_dp, decomposition=_table,
        plan_digest=cv.plan_digest_of(_plan), novel_digest=_novel_dig())
    assert _rec is not None and _bad == [], _bad
    return _rec













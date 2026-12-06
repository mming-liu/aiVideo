"""Step01 plan_content_repair 拆分件：共享基础：槽位/动作/状态常量、schema、记录与承载辅助、拆分权限判据。

R4-2.4（2026-12-06）：自 `step01_script_gen/plan_content_repair.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_content_repair.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.plan_content_repair as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations

import re


#: 请求 / 响应的**显式版本**（调用方按它选路，不按响应形状猜）
SLOT_REQUEST_SCHEMA = "plan_content_repair.request.v1"
SLOT_ANSWER_SCHEMA = "plan_content_repair.answer.v1"
REPAIR_RULE_VERSION = "plan_content_repair.v2.binding_policy"
#: 首批覆盖的四类动作（§5.6 第 1 条）
ACT_REWRITE = "rewrite_visual"
ACT_CREATE = "create_visual"
ACT_CREATE_VOICE = "create_voice"
ACT_BIND = "bind_visual"
ACT_NARROW_CARD = "narrow_card"
ACT_NARROW_VOICE = "narrow_voice"
#: P1a：声音迁移（对白↔旁白，方向由**已准入核验记录**的 `source_kind` 派生）与
#: 事实绑定到现有声音（目标只来自独立的 `voice_target_uids`）。
ACT_RECLASSIFY = "reclassify_voice"
ACT_BIND_VOICE = "bind_voice"
#: 拆分事实到**已有载体**（P3 首包）：模型只给子主张/证据/载体选择，uid、scope、
#: authority、账本由代码生成；不新建载体、不改画面/声音正文。
ACT_SPLIT = "split_fact"
ACTIONS = (ACT_CREATE, ACT_CREATE_VOICE, ACT_BIND, ACT_REWRITE, ACT_NARROW_CARD,
           ACT_NARROW_VOICE, ACT_RECLASSIFY, ACT_BIND_VOICE, ACT_SPLIT)
#: 拆分回答的 child 键（白名单；uid/parent_uid/authority/ledger 不允许出现）
SPLIT_CHILD_KEYS = ("claim", "evidence", "carrier_uid")
#: 问题 code → 槽位种类（**只覆盖"内容/关系选择"能表达的那几类**）：
#: 别的 code（类型违约、事件重排、声音选材、来源不支持主张……）本适配器**不接**，
#: 调用方据此整轮改走既有 delta（§5.6 第 4 条：能表达才接入）。
SLOT_CODE_KIND = {
    # 载体没有完整表达这条事实 ⇒ 重写现有画面 / 补建画面并绑定 / 补绑现有画面
    "verify_fact_unsupported": "fact_visual",
    "verify_fact_unknown": "fact_visual",
    "verify_support_span_missing": "fact_visual",
    "verify_support_span_not_exhibited": "fact_visual",
    "presentation_visual_body_missing": "fact_visual",
    # 绑定指不到任何条目 ⇒ 补绑现有画面
    "presentation_carrier_dangling": "fact_binding",
    # 卡片正文空 / 不在原文 / 阅读预算超限 ⇒ 收窄原文卡片
    "presentation_card_text_empty": "card_text",
    "presentation_card_not_in_novel": "card_text",
    "presentation_reading_budget_exceeded": "card_text",
    # P1a：声音单位的来源类型与所在集合不符 ⇒ 迁到另一个声音集合（方向由记录派生）
    "verify_voice_not_speech": "voice_kind",
    # P1b：声音正文超出已准入文本/不在原文 ⇒ 收窄到逐字子串（不是迁移）
    "verify_voice_text_mismatch": "voice_text",
    "presentation_voice_not_in_novel": "voice_text",
    "source_narration_not_in_novel": "voice_text",
}
#: **动作字段契约**（单源）：`required` 必填、`forbidden` 该动作**不许出现**。
#: `answer_json_schema` 与 `answer_problems` 都从它生成/判定——一份契约两处消费。
ACTION_FIELDS = {
    ACT_CREATE: {"required": ("text", "insert_after_uid", "event_index"),
                 "forbidden": ("target_uid", "voice_kind", "placement",
                               "beat_uid", "beat_text")},
    ACT_CREATE_VOICE: {"required": ("text", "voice_kind", "placement"),
                       "forbidden": ("target_uid",)},
    ACT_BIND: {"required": ("target_uid",), "forbidden": ("insert_after_uid",
                                                          "event_index",
                                                          "voice_kind", "placement",
                                                          "beat_uid", "beat_text")},
    ACT_REWRITE: {"required": ("text", "target_uid"),
                  "forbidden": ("insert_after_uid", "event_index",
                                "voice_kind", "placement", "beat_uid", "beat_text")},
    ACT_NARROW_CARD: {"required": ("text",),
                      "forbidden": ("target_uid", "insert_after_uid", "event_index",
                                    "voice_kind", "placement", "beat_uid", "beat_text")},
    ACT_NARROW_VOICE: {"required": ("text",),
                       "forbidden": ("target_uid", "insert_after_uid", "event_index",
                                     "voice_kind", "placement", "beat_uid", "beat_text")},
    ACT_RECLASSIFY: {"required": (),
                     "forbidden": ("text", "target_uid", "insert_after_uid",
                                   "event_index", "voice_kind", "placement",
                                   "beat_uid", "beat_text")},
    ACT_BIND_VOICE: {"required": ("target_uid",),
                     "forbidden": ("insert_after_uid", "event_index",
                                   "voice_kind", "placement", "beat_uid", "beat_text")},
}
#: **分派状态**（调用方按它选路，**不按 `why` 的文案猜**）。两种"不走槽位"必须分开
#: （复核 2026-10-08 P2 第 5 条）：
#:
#: - `STATE_UNKNOWN_TARGET`：本次诊断指向的修改实体**不存在/身份写错** ⇒ 上游记录
#:   契约失效 ⇒ **零 create_service、零 generate**、保留基线，责任送回记录生产者；
#: - `STATE_UNSUPPORTED`：实体是好的，只是**这个修法槽位接口表达不了** ⇒ 保留既有
#:   delta 备用路（原额度内一次调用，且验证其合法响应可应用）。
STATE_OK = "ok"
STATE_UNKNOWN_TARGET = "unknown_target"
STATE_UNSUPPORTED = "unsupported"
STATE_NO_SLOTS = "no_slots"
STATE_ACTION_CONVERGENCE_EMPTY = "action_convergence_empty"
STATE_UNREADABLE = "unreadable"
#: 本轮唯一能落槽的是「单载体替换会丢掉已表达部分」的复合事实 ⇒ 走「新建声音 + 拆分」事务
STATE_VOICE_SPLIT = "voice_split"
#: 字段类型（`int` **不含 `bool`**——`event_index=True` 是违约，不是 1）
_FIELD_TYPE = {"slot_id": "str", "action": "str", "text": "str", "target_uid": "str",
               "insert_after_uid": "str", "event_index": "int",
               "voice_kind": "str", "placement": "str", "beat_uid": "str",
               "beat_text": "str"}
def _type_ok(value, spec) -> bool:
    if spec == "str":
        return isinstance(value, str)
    if spec == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    return True
#: 回答里**允许出现**的键（白名单：拼错的键静默忽略 = 选择被悄悄丢掉）
ANSWER_KEYS = ("slot_id", "action", "text", "target_uid", "insert_after_uid",
               "event_index", "voice_kind", "placement", "beat_uid", "beat_text")
def _brief(value, limit: int = 60) -> str:
    _s = repr(value)
    return _s if len(_s) <= limit else _s[:limit] + "…"
def _rec(code, slot_id, reason, value=None) -> dict:
    """本适配器的**问题记录**（`ref`/`uid` 同时写——`record_uid` 两个都认）."""
    _r = {"code": code, "kind": "repair_slot", "ref": str(slot_id or ""),
          "uid": str(slot_id or ""), "path": str(slot_id or ""),
          "reason": reason, "fix": ""}
    if value is not None:
        _r["value"] = value
    return _r
def record_uid(record) -> str:
    """问题记录里的**稳定身份**（`uid`，兼容 `ref`）——生产者在遍历时给出.

    ⚠️ 校验过两份生产者：`plan_feasibility._add(..., uid=)` 写 `uid`；
    `content_verification._rec(...)` 同时写 `ref` 与 `uid`。**不从 reason 文案里认编号**
    （"事实 f05 …"那种读法会在换作品/换编号时失效）。
    """
    _r = record if isinstance(record, dict) else {}
    return str(_r.get("uid") or _r.get("ref") or "")
#: 路径里的**实体索引**（`presentation.screen_cards[c07].text`）——出现它说明这条问题
#: 指向一个**具体实体**，生产者**有**身份可给。
_INDEXED_PATH_RE = re.compile(r"\[[^\]]+\]")
def path_names_an_entity(record) -> bool:
    """该问题记录的 `path` 是否指向**具体实体**（含 `[索引]`）.

    ⚠️ 与"缺 uid"合起来才构成**身份契约失效**（2026-10-11 真实生产链路实测）：
    计划级**聚合**问题（如"文字卡合计阅读需求超预算"，`path="presentation.screen_cards"`）
    **没有**单个实体可命名，缺 uid 是**设计**而非写错；而 `…screen_cards[c07].text` 这样
    已经指向具体实体却没给出 `uid`，才是生产者的契约失效。两者必须分开，否则一条聚合问题
    会把身份齐全的可表达问题一起判成零调用停止。
    """
    return bool(_INDEXED_PATH_RE.search(str((record or {}).get("path") or "")))
def _fact_of(view, uid) -> dict:
    for _f in (view or {}).get("frozen_facts") or []:
        if isinstance(_f, dict) and str(_f.get("uid") or "") == str(uid):
            return _f
    return {}
def _bindings_of(view, fact_uid) -> dict:
    for _b in (view or {}).get("fact_bindings") or []:
        if isinstance(_b, dict) and str(_b.get("fact_uid") or "") == str(fact_uid):
            return _b
    return {}
def _beat_uids(view) -> list:
    return [str(_b.get("uid") or "") for _b in (view or {}).get("beats") or []
            if isinstance(_b, dict)]
def _visual_carriers(view, fact_uid) -> list:
    """该事实当前由**哪些画面**承载（`KIND_VISUAL` 的载体 uid，按基线顺序）."""
    from shared.presentation_contract import KIND_VISUAL, ref_uid
    _out = []
    for _c in (_bindings_of(view, fact_uid).get("carriers") or []):
        if isinstance(_c, dict) and str(_c.get("kind") or "") == KIND_VISUAL:
            _u = ref_uid(_c)
            if _u:
                _out.append(_u)
    return _out
def _facts_of_card(view, card_id) -> list:
    """**共享卡片的事实**：从已准入的 `fact_bindings` 反查（不猜卡片用途）."""
    from shared.presentation_contract import KIND_CARD, ref_uid
    _out = []
    for _b in (view or {}).get("fact_bindings") or []:
        if not isinstance(_b, dict):
            continue
        for _c in (_b.get("carriers") or []):
            if isinstance(_c, dict) and str(_c.get("kind") or "") == KIND_CARD                     and ref_uid(_c) == str(card_id):
                _out.append(str(_b.get("fact_uid") or ""))
                break
    return _out
def _carriers_of(view, fact_uid) -> list:
    """该事实**当前的全部载体**（`{kind, uid}`，按基线顺序）——联合承载的完整上下文."""
    from shared.presentation_contract import ref_uid
    return [{"kind": str((_c or {}).get("kind") or ""), "uid": ref_uid(_c)}
            for _c in (_bindings_of(view, fact_uid).get("carriers") or [])
            if isinstance(_c, dict)]
def _fact_brief(view, fact_uid) -> dict:
    _f = _fact_of(view, fact_uid)
    return {"uid": str(fact_uid), "claim": str(_f.get("claim") or ""),
            "evidence": str(_f.get("evidence") or ""),
            "carriers": _carriers_of(view, fact_uid)}
def _card_of(view, card_id) -> dict:
    for _c in (view or {}).get("screen_cards") or []:
        if isinstance(_c, dict) and str(_c.get("card_id") or _c.get("uid") or "") \
                == str(card_id):
            return _c
    return {}
def _carrier_kind_map(view) -> dict:
    """既有载体 uid → kind（节拍=visual，对白/旁白按集合）."""
    from shared.presentation_contract import ref_uid
    _out: dict = {}
    for _b in (view or {}).get("beats") or []:
        if isinstance(_b, dict) and str(_b.get("uid") or ""):
            _out[str(_b.get("uid"))] = "visual"
    for _key, _kind in (("dialogue_units", "dialogue"),
                        ("narration_units", "narration")):
        for _u in (view or {}).get(_key) or []:
            if isinstance(_u, dict) and ref_uid(_u):
                _out.setdefault(str(ref_uid(_u)), _kind)
    return _out
def _split_carrier_choices(view) -> list:
    """拆分可复用的**既有载体**：不新建，不带 hook 绑定.

    只列真实存在的节拍/对白/旁白；同一 uid 只出现一次（uid 有歧义时宁可不给）。
    """
    from .pcr_voice import _hook_bound  # R4-2.4 懒加载（循环引用消解）
    from shared.presentation_contract import ref_uid
    _kinds = _carrier_kind_map(view)
    _seen: set = set()
    _out: list = []
    for _b in (view or {}).get("beats") or []:
        if not isinstance(_b, dict):
            continue
        _uid = str(_b.get("uid") or "")
        if not _uid or _uid in _seen or _hook_bound(view, "visual", _uid):
            continue
        _seen.add(_uid)
        _out.append({"kind": "visual", "uid": _uid,
                     "text": str(_b.get("text") or "")})
    for _key, _kind in (("dialogue_units", "dialogue"),
                        ("narration_units", "narration")):
        for _u in (view or {}).get(_key) or []:
            if not isinstance(_u, dict):
                continue
            _uid = ref_uid(_u)
            if not _uid or _uid in _seen or _hook_bound(view, _kind, _uid):
                continue
            _seen.add(_uid)
            _out.append({"kind": _kind, "uid": str(_uid),
                         "text": str(_u.get("text") or "")})
    return _out
def _split_authority(view, fact_uid, record) -> tuple:
    """父事实的拆分授权（展示轴 partial/unknown + 来源轴 supported + 已准入 spans）.

    与 `fact_split._authority_problems` 同一组字段；这里只做槽位前的可读性检查，
    真正的准入仍由事务重跑（不另造一套判据）。
    """
    _f = _fact_of(view, fact_uid)
    if not _f:
        return None, [_rec("repair_split_parent_missing", "split:fact:%s" % fact_uid,
                           "父事实 %r 不在基线视图里" % fact_uid)]
    if not isinstance(record, dict) or str(record.get("status") or "") != "ok":
        return None, [_rec("repair_split_authority_missing",
                           "split:fact:%s" % fact_uid,
                           "拆分需要本轮已准入的核验记录（status=ok）")]
    _facts = {str(x.get("fact_uid") or ""): x for x in (record.get("facts") or [])
              if isinstance(x, dict)}
    _src = {str(x.get("fact_uid") or ""): x for x in (record.get("source_support") or [])
            if isinstance(x, dict)}
    _fv = str((_facts.get(str(fact_uid)) or {}).get("verdict") or "")
    _sv = str((_src.get(str(fact_uid)) or {}).get("verdict") or "")
    _spans = [str(x) for x in ((_src.get(str(fact_uid)) or {}).get("evidence_spans") or [])
              if str(x).strip()]
    _p: list = []
    if _fv not in ("partial", "unknown"):
        _p.append(_rec("repair_split_parent_display",
                       "split:fact:%s" % fact_uid,
                       "父事实展示轴必须是 partial/unknown（当前 %r）" % _fv))
    if _sv != "supported":
        _p.append(_rec("repair_split_source_unsupported",
                       "split:fact:%s" % fact_uid,
                       "父事实来源轴必须是 supported（当前 %r）" % _sv))
    if not _spans:
        _p.append(_rec("repair_split_spans_missing",
                       "split:fact:%s" % fact_uid,
                       "父事实没有已准入的 evidence_spans，子证据无法派生"))
    if _p:
        return None, _p
    return {"claim": str(_f.get("claim") or ""),
            "evidence": str(_f.get("evidence") or ""),
            "spans": _spans,
            "display": _fv,
            "source": _sv}, []
#: 载体 kind → 请求里的实体块（**按 kind 查真实实体**；卡片身份绝不冒充画面 UID）.
_KIND_BLOCK = {"visual": "beats", "screen_card": "cards",
               "dialogue": "voice", "narration": "voice"}
#: 实体块 → 「查不到」时的责任说明（准入失败要带**路径**，不把坏引用悄悄过滤成空）.
_BLOCK_CN = {"beats": "现有画面", "cards": "现有文字卡", "voice": "现有声音单位"}
__all__ = ["ACTIONS", "ACT_BIND", "ACT_BIND_VOICE", "ACT_CREATE",
           "ACT_CREATE_VOICE", "ACT_NARROW_CARD",
           "ACT_NARROW_VOICE", "ACT_RECLASSIFY", "ACT_REWRITE", "ACT_SPLIT",
           "ANSWER_KEYS", "NORMALIZATION_VERSION", "REPAIR_RULE_VERSION",
           "SLOT_ANSWER_SCHEMA", "SPLIT_CHILD_KEYS",
           "SLOT_CODE_KIND", "SLOT_REQUEST_SCHEMA", "answer_problems", "compile_delta",
           "compile_split", "answer_json_schema", "content_slots",
           "normalize_slot_answer", "record_uid", "slot_prompt",
           "slot_request"]

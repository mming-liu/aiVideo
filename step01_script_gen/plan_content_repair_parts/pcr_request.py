"""Step01 plan_content_repair 拆分件：槽位请求与提示词：build_editable_scope/slot_request/slot_prompt/规则渲染。

R4-2.4（2026-12-06）：自 `step01_script_gen/plan_content_repair.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_content_repair.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.plan_content_repair as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations

import json


from .pcr_common import (
    ACTIONS,
    ACTION_FIELDS,
    ACT_BIND,
    ACT_BIND_VOICE,
    ACT_CREATE,
    ACT_CREATE_VOICE,
    ACT_NARROW_CARD,
    ACT_NARROW_VOICE,
    ACT_RECLASSIFY,
    ACT_REWRITE,
    ACT_SPLIT,
    REPAIR_RULE_VERSION,
    SLOT_REQUEST_SCHEMA,
    _BLOCK_CN,
    _KIND_BLOCK,
    _card_of,
    _fact_brief,
    _fact_of,
    _rec
)
from .pcr_voice import (
    _create_voice_temp_uid,
    _dialogue_bodies,
    _norm_key,
    _occurrences
)

def _request_facts(slots) -> list:
    """请求要送的**全部相关冻结事实**（事实槽 + 卡片槽的受影响事实，按 uid 去重）."""
    _out, _seen = [], set()
    for _s in slots or []:
        for _x in (_s.get("facts") or []):
            _u = str(_x.get("uid") or "")
            if _u and _u not in _seen:
                _seen.add(_u)
                _out.append({"uid": _u, "claim": str(_x.get("claim") or ""),
                             "evidence": str(_x.get("evidence") or "")})
    return _out
def _beat_brief(view, uid) -> dict:
    """允许集合里的**一条现有画面**：uid + 正文 + 目的 + 事件归属（供模型作关系选择）."""
    for _b in (view or {}).get("beats") or []:
        if isinstance(_b, dict) and str(_b.get("uid") or "") == str(uid):
            return {"uid": str(uid), "text": str(_b.get("text") or ""),
                    "purpose": str(_b.get("purpose") or ""),
                    "event_uids": [str(x) for x in (_b.get("event_uids") or [])]}
    return {}
def _card_brief(view, card_id) -> dict:
    """允许集合里的**一张真实文字卡**（`card_id` 就是它的身份，不改写、不冒充画面）."""
    _c = _card_of(view, card_id)
    if not _c:
        return {}
    return {"card_id": str(card_id), "text": str(_c.get("text") or ""),
            "beat_uid": str(_c.get("beat_uid") or "")}
def _voice_brief(view, kind, uid) -> dict:
    """允许集合里的**一条声音单位**（对白 / 旁白**按 kind 分别查**，不跨种别兜底）."""
    from shared.presentation_contract import ref_uid
    for _pool, _k in (((view or {}).get("dialogue_units") or [], "dialogue"),
                      ((view or {}).get("narration_units") or [], "narration")):
        if _k != str(kind):
            continue
        for _u in _pool:
            if isinstance(_u, dict) and str(ref_uid(_u)) == str(uid):
                return {"uid": str(uid), "kind": _k,
                        "text": str(_u.get("text") or "")}
    return {}
def _voice_unit_of(view, uid) -> tuple:
    """`uid → (kind, unit)`（对白 / 旁白分别查；找不到返回 `(None, {})`）."""
    from shared.presentation_contract import ref_uid
    for _key, _kind in (("dialogue_units", "dialogue"),
                        ("narration_units", "narration")):
        for _u in (view or {}).get(_key) or []:
            if isinstance(_u, dict) and str(ref_uid(_u)) == str(uid):
                return _kind, _u
    return None, {}
def _voice_source_meta(spans, novel_text, raw=None) -> dict:
    """每个来源片段的**结构化依据**（S02：位置 / 种类 / 是否歧义）.

    仅供 prompt 之外的消费者（`answer_problems`、S03、诊断）使用；
    `voice_source_spans` 本身保持纯字符串列表，字符串比较与既有调用不变。
    `raw` = 未做时长过滤的已准入整段：片段不是整段、而是其中一段连续分句时记
    `utterance_window`，并给出所属整段（修订方据此判断这段话是否仍完整）。
    """
    _out: dict = {}
    _pool = [str(_p or "") for _p in list(spans or []) + list(raw or [])]
    for _s in spans or []:
        _s = str(_s or "")
        if not _s:
            continue
        _pos = _occurrences(_s, novel_text)
        _kind, _parent = "full_evidence", ""
        for _p in _pool:
            if _p and _p != _s and _s in _dialogue_bodies(_p):
                _kind, _parent = "dialogue_body", _p
                break
        if _kind == "full_evidence" and raw is not None and _s not in raw:
            _hosts = sorted((str(_p) for _p in raw if _p and str(_p) != _s
                             and _s in str(_p)), key=len)
            if _hosts:
                _kind, _parent = "utterance_window", _hosts[0]
        _out[_s] = {"occurrences": len(_pos),
                    "first_pos": _pos[0] if _pos else None,
                    "source_kind": _kind,
                    "parent_span": _parent,
                    "ambiguous": len(_pos) > 1}
    return _out
def _voice_targets(view, fact_uid, novel_text=None) -> list:
    """事实可绑定的**现有声音**：正文（去空白/标点）包含该事实的主张或证据.

    只做确定性包含，不做相似度；没有逐字/归一化包含就不出声音目标，绝不猜。
    """
    _f = _fact_of(view, fact_uid)
    _claim = _norm_key(_f.get("claim"))
    _ev = _norm_key(_f.get("evidence"))
    _out: list = []
    for _key in ("dialogue_units", "narration_units"):
        for _u in (view or {}).get(_key) or []:
            if not isinstance(_u, dict):
                continue
            _t = _norm_key(_u.get("text"))
            if not _t:
                continue
            # 2026-11-07 复核 P1：已有声音是**台词本体**（引号内那段）时，它不会被
            # 「整条主张/证据」包含，但正是同一句发言——必须给出复用目标，否则模型
            # 只能再建一条带归属语的新声音（同句重复的直接来源）。
            _body_raw = ""
            for _b in (_dialogue_bodies(_f.get("claim"))
                       + _dialogue_bodies(_f.get("evidence"))):
                if _norm_key(_b) == _t:
                    _body_raw = _b
                    break
            # 2026-11-07（S02）：同文多处且无法由本事实锚定唯一一次时，**不给复用目标**
            # ——不同位置/不同说话人的同一句话是两件事，静默合并会把发言归属搞错。
            if (_body_raw and novel_text
                    and len(_occurrences(_body_raw, novel_text)) > 1):
                continue
            if ((_claim and _claim in _t) or (_ev and _ev in _t)
                    or (_body_raw != "")):
                _out.append({"kind": _key.split("_")[0],
                             "uid": str(_u.get("uid") or "")})
    return [x for x in _out if x["uid"]]
def _request_entities(view, slots) -> tuple:
    """请求要送的**实体闭包**：`(entities, blocked)`.

    `entities = {"beats": [uid...], "cards": [card_id...], "voice": [(kind, uid)...]}`。

    ⚠️ **上下文集合 = 动作目标/插入位置 + 受影响事实的完整载体闭包**（复核 2026-10-08
    P1「卡片联合承载」）：旧写法只收 `target_uids`/`insert_positions`，于是卡片槽
    （目标就是卡片本身）把 `card_id` 当成画面 UID 去查，查不到就发一条
    `uid=<card_id>/text=""` 的**假画面**，而**真的演出了这条事实的画面正文**（联合承载
    的另一个载体）根本没进请求——模型看不到"卡片要保住的那段演出还写在哪"。
    对白 / 旁白同样按关系补上，防止"卡片 + 台词"联合承载时只送卡片。

    去重只去**实体**；关系（`current_bindings`）逐项保留。查不到的引用**不净化**：
    记一条带路径的问题记录交调用方留档，可见但不假装它存在。
    """
    from shared.presentation_contract import ref_uid
    _ent = {"beats": [], "cards": [], "voice": []}
    _seen: set = set()
    _blocked: list = []

    def _add(kind, uid, why) -> None:
        _u = str(uid or "")
        if not _u:
            return
        _block = _KIND_BLOCK.get(str(kind))
        if _block is None:
            _blocked.append(_rec("repair_slot_carrier_kind_unknown", _u,
                                 "%s 引用了未知载体种类 %r（合法：%s）"
                                 % (why, kind, sorted(_KIND_BLOCK)), kind))
            return
        if (_block, _u) in _seen:
            return
        _seen.add((_block, _u))
        if _block == "voice":
            _b = _voice_brief(view, kind, _u)
        elif _block == "cards":
            _b = _card_brief(view, _u)
        else:
            _b = _beat_brief(view, _u)
        if not _b:
            _blocked.append(_rec("repair_slot_carrier_missing", _u,
                                 "%s 引用的%s %r **不在基线视图里**——不把它净化掉，"
                                 "也不拿别的种类的身份顶替"
                                 % (why, _BLOCK_CN[_block], _u), _u))
            return
        _ent[_block].append((str(kind), _u) if _block == "voice" else _u)

    for _s in slots or []:
        _sid = str(_s.get("slot_id") or "")
        _is_card = str(_s.get("kind") or "") == "card_text"
        for _u in _s.get("target_uids") or []:
            _add("screen_card" if _is_card else "visual", _u,
                 "槽位 %s 的可选目标" % _sid)
        for _u in _s.get("insert_positions") or []:
            if _u:
                _add("visual", _u, "槽位 %s 的插入位置" % _sid)
        _vu = str(_s.get("unit_uid") or "")
        if _vu:
            _add(str(_s.get("unit_kind") or ""), _vu,
                 "槽位 %s 的声音单位" % _sid)
        for _u in _s.get("voice_target_uids") or []:
            _vk, _ = _voice_unit_of(view, _u)
            if _vk:
                _add(_vk, _u, "槽位 %s 的候选声音" % _sid)
        # **受影响事实的完整载体闭包**：这条事实现在由哪些载体演出，逐条给出真实正文
        for _x in _s.get("facts") or []:
            _fu = str(_x.get("uid") or "")
            for _c in _x.get("carriers") or []:
                _add(str((_c or {}).get("kind") or ""), ref_uid(_c),
                     "事实 %s 的当前载体" % _fu)
    return _ent, _blocked
def build_editable_scope(view, slots, *, answer=None) -> dict:
    """本轮**允许改什么**的单一事实源（请求与执行器共用同一份）.

    `answer=None`（请求阶段）：列出本轮**可能**发生的全部合法编辑——允许改绑定的
    `allowed_fact_uids`、允许改写正文的 `allowed_rewrite_beat_uids`、只绑不改的
    `allowed_bind_beat_uids`、允许插入的位置、允许改写的卡片、受保护字段与冻结集合、
    以及"目标节拍上还载着哪些**非目标**事实"（`co_carried_facts_by_target`）。

    给了 `answer`（执行阶段）：收敛成**该动作实际授权**的面——
    `bind_visual` 不给正文权限；`rewrite_visual` 只给所选 `target_uid` 的正文权限；
    两者都只给该槽事实的绑定权限。有效权限 = 请求权限 ∩ 回答动作授权。

    纯函数：不读文件、不调模型、不改入参。
    """
    from shared.presentation_contract import ref_uid
    _slots = [_s for _s in (slots or []) if isinstance(_s, dict)]
    _by_sid = {str(_s.get("slot_id")): _s for _s in _slots}
    _facts: set = set()
    _rewrite: set = set()
    _bind: set = set()
    _insert: set = set()
    _cards: set = set()
    _target_beats: set = set()
    _reclass: list = []
    _bind_voice: set = set()
    _narrow_cards: list = []
    _narrow_voices: list = []
    _create_units: list = []
    _create_refs: list = []
    _create_insert: set = set()

    def _reclass_closure(entries):
        """迁移条目 → 需要同步的节拍 `voice_ref` 与事实绑定（只做同内容身份替换）."""
        _beats: set = set()
        _rebind: set = set()
        for _rc in entries or []:
            _vuid = str(_rc.get("uid") or "")
            _vfrom = str(_rc.get("from") or "")
            for _b in (view or {}).get("beats") or []:
                if not isinstance(_b, dict):
                    continue
                _vr = _b.get("voice_ref") or {}
                if ref_uid(_vr) == _vuid and str(_vr.get("kind") or "") == _vfrom:
                    _beats.add(str(_b.get("uid") or ""))
            for _b in (view or {}).get("fact_bindings") or []:
                if not isinstance(_b, dict):
                    continue
                for _c in _b.get("carriers") or []:
                    if ref_uid(_c) == _vuid and str(_c.get("kind") or "") == _vfrom:
                        _rebind.add(str(_b.get("fact_uid") or ""))
                        break
        return _beats, _rebind

    for _s in _slots:
        _acts = {str(_a) for _a in (_s.get("allowed_actions") or [])}
        if _s.get("kind") == "voice_kind":
            _rc = _s.get("reclassify")
            if isinstance(_rc, dict):
                _reclass.append(dict(_rc))
            continue
        if _s.get("kind") == "card_text":
            _cid = str(_s.get("card_id") or "")
            if _cid:
                _cards.add(_cid)
                _narrow_cards.append({
                    "card_id": _cid,
                    "original_text": str(_s.get("original_text") or "")})
            continue
        if _s.get("kind") == "voice_text":
            _vu = str(_s.get("unit_uid") or "")
            if _vu:
                _narrow_voices.append({
                    "uid": _vu, "kind": str(_s.get("unit_kind") or ""),
                    "original_text": str(_s.get("original_text") or "")})
            continue
        _fu = str(_s.get("fact_uid") or "")
        if _fu:
            _facts.add(_fu)
        if ACT_BIND_VOICE in _acts:
            _bind_voice |= {str(x) for x in (_s.get("voice_target_uids") or [])}
        if ACT_CREATE in _acts:
            # 新建画面本轮**不在收紧范围**（插入是后续包）：用 `"*"` 表示"允许插入"，
            # 只保留"不许删除/重排既有节拍"这一条。
            _insert.add("*")
        if ACT_CREATE_VOICE in _acts:
            _target_beats |= {str(x) for x in (_s.get("voice_existing_beat_uids") or [])}
            if _s.get("voice_new_allowed"):
                _create_insert |= {str(x) for x in (_s.get("insert_positions") or [])}
        for _t in _s.get("target_uids") or []:
            _t = str(_t)
            if ACT_REWRITE in _acts:
                _rewrite.add(_t)
                _target_beats.add(_t)
            if ACT_BIND in _acts:
                _bind.add(_t)
                _target_beats.add(_t)
    # 同载保护：绑在**目标节拍**上的其他事实（不是本轮的目标）
    _co: dict = {}
    for _b in (view or {}).get("fact_bindings") or []:
        if not isinstance(_b, dict):
            continue
        _fu = str(_b.get("fact_uid") or "")
        if _fu in _facts:
            continue
        for _c in _b.get("carriers") or []:
            _t = str(ref_uid(_c))
            if _t in _target_beats:
                _co.setdefault(_t, []).append(_fu)
    _hk = (view or {}).get("hook_bindings") or {}
    _hook = _hk if any(str(ref_uid(_c)) in _target_beats
                       for _c in (_hk.get("carriers") or [])) else {}
    if isinstance(answer, dict):
        _ef, _er, _eb, _ei, _ec = set(), set(), set(), set(), set()
        _ar, _abv = [], set()
        _anc, _anv = [], []
        _acu, _acr, _aci = [], [], set()
        for _it in answer.get("answers") or []:
            if not isinstance(_it, dict):
                continue
            _s = _by_sid.get(str(_it.get("slot_id") or ""))
            if _s is None:
                continue
            _act = str(_it.get("action") or "")
            if _s.get("kind") == "voice_kind":
                _rc = _s.get("reclassify") or {}
                if _act == ACT_RECLASSIFY and isinstance(_rc, dict):
                    _ar.append(dict(_rc))
                continue
            if _s.get("kind") == "card_text":
                if _act == ACT_NARROW_CARD and str(_s.get("card_id") or "") in _cards:
                    _ec.add(str(_s.get("card_id")))
                    _anc.append({"card_id": str(_s.get("card_id") or ""),
                                 "original_text": str(_s.get("original_text") or "")})
                continue
            if _s.get("kind") == "voice_text":
                if _act == ACT_NARROW_VOICE:
                    _anv.append({"uid": str(_s.get("unit_uid") or ""),
                                 "kind": str(_s.get("unit_kind") or ""),
                                 "original_text": str(_s.get("original_text") or "")})
                continue
            if _act == ACT_CREATE_VOICE:
                _kind = str(_it.get("voice_kind") or "")
                _uid = _create_voice_temp_uid(_s)
                _vtxt = str(_it.get("text") or "")
                _acu.append({
                    "uid": _uid, "kind": _kind, "text": _vtxt,
                    "source": ({"text": _vtxt} if _kind == "narration" else {})})
                if str(_it.get("placement") or "") == "existing":
                    _acr.append({"beat_uid": str(_it.get("beat_uid") or ""),
                                 "kind": _kind, "to_temp_uid": _uid})
                elif str(_it.get("placement") or "") == "new":
                    _anchor = str(_it.get("insert_after_uid") or "")
                    _aci.add(_anchor)
                    _ei.add(_anchor)
                _ef.add(str(_s.get("fact_uid") or ""))
                continue
            _tgt = str(_it.get("target_uid") or "")
            if _act == ACT_REWRITE and _tgt in _rewrite:
                _er.add(_tgt)
                _ef.add(str(_s.get("fact_uid") or ""))
            elif _act == ACT_BIND and _tgt in _bind:
                _eb.add(_tgt)
                _ef.add(str(_s.get("fact_uid") or ""))
            elif _act == ACT_BIND_VOICE and _tgt in {
                    str(x) for x in (_s.get("voice_target_uids") or [])}:
                _abv.add(_tgt)
                _ef.add(str(_s.get("fact_uid") or ""))
            elif _act == ACT_CREATE and ACT_CREATE in {str(_a) for _a in
                                                       (_s.get("allowed_actions") or [])}:
                _ei.add("*")
                _ef.add(str(_s.get("fact_uid") or ""))
        _facts, _rewrite, _bind, _insert, _cards = _ef, _er, _eb, _ei, _ec
        _reclass, _bind_voice = _ar, _abv
        _narrow_cards, _narrow_voices = _anc, _anv
        _create_units, _create_refs, _create_insert = _acu, _acr, _aci
    _voice_beats, _rebind_facts = _reclass_closure(_reclass)
    _voice_beats |= {str(_r.get("beat_uid") or "") for _r in _create_refs
                     if str(_r.get("beat_uid") or "")}
    return {
        "phase": "effective" if isinstance(answer, dict) else "request",
        "allowed_fact_uids": sorted(x for x in _facts if x),
        "allowed_rewrite_beat_uids": sorted(_rewrite),
        "allowed_bind_beat_uids": sorted(_bind),
        "allowed_insert_after_uids": sorted(_insert),
        "allowed_card_ids": sorted(_cards),
        "beat_protected_fields": ["uid", "event_uids", "purpose", "evidence", "source",
                                  "voice_ref"],
        # P1a：声音集合不再整块冻结；未授权的单位仍逐字段冻结（scope_violations 判）。
        "frozen_collections": ["frozen_facts", "frozen_events"],
        "allowed_reclassify_voices": sorted(_reclass,
                                            key=lambda x: str(x.get("uid") or "")),
        "allowed_bind_voice_uids": sorted(_bind_voice),
        "allowed_rebind_fact_uids": sorted(_rebind_facts),
        "allowed_voice_ref_beat_uids": sorted(_voice_beats),
        "allowed_narrow_cards": _narrow_cards,
        "allowed_narrow_voices": _narrow_voices,
        "allowed_create_voice_units": _create_units,
        "allowed_create_voice_refs": _create_refs,
        "allowed_voice_insert_after_uids": sorted(_create_insert),
        "co_carried_facts_by_target": {k: sorted(set(v)) for k, v in _co.items()},
        "protected_hook": _hook,
    }
def slot_request(view, slots, *, limits=None, remaining_calls=None,
                 remaining_sec=None) -> dict:
    """装配槽位请求（**显式版本**；与 delta 请求同源的两个基线摘要）.

    请求里带的是**允许集合本身**：每个槽位的动作、目标、插入位置、事件与来源都由代码
    列出，模型只在这些集合里选。**不要求它重抄实体表、`order` 或哈希**（§5.6 第 2 条）。

    实体**按种类分别给出**（`existing_beats` / `existing_cards` / `existing_voices`）——
    联合承载时模型要同时看到画面、卡片、对白/旁白的**真实正文**，才能决定"缩短哪一部分
    仍然保得住这条主张"（复核 2026-10-08 P1）。
    """
    from shared.presentation_contract import fact_basis_digest, view_digest, fact_binding_policy
    from step01_script_gen.plan_feasibility import planning_resource_context
    # **同一份可编辑范围**：请求里带出去的就是执行器要核的那份（不再各自临时算）。
    _scope = build_editable_scope(view, slots)
    _co = _scope.get("co_carried_facts_by_target") or {}
    protected = [_fact_brief(view, _fu) for _fu in
                 sorted({_f for _v in _co.values() for _f in _v}) if _fact_of(view, _fu)]
    protected_hook = _scope.get("protected_hook") or {}
    context_slots = list(slots or []) + [{'facts': protected}]
    if protected_hook:
        context_slots.append({'facts':[{'uid':'hook','carriers':protected_hook.get('carriers',[])}]})
    _ent, _blocked = _request_entities(view, context_slots)
    _bindings: list = []
    _seen_facts: set = set()
    for _s in slots or []:
        for _x in _s.get("facts") or []:
            _u = str(_x.get("uid") or "")
            if _u and _u not in _seen_facts:
                _seen_facts.add(_u)
                _bindings.append({"fact_uid": _u,
                                  "carriers": _x.get("carriers") or []})
    _out_slots = []
    for _s in slots or []:
        _d = dict(_s)
        if {str(a) for a in (_d.get("allowed_actions") or [])} == {ACT_CREATE_VOICE}:
            # create_voice 专用槽不携带视觉/声音绑定动作的候选字段；新节拍所需的
            # insert_positions / event_uids / voice_landings 保留。
            for _k in ("target_uids", "voice_target_uids", "current_carriers"):
                _d.pop(_k, None)
        _out_slots.append(_d)
    #: 发声预算的**实际数字**（2026-11-05：槽位答复只能看到"要表达什么"，
    #: 看不到"还能讲多久"，于是六个事实各造一条长旁白，总下界 170s / 上限 90s）。
    #: 画面承载不占发声时长——这个差值必须让生产者看到，否则它只能靠猜。
    _voice_used = 0.0
    try:
        from step01_script_gen.plan_feasibility import voice_seconds
        from shared.config import DURATION_MAX_SEC as _dmax
        _units = [{"kind": "dialogue", "text": str(u.get("text") or "")}
                  for u in (view or {}).get("dialogue_units") or []]
        _units += [{"kind": "narration", "text": str(u.get("text") or "")}
                   for u in (view or {}).get("narration_units") or []]
        _voice_used = float(voice_seconds(_units))
        _voice_budget = {"max_sec": float(_dmax), "used_sec": round(_voice_used, 2),
                         "remaining_sec": round(float(_dmax) - _voice_used, 2)}
    except Exception:                                                   # noqa: BLE001
        _voice_budget = {}
    return {
        "schema": SLOT_REQUEST_SCHEMA, "rule_version": REPAIR_RULE_VERSION,
        "base_plan_hash": view_digest(view), "fact_basis_hash": fact_basis_digest(view),
        "limits": dict(limits or {}, remaining_calls=remaining_calls,
                       remaining_sec=remaining_sec),
        "voice_budget": _voice_budget,
        "resources": planning_resource_context(view),
        "frozen_facts": _request_facts(slots),
        "current_bindings": _bindings,
        "binding_policy": fact_binding_policy(view),
        "protected_facts":protected,
        "protected_hook":({'claim':(view.get('plan_basis') or {}).get('end_hook'),
                           'bindings':protected_hook} if protected_hook else {}),
        #: 本轮**可编辑范围**（与执行器同源；`answer` 收敛后的有效范围由 `build_editable_scope(view, slots, answer=…)` 得出）
        "editable_scope": _scope,
        "frozen_events": [str(_e) for _e in (view or {}).get("frozen_events") or []],
        "existing_beats": [_beat_brief(view, _u) for _u in _ent["beats"]],
        "existing_cards": [_card_brief(view, _u) for _u in _ent["cards"]],
        "existing_voices": [_voice_brief(view, _k, _u) for _k, _u in _ent["voice"]],
        #: 引用查不到 / 种类写错时的**带路径记录**（不净化、不静默丢）
        "context_problems": _blocked,
        "slots": _out_slots,
    }
_SLOT_RULE_HEAD = """# 这一轮只做**内容与关系选择**（代码装配增量并派生编号）

对下面**每一个槽位**恰好给一条回答。`slot_id` 必须原样回带，`action` 必须是该槽位
`allowed_actions` 里的一个。**不要**输出增量表、`order`、实体表或任何哈希——那些由代码
按基线装配；也不要把这些值抄回来。

**同一载体只许一个声音**（2026-11-15 实测 run 20261115T131952）：多个槽位**不许把同一个
现有实体**（同一画面/卡片/声音单位）**写成不同内容**——那样整轮拒收。若两条事实确实需要
落在同一画面上，两条回答写**完全一致**的一段合并文本（同时表达两条事实的信息，
代码会自动合并、两条绑定都生效）；合并不了就换不同载体。

各动作要给的字段（**必填/禁用由代码从同一份契约生成**，与随请求下发的结构化声明同源）：
"""
_SLOT_RULE_TAIL = """正文只写内容本身；**不要**写编号说明、解释、示例或 Markdown。事实、原文、事件顺序与
冻结字段都不许改。做不到就**按允许集合选一个最接近的合法动作**，不要自创动作或目标。
不使用的字段**不要出现**（不要给 `null`、不要给空数组凑数）——不适用字段带着值传进来
会被整轮拒收。

# 输出形状（**逐字照这个外壳，别换键名**）

只输出**一个** JSON 对象，顶层**只能**有 `schema` 与 `answers` 两个键：

{"schema": "plan_content_repair.answer.v1", "answers": [{"slot_id": "<原样回带>", "action": "<允许动作>", "…": "该动作的字段"}]}

**不要**输出 `type`、`slot_choices`、`result`、`data` 之类的别的顶层键名，也不要包一层
信封——本通道不会用结构化 schema 约束解码，形状只由这段文字承担，键名写错会被整轮拒收。
"""
#: 每个动作的**语义说明**（人写）；必填/禁用/空值规则由 `ACTION_FIELDS` **派生**，
#: 不在这段文案里重抄一遍（复核 2026-10-08 P2：手写的 schema 与手写的说明会各自漂移）。
_ACT_RULE = {
    ACT_CREATE: ("`text` = 新画面的**可演正文**（描述观众看到什么，不是抄原文）；"
                 "`insert_after_uid` = 插在哪个现有画面之后（`insert_positions` 里选，"
                 "空串 = 排在最后）；`event_index` = 这条画面归属的冻结事件序号"
                 "（1..N，**0 = 不归属任何冻结事件**，回忆/背景画面通常为 0）"),
    ACT_CREATE_VOICE: ("`text` = **整段**取自 `voice_source_spans` 的其中一项（必须与该项"
                       "**完全一致**，不得截短、拼接或改写；候选已按单镜上限切好，多段可选时"
                       "优先较短的整段）——校验按**整段相等**判定，自行截短的子片段会被拒收；"
                       "`voice_kind` = dialogue / narration；`placement` 由**所选整段**决定："
                       "该段 `voice_span_landings.existing_allowed=true` ⇒ 必须 existing"
                       "（`beat_uid` 只能从该段 `existing_beat_uids` 选）；为 false ⇒ 必须 new"
                       "（`insert_after_uid` / `event_index` / `beat_text` 从允许集合选）。"
                       "整槽 `voice_existing_beat_uids` 是各段并集，**不能**代表所选片段。"),
    ACT_BIND: ("`target_uid` = **已经演出**该事实的现有画面（`target_uids` 里选）；"
               "`text` 只能给**空串**"),
    ACT_REWRITE: ("`target_uid` = 要改写的现有承载画面（`target_uids` 里选）；"
                  "`text` = 改写后的画面正文"),
    ACT_NARROW_CARD: "`text` = 从原文截取的**更短且逐字一致**的片段（改后不得超出阅读预算）",
    ACT_NARROW_VOICE: "`text` 必须**逐字照抄**该槽位 `legal_narrow_texts` 中的某一项"
                      "（代码已按逐字、合法切分边界、净缩短与义务保留预先核过）；"
                      "列表之外的任何截取都会被拒收",
    ACT_RECLASSIFY: "只回带 `slot_id` 与动作；迁移方向、目标集合与临时身份由代码从当前"
                    "已准入核验记录派生，**不要**填正文、目标或任何哈希",
    ACT_BIND_VOICE: "`target_uid` = 现有声音单位（`voice_target_uids` 里选）；`text` 只能给"
                    "空串；只替换该事实的单载体绑定，不改声音正文",
    ACT_SPLIT: ("`children` = 2–4 个 `{claim, evidence, carrier_uid}`；claim/evidence 非空，"
                "evidence 必须是父已准入 span 的逐字子串；carrier_uid 只能从"
                " `allowed_carrier_uids` 里选（既有载体，不新建）。不要给 uid/parent_uid/"
                "authority/ledger——这些由代码生成；子载体可以共用，不要求互异。"),
}
def _render_slot_rule(actions=None, slots=None) -> str:
    """选择规则正文——**只渲染本轮槽位实际允许的动作**（逐槽约束）."""
    _allowed = set(actions) if actions is not None else set(ACTIONS)
    _lines = []
    for _act in ACTIONS:
        if _act not in _allowed:
            continue
        if _act == ACT_SPLIT:
            _lines.append("- `%s`：必填 `children`（2–4 个）；%s"
                          % (_act, _ACT_RULE.get(_act, "")))
            continue
        _spec = ACTION_FIELDS.get(_act) or {}
        _req = "、".join("`%s`" % _f for _f in (_spec.get("required") or ())) or "（无）"
        _ban = "、".join("`%s`" % _f for _f in (_spec.get("forbidden") or ()))
        _lines.append("- `%s`：必填 %s；%s%s"
                      % (_act, _req,
                         ("**不许出现** %s；" % _ban) if _ban else "",
                         _ACT_RULE.get(_act, "")))
    _per = []
    for _s in slots or []:
        if not isinstance(_s, dict):
            continue
        _acts = [str(_a) for _a in (_s.get("allowed_actions") or [])]
        _parts = []
        if ACT_CREATE_VOICE in _acts:
            _parts.append("新增声音由**声音本身**承载完整事实；不要用画面正文替代，"
                          "也不要把视觉改写指导套到此槽")
            # S13：逐片段落点规则（整槽 aggregate 集合不能代表所选片段）
            _spl = [x for x in (_s.get("voice_span_landings") or [])
                    if isinstance(x, dict)]
            if _spl:
                _parts.append(
                    "`placement` 按**所选整段的** `voice_span_landings` 判断"
                    "（existing_allowed=true 的片段才能用 existing；为 false 的片段"
                    "必须 placement=new）—— 不要用整槽 `voice_existing_beat_uids` 推断")
            if any(isinstance(_m, dict) and _m.get("source_kind") == "utterance_window"
                   for _m in (_s.get("voice_source_meta") or {}).values()):
                _parts.append(
                    "`voice_source_meta.source_kind=utterance_window` 的候选是一句长发言"
                    "（`parent_span`）里的连续分句：选它时要保证这段话本身仍交代清楚"
                    "该事实缺的那层（说话人、对象、理由），不要只因为短就选")
        if any(_a in (ACT_CREATE, ACT_BIND, ACT_REWRITE) for _a in _acts):
            _parts.append("视觉动作按所选画面正文承载完整事实")
        if ACT_SPLIT in _acts:
            _new_voice = [str(_c.get("uid") or "")
                          for _c in (_s.get("allowed_carrier_uids") or [])
                          if isinstance(_c, dict)
                          and str(_c.get("kind") or "") == "new_voice"]
            if _new_voice:
                _parts.append(
                    "本槽与同事实的 create_voice 槽**在同一回答里一起生效**：先新建那条声音，"
                    "再拆分。父主张的每一层都要落到一个子事实上；已由当前载体表达的那层"
                    "绑当前载体，缺的那层绑 `%s`（即本回答 create_voice 新建的声音）。"
                    "子主张合起来必须完整保留父主张的主体、对象、先后与因果，不得删掉任何一层"
                    % _new_voice[0])
            else:
                _parts.append("拆分只选既有载体，不新建；子载体可共用")
        _per.append("- `%s` 只允许 `%s`%s"
                    % (_s.get("slot_id"), "、".join(_acts),
                       ("：" + "；".join(_parts)) if _parts else ""))
    _out = _SLOT_RULE_HEAD + chr(10).join(_lines)
    if _per:
        _out += "\n\n# 每个槽位只消费自己的权限\n" + chr(10).join(_per)
    if ACT_CREATE_VOICE in _allowed:
        _out += (
            "\n\n# create_voice 的扁平形状（只示例键，不是内容答案）\n"
            "existing："
            '{"slot_id":"<槽位>","action":"create_voice","text":"<逐字片段>",'
            '"voice_kind":"narration","placement":"existing","beat_uid":"<现有节拍>"}\n'
            "new："
            '{"slot_id":"<槽位>","action":"create_voice","text":"<逐字片段>",'
            '"voice_kind":"narration","placement":"new","insert_after_uid":"<锚点>",'
            '"event_index":0,"beat_text":"<可演画面正文>"}\n'
            "`placement` 是字符串（existing/new）；落点字段与它**同级**，"
            "不要嵌套在 `placement` 里。")
    if ACT_SPLIT in _allowed:
        _out += (
            "\n\n# split_fact 的形状（只示例键，不是内容答案）\n"
            '{"slot_id":"<槽位>","action":"split_fact","children":['
            '{"claim":"<子主张>","evidence":"<父 span 的逐字子串>",'
            '"carrier_uid":"<allowed_carrier_uids 里的既有载体>"},'
            '{"claim":"...","evidence":"...","carrier_uid":"..."}]}\n'
            "children 2–4 个；不要给 uid、parent_uid、authority、ledger；"
            "子载体可以共用。")
    return _out + "\n\n" + _SLOT_RULE_TAIL
def slot_prompt(request, novel_text: str = "") -> str:
    """请求 → 实际发出的提示（正文块 + 本轮有效动作规则 + 槽位表）."""
    _body = json.dumps(request, ensure_ascii=False, indent=1)
    _head = ("# 原文（冻结，不许改）\n%s\n" % novel_text) if novel_text else ""
    _slots = [s for s in (request.get("slots") or []) if isinstance(s, dict)]
    _acts = {str(a) for s in _slots for a in (s.get("allowed_actions") or [])}
    _rule = _render_slot_rule(_acts, _slots)
    if (request.get("binding_policy") or {}).get("selection") == "replace":
        _rule += ("\n\n# 旧表示的单载体语义\n"
                  "本模式最多保留 1 条画面载体：替换该事实原有绑定，"
                  "不得扩展为多条并列载体。")
    _vb = request.get("voice_budget") or {}
    if _vb:
        _rule += ("\n\n# 发声预算（本轮实际数字）\n"
                  "已用 %s s / 上限 %s s（剩 %s s）。新增声音**直接吃剩余预算**；"
                  "画面承载不占发声时长，能拍出来就别加旁白/台词。"
                  % (_vb.get("used_sec"), _vb.get("max_sec"), _vb.get("remaining_sec")))
    # S06（2026-11-21 D4）：载体能力表与 delta/view 修订请求同源（呈现协议生成）；
    # 槽位请求同样需要它来解释"哪种载体能承载什么"。
    from shared.presentation_contract import carrier_capability_table
    return ("%s\n# 槽位请求（只在这些集合里选）\n%s\n%s\n\n%s"
            % (_head, _body, _rule, carrier_capability_table()))

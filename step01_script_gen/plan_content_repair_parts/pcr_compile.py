"""Step01 plan_content_repair 拆分件：增量编译落盘：compile_delta/compile_split/事实原文证据拾取。

R4-2.4（2026-12-06）：自 `step01_script_gen/plan_content_repair.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_content_repair.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.plan_content_repair as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations

import copy


from .pcr_common import (
    ACT_BIND_VOICE,
    ACT_CREATE,
    ACT_CREATE_VOICE,
    ACT_RECLASSIFY,
    ACT_REWRITE,
    ACT_SPLIT,
    SPLIT_CHILD_KEYS,
    _bindings_of,
    _carrier_kind_map,
    _fact_of,
    _rec
)
from .pcr_request import (
    _voice_unit_of
)
from .pcr_voice import (
    _create_voice_beat_uid,
    _create_voice_temp_uid,
    _fact_voice_positions,
    _hook_bound,
    _narrow_problems,
    _novel_span,
    _occurrences,
    _overlaps,
    _voice_landing_of,
    _voice_temp_uid
)

def source_spans_by_fact(record) -> dict:
    """**已准入的核验记录** → `fact_uid → 逐字来源片段`.

    新建画面的「原文依据」必须逐字出自原文（`presentation_beat_evidence_not_in_novel`），
    而冻结事实自带的 `evidence` **不保证逐字**（源轴允许核验方引用别的片段）。所以由代码
    从**已准入的那份记录**里取——那些片段是核验方引用、且已经被源轴判过"在本次原文里"
    的；**不要求模型抄原文**（§5.6 第 2 条）。
    """
    _out: dict = {}
    for _x in (record or {}).get("source_support") or []:
        if not isinstance(_x, dict):
            continue
        _spans = [str(_s) for _s in (_x.get("evidence_spans") or []) if str(_s).strip()]
        if _spans:
            _out[str(_x.get("fact_uid") or "")] = _spans
    return _out
def _pick_evidence(slot, wanted, novel_text, view=None, fact_uid="") -> str:
    """新建节拍的「原文依据」：**逐字**优先，谁也不抄原文（§5.6 第 2 条）.

    候选次序：**已准入核验记录里该事实的来源片段** → 槽位自带的证据/来源 →
    该事实**逐字的载体正文**（卡片正文本来就是逐字原文）。三者都拿不到逐字片段时，
    退回槽位证据原样——验收会如实报出来，不在这里编造出处。
    """
    from step01_script_gen.plan_feasibility import _source_norm
    _hay = _source_norm(novel_text or "")
    _cands = list(wanted or []) + [str(slot.get("evidence") or "")]         + [str(_t) for _t in (slot.get("sources") or []) if str(_t)]
    if view is not None and fact_uid:
        from shared.content_verification import all_carrier_texts
        _cands += sorted((str(_t) for _t in all_carrier_texts(view, fact_uid) if str(_t)),
                         key=len, reverse=True)
    for _c in _cands:
        if _c.strip() and (not _hay or _source_norm(_c) in _hay):
            return _c
    return str(slot.get("evidence") or "")
def _slug(value) -> str:
    """稳定 UID → 临时 UID 的**单射**片段（合法字符集内一对一，不做"字符替换"）.

    复核 2026-10-08 P2：旧写法"非字母数字一律换 `_`"**不是单射**——`case.a` 与 `case_a`
    清洗后都变成 `case_a`，于是两条**合法且不同**的槽位被编译成**同一个新实体**；正文
    不同时报 `repair_slot_conflict`（编译器自己制造的冲突，不是模型改了同一个实体）。

    现在的编码：安全字符（字母 / 数字 / `-`）原样保留，**其余每个字符**（含 `_` 本身）
    编成 `_<码点十六进制>_`。`_` 只作为转义定界符出现、转义段内只有十六进制数字 ⇒
    解析唯一 ⇒ 映射**单射**（不同槽位身份永不撞成同一实体）。临时 UID 的正式编号仍由
    既有 codec 派生，本函数只负责"这一步不丢身份"。
    """
    _out: list = []
    for _c in str(value):
        if _c == "-" or _c.isalnum():
            _out.append(_c)
        else:
            _out.append("_%x_" % ord(_c))
    return "".join(_out) or "x"
def compile_delta(view, slots, answer, *, novel_text: str = "",
                  evidence_by_fact=None) -> tuple:
    """槽位回答 → **既有 delta**（`plan_revision.delta.v1`）；`returns (delta, problems)`.

    只改被选择的那几条实体与那几条绑定：**未修改字段一律保留**（节拍的事件归属、出处、
    发声引用、卡片的 `template`/`placement`/`beat_uid`、其余事实的绑定……）。临时 UID、
    最终顺序与身份映射由本函数负责，**不要求模型抄写**。

    多槽落在**同一实体**上：内容一致 ⇒ 合并（同一事务）；内容不同 ⇒ **拒收并回灌**
    （`repair_slot_conflict`），不静默让后者覆盖前者。

    `novel_text` / `evidence_by_fact`（`source_spans_by_fact(记录)`）用于给**新建画面**
    选一条**逐字出自原文**的「原文依据」——要素由代码给，不让模型抄原文。
    """
    from shared.presentation_contract import (DELTA_RULE_VERSION, DELTA_SCHEMA,
                                              KIND_VISUAL, fact_basis_digest,
                                              ref_uid, view_digest, fact_binding_policy)
    _p: list = []
    _by_id = {str(_s.get("slot_id")): _s for _s in (slots or [])}
    _items = {str(_i.get("slot_id")): _i
              for _i in (answer or {}).get("answers") or [] if isinstance(_i, dict)}
    _base_beats = [_b for _b in (view or {}).get("beats") or [] if isinstance(_b, dict)]
    _ids = [str(_b.get("uid") or "") for _b in _base_beats]
    _cards = {str(_c.get("card_id") or _c.get("uid") or ""): _c
              for _c in (view or {}).get("screen_cards") or [] if isinstance(_c, dict)}
    _events = [str(_e) for _e in (view or {}).get("frozen_events") or []]
    _template = copy.deepcopy(_base_beats[0]) if _base_beats else {}
    _beats_up: dict = {}
    _cards_up: dict = {}
    _order = list(_ids)
    _order_changed = False
    _new_at: dict = {}          # 锚点 uid（"" = 末尾）→ 该锚点下的新画面（**按回答顺序**）
    _bindings: dict = {}
    _wrote: dict = {}
    _units_up: dict = {"dialogue": {}, "narration": {}}
    _units_del: dict = {"dialogue": [], "narration": []}
    _voice_order_changed = False
    #: 本轮的声音迁移表 ``(from_kind, old_uid) -> (to_kind, new_uid)``（2026-11-06）
    _reclass_map: dict = {}

    def _claim_write(kind, uid, slot_id, payload) -> str:
        """同一实体被两个槽写：`"new"` 写一次 / `"same"` 复用（**该槽的关系照旧要应用**）
        / `"conflict"` 整轮拒收.

        复核 2026-10-08 P1：旧写法返回 `False` 后直接 `continue`，于是"正文一致"的第二个
        槽**连它自己那条绑定也一起丢了**（f02/f05 共享 b01 时 delta 里只剩 f02）。实体写入
        的去重与**每槽的关系修改是两件事**——去重只决定"这条实体写几次"。
        """
        _prev = _wrote.get((kind, uid))
        if _prev is None:
            _wrote[(kind, uid)] = (slot_id, payload)
            return "new"
        if _prev[1] == payload:
            return "same"
        _p.append(_rec("repair_slot_conflict", slot_id,
                       "%s %s 被两个槽写成不同内容（%s / %s）——不许后者覆盖前者。"
                       "若两条事实确需同一载体，两条回答写**完全一致**的合并文本"
                       "（代码会合并、两条绑定都生效）；否则换不同载体"
                       % (kind, uid, _prev[0], slot_id), uid))
        return "conflict"

    def _binding(fact_uid):
        if fact_uid not in _bindings:
            _b = _bindings_of(view, fact_uid)
            _bindings[fact_uid] = copy.deepcopy(_b) if _b else {
                "fact_uid": fact_uid, "carriers": []}
        return _bindings[fact_uid]

    # **按回答顺序遍历**（复核 2026-10-08 P2）：同锚点的相对顺序以 `answers` 的顺序为准，
    # 不是槽位表顺序——否则"同一批槽位、只把回答换序"编译出来的顺序不变，模型明确表达
    # 的先后就被丢掉了。
    _seq = [(str(_i.get("slot_id")), _i) for _i in (answer or {}).get("answers") or []
            if isinstance(_i, dict) and str(_i.get("slot_id")) in _by_id]
    for _sid, _it in _seq:
        _slot = _by_id[_sid]
        _act = str(_it.get("action") or "")
        _txt = str(_it.get("text") or "")
        if _slot.get("kind") == "voice_kind":
            _rc = _slot.get("reclassify") if isinstance(_slot.get("reclassify"), dict) else {}
            _old = str(_rc.get("uid") or "")
            _from = str(_rc.get("from") or "")
            _to = str(_rc.get("to") or "")
            if _act != ACT_RECLASSIFY or _from not in ("dialogue", "narration") \
                    or _to not in ("dialogue", "narration") or _from == _to:
                _p.append(_rec("repair_voice_reclassify_invalid", _sid,
                               "声音迁移槽的方向/动作不合法", _old))
                continue
            _vk, _vu = _voice_unit_of(view, _old)
            if _vk != _from:
                _p.append(_rec("repair_slot_target_missing", _sid,
                               "槽位指向的声音 %r 不在 %s 集合里" % (_old, _from), _old))
                continue
            _hk = (view or {}).get("hook_bindings") or {}
            _hook_uids = {str(x) for x in (_hk.get("spoken_uids") or [])}
            _hook_car = any(isinstance(_c, dict) and ref_uid(_c) == _old
                            and str(_c.get("kind") or "") == _from
                            for _c in (_hk.get("carriers") or []))
            if _old in _hook_uids or _hook_car:
                _p.append(_rec("repair_voice_hook_bound", _sid,
                               "声音 %r 被 hook 引用，不允许迁移；hook 整块冻结" % _old,
                               _old))
                continue
            _text = str(_vu.get("text") or "")
            if _from == "dialogue" and _to == "narration":
                _span = _novel_span(_text, novel_text)
                if not _span:
                    _p.append(_rec("repair_voice_source_not_found", _sid,
                                   "对白迁旁白要求正文在原文中逐字存在，取不到包含它的"
                                   "连续区间：%r" % _text, _old))
                    continue
                _source = {"text": _span}
            else:
                _source = {}
            _new_uid = str(_rc.get("to_temp_uid") or _voice_temp_uid(_old))
            if _claim_write("声音迁移", _old, _sid,
                            (_from, _to, _text)) == "conflict":
                continue
            _units_del[_from].append(_old)
            _units_up[_to][_new_uid] = {"uid": _new_uid, "text": _text,
                                        "source": _source}
            _reclass_map[(_from, _old)] = (_to, _new_uid)
            for _b in _base_beats:
                _vr = _b.get("voice_ref") or {}
                if ref_uid(_vr) == _old and str(_vr.get("kind") or "") == _from:
                    _nb = copy.deepcopy(_beats_up.get(str(_b.get("uid") or "")) or _b)
                    _nb["voice_ref"] = {"kind": _to, "uid": _new_uid}
                    _beats_up[str(_b.get("uid") or "")] = _nb
            for _fb in (view or {}).get("fact_bindings") or []:
                if not isinstance(_fb, dict):
                    continue
                _cars = _fb.get("carriers") or []
                if not any(isinstance(_c, dict) and ref_uid(_c) == _old
                           and str(_c.get("kind") or "") == _from for _c in _cars):
                    continue
                _fu = str(_fb.get("fact_uid") or "")
                _b = _binding(_fu)
                _b["carriers"] = [
                    ({"kind": _to, "uid": _new_uid}
                     if isinstance(_c, dict) and ref_uid(_c) == _old
                     and str(_c.get("kind") or "") == _from else _c)
                    for _c in (_b.get("carriers") or [])]
            _voice_order_changed = True
            continue
        if _slot.get("kind") == "voice_text":
            _uid = str(_slot.get("unit_uid") or "")
            _vk, _vu = _voice_unit_of(view, _uid)
            if _vk is None:
                _p.append(_rec("repair_slot_target_missing", _sid,
                               "槽位指向的声音 %r 不在基线视图里" % _uid, _uid))
                continue
            _orig = str(_vu.get("text") or "")
            _src = str((_vu.get("source") or {}).get("text") or "")
            _np = _narrow_problems(
                _slot, _txt, original=_orig, kind=_vk, novel_text=novel_text,
                source_texts=[_src] if _src else [])
            if _np:
                _p.extend(_np)
                continue
            if _claim_write("声音收窄", _uid, _sid, _txt) == "conflict":
                continue
            _new = copy.deepcopy(_vu)
            _new["text"] = _txt
            _units_up[_vk][_uid] = _new
            continue
        if _slot.get("kind") == "card_text":
            _cid = str(_slot.get("card_id") or "")
            _card = _cards.get(_cid)
            if _card is None:
                _p.append(_rec("repair_slot_target_missing", _sid,
                               "槽位指向的卡片 %r 不在基线视图里" % _cid, _cid))
                continue
            _orig = str(_card.get("text") or "")
            _srcs = [_orig] + [str(_sp.get("text") or "")
                               for _sp in (_card.get("source_spans") or [])
                               if isinstance(_sp, dict)]
            _np = _narrow_problems(_slot, _txt, original=_orig, kind="card",
                                   novel_text=novel_text, source_texts=_srcs)
            if _np:
                _p.extend(_np)
                continue
            if _claim_write("卡片", _cid, _sid, _txt) == "conflict":
                continue
            _new = copy.deepcopy(_card)
            _new["text"] = _txt
            _cards_up[_cid] = _new
            continue
        _fu = str(_slot.get("fact_uid") or "")
        if _act == ACT_BIND_VOICE:
            _tgt = str(_it.get("target_uid") or "")
            _vk, _ = _voice_unit_of(view, _tgt)
            if _vk is None:
                _p.append(_rec("repair_slot_target_missing", _sid,
                               "槽位选择的声音 %r 不在基线视图里" % _tgt, _tgt))
                continue
            if not _fu:
                continue
            if _claim_write("声音绑定", _fu, _sid, _tgt) == "conflict":
                continue
            _binding(_fu)["carriers"] = [{"kind": _vk, "uid": _tgt}]
            continue
        _beat = None
        if _act == ACT_CREATE_VOICE:
            _kind = str(_it.get("voice_kind") or "")
            _place = str(_it.get("placement") or "")
            _vuid = _create_voice_temp_uid(_slot)
            _src = {"text": _txt} if _kind == "narration" else {}
            if _kind not in ("dialogue", "narration"):
                _p.append(_rec("repair_create_voice_kind", _sid,
                               "声音类型必须是 dialogue/narration", _kind))
                continue
            _landing = _voice_landing_of(_slot, _txt)
            if not _landing:
                _p.append(_rec("repair_create_voice_not_in_source", _sid,
                               "所选声音片段不是已授权的逐字来源", _txt))
                continue
            # C（2026-11-22）：同一事实、同一处原话再建一条声音 + 节拍只会重复已表达的
            # 部分（实跑 14→18 个节拍）。按**原文位置重叠**判定，不按文字相同；整轮拒收、
            # 基线不动。另一事实或另一处原文的同句不受影响。
            if _fu and _overlaps(_occurrences(_txt, novel_text),
                                 _fact_voice_positions(view, _fu, novel_text)):
                _p.append(_rec("repair_create_voice_duplicates_carrier", _sid,
                               "所选片段与事实 %s 当前声音载体是同一处原话——再建一条"
                               "只会重复已表达的部分；缺的那层要来自另一处原话" % _fu,
                               _txt))
                continue
            _land_beats = [str(_x) for _x in (_landing.get("beat_uids") or [])]
            if _claim_write("声音", _vuid, _sid, _txt) == "conflict":
                continue
            _units_up[_kind][_vuid] = {"uid": _vuid, "text": _txt, "source": _src}
            _voice_order_changed = True
            if _place == "existing":
                _bid = str(_it.get("beat_uid") or "")
                if _bid not in _land_beats:
                    _p.append(_rec("repair_create_voice_landing_mismatch", _sid,
                                   "节拍 %s 与所选片段 %r 的原文区间不重叠（可用 %s）"
                                   % (_bid, _txt, _land_beats), _bid))
                    continue
                _beat0 = next((_b for _b in _base_beats
                               if str(_b.get("uid") or "") == _bid), None)
                if _beat0 is None:
                    _p.append(_rec("repair_slot_target_missing", _sid,
                                   "槽位选择的已有节拍 %r 不在基线视图里" % _bid, _bid))
                    continue
                _vr = _beat0.get("voice_ref") or {}
                if str(_vr.get("kind") or "") not in ("", "visual"):
                    _p.append(_rec("repair_create_voice_beat_occupied", _sid,
                                   "节拍 %s 已有声音引用，不能覆盖" % _bid, _bid))
                    continue
                if _hook_bound(view, "visual", _bid):
                    _p.append(_rec("repair_create_voice_hook_bound", _sid,
                                   "节拍 %s 属于 hook 保护范围" % _bid, _bid))
                    continue
                _beat = copy.deepcopy(_beat0)
                _beat["voice_ref"] = {"kind": _kind, "uid": _vuid}
                _beats_up[_bid] = _beat
            elif _place == "new":
                if _land_beats:
                    _p.append(_rec("repair_create_voice_existing_available", _sid,
                                   "所选片段已有合法落点 %s，不允许新建节拍"
                                   % _land_beats))
                    continue
                _anchor = str(_it.get("insert_after_uid") or "")
                _buid = _create_voice_beat_uid(_slot)
                _ei = int(_it.get("event_index") or 0)
                _ev = [_events[_ei - 1]] if 1 <= _ei <= len(_events) else []
                _beat = copy.deepcopy(_template)
                _beat.update({
                    "uid": _buid, "text": str(_it.get("beat_text") or ""),
                    "purpose": str(_slot.get("claim") or ""),
                    # 新节拍的原文依据优先取**本条新声音自己的逐字原话**（上面已核过
                    # 是授权来源）；否则复合事实会拿到另一处原话（M07 ch1：新台词节拍
                    # 的依据成了「没什么事……」）。
                    "evidence": _pick_evidence(
                        _slot, [_txt] + list((evidence_by_fact or {}).get(_fu) or []),
                        novel_text, view=view, fact_uid=_fu),
                    "event_uids": _ev, "source": {},
                    "voice_ref": {"kind": _kind, "uid": _vuid}})
                _claim_write("画面", _buid, _sid, _beat["text"])
                _beats_up[_buid] = _beat
                _new_at.setdefault(_anchor, []).append(_buid)
                _order_changed = True
            else:
                _p.append(_rec("repair_create_voice_placement", _sid,
                               "落点必须是 existing/new", _place))
                continue
            if _fu:
                _b = _binding(_fu)
                _car = {"kind": _kind, "uid": _vuid}
                _pol = fact_binding_policy(view)
                if str(_pol.get("selection") or "") == "replace" \
                        or int(_pol.get("max_carriers") or 0) <= 1:
                    _b["carriers"] = [_car]
                elif not any(isinstance(_c, dict)
                             and str(_c.get("kind") or "") == _kind
                             and str(_c.get("uid") or "") == _vuid
                             for _c in (_b.get("carriers") or [])):
                    _b.setdefault("carriers", []).append(_car)
            continue
        if _act == ACT_CREATE:
            _uid = "new:visual:%s" % _slug(_sid or _fu)
            _ei = int(_it.get("event_index") or 0)
            _ev = [_events[_ei - 1]] if 1 <= _ei <= len(_events) else []
            _beat = copy.deepcopy(_template)
            _beat.update({"uid": _uid, "text": _txt,
                          "purpose": str(_slot.get("claim") or ""),
                          "evidence": _pick_evidence(
                              _slot, (evidence_by_fact or {}).get(_fu), novel_text,
                              view=view, fact_uid=_fu),
                          "event_uids": _ev, "source": {},
                          "voice_ref": {"kind": KIND_VISUAL, "beat_uid": _uid}})
            if _claim_write("画面", _uid, _sid, _txt) == "conflict":
                continue
            _beats_up[_uid] = _beat
            # **同锚点的相对顺序由回答顺序定**（复核 2026-10-08 P2）：旧写法每来一个
            # 就 `insert(pos+1)`，后到的反而排在前面——同一锚点插两个画面时**编译期
            # 制造了事件回退**（真实应用器 `view_event_order_reversed`）。这里只登记，
            # 最后按回答顺序**一次性**生成最终 order。
            _new_at.setdefault(str(_it.get("insert_after_uid") or ""), []).append(_uid)
            _order_changed = True
        else:
            _tgt = str(_it.get("target_uid") or "")
            _src = next((_b for _b in _base_beats if str(_b.get("uid") or "") == _tgt), None)
            if _src is None:
                _p.append(_rec("repair_slot_target_missing", _sid,
                               "槽位选择的目标画面 %r 不在基线视图里" % _tgt, _tgt))
                continue
            if _act == ACT_REWRITE:
                if _claim_write("画面", _tgt, _sid, _txt) == "conflict":
                    continue
                _beat = copy.deepcopy(_beats_up.get(_tgt) or _src)
                _beat["text"] = _txt
                _beats_up[_tgt] = _beat
            else:
                _beat = _src
        if _beat is None or not _fu:
            continue
        _b = _binding(_fu)
        if fact_binding_policy(view)['selection']=='replace':
            _b['carriers']=[{'kind':KIND_VISUAL,'beat_uid':str(_beat.get('uid') or '')}]
            continue
        _exists = any(isinstance(_c, dict) and str(_c.get("kind") or "") == KIND_VISUAL
                      and str(_c.get("beat_uid") or _c.get("uid") or "")
                      == str(_beat.get("uid") or "")
                      for _c in (_b.get("carriers") or []))
        if not _exists:
            _b.setdefault("carriers", []).append(
                {"kind": KIND_VISUAL, "beat_uid": str(_beat.get("uid") or "")})
    # **跨槽一致性：迁移后的残留引用**（2026-11-06 实跑根因）
    # 同一轮里"把 d01 迁到旁白"和"把事实绑到 d01"同时出现时，绑定动作拿到的是迁移前
    # 的身份（或迁移前的 base 视图），编译出来的 delta 会引用已不存在的 dialogue d01，
    # 应用器判 `view_binding_dangling`；模型照同一份答案重试 3 次全被拒。
    # 迁移是**同一条声音换集合**、目标唯一，这里按迁移表把残留引用改写成新身份。
    if _reclass_map:
        def _remap(_c):
            if not isinstance(_c, dict):
                return _c
            _key = (str(_c.get("kind") or ""), ref_uid(_c))
            if _key not in _reclass_map:
                return _c
            _to_k, _to_u = _reclass_map[_key]
            return {"kind": _to_k, "uid": _to_u}
        for _b in _bindings.values():
            _b["carriers"] = [_remap(_c) for _c in (_b.get("carriers") or [])]
    if _p:
        return None, _p
    if _order_changed:
        # 一次生成最终顺序：原顺序展开，新画面插到各自锚点之后（同锚点按回答顺序）
        _final: list = []
        for _u in _ids:
            _final.append(_u)
            _final.extend(_new_at.get(_u, []))
        _final.extend(_new_at.get("", []))          # 空串锚点 = 排在最后
        _order = _final
    _final_d: list = []
    _final_n: list = []
    if _voice_order_changed:
        _new_beats = {str(b.get("uid") or ""): b for b in _base_beats}
        _new_beats.update({str(b.get("uid") or ""): b for b in _beats_up.values()
                           if isinstance(b, dict)})
        _pos = {u: i for i, u in enumerate(_order)}

        def _host_pos(_u):
            _unit_uid = str(_u.get("uid") or "")
            _best = None
            for _b in _new_beats.values():
                if ref_uid(_b.get("voice_ref")) == _unit_uid:
                    _i = _pos.get(str(_b.get("uid") or ""), len(_pos))
                    if _best is None or _i < _best:
                        _best = _i
            return _best if _best is not None else len(_pos)

        def _final_units(_kind):
            _base = [copy.deepcopy(u) for u in (view.get(_kind + "_units") or [])
                     if isinstance(u, dict)]
            _del = set(_units_del[_kind])
            _after = [u for u in _base if str(u.get("uid") or "") not in _del]
            _after.extend(copy.deepcopy(u) for u in _units_up[_kind].values())
            return [u for _, u in sorted(
                enumerate(_after), key=lambda p: (_host_pos(p[1]), p[0]))]

        _final_d = _final_units("dialogue")
        _final_n = _final_units("narration")
    _delta = {"schema": DELTA_SCHEMA, "rule_version": DELTA_RULE_VERSION,
              "base_plan_hash": view_digest(view),
              "fact_basis_hash": fact_basis_digest(view)}
    _ups: dict = {}
    if _beats_up:
        _ups["beats"] = list(_beats_up.values())
    if _cards_up:
        _ups["screen_cards"] = list(_cards_up.values())
    for _k in ("dialogue", "narration"):
        if _units_up[_k]:
            _ups[_k + "_units"] = list(_units_up[_k].values())
    if _ups:
        _delta["upsert"] = _ups
    _del_out: dict = {}
    for _k in ("dialogue", "narration"):
        if _units_del[_k]:
            _del_out[_k + "_units"] = list(_units_del[_k])
    if _del_out:
        _delta["delete"] = _del_out
    _ord: dict = {}
    if _order_changed:
        _ord["beats"] = _order
    if _voice_order_changed:
        _ord["dialogue_units"] = [str(u.get("uid") or "") for u in _final_d]
        _ord["narration_units"] = [str(u.get("uid") or "") for u in _final_n]
    if _ord:
        _delta["order"] = _ord
    if _bindings:
        _delta["fact_bindings"] = list(_bindings.values())
    return _delta, []
def compile_split(view, base_plan, slot, answer, *, record, novel_text="",
                  carrier_view=None, carrier_alias=None) -> tuple:
    """把拆分槽回答编译成事务输入：`(split_ops, ledger, scope, problems)`.

    - 子 uid、载体 kind、scope、authority、账本全由代码生成；
    - `base_digest` 必须按**投影后的计划**算（`plan_digest_of(plan_from_view(view))`），
      并与 `base_plan`、R0 `plan_digest` 三方一致；
    - 子载体可以共用（D 只要求每个子事实有一个载体）；
    - 父证据 span 只从 R0 的 `source_support` 取，不接受调用方另给一份。

    `carrier_view` / `carrier_alias`（2026-11-22，「新建声音 + 拆分」）：授权与摘要仍按
    `view`（V0）与 R0 核；子载体按 `carrier_view`（V1，含本轮新建声音）核存在与种类。
    `carrier_alias` 把槽位里给模型看的临时 uid 映射成 V1 的最终 uid（由 delta 应用的
    `mapping` 给出，不猜）。两者缺省时行为与改动前一致。
    """
    from shared import content_verification as _cv
    from shared import fact_split as _fs
    from shared import presentation_contract as _pc
    from step01_script_gen import source_revision as _sr

    _p: list = []
    _slot = slot if isinstance(slot, dict) else {}
    _sid = str(_slot.get("slot_id") or "")
    _parent = str(_slot.get("fact_uid") or "")
    if str(_slot.get("kind") or "") != "split_fact":
        return None, None, None, [_rec("repair_split_slot_kind", _sid,
                                       "compile_split 只接受 kind=split_fact 的槽")]
    if not isinstance(answer, dict):
        return None, None, None, [_rec("repair_answer_not_object", _sid,
                                       "拆分回答必须是对象")]
    _items = [x for x in (answer.get("answers") or [])
              if isinstance(x, dict) and str(x.get("slot_id") or "") == _sid]
    if len(_items) != 1:
        return None, None, None, [_rec("repair_answer_slot_unanswered", _sid,
                                       "拆分槽必须恰好回答一次（当前 %d 次）" % len(_items))]
    _item = _items[0]
    if str(_item.get("action") or "") != ACT_SPLIT:
        return None, None, None, [_rec("repair_answer_action_not_allowed", _sid,
                                       "拆分槽只接受 action=split_fact")]
    try:
        _base_view_plan = _pc.plan_from_view(view)
    except _pc.PresentationContractError as _exc:
        return None, None, None, list(_exc.problems)
    _base_digest = _cv.plan_digest_of(_base_view_plan)
    if isinstance(base_plan, dict) and _cv.plan_digest_of(base_plan) != _base_digest:
        return None, None, None, [_rec(
            "split_base_digest_mismatch", _sid,
            "base_plan 摘要与当前视图投影后的计划摘要不一致——拒绝跨基线拆分")]
    if not isinstance(record, dict) or str(record.get("status") or "") != "ok":
        return None, None, None, [_rec("repair_split_authority_missing", _sid,
                                       "拆分需要 status=ok 的已准入 R0 记录")]
    if str(record.get("plan_digest") or "") != _base_digest:
        return None, None, None, [_rec(
            "split_base_digest_mismatch", _sid,
            "R0 plan_digest 与当前计划摘要不一致（不能拿旧记录授权新基线）")]
    _novel_digest = str(record.get("novel_digest") or "")
    if len(_novel_digest) != 64 or any(ch not in "0123456789abcdef"
                                       for ch in _novel_digest):
        return None, None, None, [_rec("repair_split_authority_missing", _sid,
                                       "R0 缺合法 novel_digest")]
    _facts = {str(x.get("fact_uid") or ""): x for x in (record.get("facts") or [])
              if isinstance(x, dict)}
    _src = {str(x.get("fact_uid") or ""): x
            for x in (record.get("source_support") or []) if isinstance(x, dict)}
    _fv = str((_facts.get(_parent) or {}).get("verdict") or "")
    _sv = str((_src.get(_parent) or {}).get("verdict") or "")
    _spans = [str(x) for x in ((_src.get(_parent) or {}).get("evidence_spans") or [])
              if str(x).strip()]
    if _fv not in ("partial", "unknown"):
        _p.append(_rec("repair_split_parent_display", _sid,
                       "父事实展示轴必须是 partial/unknown（当前 %r）" % _fv))
    if _sv != "supported":
        _p.append(_rec("repair_split_source_unsupported", _sid,
                       "父事实来源轴必须是 supported（当前 %r）" % _sv))
    if not _spans:
        _p.append(_rec("repair_split_spans_missing", _sid,
                       "父事实没有已准入 evidence_spans"))
    _parent_fact = _fact_of(view, _parent)
    if not _parent_fact:
        _p.append(_rec("repair_split_parent_missing", _sid,
                       "父事实 %r 不在视图里" % _parent))
    if _p:
        return None, None, None, _p
    _kids = _item.get("children")
    if not isinstance(_kids, list):
        return None, None, None, [_rec("repair_split_children_not_list", _sid,
                                       "children 必须是数组")]
    _min = int(_slot.get("min_children") or 2)
    _max = int(_slot.get("max_children") or 4)
    if not _min <= len(_kids) <= _max:
        return None, None, None, [_rec(
            "repair_split_children_out_of_range", _sid,
            "拆分只接受 %d–%d 个子事实（当前 %d）" % (_min, _max, len(_kids)))]
    _kind_map = _carrier_kind_map(carrier_view if isinstance(carrier_view, dict) else view)
    _alias = {str(k): str(v) for k, v in (carrier_alias or {}).items() if str(k) and str(v)}
    _allowed_cars = {str((_c or {}).get("uid") or "")
                     for _c in (_slot.get("allowed_carrier_uids") or [])
                     if isinstance(_c, dict)}
    _children: list = []
    for _i, _kid in enumerate(_kids, 1):
        if not isinstance(_kid, dict):
            _p.append(_rec("repair_split_child_invalid", _sid,
                           "children[%d] 必须是对象" % (_i - 1)))
            continue
        _extra = sorted(set(_kid) - set(SPLIT_CHILD_KEYS))
        if _extra:
            _p.append(_rec("repair_split_child_unknown_field", _sid,
                           "children[%d] 有未知键 %s" % (_i - 1, _extra), _extra))
            continue
        _claim = str(_kid.get("claim") or "")
        _ev = str(_kid.get("evidence") or "")
        _car_answer = str(_kid.get("carrier_uid") or "")
        _car = _alias.get(_car_answer, _car_answer)
        if not _claim.strip() or not _ev.strip():
            _p.append(_rec("repair_split_child_invalid", _sid,
                           "children[%d] 的 claim/evidence 不能为空" % (_i - 1)))
            continue
        if not any(_ev in _s for _s in _spans):
            _p.append(_rec("repair_split_evidence_not_derived", _sid,
                           "children[%d] 的 evidence 不是父已准入 span 的逐字子串"
                           % (_i - 1), _ev))
            continue
        if _car not in _kind_map:
            _p.append(_rec("repair_split_carrier_unknown", _sid,
                           "children[%d] 的载体 %r 不在当前视图" % (_i - 1, _car), _car))
            continue
        if _allowed_cars and _car_answer not in _allowed_cars:
            _p.append(_rec("repair_split_carrier_unknown", _sid,
                           "children[%d] 的载体 %r 不在槽位允许集合" % (_i - 1, _car), _car))
            continue
        _children.append({"uid": "%s.%d" % (_parent, _i), "claim": _claim,
                          "evidence": _ev,
                          "carrier": {"kind": _kind_map[_car], "uid": _car}})
    if _p:
        return None, None, None, _p
    _baseline_claim = None
    _ctx = _sr.context(view)
    if isinstance(_ctx, dict):
        for _row in (_ctx.get("baseline_facts") or []):
            if isinstance(_row, dict) and str(_row.get("uid") or "") == _parent:
                _baseline_claim = str(_row.get("claim") or "")
                break
    _authority = {
        "rule_version": str(record.get("rule_version") or _cv.DEFAULT_RULE_VERSION),
        "plan_digest": _base_digest, "fact_uid": _parent,
        "code": "verify_fact_unsupported", "verdict": _fv}
    _entry = {
        "parent_uid": _parent, "parent_claim": str(_parent_fact.get("claim") or ""),
        "parent_evidence": str(_parent_fact.get("evidence") or ""),
        "parent_evidence_spans": list(_spans),
        "baseline_claim": _baseline_claim, "authority": _authority,
        "children": _children, "narrowed_voices": []}
    _ledger = {
        "version": _fs.VERSION,
        "novel_digest": str(record.get("novel_digest") or ""),
        "novel_text": str(novel_text or ""),
        "base_digest": _base_digest, "splits": [_entry]}
    _scope = {"allowed_split_fact_uids": [_parent],
              "allowed_split_carrier_uids": [c["carrier"]["uid"]
                                             for c in _children]}
    return ({"parent_uid": _parent, "children": copy.deepcopy(_children)},
            _ledger, _scope, [])

"""Step01 plan_content_repair 拆分件：内容槽位盘点：content_slots——计划问题到可表达槽位的适配判定。

R4-2.4（2026-12-06）：自 `step01_script_gen/plan_content_repair.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_content_repair.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.plan_content_repair as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations

import copy


from .pcr_common import (
    ACT_BIND,
    ACT_BIND_VOICE,
    ACT_CREATE,
    ACT_CREATE_VOICE,
    ACT_NARROW_CARD,
    ACT_NARROW_VOICE,
    ACT_RECLASSIFY,
    ACT_REWRITE,
    ACT_SPLIT,
    SLOT_CODE_KIND,
    _beat_uids,
    _card_of,
    _carrier_kind_map,
    _carriers_of,
    _fact_brief,
    _fact_of,
    _facts_of_card,
    _rec,
    _split_authority,
    _split_carrier_choices,
    _visual_carriers,
    path_names_an_entity,
    record_uid
)
from .pcr_request import (
    _voice_source_meta,
    _voice_targets,
    _voice_unit_of
)
from .pcr_voice import (
    _create_voice_temp_uid,
    _cv_texts,
    _fact_voice_positions,
    _hook_bound,
    _legal_narrow_texts,
    _manifest_for_carrier,
    _occurrences,
    _overlaps,
    _voice_existing_beats,
    _voice_landings,
    _voice_source_raw,
    _voice_source_spans,
    _voice_temp_uid
)

def content_slots(view, problems, *, allow_create=True, target_fact_uids=None,
                  verification_record=None, novel_text: str = "",
                  record_admitted: bool = False, allow_split=False,
                  split_target_uids=None) -> dict:
    """问题清单 → 内容槽位；**表达不了的 code 原样列出**（调用方据此整轮改走既有路径）.

    `returns {"slots": [...], "unexpressible": [...], "blocked": [...],
    "covered_codes": [...]}`：

    - **按稳定 UID 归并**：同一 fact / card 上的多条问题合成**一个**槽（多槽改同一实体
      会在编译期变成冲突，归并发生在生成槽位这一步）；
    - 每条槽位带 `allowed_actions` / `target_uids` / `insert_positions` / `event_uids`
      / `sources`——模型只在这几个集合里选；
    - **不猜目标**：没有 UID 的问题（`ref` 为空）视为不可表达。

    ⚠️ **两种"不走槽位"必须分开**（复核 2026-10-08 P2 第 5 条）：

    - `unexpressible`：**问题 code 本身**不在适配器覆盖范围内（类型违约、事件重排……）
      ——实体是好的，只是这个修法槽位接口表达不了 ⇒ 调用方**保留**既有 delta 备用路；
    - `blocked`：**本次诊断指向的修改实体不存在 / 身份写错**（上游记录契约失效）——
      必须返回 `invalid_target`、**零调用**，把责任送回记录生产者。
      旧写法把两者都塞进 `unexpressible`，于是"目标卡 cZZ 不存在"照样落回 delta 发一次
      POST（`§84` 的 P2 第 5 条实测）。
    """
    _facts_seen: list = []
    _cards_seen: list = []
    _voices_seen: list = []
    _split_seen: list = []
    _split_mode = bool(allow_split)
    _split_targets = {str(x) for x in (split_target_uids or []) if str(x)}
    # 只用**已准入**（status=ok）的记录派生迁移方向；失败/未完成记录不授权。
    _rec_in = (verification_record
               if isinstance(verification_record, dict)
               and str(verification_record.get("status") or "") == "ok" else None)
    _slots: list = []
    _bad: list = []
    _blocked: list = []
    _narrow_unavailable: list = []
    _covered: list = []
    _deferred: list = []
    _voice_split: list = []
    _beats = _beat_uids(view)
    from shared.presentation_contract import selectable_visual_beat_uids
    _visual_targets=selectable_visual_beat_uids(view)
    _events = [str(_e) for _e in (view or {}).get("frozen_events") or []]
    for _p in (problems or []):
        _code = str((_p or {}).get("code") or "")
        if _split_mode:
            # 拆分独占轮：只消费目标父的 `verify_fact_unsupported`；其他问题一律
            # deferred（由拆分后的完整验收按新身份重新报告），不生成其他修法槽。
            _uid = record_uid(_p)
            if _code != "verify_fact_unsupported":
                _deferred.append(_code or "无code")
                continue
            if not _uid:
                if path_names_an_entity(_p):
                    _blocked.append(_rec(
                        "repair_slot_target_unknown", "",
                        "拆分问题缺少稳定 UID（`uid`/`ref` 都为空）——生产者必须给出父事实身份"))
                else:
                    _deferred.append(_code)
                continue
            if not _split_targets:
                _blocked.append(_rec(
                    "repair_split_target_required", "",
                    "拆分必须显式给出 target_fact_uids（不猜要拆哪一条事实）"))
                continue
            if _uid not in _split_targets:
                _deferred.append(_code)
                continue
            if _uid in _split_seen:
                continue
            _authority, _ap = _split_authority(view, _uid, _rec_in)
            if _ap:
                _blocked.extend(_ap)
                continue
            _cars = _split_carrier_choices(view)
            if not _cars:
                _blocked.append(_rec(
                    "repair_split_no_carrier", "split:fact:%s" % _uid,
                    "基线视图里没有可复用的既有载体——首包不允许新建载体"))
                continue
            _split_seen.append(_uid)
            _covered.append(_code)
            _slots.append({
                "slot_id": "split:fact:%s" % _uid, "kind": "split_fact",
                "fact_uid": _uid, "card_id": "",
                "problem_codes": [_code],
                "claim": _authority["claim"], "evidence": _authority["evidence"],
                "parent_evidence_spans": list(_authority["spans"]),
                "parent_display": _authority["display"],
                "parent_source": _authority["source"],
                "current_carriers": _carriers_of(view, _uid),
                "allowed_carrier_uids": _cars,
                "allowed_actions": [ACT_SPLIT],
                "target_uids": [], "voice_target_uids": [],
                "insert_positions": [], "current_text": "",
                "min_children": 2, "max_children": 4,
                "facts": [_fact_brief(view, _uid)],
                "event_uids": list(_events),
                "sources": [str(_authority["evidence"] or "")],
            })
            continue
        _kind = SLOT_CODE_KIND.get(_code)
        if _kind is None:
            _bad.append(_code or "无code")
            continue
        _uid = record_uid(_p)
        if not _uid and _kind == "voice_text":
            # 旧计划的生产者按 `narration_lines[索引]` 报来源缺陷但不带 uid；
            # 视图里的 narration_units 与计划同序，索引是显式身份，不是从正文猜编号。
            _idx = (_p or {}).get("index")
            _units = (view or {}).get("narration_units") or []
            if isinstance(_idx, int) and 1 <= _idx <= len(_units):
                _uid = str((_units[_idx - 1] or {}).get("uid") or "")
        if not _uid:
            # **"没有身份可给"与"身份写错"分开**（2026-10-11 真实生产链路实测）：
            # 计划级**聚合**问题（`path` 是裸集合、没有实体索引，如"文字卡合计阅读需求
            # 超预算"）**本来就没有**单个实体可命名 ⇒ 修法槽位在语义上表达不了，
            # 归 `unexpressible`（调用方保留备用路、走一次完整计划修订）。
            # 旧写法把这一类也判 `blocked` ⇒ `STATE_UNKNOWN_TARGET` ⇒ **整轮零调用停止**，
            # 实测把同轮 3 条**身份齐全、可以表达**的卡片问题一起卡死。
            # `path` 已经指向具体实体（含 `[索引]`）却没给 `uid` 的，仍是生产者契约失效。
            if path_names_an_entity(_p):
                _bad.append("%s（缺稳定 UID）" % (_code or "无code"))
                _blocked.append(_rec(
                    "repair_slot_target_unknown", "",
                    "问题 %s 没有给出**稳定 UID**（`uid`/`ref` 都为空）——生产者必须给出"
                    "它要改的那个实体的身份，否则无从知道改谁" % (_code or "无code")))
            else:
                _bad.append("%s（计划级聚合问题，单实体槽位表达不了）" % (_code or "无code"))
            continue
        _covered.append(_code)
        if _kind == "voice_kind":
            _vkind, _vu = _voice_unit_of(view, _uid)
            if _vkind is None:
                _bad.append("%s（目标声音 %r 不在基线视图里）" % (_code, _uid))
                _blocked.append(_rec(
                    "repair_slot_target_unknown", _uid,
                    "问题 %s 指向的声音 %r **不在基线视图里**——上游记录的身份写错了"
                    % (_code, _uid), _uid))
                continue
            _row = {}
            for _r in (_rec_in or {}).get("voice_units") or []:
                if isinstance(_r, dict) and str(_r.get("unit_uid") or "") == _uid:
                    _row = _r
                    break
            _src_kind = str(_row.get("source_kind") or "")
            if _src_kind == "novel_narration" and _vkind == "dialogue":
                _to = "narration"
            elif _src_kind == "novel_speech" and _vkind == "narration":
                _to = "dialogue"
            else:
                # 没有当前有效记录、或记录未给出明确的 novel_speech/novel_narration、
                # 或已经与集合对齐 ⇒ 不生成迁移权限（不猜方向）。
                _bad.append("%s（记录未给出可迁移的来源类型或已对齐：%r/%s）"
                            % (_code, _src_kind, _vkind))
                continue
            if _uid not in _voices_seen:
                _voices_seen.append(_uid)
                _text = str(_vu.get("text") or "")
                _manifest = _manifest_for_carrier(view, _vkind, _uid)
                _affected = [str(_m.get("fact_uid") or "") for _m in _manifest]
                _slots.append({
                    "slot_id": "voice_kind:%s" % _uid, "kind": "voice_kind",
                    "fact_uid": "", "card_id": "",
                    "problem_codes": [_code],
                    "claim": "", "evidence": "",
                    "unit_uid": _uid, "unit_kind": _vkind, "unit_text": _text,
                    "reclassify": {"uid": _uid, "from": _vkind, "to": _to,
                                   "to_temp_uid": _voice_temp_uid(_uid)},
                    "affected_facts": _affected,
                    "required_content_manifest": _manifest,
                    "allowed_actions": [ACT_RECLASSIFY],
                    "target_uids": [], "voice_target_uids": [],
                    "insert_positions": [], "current_carriers": [],
                    "facts": [], "event_uids": [], "sources": [_text],
                })
            continue
        if _kind == "voice_text":
            _vkind, _vu = _voice_unit_of(view, _uid)
            if _vkind is None:
                _bad.append("%s（目标声音 %r 不在基线视图里）" % (_code, _uid))
                _blocked.append(_rec(
                    "repair_slot_target_unknown", _uid,
                    "问题 %s 指向的声音 %r **不在基线视图里**" % (_code, _uid), _uid))
                continue
            if _uid not in _voices_seen:
                _voices_seen.append(_uid)
                _text = str(_vu.get("text") or "")
                _manifest = _manifest_for_carrier(view, _vkind, _uid)
                _affected = [str(_m.get("fact_uid") or "") for _m in _manifest]
                # 2026-11-22（M06 / S11 repair_narrow_invalid ×3）：收窄只有「原句逐字子串 +
                # 合法切分边界 + 净缩短 + 义务仍成立」才会被接受。旧实现把这件事交给模型自由
                # 截取，实测原句「把兴步维艰的家当…交到了他年仅十六岁的独生子杨旭手中。」内部
                # 没有任何分句标点，**根本不存在合法收窄**，模型 6 轮都给出必被拒的片段。
                # 这里用执行器同一判据（_narrow_problems）预先列出全部合法候选：
                # 有候选 → 随槽位下发，模型只能从中选；无候选 → 不开这个槽位，显式记为表达不了。
                _src_txt = str((_vu.get("source") or {}).get("text") or "")
                # hook 承载另有专门拒收（repair_narrow_hook_bound，执行器侧），这里不重复判，
                # 只判「文本上是否存在合法收窄」。
                _probe = {"slot_id": "voice_text:%s" % _uid, "affects_hook": False,
                          "required_content_manifest": _manifest, "unit_uid": _uid}
                _legal = _legal_narrow_texts(
                    _probe, _text, kind=_vkind, novel_text=novel_text,
                    source_texts=[_src_txt] if _src_txt else [])
                if not _legal:
                    # 2026-11-22（M06 复核）：目标**存在**，只是收窄这种修法用不了。只记为
                    # 「槽位表达不了」，交上层按本轮权限选其他修法（`_slot_deferral` 把有槽位
                    # 适配器的 code 判 blocking ⇒ 走既有非槽位备用路）。**不得**进 `_blocked`：
                    # `_blocked` 的语义是「目标身份失效」，上层会零调用判 invalid/unknown_target，
                    # 把可修的问题错报成「目标不存在」（S11 ch1_r05/r08/r18 的 17 份冻结输入实测）。
                    _bad.append("%s（声音 %r 不存在合法的收窄片段，收窄修法不可用）"
                                % (_code, _uid))
                    _narrow_unavailable.append(_rec(
                        "repair_narrow_no_legal_span", "voice_text:%s" % _uid,
                        "声音 %r 的正文内部没有合法切分边界（或任何更短片段都保不住义务），"
                        "不下发收窄槽位" % _uid, _text))
                    continue
                _slots.append({
                    "slot_id": "voice_text:%s" % _uid, "kind": "voice_text",
                    "legal_narrow_texts": _legal,
                    "fact_uid": "", "card_id": "",
                    "problem_codes": [_code],
                    "claim": "", "evidence": "",
                    "unit_uid": _uid, "unit_kind": _vkind,
                    "original_text": _text,
                    "source": copy.deepcopy(_vu.get("source") or {}),
                    "affected_facts": _affected,
                    "affects_hook": _hook_bound(view, _vkind, _uid),
                    "required_content_manifest": _manifest,
                    "allowed_actions": [ACT_NARROW_VOICE],
                    "target_uids": [], "voice_target_uids": [],
                    "insert_positions": [], "current_carriers": [],
                    "facts": [_fact_brief(view, _f) for _f in _affected
                              if _fact_of(view, _f)],
                    "event_uids": [], "sources": [_text],
                })
            continue
        if _kind == "card_text":
            # **先核实体真的存在**（复核 2026-10-08 P1）：身份写错时不许生成槽位、
            # 更不许发 POST——"目标不存在"要在调用**之前**判，不能花掉一次额度。
            if not _card_of(view, _uid):
                _bad.append("%s（目标卡片 %r 不在基线视图里）" % (_code, _uid))
                _blocked.append(_rec(
                    "repair_slot_target_unknown", _uid,
                    "问题 %s 指向的卡片 %r **不在基线视图里**——上游记录的身份写错了"
                    "（消费者拿不到这个实体，不能替它猜）" % (_code, _uid), _uid))
                continue
            if _uid not in _cards_seen:
                _cards_seen.append(_uid)
            continue
        if not _fact_of(view, _uid):
            _bad.append("%s（目标事实 %r 不在基线视图里）" % (_code, _uid))
            _blocked.append(_rec(
                "repair_slot_target_unknown", _uid,
                "问题 %s 指向的事实 %r **不在基线视图里**——上游记录的身份写错了"
                "（消费者拿不到这个实体，不能替它猜）" % (_code, _uid), _uid))
            continue
        # 2026-10-23（v5 第一包）：**显式单事实目标**。给了 `target_fact_uids` 时，
        # 非目标事实的问题不出槽位（记为 `deferred`，由完整验收继续报告），
        # 于是本轮只可能改到被选中的那一条事实。
        if target_fact_uids is not None and str(_uid) not in {str(_x) for _x in target_fact_uids}:
            _deferred.append(_code)
            continue
        if _uid not in _facts_seen:
            _facts_seen.append(_uid)
    for _uid in _facts_seen:
        _f = _fact_of(view, _uid)
        _cur = _visual_carriers(view, _uid)
        _vt = _voice_targets(view, _uid, novel_text=novel_text)
        _acts = ([ACT_CREATE] if allow_create else [])
        _raw_spans = _voice_source_raw(view, _uid, _rec_in, novel_text,
                                       admitted=bool(record_admitted))
        _vspans = _voice_source_spans(view, _uid, _rec_in, novel_text,
                                      admitted=bool(record_admitted))
        # 2026-11-22（M07 ch1，C）：与该事实**当前声音载体同一处原话**重叠的片段不再
        # 作为新建候选——实跑第 3–5 轮每轮都把已表达的那半句再建一条声音和节拍，
        # 节拍从 14 涨到 18，缺的那一层始终没进发声正文。不同场合有意重复同一句
        # （另一事实、另一处原文）不受影响：判据是原文位置重叠，不是文字相同。
        _covered_pos = _fact_voice_positions(view, _uid, novel_text)
        if _covered_pos:
            _vspans = [_s for _s in _vspans
                       if not _overlaps(_occurrences(_s, novel_text), _covered_pos)]
        _landings = _voice_landings(view, novel_text, _vspans)
        _existing = _voice_existing_beats(_landings)
        _cars = []
        from shared.presentation_contract import fact_binding_policy, ref_uid
        for _b in (view or {}).get("fact_bindings") or []:
            if isinstance(_b, dict) and str(_b.get("fact_uid") or "") == _uid:
                _cars = [c for c in (_b.get("carriers") or []) if isinstance(c, dict)]
                break
        _fact_hook = any(_hook_bound(view, str(_c.get("kind") or ""),
                                     str(ref_uid(_c) or ""))
                         for _c in _cars)
        # **单载体替换下的复合事实**（A 的入口条件，纯结构判定）：当前唯一载体已经逐字
        # 承载了本事实已准入原话的一部分，另有未承载的原话可建成声音——此时 create_voice
        # 会**替换**掉已表达的那部分（legacy 只有一个「承载」位）。这种事实不走普通槽位，
        # 交给「新建声音 + 事实拆分」事务（`voice_split`），由修订方提出子事实。
        _pol = fact_binding_policy(view)
        _single = (str(_pol.get("selection") or "") == "replace"
                   or int(_pol.get("max_carriers") or 0) == 1)
        _partly = bool(_covered_pos) and any(
            _overlaps(_occurrences(_s, novel_text), _covered_pos) for _s in _raw_spans)
        _replace_loses = bool(_single and _partly)
        if (allow_create and _replace_loses and _vspans and not _fact_hook
                and len(_cars) == 1):
            _authority, _ap = _split_authority(view, _uid, _rec_in)
            if not _ap:
                _vslot = {
                    "slot_id": "slot:fact:%s" % _uid, "kind": "fact_visual",
                    "fact_uid": _uid, "card_id": "",
                    "problem_codes": sorted({
                        str((_p or {}).get("code") or "") for _p in (problems or [])
                        if record_uid(_p) == _uid}),
                    "claim": str(_f.get("claim") or ""),
                    "evidence": str(_f.get("evidence") or ""),
                    "allowed_actions": [ACT_CREATE_VOICE],
                    "target_uids": [], "insert_positions": [""] + list(_beats),
                    "voice_target_uids": [],
                    "voice_source_spans": _vspans,
                    "voice_source_meta": _voice_source_meta(_vspans, novel_text,
                                                            raw=_raw_spans),
                    "voice_landings": _landings,
                    "voice_span_landings": [
                        {"text": str(_x.get("text") or ""),
                         "existing_beat_uids": [str(_u) for _u in
                                                (_x.get("beat_uids") or [])],
                         "existing_allowed": bool(_x.get("beat_uids")),
                         "placement_required": ("existing" if _x.get("beat_uids")
                                                else "new")}
                        for _x in (_landings or []) if isinstance(_x, dict)],
                    "voice_existing_beat_uids": _existing,
                    "voice_new_allowed": not _existing,
                    "current_carriers": [],
                    "voice_split_parent": _uid,
                    "facts": [_fact_brief(view, _uid)],
                    "event_uids": list(_events),
                    "sources": [str(_f.get("evidence") or "")],
                }
                _kmap = _carrier_kind_map(view)
                _keep = [{"kind": str(_c.get("kind") or ""), "uid": str(ref_uid(_c)),
                          "text": "\n".join(_t for _t in _cv_texts(view, _c) if _t)}
                         for _c in _cars if str(ref_uid(_c)) in _kmap]
                _sslot = {
                    "slot_id": "split:fact:%s" % _uid, "kind": "split_fact",
                    "fact_uid": _uid, "card_id": "",
                    "problem_codes": list(_vslot["problem_codes"]),
                    "claim": _authority["claim"], "evidence": _authority["evidence"],
                    "parent_evidence_spans": list(_authority["spans"]),
                    "parent_display": _authority["display"],
                    "parent_source": _authority["source"],
                    "current_carriers": _carriers_of(view, _uid),
                    # 只许：保留当前已表达的那个载体 + 本轮 create_voice 新建的声音
                    "allowed_carrier_uids": _keep + [{
                        "kind": "new_voice", "uid": _create_voice_temp_uid(_vslot),
                        "text": "（本轮同一回答里 create_voice 新建的那条声音）"}],
                    "allowed_actions": [ACT_SPLIT],
                    "target_uids": [], "voice_target_uids": [],
                    "insert_positions": [], "current_text": "",
                    "min_children": 2, "max_children": 4,
                    "facts": [_fact_brief(view, _uid)],
                    "event_uids": list(_events),
                    "sources": [str(_authority["evidence"] or "")],
                    "voice_split_parent": _uid,
                }
                _voice_split.append({"fact_uid": _uid,
                                     "codes": list(_vslot["problem_codes"]),
                                     "slots": [_vslot, _sslot]})
                continue
        if allow_create and _vspans and not _fact_hook and not _replace_loses:
            _acts.append(ACT_CREATE_VOICE)
        if _visual_targets:
            _acts += [ACT_BIND, ACT_REWRITE]
        if _vt:
            _acts.append(ACT_BIND_VOICE)
        _codes = sorted({str((_p or {}).get("code") or "") for _p in (problems or [])
                         if record_uid(_p) == _uid and SLOT_CODE_KIND.get(
                             str((_p or {}).get("code") or "")) in (
                                 "fact_visual", "fact_binding")})
        _slots.append({
            "slot_id": "slot:fact:%s" % _uid, "kind": "fact_visual",
            "fact_uid": _uid, "card_id": "",
            "problem_codes": _codes,
            "claim": str(_f.get("claim") or ""),
            "evidence": str(_f.get("evidence") or ""),
            # 2026-10-23（v5 第一包）：受限模式只开**绑定与改写**；插入由调用方显式关闭。
            "allowed_actions": _acts,
            # 补绑/重写都只能在**现有画面**里选；补建只能插在现有节拍之后（"" = 末尾）
            "target_uids": list(_visual_targets), "insert_positions": [""] + list(_beats),
            "voice_target_uids": [x["uid"] for x in _vt],
            "voice_source_spans": _vspans,
            # S02：位置/种类/歧义的结构化依据（列表本身不变，兼容既有比较）
            "voice_source_meta": _voice_source_meta(_vspans, novel_text, raw=_raw_spans),
            "voice_landings": _landings,
            # S13（2026-11-21 S11 实跑发现）：**逐片段**的现有落点判定。实跑 ch2_run2
            # 里模型拿整槽 aggregate `voice_existing_beat_uids` 推断，选了另一片段才合法
            # 的 b09，被 `repair_answer_target_not_allowed` 连续拒收至额度耗尽。
            # 这里把"所选这一段有没有已有落点、必须用哪个 placement"显式给出。
            "voice_span_landings": [
                {"text": str(_x.get("text") or ""),
                 "existing_beat_uids": [str(_u) for _u in
                                        (_x.get("beat_uids") or [])],
                 "existing_allowed": bool(_x.get("beat_uids")),
                 "placement_required": ("existing" if _x.get("beat_uids")
                                        else "new")}
                for _x in (_landings or []) if isinstance(_x, dict)],
            "voice_existing_beat_uids": _existing,
            "voice_new_allowed": not _existing,
            "current_carriers": list(_cur),
            "facts": [_fact_brief(view, _uid)],
            "event_uids": list(_events), "sources": [str(_f.get("evidence") or "")],
        })
    for _cid in _cards_seen:
        _c = _card_of(view, _cid)
        from shared.presentation_contract import KIND_CARD
        _card_manifest = _manifest_for_carrier(view, KIND_CARD, _cid)
        _card_facts = [str(_m.get("fact_uid") or "") for _m in _card_manifest]
        # **卡片槽必须带上它要保留的冻结主张**（复核 P1）：从绑定反查全部受影响事实
        _cfacts = [_fact_brief(view, _f) for _f in _facts_of_card(view, _cid)
                   if _fact_of(view, _f)]
        _affected = [str((_p or {}).get("fact_uid") or "") for _p in (problems or [])
                     if record_uid(_p) == _cid and (_p or {}).get("fact_uid")]
        for _fu in _affected:
            if _fu and _fact_of(view, _fu) and                     not any(_x["uid"] == _fu for _x in _cfacts):
                _cfacts.append(_fact_brief(view, _fu))
        _codes = sorted({str((_p or {}).get("code") or "") for _p in (problems or [])
                         if record_uid(_p) == _cid and SLOT_CODE_KIND.get(
                             str((_p or {}).get("code") or "")) == "card_text"})
        _slots.append({
            "slot_id": "slot:card:%s" % _cid, "kind": "card_text",
            "fact_uid": "", "card_id": _cid,
            "problem_codes": _codes,
            "claim": "", "evidence": "",
            "facts": _cfacts,
            "allowed_actions": [ACT_NARROW_CARD],
            "target_uids": [_cid], "insert_positions": [],
            "current_carriers": [], "current_text": str(_c.get("text") or ""),
            "original_text": str(_c.get("text") or ""),
            "affected_facts": _card_facts,
            "affects_hook": _hook_bound(view, KIND_CARD, _cid),
            "required_content_manifest": _card_manifest,
            "event_uids": [],
            "sources": [str(_x.get("evidence") or "") for _x in _cfacts
                        if str(_x.get("evidence") or "")],
        })
    return {"slots": _slots, "unexpressible": sorted(set(_bad)),
            "blocked": _blocked, "deferred": sorted(set(_deferred)),
            "covered_codes": sorted(set(_covered)),
            # 目标存在但某种修法不可用（与 `blocked` 的「身份失效」分开）；只作证据
            "narrow_unavailable": _narrow_unavailable,
            # 单载体替换会丢掉已表达部分的复合事实：不出普通槽位，交「新建声音 + 拆分」
            "voice_split": _voice_split}

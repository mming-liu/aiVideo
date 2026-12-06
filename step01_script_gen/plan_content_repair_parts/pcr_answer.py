"""Step01 plan_content_repair 拆分件：应答规范化与校验：normalize_slot_answer/answer_problems/JSON schema 投影。

R4-2.4（2026-12-06）：自 `step01_script_gen/plan_content_repair.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_content_repair.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.plan_content_repair as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations

import copy


from .pcr_common import (
    ACTIONS,
    ACTION_FIELDS,
    ACT_BIND,
    ACT_BIND_VOICE,
    ACT_CREATE,
    ACT_CREATE_VOICE,
    ACT_NARROW_CARD,
    ACT_NARROW_VOICE,
    ACT_REWRITE,
    ACT_SPLIT,
    ANSWER_KEYS,
    SLOT_ANSWER_SCHEMA,
    SPLIT_CHILD_KEYS,
    _FIELD_TYPE,
    _brief,
    _rec,
    _type_ok
)
from .pcr_voice import (
    _voice_landing_of
)

NORMALIZATION_VERSION = "slot_answer_shape.v1"
_CREATE_VOICE_FLAT_KEYS = ("beat_uid", "insert_after_uid", "event_index", "beat_text")
def normalize_slot_answer(answer, slots) -> tuple:
    """受限传输形状适配：**只**把已知的 create_voice 嵌套落点转成扁平契约.

    返回 `(normalized_answer, normalization_records, problems)`。不修改入参、不补字段、
    不改正文、不推断声音类型/事件/落点、不做数字与字符串互转。未知/歧义/缺字段直接
    结构化拒收；非 create_voice 动作原样通过。
    """
    if not isinstance(answer, dict):
        return answer, [], []
    _out = copy.deepcopy(answer)
    _items = _out.get("answers")
    if not isinstance(_items, list):
        return _out, [], []
    _by_id = {str(_s.get("slot_id")): _s for _s in (slots or []) if isinstance(_s, dict)}
    _records: list = []
    _problems: list = []
    for _i, _it in enumerate(_items):
        if not isinstance(_it, dict):
            continue
        _sid = str(_it.get("slot_id") or "")
        _slot = _by_id.get(_sid)
        if _slot is None or str(_it.get("action") or "") != ACT_CREATE_VOICE:
            continue
        _place = _it.get("placement")
        if not isinstance(_place, dict):
            continue
        _at = "answers[%d].placement" % _i
        _kind = _place.get("kind")
        if _kind not in ("existing", "new"):
            _problems.append(_rec("repair_normalize_shape", _sid,
                                  "create_voice 的嵌套 `placement.kind` 必须是"
                                  " existing/new（当前 %r）" % _kind, _kind))
            continue
        _allowed = ({"kind", "beat_uid"} if _kind == "existing"
                    else {"kind", "insert_after_uid", "event_index", "beat_text"})
        _unknown = sorted(set(_place) - _allowed)
        if _unknown:
            _problems.append(_rec("repair_normalize_unknown_key", _sid,
                                  "`placement` 只允许 %s；未知键 %s"
                                  % (sorted(_allowed), _unknown), _unknown))
            continue
        _conflict = [k for k in _CREATE_VOICE_FLAT_KEYS if k in _it]
        if _conflict:
            _problems.append(_rec("repair_normalize_ambiguous_placement", _sid,
                                  "顶层与 `placement` 同时给了落点字段 %s；"
                                  "不猜优先级（即使值相同也拒收）" % _conflict))
            continue
        _need = (("beat_uid",) if _kind == "existing"
                 else ("insert_after_uid", "event_index", "beat_text"))
        _missing = [k for k in _need if k not in _place]
        if _missing:
            _problems.append(_rec("repair_normalize_missing_field", _sid,
                                  "`placement.%s` 缺少必需字段 %s"
                                  % (_kind, _missing), _missing))
            continue
        _it["placement"] = _kind
        for _k in _need:
            _it[_k] = _place[_k]
        _records.append({
            "slot_id": _sid, "from": "placement_object", "to": "flat",
            "kind": _kind, "moved": list(_need),
            "version": NORMALIZATION_VERSION})
    return _out, _records, _problems
def _is_str(value) -> bool:
    return isinstance(value, str)
def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
def _split_answer_problems(item, slot, at, sid, problems) -> None:
    """`split_fact` 回答的严格准入（children 2–4；只允许三键）.

    子载体**允许重复**（D 只要求每个子事实有一个载体，不要求互异）；是否真的表达
    各子主张由 R 与既有内容检查判，这里不新增“必须不同”规则。
    """
    _allowed_keys = {"slot_id", "action", "children"}
    for _k in sorted(set(item) - _allowed_keys):
        problems.append(_rec("repair_answer_unknown_key", at,
                             "%s 有未知键 `%s`（split_fact 只允许 %s）"
                             % (at, _k, sorted(_allowed_keys)), _k))
    _kids = item.get("children")
    if not isinstance(_kids, list):
        problems.append(_rec("repair_split_children_not_list", sid,
                             "split_fact 的 `children` 必须是数组（当前是 %s）"
                             % type(_kids).__name__, _kids))
        return
    _min = int((slot or {}).get("min_children") or 2)
    _max = int((slot or {}).get("max_children") or 4)
    if not _min <= len(_kids) <= _max:
        problems.append(_rec("repair_split_children_out_of_range", sid,
                             "split_fact 只接受 %d–%d 个子事实（当前 %d 条）"
                             % (_min, _max, len(_kids))))
    _allowed_cars = {str((_c or {}).get("uid") or "")
                     for _c in ((slot or {}).get("allowed_carrier_uids") or [])
                     if isinstance(_c, dict)}
    _spans = [str(_s) for _s in ((slot or {}).get("parent_evidence_spans") or [])
              if str(_s)]
    for _i, _kid in enumerate(_kids):
        _atk = "%s.children[%d]" % (at, _i)
        if not isinstance(_kid, dict):
            problems.append(_rec("repair_split_child_invalid", sid,
                                 "%s 必须是对象（当前是 %s）"
                                 % (_atk, type(_kid).__name__), _kid))
            continue
        for _k in sorted(set(_kid) - set(SPLIT_CHILD_KEYS)):
            problems.append(_rec("repair_split_child_unknown_field", sid,
                                 "%s 有未知键 `%s`（只允许 claim/evidence/carrier_uid）"
                                 % (_atk, _k), _k))
        _claim = _kid.get("claim")
        _ev = _kid.get("evidence")
        _car = _kid.get("carrier_uid")
        if not _is_str(_claim) or not _claim.strip():
            problems.append(_rec("repair_split_child_invalid", sid,
                                 "%s 的 `claim` 必须是非空字符串" % _atk, _claim))
        if not _is_str(_ev) or not _ev.strip():
            problems.append(_rec("repair_split_child_invalid", sid,
                                 "%s 的 `evidence` 必须是非空字符串" % _atk, _ev))
        elif _spans and not any(_ev in _s for _s in _spans):
            problems.append(_rec("repair_split_evidence_not_derived", sid,
                                 "%s 的 evidence 不是父已准入 span 的逐字子串：%r"
                                 % (_atk, _ev), _ev))
        if not _is_str(_car) or not _car.strip():
            problems.append(_rec("repair_split_child_invalid", sid,
                                 "%s 的 `carrier_uid` 必须是非空字符串" % _atk, _car))
        elif _car not in _allowed_cars:
            problems.append(_rec("repair_split_carrier_unknown", sid,
                                 "%s 的载体 %r 不在允许的既有载体里（可选 %s）"
                                 % (_atk, _car, sorted(_allowed_cars)), _car))
def answer_problems(answer, slots, *, where: str = "槽位回答") -> list:
    """槽位回答的**严格准入**：版本 / 白名单键 / 类型 / 槽位一一对应 / 动作与目标越界.

    **不按形状猜路线**（§5.6 第 2 条）：`schema` 不是本版就整份拒收；未知键不忽略；
    槽位**缺答、多答、重答**都拒收（少答一个槽 = 那条问题这一轮没被处理，不能当"改完了"）。
    """
    _p: list = []
    if not isinstance(answer, dict):
        return [_rec("repair_answer_not_object", "",
                     "%s 必须是对象（当前是 %s）" % (where, type(answer).__name__), answer)]
    if str(answer.get("schema") or "") != SLOT_ANSWER_SCHEMA:
        _p.append(_rec("repair_answer_schema_unknown", "schema",
                       "未知或缺失的回答 schema：%s（期望 %s）"
                       % (_brief(answer.get("schema")), SLOT_ANSWER_SCHEMA),
                       answer.get("schema")))
    for _k in sorted(set(answer) - {"schema", "answers"}):
        _p.append(_rec("repair_answer_unknown_key", _k,
                       "回答里有未知顶层键 `%s`（合法键：schema / answers）——不忽略，"
                       "拼错的键会让选择被悄悄丢掉" % _k, _k))
    _items = answer.get("answers")
    if not isinstance(_items, list):
        _p.append(_rec("repair_answer_items_type", "answers",
                       "`answers` 必须是数组（当前是 %s）" % type(_items).__name__, _items))
        return _p
    _by_id = {str(_s.get("slot_id")): _s for _s in (slots or [])}
    _seen: list = []
    for _i, _it in enumerate(_items):
        _at = "answers[%d]" % _i
        if not isinstance(_it, dict):
            _p.append(_rec("repair_answer_item_not_object", _at,
                           "%s 必须是对象（当前是 %s）" % (_at, type(_it).__name__), _it))
            continue
        _act0 = str(_it.get("action") or "")
        _allowed_keys = set(ANSWER_KEYS) | (
            {"children"} if _act0 == ACT_SPLIT else set())
        for _k in sorted(set(_it) - _allowed_keys):
            _p.append(_rec("repair_answer_unknown_key", _at,
                           "%s 有未知键 `%s`（合法键：%s）"
                           % (_at, _k, sorted(_allowed_keys)), _k))
        _sid = _it.get("slot_id")
        if not _is_str(_sid) or not _sid.strip():
            _p.append(_rec("repair_answer_field_type", _at,
                           "%s 的 `slot_id` 必须是非空字符串（当前是 %s）"
                           % (_at, _brief(_sid)), _sid))
            continue
        if _sid not in _by_id:
            _p.append(_rec("repair_answer_slot_unknown", _sid,
                           "回答里的 `slot_id` %r 不在本轮槽位里（不许自创槽位）" % _sid,
                           _sid))
            continue
        if _sid in _seen:
            _p.append(_rec("repair_answer_slot_duplicate", _sid,
                           "槽位 %s 被回答了不止一次（同槽多答不许后者覆盖前者）" % _sid))
            continue
        _seen.append(_sid)
        _slot = _by_id[_sid]
        _act = _it.get("action")
        if not _is_str(_act) or not _act.strip():
            _p.append(_rec("repair_answer_field_type", _sid,
                           "槽位 %s 的 `action` 必须是非空字符串（当前是 %s）"
                           % (_sid, _brief(_act)), _act))
            continue
        if _act not in (_slot.get("allowed_actions") or []):
            _p.append(_rec("repair_answer_action_not_allowed", _sid,
                           "槽位 %s 的动作 %r 不在允许集合 %s 里"
                           % (_sid, _act, list(_slot.get("allowed_actions") or [])), _act))
            continue
        if _act == ACT_SPLIT:
            # 拆分回答是**嵌套 children**，与扁平动作字段不同源；单独校验后跳过
            # 下面的扁平字段循环（避免把 `children` 当未知键/缺 text 反复报）。
            _split_answer_problems(_it, _slot, _at, _sid, _p)
            continue
        # ---- ① **先核所有已提供字段**（类型 + 适用性），再核必填与取值 ----
        # 复核 2026-10-08 P2：旧写法只在**对应动作分支**里核 `target_uid` /
        # `insert_after_uid` / `event_index`，于是 `narrow_card` 带着
        # `target_uid=123` / `insert_after_uid=[]` / `event_index=True` 三例**都返回空
        # 问题**，编译时又把这些字段丢掉——"带语义的字段默默消失"。
        _spec = ACTION_FIELDS.get(_act) or {}
        _bad_field = False
        for _f in ANSWER_KEYS:
            if _f in ("slot_id", "action") or _f not in _it:
                continue
            _v = _it.get(_f)
            if _f in (_spec.get("forbidden") or ()):
                _p.append(_rec("repair_answer_field_not_applicable", _sid,
                               "槽位 %s 的动作 %s 不使用字段 `%s`（当前给了 %s）——"
                               "不适用字段不许带语义地传进来"
                               % (_sid, _act, _f, _brief(_v)), _v))
                _bad_field = True
                continue
            if not _type_ok(_v, _FIELD_TYPE[_f]):
                _p.append(_rec("repair_answer_field_type", _sid,
                               "槽位 %s 的 `%s` 类型不对：要 %s，当前是 %s（%s）"
                               "——不字符串化、不按动作分支跳过"
                               % (_sid, _f, _FIELD_TYPE[_f], _brief(_v),
                                  type(_v).__name__), _v))
                _bad_field = True
        if _bad_field:
            continue
        # ---- ② 必填与取值（**同一份契约**驱动，schema 也由它生成）----
        for _f in (_spec.get("required") or ()):
            if _f not in _it:
                _p.append(_rec("repair_answer_field_missing", _sid,
                               "槽位 %s 的动作 %s 必须给 `%s`" % (_sid, _act, _f)))
                _bad_field = True
        if _bad_field:
            continue
        _txt = str(_it.get("text") or "")
        if _act in (ACT_CREATE, ACT_REWRITE, ACT_NARROW_CARD,
                    ACT_NARROW_VOICE) and not _txt.strip():
            _p.append(_rec("repair_answer_text_empty", _sid,
                           "槽位 %s 的动作 %s 必须给出**非空白**正文" % (_sid, _act), _txt))
            continue
        if _act == ACT_BIND and _txt != "":
            # **`""` 是唯一合法值**（不是"空白即可"）：结构化声明把 `text` 收成
            # `enum [""]`，两处判据必须逐字对齐——`"   "` 本地放行而 schema 拒绝
            # 就是"同源"没做到（复核 2026-10-08 P2）。
            _p.append(_rec("repair_answer_text_unexpected", _sid,
                           "槽位 %s 的动作 %s 只补关系、不改正文（`text` 只能给空串，"
                           "空白串也不算空）" % (_sid, _act), _txt))
            continue
        if _act == ACT_BIND_VOICE and _txt != "":
            _p.append(_rec("repair_answer_text_unexpected", _sid,
                           "槽位 %s 的动作 %s 只替换声音绑定、不改正文（`text` 只能给空串）"
                           % (_sid, _act), _txt))
            continue
        if _act == ACT_CREATE_VOICE:
            _kind = str(_it.get("voice_kind") or "")
            _place = str(_it.get("placement") or "")
            if _kind not in ("dialogue", "narration"):
                _p.append(_rec("repair_create_voice_kind", _sid,
                               "create_voice 的 `voice_kind` 必须是 dialogue/narration"
                               "（当前是 %s）" % _brief(_kind), _kind))
                continue
            if _place not in ("existing", "new"):
                _p.append(_rec("repair_create_voice_placement", _sid,
                               "create_voice 的 `placement` 必须是 existing/new（当前是 %s）"
                               % _brief(_place), _place))
                continue
            _spans = [str(_x) for _x in (_slot.get("voice_source_spans") or [])
                      if str(_x)]
            _landing = _voice_landing_of(_slot, _txt)
            if not _txt or _txt not in _spans or not _landing:
                _p.append(_rec("repair_create_voice_not_in_source", _sid,
                               "create_voice 的正文必须是 `voice_source_spans` 中的"
                               "一个完整逐字片段（当前 %r）" % _txt, _txt))
                continue
            _eligible = [str(_x) for _x in (_landing.get("beat_uids") or [])]
            if _place == "existing":
                _bid = str(_it.get("beat_uid") or "")
                if _bid not in _eligible:
                    # S13：明确告诉生产者"是所选片段没有落点"还是"选错落点"，
                    # 并给出可行方向（另有合法落点→从这里选；没有→必须 placement=new）。
                    _hint = ("该片段在基线里**没有任何已有落点**：`placement=existing` "
                             "不可用，请改用 `placement=new`（`insert_after_uid` 从 "
                             "`insert_positions` 选，并给 `event_index` / `beat_text`）"
                             if not _eligible else
                             "该片段只有这些合法已有落点：%s" % _eligible)
                    _p.append(_rec("repair_answer_target_not_allowed", _sid,
                                   "槽位 %s 的已有落点 %s 不是所选片段 %r 的合法落点"
                                   "（%s）"
                                   % (_sid, _brief(_bid), _txt, _hint), _bid))
                    continue
                for _f in ("insert_after_uid", "event_index", "beat_text"):
                    if _f in _it:
                        _p.append(_rec("repair_answer_field_not_applicable", _sid,
                                       "existing 落点不使用 `%s`" % _f, _it.get(_f)))
                continue
            # placement == new
            if _eligible:
                _p.append(_rec("repair_create_voice_existing_available", _sid,
                               "所选片段 %r 已有合法落点 %s，不允许再新建节拍"
                               % (_txt, _eligible)))
                continue
            if "beat_uid" in _it:
                _p.append(_rec("repair_answer_field_not_applicable", _sid,
                               "new 落点不使用 `beat_uid`", _it.get("beat_uid")))
                continue
            _pos = _it.get("insert_after_uid", "")
            if _pos not in (_slot.get("insert_positions") or []):
                _p.append(_rec("repair_answer_position_not_allowed", _sid,
                               "new 落点的插入位置 %s 不在允许集合里（要 %s）"
                               % (_brief(_pos), list(_slot.get("insert_positions") or [])),
                               _pos))
                continue
            _ei = _it.get("event_index")
            if not _is_int(_ei) or _ei < 0 or _ei > len(_slot.get("event_uids") or []):
                _p.append(_rec("repair_answer_event_index_invalid", _sid,
                               "new 落点的 `event_index` 必须是 0..%d 的整数"
                               % len(_slot.get("event_uids") or []), _ei))
                continue
            if not str(_it.get("beat_text") or "").strip():
                _p.append(_rec("repair_create_voice_beat_text_empty", _sid,
                               "new 落点必须给出非空 `beat_text`"))
                continue
            continue
        if _act in (ACT_BIND, ACT_REWRITE):
            _tgt = _it.get("target_uid", "")
            if _tgt not in (_slot.get("target_uids") or []):
                _p.append(_rec("repair_answer_target_not_allowed", _sid,
                               "槽位 %s 的目标 %s 不在允许集合里（要 %s）"
                               % (_sid, _brief(_tgt), list(_slot.get("target_uids") or [])),
                               _tgt))
                continue
        if _act == ACT_BIND_VOICE:
            _tgt = _it.get("target_uid", "")
            if _tgt not in (_slot.get("voice_target_uids") or []):
                _p.append(_rec("repair_answer_target_not_allowed", _sid,
                               "槽位 %s 的声音目标 %s 不在 `voice_target_uids` 里（要 %s）"
                               "——声音目标与画面目标分键，不互相顶替"
                               % (_sid, _brief(_tgt),
                                  list(_slot.get("voice_target_uids") or [])), _tgt))
                continue
        if _act == ACT_CREATE:
            _pos = _it.get("insert_after_uid", "")
            if _pos not in (_slot.get("insert_positions") or []):
                _p.append(_rec("repair_answer_position_not_allowed", _sid,
                               "槽位 %s 的插入位置 %s 不在允许集合里（要 %s；空串 = 末尾）"
                               % (_sid, _brief(_pos),
                                  list(_slot.get("insert_positions") or [])), _pos))
                continue
            _ei = _it.get("event_index")
            if not _is_int(_ei) or _ei < 0 or _ei > len(_slot.get("event_uids") or []):
                _p.append(_rec("repair_answer_event_index_invalid", _sid,
                               "槽位 %s 的 `event_index` 必须是 0..%d 的整数"
                               "（0 = 不归属任何冻结事件；当前是 %s）"
                               % (_sid, len(_slot.get("event_uids") or []), _brief(_ei)),
                               _ei))
                continue
    for _sid in _by_id:
        if _sid not in _seen:
            _p.append(_rec("repair_answer_slot_unanswered", _sid,
                           "槽位 %s 没有被回答——本轮要求的修改必须逐槽给出选择，"
                           "少答一个槽不算改完" % _sid))
    return _p
#: 字段类型 → 结构化声明里的类型名（**同一份 `_FIELD_TYPE`**，不另写一套）
_SCHEMA_TYPE = {"str": "string", "int": "integer"}
def _field_schema(field: str, action: str) -> dict:
    """一个字段在**某个动作分支**里的结构化声明（类型 + 允许集合）.

    `bind_visual` 的 `text` 收成 `enum [""]`——它与本地准入**同一条判据**（见
    `answer_problems` 的 `_act == ACT_BIND and _txt != ""`）。**没有 `null` 分支**：
    这些字段都没有"给 null = 不改"的语义，要表达"不改"就不给这个字段/按规则给空串。
    """
    if field == "text" and action in (ACT_BIND, ACT_BIND_VOICE):
        return {"type": "string", "enum": [""]}
    if field == "voice_kind" and action == ACT_CREATE_VOICE:
        return {"type": "string", "enum": ["dialogue", "narration"]}
    if field == "placement" and action == ACT_CREATE_VOICE:
        return {"type": "string", "enum": ["existing", "new"]}
    return {"type": _SCHEMA_TYPE.get(_FIELD_TYPE.get(field, "str"), "string")}
def answer_json_schema(slots) -> dict:
    """回答的**结构化契约**（随请求发下去）——**与本地准入同源**（复核 2026-10-08 P2）.

    旧写法把 schema 手写死（所有动作都只 `required: ["slot_id","action"]`）：`create_visual`
    少给 `text`/`insert_after_uid`/`event_index` 时——**schema 说合法、本地判三条缺失**。
    模型照 schema 就漏字段，真按 schema 约束的接口还会把不完整回答判成"合法形状"。

    现在**动作分支由 `ACTION_FIELDS` 派生**：每个"本轮真的有槽位允许"的动作一个分支，
    分支内的 `required` / 字段类型 / 允许集合 / 禁用字段（`additionalProperties: false`
    之下**不出现的键**就是禁用键）都来自同一份契约；分支的 `slot_id` 只列**允许该动作**
    的那些槽（不把动作集合放宽到别的槽）。

    ⚠️ **两处诚实的表达边界**（不假装 schema 能表达）：

    ① **取值集合是逐槽的**：每个槽的 `target_uids` / `insert_positions` / 事件数量各不
       相同，一个动作分支只能声明"哪些槽允许这个动作 + 字段类型"；具体取值仍由本地准入
       判（`repair_answer_target_not_allowed` / `..._position_not_allowed` /
       `..._event_index_invalid`）。
    ② **本通道不下发它**：`_text_gen/agent_plan_provider.py` 恒发 `json_object`、
       `json_schema` 只用于调用前记账（`structured_output_note`）。所以形状约束**实际由
       本地准入兜底**——证据里记"未下发"，不把 HTTP 200 当成"约束已生效"。
    """
    _branches = []
    for _act in ACTIONS:
        _ids = [str(_s.get("slot_id")) for _s in (slots or [])
                if _act in (_s.get("allowed_actions") or [])]
        if not _ids:
            continue
        if _act == ACT_SPLIT:
            _child = {"type": "object",
                      "properties": {k: {"type": "string"}
                                     for k in SPLIT_CHILD_KEYS},
                      "required": list(SPLIT_CHILD_KEYS),
                      "additionalProperties": False}
            _branches.append({
                "type": "object",
                "properties": {
                    "slot_id": {"type": "string", "enum": _ids},
                    "action": {"type": "string", "enum": [_act]},
                    "children": {"type": "array", "items": _child,
                                 "minItems": 2, "maxItems": 4}},
                "required": ["slot_id", "action", "children"],
                "additionalProperties": False})
            continue
        _spec = ACTION_FIELDS.get(_act) or {}
        _props = {"slot_id": {"type": "string", "enum": _ids},
                  "action": {"type": "string", "enum": [_act]}}
        _req = ["slot_id", "action"]
        for _f in (_spec.get("required") or ()):
            _props[_f] = _field_schema(_f, _act)
            if _f not in _req:
                _req.append(_f)
        for _f in ANSWER_KEYS:
            if _f in _props or _f in ("slot_id", "action"):
                continue
            if _f in (_spec.get("forbidden") or ()):
                continue
            _props[_f] = _field_schema(_f, _act)     # 允许但非必填（bind 的 text）
        _branches.append({"type": "object", "properties": _props, "required": _req,
                          "additionalProperties": False})
    _item = {"anyOf": _branches} if _branches else {"type": "object"}
    return {"name": "plan_content_repair_answer", "schema": {
        "type": "object",
        "properties": {"schema": {"type": "string", "enum": [SLOT_ANSWER_SCHEMA]},
                       "answers": {"type": "array", "items": _item}},
        "required": ["schema", "answers"],
        "additionalProperties": False}}

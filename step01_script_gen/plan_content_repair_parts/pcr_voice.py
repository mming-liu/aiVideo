"""Step01 plan_content_repair 拆分件：声部新建与窄化：落点判据/可行窗口/证据窄化/合法窄化文本。

R4-2.4（2026-12-06）：自 `step01_script_gen/plan_content_repair.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_content_repair.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.plan_content_repair as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations

import copy
import re


from .pcr_common import (
    _carriers_of,
    _fact_of,
    _rec
)

def _norm_key(text) -> str:
    """比较用的归一化：只留字母/数字（中文按 `isalnum` 保留），去空白与标点."""
    return "".join(ch for ch in str(text or "") if ch.isalnum())
def _voice_temp_uid(uid) -> str:
    """声音迁移的目标临时 uid（与 `_slug` 同一单射；scope 与 compile 共用）."""
    from .pcr_compile import _slug  # R4-2.4 懒加载（循环引用消解）
    return "new:voice:%s" % _slug(uid)
def _create_voice_temp_uid(slot) -> str:
    from .pcr_compile import _slug  # R4-2.4 懒加载（循环引用消解）
    _sid = str((slot or {}).get("slot_id") or (slot or {}).get("fact_uid") or "voice")
    return "new:voice:%s" % _slug(_sid)
def _create_voice_beat_uid(slot) -> str:
    from .pcr_compile import _slug  # R4-2.4 懒加载（循环引用消解）
    _sid = str((slot or {}).get("slot_id") or (slot or {}).get("fact_uid") or "voice")
    return "new:voice_beat:%s" % _slug(_sid)
def _novel_span(text, novel_text) -> str:
    """正文在原文中的**逐字连续子串**；取不到返回空串（调用方拒收，不相似匹配）."""
    _t = str(text or "")
    return _t if _t and _t in str(novel_text or "") else ""
def _manifest_for_carrier(view, kind, uid) -> list:
    """载体 → 受影响事实的 `required_content_manifest`（每个独立载体单独成项）."""
    from shared.content_verification import carrier_texts, frozen_obligations
    from shared.presentation_contract import ref_uid
    _kind, _uid = str(kind or ""), str(uid or "")
    _out: list = []
    _obs = frozen_obligations(view or {}) or {}
    for _b in (view or {}).get("fact_bindings") or []:
        if not isinstance(_b, dict):
            continue
        _cars = [c for c in (_b.get("carriers") or []) if isinstance(c, dict)]
        if not any(str(c.get("kind") or "") == _kind and ref_uid(c) == _uid
                   for c in _cars):
            continue
        _fu = str(_b.get("fact_uid") or "")
        _f = _fact_of(view, _fu)
        _others = []
        for _c in _cars:
            if str(_c.get("kind") or "") == _kind and ref_uid(_c) == _uid:
                continue
            _others.append({
                "kind": str(_c.get("kind") or ""), "uid": ref_uid(_c),
                "text": "\n".join(str(t) for t in carrier_texts(view, _c) if str(t))})
        _out.append({
            "fact_uid": _fu, "claim": str(_f.get("claim") or ""),
            "evidence": str(_f.get("evidence") or ""),
            "obligations": copy.deepcopy(_obs.get(_fu) or []),
            "other_carriers": _others})
    return _out
def _hook_bound(view, kind, uid) -> bool:
    from shared.presentation_contract import ref_uid
    _hk = (view or {}).get("hook_bindings") or {}
    if str(uid) in {str(x) for x in (_hk.get("spoken_uids") or [])}:
        return True
    return any(isinstance(_c, dict) and str(_c.get("kind") or "") == str(kind)
               and ref_uid(_c) == str(uid)
               for _c in (_hk.get("carriers") or []))
def _occurrences(text, hay) -> list:
    """逐字子串在原文中的**全部**位置（重复文本不猜首次出现）."""
    _t, _h = str(text or ""), str(hay or "")
    if not _t or not _h:
        return []
    _out, _i = [], _h.find(_t)
    while _i >= 0:
        _out.append((_i, _i + len(_t)))
        _i = _h.find(_t, _i + 1)
    return _out
def _overlaps(a, b) -> bool:
    return any(not (x1 <= y0 or y1 <= x0) for x0, x1 in a for y0, y1 in b)
def _beat_evidence_positions(beat, novel_text) -> list:
    """节拍 evidence 的原文位置；**正文不参与**落点证明."""
    return _occurrences(str((beat or {}).get("evidence") or ""), novel_text)
def _voice_feasible_spans(spans) -> list:
    """把可选的逐字正文**收窄到计划层真的可表示**的整段（2026-11-05 实跑根因）.

    旧行为把 `voice_source_spans` 原样交给模型，模型只能整段选：实测一轮里造出
    119~140 字的四条旁白，4 条 `budget_unrepresentable` + 总下界 170s（上限 90s），
    把 6 条残余变成 10 条。这里按**与守卫同一套判据**（`find_legal_split`）过滤：

    - 整段 ≤ 单镜上限 ⇒ 可表示，原样保留；
    - 超上限但能按句末切成 ≤4 段、每段 ≤上限 ⇒ **仍是可表示的整段**（生成层会跨镜
      讲完），原样保留——所以这里**不拆碎**：拆碎会把"一句 25s 的完整表达"变成
      "半句 8s 的部分表达"，事实反而永远表达不全；
    - 切不出来（长句无句末边界，或需要 >4 段）⇒ 不作为候选；选中它必然被拒。
    """
    from step01_script_gen.plan_feasibility import find_legal_split, _estimate_duration
    from step01_script_gen.timecode import active_shot_cap
    _cap = float(active_shot_cap())
    _out: list = []
    for _s in spans or []:
        _t = str(_s or "").strip()
        if not _t or _t in _out:
            continue
        if float(_estimate_duration(_t)) > _cap + 0.01 and find_legal_split(_t) is None:
            continue
        _out.append(_t)
    return _out
#: 发声归属语：前缀末段必须含「说/道/问/答…」类发声动词 + 冒号（2026-11-07 复核）.
#: 只用来**判定这是不是人物开口**；书名/牌匾/内心独白不满足（见 _NON_SPEECH_MARKS）。
_SPEECH_MARKS = ("说道", "说", "道", "问道", "答道", "喝道", "笑道", "冷笑", "低声",
                 "沉声", "漫声", "喝道", "喊道", "叫道", "嚷道", "叹道", "骂道")
_NON_SPEECH_MARKS = ("写着", "刻着", "挂着", "牌上", "匾", "书名", "心想", "暗想",
                     "暗道", "心道", "念头", "寻思", "题着", "印着")
#: 整句 = 归属语前缀 + **单段**成对引号正文，引号外不再接内容。
_ATTRIBUTED_VOICE_RE = re.compile(
    "^([^\u201c\u201d\u300c\u300d\u300e\u300f]{1,24})[:：]\\s*"
    "[\u201c\u300c\u300e]([^\u201d\u300d\u300f]{2,})[\u201d\u300d\u300f]\\s*[。！？…!?]?\\s*$")
def _speaks_aloud(prefix: str) -> bool:
    """前缀是否是**人物开口**的归属语（含发声动词、且不含题铭/内省标记）."""
    _p = str(prefix or "")
    if any(_m in _p for _m in _NON_SPEECH_MARKS):
        return False
    return any(_m in _p for _m in _SPEECH_MARKS)
def _dialogue_bodies(text) -> list:
    """归属语整句里的**台词本体**（引号内正文）；没有引号返回空表.

    2026-11-07 复核 P1：`create_voice` 的来源片段只给「某某沉住了气，漫声说道：“…”」
    这种整句，接口又要求回答与来源**整段相等**，于是模型只能把带归属语的整句再建成
    一条新声音——同一句话被记成两条（缓存计划与 run22 第 4 轮都这样来的）。
    把引号内正文也作为来源片段，本体才可能被选中复用/新建；不改任何正文。
    """
    out: list = []
    _m = _ATTRIBUTED_VOICE_RE.match(str(text or "").strip())
    if not _m:
        return out
    # 前缀必须是人物开口（含发声动词、无题铭/内省标记）——书名、牌匾、心想不算
    if not _speaks_aloud(_m.group(1)):
        return out
    _b = _m.group(2).strip()
    if _b:
        out.append(_b)
    return out
#: 发言内部的分句/句末标点：**只用于从已准入原话里选一段连续发言**，不是切镜点。
#: 跨镜切一条必须播完的长台词仍只认句末边界（`find_legal_split`），这里不改它。
_CLAUSE_TAIL = "，、；：,;:"
_SENTENCE_TAIL = "。！？!?…"
#: 每条超长整段最多给出的连续片段数（按起点、长度确定性排序；超出部分记数不静默）
_WINDOWS_PER_SPAN = 40
def _utterance_windows(text, cap) -> list:
    """超单镜上限、又不能按句末切开的**已准入整段**里，可单镜说完的**连续分句片段**.

    2026-11-22（M07 ch1）：回城那句台词 19.6s、句内只有逗号，`_voice_feasible_spans`
    整句丢掉，于是复合事实缺的那一层**根本没有来源可选**。这里只在整段不可表示时，
    按分句边界列出逐字连续片段（起点在发言开头或分句之后，终点在分句/句末之前），
    每段估时 ≤ 单镜上限。片段是否保得住说话人、对象与理由由修订方判断，代码不替它选。
    """
    from step01_script_gen.plan_feasibility import _estimate_duration
    _t = str(text or "")
    _segs: list = []
    _start, _i, _n = 0, 0, len(_t)
    while _i < _n:
        if _t[_i] in _CLAUSE_TAIL + _SENTENCE_TAIL:
            _j = _i
            while _j < _n and _t[_j] in _CLAUSE_TAIL + _SENTENCE_TAIL:
                _j += 1
            _segs.append((_start, _j))
            _start, _i = _j, _j
            continue
        _i += 1
    if _start < _n:
        _segs.append((_start, _n))
    _out: list = []
    for _a in range(len(_segs)):
        for _b in range(_a, len(_segs)):
            _w = _t[_segs[_a][0]:_segs[_b][1]].strip().rstrip(_CLAUSE_TAIL).strip()
            if not _w or _w == _t.strip() or not _norm_key(_w):
                continue
            if float(_estimate_duration(_w)) > float(cap) + 0.01:
                break
            if _w not in _out:
                _out.append(_w)
    return _out[:_WINDOWS_PER_SPAN]
def _voice_source_raw(view, fact_uid, record, novel_text, *, admitted=False) -> list:
    """已准入记录的 spans + 事实证据（+ 归属语整句的台词本体），逐字落在原文；未做时长过滤."""
    import step01_script_gen.plan_content_repair as _o  # R4-2.4 门面中介（还原 monolith patch 语义）
    if not admitted or not isinstance(record, dict):
        return []
    _spans = list((_o.source_spans_by_fact(record) or {}).get(str(fact_uid)) or [])
    _f = _fact_of(view, fact_uid)
    if str(_f.get("evidence") or "").strip():
        _spans.append(str(_f.get("evidence")))
    _out = []
    for _s in _spans:
        _s = str(_s or "").strip()
        if _s and _s not in _out and _occurrences(_s, novel_text):
            _out.append(_s)
        # 归属语整句 → 同时给出引号内的台词本体（见 _dialogue_bodies）
        for _b in _dialogue_bodies(_s):
            if _b and _b not in _out and _occurrences(_b, novel_text):
                _out.append(_b)
    return _out
def _voice_source_spans(view, fact_uid, record, novel_text, *,
                        admitted=False) -> list:
    """创建声音可用的逐字来源：**已准入**记录的 spans + 事实证据，且落在原文.

    事实 evidence 只能作为逐字内容来源，不能替代记录准入；`admitted=False` 时
    即使 evidence 在原文里也不返回任何来源。返回的是**单镜说得完**的片段
    （超长 span 按句末展开，见 `_voice_feasible_spans`）；整段不可表示时再给出
    其中的连续分句片段（`_utterance_windows`；带归属语的整句只从台词本体取）。
    """
    from step01_script_gen.timecode import active_shot_cap
    _raw = _voice_source_raw(view, fact_uid, record, novel_text, admitted=admitted)
    _out = _voice_feasible_spans(_raw)
    _cap = float(active_shot_cap())
    for _s in _raw:
        if _s in _out or _dialogue_bodies(_s):
            continue
        for _w in _utterance_windows(_s, _cap):
            if _w not in _out and _occurrences(_w, novel_text):
                _out.append(_w)
    return _out
def _voice_positions(view, kind, uid, novel_text) -> list:
    """声音单位正文在原文中的位置（画面/卡片不是逐字原话，返回空）."""
    from .pcr_request import _voice_unit_of  # R4-2.4 懒加载（循环引用消解）
    if str(kind or "") not in ("dialogue", "narration"):
        return []
    _k, _u = _voice_unit_of(view, uid)
    if _k is None:
        return []
    return _occurrences(str(_u.get("text") or ""), novel_text)
def _cv_texts(view, carrier) -> list:
    from shared.content_verification import carrier_texts
    return [str(_t) for _t in (carrier_texts(view, carrier) or []) if str(_t)]
def _fact_voice_positions(view, fact_uid, novel_text) -> list:
    """该事实**当前声音载体**正文在原文中的全部位置（同一来源发言的判据）."""
    _out: list = []
    for _c in _carriers_of(view, fact_uid):
        if isinstance(_c, dict):
            _out.extend(_voice_positions(view, _c.get("kind"), _c.get("uid"), novel_text))
    return _out
def _voice_landings(view, novel_text, spans) -> list:
    """逐来源片段 → 原文位置集合 + 与之区间重叠的已有节拍（逐片段对应）."""
    _out = []
    for _span in spans or []:
        _pos = _occurrences(_span, novel_text)
        if not _pos:
            continue
        _beats = []
        for _b in (view or {}).get("beats") or []:
            if not isinstance(_b, dict):
                continue
            _uid = str(_b.get("uid") or "")
            _vr = _b.get("voice_ref") or {}
            if str(_vr.get("kind") or "") not in ("", "visual"):
                continue
            if _hook_bound(view, "visual", _uid):
                continue
            _bp = _beat_evidence_positions(_b, novel_text)
            if _bp and _overlaps(_pos, _bp):
                _beats.append(_uid)
        _out.append({"text": str(_span), "positions": [list(x) for x in _pos],
                     "beat_uids": _beats})
    return _out
def _voice_existing_beats(landings) -> list:
    _out = []
    for _x in landings or []:
        for _u in _x.get("beat_uids") or []:
            if _u not in _out:
                _out.append(str(_u))
    return _out
def _voice_landing_of(slot, text) -> dict:
    for _x in (slot or {}).get("voice_landings") or []:
        if isinstance(_x, dict) and str(_x.get("text") or "") == str(text or ""):
            return _x
    return {}
def _voice_landing_for_text(view, novel_text, text) -> list:
    """回答选中的声音片段 → 与之原文区间重叠的已有节拍（选中片段单独判定）."""
    _pos = _occurrences(text, novel_text)
    if not _pos:
        return []
    _out = []
    for _b in (view or {}).get("beats") or []:
        if not isinstance(_b, dict):
            continue
        _uid = str(_b.get("uid") or "")
        _vr = _b.get("voice_ref") or {}
        if str(_vr.get("kind") or "") not in ("", "visual"):
            continue
        if _hook_bound(view, "visual", _uid):
            continue
        if _overlaps(_pos, _beat_evidence_positions(_b, novel_text)):
            _out.append(_uid)
    return _out
def _narrow_seconds(kind, text) -> float:
    from step01_script_gen.plan_feasibility import card_reading_seconds, voice_seconds
    if str(kind) == "card":
        return float(card_reading_seconds(text))
    return float(voice_seconds([str(text or "")], str(kind)))
def _narrow_boundary_ok(new, original) -> bool:
    """保留段必须落在原句的合法切分边界上（句末/分句标点或首尾）."""
    _new, _old = str(new or ""), str(original or "")
    if not _new or _new not in _old:
        return False
    _i = _old.index(_new)
    _j = _i + len(_new)

    def _bound(ch):
        return ch in "。！？!?；;，,、：: \n\t"

    if _i > 0 and not _bound(_old[_i - 1]):
        return False
    if _j < len(_old) and not (_bound(_old[_j]) or _bound(_new[-1])):
        return False
    return True
def _narrow_evidence_problems(manifest, new_text, slot_id="", target_uid="") -> list:
    """显式分量证据：每个分量必须落在**某一个**已绑定载体上，不跨载体拼接.

    只检查**带显式分量**的义务。仅有 `claim` 的旧义务没有字面跨度，代码不靠词面
    拼装放行；它的语义是否仍成立由收窄后的完整重验判（见 P1b §16.5）。
    """
    _p: list = []
    _new = _norm_key(new_text)
    for _fact in manifest or []:
        if not isinstance(_fact, dict):
            continue
        _fu = str(_fact.get("fact_uid") or "")
        for _ob in _fact.get("obligations") or []:
            if not isinstance(_ob, dict):
                continue
            _comps = [c for c in (_ob.get("components") or []) if isinstance(c, dict)]
            if not _comps:
                continue
            for _c in _comps:
                _t = str(_c.get("text") or _c.get("exhibitor_span")
                         or _c.get("span") or "")
                _k = _norm_key(_t)
                if not _k:
                    continue
                _cu = str(_c.get("carrier_uid") or _c.get("uid") or "")
                if _cu and _cu == str(target_uid):
                    if _k in _new:
                        continue
                elif _cu:
                    # 指名的其他载体必须**单独**包含该分量。
                    if any(str(_x.get("uid") or "") == _cu
                           and _k in _norm_key(_x.get("text"))
                           for _x in (_fact.get("other_carriers") or [])
                           if isinstance(_x, dict)):
                        continue
                else:
                    if _k in _new:
                        continue
                    if any(_k in _norm_key(_x.get("text"))
                           for _x in (_fact.get("other_carriers") or [])
                           if isinstance(_x, dict)):
                        continue
                _p.append(_rec(
                    "repair_narrow_unpreserved", slot_id,
                    "事实 %s 的显式分量 %r 在收窄后的目标正文与所指派的已绑定独立载体中"
                    "都不成立——未绑定载体的文字不能补足，跨载体拼接也不作证据"
                    % (_fu, _t), _t))
                break
    return _p
#: 合法收窄候选的上限（候选按长度降序截取——越长保留的内容越多）
_NARROW_CANDIDATE_LIMIT = 12
def _legal_narrow_texts(slot, original, *, kind="", novel_text="", source_texts=None) -> list:
    """枚举 `original` 的全部**会被执行器接受**的收窄片段（与 `_narrow_problems` 同一判据）.

    只在合法边界（句首/分句标点之后）起、在边界（分句标点处或句尾）止，逐个交
    `_narrow_problems` 复核，结果去重并按长度降序，最多 `_NARROW_CANDIDATE_LIMIT` 条。
    """
    _old = str(original or "")
    if not _old:
        return []

    def _bound(ch):
        return ch in "。！？!?；;，,、：: \n\t"

    starts = [0] + [i for i in range(1, len(_old)) if _bound(_old[i - 1])]
    ends = [j for j in range(1, len(_old) + 1)
            if j == len(_old) or _bound(_old[j]) or _bound(_old[j - 1])]
    seen: list = []
    for i in starts:
        for j in ends:
            if j <= i:
                continue
            cand = _old[i:j]
            if not cand.strip() or cand in seen or cand == _old:
                continue
            if _narrow_problems(slot, cand, original=_old, kind=kind,
                                novel_text=novel_text, source_texts=source_texts):
                continue
            seen.append(cand)
    seen.sort(key=len, reverse=True)
    return seen[:_NARROW_CANDIDATE_LIMIT]
def _narrow_problems(slot, new_text, *, original="", kind="", novel_text="",
                     source_texts=None) -> list:
    """P1b narrow 的确定性准入：逐字/净缩短/边界/来源/独立载体证据."""
    _p: list = []
    _sid = str((slot or {}).get("slot_id") or "")
    _new, _old = str(new_text or ""), str(original or "")
    if not _new.strip() or not _old:
        _p.append(_rec("repair_narrow_invalid", _sid,
                       "收窄正文为空或基线原文缺失", _new))
        return _p
    if _new == _old or len(_norm_key(_new)) >= len(_norm_key(_old)):
        _p.append(_rec("repair_narrow_not_shortened", _sid,
                       "收窄后的正文没有严格变短（字符数未减少）", _new))
        return _p
    if _new not in _old or not _narrow_boundary_ok(_new, _old):
        _p.append(_rec("repair_narrow_invalid", _sid,
                       "收窄后的正文不是原句的逐字连续子串，或切分点不在合法边界", _new))
        return _p
    try:
        _sec_new = _narrow_seconds(kind, _new)
        _sec_old = _narrow_seconds(kind, _old)
    except Exception:                                        # noqa: BLE001
        _sec_new = float(len(_norm_key(_new)))
        _sec_old = float(len(_norm_key(_old)))
    if _sec_new >= _sec_old:
        _p.append(_rec("repair_narrow_not_shortened", _sid,
                       "收窄后的估算秒数没有严格变小（%.2f ≥ %.2f）"
                       % (_sec_new, _sec_old), _new))
        return _p
    if novel_text and _new not in str(novel_text) and not any(
            _new in str(s) for s in (source_texts or []) if str(s)):
        _p.append(_rec("repair_narrow_invalid", _sid,
                       "收窄后的正文既不在本次原文，也不在原 source 片段里", _new))
        return _p
    if (slot or {}).get("affects_hook"):
        _p.append(_rec("repair_narrow_hook_bound", _sid,
                       "目标载体被 hook 引用，narrow 禁止触碰 hook 承载"))
        return _p
    _p.extend(_narrow_evidence_problems(
        (slot or {}).get("required_content_manifest") or [], _new, _sid,
        str((slot or {}).get("unit_uid") or (slot or {}).get("card_id") or "")))
    return _p

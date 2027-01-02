"""Step01 plan_feasibility 拆分件：发声承载：对白/旁白/声音条目抽取与镜级布局。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations

import re

from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)
from shared import voice_adaptation as _va


def plan_dialogue_lines(plan: dict | None) -> list:
    """计划里**选用的逐字台词**（非字符串项一律丢弃，不做任何补全）.

    只接受 `list`：字段被模型写成字符串时（schema 之外的异常输出）逐字符迭代会造出
    几十条假台词——一律当"没有可用台词"处理，由判定层 fail-closed 停止。
    """
    values = (plan or {}).get("dialogue_lines")
    if not isinstance(values, list):
        return []
    out = []
    for x in values:
        s = str(x or "").strip()
        if s:
            out.append(s)
    return out
def dialogue_seconds(lines) -> float:
    """逐句用现存估算器求和——**代码算，不采信计划里的自报秒数**."""
    return round(sum(_estimate_duration(s) for s in lines), 2)
#: 计划里的**编号旁白条目**字段（2026-09-30 复核第 6 轮裁决：旁白是第三种承载方式）.
#: 条目形如 `{"text": 原文叙述原句, "source": 同一句（出处）, "fact_refs": [F序号…]}`，
#: 序号即 `N1..Nn`；承载写成 `B2/旁白1`。**不把叙述伪装成人物对白**：旁白条目单独成表，
#: 与 `dialogue_lines`（人物说出口的话）互不混用。
NARRATION_LINES_FIELD = "narration_lines"
def plan_narration_entries(plan) -> list:
    """计划里的编号旁白条目（非对象/空文本一律丢弃，不做补全）.

    与 `plan_dialogue_lines` 同口径：异常输出当"没有可用旁白"处理，缺什么由判定层
    fail-closed 停止，不在这里补内容。
    """
    from shared.narration_voice import role_fields
    values = (plan or {}).get(NARRATION_LINES_FIELD)
    if not isinstance(values, list):
        return []
    out: list = []
    for x in values:
        if not isinstance(x, dict):
            continue
        _t = str(x.get("text") or "").strip()
        if not _t:
            continue
        out.append({"text": _t,
                    "source": str(x.get("source") or "").strip(),
                    "fact_refs": _strict_fact_refs(x.get("fact_refs")), **role_fields(x)})
    return out
def narration_seconds(entries) -> float:
    """旁白的发声总时长——与对白**共用**同一估算器（复核第 6 轮第 2 项）.

    旁白与画面**同时发生**（不额外加镜头），但它的发声时间必须进预算：否则模型写的
    旁白在成片里会被视频时长截掉。
    """
    _items = entries if isinstance(entries, list) else plan_narration_entries(entries)
    return round(sum(_estimate_duration(str(e.get("text") or "")) for e in _items), 2)
#: 声音条目的两种来源（计划里**要被人念出来**的内容）：人物台词 Dk 与图外旁白 Nk。
#:
#: 2026-09-30 复核第 7 轮：「先统一『声音条目 → 镜头或连续片段』的表示，让计划、
#: 编号变换、预算、生成验收和音轨消费共用」。此前每层各留一套假设——预算按两张表
#: 各算各的、生成验收一层按 `plan_refs.lines` 核台词、另一层按节拍载体核旁白、
#: 音轨消费只认 `shots[].narration_segment`——同一条声音在不同层有不同身份，
#: 于是出现「计划判可行（可拆两段）、终检却要求整条落在某一个镜头里」。
VOICE_KIND_DIALOGUE = "dialogue"
VOICE_KIND_NARRATION = "narration"
def _strict_fact_refs(raw) -> list:
    """旁白 `fact_refs` 的**严格**读数：只认真正的整数（`bool`/浮点/字符串一律不收）.

    2026-09-30 复核第 7 轮 P2：「浮点数和布尔值还会被转成整数引用」——`int(True)==1`、
    `int(2.0)==2`、`int("2")==2` 会把**写错类型**静默变成「引用了另一条事实」。
    类型非法由 `_narration_field_problems` 显式报错；这里只保证**不伪造引用**。
    """
    if not isinstance(raw, list):
        return []
    return [int(x) for x in raw
            if isinstance(x, int) and not isinstance(x, bool)]
def plan_voice_entries(plan, *, novel_text: str = "") -> list:
    """计划里的**声音条目**（对白 Dk + 图外旁白 Nk）——**统一表示，单源**.

    返回 `[{kind, index, id, text, source, fact_refs, beats, speaker?}]`
    （对白在前，各按编号升序）：

    - `kind`：`"dialogue"` / `"narration"`；`index` 从 1 起（`id` = `D1` / `N1`）；
    - `text`：**实际播出文本**——无改编时是逐字原文；有 `voice_adaptations` 时是
      已批准改编句（基底仍保存在计划数组里，只用于出处检查）；
    - `source` / `fact_refs`：只有旁白有（对白恒为 `""` / `[]`）；
    - `beats`：**承载它的节拍号**（升序；空表 = 无人承载，由承载关系门报）。

    改编块存在但未开启/批准失效/条目不一致时抛 `AdaptationInvalidError`，不静默退回基底。
    """
    from .beat_carrier import BeatRecord  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    if not isinstance(plan, dict):
        return []
    if not plan.get("voice_adaptations"):
        # 无改编：完全沿用原有读取/规范化行为（空白、类型、fact_refs 不动）。
        _dlg = plan_dialogue_lines(plan)
        _narr_base = plan_narration_entries(plan)
        _narr_bc = _narr_base
    else:
        _dlg = _va.broadcast_dialogue_lines(plan, novel_text)
        _narr_base = plan_narration_entries(plan)
        _narr_bc = _va.broadcast_narration_entries(plan, novel_text)
    # 对白条目的**说话人**来自已批准改编（`voice_adaptations.entries[].speaker`）。
    # 2026-10-31 复核：条目此前不带 speaker，于是消费侧只能靠文本前缀或 main_subject
    # 猜——而改编句拆镜后前缀会丢。这里只搬运**已批准条目**里的 speaker（上面
    # broadcast_dialogue_lines 已经校验过改编块，未批准/失效会先抛错）。
    _spk: dict = {}
    if isinstance(plan, dict) and plan.get("voice_adaptations"):
        for _e in (plan["voice_adaptations"].get("entries") or []):
            if str(_e.get("kind") or "") != VOICE_KIND_DIALOGUE:
                continue
            _idx, _name = _e.get("index"), str(_e.get("speaker") or "").strip()
            if isinstance(_idx, int) and _name:
                _spk[_idx] = _name
    # Lightweight plans bind speaker with the voice UID, not the line text:
    # two people can legitimately say the same words, including after compliance mapping.
    speech = plan.get("speech")
    by_ref = (speech or {}).get("voices") if isinstance(speech, dict) else {}
    by_uid: dict = {}
    for item in plan.get("voice_units") or []:
        if not isinstance(item, dict) or item.get("source_kind") != "novel_speech":
            continue
        uid, speaker = item.get("unit_uid"), item.get("speaker")
        if isinstance(uid, str) and uid and isinstance(speaker, str) and speaker.strip():
            by_uid.setdefault(uid, set()).add(speaker.strip())
    entries: list = []
    for _i, _t in enumerate(_dlg, 1):
        declared = (by_ref or {}).get(f"D{_i}") if isinstance(by_ref, dict) else {}
        unit_uid = declared.get("unit_uid") if isinstance(declared, dict) else None
        speakers = by_uid.get(unit_uid, set()) if isinstance(unit_uid, str) else set()
        speaker = _spk.get(_i) or (next(iter(speakers)) if len(speakers) == 1 else "")
        entries.append({"kind": VOICE_KIND_DIALOGUE, "index": _i, "id": "D%d" % _i,
                        "text": _t, "source": "", "fact_refs": [], "beats": [],
                        **({"speaker": speaker} if speaker else {})})
    for _i, _e in enumerate(_narr_base, 1):
        _bc = _narr_bc[_i - 1] if _i <= len(_narr_bc) else _e
        entries.append({"kind": VOICE_KIND_NARRATION, "index": _i, "id": "N%d" % _i,
                        "text": str(_bc.get("text") or _e["text"]),
                        "source": _e["source"],
                        "fact_refs": list(_e.get("fact_refs") or ()), "beats": [],
                        **({"voice_role": _e["voice_role"]} if "voice_role" in _e else {})})
    _index = {(e["kind"], e["index"]): e for e in entries}
    for _b, _bt in enumerate((plan.get("shot_beats") or []), 1):
        _kind, _k = BeatRecord.parse(str(_bt)).carrier()
        _ent = _index.get((_kind, _k)) if _k else None
        if _ent is not None:
            _ent["beats"].append(_b)
    return entries
def broadcast_narration_entries(plan, novel_text: str = "", *, script=None) -> list:
    """旁白播出文本；有已投影的执行稿时，按固定声音编号消费合规形式。"""
    if isinstance(plan, dict) and plan.get("voice_adaptations"):
        return _va.broadcast_narration_entries(plan, novel_text)
    entries = plan_narration_entries(plan)
    if not entries or not isinstance(script, dict):
        return entries
    from shared.speech_execution import resolve_speech_execution
    voices = resolve_speech_execution(script, plan=plan)["voices"]
    return [{**entry, "text": (voices.get(f"N{index}") or {}).get("text", entry["text"])}
            for index, entry in enumerate(entries, 1)]
def broadcast_dialogue_lines(plan, novel_text: str = "") -> list:
    """对白**播出文本**；无改编时直接返回原有规范化结果."""
    if not isinstance(plan, dict) or not plan.get("voice_adaptations"):
        return plan_dialogue_lines(plan)
    return _va.broadcast_dialogue_lines(plan, novel_text)
def approved_voice_texts(plan, *, novel_text: str = "") -> list:
    """计划**批准播出**的全部声音文本（旁白 Nk + 对白 Dk，含已批准改编）.

    用途：后处理（finalize 的确定性约束）必须能区分「模型自写文本」与「计划批准
    文本」——后者是播出合同，不得被省略号归一、说话人回填等启发式改写。
    缺席计划返回空表；不可消费的计划向外报告错误，不静默降级。
    """
    if not isinstance(plan, dict):
        return []
    entries = plan_voice_entries(plan, novel_text=novel_text)
    out: list = []
    for e in entries:
        t = str(e.get("text") or "").strip()
        if t:
            out.append(t)
    return out
def approved_voice_fragments(plan, *, novel_text: str = "") -> tuple[str, ...]:
    """Full approved entries and contiguous sentence spans; never rewrite text.

    This is a preservation guard, not proof of coverage, speaker identity or timing.
    Failure to read an adaptation propagates to the caller instead of enabling
    heuristic rewriting on an unreadable plan.
    """
    from .voice_represent import _SENT_END_CHARS  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    result = set()
    for text in approved_voice_texts(plan, novel_text=novel_text):
        boundaries = [0] + [i + 1 for i, ch in enumerate(text)
                            if ch in _SENT_END_CHARS
                            and (i + 1 == len(text) or text[i + 1] not in _SENT_END_CHARS)]
        if boundaries[-1] != len(text):
            boundaries.append(len(text))
        for n, start in enumerate(boundaries[:-1]):
            for end in boundaries[n + 1:]:
                fragment = text[start:end].strip()
                if fragment:
                    result.add(fragment)
    return tuple(sorted(result))
def is_approved_voice_fragment(text, fragments, characters=None) -> bool:
    """Exact match, optionally removing a recognized speaker prefix."""
    from shared.dialogue import strip_narration_label, strip_speaker_prefix
    if not isinstance(text, str) or not text:
        return False
    # 2026-11-22（S14-07 ch2_r04）：「旁白：」是**不播出**的显示标签（与估时、TTS 同一口径）。
    # 不剥它就认不出批准旁白，长句断句便往逐字旁白里插逗号（「衙门的，一个检校」），
    # 候选随即被判 extra_dialogue / plan_refs_narration_missing——三个候选全军覆没。
    return (text in fragments or strip_speaker_prefix(text, characters) in fragments
            or strip_narration_label(text) in fragments)
def voice_text_key(text) -> str:
    """声音文本的**保真比对键**：省略号折叠 + 删标点/空白，其余逐字保留.

    只用于判断「这段是不是某条批准文本」；返回键相等不代表可以改写原文本——
    冻结的是原字符串，本函数不产生播出文本。
    """
    from .voice_represent import _source_norm  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    return _source_norm(text)
def voice_seconds(entries, kind=None) -> float:
    """声音条目的发声时长合计（对白与旁白**共用同一估算器**，可按种类分账）."""
    _items = entries if isinstance(entries, list) else plan_voice_entries(entries)
    return round(sum(_estimate_duration(str(e.get("text") or ""))
                     for e in _items
                     if kind is None or e.get("kind") == kind), 2)
def _voice_span_override(plan, entry, shots, declared_shots):
    """可声明的跨镜延续：原句完整登记在首镜，允许声音延到相邻后续镜.

    计划字段：``voice_spans = {"N2": ["3","4"]}``（键为声音 id）。
    只接受**连续、存在、首镜已声明且首镜正文完整包含该句**的范围；
    其余（跳镜、倒序、越界、首镜未登记全文）一律 ``ValueError`` 拒收。
    """
    spans = (plan or {}).get("voice_spans")
    if not isinstance(spans, dict):
        return None
    raw = spans.get(str(entry.get("id") or ""))
    if raw is None:
        raw = spans.get(str(entry.get("index")))
    if raw is None:
        return None
    if isinstance(raw, dict):
        raw = raw.get("shots")
    if not isinstance(raw, list) or not raw:
        raise ValueError("voice_span_invalid: %s 需要非空镜头数组" % entry.get("id"))
    try:
        ids = [str(int(x)) for x in raw]
    except (TypeError, ValueError):
        raise ValueError("voice_span_invalid: %s 镜头号必须是整数" % entry.get("id"))
    pos = {str(s.get("index")): i for i, s in enumerate(shots or [])
           if isinstance(s, dict) and s.get("index") is not None}
    if any(sid not in pos for sid in ids):
        raise ValueError("voice_span_invalid: %s 含不存在镜头 %s" % (entry.get("id"), ids))
    if len(set(ids)) != len(ids):
        raise ValueError("voice_span_invalid: %s 镜头重复 %s" % (entry.get("id"), ids))
    ordered = [pos[sid] for sid in ids]
    if ordered != list(range(ordered[0], ordered[0] + len(ordered))):
        raise ValueError("voice_span_invalid: %s 必须连续，得到 %s" % (entry.get("id"), ids))
    if ids[0] not in {str(x) for x in declared_shots}:
        raise ValueError("voice_span_invalid: %s 首镜 %s 未声明承载" % (entry.get("id"), ids[0]))
    first = next(s for s in shots if str(s.get("index")) == ids[0])
    if str(entry.get("text") or "") not in str(first.get("narration_segment") or ""):
        raise ValueError("voice_span_invalid: %s 首镜未完整登记原句" % entry.get("id"))
    return ids
def _director_narration_span(execution, shots, ref, declared_shots):
    """Prove an actual contiguous narration from compiler-owned speech windows.

    Resolved coordinates are the authorized playback projection, including
    explicitly mapped compliance text. Never infer location from frozen text
    alone, and never fall back to the legacy sentence matcher on failure.
    """
    from shared.speech_execution import STATUS_RESOLVED, render_director_speech_text
    from .voice_represent import _shot_indexes_consecutive
    if execution.get("status") != STATUS_RESOLVED:
        return []
    voice = execution.get("voices", {}).get(ref)
    if not voice or voice.get("kind") != "narration":
        return []
    text = voice.get("text") or ""
    cursor = 0
    result = []
    positions = []
    for pos, shot in enumerate(shots):
        sid = shot.get("index")
        rows = execution.get("shots", {}).get(sid, {}).get("windows", [])
        own = [w for w in rows if w["voice_ref"] == ref]
        if not own:
            continue
        if str(sid) not in declared_shots:
            return []
        projected, _ = render_director_speech_text(
            [(w["text"], execution["voices"][w["voice_ref"]]["kind"], w.get("speaker", "")) for w in rows])
        if shot.get("narration_segment") != projected:
            return []
        for w in own:
            start, end = w["text_span"]
            if start != cursor or end <= start or end > len(text) or w["text"] != text[start:end]:
                return []
            cursor = end
        result.append(str(sid))
        positions.append(pos)
    if (not result or cursor != len(text)
            or positions != list(range(positions[0], positions[0] + len(positions)))
            or not _shot_indexes_consecutive(result)):
        return []
    return result


def voice_units(plan, shots, *, full_shots=None) -> list:
    """声音条目 → **镜头或连续片段**（成片里的实际落点）——生成验收与音轨消费共用.

    每条返回 `{kind, index, id, text, source, fact_refs, start_shot, end_shot,
    shot_indexes, n_shots}`：

    - **起点** = 声明承载它的镜头里**第一个有文本的**那一镜（对白还可由
      `plan_refs.lines` 直接声明，与节拍承载取并集）；前导空镜（建立镜）合法——
      与台词侧「锚在真的说这句的那一镜」同口径 ⇒ 它是 `start_shot` 而不是
      `declared_shot`（后者是**完整镜头坐标**里最早声明承载节拍的那一镜，可能为空镜）；
    - `shot_indexes` = 从起点起**连续**消费完这条声音文本的镜头序号序列（判据与
      `_line_span_in_units` 同源：单镜整句包含，或起点对齐 + 跨镜连续分解），
      **且这些镜头在完整镜头列表里也必须连续**——中间夹一个没有文本的镜头即
      「空镜中断承载」，落点作废（复核第 8 轮：只在单元序列里连续会放过
      「第 2、4 镜」这种被切断的形态）；
      一条旁白因此可以**跨镜连续播放**，一条台词也可以按句末切分跨镜讲完——
      这正是复核第 7 轮 P1 的缺口：以前旁白在这一层要求「整条落在某一个镜头里」，
      而计划层的可表示性判据允许按句末切分，两份假设不一致；
    - 拼不出连续片段时 `shot_indexes` 为空表（调用方各自按自己的判据报错：
      生成验收报 `plan_refs_*`，音轨消费按「缺音轨必须失败」处理）。
    """
    from .beat_carrier import BeatRecord  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    from .contract_checks import coerce_ref_index  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    from .voice_represent import (  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
        _line_span_in_units,
        _shot_indexes_consecutive,
        plan_voice_cross_shot_spans,
    )
    entries = plan_voice_entries(plan)
    if not entries:
        return []
    _shots = [s for s in (shots or []) if isinstance(s, dict)]
    from shared.speech_execution import plan_declares_contract, resolve_speech_execution
    declared_contract = plan_declares_contract(plan)
    full = [row for row in (full_shots or []) if isinstance(row, dict)]
    # A selected subset must derive complete unit locations from the full
    # authoritative projection. Never turn missing out-of-subset windows into
    # a legacy text match, or truncate an audio unit.
    native = declared_contract and any("director_state_delta" in sh for sh in [*_shots, *full])
    if native and full_shots is not None:
        by_index = {str(sh.get("index")): sh for sh in full}
        chosen = {str(sh.get("index")) for sh in _shots}
        same = len(by_index) == len(full) and len(chosen) == len(_shots) and all(
            str(sh.get("index")) in by_index and sh == by_index[str(sh.get("index"))] for sh in _shots)
        units = voice_units(plan, full)
        for unit in units:
            span = unit["shot_indexes"]
            if not same or not set(span) <= chosen:
                unit.update(start_shot=None, end_shot=None, shot_indexes=[], n_shots=0)
        return units
    execution = resolve_speech_execution({"shots": _shots}, plan=plan) if declared_contract else {}
    playback = execution.get("voices", {})
    # **两套坐标并存，不许混用**（复核第 8 轮 P1）：
    #   镜头坐标 `_shot_pos`：镜头序号 → 在完整镜头列表里的位置（判「连续片段」用）；
    #   单元坐标 `_unit_pos`：镜头序号 → 在**文本单元序列**里的下标（喂匹配器用）。
    # 旧实现把镜头坐标直接当单元坐标喂给匹配器：前面有空镜时起点整体偏后 ⇒ 整条旁白
    # 被误报缺失；中间有空镜时「2、4 镜」在单元序列里相邻 ⇒ 被判成连续。
    _shot_pos = {str(s.get("index")): i for i, s in enumerate(_shots)}
    units_raw: list = []
    _unit_shot: list = []
    _unit_pos: dict = {}
    for _s in _shots:
        _n = str(_s.get("narration_segment") or "").strip()
        if _n:
            _unit_pos[str(_s.get("index"))] = len(units_raw)
            _unit_shot.append(str(_s.get("index")))
            units_raw.append(_n)
    _beats = [str(b) for b in ((plan or {}).get("shot_beats") or [])]
    _decl: dict = {}
    for s in _shots:
        sid = str(s.get("index"))
        r = s.get("plan_refs") if isinstance(s.get("plan_refs"), dict) else {}

        def _mark(_kind, _k):
            _lst = _decl.setdefault((_kind, _k), [])
            if sid not in _lst:
                _lst.append(sid)

        for _raw in (r.get("beats") or []):
            _b = coerce_ref_index(_raw, "B")
            if not _b or not 1 <= _b <= len(_beats):
                continue
            _kind, _k = BeatRecord.parse(_beats[_b - 1]).carrier()
            if _k:
                _mark(_kind, _k)
        for _raw in (r.get("lines") or []):
            _d = coerce_ref_index(_raw, "D")
            if _d:
                _mark(VOICE_KIND_DIALOGUE, _d)
    out: list = []
    for e in entries:
        _sids = _decl.get((e["kind"], e["index"])) or []
        _first = _sids[0] if _sids else None
        _span: list = []
        if native and e["kind"] == "narration":
            _span = _director_narration_span(execution, _shots, e["id"], _sids)
        else:
            _authorized = plan_voice_cross_shot_spans(
                plan, voice_id=e.get("id"), text=e["text"],
            )
            # 起点：声明承载它的**任一**镜头（坐标在这里从镜头坐标换成单元坐标）。
            # 2026-11-07（run13/run15 实测）：一个节拍可由多镜共同承载，旁白完全可能
            # 落在**后**一镜（前一镜在说别的）。旧实现只取「第一个有文本的声明镜头」当
            # 起点，后一镜的合法落点被漏判 → 假阴性 plan_refs_narration_missing。
            # 现在遍历全部声明镜头作候选起点，任一起点能完整匹配（或按句末跨镜拼回）
            # 即算合法落点。
            _starts = [_unit_pos[_s] for _s in _sids if _s in _unit_pos]
            _hit = False
            _units: list = []
            for _cand_start in _starts:
                _hit, _join, _units = _line_span_in_units(
                    e["text"], units_raw, _cand_start,
                    authorized_spans=_authorized,
                    unit_shots=_unit_shot,
                )
                if _hit:
                    break
            if _hit:
                _cand = [_unit_shot[_u] for _u in _units
                         if 0 <= _u < len(_unit_shot)]
                # **连续片段按镜头坐标连续**：中间夹一个没有文本的镜头 = 声音被切断
                # （空镜中断承载）。只在单元序列里连续是不够的——那正是反例 2 的假绿。
                # 同时按 `shot.index` 数值严格相邻校验（与 check_script_dialogue_integrity
                # 同源）：镜头列表里没有空镜对象但镜号 [1,3] 跳号也不得算合法跨镜承载。
                if (_cand
                        and all(_shot_pos[_cand[_i + 1]] == _shot_pos[_cand[_i]] + 1
                                for _i in range(len(_cand) - 1))
                        and _shot_indexes_consecutive(_cand)):
                    _span = _cand
            _override = _voice_span_override(plan, e, _shots, _sids)
            if _override is not None:
                _span = _override
        text = (playback.get(e["id"]) or {}).get("text", e["text"])
        out.append({"kind": e["kind"], "index": e["index"], "id": e["id"],
                    "text": text, "source": e["source"],
                    "fact_refs": list(e["fact_refs"]),
                    **({"voice_role": e["voice_role"]} if "voice_role" in e else {}),
                    # 最早声明承载它的那条节拍的镜头（None = 没有任何镜头声明：
                    # 「无人承载」由覆盖门单独报，与「声明了但文本拼不出来」是两种结论）
                    "declared_shot": _first,
                    "start_shot": _span[0] if _span else None,
                    "end_shot": _span[-1] if _span else None,
                    "shot_indexes": _span, "n_shots": len(_span),
                    "est_sec": round(_estimate_duration(text), 2)})
    return out
#: 省略号折叠（`_source_norm` 与切片映射必须**同一条**正则）
_ELLIPSIS_RE = re.compile(r"\.{2,}|…{1,}")
#: 分片后要剥掉的**边缘排版符号**（引号/括号/空白）——它们不该进合成文本；
#: 句末标点（。！？…）**保留**：那是台词的一部分。
_EDGE_QUOTES = "“”‘’\"'「」『』（）()《》〈〉 	　"
def _norm_index_map(text) -> tuple:
    """`(归一化文本, [归一化下标] → 原文字符下标)`——按归一化位置切原文用.

    与 `_source_norm` **同一套变换、同一顺序**（先折省略号、再删标点与空白），
    否则切片会与核验口径错位。`_source_norm` 只删字不改序，所以每个归一化字符都能
    对回一个原文字符（省略号折叠取整段的首字符）。
    """
    from .pf_common import _PUNCT_CHARS  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    s = str(text or "")
    out: list = []
    idx: list = []
    i, n = 0, len(s)
    while i < n:
        m = _ELLIPSIS_RE.match(s, i)
        if m:
            out.append("…")
            idx.append(i)
            i = m.end()
            continue
        ch = s[i]
        if ch not in _PUNCT_CHARS and ch not in (" ", "　", "\n"):
            out.append(ch)
            idx.append(i)
        i += 1
    return "".join(out), idx
def shot_voice_entries(shot, plan) -> list:
    """该镜**声明承载**的声音条目（对白在前、各自按序号升序）——分流的唯一依据.

    对白：该镜 `plan_refs.lines` 直接声明的 ∪ 它声明的节拍所承载的；
    旁白：由节拍承载（旁白没有 `plan_refs.lines` 一类的直接声明）。
    """
    from .beat_carrier import BeatRecord  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    from .contract_checks import coerce_ref_index  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    if not isinstance(shot, dict):
        return []
    entries = plan_voice_entries(plan)
    if not entries:
        return []
    _index = {(e["kind"], e["index"]): e for e in entries}
    _beats = [str(b) for b in ((plan or {}).get("shot_beats") or [])]
    r = shot.get("plan_refs") if isinstance(shot.get("plan_refs"), dict) else {}
    picked: list = []
    _seen: set = set()

    def _take(_kind, _k):
        _e = _index.get((_kind, _k))
        if _e is not None and (_kind, _k) not in _seen:
            _seen.add((_kind, _k))
            picked.append(_e)

    for _raw in (r.get("lines") or []):
        _d = coerce_ref_index(_raw, "D")
        if _d:
            _take(VOICE_KIND_DIALOGUE, _d)
    for _raw in (r.get("beats") or []):
        _b = coerce_ref_index(_raw, "B")
        if not _b or not 1 <= _b <= len(_beats):
            continue
        _kind, _k = BeatRecord.parse(_beats[_b - 1]).carrier()
        if _k:
            _take(_kind, _k)
    _order = {VOICE_KIND_DIALOGUE: 0, VOICE_KIND_NARRATION: 1}
    return sorted(picked, key=lambda e: (_order.get(e["kind"], 9), e["index"]))
def shot_dialogue_entry(shot, plan):
    """该镜**对白片段**的结构化承载条目（唯一一条才返回，否则 None）.

    判据与 `shot_voice_parts` 同源（`shot_voice_entries`），所以不会"在
    `voice_adaptations` 里碰巧找到一个 speaker"——条目必须是**本镜声明**的。
    多于一条对白条目时返回 None：多人对白不能被整体套成一个声线。

    2026-10-31 复核：说话人解析要用这个，而不是 `main_subject` 的长度启发式。
    """
    entries = shot_dialogue_entries(shot, plan)
    return entries[0] if len(entries) == 1 else None
def shot_dialogue_entries(shot, plan) -> list:
    """该镜声明的**全部**对白条目（顺序同 `shot_voice_entries`）.

    判定"是否只有一个人说话"要用这张表，而不是 `shot_dialogue_entry` 的 None：
    None 既可能表示"没有对白"，也可能表示"有多条"，两者的处置完全不同。
    """
    return [e for e in shot_voice_entries(shot, plan)
            if str(e.get("kind") or "") == VOICE_KIND_DIALOGUE]
def shot_voice_parts(shot, plan) -> dict:
    """单镜的**声音分流**：把 `narration_segment` 按结构化声音条目分成对白/旁白.

    复核第 8 轮 P1：「串行、异步 TTS 与视频提示消费同一份对白／旁白分流结果，
    不能再把整段 `narration_segment` 当对白文本」。三种消费方（step02 视频提示、
    step03 串行/异步 TTS）都从这里取，判据只有一份。

    返回 `{"dialogue", "narration", "prefix", "entries", "split_ok"}`：

    - `prefix` = 说话人前缀（音色识别要用，**不进**合成文本）；
    - 该镜的每个条目在正文里按**归一化位置**定位并切片（长台词跨镜拆分时只取本镜
      实际消费的那一段，不是整条）；
    - 定位不成序（净化替换 / 跨镜形态异常）⇒ `split_ok=False` 且**不丢内容**
      （整段归给它承载的第一类），交调用方告警；这种形态上游生成验收本来就会拒收。

    计划**没有声音条目**（旧稿/无契约）时两个正文都是空串、`entries` 为空，
    调用方回退历史口径——不静默改变无契约稿的行为。
    """
    from .voice_represent import _source_norm, _split_speaker_prefix  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    out = {"dialogue": "", "narration": "", "prefix": "", "entries": [],
           "split_ok": True}
    seg = str((shot or {}).get("narration_segment") or "").strip()
    if not seg:
        return out
    entries = shot_voice_entries(shot, plan)
    if not entries:
        return out
    _pfx, body = _split_speaker_prefix(seg)
    out["prefix"], out["entries"] = _pfx, entries
    from shared.speech_execution import plan_declares_contract, plan_deliveries, render_director_speech_text
    # A single exact, declared playback window already has source coordinates.
    # The normalized index below starts at the first non-punctuation character
    # and otherwise loses an authored leading comma/ellipsis. Recover the
    # actual rendered body only after proving the *whole* projection equal to
    # the frozen slice (including speaker and punctuation), never manufacture
    # a missing/tampered line from the plan. Mixed/legacy/adapted paths stay put.
    if plan_declares_contract(plan) and not plan.get("voice_adaptations") and len(entries) == 1:
        speech_block = (shot or {}).get("speech")
        windows = speech_block.get("windows") if isinstance(speech_block, dict) else None
        if isinstance(windows, list) and len(windows) == 1 and isinstance(windows[0], dict):
            entry, window = entries[0], windows[0]
            ref, kind, speaker = entry.get("id"), entry.get("kind"), entry.get("speaker") or ""
            span = window.get("text_span")
            raw = str(entry.get("text") or "")
            deliveries, problems = plan_deliveries(plan)
            if (not problems and ref == window.get("voice_ref") and isinstance(span, list) and len(span) == 2
                    and all(isinstance(n, int) and not isinstance(n, bool) for n in span)
                    and 0 <= span[0] < span[1] <= len(raw)
                    and ((kind == "dialogue" and speaker and deliveries.get(ref) in ("spoken", "inner_monologue"))
                         or (kind == "narration" and deliveries.get(ref) == "narration"))):
                expected = raw[span[0]:span[1]]
                projected, _ = render_director_speech_text([(expected, kind, speaker)])
                if seg == projected:
                    rendered = seg[len(speaker) + 2:-1] if kind == "dialogue" else seg
                    if rendered == expected:
                        out[kind] = rendered
                        return out
    norm_body, idx = _norm_index_map(body)
    found: list = []          # [(起始归一化下标, 结束, 条目)]
    missing: list = []
    from shared.content_safety import sanitize_narration
    can_project = plan_declares_contract(plan) and not plan.get("voice_adaptations")
    for e in entries:
        raw = str(e.get("text") or "")
        _ne = _source_norm(raw)
        _p = norm_body.find(_ne) if _ne else -1
        if _p < 0 and can_project:
            _ne = _source_norm(sanitize_narration(raw))
            _p = norm_body.find(_ne) if _ne else -1
        if _p >= 0:
            found.append((_p, _p + len(_ne), e))
        else:
            missing.append(e)

    def _raw(_a, _b):
        """按归一化区间切原文（切到**原始边界**，句末标点不丢；两端排版符号剥掉）."""
        _s = idx[_a] if _a < len(idx) else len(body)
        _t = idx[_b] if _b < len(idx) else len(body)
        return body[_s:_t].strip(_EDGE_QUOTES), _t

    if not missing:
        # **按正文里的实际位置**排序与核验——**不预设「对白在前、旁白在后」**：顺序
        # 假设只属于排版，不属于切片。旧实现按 kind 排序后要求位置非降，旁白句写在
        # 对白句之前（合法写法）就会判 `split_ok=False`，随后整段归给对白 ⇒ 同一条
        # 旁白被对白轨与旁白轨各合成一次、合并时叠着播（复核第 8 轮确认的真缺陷）。
        found.sort(key=lambda x: x[0])
        _cnorm = 0                    # 游标在**归一化坐标**里走（`_a`/`_b` 都是归一化下标）
        _ok = True
        for _a, _b, e in found:
            if _a < _cnorm:           # 重叠（例如旁白正文包含对白句）：分不干净，走降级
                _ok = False
                break
            _piece, _ = _raw(_a, _b)
            out[e["kind"]] += _piece
            _cnorm = _b
        if _ok:
            return out
        found = []
        missing = list(entries)

    if found and len({e["kind"] for e in missing}) == 1:
        # 有定位不到的条目：用**已知切片之间的空缺**回填给那一类——绝不把整段丢给对白
        # （那正是「旁白被对白轨念一遍、旁白轨再念一遍」的来源）。
        _mk = missing[0]["kind"]
        _known = sorted(found, key=lambda x: x[0])
        _cnorm = 0                    # 同上：归一化坐标
        _ok = True
        for _a, _b, e in _known:
            if _a < _cnorm:
                _ok = False
                break
            if _a > _cnorm:
                _gap, _ = _raw(_cnorm, _a)
                out[_mk] += _gap
            _piece, _ = _raw(_a, _b)
            out[e["kind"]] += _piece
            _cnorm = _b
        if _ok:
            if _cnorm < len(idx):
                _tail, _ = _raw(_cnorm, len(idx))
                out[_mk] += _tail
            return out

    # 两道都失败（条目文本在本镜文本里一个都定位不到 / 互相重叠）：降级 + 显式标记。
    # 调用方必须看得见——`gen_narration_tts` 会**拒绝**这种镜头的旁白，宁可不生成，
    # 也不产出一条会被对白轨重复念的音轨。
    out["split_ok"] = False
    if any(e["kind"] == VOICE_KIND_DIALOGUE for e in entries):
        out["dialogue"] = body
    else:
        out["narration"] = body
    return out
def shot_needs_dialogue_track(shot, plan) -> bool:
    """该镜**应该**有一条对白 TTS 轨吗——与生成器（`gen_shot_tts`）**同一判据**.

    复核第 8 轮视角扫描实测：收尾核对与缺轨检查若仍用标点启发式 `has_dialogue`，那么
    「纯旁白镜、正文里带引号」会让两道检查都判「缺对白轨」而整章失败——而生成器按
    结构化分流根本不会为它产出音轨。判据必须只有一份。
    """
    parts = shot_voice_parts(shot, plan)
    if parts["entries"]:
        return bool(parts["dialogue"].strip())
    from shared.dialogue import has_dialogue
    return has_dialogue(str((shot or {}).get("narration_segment", "")).strip())
def layout_voice_entries(units, windows_by_shot, durations=None,
                         occupied=None) -> tuple:
    """声音条目 → **最终时间轴上的播放区间**（顺序、重叠、可用时长一并核）.

    复核第 8 轮 P1：「两条顺序旁白在音轨落点表中都得到 start=5.0，随后会同时播放」
    ——「在哪些镜头」解决不了「镜内何时开始、按什么顺序」。排版规则（确定性、单源）：

    - **顺序** = 对白在前、各自按序号升序（D1..Dn，N1..Nn）；同一镜内的多条声音按此
      顺序**依次**播放，前一条把**它覆盖的每个镜头**的可用起点都往后推 ⇒ 不重叠；
    - 每条的可用时长 = 从它的起点到**承载片段末镜**的窗口终点；排不进 ⇒ 报
      「可用时长不足」，**不截句**、不静默重叠。

    `windows_by_shot` = `{镜头序号: (start, end)}`：step04 用真实 `clip_windows`；
    step03 用计划 `duration_sec` 累加出的窗口——两处**同一份排版规则**。
    `durations` = `{声音 id: 秒}`：**手上已有真实音轨时（step04）必须传它**——用
    `_estimate_duration(text)` 的估时（±20%）排出来的时间轴，同镜两条旁白仍可能小幅重叠。
    `occupied` = `{声音 id: [(start, end), …]}`：**已经由调用方确定的播放区间**（对白轨
    从每个承载镜的窗口起点开始播）——直接登记为已占、不由排版决定其起点。这样「排版用的
    占用区间」与「实际播放的音轨」**逐条对应**：一条对白跨 N 镜就有 N 条物理音轨，
    每条计一次（2026-10-01 复核：只算第一条会让旁白提前进入后面的对白区间）。
    返回 `(tracks, problems)`；`tracks` 每项含 `start/end/dur/order_in_shot`。
    """
    tracks: list = []
    problems: list = []
    # **全局已占区间**（不是「按镜头记游标」）：前一条可能**跨镜**播放，序号更小、
    # 起点更早的后一条若只看自己起点那个镜头的游标，就会排进已被占用的时间段——
    # 同镜与跨镜必须一视同仁（视角扫描实测：N2 跨 1-2 镜时 N1 仍排在区间内，重叠
    # 1.00s 而 problems 为空）。
    _busy: list = []
    _order = {VOICE_KIND_DIALOGUE: 0, VOICE_KIND_NARRATION: 1}
    _units = sorted(units or [],
                    key=lambda x: (_order.get(x.get("kind"), 9), x.get("index") or 0))
    for u in _units:
        # ① 已确定的播放区间（对白轨）先全部登记为已占——排版顺序保证对白在前
        _fixed = list((occupied or {}).get(u.get("id")) or [])
        if _fixed:
            for _iv in _fixed:
                _busy.append((float(_iv[0]), float(_iv[1])))
            _busy.sort()
            continue
        run = list(u.get("shot_indexes") or [])
        if not run:
            continue
        w0 = windows_by_shot.get(run[0])
        w1 = windows_by_shot.get(run[-1]) or w0
        if not w0:
            continue
        # 时长必须先算：推起点要用**本条**的时长判断区间是否重叠（用上一轮的残留值
        # 会让「从 0 开始的 3 秒旁白」压进已被占的 [2.0,3.2] 而不报错）。
        dur = float(((durations or {}).get(u.get("id"))) or u.get("est_sec") or 0)
        start = float(w0[0])
        _pushed = True
        while _pushed:                 # 推到不与任何已排布区间重叠为止
            _pushed = False
            for _s0, _e0 in _busy:
                # **区间重叠**（不是「起点落进区间」）：跨镜旁白占着 [2.0,3.2] 时，
                # 另一条从 0 开始的 3 秒旁白同样与它重叠——只看起点会漏掉这种形态。
                if start < _e0 and start + dur > _s0:
                    start = _e0
                    _pushed = True
        # 该条之前有几条**从同一镜开始**（排版顺序的可读读数）
        _order_in_shot = sum(1 for t in tracks if t["shot_indexes"][0] == run[0])
        avail = float(w1[1]) - start
        if dur and avail + 1e-6 < dur:
            problems.append(
                "%s「%s…」排不进承载片段：起点 %.2fs、可用 %.2fs < 需要 %.2fs"
                "（同一镜内排在它前面的声音占掉了时间）——请减少内容或调整镜头，不截句"
                % (u.get("id"), str(u.get("text"))[:16], start, avail, dur))
        tracks.append({"kind": u.get("kind"), "index": u.get("index"), "id": u.get("id"),
                       "text": u.get("text"), "source": u.get("source"),
                       "shot_indexes": run, "order_in_shot": _order_in_shot,
                       "start": round(start, 3), "end": round(start + dur, 3),
                       "dur": dur})
        _busy.append((start, start + dur))
        _busy.sort()
    return tracks, problems
def beats_floor_basis(plan: dict | None) -> dict:
    """节拍的**内容读数**（按承载方式分账）——⚠️ **不构成时间下界**（第 16 轮复核）.

    分账口径（与事件顺序判据同一份承载语义）：
      - `voice`：`载体：台词k／旁白k` 的节拍，与那段声音**同时发生**，时间已计入
        发声预算（`dialogue_sec` / `narration_sec`）；
      - `visual`：`载体：画面` 的节拍；
      - `unlabeled`：没标 / 非法载体的节拍。

    **为什么不乘 `MIN_SHOT_DURATION` 当画面下界**（2026-10-01 复核第 16 轮，反例：
    9 镜 × 10 秒、每镜 4 个画面节拍 + 1 个对白节拍的稿事件契约通过，却被判"至少
    108 秒"）：生成契约明写「**节拍数 ≠ 镜头数**：每个节拍通常展开为 2-4 个镜头……
    **镜数由时长预算决定，不由节拍数决定**」（`prompts.render_execution_contract`），
    `timecode` 的镜头时长也由**文本与 motion_desc** 推出（`_duration_for_text`）——
    全链路没有一处按"节拍"分配时间。所以"节拍数 × 3 秒"既不是下界也不是上界，它是把
    **表达方式**（模型写了几个节拍）当成了"独占几个时间段"。一条节拍到底独占多少时间，
    只能看它**实际被哪些镜承载**（在生成稿里），计划层无从判断——所以计划层的下界只
    取**发声预算**那一条有真实估算器的量。
    """
    from .beat_carrier import BeatRecord  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    visual = voice = unlabeled = 0
    for _b in ((plan or {}).get("shot_beats") or []):
        if not str(_b or "").strip():
            continue
        _kind, _k = BeatRecord.parse(str(_b)).carrier()
        if _kind in ("dialogue", "narration"):
            voice += 1
        elif _kind == "visual":
            visual += 1
        else:
            unlabeled += 1
    return {"visual": visual, "voice": voice, "unlabeled": unlabeled,
            "beats": visual + voice + unlabeled}

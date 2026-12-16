# -*- coding: utf-8 -*-
"""定向修复轮·整镜替换提示词拼装（Phase 1）。"""
from __future__ import annotations

import json as _json

from step01_script_gen.orchestrator import repair_apply as _mra
from step01_script_gen.orchestrator import repair_targets as _mtg
from step01_script_gen.orchestrator import runtime as _mrt

_C6_CROSS_FIELD_REDLINE = (
    "**跨字段禁复制红线（C6，仅限 `prompt↔motion_desc`）**：只禁两类——"
    "① **单字段内部**的重复注入 / 自相矛盾（同一字段把同一段描写写两遍）；"
    "② `prompt ↔ motion_desc` 的**整块搬运**（真实入口是 `motion_desc or prompt` "
    "二选一）。`ff_desc ↔ lf_desc`、`prompt ↔ ff_desc/lf_desc` 允许同源复用。\n"
)

_FRAME_COUPLING_REDLINE = (
    "**改名与离场联动红线**：\n"
    "1. 改名或合并身份时，只有**该帧布局已登记并置 `on_screen=true`** 的帧描述里才写角色名，"
    "尚未入场/画外帧描述禁写角色名（会触发 `offscreen_character_name_leak`）。\n"
    "2. 角色中途离场时，在目标帧布局**保留该角色条目并置 `on_screen=false`**（留 pose/states 依据），"
    "勿直接整条删除条目。\n"
    "3. 新增或补齐在场主体时，`frame_layouts.ff`、全部已存在 `frame_layouts.kfs[i]`、`frame_layouts.lf`"
    "须与各帧描述一致且 `on_screen`、实体 `name` 完整。\n"
)


_CUT_AND_TIMING_REDLINE = (
    "相邻切点与状态账本只作证据，不赋予写权。只改解决本轮问题所需的字段，"
    "保持原有动作先后、状态与转移时点；不得把后镜才发生的变化提前。\n"
    "修复发声时长时同时检查镜长和原台词所占发声窗口，不以延长镜头代替调整窗口；"
    "仅 speech_timing 目标若现有空档不足，可按该镜只读估时和上限同步延长。\n"
)


def build_shot_block(tid: str, warns: list, shots_by_id: dict, label_total) -> str | None:
    """渲染单镜修复问题摘要."""
    s = shots_by_id.get(tid)
    if not s:
        return None
    prev_s = shots_by_id.get(f"shot_{s.get('index', 0) - 1}")
    next_s = shots_by_id.get(
        "shot_1" if tid == "hook" else f"shot_{s.get('index', 0) + 1}")
    ctx_lines = []
    if prev_s:
        ctx_lines.append(f"前镜({prev_s.get('index')}) lf_desc: {prev_s.get('lf_desc', '')}")
    if next_s:
        ctx_lines.append(f"后镜({next_s.get('index')}) ff_desc: {next_s.get('ff_desc', '')}")
    ctx = ("\n" + "\n".join(ctx_lines) + "\n") if ctx_lines else ""
    warn_lines = []
    for w in warns:
        if w.startswith("[") and w.find("]") > 0:
            lbl = w[1:w.find("]")]
            total = label_total.get(lbl, 1)
            warn_lines.append(f"  - {w}（同类全片共 {total} 处）")
        else:
            warn_lines.append(f"  - {w}")
    if not warn_lines:
        warn_lines.append("  - （联动目标：改动依据见 REPAIR FEEDBACK 中本镜 audit_issues）")
    warns_str = "\n".join(warn_lines)
    return (
        f"### 待修镜头 {tid}\n"
        f"当前 ff_desc: {s.get('ff_desc', '')}\n"
        f"当前 lf_desc: {s.get('lf_desc', '')}\n"
        f"当前 prompt: {s.get('prompt', '')}\n"
        f"当前 color_tone: {s.get('color_tone', '')}\n"
        f"当前 time_of_day: {s.get('time_of_day', '')}\n"
        f"{ctx}"
        f"问题:\n{warns_str}"
    )


def build_global_block(label_total) -> str:
    """全片错误分布汇总."""
    return (
        "\n**全片错误分布（同类问题总数，按类别聚合）**：\n"
        + "\n".join(f"  - [{l}] 全片共 {n} 处" for l, n in label_total.most_common())
        + "\n"
    )


def build_world_state_context(script: dict | None, picked) -> dict:
    if not isinstance(script, dict):
        return {}
    from step01_script_gen.constraints.world_state import replay_world_state
    replay = replay_world_state(script)
    if not replay["typed"]:
        return {}
    ids = {str(tid).removeprefix("shot_") for tid in picked}
    return {k: v for k, v in replay["shots"].items() if k in ids}


def build_cut_context(shots_by_id, picked, *, narrow_modes=None) -> dict:
    """Only the established cut endpoints, not writable replacement targets."""
    neighbors = _mtg._target_neighbors(shots_by_id)
    context = {}
    for tid in picked:
        chain = neighbors.get(tid, [tid])
        pos = chain.index(tid)
        cuts = {}
        for index, side, field in ((pos - 1, "previous", "lf_desc"), (pos + 1, "next", "ff_desc")):
            if 0 <= index < len(chain):
                adjacent = chain[index]
                shot = shots_by_id[adjacent]
                fields = {field: shot[field]} if shot.get(field) else {}
                policy = _mra.UPDATE_POLICIES.get((narrow_modes or {}).get(tid))
                if policy:
                    fields.update({name: shot.get(name) for name in policy.context_fields})
                if fields:
                    cuts[side] = {"shot_id": adjacent, **fields}
        if cuts:
            context[tid] = cuts
    return context


def build_literal_repair_source(script, shots_by_id, targets, novel_text) -> str:
    """Ground silent shots in uniquely matched plan evidence, not generated narration."""
    if not targets or not novel_text:
        return ""
    from step01_script_gen.plan_feasibility import BeatRecord

    plan = script.get("chapter_outline")
    beats = plan.get("shot_beats") if isinstance(plan, dict) else None
    if not isinstance(beats, list):
        return ""
    excerpts = {}
    for tid in sorted(targets):
        refs = shots_by_id[tid].get("plan_refs")
        ids = refs.get("beats") if isinstance(refs, dict) else None
        if not isinstance(ids, list):
            continue
        for idx in ids:
            if type(idx) is not int or not 0 < idx <= len(beats):
                continue
            evidence = BeatRecord.parse(beats[idx - 1]).evidence.strip("“”\"")
            pos = novel_text.find(evidence) if evidence else -1
            if pos >= 0 and novel_text.find(evidence, pos + 1) < 0:
                end = pos + min(len(evidence), 400) + 240
                excerpts[tid] = novel_text[max(0, pos - 240):end]
                break
    if not excerpts:
        return ""
    return "\n\n## 已定位的原文依据及附近上下文（只读）\n" + _json.dumps(
        excerpts, ensure_ascii=False, separators=(",", ":"))


def build_input_turn(picked: dict, shots_by_id: dict, bank, novel_text: str,
                     audit_issues, *, script: dict | None = None, narrow_modes=None) -> str:
    """INPUT 回合：待修当前分镜 JSON + 角色锚点 + skills + 原文切片."""
    repair_context = {
        "hook": shots_by_id.get("hook") if "hook" in picked else None,
        "shots": {tid: shots_by_id[tid] for tid in picked if tid in shots_by_id},
    }
    if world_state := build_world_state_context(script, picked):
        repair_context["world_state_read_only"] = world_state
    if cut_context := build_cut_context(shots_by_id, picked, narrow_modes=narrow_modes):
        repair_context["cut_context_read_only"] = cut_context
    if isinstance(script, dict):
        reg_spaces = [
            {
                "id": sp.get("id"),
                "kind": sp.get("kind"),
                "regions": [r.get("id") for r in (sp.get("regions") or []) if isinstance(r, dict) and r.get("id")],
            }
            for sp in ((script.get("spatial_contract") or {}).get("spaces") or [])
            if isinstance(sp, dict) and sp.get("id")
        ]
        reg_props = [
            {"id": p.get("id"), "name": p.get("name")}
            for p in (script.get("props") or [])
            if isinstance(p, dict) and p.get("id")
        ]
        if reg_spaces or reg_props:
            repair_context["registered_entities_read_only"] = {
                "spaces": reg_spaces,
                "props": reg_props,
            }
    current_script_json = _json.dumps(
        repair_context, ensure_ascii=False, separators=(",", ":"), default=str,
    )

    char_anchors_str = ""
    if bank:
        try:
            ca = _mrt._build_character_anchors(bank)
            if ca and ca != "无已知角色":
                char_anchors_str = (
                    "## INPUT 2：角色锚点（服装色与身份基准）\n"
                    f"{ca}"
                )
        except Exception:
            char_anchors_str = ""

    try:
        skill_sections, skill_unclassified = _mtg._repair_skill_sections(
            picked,
            {"_audit": [{"code": getattr(_ai, "code", ""),
                         "message": getattr(_ai, "message", "")}
                        for _ai in (audit_issues or [])]},
        )
        if skill_unclassified:
            skills_str = _mrt._load_knowledge_skills()
        else:
            skills_str = _mrt._load_knowledge_skills_for(skill_sections)
    except Exception:
        try:
            skills_str = _mrt._load_knowledge_skills()
        except Exception:
            skills_str = ""

    input_turn = (
        "## INPUT 1：当前待修分镜\n"
        "```json\n"
        f"{current_script_json}\n"
        "```\n\n"
        f"{char_anchors_str}"
    )
    if skills_str:
        input_turn += (
            "\n\n## INPUT 3：写作风格参考（skills 词库）\n"
            f"{skills_str}"
        )

    if novel_text:
        try:
            novel_slice = _mra._build_novel_slice_for_picked(picked, shots_by_id, novel_text, ctx=200)
            if novel_slice:
                input_turn += (
                    "\n\n## INPUT 4：原文切片（对照动作/持物/状态，禁改 narration_segment）\n"
                    f"{novel_slice}"
                )
        except Exception as _e:
            _mrt._logger.warn(f"[WARN] 原文切片构建失败，回退无切片: {_e}")
    return input_turn


def build_inheritance_block(tasks: list) -> str:
    """Shared instructions for the structured and fallback feedback transports."""
    return (
        "\n\nSTATE INHERITANCE ([persistent_state_dropped]): Restore the origin state at each listed frame field. "
        "Do not edit the origin for this task.\n" + _json.dumps(tasks, ensure_ascii=False, separators=(",", ":"))
    )


_VISIBLE_SUBJECT_REPAIR = (
    "补画面漏掉的动物或人物：在相应帧的 frame_layouts 写明可见主体、画面站位及真实接触面，"
    "与画面描述一致。没有登记空间证据的普通落地可写 support.kind=ground；未绑定登记空间时可保留 presence=unknown，"
    "不要把可见主体写成画外。禁止在 frame_prop_states、frame_coverage 或 support 编造未登记引用。\n"
    "若报错（如 spatial_support_missing）已指明须改填具体已登记空间 {\"id\": \"<space_id>\"}"
    "（可按需补 region_id），必须把对应 frame_layouts.*.support 从 {\"kind\": \"ground\"} 改写为该 "
    "{\"id\": \"<space_id>\"}，禁止原样保留 ground；仅在报错未指明任何已登记空间时才可保留 ground。\n"
)


def build_narrow_guidance(modes, witnesses):
    if not modes:
        return ""
    return (
        "\n## 指定镜头的窄修复格式（优先于普通整镜格式）\n"
        "同样放在 shot_replacements；按下列每镜 write_mode 严格选格式，禁止混用完整 shot。\n"
        + ("- subject：仅返回 shot_id 与 updates 对象，例如 "
           '{"shot_id":"1","updates":{"ff_desc":"中景，甲牵着羊入画。"}}。'
           "可写 ff_desc、lf_desc、prompt、keyframes.N.desc、frame_layouts.ff、"
           "frame_layouts.lf 或 frame_layouts.kfs.N。布局槽位给该帧完整人物列表，其余不重写。"
           "frame_coverage、frame_assets、frame_prop_states、音频和时间一律只读。"
           "on_screen 表示画内可见性；presence 表示登记空间中的在场状态，两者不是同一件事。"
           "主体明确可见时写 on_screen=true。有登记空间证据时按事实填写 presence 与合法 support.id；"
           "明确是未登记的局部接触面、且不依赖任何已登记空间时，写 presence=unknown，"
           "用 pose 和 support.surface 保留已知接触事实，不造 id/region_id；"
           "不能用 unknown 代替本应绑定的登记空间。"
           "多人同框时，position 同时写画内方位（画左/画右/画中/前景/中景/后景）与实际接触关系，"
           "不要只写相对位置。未登记局部接触面示例（沿用该帧实际构图）："
           '{"name":"甲","on_screen":true,"presence":"unknown","position":"画中偏右，坐在石凳上",'
           '"pose":"坐姿","support":{"surface":"石凳座面"}}。\n'
           if "subject" in modes.values() else "")
        + ("- time_of_day：仅返回 shot_id 与 updates 对象，例如 "
           '{"shot_id":"1","updates":{"context_bridge":"暮色渐深，转入夜景。"}}。'
           "根据本镜原文与只读相邻切点，优先用 context_bridge 交代已有依据的时间推移，不凭空编造。"
           "只有必要时才写 time_of_day、ff_desc 或 motion_desc，并同时核对前后切点；不能把跳变挪给下一镜。"
           "上面四项之外全部只读，包括 prompt、四张逐帧表、道具登记、音频、时长和时间轴。\n"
           if "time_of_day" in modes.values() else "")
        + ("- speech_timing：只返回 shot_id 与 updates，不返回整镜或 duration 别名。"
           '格式：{"shot_id":"<镜号>","updates":{"speech.windows":[<原窗口记录，只改 start_sec/end_sec>],'
           '"duration_sec":<必要时的新时长>}}。'
           "数组保留原有全部窗口和顺序；原台词、发声绑定、口型与占嘴事实一律只读。\n"
           if "speech_timing" in modes.values() else "")
        + ("- prop：只决定哪几个旧实例槽位确属另一件实体，例如 "
           '{"shot_id":"2","prop_split":{"old_id":"p_old","frames":["ff","kf0"],'
           '"new_prop":{"id":"p_new","name":"布包"}}}。'
           "frames 只能用授权槽位。new_prop.name 和别名必须逐字取自 source_excerpts 中该目标镜的实物名称；"
           "不要沿用旧实例的名称或别名，不要从其他镜取名。该镜原文无法区分新旧实例时不提交。"
           "程序同步帧道具 ID、持有人布局展示名和根 props；不另交整镜、prop_additions 或拾回事件。\n"
           if "prop" in modes.values() else "")
        + _json.dumps({"write_mode": modes, "prop_split_slots": sorted(
            (tid, fid, pid) for tid, fid, pid in witnesses if modes.get(tid) == "prop")},
            ensure_ascii=False, separators=(",", ":")) + "\n"
    )


def build_prop_addition_guidance(script, witnesses, source_by_shot, narrow_modes=None):
    if not witnesses:
        return ""
    readonly = {"allowed_slots": sorted(witnesses), "props": script.get("props", []),
                "source_excerpts": source_by_shot}
    if narrow_modes and all(narrow_modes.get(tid) == "prop" for tid, _, _ in witnesses):
        return "\n道具原文及只读根登记：" + _json.dumps(readonly, ensure_ascii=False, separators=(",", ":")) + "\n"
    return (
        "\n仅在未标为窄修的下列核定槽位确实缺独立的可见持有物实例，且已登记实例不适用时，可选顶层 "
        'prop_additions，例如 [{"id":"p_new","name":"新物件"}]（name/aliases 必须可在该镜的只读原文切片中找到）。'
        "只替换获准槽位中原道具的 id，并用画面布局中的展示名标明；每个新 id 只能由一镜引用，"
        "不改持有人、状态或原实例历史，不写拾回事件，不改删旧登记。无须追加则省略字段。"
        "\n只读槽位（镜、帧、旧 ID）与原登记："
        + _json.dumps(readonly, ensure_ascii=False, separators=(",", ":")) + "\n"
    )


_REPLY_GUIDANCE = (
    "只修被点名的镜头。指定 write_mode 时严格遵守该镜授权，普通镜头优先用 updates 只交变化字段，"
    "未改字段省略。仅在确需整镜替换且获准时改用完整 shot，二者不混用。\n"
    "普通镜头放入 shot_replacements，shot_id 用裸镜号字符串；开场放入 hook_replacement，"
    "shot_id 为 hook。示例空列表仅表示结构，不得照抄清空原帧或布局。\n"
)


def build_repair_turn(feedback_json: dict, top3_hint: str, retry_feedback: str,
                      effect_conflict_block: str, shots_by_id: dict, picked: dict,
                      allowed_by_target: dict | None = None,
                      auth_guidance: str = "", narrow_modes=None) -> str:
    """按镜授权修复，优先提交变化字段。"""
    ordinary = {t: picked[t] for t in picked if t not in (narrow_modes or {})}
    return (
        "## REPAIR FEEDBACK（按 shot 分组）\n"
        "```json\n"
        f"{_json.dumps(feedback_json, ensure_ascii=False, separators=(',', ':'))}\n"
        "```\n\n"
        + top3_hint + retry_feedback + effect_conflict_block +
        "## TASK（按镜定向修复）\n"
        + _REPLY_GUIDANCE
        + (f"- 响应格式示例：{_mra._repair_answer_example(shots_by_id, ordinary)}\n"
           if ordinary or not narrow_modes else "")
        + "- 修复结果按镜独立验收：某镜问题减少且不引入新阻塞即独立提交锁定；"
        "单镜必须同时满足 4 条硬不变量：\n"
        "  1) 保持镜头 `index` 与总镜数不变；\n"
        "  2) 台词文本（`narration_segment`/`subtitle`）与 `speech.windows` 不违反音频执行合同；\n"
        "  3) 只写单镜 `duration_sec <= 上限`，duration 由程序派生；\n"
        "  4) `frame_layouts` 合法（`ff`/`lf`/`kfs` 均为列表、`len(kfs)==len(keyframes)` 且每个条目含非空 `name`）。\n"
        + _C6_CROSS_FIELD_REDLINE
        + _FRAME_COUPLING_REDLINE
        + _VISIBLE_SUBJECT_REPAIR
        + f"{auth_guidance}"
        + _CUT_AND_TIMING_REDLINE
        + "严禁输出未被点名的镜头，严禁删改既定剧情/台词文本与致命伤/服装色 anchor。\n"
    )


def build_fallback_prompt(base_prompt: str, parts: list, global_block: str,
                          top3_hint: str, retry_feedback: str, auth_guidance: str,
                          shots_by_id: dict, picked: dict,
                          allowed_by_target: dict | None = None, narrow_modes=None) -> str:
    """非结构化回退单段 prompt，与结构化请求使用同样写入限制。"""
    ordinary = {t: picked[t] for t in picked if t not in (narrow_modes or {})}
    return base_prompt + (
        "\n\n# 定向修复\n"
        + _REPLY_GUIDANCE
        + (f"格式示例：{_mra._repair_answer_example(shots_by_id, ordinary)}\n"
           if ordinary or not narrow_modes else "\n")
        + "硬约束：保持 index 与镜数不变；台词与 speech.windows 满足语音合同；"
        "只写 duration_sec 且不超单镜上限；frame_layouts 的 ff/lf/kfs 与实体 name 完整。"
        + _C6_CROSS_FIELD_REDLINE
        + _FRAME_COUPLING_REDLINE
        + _CUT_AND_TIMING_REDLINE
        + _VISIBLE_SUBJECT_REPAIR
        + f"{global_block}"
        + top3_hint
        + auth_guidance
        + retry_feedback
        + "\n".join(parts)
    )


_LOCAL_EXIT_EXAMPLE = {
    "shot_replacements": [{
        "shot_id": "1",
        "updates": {"spatial_transitions": [{
            "name": "甲",
            "from": "v1:a",
            "to": "absent",
            "start": "kf0",
            "end": "lf",
            "event": "甲跨出平台，离开平台。",
        }]},
    }],
}


def _local_layout_row(row):
    return {key: row[key] for key in ("name", "presence", "on_screen", "visibility_reason", "support") if key in row}


def _local_frame_rows(table, *, actors=None, frames=None):
    """Keep existing frame positions; omit unneeded layout details, not state."""
    def project(rows, fid):
        if frames is not None and fid not in frames:
            return None
        if not isinstance(rows, list):
            return rows
        return [_local_layout_row(row) for row in rows if isinstance(row, dict)
                and (actors is None or row.get("name") in actors)]

    return {key: [project(rows, f"kf{i}") for i, rows in enumerate(value)]
            if key == "kfs" and isinstance(value, list) else project(value, key)
            for key, value in table.items() if key in ("ff", "kfs", "lf")
            and (frames is None or key == "kfs" or key in frames)}


def _spatial_continuity_instructions(evidence) -> str:
    """State the exact replacement shape for authorized spatial_continuity repairs."""
    predecessors = evidence.get("predecessors") if isinstance(evidence, dict) else None
    if not isinstance(predecessors, dict) or not predecessors:
        return ""
    rows = []
    for sid, prev in predecessors.items():
        if type(prev) is not int:
            continue
        try:
            order = int(sid)
        except (TypeError, ValueError):
            continue
        rows.append((order, str(sid), prev))
    if not rows:
        return ""
    rows.sort()
    pairs = "、".join(f"镜 {sid} 的 prev_shot={prev}" for _, sid, prev in rows)
    example = _json.dumps({"shot_replacements": [
        {"shot_id": sid, "updates": {"spatial_continuity": {"mode": "continuous", "prev_shot": prev}}}
        for _, sid, prev in rows
    ]}, ensure_ascii=False, separators=(",", ":"))
    return (
        "【空间承接声明】predecessors 已指定每镜必须承接的前镜（" + pairs + "）。"
        "spatial_continuity 必须整对象返回 {\"mode\":\"continuous\",\"prev_shot\":<对应整数>}，"
        "prev_shot 必须等于 predecessors 的值（不得沿用镜内旧 prev_shot），"
        "禁止附加 space_id/regions/note 等任何额外字段（精确等值校验，多字段即拒收）。"
        "示例：" + example + "。"
    )


def build_local_contract_turns(shots_by_id, picked, _feedback, evidence) -> tuple[str, str]:
    """Provide scoped evidence and only the target state needed to repair it."""
    shots = {}
    for tid in picked:
        shot = shots_by_id[tid]
        sid = shot["index"]
        fields = evidence["fields"][str(sid)]
        view = {field: shot[field] for field in ("index", *fields) if field in shot}
        slots = {fid for f, fids in fields.items() if f.startswith("frame_") for fid in fids}
        actors = {row["name"] for row in evidence.get("departures", ()) if row["shot_id"] == sid}
        if actors or slots:
            if isinstance(shot.get("frame_layouts"), dict):
                view["frame_layouts"] = _local_frame_rows(
                    shot["frame_layouts"], actors=actors if not slots else None,
                    frames=None if actors else slots,
                )
            keyframes = shot.get("keyframes", [])
            if actors:
                view.update({f: shot[f] for f in ("ff_desc", "lf_desc", "motion_desc") if shot.get(f)})
                view["keyframe_actions_read_only"] = [
                    kf.get("desc", "") if isinstance(kf, dict) else "" for kf in keyframes
                ]
            if slots:
                view["keyframe_count_read_only"] = len(keyframes)
                for f in ("spatial_continuity", "frame_coverage", "frame_assets", "frame_prop_states"):
                    if f in shot:
                        view.setdefault(f, shot[f])
        shots[tid] = view
    context = {"evidence_read_only": evidence, "shots": shots}
    continuity = _spatial_continuity_instructions(evidence)
    return (
        "## 镜级契约恢复依据\n" + _json.dumps(context, ensure_ascii=False, separators=(",", ":")),
        "仅返回 shot_replacements，每项是 {shot_id, updates}。只修改 fields 明示的帧槽或字段；"
        "kf 数组缺项请用字段名.kfs 返回完整数组，保留其余位置。不改根登记、关键帧、镜长、台词、"
        "画面或未授权镜头，禁止编造离场/重置；无证据就不提交。联动目标必须整组给出。\n"
        "离场只追加，不改原有转移；按 departures 原样用 name（不用 character）、from（有分区为 "
        "space_id:region_id，否则为 space_id）、start/end（帧标识，不是秒数），to 固定为 absent。"
        "event 必须引用本镜已有画面动作。例如（本镜动作已写明「甲跨出平台，离开平台。」）："
        + _json.dumps(_LOCAL_EXIT_EXAMPLE, ensure_ascii=False, separators=(",", ":"))
        + (("\n" + continuity) if continuity else ""),
    )


def speech_timing_context(script, targets):
    """Read-only timing facts from the original voice binding, even before it fits."""
    from shared.speech_execution import gate_problems
    from step01_script_gen.repair_fields import _target_id_of
    from step01_script_gen.timecode import (
        effective_duration_sec, estimate_speech_duration, speech_duration_limit, speech_extension_room,
    )

    room = speech_extension_room(script)

    execution, problems = gate_problems(script, plan=script.get("chapter_outline"))
    conflicts = {(str(p.get("shot_index")), p.get("voice_ref")) for p in problems
                 if p.get("code") == "speech_mouth_conflict"}
    voices = execution.get("voices", {})
    output = {}
    for idx, entry in execution.get("shots", {}).items():
        tid = _target_id_of(idx)
        if tid not in targets:
            continue
        shot = _mtg._shot_by_target_id(script, tid)
        limit = effective_duration_sec(shot)
        windows = entry.get("windows") or []
        for window in windows:
            ref = window["voice_ref"]
            if (str(idx), ref) not in conflicts:
                continue
            voice = voices.get(ref) or {}
            start, end = window["text_span"]
            piece = (voice.get("text") or "")[start:end]
            if not piece or limit <= 0:
                continue
            actor = window.get("speaker") or voice.get("speaker")
            occupied = [b for b in entry.get("mouth_blocks") or () if b["actor"] == actor]
            occupied += [w for w in windows if w is not window]
            cursor, gaps = 0.0, []
            for b in sorted(occupied, key=lambda row: row["start_sec"]):
                a, z = min(limit, b["start_sec"]), min(limit, b["end_sec"])
                if a > cursor:
                    gaps.append([round(cursor, 3), round(a, 3)])
                cursor = max(cursor, z)
            if cursor < limit:
                gaps.append([round(cursor, 3), round(limit, 3)])
            output.setdefault(tid, []).append({
                "voice_ref": ref, "text_span": [start, end], "declared_sec": round(estimate_speech_duration(piece), 3),
                "window_sec": round(window["end_sec"] - window["start_sec"], 3),
                "duration_sec": limit, "available_gaps": gaps,
                "chapter_remaining_sec": room, "max_duration_sec": speech_duration_limit(shot, room),
            })
    return output

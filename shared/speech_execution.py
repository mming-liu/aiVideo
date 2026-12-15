# -*- coding: utf-8 -*-
"""发声执行契约 `speech_execution.v1`——声音语义、发声窗口与占嘴约束的**单一权威**.

## 为什么需要这一层

`dialogue/narration` 是**运输与来源**标签：它说明这段声音来自台词还是旁白，以及音色
按哪一类绑定。它**不说明**这段声音在故事世界里是怎么被听见的：

- 人物**真的说出口**（在场者能听见）——嘴必须动，嘴被占用就是物理冲突；
- **心声**（只有观众听见）——嘴不动，旁人不能"听见"；
- **叙述旁白**（非叙事世界的声音）——画面里没有人因此开口。

旧实现把这三件事混成一件：`narration_segment` 里出现"心声/不对口型"字样就当作口型豁免
（`shared/execution_semantics._lipsync_disabled`），于是**文本措辞**能覆盖**结构冲突**；
反过来，旧稿里没有任何字段能表达"谁在第几秒开口、嘴可不可见"，Step02b 的请求只能靠
`narration_segment` 猜说话人，Step03/04 也只能按整段估时排时间——**丢失的信息不会因为
下游检查通过而回来**。

本模块把三者拆成独立字段：

| 字段 | 位置 | 语义 |
|---|---|---|
| `voice_delivery` | 计划声音实体（`plan["speech"]["voices"]["D1"]`）；编辑视图的 `dialogue_units[]` / `narration_units[]` | `spoken` / `inner_monologue` / `narration` |
| `voice_role` | 现有记录（`narration_lines[].voice_role`） | 谁在发声（`narrator` 或角色名），**不从音色或画面主体反推** |
| `speech_windows` | 脚本镜头 `shots[i].speech.windows[]` | 本镜的局部时间窗 `[start_sec, end_sec)`、引用的声音实体、声音文本内的 code point 范围、可见性与同步要求 |
| `mouth_blocks` | 脚本镜头 `shots[i].speech.mouth_blocks[]` | 特定角色**不能实际说话**的区间及动作依据（饮水/进食/吹奏…） |

**位置口径**：`voice_delivery` 是声音**实体**的属性（一条台词不会因为它跨了两镜就变成
心声），所以它跟着计划里的 D/N 引用走；`speech_windows` / `mouth_blocks` 是**镜头局部**
事实（同一句台词在 6 秒镜头的第 3–6 秒播出），所以它跟着脚本镜头走。二者由
`resolve_speech_execution()` 合并成下游唯一消费形态——Step02a/02b 的请求、Step03 的
`SpeechUnit`、Step04 的时间线都只读这一份结果。

**版本与兼容**：没有本契约的计划/脚本按 `legacy_unclassified` 处理——**保持旧消费行为**，
不推断为心声、不宣称同步通过、不因"没报错"就算通过。新生成或显式迁移的计划必须带
`plan["speech"]["schema"/"version"]` 与逐声音的 `voice_delivery`；脚本声明契约后，出声镜头
必须带 `speech.windows`。缺字段、`null`、空白、未知枚举**分别报错并给字段路径**，
不允许静默降级。

## 时间与范围

- 所有时间是**镜头局部秒数**，半开区间 `[start_sec, end_sec)`；
- 拒绝负值、非有限值（NaN/Inf）、反向区间、超出镜头声明时长；
- `text_span` 是**声音文本内的 code point 半开区间** `[start, end)`（`"桥已修好"` 的整句是
  `[0, 4]`），不是 `narration_segment` 里的位置——`narration_segment` 带「说话人道：」前缀，
  按它切会随排版漂移。

## 检查分层（`check_speech_execution`）

- **结构确定的问题**（reject）：字段/枚举/引用/区间/文本覆盖、同一镜两条声音时间窗重叠、
  `spoken` 的说话人占嘴区间与实际开口区间重叠（**与是否出镜无关**，反打不能豁免）；
- **估时与语义风险**（advisory）：镜长装不下估时、可见说话人把同步要求标成 `none`、
  实测身份未核验——分别报告，不冒充真实音频结论；
- **实测**（reject）：只有**身份核验通过**的实测时长才能判超窗；未核验的实测值只报
  `speech_measure_unverified`，既不判通过也不当真实结论。

本模块**不**判断"这条声音该不该存在"（那是计划的内容取舍），也**不**改写任何文本。
"""
from __future__ import annotations

import math

SCHEMA = "speech_execution.v1"
CONTRACT_VERSION = 1

DELIVERY_SPOKEN = "spoken"
DELIVERY_INNER = "inner_monologue"
DELIVERY_NARRATION = "narration"
DELIVERIES = (DELIVERY_SPOKEN, DELIVERY_INNER, DELIVERY_NARRATION)

SPEAKER_ON_SCREEN = "on_screen"
SPEAKER_OFF_SCREEN = "off_screen"
SPEAKER_UNKNOWN = "unknown"
SPEAKER_VISIBILITIES = (SPEAKER_ON_SCREEN, SPEAKER_OFF_SCREEN, SPEAKER_UNKNOWN)

MOUTH_VISIBLE = "visible"
MOUTH_OBSCURED = "obscured"
MOUTH_OUT_OF_FRAME = "out_of_frame"
MOUTH_UNKNOWN = "unknown"
MOUTH_VISIBILITIES = (MOUTH_VISIBLE, MOUTH_OBSCURED, MOUTH_OUT_OF_FRAME, MOUTH_UNKNOWN)

SYNC_NONE = "none"
SYNC_PERFORMANCE = "performance"
SYNC_PRECISE = "precise"
SYNC_REQUIREMENTS = (SYNC_NONE, SYNC_PERFORMANCE, SYNC_PRECISE)

STATUS_RESOLVED = "resolved"
STATUS_LEGACY = "legacy_unclassified"
STATUS_INVALID = "invalid"
STATUS_MISSING = "missing"
STATUSES = (STATUS_RESOLVED, STATUS_LEGACY, STATUS_INVALID, STATUS_MISSING)

SEVERITY_REJECT = "reject"
SEVERITY_ADVISORY = "advisory"

#: 每个码的**默认**严重度。`reject` = 阻断提交/生成；`advisory` = 报告，不阻断。
SEVERITY = {
    "speech_contract_missing": SEVERITY_ADVISORY,
    "speech_contract_version_invalid": SEVERITY_REJECT,
    "speech_contract_shape_invalid": SEVERITY_REJECT,
    "speech_delivery_missing": SEVERITY_REJECT,
    "speech_delivery_invalid": SEVERITY_REJECT,
    "speech_voice_unknown": SEVERITY_REJECT,
    "speech_voice_duplicate": SEVERITY_REJECT,
    "speech_speaker_missing": SEVERITY_REJECT,
    "speech_window_missing": SEVERITY_REJECT,
    "speech_window_invalid": SEVERITY_REJECT,
    "speech_window_text_span_invalid": SEVERITY_REJECT,
    "speech_window_voice_not_declared": SEVERITY_REJECT,
    "speech_window_out_of_shot": SEVERITY_REJECT,
    "speech_window_overlap": SEVERITY_REJECT,
    "speech_mouth_block_invalid": SEVERITY_REJECT,
    "speech_mouth_conflict": SEVERITY_REJECT,
    "speech_text_coverage_gap": SEVERITY_REJECT,
    "speech_text_coverage_overlap": SEVERITY_REJECT,
    "speech_sync_requirement_invalid": SEVERITY_REJECT,
    "speech_sync_requirement_mismatch": SEVERITY_REJECT,
    "speech_sync_none_for_visible_speaker": SEVERITY_ADVISORY,
    "speech_duration_missing": SEVERITY_ADVISORY,
    "speech_window_overflow_planned": SEVERITY_ADVISORY,
    "speech_audio_overflow": SEVERITY_REJECT,
    "speech_measure_unverified": SEVERITY_REJECT,
}

#: 可由提示文本推翻的旧豁免词——新契约下**不再**作为口型放行依据。
LEGACY_LIPSYNC_CUES = ("心声", "内心独白", "不对口型", "无需口型", "口型分离", "OS", "画外音")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value):
    """有限实数或 `None`（`bool` 不是数字，`NaN`/`Inf` 一律当非法）."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _rec(code, path, reason, *, severity=None, **fields) -> dict:
    out = {"code": code, "path": path, "reason": reason,
           "severity": severity or SEVERITY.get(code, SEVERITY_REJECT),
           "family": "speech_execution"}
    out.update(fields)
    return out


def rejects(problems) -> list:
    return [p for p in (problems or []) if p.get("severity") == SEVERITY_REJECT]


class SpeechExecutionBlocked(RuntimeError):
    """发声执行契约的拒收信号（带结构化问题，调用方不得吞掉后继续）.

    `problems` 是 `check_speech_execution` / `resolve_speech_execution` 的原始记录，
    含字段路径、镜头、声音引用、重叠区间；上层可以原样写诊断，**不要**从文案里再猜。
    """

    def __init__(self, problems, where: str = ""):
        self.problems = list(problems or [])
        self.where = str(where or "")
        self.codes = codes_of(self.problems)
        super().__init__("%s发声执行契约未通过：%s" % (
            ("%s " % self.where) if self.where else "",
            "、".join(self.codes) or "（无记录）"))


def codes_of(problems) -> list:
    return sorted({str(p.get("code")) for p in (problems or []) if p.get("code")})


def voice_refs_for(kind: str, count: int) -> list:
    tag = "D" if str(kind) == "dialogue" else "N"
    return ["%s%d" % (tag, i) for i in range(1, int(count) + 1)]


# ---------------------------------------------------------------------------
# 计划侧：声音实体的 voice_delivery
# ---------------------------------------------------------------------------
#: 计划里的契约块名。放在计划根，随计划 revision 一起持久化。
PLAN_KEY = "speech"


def plan_block(plan) -> dict:
    """取计划里的契约块（不是对象时返回 `{}`，由 `plan_delivery_problems` 报错）."""
    if not isinstance(plan, dict):
        return {}
    block = plan.get(PLAN_KEY)
    return block if isinstance(block, dict) else {}


def plan_declares_contract(plan) -> bool:
    block = plan_block(plan)
    return bool(block) and "schema" in block


def _plan_block_version_problems(block) -> list:
    out: list = []
    if not block:
        return out
    schema = block.get("schema")
    if schema != SCHEMA:
        out.append(_rec("speech_contract_version_invalid",
                        "%s.schema" % PLAN_KEY,
                        "计划声音契约 schema 必须是 %r（现在是 %r）" % (SCHEMA, schema)))
    version = block.get("version")
    if version != CONTRACT_VERSION:
        out.append(_rec("speech_contract_version_invalid",
                        "%s.version" % PLAN_KEY,
                        "计划声音契约 version 必须是 %d（现在是 %r）"
                        % (CONTRACT_VERSION, version)))
    if not isinstance(block.get("voices"), dict):
        out.append(_rec("speech_contract_shape_invalid", "%s.voices" % PLAN_KEY,
                        "计划声音契约缺少 voices 对象"))
    return out


def plan_deliveries(plan) -> tuple:
    """计划里逐声音的 `voice_delivery` → `({"D1": "spoken", …}, problems)`.

    没有契约块 ⇒ 返回 `({}, [])`（旧稿，状态为 `legacy_unclassified`，由调用方判断），
    不在这里报错：旧稿不是"非法稿"。声明了契约块但形状/枚举不对 ⇒ 逐条报错。
    """
    block = plan_block(plan)
    if not block:
        return {}, []
    problems = _plan_block_version_problems(block)
    voices = block.get("voices")
    out: dict = {}
    if not isinstance(voices, dict):
        return out, problems
    for ref, item in voices.items():
        path = "%s.voices[%s]" % (PLAN_KEY, ref)
        ref_s = _text(ref)
        if not (isinstance(ref, str) and ref_s == ref and ref):
            problems.append(_rec("speech_contract_shape_invalid", path,
                                 "声音引用必须是 D<n>/N<n> 字符串（现在是 %r）" % (ref,)))
            continue
        if not isinstance(item, dict):
            problems.append(_rec("speech_contract_shape_invalid", path,
                                 "声音条目必须是对象（现在是 %s）" % type(item).__name__))
            continue
        if "voice_delivery" not in item:
            problems.append(_rec("speech_delivery_missing", path + ".voice_delivery",
                                 "声音实体 %s 缺少 voice_delivery" % ref))
            continue
        value = item.get("voice_delivery")
        if not isinstance(value, str) or not value.strip():
            problems.append(_rec("speech_delivery_invalid", path + ".voice_delivery",
                                 "voice_delivery 必须是非空字符串（现在是 %r）" % (value,)))
            continue
        if value != value.strip():
            problems.append(_rec("speech_delivery_invalid", path + ".voice_delivery",
                                 "voice_delivery 不能带首尾空白（现在是 %r）" % (value,)))
            continue
        if value not in DELIVERIES:
            problems.append(_rec("speech_delivery_invalid", path + ".voice_delivery",
                                 "未知发声语义 %r，合法值：%s"
                                 % (value, "/".join(DELIVERIES))))
            continue
        out[ref] = value
    return out, problems


def write_plan_deliveries(plan: dict, deliveries: dict, *, unit_uids=None) -> dict:
    """把逐声音语义写回计划（**原地**，返回同一对象）.

    `deliveries` 为空 ⇒ 删除契约块（旧稿往返不凭空产生新字段）。
    `unit_uids` = `{voice_ref: unit_uid}`，有则一并写入，供计划级身份回读。
    """
    if not isinstance(plan, dict):
        raise TypeError("plan must be a dict")
    if not deliveries:
        plan.pop(PLAN_KEY, None)
        return plan
    voices: dict = {}
    for ref in sorted(deliveries, key=lambda r: (r[:1], int(r[1:]) if r[1:].isdigit() else 0)):
        item = {"voice_delivery": deliveries[ref]}
        uid = (unit_uids or {}).get(ref)
        if uid:
            item["unit_uid"] = uid
        voices[ref] = item
    plan[PLAN_KEY] = {"schema": SCHEMA, "version": CONTRACT_VERSION, "voices": voices}
    return plan


def remap_plan_deliveries(plan: dict, mapping: dict) -> dict:
    """声音重新编号后重映射契约块；`mapping` = `{"D1": "D2", "D3": ""}`（空 = 撤下）.

    编号变化由**投影统一重建**：调用方给出「旧引用 → 新引用」的确定性映射，
    本函数只做搬运，**不按文本相似度**猜对应关系。旧计划没有契约块时保持无契约。
    """
    if not isinstance(plan, dict):
        return plan
    block = plan_block(plan)
    if not block or not isinstance(block.get("voices"), dict):
        return plan
    if not isinstance(mapping, dict) or not mapping:
        return plan
    voices = {}
    for ref, item in block["voices"].items():
        new = mapping.get(ref)
        if new is None:          # 没有说明的声音保持原引用（未参与本次变换）
            voices[ref] = item
            continue
        if not new:
            continue             # 撤下
        voices[new] = item
    plan[PLAN_KEY] = dict(block, voices=voices)
    return plan


# ---------------------------------------------------------------------------
# 编辑视图侧：声音实体携带 voice_delivery
# ---------------------------------------------------------------------------
def view_deliveries(view) -> tuple:
    """可编辑视图里逐声音单元的语义 → `({"d01": "spoken", …}, problems)`.

    键是**单元 uid**（不是 D/N 序号）：视图里编号由投影重建，uid 才是身份。
    没有 `voice_delivery` 的单元不出现在结果里（旧视图，保持旧行为）。
    """
    out: dict = {}
    problems: list = []
    if not isinstance(view, dict):
        return out, problems
    for coll in ("dialogue_units", "narration_units"):
        units = view.get(coll)
        if units is None:
            continue
        if not isinstance(units, list):
            problems.append(_rec("speech_contract_shape_invalid", coll,
                                 "%s 必须是数组（现在是 %s）" % (coll, type(units).__name__)))
            continue
        for i, unit in enumerate(units):
            if not isinstance(unit, dict):
                continue
            uid = _text(unit.get("uid"))
            path = "%s[%d].voice_delivery" % (coll, i)
            if "voice_delivery" not in unit:
                continue
            value = unit.get("voice_delivery")
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                problems.append(_rec("speech_delivery_invalid", path,
                                     "voice_delivery 必须是非空、无首尾空白的字符串"
                                     "（现在是 %r）" % (value,)))
                continue
            if value not in DELIVERIES:
                problems.append(_rec("speech_delivery_invalid", path,
                                     "未知发声语义 %r，合法值：%s"
                                     % (value, "/".join(DELIVERIES))))
                continue
            out[uid] = value
    return out, problems


def view_voice_order(view, deliveries: dict) -> dict:
    """视图 uid 语义 → D/N 引用语义（按视图当前顺序重建编号）."""
    out: dict = {}
    if not isinstance(view, dict) or not deliveries:
        return out
    for coll, tag in (("dialogue_units", "D"), ("narration_units", "N")):
        for i, unit in enumerate(view.get(coll) or [], 1):
            if not isinstance(unit, dict):
                continue
            uid = _text(unit.get("uid"))
            if uid in deliveries:
                out["%s%d" % (tag, i)] = deliveries[uid]
    return out


def apply_view_deliveries(view: dict, deliveries: dict) -> dict:
    """按视图当前顺序把 D/N 语义写回单元（**原地**）；只写合法值，不猜不补."""
    if not isinstance(view, dict) or not deliveries:
        return view
    for coll, tag in (("dialogue_units", "D"), ("narration_units", "N")):
        for i, unit in enumerate(view.get(coll) or [], 1):
            if not isinstance(unit, dict):
                continue
            ref = "%s%d" % (tag, i)
            if ref in deliveries:
                unit["voice_delivery"] = deliveries[ref]
            else:
                unit.pop("voice_delivery", None)
    return view


# ---------------------------------------------------------------------------
# 解析：计划语义 + 脚本窗口 → 下游唯一消费形态
# ---------------------------------------------------------------------------
def _plan_voices(plan) -> list:
    """计划里的声音实体（对白 + 旁白），**复用现有唯一入口**，不另造一套读数."""
    if not isinstance(plan, dict):
        return []
    from step01_script_gen.plan_feasibility import plan_voice_entries
    try:
        return plan_voice_entries(plan) or []
    except Exception:                     # noqa: BLE001 —— 读取失败由调用方按缺失处理
        return []


def _voice_speaker(entry: dict, plan) -> str:
    """声音的**发声角色**：对白取计划声明的 speaker，旁白取 voice_role（缺省=叙述者）."""
    if str(entry.get("kind")) == "dialogue":
        speaker = str(entry.get("speaker") or "")
        if speaker:
            return speaker
        # Historical plans may lack UID linkage. Never guess an identity from
        # text shared by multiple speakers.
        text = str(entry.get("text") or "")
        matches = {str(unit.get("speaker") or "").strip() for unit in (plan.get("voice_units") or [])
                   if isinstance(unit, dict) and unit.get("source_kind") == "novel_speech"
                   and str(unit.get("echo_text") or "") == text}
        return next(iter(matches)) if len(matches) == 1 else ""
    from shared.dialogue import is_narrator_identity
    role = entry.get("voice_role")
    if isinstance(role, str) and role.strip():
        return "" if is_narrator_identity(role) else role.strip()
    return ""


def _shot_duration(shot: dict):
    for key in ("duration_sec", "duration"):
        value = _number((shot or {}).get(key))
        if value is not None:
            return value
    return None


def _shot_map(script) -> dict:
    out = {}
    for shot in (script or {}).get("shots") or []:
        if isinstance(shot, dict) and shot.get("index") is not None:
            out[shot.get("index")] = shot
    return out


def _carried_refs(shot: dict, plan) -> list:
    """该镜**声明承载**的声音引用（复用 `shot_voice_entries`，不重算承载关系）."""
    if not isinstance(shot, dict) or not isinstance(plan, dict):
        return []
    from step01_script_gen.plan_feasibility import shot_voice_entries
    try:
        entries = shot_voice_entries(shot, plan) or []
    except Exception:                      # noqa: BLE001
        return []
    return [str(e.get("id")) for e in entries if e.get("id")]


def _window_problems(raw, shot_index, path) -> tuple:
    """单个发声窗口的字段校验 → `(normalized_or_None, problems)`."""
    problems: list = []
    if not isinstance(raw, dict):
        return None, [_rec("speech_window_invalid", path,
                           "发声窗口必须是对象（现在是 %s）" % type(raw).__name__,
                           shot_index=shot_index)]
    ref = raw.get("voice_ref")
    if not isinstance(ref, str) or not ref.strip() or ref != ref.strip():
        problems.append(_rec("speech_window_invalid", path + ".voice_ref",
                             "voice_ref 必须是非空、无首尾空白的字符串（现在是 %r）"
                             % (ref,), shot_index=shot_index))
    span = raw.get("text_span")
    span_out = None
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        problems.append(_rec("speech_window_text_span_invalid", path + ".text_span",
                             "text_span 必须是 [start, end) 两个整数（现在是 %r）" % (span,),
                             shot_index=shot_index, voice_ref=ref))
    else:
        a, b = span[0], span[1]
        if (isinstance(a, bool) or isinstance(b, bool)
                or not isinstance(a, int) or not isinstance(b, int)):
            problems.append(_rec("speech_window_text_span_invalid", path + ".text_span",
                                 "text_span 两端必须是整数（现在是 %r）" % (span,),
                                 shot_index=shot_index, voice_ref=ref))
        elif a < 0 or b <= a:
            problems.append(_rec("speech_window_text_span_invalid", path + ".text_span",
                                 "text_span 必须是 [start, end) 且 start>=0、end>start"
                                 "（现在是 %r）" % (span,),
                                 shot_index=shot_index, voice_ref=ref))
        else:
            span_out = [a, b]
    start = _number(raw.get("start_sec"))
    end = _number(raw.get("end_sec"))
    for key, value in (("start_sec", start), ("end_sec", end)):
        if value is None:
            problems.append(_rec("speech_window_invalid", "%s.%s" % (path, key),
                                 "%s 必须是有限秒数（现在是 %r）" % (key, raw.get(key)),
                                 shot_index=shot_index, voice_ref=ref))
    if start is not None and end is not None:
        if start < 0:
            problems.append(_rec("speech_window_invalid", path + ".start_sec",
                                 "发声窗口不能从负值开始（%.3f）" % start,
                                 shot_index=shot_index, voice_ref=ref))
        if end <= start:
            problems.append(_rec("speech_window_invalid", path,
                                 "发声窗口必须是正向半开区间 [%.3f, %.3f)" % (start, end),
                                 shot_index=shot_index, voice_ref=ref,
                                 start_sec=start, end_sec=end))
    visibility = raw.get("speaker_visibility")
    if visibility not in SPEAKER_VISIBILITIES:
        problems.append(_rec("speech_window_invalid", path + ".speaker_visibility",
                             "speaker_visibility 必须是 %s 之一（现在是 %r）"
                             % ("/".join(SPEAKER_VISIBILITIES), visibility),
                             shot_index=shot_index, voice_ref=ref))
    mouth = raw.get("mouth_visibility")
    if mouth not in MOUTH_VISIBILITIES:
        problems.append(_rec("speech_window_invalid", path + ".mouth_visibility",
                             "mouth_visibility 必须是 %s 之一（现在是 %r）"
                             % ("/".join(MOUTH_VISIBILITIES), mouth),
                             shot_index=shot_index, voice_ref=ref))
    sync = raw.get("sync_requirement")
    if sync not in SYNC_REQUIREMENTS:
        problems.append(_rec("speech_sync_requirement_invalid", path + ".sync_requirement",
                             "sync_requirement 必须是 %s 之一（现在是 %r）"
                             % ("/".join(SYNC_REQUIREMENTS), sync),
                             shot_index=shot_index, voice_ref=ref))
    if problems:
        return None, problems
    return {
        "shot_index": shot_index, "voice_ref": ref, "text_span": span_out,
        "start_sec": start, "end_sec": end,
        "speaker_visibility": visibility, "mouth_visibility": mouth,
        "sync_requirement": sync,
    }, []


def _mouth_block_problems(raw, shot_index, path) -> tuple:
    problems: list = []
    if not isinstance(raw, dict):
        return None, [_rec("speech_mouth_block_invalid", path,
                           "占嘴区间必须是对象（现在是 %s）" % type(raw).__name__,
                           shot_index=shot_index)]
    actor = raw.get("actor")
    if not isinstance(actor, str) or not actor.strip() or actor != actor.strip():
        problems.append(_rec("speech_mouth_block_invalid", path + ".actor",
                             "actor 必须是非空、无首尾空白的角色名（现在是 %r）" % (actor,),
                             shot_index=shot_index))
    start = _number(raw.get("start_sec"))
    end = _number(raw.get("end_sec"))
    for key, value in (("start_sec", start), ("end_sec", end)):
        if value is None:
            problems.append(_rec("speech_mouth_block_invalid", "%s.%s" % (path, key),
                                 "%s 必须是有限秒数（现在是 %r）" % (key, raw.get(key)),
                                 shot_index=shot_index))
    if start is not None and end is not None:
        if start < 0:
            problems.append(_rec("speech_mouth_block_invalid", path + ".start_sec",
                                 "占嘴区间不能从负值开始（%.3f）" % start,
                                 shot_index=shot_index))
        if end <= start:
            problems.append(_rec("speech_mouth_block_invalid", path,
                                 "占嘴区间必须是正向半开区间 [%.3f, %.3f)" % (start, end),
                                 shot_index=shot_index))
    reason = raw.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        problems.append(_rec("speech_mouth_block_invalid", path + ".reason",
                             "占嘴区间必须有动作依据 reason（现在是 %r）" % (reason,),
                             shot_index=shot_index))
    if problems:
        return None, problems
    return {"shot_index": shot_index, "actor": actor, "start_sec": start,
            "end_sec": end, "reason": reason.strip()}, []


def _shot_speech_block(script, plan) -> list:
    """收集脚本里逐镜的 `speech` 块 → `({shot_index: {...}}, problems)`."""
    shots = _shot_map(script)
    out: dict = {}
    problems: list = []
    declared_any = False
    for index, shot in shots.items():
        raw = shot.get("speech")
        if raw is None:
            continue
        declared_any = True
        path = "shots[%s].speech" % (index,)
        if not isinstance(raw, dict):
            problems.append(_rec("speech_contract_shape_invalid", path,
                                 "镜头发声块必须是对象（现在是 %s）" % type(raw).__name__,
                                 shot_index=index))
            continue
        windows_raw = raw.get("windows")
        blocks_raw = raw.get("mouth_blocks", [])
        windows: list = []
        mouth: list = []
        # Some JSON-object producers emit speech={} for a visual-only shot.
        # Treat it as empty windows only when neither the shot nor its plan
        # carries speech; malformed/nonempty blocks still get the usual check.
        refs = shot.get("plan_refs")
        if (raw == {} and isinstance(refs, dict)
                and not (refs.get("lines") or refs.get("voices"))
                and not str(shot.get("narration_segment") or "").strip()
                and not _carried_refs(shot, plan)):
            windows_raw = []
        if windows_raw is None:
            problems.append(_rec("speech_window_missing", path + ".windows",
                                 "镜头发声块缺少 windows（出声镜头必须声明开口区间）",
                                 shot_index=index))
            windows_raw = []
        if not isinstance(windows_raw, list):
            problems.append(_rec("speech_contract_shape_invalid", path + ".windows",
                                 "windows 必须是数组（现在是 %s）"
                                 % type(windows_raw).__name__, shot_index=index))
            windows_raw = []
        if not isinstance(blocks_raw, list):
            problems.append(_rec("speech_contract_shape_invalid", path + ".mouth_blocks",
                                 "mouth_blocks 必须是数组（现在是 %s）"
                                 % type(blocks_raw).__name__, shot_index=index))
            blocks_raw = []
        for i, one in enumerate(windows_raw):
            norm, probs = _window_problems(one, index, "%s.windows[%d]" % (path, i))
            problems.extend(probs)
            if norm is not None:
                windows.append(norm)
        for i, one in enumerate(blocks_raw):
            norm, probs = _mouth_block_problems(one, index, "%s.mouth_blocks[%d]" % (path, i))
            problems.extend(probs)
            if norm is not None:
                mouth.append(norm)
        out[index] = {"windows": windows, "mouth_blocks": mouth}
    return out, problems, declared_any


def _coverage_problems(voice, windows) -> list:
    """一个声音的**文本覆盖**：窗口的 text_span 必须不重不漏地覆盖整条文本."""
    problems: list = []
    text = str(voice.get("text") or "")
    ref = voice.get("voice_ref")
    spans = sorted((w["text_span"] for w in windows), key=lambda s: (s[0], s[1]))
    if not text:
        return problems
    cursor = 0
    for a, b in spans:
        if a > cursor:
            problems.append(_rec(
                "speech_text_coverage_gap", "plan.%s.speech_windows.text_span" % ref,
                "声音 %s 的播出文本第 %d–%d 字没有发声窗口（缺口 %r）"
                % (ref, cursor, a, text[cursor:a]), voice_ref=ref))
        elif a < cursor:
            problems.append(_rec(
                "speech_text_coverage_overlap", "plan.%s.speech_windows.text_span" % ref,
                "声音 %s 的播出文本第 %d–%d 字被多个窗口重复覆盖（重复 %r）"
                % (ref, a, min(b, cursor), text[a:min(b, cursor)]), voice_ref=ref))
        cursor = max(cursor, b)
    if cursor < len(text):
        problems.append(_rec(
            "speech_text_coverage_gap", "plan.%s.speech_windows.text_span" % ref,
            "声音 %s 的播出文本第 %d–%d 字没有发声窗口（缺口 %r）"
            % (ref, cursor, len(text), text[cursor:]), voice_ref=ref))
    return problems


# ---------------------------------------------------------------------------
# 确定性规范化：单窗声音的 `text_span` 由代码派生
# ---------------------------------------------------------------------------
def normalize_single_window_text_spans(script, *, plan=None) -> list:
    """把**单窗声音**的 `text_span` 校准为由代码派生的 `[0, len(voice_text)]`.

    **为什么由代码派生**：`text_span` 是这条声音文本内的 code point 半开区间，只在
    「一条声音被拆到多个窗口」时才有内容取舍——拆几个窗口、各覆盖哪一段是内容决定；
    **只有一个窗口时它恒等于整条播出文本**。让模型人肉数汉字长度既没有内容自由度，
    又必然出 off-by-one（实测：同一章 8 条台词齐刷刷写成 `[0, len+1]`，另 1 条漏掉
    末尾标点），把合格稿件拦在终稿发声门 `_speech_gate` 上。

    本函数只修**派生字段**：`start_sec` / `end_sec` / `speaker_visibility` /
    `mouth_visibility` / `sync_requirement` 与 `mouth_blocks` 一律不动——时间窗、
    可见性与占嘴约束仍然是内容决定；覆盖/重叠/拆分口径也**不放宽**（见下）。

    **适用前提**（缺一不改，门禁保持原严格口径）：

    - 计划**声明了** `speech_execution.v1` 契约（旧稿按 `legacy_unclassified` 消费，
      不凭空改写其窗口）；
    - 该 `voice_ref` 在本稿**全部** `shots[].speech.windows` 里**恰好出现 1 次**——
      多窗拆分（含同一声音跨两镜）的每一段仍要自己写对，由 `_coverage_problems` 严判；
    - 计划里该声音**恰好一条**且播出文本非空（重复/未知引用不改，留给门禁报错）。

    **幂等**：第二次调用不再产生变更。

    Returns:
        `[{"shot_index", "voice_ref", "before", "after", "chars"}]`——只含实际改动的
        窗口，供调用方写运行日志（本函数不打印、不落盘）。
    """
    if not isinstance(script, dict):
        return []
    if plan is None:
        plan = script.get("chapter_outline")
    if not plan_declares_contract(plan):
        return []
    try:
        entries = _plan_voices(plan)
    except Exception:                     # noqa: BLE001 —— 读不出声音实体就不改，门禁照常判
        return []
    # 声音实体 → 播出文本；重复引用记 `ambiguous`（身份不唯一 ⇒ 不猜）
    texts: dict = {}
    ambiguous: set = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        ref = str(entry.get("id") or "")
        if not ref:
            continue
        if ref in texts or ref in ambiguous:
            ambiguous.add(ref)
            texts.pop(ref, None)
            continue
        text = entry.get("text")
        if isinstance(text, str) and text:
            texts[ref] = text
    if not texts:
        return []
    windows: list = []
    counts: dict = {}
    for index, shot in _shot_map(script).items():
        block = shot.get("speech")
        if not isinstance(block, dict):
            continue
        raw = block.get("windows")
        if not isinstance(raw, list):
            continue
        for window in raw:
            if not isinstance(window, dict):
                continue
            ref = window.get("voice_ref")
            if not isinstance(ref, str) or ref not in texts:
                continue
            windows.append((index, window))
            counts[ref] = counts.get(ref, 0) + 1
    changes: list = []
    for index, window in windows:
        ref = window["voice_ref"]
        if counts.get(ref) != 1:
            continue
        want = [0, len(texts[ref])]
        before = window.get("text_span")
        if isinstance(before, list) and before == want:
            continue
        window["text_span"] = want
        changes.append({"shot_index": index, "voice_ref": ref,
                        "before": before, "after": list(want),
                        "chars": len(texts[ref])})
    return changes


def _free_window_span(windows, duration, *, avoid=()):
    """镜内**未被已有窗口占用**的区间（取最宽的一段）；没有可信区间返回 `None`.

    已有窗口畸形/时间非法时返回 `None`：本函数只补缺失的窗口，不替畸形窗口
    做修复，也不在无法证明不重叠时硬塞一条新窗口。

    `avoid`：额外**必须避开**的区间（如说话人在本镜的占嘴时段）。补一条压在占嘴
    区间上的对白窗口会立刻触发 `speech_mouth_conflict`（reject）——把「补窗口」变成
    「造新阻塞」，所以这些区间与已有窗口同等对待；数值不合法的 `avoid` 条目直接
    忽略（它是补窗的附加约束，不是被校验的契约字段）。
    """
    _duration = _number(duration)
    if _duration is None or _duration <= 0:
        return None
    spans: list = []
    for window in windows or []:
        if not isinstance(window, dict):
            return None
        start = _number(window.get("start_sec"))
        end = _number(window.get("end_sec"))
        if start is None or end is None or end <= start:
            return None
        start = max(0.0, start)
        end = min(_duration, end)
        if end > start:
            spans.append((start, end))
    for raw_start, raw_end in avoid or ():
        start = _number(raw_start)
        end = _number(raw_end)
        if start is None or end is None or end <= start:
            continue
        start = max(0.0, start)
        end = min(_duration, end)
        if end > start:
            spans.append((start, end))
    spans.sort()
    best = None
    cursor = 0.0
    for start, end in spans:
        if start > cursor + 1e-9:
            gap = (cursor, min(start, _duration))
            if gap[1] > gap[0] and (
                    best is None or (gap[1] - gap[0]) > (best[1] - best[0])):
                best = gap
        cursor = max(cursor, end)
    if cursor < _duration - 1e-9:
        gap = (cursor, _duration)
        if best is None or (gap[1] - gap[0]) > (best[1] - best[0]):
            best = gap
    if best is None:
        return None
    start, end = round(best[0], 3), round(best[1], 3)
    if end > _duration:
        end = round(_duration, 3)
    if end <= start:
        return None
    return start, end


def _speaker_on_screen(shot, speaker) -> bool:
    """说话人在本镜**任一帧**布局里是否有「在场」条目（`on_screen != false`）.

    只看事实：`frame_layouts.ff` / `.lf` / 各 `kfs[i]` 里名字等于说话人、且
    `is_on_screen` 为真的条目。没有条目（含整镜没有 `frame_layouts`）⇒ 不在场：
    「画外音」是保守解读——它不宣称口型，不会与画面自相矛盾。
    """
    from shared.frame_spec import is_on_screen

    layout = (shot or {}).get("frame_layouts") if isinstance(shot, dict) else None
    if not isinstance(layout, dict):
        return False
    rows: list = []
    for key in ("ff", "lf"):
        value = layout.get(key)
        if isinstance(value, list):
            rows.append(value)
    kfs = layout.get("kfs")
    if isinstance(kfs, list):
        rows.extend(row for row in kfs if isinstance(row, list))
    for row in rows:
        for entry in row:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("name") or "").strip() != speaker:
                continue
            if is_on_screen(entry):
                return True
    return False


def _speaker_mouth_blocks(shot, speaker) -> tuple:
    """说话人在本镜的**占嘴时段** → `((start_sec, end_sec), …)`（供补窗避让）."""
    block = (shot or {}).get("speech") if isinstance(shot, dict) else None
    raw = block.get("mouth_blocks") if isinstance(block, dict) else None
    out: list = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("actor") or "") != speaker:
            continue
        out.append((item.get("start_sec"), item.get("end_sec")))
    return tuple(out)


def _prefix_covered_end(ref, voice, raw_windows):
    """已有窗口是否恰好覆盖文本的**前缀**；是则返回覆盖终点，否则 None.

    只认严格前缀：跨度从 0 开始且首尾相接、没有空洞/重叠。任何畸形窗口、
    缺口不在前缀（多段散覆盖）⇒ 不猜，返回 None。
    """
    text = str((voice or {}).get("text") or "")
    if not text or not raw_windows:
        return None
    spans: list = []
    for index, raw in raw_windows:
        norm, _problems = _window_problems(raw, index,
                                           "shots[%s].speech.windows" % index)
        if norm is None:
            return None
        a, b = norm["text_span"]
        spans.append((a, b))
    spans.sort()
    cursor = 0
    for a, b in spans:
        if a != cursor or b <= a:
            return None
        cursor = b
    if 0 < cursor < len(text):
        return cursor
    return None


def _continuation_window_plans(ref, delivery, voice, speaker, carrier, raw_windows,
                               shots, covered_end):
    """已有窗口覆盖了文本前缀 ⇒ 在**缺窗口的承载镜**上按原文续段补窗口.

    切分点由该镜实际 `narration_segment` 里出现的续段文本决定（逐字匹配，不猜）：
    按镜号顺序，每镜吞掉「剩余文本」的最长可匹配前缀，直到剩余文本全部被覆盖；
    任一步匹配不上就整体放弃（返回空表），交门禁按原口径判。
    """
    text = str((voice or {}).get("text") or "")
    remaining = text[covered_end:]
    if not remaining:
        return []
    windowed = {index for index, _raw in (raw_windows or [])}
    missing = [i for i in sorted(set(carrier)) if i not in windowed]
    if not missing:
        return []
    plans: list = []
    pos = 0
    for index in missing:
        if pos >= len(remaining):
            break
        shot = shots.get(index)
        if not isinstance(shot, dict):
            return []
        duration = _shot_duration(shot)
        if duration is None or duration <= 0:
            return []
        seg = str(shot.get("narration_segment") or "")
        take = 0
        for size in range(len(remaining) - pos, 0, -1):
            if remaining[pos:pos + size] in seg:
                take = size
                break
        if take <= 0:
            return []
        block = shot.get("speech")
        windows = (block.get("windows") if isinstance(block, dict) else None) or []
        if not isinstance(windows, list):
            return []
        avoid = _speaker_mouth_blocks(shot, speaker) if (
            delivery == DELIVERY_SPOKEN and speaker) else ()
        span = _free_window_span(windows, duration, avoid=avoid)
        if span is None:
            return []
        start, end = span
        plans.append({
            "ref": ref, "index": index, "delivery": delivery,
            "text_span": [covered_end + pos, covered_end + pos + take],
            "start_sec": start, "end_sec": end,
            "speaker_visibility": SPEAKER_OFF_SCREEN,
            "mouth_visibility": MOUTH_OUT_OF_FRAME,
            "sync_requirement": SYNC_NONE,
            "avoid": avoid,
        })
        if delivery == DELIVERY_INNER:
            plans[-1].update({"speaker_visibility": SPEAKER_OFF_SCREEN,
                              "mouth_visibility": MOUTH_OUT_OF_FRAME,
                              "sync_requirement": SYNC_NONE})
        elif delivery == DELIVERY_SPOKEN and speaker and _speaker_on_screen(shot, speaker):
            plans[-1].update({"speaker_visibility": SPEAKER_ON_SCREEN,
                              "mouth_visibility": MOUTH_VISIBLE,
                              "sync_requirement": SYNC_PERFORMANCE})
        pos += take
    if pos != len(remaining):
        return []
    return plans



def _single_shot_window_plan(ref, delivery, voice, speaker, carrier, raw_windows, shots):
    """单镜零窗口的 **Dk / inner_monologue** 补窗计划；不确定一律返回 `None`.

    2026-12-06 实测（第 1 章 Step01）：模型整章 24 镜**一条 `speech` 都没写**
    （台词与字幕都写了），而旁白兜底按设计只补 `Nk` ⇒ 12 个对白镜全部
    `speech_window_missing` → `SpeechExecutionBlocked` 炸掉整章。单镜承载、零窗口、
    镜长有效时，缺口文本（整条）与时间位置（整镜）都是**唯一确定的**，可像旁白
    一样确定性补齐：

    - `inner_monologue`：不张口 ⇒ `off_screen` / `out_of_frame` / `none`；
    - `spoken`（Dk）：说话人在本镜 `frame_layouts` 里有在场条目 ⇒
      `on_screen` / `visible` / `performance`，否则 ⇒ `off_screen` /
      `out_of_frame` / `none`（画外音，不宣称口型）。在场时把该说话人的占嘴时段
      一并作为避让区间，避免补出一条压在「不能说话」区间上的窗口。

    **不猜**（返回 `None`，仍交 `gate_problems` 原严格口径）：已有任何窗口（缺口
    文本未知）、多镜拆分（切分点未知）、镜长缺失/非法、声音无文本。
    """
    if raw_windows:
        return None
    if len(carrier) != 1:
        return None
    index = carrier[0]
    shot = shots.get(index)
    if not isinstance(shot, dict):
        return None
    duration = _shot_duration(shot)
    if duration is None or duration <= 0:
        return None
    text = str((voice or {}).get("text") or "")
    if not text:
        return None
    plan: dict = {
        "ref": ref, "index": index, "delivery": delivery,
        "text_span": [0, len(text)], "prune_dependent": False,
        "speaker_visibility": SPEAKER_OFF_SCREEN,
        "mouth_visibility": MOUTH_OUT_OF_FRAME,
        "sync_requirement": SYNC_NONE,
        "avoid": (),
    }
    if delivery == DELIVERY_SPOKEN and speaker and _speaker_on_screen(shot, speaker):
        plan.update({
            "speaker_visibility": SPEAKER_ON_SCREEN,
            "mouth_visibility": MOUTH_VISIBLE,
            "sync_requirement": SYNC_PERFORMANCE,
            "avoid": _speaker_mouth_blocks(shot, speaker),
        })
    return plan


def fill_missing_narration_windows(script, *, plan=None) -> list:
    """漏写 `speech.windows` 的**确定性归一**（Step01 终稿门前）.

    2026-12-06 扩展：除画外旁白（`narration`）外，**单镜承载、零窗口、镜长有效**的
    对白（`Dk`）与 `inner_monologue` 也补——

    | 声音类型 | 补出的窗口 |
    | --- | --- |
    | `narration`（画外旁白） | `off_screen` / `out_of_frame` / `none` |
    | `inner_monologue`（心声） | `off_screen` / `out_of_frame` / `none` |
    | `dialogue`，说话人在本镜在场 | `on_screen` / `visible` / `performance` |
    | `dialogue`，说话人不在场 | `off_screen` / `out_of_frame` / `none` |

    `text_span` 一律 `[0, len(voice_text)]`，起止落在镜长内、不与同镜已有窗口重叠，
    并避开说话人的占嘴时段（否则补窗会造出 `speech_mouth_conflict`）。三类归一：

    1. **补窗口**：声音在本稿没有任何窗口，且承载它的镜头只有一个（或多个承载镜中
       只有一个的 `narration_segment` 含该旁白文本）时，在该镜补一条窗口。
    2. **去重复承载**（仅旁白）：声音已由某一镜完整覆盖，其余承载镜只是 `plan_refs`
       重复声明该旁白节拍、自身 `narration_segment` 不含该文本时，撤下这些镜头的
       对应旁白节拍声明。**不改任何文本**，被撤节拍必须仍由其他镜头承载；改完若
       `check_event_contract` 不再通过则整体回退。给重复承载镜再补一条 `[0, len]`
       会与既有窗口重叠、触发 `speech_text_coverage_overlap`，所以这类形态不能
       用补窗口解决。

    其它形态（已有部分窗口但未覆盖全、多镜各覆盖一段、多镜窗口、承载镜确实含
    该文本却漏窗口、时长缺失、计划未声明契约）一律**不猜**，交门禁按原
    严格口径判定。幂等：第二次调用返回空表。

    Returns:
        `[{"action": "fill_window", "shot_index", "voice_ref", "text_span",
           "start_sec", "end_sec", "chars", "delivery"}]` 或
        `[{"action": "prune_plan_ref", "shot_index", "voice_ref", "beats"}]`
        ——只含实际改动，供调用方写日志（本函数不打印、不落盘）。
    """
    if not isinstance(script, dict):
        return []
    if plan is None:
        plan = script.get("chapter_outline")
    # 2026-12-07（Phase 2 实跑收口）：计划**没有** speech 契约块、但脚本端已部分声明
    # `speech.windows` 时，终稿发声门仍按「已声明」严格判（声明是脚本给的），而旧实现
    # 在这里直接 return []，导致「模型只写了一部分镜头的 windows」必然 BLOCK。
    # 现在只要脚本任镜头有 speech 块就归一；声音目录回退到计划的逐条 voice entries，
    # 投递语义按声音种类取默认（对白=spoken、旁白=narration）。
    _script_declares = any(
        isinstance((shot or {}).get("speech"), dict)
        for shot in ((script.get("shots") or []) if isinstance(script, dict) else []))
    if not plan_declares_contract(plan) and not _script_declares:
        return []
    deliveries, _ = plan_deliveries(plan)
    entries: dict = {}
    for entry in _plan_voices(plan):
        if not isinstance(entry, dict):
            continue
        ref = str(entry.get("id") or "")
        if ref:
            entries[ref] = entry
    if not entries:
        # 计划无 speech 契约：用逐条声音目录兜底（编号/正文与计划验收同一来源）。
        try:
            from step01_script_gen.plan_feasibility import plan_voice_entries
            for _entry in plan_voice_entries(plan) or []:
                if not isinstance(_entry, dict):
                    continue
                _ref = str(_entry.get("id") or "")
                if _ref:
                    entries[_ref] = {"id": _ref,
                                     "kind": _entry.get("kind"),
                                     "text": _entry.get("text"),
                                     "source_kind": _entry.get("source_kind"),
                                     "speaker": _entry.get("speaker")}
        except Exception:                 # noqa: BLE001 —— 读不出目录就不猜
            return []
    if not entries:
        return []
    try:
        from step01_script_gen.plan_feasibility import (
            BeatRecord, VOICE_KIND_DIALOGUE, VOICE_KIND_NARRATION, coerce_ref_index,
            shot_voice_entries, voice_text_key)
    except Exception:                     # noqa: BLE001 —— 读不出承载关系就不猜
        return []
    shots = _shot_map(script)
    carried: dict = {}
    windows_by_ref: dict = {}
    for index, shot in shots.items():
        block = shot.get("speech")
        raw = block.get("windows") if isinstance(block, dict) else None
        if isinstance(raw, list):
            for window in raw:
                if not isinstance(window, dict):
                    continue
                ref = window.get("voice_ref")
                if isinstance(ref, str) and ref:
                    windows_by_ref.setdefault(ref, []).append((index, window))
        try:
            carried_entries = shot_voice_entries(shot, plan) or []
        except Exception:                 # noqa: BLE001 —— 该镜承载读不出就跳过
            continue
        for entry in carried_entries:
            # 承载关系本身不分声音类型；**补窗范围**由下面的 `voice_delivery`
            # 决定（旁白走原有归一，对白/心声只走「单镜零窗口」这一条确定性分支）。
            if str(entry.get("kind")) not in (VOICE_KIND_NARRATION,
                                             VOICE_KIND_DIALOGUE):
                continue
            ref = str(entry.get("id") or "")
            if ref:
                carried.setdefault(ref, []).append(index)

    beat_of_ref: dict = {}
    for beat_no, beat_text in enumerate((plan or {}).get("shot_beats") or [], 1):
        try:
            kind, k = BeatRecord.parse(str(beat_text)).carrier()
        except Exception:                 # noqa: BLE001 —— 注释性节拍不参与
            continue
        if kind == VOICE_KIND_NARRATION and k:
            beat_of_ref.setdefault("N%d" % int(k), []).append(beat_no)

    def _declared_beats(shot) -> set:
        refs = shot.get("plan_refs") if isinstance(shot, dict) else None
        if not isinstance(refs, dict):
            return set()
        out = set()
        for raw in refs.get("beats") or []:
            b = coerce_ref_index(raw, "B")
            if b:
                out.add(b)
        return out

    shot_beats = {index: _declared_beats(shot) for index, shot in shots.items()}
    window_plans: list = []
    prune_plans: list = []
    for ref in sorted(carried):
        carrier = sorted(set(carried[ref]))
        _delivery = deliveries.get(ref)
        if _delivery is None:
            # 无 speech 契约时的默认投递语义（与生成提示词默认口径一致）：对白=说出口，
            # 其余按旁白处理；inner_monologue 必须由契约显式声明，不在此猜。
            _kind = str((entries.get(ref) or {}).get("kind") or "")
            _delivery = DELIVERY_SPOKEN if _kind == VOICE_KIND_DIALOGUE else DELIVERY_NARRATION
        raw_windows = windows_by_ref.get(ref) or []
        if raw_windows:
            _covered_end = _prefix_covered_end(ref, entries.get(ref), raw_windows)
            if _covered_end is not None:
                _cont = _continuation_window_plans(
                    ref, _delivery, entries.get(ref),
                    _voice_speaker(entries.get(ref) or {}, plan),
                    carrier, raw_windows, shots, _covered_end)
                if _cont:
                    window_plans.extend(_cont)
                    continue
        if _delivery in (DELIVERY_SPOKEN, DELIVERY_INNER):
            _one = _single_shot_window_plan(
                ref, _delivery, entries.get(ref),
                _voice_speaker(entries.get(ref) or {}, plan),
                carrier, windows_by_ref.get(ref) or [], shots)
            if _one is not None:
                window_plans.append(_one)
            continue
        if _delivery != DELIVERY_NARRATION:
            continue
        voice = entries.get(ref)
        if voice is None:
            continue
        text = str(voice.get("text") or "")
        if not text:
            continue
        norm_windows: list = []
        malformed = False
        for index, raw in raw_windows:
            norm, _problems = _window_problems(
                raw, index, "shots[%s].speech.windows" % index)
            if norm is None:
                malformed = True
                break
            norm_windows.append(norm)
        if malformed:
            continue
        if raw_windows and _coverage_problems(voice, norm_windows):
            continue                     # 已有窗口未覆盖全：缺口对应文本未知，不猜
        windowed_shots = sorted({norm["shot_index"] for norm in norm_windows})
        text_key = voice_text_key(text)
        text_shots = [i for i in carrier if text_key and text_key in voice_text_key(
            str(shots[i].get("narration_segment") or ""))]
        if raw_windows:
            if len(windowed_shots) != 1 or windowed_shots[0] not in carrier:
                continue                 # 多镜窗口/窗口不在承载镜：拆分或错配，不猜
            owner = windowed_shots[0]
            needs_window = False
        elif len(carrier) == 1:
            owner = carrier[0]
            needs_window = True
        elif len(text_shots) == 1:
            owner = text_shots[0]
            needs_window = True
        else:
            continue
        others = [i for i in carrier if i != owner]
        if any(i in windowed_shots for i in others):
            continue
        if any(i in text_shots for i in others):
            continue                     # 另一承载镜确实有该旁白文本：歧义，不猜
        prune_items: list = []
        okay = True
        prune_set = set(others)
        for index in others:
            shot = shots[index]
            refs = shot.get("plan_refs")
            if not isinstance(refs, dict) or not isinstance(refs.get("beats"), list):
                okay = False
                break
            mine = [b for b in beat_of_ref.get(ref, [])
                    if b in shot_beats.get(index, set())]
            if not mine:
                okay = False
                break
            if any(not any(b in shot_beats.get(j, set())
                           for j in shot_beats if j not in prune_set)
                   for b in mine):
                okay = False
                break
            prune_items.append((shot, list(refs["beats"]), list(mine)))
        if not okay:
            continue
        if prune_items:
            prune_plans.append({"ref": ref, "items": prune_items})
        if needs_window:
            window_plans.append({"ref": ref, "index": owner,
                                 "prune_dependent": bool(prune_items)})

    # 应用 plan_refs 去重；契约若不再通过则整体回退（不留下半套声明改动）
    if prune_plans:
        for plan_item in prune_plans:
            for shot, _snapshot, beats in plan_item["items"]:
                refs = shot["plan_refs"]
                refs["beats"] = [b for b in refs["beats"]
                                 if coerce_ref_index(b, "B") not in set(beats)]
        keep = True
        try:
            from step01_script_gen.plan_feasibility import check_event_contract
            _ok, _viol, _declared = check_event_contract(
                script, plan, require_declaration=False)
            keep = (not _declared) or bool(_ok)
        except Exception:                 # noqa: BLE001 —— 无法证明就按失败处理
            keep = False
        if not keep:
            for plan_item in prune_plans:
                for shot, snapshot, _beats in plan_item["items"]:
                    shot["plan_refs"]["beats"] = snapshot
            prune_plans = []
            window_plans = [p for p in window_plans if not p.get("prune_dependent")]

    changes: list = []
    for plan_item in prune_plans:
        for shot, _snapshot, beats in plan_item["items"]:
            changes.append({"action": "prune_plan_ref",
                            "shot_index": shot.get("index"),
                            "voice_ref": plan_item["ref"],
                            "beats": list(beats)})
    for plan_item in window_plans:
        index = plan_item["index"]
        ref = plan_item["ref"]
        text = str((entries.get(ref) or {}).get("text") or "")
        shot = shots[index]
        block = shot.get("speech")
        if block is None:
            block = {}
            shot["speech"] = block
        elif not isinstance(block, dict):
            continue
        windows = block.get("windows")
        if windows is None:
            windows = []
            block["windows"] = windows
        elif not isinstance(windows, list):
            continue
        span = _free_window_span(windows, _shot_duration(shot),
                                 avoid=plan_item.get("avoid") or ())
        if span is None:
            continue
        start, end = span
        want_span = [int(x) for x in (plan_item.get("text_span") or [0, len(text)])]
        windows.append({
            "voice_ref": ref, "text_span": want_span,
            "start_sec": start, "end_sec": end,
            "speaker_visibility": plan_item.get("speaker_visibility",
                                                SPEAKER_OFF_SCREEN),
            "mouth_visibility": plan_item.get("mouth_visibility", MOUTH_OUT_OF_FRAME),
            "sync_requirement": plan_item.get("sync_requirement", SYNC_NONE),
        })
        changes.append({"action": "fill_window",
                        "shot_index": index, "voice_ref": ref,
                        "text_span": want_span,
                        "start_sec": start, "end_sec": end,
                        "chars": want_span[1] - want_span[0],
                        "delivery": plan_item.get("delivery", DELIVERY_NARRATION)})
    return changes


def _overlap(a0, a1, b0, b1):
    start = max(a0, b0)
    end = min(a1, b1)
    return (start, end) if end > start else None


def _structural_problems(shots_out, voice_records, problems) -> None:
    """**不需要时长**的结构冲突（判在解析层，任何消费者都绕不过去）."""
    for index, entry in shots_out.items():
        windows = list(entry.get("windows") or [])
        # 同一镜两条声音时间窗重叠：时间线按顺序播放，重叠即不可同时满足
        ordered = sorted(windows, key=lambda w: (w["start_sec"], w["end_sec"]))
        for prev, nxt in zip(ordered, ordered[1:]):
            hit = _overlap(prev["start_sec"], prev["end_sec"],
                           nxt["start_sec"], nxt["end_sec"])
            if hit:
                problems.append(_rec(
                    "speech_window_overlap",
                    "shots[%s].speech.windows" % (index,),
                    "镜头 %s 的发声窗口 %s[%.2f,%.2f) 与 %s[%.2f,%.2f) 重叠 [%.2f,%.2f)"
                    % (index, prev["voice_ref"], prev["start_sec"], prev["end_sec"],
                       nxt["voice_ref"], nxt["start_sec"], nxt["end_sec"], hit[0], hit[1]),
                    shot_index=index, voice_refs=[prev["voice_ref"], nxt["voice_ref"]],
                    overlap_start=hit[0], overlap_end=hit[1]))
        for window in windows:
            delivery = window.get("voice_delivery") or (
                (voice_records.get(window["voice_ref"]) or {}).get("voice_delivery") or "")
            sync = window.get("sync_requirement")
            if delivery in (DELIVERY_INNER, DELIVERY_NARRATION) and sync != SYNC_NONE:
                problems.append(_rec(
                    "speech_sync_requirement_mismatch",
                    "shots[%s].speech.windows.%s.sync_requirement"
                    % (index, window["voice_ref"]),
                    "%s 不要求嘴部运动，sync_requirement 必须是 none（现在是 %r）"
                    % (delivery, sync),
                    shot_index=index, voice_ref=window["voice_ref"],
                    voice_delivery=delivery, sync_requirement=sync))
            if (delivery == DELIVERY_SPOKEN and sync == SYNC_NONE
                    and window.get("speaker_visibility") == SPEAKER_ON_SCREEN
                    and window.get("mouth_visibility") == MOUTH_VISIBLE):
                problems.append(_rec(
                    "speech_sync_none_for_visible_speaker",
                    "shots[%s].speech.windows.%s.sync_requirement"
                    % (index, window["voice_ref"]),
                    "说话人在画、嘴部可见，但同步要求是 none——"
                    "口型不会因这份声明得到保证",
                    shot_index=index, voice_ref=window["voice_ref"],
                    voice_delivery=delivery, sync_requirement=sync))
            # 占嘴冲突：spoken 的说话人不能在同一镜的占嘴区间里实际开口。
            # **与是否出镜、嘴是否可见无关**：反打/遮挡不豁免物理冲突。
            if delivery != DELIVERY_SPOKEN:
                continue
            speaker = window.get("speaker") or (
                (voice_records.get(window["voice_ref"]) or {}).get("speaker") or "")
            for block in entry.get("mouth_blocks") or []:
                if not speaker or block["actor"] != speaker:
                    continue
                hit = _overlap(window["start_sec"], window["end_sec"],
                               block["start_sec"], block["end_sec"])
                if not hit:
                    continue
                problems.append(_rec(
                    "speech_mouth_conflict",
                    "shots[%s].speech" % (index,),
                    "镜头 %s：%s 在 [%.2f,%.2f)「%s」期间不能实际说话，"
                    "但 %s 的开口区间 [%.2f,%.2f) 与之重叠 [%.2f,%.2f)"
                    "（台词：%s「%s」）"
                    % (index, speaker, block["start_sec"], block["end_sec"],
                       block["reason"], window["voice_ref"], window["start_sec"],
                       window["end_sec"], hit[0], hit[1], window["voice_ref"],
                       (window.get("text") or "")[:16]),
                    shot_index=index, actor=speaker, voice_ref=window["voice_ref"],
                    mouth_reason=block["reason"],
                    overlap_start=hit[0], overlap_end=hit[1]))


def render_director_speech_text(fragments) -> tuple[str, str]:
    """Project ordered (text, kind, speaker) fragments to TTS text and subtitles.

    Speaker metadata disambiguates TTS routing, but is not spoken subtitle text.
    """
    narration, subtitle = [], []
    for text, kind, speaker in fragments:
        if not text:
            continue
        narration.append(f'{speaker}：“{text}”' if kind == "dialogue" and speaker else text)
        subtitle.append(text)
    return " ".join(narration), " ".join(subtitle)


def _resolve_broadcast_text(record, indexed_windows, shots, problems, *, require_broadcast):
    """Bind approved compliance text once, retaining the authored span coordinate system."""
    from shared.content_safety import sanitize_narration

    source = record["text"]
    broadcast = sanitize_narration(source)
    if broadcast == source or not indexed_windows:
        return
    # Match only the known safe form. Never use approximate text or normalize by
    # overwriting the locked author text. A historical unsanitized script keeps
    # its raw output and identity even if the current process enables filtering.
    def _has_mapped_text(index, window):
        piece = window["text"]
        safe = sanitize_narration(piece)
        if safe == piece:
            return False
        shot = shots[index]
        return any(safe in str(shot.get(k) or "") and piece not in str(shot.get(k) or "")
                   for k in ("narration_segment", "subtitle"))

    already_applied = any(_has_mapped_text(index, w) for index, w in indexed_windows)
    if not require_broadcast and not already_applied:
        return
    ends = {pos for _, w in indexed_windows for pos in w["text_span"]}
    # Sanitizing each side of any boundary must produce the full safe text.
    # Otherwise that boundary cuts through a substituted phrase; there is no
    # uniquely sound way to allocate the new characters between shots/windows.
    boundaries = {pos: len(sanitize_narration(source[:pos])) for pos in ends}
    valid = all(sanitize_narration(source[:pos]) + sanitize_narration(source[pos:]) == broadcast
                for pos in ends)
    valid = valid and all(
        boundaries[a] < boundaries[b]
        and broadcast[boundaries[a]:boundaries[b]] == sanitize_narration(source[a:b])
        for _, w in indexed_windows for a, b in [w["text_span"]])
    if not valid:
        ref = record["voice_ref"]
        problems.append(_rec(
            "speech_broadcast_split_ambiguous", f"plan.{ref}.speech_windows.text_span",
            f"声音 {ref} 的发声窗口切开了合规替换词，不能无损映射分段；请调整切分边界",
            voice_ref=ref))
        return
    record["source_text"] = source
    record["text"] = broadcast
    record["spans"] = []
    for _, window in indexed_windows:
        a, b = window["text_span"]
        window["source_text_span"] = [a, b]
        window["text_span"] = [boundaries[a], boundaries[b]]
        window["text"] = broadcast[boundaries[a]:boundaries[b]]
        record["spans"].append(list(window["text_span"]))


def resolve_speech_execution(script: dict, *, plan: dict | None = None,
                             require_broadcast: bool = False) -> dict:
    """脚本 + 计划 → **下游唯一消费形态**（Step02a/02b 请求、SpeechUnit、时间线共用）.

    返回：

    ```
    {
      "schema": "speech_execution.v1", "version": 1,
      "status": "resolved" | "legacy_unclassified" | "invalid" | "missing",
      "voices": {"D1": {"voice_ref","kind","text","speaker","voice_delivery",
                        "unit_uid","spans":[[a,b],…]}},
      "shots":  {"5": {"duration_sec": 6.0, "windows":[…+"voice_delivery","speaker"],
                       "mouth_blocks":[…]}},
      "problems": [ {code,path,reason,severity,…} ],
    }
    ```

    **状态口径**：

    - `missing`：既没有计划也没有脚本可读；
    - `legacy_unclassified`：计划未声明本契约（旧稿）——保留旧消费，不推断语义、
      不宣称同步通过；
    - `invalid`：声明了契约但字段/引用/覆盖/冲突有问题——**拒收**，不许降级回旧路径；
    - `resolved`：结构完整、可交给下游。

    窗口里补齐 `voice_delivery` / `speaker` / `text`。若输出已采用授权合规词表，
    坐标映射只发生在返回的播出投影；原稿、计划及原始窗口切片不改写。
    """
    plan = plan if isinstance(plan, dict) else (
        script.get("chapter_outline") if isinstance(script, dict) else None)
    problems: list = []
    if not isinstance(script, dict) or not isinstance(plan, dict) or not plan:
        return {"schema": SCHEMA, "version": CONTRACT_VERSION, "status": STATUS_MISSING,
                "voices": {}, "shots": {}, "problems": [
                    _rec("speech_contract_missing", "script",
                         "缺少脚本或计划，无法解析发声执行契约")]}

    deliveries, delivery_problems = plan_deliveries(plan)
    problems.extend(delivery_problems)
    declared = plan_declares_contract(plan) or bool(delivery_problems)

    entries = _plan_voices(plan)
    voice_records: dict = {}
    for entry in entries:
        ref = str(entry.get("id") or "")
        if not ref:
            continue
        if ref in voice_records:
            problems.append(_rec("speech_voice_duplicate", "plan.%s" % ref,
                                 "计划声音引用 %s 重复" % ref, voice_ref=ref))
            continue
        speaker = _voice_speaker(entry, plan)
        voice_records[ref] = {
            "voice_ref": ref,
            "kind": str(entry.get("kind") or ""),
            "text": str(entry.get("text") or ""),
            "speaker": speaker,
            "voice_delivery": deliveries.get(ref, ""),
            "unit_uid": str((plan_block(plan).get("voices") or {}).get(ref, {}).get(
                "unit_uid") or "") if isinstance(
                    (plan_block(plan).get("voices") or {}).get(ref), dict) else "",
            "spans": [],
        }

    if declared:
        for ref, record in voice_records.items():
            if ref not in deliveries:
                problems.append(_rec(
                    "speech_delivery_missing", "%s.voices[%s].voice_delivery" % (PLAN_KEY, ref),
                    "声音 %s（%r）缺少 voice_delivery" % (ref, record["text"][:20]),
                    voice_ref=ref))
        for ref in deliveries:
            if ref not in voice_records:
                problems.append(_rec(
                    "speech_voice_unknown", "%s.voices[%s]" % (PLAN_KEY, ref),
                    "契约声明了声音 %s，但计划里没有这条声音" % ref, voice_ref=ref))

    shot_blocks, block_problems, shots_declared = _shot_speech_block(script, plan)
    problems.extend(block_problems)
    declared = declared or shots_declared

    shots_out: dict = {}
    for index, shot in _shot_map(script).items():
        block = shot_blocks.get(index)
        entry = {"duration_sec": _shot_duration(shot),
                 "windows": list((block or {}).get("windows") or []),
                 "mouth_blocks": list((block or {}).get("mouth_blocks") or [])}
        for window in entry["windows"]:
            ref = window["voice_ref"]
            record = voice_records.get(ref)
            if record is None:
                problems.append(_rec(
                    "speech_voice_unknown", "shots[%s].speech.windows.voice_ref" % (index,),
                    "镜头 %s 的发声窗口引用了计划里不存在的声音 %r" % (index, ref),
                    shot_index=index, voice_ref=ref))
                continue
            window["voice_delivery"] = record["voice_delivery"]
            window["speaker"] = record["speaker"]
            text = record["text"]
            a, b = window["text_span"]
            if b > len(text):
                problems.append(_rec(
                    "speech_window_text_span_invalid",
                    "shots[%s].speech.windows[%s].text_span" % (index, ref),
                    "声音 %s 的 text_span %r 超出文本长度 %d"
                    % (ref, window["text_span"], len(text)),
                    shot_index=index, voice_ref=ref))
                window["text"] = ""
            else:
                window["text"] = text[a:b]
            record["spans"].append(list(window["text_span"]))
        shots_out[index] = entry

    # ① 出声镜头必须有窗口；② 声明的承载声音必须有窗口
    for index, shot in _shot_map(script).items():
        block = shot_blocks.get(index) or {"windows": []}
        carried = _carried_refs(shot, plan) if declared else []
        # 2026-12-07：**承接镜不需要开口窗口**。允许多镜共同承载同一节拍（连续动作），
        # 声音只在真正念出该文本的镜开口；只声明节拍、正文不含该声音文本的承接镜若也被
        # 要求窗口，就会把合法稿判成 `speech_window_missing` 整章 BLOCK（第 2 章实跑：
        # shot4 只承接 beat3、shot12 只承接 beat10，声音已在 shot3/shot11；另一例是同镜
        # 正文说的是别的台词，只是 plan_refs 的节拍标注带出这条声音）。
        # 判据用**本镜正文是否真的含这条声音的文本（或其中一段连续切片）**；不含 ⇒ 该镜
        # 没有播出这条声音，不要求窗口。整条声音在任何镜都没有窗口时，规则③仍会报出。
        segment = str(shot.get("narration_segment") or "").strip()

        def _segment_carries(ref) -> bool:
            if not segment:
                return False
            voice_text = str((voice_records.get(ref) or {}).get("text") or "").strip()
            if not voice_text:
                return True
            if voice_text in segment:
                return True
            # 长声音按句末切到多镜时，本镜含其中一段：第一段是文本前缀、最后一段是
            # 文本后缀（2 段切分覆盖绝大多数）；中间段的窗口缺失由规则③的整条覆盖
            # 判据兜底，不在这里放宽成"随便一段"。
            if len(voice_text) <= 6:
                return False
            for size in range(len(voice_text) - 1, 2, -1):
                if voice_text[:size] in segment or voice_text[-size:] in segment:
                    return True
            return False

        for ref in carried:
            if not any(w["voice_ref"] == ref for w in block["windows"]):
                if not _segment_carries(ref):
                    continue
                problems.append(_rec(
                    "speech_window_missing", "shots[%s].speech.windows" % (index,),
                    "镜头 %s 承载声音 %s，但没有声明它的开口区间" % (index, ref),
                    shot_index=index, voice_ref=ref))
        for window in block["windows"]:
            if window["voice_ref"] not in carried:
                problems.append(_rec(
                    "speech_window_voice_not_declared",
                    "shots[%s].speech.windows.voice_ref" % (index,),
                    "镜头 %s 声明了声音 %s 的开口区间，但该镜没有承载这条声音"
                    % (index, window["voice_ref"]),
                    shot_index=index, voice_ref=window["voice_ref"]))

    # ③ 逐声音文本覆盖（只在声明契约时判：旧稿没有窗口，不能因此判"漏配"）
    if declared:
        by_voice: dict = {}
        for index, entry in shots_out.items():
            for window in entry["windows"]:
                by_voice.setdefault(window["voice_ref"], []).append(window)
        for ref, record in voice_records.items():
            if ref not in deliveries:
                continue
            windows = by_voice.get(ref) or []
            if not windows:
                problems.append(_rec(
                    "speech_window_missing", "%s.voices[%s]" % (PLAN_KEY, ref),
                    "声音 %s 没有任何发声窗口" % ref, voice_ref=ref))
                continue
            coverage = _coverage_problems(record, windows)
            problems.extend(coverage)
            if not coverage and not plan.get("voice_adaptations") and all(w["text"] for w in windows):
                indexed = [(index, w) for index, entry in shots_out.items()
                           for w in entry["windows"] if w["voice_ref"] == ref]
                _resolve_broadcast_text(record, indexed, _shot_map(script), problems,
                                        require_broadcast=require_broadcast)

    # ④ 不需要时长的**结构冲突**在这里判完：同一镜两条声音时间窗重叠、spoken 的说话人
    #    与实际开口区间重叠、语义与同步要求矛盾。带时长的（越界/实测）留给
    #    `check_speech_execution`——那一层需要真实镜头时长或已验证音频。
    _structural_problems(shots_out, voice_records, problems)

    status = STATUS_INVALID if rejects(problems) else (
        STATUS_RESOLVED if declared else STATUS_LEGACY)
    if not declared and not problems:
        problems = [_rec("speech_contract_missing", "plan",
                         "计划未声明 speech_execution 契约：按旧稿消费（不推断心声、不宣称同步）",
                         legacy=True)]
    return {
        "schema": SCHEMA, "version": CONTRACT_VERSION, "status": status,
        "voices": voice_records, "shots": shots_out, "problems": problems,
    }


# ---------------------------------------------------------------------------
# 检查：结构 / 占嘴冲突 / 时间窗 / 实测
# ---------------------------------------------------------------------------
def _measured_record(measured_units, ref):
    if not isinstance(measured_units, dict):
        return None
    for key in (ref, str(ref)):
        if key in measured_units:
            item = measured_units[key]
            return item if isinstance(item, dict) else None
    return None


def check_speech_execution(execution: dict, *, durations: dict,
                           measured_units: dict | None = None) -> list:
    """对 `resolve_speech_execution()` 的结果做**运行时**检查 → findings.

    `durations` = `{镜头序号: 秒}`（Step01 声明或最终媒体时间线）；缺某镜时长只报
    `speech_duration_missing`，不跳过（跳过等于判过）。

    `measured_units` = `{声音引用: {"actual_sec":…, "verified": True, "sha256":…}}`，
    **只能来自身份核验通过的音频**：`verified is not True` 或缺少摘要的记录一律按
    `speech_measure_unverified` 报告，既不判通过、也不当作真实结论。
    """
    problems: list = list((execution or {}).get("problems") or [])
    if not isinstance(durations, dict):
        durations = {}
    shots = (execution or {}).get("shots") or {}
    voices = (execution or {}).get("voices") or {}
    status = str((execution or {}).get("status") or "")
    if status == STATUS_LEGACY:
        # 旧稿：只报告未分类，不做结构/冲突判定（那会把"没声明"读成"声明错了"）。
        return problems

    for index, entry in shots.items():
        dur = _number(durations.get(index))
        if dur is None:
            dur = _number(durations.get(str(index)))
        if dur is None:
            dur = _number(entry.get("duration_sec"))
        windows = entry.get("windows") or []
        if windows and dur is None:
            problems.append(_rec("speech_duration_missing", "shots[%s].duration_sec" % (index,),
                                 "镜头 %s 有发声窗口但没有可信时长，无法判定窗口是否越界"
                                 % (index,), shot_index=index))
        for window in windows:
            if dur is not None and window["end_sec"] > dur + 1e-9:
                problems.append(_rec(
                    "speech_window_out_of_shot", "shots[%s].speech.windows.%s.end_sec"
                    % (index, window["voice_ref"]),
                    "镜头 %s 的声音 %s 发声窗口 [%.2f, %.2f) 超出镜头时长 %.2fs"
                    % (index, window["voice_ref"], window["start_sec"],
                       window["end_sec"], dur),
                    shot_index=index, voice_ref=window["voice_ref"],
                    start_sec=window["start_sec"], end_sec=window["end_sec"],
                    duration_sec=dur))

    # 结构冲突（重叠/占嘴/语义矛盾）已在 `resolve_speech_execution` 判过并随
    # `execution["problems"]` 带进来，这里不重复判——一份判据只有一个位置。

    # 实测：只有身份核验通过的时长才参与判定
    if measured_units:
        for ref, record in (voices or {}).items():
            measured = _measured_record(measured_units, ref)
            if measured is None:
                continue
            actual = _number(measured.get("actual_sec"))
            verified = measured.get("verified") is True
            digest = str(measured.get("sha256") or "").strip()
            if actual is None or actual < 0:
                problems.append(_rec(
                    "speech_measure_unverified", "measured[%s].actual_sec" % ref,
                    "声音 %s 的实测时长无效（%r）" % (ref, measured.get("actual_sec")),
                    voice_ref=ref))
                continue
            if not verified or not digest:
                problems.append(_rec(
                    "speech_measure_unverified", "measured[%s]" % ref,
                    "声音 %s 的实测时长没有身份核验（verified=%r、sha256=%r）——"
                    "不能当作真实结论" % (ref, measured.get("verified"),
                                          (digest[:12] or "")),
                    voice_ref=ref, actual_sec=actual))
                continue
            spans = record.get("spans") or []
            if not spans:
                continue
            windows = [w for entry in shots.values() for w in (entry.get("windows") or [])
                       if w["voice_ref"] == ref]
            if not windows:
                continue
            if len(windows) == 1:
                room = windows[0]["end_sec"] - windows[0]["start_sec"]
            else:
                # 跨镜承载且没有词级对齐证据：只能按整条声音包络**保守**核总时长，
                # 不伪造逐镜/逐字的切分点。
                room = sum(w["end_sec"] - w["start_sec"] for w in windows)
            if actual > room + 1e-6:
                problems.append(_rec(
                    "speech_audio_overflow", "measured[%s].actual_sec" % ref,
                    "声音 %s 实测 %.3fs 放不进发声窗口（可用 %.3fs，%d 段）"
                    % (ref, actual, room, len(windows)),
                    voice_ref=ref, actual_sec=actual, window_sec=round(room, 6),
                    overflow_sec=round(actual - room, 6), windows=len(windows)))
    return problems


def planned_fit_problems(execution: dict, *, durations: dict,
                         estimator=None) -> list:
    """**估时**层面的规划检查（真实音频出来之前的结论，明确标 advisory）.

    与 `check_speech_execution` 分开：这一步用的是代码估时（`timecode.estimate_speech_duration`
    同一入口），只能说明"计划读数装不装得下"，**不能**冒充实测结论。
    """
    if str((execution or {}).get("status") or "") != STATUS_RESOLVED:
        return []
    return estimate_window_shortfalls(execution, estimator=estimator)


def estimate_window_shortfalls(execution: dict, *, estimator=None) -> list:
    """Measure parsed spans independently of other checks, without changing the verdict."""
    problems: list = []
    if estimator is None:
        from step01_script_gen.timecode import estimate_speech_duration as estimator
    shots = (execution or {}).get("shots") or {}
    voices = (execution or {}).get("voices") or {}
    by_voice: dict = {}
    for index, entry in shots.items():
        for window in entry.get("windows") or []:
            by_voice.setdefault(window["voice_ref"], []).append((index, window))
    for ref, record in voices.items():
        spans = record.get("spans") or []
        if not spans:
            continue
        total_est = round(float(estimator(record.get("text") or "") or 0), 3)
        items = by_voice.get(ref) or []
        for index, window in items:
            piece = (record.get("text") or "")[window["text_span"][0]:window["text_span"][1]]
            need = float(estimator(piece) or 0)
            room = window["end_sec"] - window["start_sec"]
            if need > room + 1e-6:
                problems.append(_rec(
                    "speech_window_overflow_planned",
                    "shots[%s].speech.windows.%s" % (index, ref),
                    "声音 %s 在本镜的片段估时 %.2fs 超过发声窗口 %.2fs"
                    "（这是估时结论，真实音频出来还要再验）"
                    % (ref, need, room),
                    shot_index=index, voice_ref=ref, declared_sec=need,
                    text_span=list(window["text_span"]), window_sec=round(room, 6)))
        if items:
            room_total = sum(w["end_sec"] - w["start_sec"] for _i, w in items)
            if total_est > room_total + 1e-6:
                problems.append(_rec(
                    "speech_window_overflow_planned", "plan.%s" % ref,
                    "声音 %s 整条估时 %.2fs 超过全部发声窗口合计 %.2fs"
                    "（这是估时结论，真实音频出来还要再验）"
                    % (ref, total_est, room_total),
                    voice_ref=ref, declared_sec=total_est,
                    window_sec=round(room_total, 6)))
    return problems


def gate_problems(script: dict, *, plan: dict | None = None,
                  include_planned: bool = True, require_broadcast: bool = False) -> tuple:
    """Step01 落盘门 / Step02b 预检的**单一入口** → `(execution, problems)`.

    只返回 `reject` 级问题（advisory 进报告，不阻断）；旧稿返回
    `legacy_unclassified` 且不产生阻断项。
    """
    execution = resolve_speech_execution(script, plan=plan, require_broadcast=require_broadcast)
    durations = {}
    for index, shot in _shot_map(script).items():
        value = _shot_duration(shot)
        if value is not None:
            durations[index] = value
    problems = check_speech_execution(execution, durations=durations)
    if include_planned and execution.get("status") == STATUS_RESOLVED:
        problems.extend(planned_fit_problems(execution, durations=durations))
    return execution, problems


# ---------------------------------------------------------------------------
# 提示渲染（Step02a/02b 与 Step01 修复提示共用同一份读数）
# ---------------------------------------------------------------------------
def render_windows(execution: dict, shot_index) -> list:
    """该镜的**发声要求**行（供视频提示/帧要求追加；不改写任何文本）.

    只输出结构里已有的事实：谁在第几秒到第几秒开口、嘴可不可见、同步等级、
    以及**同一镜里不能说话**的占嘴区间。听者反应由现有布局/动作描述承担，
    这里不凭空生成"听者表现"文案。
    """
    entry = ((execution or {}).get("shots") or {}).get(shot_index) or {}
    lines: list = []
    for window in entry.get("windows") or []:
        who = window.get("speaker") or "（旁白）"
        delivery = window.get("voice_delivery") or ""
        label = {"spoken": "说出口", "inner_monologue": "心声（不张口）",
                 "narration": "叙述旁白（画面人物不因它张口）"}.get(delivery, delivery)
        lines.append("%s %s：[%.2f–%.2fs) %s；嘴部%s；同步要求=%s" % (
            window.get("voice_ref"), who, window["start_sec"], window["end_sec"],
            label, window.get("mouth_visibility"), window.get("sync_requirement")))
    for block in entry.get("mouth_blocks") or []:
        lines.append("%s 在 [%.2f–%.2fs) 占嘴（%s），此区间不得实际开口"
                     % (block["actor"], block["start_sec"], block["end_sec"],
                        block["reason"]))
    return lines


__all__ = [
    "SCHEMA", "CONTRACT_VERSION", "PLAN_KEY",
    "DELIVERY_SPOKEN", "DELIVERY_INNER", "DELIVERY_NARRATION", "DELIVERIES",
    "SPEAKER_ON_SCREEN", "SPEAKER_OFF_SCREEN", "SPEAKER_UNKNOWN", "SPEAKER_VISIBILITIES",
    "MOUTH_VISIBLE", "MOUTH_OBSCURED", "MOUTH_OUT_OF_FRAME", "MOUTH_UNKNOWN",
    "MOUTH_VISIBILITIES",
    "SYNC_NONE", "SYNC_PERFORMANCE", "SYNC_PRECISE", "SYNC_REQUIREMENTS",
    "STATUS_RESOLVED", "STATUS_LEGACY", "STATUS_INVALID", "STATUS_MISSING",
    "SEVERITY", "SEVERITY_REJECT", "SEVERITY_ADVISORY", "LEGACY_LIPSYNC_CUES",
    "plan_block", "plan_declares_contract", "plan_deliveries",
    "write_plan_deliveries", "remap_plan_deliveries",
    "view_deliveries", "view_voice_order", "apply_view_deliveries",
    "normalize_single_window_text_spans",
    "fill_missing_narration_windows",
    "resolve_speech_execution", "check_speech_execution", "planned_fit_problems",
    "gate_problems", "render_windows", "rejects", "codes_of", "voice_refs_for",
    "SpeechExecutionBlocked",
]

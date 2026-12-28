# -*- coding: utf-8 -*-
"""轻量规划（`STEP01_PLAN_MODE=lightweight`，S14 M06/M07，2026-11-22）.

**一次**轻量大纲请求（声音预算超限时仅允许局部修订）：模型只给有序事件/节拍、必保留事实、
选用声音（逐字原话）、说话人与落点；编号、`载体：`、`承载：`、`fact_refs` 与可消费的
`chapter_outline` 全由代码派生（经 `presentation_contract.plan_from_view` 投影）。

生成前只做三类确定性校验，全部复用既有统一验收链（`outline.plan_acceptance_problems`）：
① 结构与引用可解析；② 声音正文逐字出自原文；③ 总发声预算与单条发言可播。
**不调用**计划层 LLM `content_verification`，也不伪造核验记录：
计划带 `planning_acceptance_version=lightweight_plan.v1` 与 `lightweight_plan` 身份块，
验收链据此**只**免除"必须有核验记录"这一条；承载、逐字、预算、`plan_refs`、事件与对白门
照常生效（缺承载字段不会让这些门失效——承载缺失本身就是验收问题）。

默认 `legacy`：不设或设为 `legacy` 时生产路径逐字不变。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
from pathlib import Path

PLAN_MODE_ENV = "STEP01_PLAN_MODE"
#: 历史模式常量：内部轻量结果/缓存标签仍使用 `"lightweight"`，但用户配置不得再切回单独旁路。
PLAN_MODE_LEGACY = "legacy"
PLAN_MODE_LIGHTWEIGHT = "lightweight"
#: S46 唯一生产入口：统一规划＋独立内容核验＋完整分镜。
PLAN_MODE_UNIFIED = "unified"
PLAN_MODES = (PLAN_MODE_UNIFIED,)
_DEPRECATED_PLAN_MODES = frozenset({PLAN_MODE_LEGACY, PLAN_MODE_LIGHTWEIGHT})
CONTRACT_VERSION = "lightweight_outline.v1"
#: 逻辑请求上限：首答与后续定点/整稿修订共享同一额度。非法回答也消耗一次机会，
#: 不暗中重答；底层传输重试由 provider 另计，不占这里的次数。
MAX_ATTEMPTS = 6   # 含首答；为整稿重生成、voice_repair、carrier_repair 串行收敛留足轮次
# R10.10-W3.1：4 → 6，仍受整章 max_total_calls=16 硬控；不放宽声音预算或内容门禁。

#: 残余问题分账（不是"小说不可满足"的判定）：同一问题码只属于一类。
RESIDUAL_CLASSES = ("budget", "structure", "source", "attribution", "claim_pending", "protocol")
CACHE_FILE_NAME = "chapter_outline.lightweight.cache.json"


def plan_mode_setting(explicit: str | None = None) -> str:
    """本次运行的规划模式；S46 起只允许唯一统一入口（unified），旧开关在任何发送前拒绝."""
    _v = str(explicit if explicit is not None else os.getenv(PLAN_MODE_ENV) or "").strip()
    if not _v:
        return PLAN_MODE_UNIFIED
    if _v in _DEPRECATED_PLAN_MODES:
        raise ValueError(
            "%s=%r 已废弃：Step01 生产入口已收敛为唯一统一主链（%s），"
            "请移除该旧配置或改为空/unified" % (PLAN_MODE_ENV, _v, PLAN_MODE_UNIFIED))
    if _v not in PLAN_MODES:
        raise ValueError("非法规划模式 %s=%r（合法：%s）" % (PLAN_MODE_ENV, _v, list(PLAN_MODES)))
    return _v


def preflight_problems() -> str:
    """发送前的组合检查：先校验规划模式，再核对统一入口只支持 legacy_audio 呈现模式."""
    plan_mode_setting()
    from step01_script_gen.outline import presentation_mode
    from shared.presentation_contract import MODE_LEGACY
    if presentation_mode() != MODE_LEGACY:
        return ("Step01 统一规划入口只支持 %s 呈现模式（当前 %s）"
                % (MODE_LEGACY, presentation_mode()))
    return ""


def _novel_digest(novel_text) -> str:
    return hashlib.sha256(str(novel_text or "").encode("utf-8")).hexdigest()


def identity_problems(plan, novel_text: str = "") -> str:
    """轻量计划身份块是否成立；空串 = 成立。验收链凭它（而不是只凭版本号）确认身份."""
    _blk = (plan or {}).get("lightweight_plan") if isinstance(plan, dict) else None
    if not isinstance(_blk, dict):
        return "缺 `lightweight_plan` 身份块"
    if str(_blk.get("contract_version") or "") != CONTRACT_VERSION:
        return "合同版本 %r ≠ %s" % (_blk.get("contract_version"), CONTRACT_VERSION)
    _cv = str(_blk.get("content_verification") or "")
    if _cv not in ("not_run", "verified"):
        return "content_verification 必须是 not_run 或 verified"
    if novel_text and str(_blk.get("novel_digest") or "") != _novel_digest(novel_text):
        return "原文摘要与本次原文不符"
    return ""


#: 模型面 schema（扁平、无编号；编号由代码派生）
LIGHTWEIGHT_SCHEMA = {
    "name": "lightweight_outline",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "characters": {"type": "array", "items": {"type": "string"}},
            "emotional_arc": {"type": "string"},
            "climax": {"type": "string"},
            "end_hook": {"type": "string"},
            "omittable": {"type": "array", "items": {"type": "string"}},
            # Phase 2（2026-12-07）：事件条数降为 Prompt 软建议（建议 3–8 条，不拒收），
            # schema 不再给 minItems/maxItems——条数由内容自然决定。
            "events": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "beats": {"type": "array", "items": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "purpose": {"type": "string"},
                            "source": {"type": "string"},
                            "fatal_victims": {"type": "array", "items": {"type": "string"}},
                            "voice_kind": {"type": "string",
                                           "enum": ["none", "dialogue", "narration"]},
                            "voice_text": {"type": "string"},
                            "speaker": {"type": "string"},
                            # S03：这条声音在故事世界里怎么被听见（对白/旁白默认值见提示；
                            # inner_monologue 必须由本计划显式声明，不能由下游推断）。
                            "voice_delivery": {
                                "type": "string",
                                "enum": ["spoken", "inner_monologue", "narration"],
                            },
                        },
                        "required": ["text", "purpose", "source", "fatal_victims", "voice_kind",
                                     "voice_text", "speaker", "voice_delivery"],
                        "additionalProperties": False}},
                },
                "required": ["summary", "beats"], "additionalProperties": False}},
            "facts": {"type": "array", "minItems": 3, "maxItems": 12, "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "string"},
                    "evidence": {"type": "string"},
                    "event": {"type": "integer"},
                    "beat": {"type": "integer"},
                    "carrier": {"type": "string", "enum": ["visual", "voice"]},
                    # 多句引文跨多个有声节拍时的全部承载节拍；第一项与顶层 event/beat 一致。
                    "carriers": {"type": "array", "items": {
                        "type": "object",
                        "properties": {
                            "event": {"type": "integer"},
                            "beat": {"type": "integer"},
                        },
                        "required": ["event", "beat"],
                        "additionalProperties": False,
                    }},
                },
                "required": ["claim", "evidence", "event", "beat", "carrier"],
                "additionalProperties": False}},
            "fatal_victims": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["characters", "emotional_arc", "climax", "end_hook", "omittable",
                     "events", "facts", "fatal_victims"],
        "additionalProperties": False,
    },
}

LIGHTWEIGHT_PROMPT = """# 任务：为下面这一章小说做**轻量分镜计划**（只做内容取舍，编号由代码生成）

先按播放顺序从原文挑出观众必须知道的因果，再选能交代这些信息的画面或原话。
能听见的回答、判断或指令要先选好原话，勿先把它写进节拍目的、最后才用别人的话凑载体。

## 要给出的内容
1. `events`：本章主要事件，**按时间顺序**（建议 4–6 个：太少推进不足，太多会稀释节奏；
   按内容自然决定）。每个事件写 `summary`（一句话）和 `beats`
   （该事件的节拍，按发生顺序；每条节拍是一个叙事单元，不是一个镜头）。
   **节拍总量建议 12–18 条**（每个事件 2–3 条）：每条约 4–8 秒成镜，章节正片只有
   {band_min:g}–{band_max:g} 秒；节拍堆太多会让成片时长爆预算、被迫大量删减——
   **宁可少而准，不要多而杂**。
2. 每条节拍：
   - `text`：画面上**可观察**的人物动作、姿态、道具与环境（可演，不写心理概括）；
   - `purpose`：这条节拍让观众知道什么；
   - `source`：**逐字**取自原文的一段依据（一字不改）；
   - `voice_kind`：这条节拍有没有声音——`none`（纯画面）/ `dialogue`（人物说出口的台词）/
     `narration`（原文叙述句作旁白）；`voice_kind` 仅取 `none`/`dialogue`/`narration`，内心独白在 `voice_delivery` 填 `inner_monologue` 并配 `voice_kind="narration"`；
   - `voice_text`：有声音时，**逐字**取自原文、一字不改的那句话（台词只取引号里说出口的
     内容，不带「某某道：」）；没有声音时给空串；
   - `speaker`：台词的说话人，或 `inner_monologue` 对应的内心发声角色；按原文依据填角色名，
     普通叙述旁白与纯画面给空串。未具名角色禁止使用「神秘人」「黑衣人」「刺客」「乞丐」「男子」「女子」等无区分度的裸泛指代称，
     必须带原文身份、行为或场景限定词，避免跨章身份撞车。
   - `voice_delivery`：这条声音在故事世界里怎么被听见。默认值：`dialogue` → `spoken`
     （人物真的说出口，在场者能听见）；`narration` → `narration`（叙述旁白，画面人物
     不因它张口）。**只有 `source` 原文明确是心想/暗忖/内心（或已获改编授权）时**才可写
     `inner_monologue`（只有观众听见的心声），并把那句依据放进 `source`；**不得把说出口
     的对白降级成心声**；`voice_kind=none` 时填 `spoken`（该值不生效）。
   同一场问答若画面保留双方开口，按说话人分成先后两条节拍，分别绑定原文问句和答句。
   若只保留回答，提问者的画面只能表现等候或听取等无声反应，且不得遗漏必达的提问内容。
   一条声音只放在**一条**节拍上；同一句原话不要放两次。单条声音要能在一个镜头里说完
   （约 {cap:g} 秒以内；太长就选原文里更短的完整一句）；单条**建议**不超过 {line_han} 个汉字
   （策略建议，不是硬门——代码只按 {cap:g} 秒的真实估时判可表示性）；超过 {line_han} 字且
   无合法句末切分点时重选完整短句。仅当动作和可见结果足以表达事实时可用 `carrier="visual"`。
   {clause_guidance}
   **选句须能脱离前文独立成立**：原文可查，不等于摘出后仍看得懂。依据**实际播放顺序**核对
   原因、转折、确认、指代所依赖的前文：前提已由前镜声音或明确画面交代的，可保留承接表达；
   前提未呈现时，另选可独立理解的原文片段，并重新核对时长预算。保留主体、否定、条件、因果
   及必保留事实；不得为独立而改写原文。
3. `facts`：观众必须得到的关键事实（3–12 条，全章核心事实控制在 12 条以内，次要过渡信息并入对应主事实或节拍 text 中）。每条给一个原子事实 `claim`（主体、对象、
   先后、因果清楚），和一段直接证明它的原文逐字 `evidence`；不要拿同场的别件事作依据。
   - 从原文的因果反查覆盖：下一动作取决于哪条答复、判断、指令或可见结果？若结尾涉及转移，
     交代清楚谁/什么被带走即可，不必拍全准备和途中。别把必要信息只留在事件摘要或节拍目的里。
   - `voice`：只听所选 `voice_text` 就能听懂该事实，包括谁说、说了什么、否定或条件。问句承载提问，
     答句承载答复，通报承载通报内容；一段话覆盖前半件事时，为前后两半分别选择承载节拍。
     当一条必达事实涉及「前置语句（提醒、提问、警告、威胁、条件或指令）+ 回应/结果」的因果对话时，须在 `evidence` 中完整摘录前置句与回应句两句原文，并将两句一并写入节拍 `voice_text` 且通过 `carriers` 完整绑定。
   - `visual`：只看具体动作和可见结果便能理解该事实；不能把泛化反应当作具体答复或指令。
   - 核对每条节拍的 `purpose` 与实选载体一致。给主承载的 `event` / `beat`（从 1 起）和
     `carrier`（`voice` 对应有原话的节拍，`visual` 对应可拍动作）。只有多个既有节拍确实
     共同证明才填 `carriers`，每条事实都须有承载；`carrier="voice"` 的事实总数控制在 ≤ 8 条。
   - 多句引文跨节拍硬规则：当一条 `fact` 的 `evidence` 含多句独立引文（如提问+回应、
     提醒+回应）且分别落在同一 `event` 的多个有声节拍时，**必须**填 `carriers` 数组，
     逐项列出全部承载节拍的 `event` 与 `beat` 整数（如 event=1, beat=2 与 event=1, beat=3），
     第一项必须与顶层 `event`/`beat` 相同；只填顶层 `event`/`beat` 会判漏句。
4. `climax`、`end_hook`、`emotional_arc`、`characters`（出场角色，未具名角色同样带限定词、不用裸泛指代称）、`omittable`（可省略的内容）。
5. `fatal_victims`：仅填本章原文中**确定死亡**的角色规范名列表（如溺毙/被杀/身亡）；装死、昏迷、获救、梦境或未遂者严禁填入；无确定死亡角色时返回空数组 `[]`。
   章级名单中的每个角色，在当前时间线首次确定死亡的那一拍也填入该拍的 `fatal_victims`，其余拍填空数组。
   以实际发生的结果为准，区分条件、传闻、人物误信与回忆。死亡结果与其原文依据放在同一拍。

## 总时长（硬约束，代码会逐句估时核算）
正片 {band_min:g}–{band_max:g} 秒。**硬门**：单条声音必须能在 {cap:g} 秒内说完、
全章发声合计不得超出合法总时长上限（代码按逐句估时核算）。
**排程建议（策略建议，不是硬门；请尽量遵守）**：声音总估时控制在本章目标区间
55–{goal_hi:g} 秒；声音条数 ≤{lines} 条、总汉字 ≤{han} 字（单条建议 ≤{line_han} 字）；
节拍总量 12–18 条。超出不会当场拒收，但会挤占画面、推爆正片时长，
成片阶段只能大量删减——**宁可少选、选短句**。交稿前逐句计数，为画面和停顿留时。
只选推动剧情、画面演不出来的话；能用画面演的不要再配旁白，不要把整段原文都放进声音。

## 原文
{novel_text}
"""


# ---------------------------------------------------------------------------
# 回答 → 视图 → 计划（编号与关系全由代码派生）
# ---------------------------------------------------------------------------
def _rec(code, path, reason, *, detail=None) -> dict:
    return {"code": code, "kind": "plan", "index": None, "path": path,
            "reason": reason, "detail": (dict(detail) if isinstance(detail, dict) else reason),
            "basis": "轻量规划：回答须能确定性地编译成计划（编号与关系由代码派生）"}


def _s(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _omittable_items(value) -> list[str]:
    # 保留一整条可省略说明；JSON object 通道可能返回单个字符串。
    items = [value] if isinstance(value, str) else value
    return [text for item in items if (text := _s(item))] if isinstance(items, list) else []


#: 句内（非句末）标点：`voice_text` 以这些结尾 = 半句截断，不是可选的声音。
#: 句末标点（`。！？…`）与闭引号由 `_voice_tail_char` 之外的判据放行。
#:
#: 注：「；」在 `find_legal_split` 里算可切点（跨镜拼接可接受），但**整条声音**以它
#: 收尾仍是半句——本判据的对象是「一条声音的末字符」，不是「切点是否合法」。
_TRAILING_CLAUSE_PUNCT = ("，", ",", "、", "；", ";", "：", ":")
#: 收尾符（闭引号/书名号/空白）：判断末字符前先剥掉，避免「……」」被读成未截断。
_VOICE_TAIL_CLOSERS = "”’」』》〉）)]\"'　 "


def _problem_identity(problem: dict | None) -> tuple[str, str, str, str]:
    """R10.10-W3 P4: canonical problem identity (code, path, fact_index, kind)."""
    if not isinstance(problem, dict):
        return ("", "", "", "")
    detail = problem.get("detail") if isinstance(problem.get("detail"), dict) else {}
    fi = problem.get("required_fact_index")
    if fi is None:
        fi = detail.get("fact_index")
    return (
        str(problem.get("code") or ""),
        str(problem.get("path") or ""),
        "" if fi is None else str(fi),
        str(problem.get("kind") or ""),
    )


def _remap_voice_issues(issues, paths):
    """Compare in candidate numbering. An inserted line cannot inherit its slot."""
    return {
        (code, paths.get(path, path), fact, kind)
        for code, path, fact, kind in issues
        if not path.startswith(("dialogue_lines[", "narration_lines[")) or path in paths
    }


def _voice_tail_char(text) -> str:
    """`voice_text` 剥离收尾符后的**最后一个字符**（空串时返回 `""`）."""
    tail = str(text or "").rstrip(_VOICE_TAIL_CLOSERS)
    return tail[-1] if tail else ""


def _backfill_fact_targets_from_carriers(data: dict) -> None:
    """当 fact 缺少顶层 event/beat 但 carriers[0] 含合法整数 event/beat 时无歧义补齐."""
    if not isinstance(data, dict):
        return
    facts = data.get("facts")
    if not isinstance(facts, list):
        return
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        if fact.get("event") is None and fact.get("beat") is None:
            cars = fact.get("carriers")
            if isinstance(cars, list) and cars and isinstance(cars[0], dict):
                ce, cb = cars[0].get("event"), cars[0].get("beat")
                if (not isinstance(ce, bool) and not isinstance(cb, bool)
                        and isinstance(ce, int) and isinstance(cb, int)):
                    fact["event"] = ce
                    fact["beat"] = cb


def answer_problems(
    answer,
    *,
    known_characters=None,
    character_address_forms=None,
    require_death_bindings=False,
    novel_text=None,
) -> list:
    """回答形状与引用的确定性检查（agent_plan 可能把 json_schema 降成 json_object）."""
    _p: list = []
    if not isinstance(answer, dict):
        return [_rec("lightweight_answer_not_object", "", "回答不是 JSON 对象")]
    _events = answer.get("events")
    if not isinstance(_events, list) or not _events:
        return [_rec("lightweight_events_missing", "events", "`events` 必须是非空数组")]
    _seen_summary: set = set()
    _seen_voice: dict = {}
    _declared_deaths = answer.get("fatal_victims", [])
    if not isinstance(_declared_deaths, list) or any(not _s(n) for n in _declared_deaths):
        return [_rec("lightweight_answer_invalid", "fatal_victims", "章级死亡名单须为规范名数组")]
    _chapter_deaths = {_s(n) for n in _declared_deaths}
    _bound_deaths: set[str] = set()
    _has_death_bindings = False
    _beats_per_event: list = []
    for _ei, _ev in enumerate(_events, 1):
        _path = "events[%d]" % (_ei - 1)
        if not isinstance(_ev, dict):
            _p.append(_rec("lightweight_event_invalid", _path, "事件 %d 不是对象" % _ei))
            _beats_per_event.append([])
            continue
        _sum = _s(_ev.get("summary"))
        if not _sum:
            _p.append(_rec("lightweight_event_invalid", _path + ".summary",
                           "事件 %d 缺 `summary`" % _ei))
        elif _sum in _seen_summary:
            _p.append(_rec("lightweight_event_duplicate", _path + ".summary",
                           "事件 %d 的 summary 与前面的事件重复（事件归属会有歧义）" % _ei))
        _seen_summary.add(_sum)
        _beats = _ev.get("beats")
        if not isinstance(_beats, list) or not _beats:
            _p.append(_rec("lightweight_event_beats_missing", _path + ".beats",
                           "事件 %d 没有节拍" % _ei))
            _beats_per_event.append([])
            continue
        _kinds = []
        for _bi, _b in enumerate(_beats, 1):
            _bp = "%s.beats[%d]" % (_path, _bi - 1)
            if not isinstance(_b, dict):
                _p.append(_rec("lightweight_beat_invalid", _bp, "节拍不是对象"))
                _kinds.append("none")
                continue
            if not _s(_b.get("text")):
                _p.append(_rec("lightweight_beat_invalid", _bp + ".text", "节拍缺画面正文"))
            if "fatal_victims" in _b:
                _has_death_bindings = True
                deaths = _b["fatal_victims"]
                if not isinstance(deaths, list):
                    _p.append(_rec("lightweight_beat_invalid", _bp + ".fatal_victims", "须为规范名数组"))
                else:
                    if deaths and novel_text is not None:
                        from step01_script_gen.plan_feasibility import source_contains

                        if not source_contains(novel_text, _s(_b.get("source"))):
                            _p.append(_rec("lightweight_beat_invalid", _bp + ".source", "死亡节拍依据须连续取自原文"))
                    for name in map(_s, deaths):
                        if (name not in _chapter_deaths or name in _bound_deaths or _b.get("flashback")
                                or _b.get("timeline") == "flashback" or not _s(_b.get("source"))):
                            _p.append(_rec("lightweight_beat_invalid", _bp + ".fatal_victims",
                                           "死亡须有本拍原文依据，仅在当前时间线为章级名单中的角色绑定一次"))
                        _bound_deaths.add(name)
            _vk = _s(_b.get("voice_kind")) or "none"
            _vk_invalid = _vk not in ("none", "dialogue", "narration")
            if _vk_invalid:
                _p.append(_rec(
                    "lightweight_voice_kind_invalid",
                    _bp + ".voice_kind",
                    "voice_kind 只能是 none/dialogue/narration（现在 %r）；"
                    "内心独白请把 voice_delivery 设为 inner_monologue，voice_kind 设为 narration" % _vk,
                ))
            _vt = _s(_b.get("voice_text"))
            if not _vk_invalid and _vk != "none" and not _vt:
                _p.append(_rec("lightweight_voice_text_missing", _bp + ".voice_text",
                               "有声音的节拍必须给逐字 `voice_text`"))
            if not _vk_invalid and _vk == "none" and _vt:
                _p.append(_rec("lightweight_voice_kind_invalid", _bp + ".voice_kind",
                               "给了 voice_text 却标 voice_kind=none"))
            if _vk == "dialogue" and not _s(_b.get("speaker")):
                _p.append(_rec("lightweight_speaker_missing", _bp + ".speaker",
                               "台词必须给说话人"))
            # S03：`voice_delivery` 是**新字段**。旧缓存/旧回答没有它不伪造（保持可读）；
            # 给了就必须是合法枚举——非法值不能静默退默认。
            _vd = _b.get("voice_delivery")
            if _vd is not None and (
                    not isinstance(_vd, str)
                    or _vd not in ("spoken", "inner_monologue", "narration")):
                _p.append(_rec("lightweight_voice_delivery_invalid",
                               _bp + ".voice_delivery",
                               "voice_delivery 只能是 spoken/inner_monologue/narration"
                               "（现在 %r）" % (_vd,)))
            if _vk != "none" and _vt:
                if _vt in _seen_voice:
                    _p.append(_rec("lightweight_voice_duplicate", _bp + ".voice_text",
                                   "同一句原话已放在 %s，不要放两次" % _seen_voice[_vt]))
                _seen_voice.setdefault(_vt, _bp)
                _tail = _voice_tail_char(_vt)
                if _tail in _TRAILING_CLAUSE_PUNCT:
                    # P1（2026-12-07）：末尾挂逗号/顿号 = 半句截断。这类句子在成片里
                    # 听起来就是没说完（第 1 章 D12 实测），且它不是「太长」问题——
                    # 修法只能是补全到句末标点或重选完整句，故在**规划层**就拒收。
                    _p.append(_rec("lightweight_voice_truncated", _bp + ".voice_text",
                                   "台词/旁白以「%s」结尾，疑似半句截断，须补全至句末标点"
                                   "或重选完整句" % _tail))
            _kinds.append("none" if (_vk_invalid and not _vt) else _vk)
        _beats_per_event.append(_kinds)
    if (_has_death_bindings or require_death_bindings) and _chapter_deaths - _bound_deaths:
        _p.append(_rec("lightweight_beat_invalid", "fatal_victims",
                       "章级死亡名单缺少对应节拍：" + "、".join(sorted(_chapter_deaths - _bound_deaths))))
    _facts = answer.get("facts")
    if not isinstance(_facts, list) or not _facts:
        _p.append(_rec("lightweight_facts_missing", "facts", "`facts` 必须是非空数组"))
        return _p
    for _fi, _f in enumerate(_facts, 1):
        _fp = "facts[%d]" % (_fi - 1)
        if not isinstance(_f, dict) or not _s(_f.get("claim")) or not _s(_f.get("evidence")):
            _p.append(_rec("lightweight_fact_invalid", _fp, "事实缺 claim / evidence"))
            continue
        _e, _b = _f.get("event"), _f.get("beat")
        if (isinstance(_e, bool) or isinstance(_b, bool) or not isinstance(_e, int)
                or not isinstance(_b, int) or not 1 <= _e <= len(_beats_per_event)
                or not 1 <= _b <= len(_beats_per_event[_e - 1])):
            _got_keys = sorted(str(k) for k in _f.keys())
            _p.append(_rec(
                "lightweight_fact_target_invalid",
                _fp + ".beat",
                "事实 %d 缺少或越界顶层整数键 event / beat（从 1 起；当前 event=%r beat=%r，"
                "收到字段=%s；共 %d 个事件）——每条 fact 必须显式给出顶层整数 \"event\" 与 \"beat\""
                "（即使已填 carriers 也须同时给顶层 event/beat）"
                % (_fi, _e, _b, _got_keys, len(_beats_per_event)),
            ))
            continue
        _car = _s(_f.get("carrier"))
        _event_has_voice = any(_bp != "none" for _bp in _beats_per_event[_e - 1])
        _carrier_valid = _car in ("visual", "voice") and not (
            _car == "voice" and _beats_per_event[_e - 1][_b - 1] == "none"
        )
        _evid_txt_pre = _s(_f.get("evidence"))
        _claim_txt_pre = _s(_f.get("claim"))
        if _car not in ("visual", "voice"):
            _p.append(_rec(
                "lightweight_fact_carrier_invalid",
                _fp + ".carrier",
                "carrier 只能是 visual/voice",
                detail={
                    "fact_index": _fi,
                    "event_index": _e,
                    "carrier_valid": False,
                    "missing_quotes": [],
                    "candidate_beat_refs": [],
                    "unmatched_quotes": [],
                    "event_has_voice": _event_has_voice,
                },
            ))
        elif _car == "voice" and _beats_per_event[_e - 1][_b - 1] == "none":
            _p.append(_rec(
                "lightweight_fact_carrier_invalid",
                _fp + ".carrier",
                "事实 %d 声明由声音承载，但事件 %d 第 %d 条节拍没有声音"
                % (_fi, _e, _b),
                detail={
                    "fact_index": _fi,
                    "event_index": _e,
                    "carrier_valid": False,
                    "missing_quotes": [],
                    "candidate_beat_refs": [],
                    "unmatched_quotes": [],
                    "event_has_voice": _event_has_voice,
                },
            ))
        # S13：可选的多承载（有序）；第一项必须与 event/beat 相同（身份不漂移）。
        _cars = _f.get("carriers")
        if _cars is not None:
            if not isinstance(_cars, list) or not _cars:
                _p.append(_rec("lightweight_fact_carriers_invalid", _fp + ".carriers",
                               "carriers 必须是非空数组"))
                continue
            _first = (_cars[0] or {}) if isinstance(_cars[0], dict) else {}
            if (_first.get("event"), _first.get("beat")) != (_e, _b):
                _p.append(_rec("lightweight_fact_carriers_invalid", _fp + ".carriers",
                               "carriers 的第一项必须与事实的 event/beat 相同"))
            for _ci, _c in enumerate(_cars, 1):
                if not isinstance(_c, dict):
                    _p.append(_rec("lightweight_fact_carriers_invalid",
                                   _fp + ".carriers[%d]" % (_ci - 1), "承载项必须是对象"))
                    continue
                _ce, _cb = _c.get("event"), _c.get("beat")
                if (isinstance(_ce, bool) or isinstance(_cb, bool)
                        or not isinstance(_ce, int) or not isinstance(_cb, int)
                        or not 1 <= _ce <= len(_beats_per_event)
                        or not 1 <= _cb <= len(_beats_per_event[_ce - 1])):
                    _p.append(_rec("lightweight_fact_carriers_invalid",
                                   _fp + ".carriers[%d]" % (_ci - 1),
                                   "承载项指向的事件/节拍不存在"))
                elif _car == "voice" and _beats_per_event[_ce - 1][_cb - 1] == "none":
                    _p.append(_rec("lightweight_fact_carriers_invalid",
                                   _fp + ".carriers[%d]" % (_ci - 1),
                                   "承载项节拍没有声音"))
        # R9.2-P0-4: Do NOT mask missing quotes/voice coverage when carrier is missing/invalid.
        _should_check_voice_coverage = (
            (_car == "voice" and _beats_per_event[_e - 1][_b - 1] != "none")
            or (not _carrier_valid and bool(_extract_evidence_quotes(_evid_txt_pre)))
        )
        if _should_check_voice_coverage:
            import re
            from step01_script_gen.plan_feasibility import (
                CARRIER_RUN,
                shares_run,
                shares_terms,
            )
            _pair_list = [(_e, _b)]
            if isinstance(_cars, list):
                for _c in _cars:
                    if isinstance(_c, dict):
                        _ce, _cb = _c.get("event"), _c.get("beat")
                        if (not isinstance(_ce, bool) and not isinstance(_cb, bool)
                                and isinstance(_ce, int) and isinstance(_cb, int)
                                and 1 <= _ce <= len(_beats_per_event)
                                and 1 <= _cb <= len(_beats_per_event[_ce - 1])
                                and (_ce, _cb) not in _pair_list):
                            _pair_list.append((_ce, _cb))
            _vtexts = [
                _s(_events[_pe - 1]["beats"][_pb - 1].get("voice_text"))
                for _pe, _pb in _pair_list
                if _beats_per_event[_pe - 1][_pb - 1] != "none"
            ]
            _combined_voice = " ".join(vt for vt in _vtexts if vt)
            _claim_txt = _claim_txt_pre
            _evid_txt = _evid_txt_pre
            _clean_evid = "".join(ch for ch in _evid_txt if ch.isalnum())
            _clean_voice = "".join(ch for ch in _combined_voice if ch.isalnum())
            _bound_kinds = {
                _beats_per_event[_pe - 1][_pb - 1]
                for _pe, _pb in _pair_list
                if _beats_per_event[_pe - 1][_pb - 1] != "none"
            }
            from step01_script_gen.plan_feasibility_parts.evidence_diag import (
                is_complete_short_dialogue_quote,
            )
            _evidence_in_voice = (
                (len(_clean_evid) >= 2 and _clean_evid == _clean_voice)
                or (
                    "dialogue" in _bound_kinds
                    and is_complete_short_dialogue_quote(_combined_voice, _evid_txt)
                )
            )
            if _combined_voice and not (
                    _evidence_in_voice
                    or shares_terms(_claim_txt, _combined_voice, 2)
                    or shares_terms(_evid_txt, _combined_voice, 2)):
                _all_q = _extract_evidence_quotes(_evid_txt)
                _cand_refs: list[dict] = []
                _unmatched: list[str] = []
                for q in _all_q:
                    qc = re.sub(r"[\W_]+", "", q)
                    sibs = [
                        _bi2 for _bi2, _b2 in enumerate(_events[_e - 1].get("beats") or [], 1)
                        if _bi2 != _b and isinstance(_b2, dict) and _s(_b2.get("voice_text"))
                        and (
                            shares_run(q, _s(_b2.get("voice_text")), CARRIER_RUN)
                            if len(qc) >= CARRIER_RUN
                            else _short_quote_covered(q, [_s(_b2.get("voice_text"))], _claim_txt)
                        )
                    ]
                    if sibs:
                        for sb in sibs:
                            ref = {"event": _e, "beat": sb}
                            if ref not in _cand_refs:
                                _cand_refs.append(ref)
                    else:
                        if q not in _unmatched:
                            _unmatched.append(q)
                _missing_q_dedup = list(dict.fromkeys(_all_q))
                _q_suffix = (
                    "（缺失引文：%s）" % "、".join(f"「{q[:30]}」" for q in _missing_q_dedup)
                    if _missing_q_dedup else ""
                )
                _p.append(_rec(
                    "lightweight_fact_voice_uncovered",
                    _fp + ".carrier",
                    "事实 %d 声明由声音承载；绑定节拍的 voice_text 需要完整承载 claim 与 evidence 对应的原话。"
                    "当原文涉及「前置语句（提醒、提问、警告、威胁、条件或指令）+ 回应/结果」的因果对话时，"
                    "将前置句与回应句一并写入节拍 voice_text 并通过 carriers 完整绑定%s"
                    % (_fi, _q_suffix),
                    detail={
                        "fact_index": _fi,
                        "event_index": _e,
                        "carrier_valid": _carrier_valid,
                        "missing_quotes": _missing_q_dedup,
                        "candidate_beat_refs": _cand_refs,
                        "unmatched_quotes": _unmatched,
                        "event_has_voice": _event_has_voice,
                    },
                ))
            elif (_combined_voice or not _carrier_valid) and _evid_txt:
                _quotes = _extract_evidence_quotes(_evid_txt)
                if len(_quotes) >= 2:
                    _claim_clean = re.sub(r"[\W_]+", "", _claim_txt)
                    _missing_quotes: list[str] = []
                    for q in _quotes:
                        qc = re.sub(r"[\W_]+", "", q)
                        if len(qc) >= CARRIER_RUN:
                            if not shares_run(q, _combined_voice, CARRIER_RUN):
                                if q not in _missing_quotes:
                                    _missing_quotes.append(q)
                        elif _short_quote_required(q, _claim_txt, _claim_clean):
                            if not _short_quote_covered(q, _vtexts, _claim_txt):
                                if q not in _missing_quotes:
                                    _missing_quotes.append(q)
                    if _missing_quotes:
                        _cand_refs = []
                        _cand_beat_nums: list[int] = []
                        _unmatched = []
                        for _mq in _missing_quotes:
                            _mq_clean = re.sub(r"[\W_]+", "", _mq)
                            _sibs = [
                                _bi2 for _bi2, _b2 in enumerate(
                                    _events[_e - 1].get("beats") or [], 1)
                                if _bi2 != _b and isinstance(_b2, dict)
                                and _s(_b2.get("voice_text"))
                                and (
                                    shares_run(_mq, _s(_b2.get("voice_text")), CARRIER_RUN)
                                    if len(_mq_clean) >= CARRIER_RUN
                                    else _short_quote_covered(_mq, [_s(_b2.get("voice_text"))], _claim_txt)
                                )
                            ]
                            if _sibs:
                                for _sb in _sibs:
                                    _ref = {"event": _e, "beat": _sb}
                                    if _ref not in _cand_refs:
                                        _cand_refs.append(_ref)
                                    if _sb not in _cand_beat_nums:
                                        _cand_beat_nums.append(_sb)
                            else:
                                _unmatched.append(_mq)
                        _quoted_list = "、".join(f"「{mq[:30]}」" for mq in _missing_quotes)
                        from step01_script_gen.plan_feasibility_parts.voice_represent import (
                            is_unrepresentable_voice_text,
                            pure_visual_fallback_allowed,
                        )
                        from step01_script_gen.timecode import active_shot_cap
                        _unrep_quotes = [
                            mq for mq in _missing_quotes
                            if is_unrepresentable_voice_text(mq)[0]
                        ]
                        _unrep_set = set(_unrep_quotes)
                        _rep_missing = [
                            mq for mq in _missing_quotes if mq not in _unrep_set
                        ]
                        _rep_unmatched = [
                            mq for mq in _unmatched if mq not in _unrep_set
                        ]
                        _unrep_unmatched = [
                            mq for mq in _unmatched if mq in _unrep_set
                        ]
                        if _cand_beat_nums and not _unmatched:
                            _carriers_hint = (
                                "；同事件 %d 第 %s 条节拍的有声台词已含上述引文，请用 `carriers` "
                                "列出全部承载节拍（第一项与顶层 event/beat 一致）："
                                '[{"event": %d, "beat": %d}%s]'
                                % (_e, "、".join(str(x) for x in _cand_beat_nums),
                                   _e, _b,
                                   "".join(', {"event": %d, "beat": %d}' % (_e, _b2)
                                           for _b2 in _cand_beat_nums)))
                        elif _cand_beat_nums and _rep_unmatched:
                            _carriers_hint = (
                                "；同事件 %d 第 %s 条节拍含部分引文，但仍缺可表示引文 %s，"
                                "请仅在 voice_text 中补写可表示的缺失引文并通过 "
                                "`carriers` 列出全部承载节拍"
                                % (_e, "、".join(str(x) for x in _cand_beat_nums),
                                   "、".join(f"「{uq[:30]}」" for uq in _rep_unmatched)))
                        elif _cand_beat_nums and _rep_missing:
                            _carriers_hint = (
                                "；同事件 %d 第 %s 条节拍已有可表示的引文，请用 `carriers` "
                                "列出全部承载节拍（第一项与顶层 event/beat 一致）："
                                '[{"event": %d, "beat": %d}%s]'
                                % (_e, "、".join(str(x) for x in _cand_beat_nums),
                                   _e, _b,
                                   "".join(', {"event": %d, "beat": %d}' % (_e, _b2)
                                           for _b2 in _cand_beat_nums)))
                        elif _rep_missing and _unrep_quotes:
                            _rep_write_list = "、".join(
                                f"「{uq[:30]}」" for uq in (_rep_unmatched or _rep_missing))
                            _carriers_hint = (
                                "；请仅在 voice_text 中补写可表示的缺失引文 %s 及其前置语句"
                                "（提醒、提问、警告、威胁、条件或指令）与回应/结果句，"
                                "并通过 `carriers` 列出全部承载节拍"
                                "（第一项与顶层 event/beat 一致）" % _rep_write_list
                            )
                        else:
                            if _unrep_quotes:
                                _carriers_hint = ""
                            else:
                                _carriers_hint = (
                                    "；请将缺失引文中的前置语句（提醒、提问、警告、威胁、条件或指令）"
                                    "与回应/结果句完整写入对应节拍 voice_text，并通过 `carriers` 列出"
                                    "全部承载节拍（第一项与顶层 event/beat 一致）")
                        if _unrep_quotes:
                            _unrep_cap = float(active_shot_cap())
                            _unrep_list = "、".join(
                                f"「{mq[:30]}」" for mq in _unrep_quotes)
                            if pure_visual_fallback_allowed([_claim_txt]):
                                _unrep_tail = (
                                    '请将该事实改为 carrier="visual"，或拆分事实并在声载体事实的 '
                                    "evidence 中仅保留 ≤%.0fs 的可完整念出引文" % _unrep_cap
                                )
                            else:
                                _unrep_tail = (
                                    "请保留声载体（勿改为纯画面），拆分事实并在声载体事实的 "
                                    "evidence 中仅保留 ≤%.0fs 的可完整念出引文" % _unrep_cap
                                )
                            _unrep_note = (
                                "注意：缺失引文 %s 单句估时超 %.0fs 且句内无句末标点，"
                                "不可完整写入单条 voice_text（会触发不可单镜表示）——请勿强塞进声音，"
                                "%s"
                                % (_unrep_list, _unrep_cap, _unrep_tail)
                            )
                            if _carriers_hint:
                                _carriers_hint = _carriers_hint + "；" + _unrep_note
                            else:
                                _carriers_hint = "；" + _unrep_note
                        _p.append(_rec(
                            "lightweight_fact_voice_uncovered",
                            _fp + ".carrier",
                            "事实 %d 的原文证据包含多句独立引文，但绑定声音遗漏 %s%s"
                            % (_fi, _quoted_list, _carriers_hint),
                            detail={
                                "fact_index": _fi,
                                "event_index": _e,
                                "carrier_valid": _carrier_valid,
                                "missing_quotes": list(_missing_quotes),
                                "candidate_beat_refs": _cand_refs,
                                "unmatched_quotes": _unmatched,
                                "event_has_voice": _event_has_voice,
                            },
                        ))
                elif len(_quotes) == 1:
                    _q0 = _quotes[0].strip()
                    _outcome_re = re.compile(
                        r"(?:答应|同意|确认|应允|允诺|画押|成交|达成|点头|肯定|答复|回复|条件|最终|决定|承诺|保证)"
                    )
                    _all_questions = bool(_vtexts) and all(
                        _s(vt).rstrip("”」\"' ").endswith(("？", "?"))
                        for vt in _vtexts if _s(vt)
                    )
                    if _q0.endswith(("？", "?")) and _all_questions and _outcome_re.search(_claim_txt):
                        _p.append(_rec(
                            "lightweight_fact_voice_uncovered",
                            _fp + ".carrier",
                            "事实 %d 的主张包含结果或答复，但绑定声音仅含问句「%s」，缺少对应答复；"
                            "请将原文答复一并写入节拍 voice_text 并通过 `carriers` 列出全部承载节拍"
                            % (_fi, _q0[:30]),
                            detail={
                                "fact_index": _fi,
                                "event_index": _e,
                                "carrier_valid": _carrier_valid,
                                "missing_quotes": [_q0],
                                "candidate_beat_refs": [],
                                "unmatched_quotes": [_q0],
                                "event_has_voice": _event_has_voice,
                            },
                        ))
    if known_characters:
        _allowed = {str(n).strip() for n in known_characters if str(n).strip()}
        for _k, _forms in (character_address_forms or {}).items():
            if str(_k).strip():
                _allowed.add(str(_k).strip())
            for _fm in (_forms or []):
                if isinstance(_fm, dict):
                    _tm = str(_fm.get("term") or "").strip()
                    if _tm:
                        _allowed.add(_tm)
        _idents = []
        for _n in known_characters:
            _sn = str(_n).strip()
            if len(_sn) >= 3 and _sn not in _idents:
                _idents.append(_sn)
        _typo_candidates: list[tuple[str, str]] = []
        _raw_chars = answer.get("characters")
        if isinstance(_raw_chars, list):
            for _ch in _raw_chars:
                _cn = _s(_ch)
                if _cn:
                    _typo_candidates.append(("characters", _cn))
        for _ei, _ev in enumerate(_events, 1):
            if not isinstance(_ev, dict):
                continue
            for _bi, _b in enumerate(_ev.get("beats") or [], 1):
                if not isinstance(_b, dict):
                    continue
                _sp = _s(_b.get("speaker"))
                if _sp:
                    _typo_candidates.append((f"events[{_ei - 1}].beats[{_bi - 1}].speaker", _sp))
        for _tpath, _tname in _typo_candidates:
            if _tname in _allowed:
                continue
            _matches = [
                _id for _id in _idents
                if len(_id) == len(_tname) and sum(a != b for a, b in zip(_id, _tname)) == 1
            ]
            if len(_matches) == 1:
                _matched_ident = _matches[0]
                _p.append(_rec(
                    "lightweight_character_typo_drift",
                    _tpath,
                    f"「{_tname}」不在本章权威名册中，疑似「{_matched_ident}」的同音/错字漂移，"
                    f"请逐字使用规范名「{_matched_ident}」",
                ))
    return _p


_ZH_DIGITS = "零一二三四五六七八九"
_ZH_DIGIT_VAL = {ch: i for i, ch in enumerate(_ZH_DIGITS)}
_ZH_DIGIT_VAL["两"] = 2
_ZH_UNIT_VAL = {"十": 10, "百": 100, "千": 1000}
_NUM_UNIT_PAT = (
    r"(\d+|两(?=[十百千])[零一二三四五六七八九十百千]*|[零一二三四五六七八九十百千]+)"
    r"\s*([岁年天日月个名人文两贯尺里斤斗石条次句段件批艘台])?"
)
_NUM_UNIT_RE = re.compile(_NUM_UNIT_PAT)
_PURE_NUM_UNIT_RE = re.compile(rf"^{_NUM_UNIT_PAT}$")
_TEMPORAL_PREFIX_RE = re.compile(
    r"^(?:今年|如今|现在|当下|已经|已|刚好|正好|快|刚|才|虚岁|周岁|满|了|在|年|岁|\s)*$"
)


def _zh_to_int(text: str) -> int | None:
    if not text or not all(ch in _ZH_DIGIT_VAL or ch in _ZH_UNIT_VAL for ch in text):
        return None
    if text in _ZH_DIGIT_VAL:
        return _ZH_DIGIT_VAL[text]
    total, cur = 0, 0
    for ch in text:
        if ch in _ZH_DIGIT_VAL:
            cur = _ZH_DIGIT_VAL[ch]
        else:
            u = _ZH_UNIT_VAL[ch]
            total += (cur if cur else 1) * u
            cur = 0
    return total + cur


def _parse_pure_num_unit(text: str) -> tuple[int, str] | None:
    qc = re.sub(r"[\W_]+", "", str(text or ""))
    m = _PURE_NUM_UNIT_RE.fullmatch(qc)
    if not m:
        return None
    raw_num, unit = m.group(1), m.group(2) or ""
    val = int(raw_num) if raw_num.isdigit() else _zh_to_int(raw_num)
    return (val, unit) if val is not None else None


def _extract_num_units_with_spans(text: str) -> list[tuple[int, str, int]]:
    out: list[tuple[int, str, int]] = []
    for m in _NUM_UNIT_RE.finditer(str(text or "")):
        raw_num, unit = m.group(1), m.group(2) or ""
        val = int(raw_num) if raw_num.isdigit() else _zh_to_int(raw_num)
        if val is not None:
            out.append((val, unit, m.start()))
    return out


def _short_quote_required(q_txt: str, claim_txt: str, claim_clean: str) -> bool:
    qc = re.sub(r"[\W_]+", "", q_txt)
    if not (2 <= len(qc) < 6):
        return False
    if q_txt.strip().endswith(("？", "?", "吗", "么", "呢")):
        return False
    q_num = _parse_pure_num_unit(q_txt)
    if q_num is not None:
        t_val, t_unit = q_num
        return any(
            p_val == t_val and (not t_unit or t_unit == p_unit)
            for p_val, p_unit, _pos in _extract_num_units_with_spans(claim_txt)
        )
    return qc in claim_clean


def _strip_own_subject_prefix(prefix: str, claim_txt: str) -> str:
    """剥离句首本人代词或已在 claim 中出现的主体名，剩余部分仅允许时态/程度副词."""
    s = re.sub(r"^[\W_]+", "", prefix)
    if s.startswith(("我", "他", "她")):
        s = s[1:]
    else:
        for k in (4, 3, 2):
            if len(s) >= k and s[:k] in claim_txt and all("\u4e00" <= ch <= "\u9fff" for ch in s[:k]):
                s = s[k:]
                break
    return s


def _short_quote_covered(q_txt: str, vtexts: list[str], claim_txt: str) -> bool:
    qc = re.sub(r"[\W_]+", "", q_txt)
    q_num = _parse_pure_num_unit(q_txt)
    if q_num is not None:
        t_val, t_unit = q_num
        for vt in vtexts:
            for clause in re.split(r"[，。；：、！？,.;:!?]+", str(vt or "")):
                for p_val, p_unit, pos in _extract_num_units_with_spans(clause):
                    if p_val != t_val or (t_unit and t_unit != p_unit):
                        continue
                    rem = _strip_own_subject_prefix(clause[:pos], claim_txt)
                    if _TEMPORAL_PREFIX_RE.fullmatch(rem):
                        return True
        return False
    pat = re.compile(rf"{re.escape(qc)}(?=$|[^\u4e00-\u9fff])")
    return any(pat.search(str(vt or "")) for vt in vtexts)


def _has_outer_wrapper_quotes(s: str) -> bool:
    """判断首尾引号是否真正包裹整段 `s`，避免把多个独立引文误当外层包装剥离."""
    if len(s) < 2:
        return False
    if s[0] == "“" and s[-1] == "”":
        depth = 0
        for idx, ch in enumerate(s):
            if ch == "“":
                depth += 1
            elif ch == "”":
                depth -= 1
                if depth == 0:
                    return idx == len(s) - 1
        return False
    if s[0] == '"' and s[-1] == '"':
        # 仅当内部至少有中文成对引号包裹（无裸双引号提前闭合）时才视作外层双引号
        inner = s[1:-1]
        return '"' not in inner and ("“" in inner or "”" in inner)
    return False


def _extract_evidence_quotes(evid: str) -> list[str]:
    """从 evidence 中提取成对引号内的独立引文（统一复用 evidence_diag.parse_evidence_quotes）."""
    from step01_script_gen.plan_feasibility_parts.evidence_diag import parse_evidence_quotes

    s = str(evid or "").strip()
    stripped_outer = False
    if _has_outer_wrapper_quotes(s):
        s = s[1:-1].strip()
        stripped_outer = True
    quotes: list[str] = []
    if stripped_outer:
        lead_m = re.match(r"^\s*([^“”\"]+?[。！？…])", s)
        if lead_m:
            lead = lead_m.group(1).strip()
            if len(lead) >= 4 and not re.search(r"(?:道|说|问|答|叫|喊|喝|笑|叹|嘱|咐)[:：]$", lead):
                quotes.append(lead)
    for sp in parse_evidence_quotes(s, min_norm_len=2):
        if sp["closed"] and sp["text"] not in quotes:
            quotes.append(sp["text"])
    return quotes


def build_view(answer) -> dict:
    """已过 `answer_problems` 的回答 → 旧模式可编辑视图（编号/引用由代码生成）."""
    from shared import presentation_contract as pc
    _events = [_s(e.get("summary")) for e in answer["events"]]
    _beats, _dlg, _nar, _beat_voice = [], [], [], {}
    _pos = {}
    _fatal_refs = {}
    for _ei, _ev in enumerate(answer["events"], 1):
        for _bi, _b in enumerate(_ev["beats"], 1):
            _uid = "b%02d" % (len(_beats) + 1)
            _pos[(_ei, _bi)] = _uid
            for name in _b.get("fatal_victims") or []:
                _fatal_refs[_s(name)] = _uid
            _vk = _s(_b.get("voice_kind")) or "none"
            _vt = _s(_b.get("voice_text"))
            if _vk == "dialogue":
                _vu = "d%02d" % (len(_dlg) + 1)
                _dlg.append({"uid": _vu, "text": _vt, "source": {"text": _vt}})
                _ref = {"kind": pc.KIND_DIALOGUE, "uid": _vu}
            elif _vk == "narration":
                _vu = "n%02d" % (len(_nar) + 1)
                _unit = {"uid": _vu, "text": _vt, "source": {"text": _vt}}
                _speaker = _s(_b.get("speaker"))
                if _b.get("voice_delivery") == "inner_monologue" and _speaker:
                    _unit["voice_role"] = _speaker
                _nar.append(_unit)
                _ref = {"kind": pc.KIND_NARRATION, "uid": _vu}
            else:
                _ref = {"kind": pc.KIND_VISUAL, "uid": _uid}
            _beat_voice[_uid] = _ref
            _beats.append({"uid": _uid, "text": _s(_b.get("text")),
                           "event_uids": [_events[_ei - 1]],
                           "purpose": _s(_b.get("purpose")),
                           "evidence": _s(_b.get("source")), "source": {},
                           "voice_ref": _ref})
    _frozen, _binds = [], []
    _capacity = 1
    for _fi, _f in enumerate(answer["facts"], 1):
        _fu = "f%02d" % _fi
        _frozen.append({"uid": _fu, "claim": _s(_f.get("claim")),
                        "evidence": _s(_f.get("evidence"))})
        _targets = _f.get("carriers") or [{"event": _f["event"], "beat": _f["beat"]}]
        _refs = []
        for _t in _targets:
            _bu = _pos[(int(_t["event"]), int(_t["beat"]))]
            _refs.append(_beat_voice[_bu] if _s(_f.get("carrier")) == "voice"
                         else {"kind": pc.KIND_VISUAL, "uid": _bu})
        _capacity = max(_capacity, len(_refs))
        _binds.append({"fact_uid": _fu, "carriers": _refs})
    _chain = "→".join(
        "%s（%s）" % (_events[_ei - 1], "、".join(
            "B%d" % int(_pos[(_ei, _bi)][1:])
            for _bi in range(1, len(answer["events"][_ei - 1]["beats"]) + 1)))
        for _ei in range(1, len(_events) + 1))
    _basis = {
        "fact_uids": [f["uid"] for f in _frozen],
        "climax": _s(answer.get("climax")),
        "causal_chain": [_chain],
        "characters": [_s(x) for x in (answer.get("characters") or []) if _s(x)],
        "emotional_arc": _s(answer.get("emotional_arc")),
        "end_hook": _s(answer.get("end_hook")),
        "key_scenes": list(_events),
        "omittable": _omittable_items(answer.get("omittable")),
    }
    if _fatal_refs:
        _basis["fatal_beat_refs"] = _fatal_refs
    if answer.get("source_splits"):
        _basis["source_splits"] = copy.deepcopy(answer["source_splits"])
        _by_claim = {}
        for _f in _frozen:
            _by_claim.setdefault(_f["claim"], _f["uid"])
        for _sp in _basis["source_splits"]:
            _sp["child_uids"] = [_by_claim[c["claim"]] for c in _sp["children"]
                                 if c["claim"] in _by_claim]
        if answer.get("source_preservation"):
            _basis["source_preservation"] = copy.deepcopy(answer["source_preservation"])
    _view = {"schema": pc.PRESENTATION_SCHEMA, "mode": pc.MODE_LEGACY,
             "event_binding": "declared", "frozen_facts": _frozen, "frozen_events": _events,
             "beats": _beats, "dialogue_units": _dlg, "narration_units": _nar,
             "screen_cards": [], "fact_bindings": _binds,
             "hook_bindings": {"spoken_uids": [], "carriers": []},
             "evidence_updates": [], "plan_basis": _basis}
    if _capacity > 1:
        _view["carrier_capacity"] = _capacity
    return _view


#: `voice_delivery` 的默认值：对白默认说出口、旁白默认叙述旁白。
#: `inner_monologue` **必须由本计划显式声明**（下游不推断、不降级）。
VOICE_DELIVERY_DEFAULTS = {"dialogue": "spoken", "narration": "narration"}


def _answer_deliveries(answer) -> dict:
    """回答里逐声音声明的语义 → `{(kind, echo_text): voice_delivery}`（旧格式空表）."""
    out: dict = {}
    for _ev in answer.get("events") or []:
        if not isinstance(_ev, dict):
            continue
        for _b in _ev.get("beats") or []:
            if not isinstance(_b, dict):
                continue
            _vk = _s(_b.get("voice_kind"))
            kind = {"dialogue": "dialogue", "narration": "narration"}.get(_vk)
            text = _s(_b.get("voice_text"))
            delivery = _b.get("voice_delivery")
            if not kind or not text or delivery is None:
                continue
            out[(kind, text)] = delivery
    return out


def _speech_deliveries(plan, answer) -> tuple:
    """逐声音语义 → `(deliveries, unit_uids, problems)`（S03 计划契约块）.

    与 `plan_feasibility.plan_voice_entries(plan)` 按 **(kind, 精确 echo_text 相等)**
    唯一匹配——编号由代码派生，不按文本相似度猜关系。匹配不上（0 条或多条）⇒ 计划
    问题（fail-closed）：声音单元的身份无法定位，**不能**静默退默认、也不能把语义
    挂到另一条声音上。

    回答里完全没有 `voice_delivery`（旧缓存/旧回答）⇒ 返回空表，计划不凭空产生
    `speech` 契约块（旧稿保持旧消费）。
    """
    declared = _answer_deliveries(answer)
    if not declared:
        return {}, {}, []
    from step01_script_gen.plan_feasibility import plan_voice_entries
    index: dict = {}
    for _e in plan_voice_entries(plan):
        index.setdefault((str(_e.get("kind") or ""),
                          str(_e.get("text") or "")), []).append(_e)
    deliveries: dict = {}
    uids: dict = {}
    problems: list = []
    for _unit in plan.get("voice_units") or []:
        if not isinstance(_unit, dict):
            continue
        kind = ("dialogue" if _unit.get("source_kind") == "novel_speech"
                else "narration")
        text = str(_unit.get("echo_text") or "")
        delivery = declared.get((kind, text))
        if delivery is None:
            continue
        hits = index.get((kind, text)) or []
        if len(hits) != 1:
            _default = VOICE_DELIVERY_DEFAULTS[kind]
            problems.append(_rec(
                "lightweight_voice_delivery_unmatched", "",
                "声音 %r（%s）在计划里找不到唯一对应条目（匹配 %d 条）：voice_delivery=%r%s"
                % (text[:20], kind, len(hits), delivery,
                   "" if delivery == _default else
                   "；该语义不是默认值（%s），不能静默退默认" % _default)))
            continue
        _ref = str(hits[0].get("id") or "")
        if not _ref:
            problems.append(_rec(
                "lightweight_voice_delivery_unmatched", "",
                "声音 %r（%s）匹配到的计划条目没有声音编号（%r）"
                % (text[:20], kind, hits[0].get("id"))))
            continue
        deliveries[_ref] = delivery
        uids[_ref] = str(_unit.get("unit_uid") or "")
    return deliveries, uids, problems


def evaluate_lightweight_candidate(
    answer: dict | None,
    novel_text: str,
    *,
    scope_ids=None,
    budget_max: float | None = None,
    known_characters=None,
    character_address_forms=None,
) -> dict:
    """R10.10-V-B1 (V1): separate hard structural errors from read-only content/budget diagnostics.

    Never mutates `answer`. `diagnostic_plan` is strictly read-only (`_diagnostic_only=True`,
    `_freeze_forbidden=True`) and MUST NEVER be cached, frozen, or handed to V2 Author.
    The sole authority for freezing remains `official_plan` with zero problems.
    """
    from shared import presentation_contract as pc
    from shared.fact_metadata import LEGACY_ACCEPTANCE_FIELD, LIGHTWEIGHT_ACCEPTANCE_VERSION
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen.outline import plan_acceptance_problems

    schema_issues: list[str] = []
    skipped_checks: list[str] = []
    content_problems: list[dict] = []
    voice_budget_problems: list[dict] = []
    voice_ctx = None

    if not isinstance(answer, dict):
        return {
            "official_plan": None,
            "diagnostic_plan": None,
            "structure_problems": [_rec("response_not_json", "", "回答不是可解析的 JSON 对象")],
            "content_problems": [],
            "voice_budget_problems": [],
            "voice_ctx": None,
            "schema_issues": [],
            "skipped_checks": ["plan_from_view", "plan_acceptance_problems", "voice_budget"],
            "can_freeze": False,
        }

    _facts_max = LIGHTWEIGHT_SCHEMA["schema"]["properties"]["facts"].get("maxItems")
    if (
        isinstance(answer.get("facts"), list)
        and isinstance(_facts_max, int)
        and len(answer["facts"]) > _facts_max
    ):
        schema_issues.append(f"facts_exceeds_maxItems({len(answer['facts'])}>{_facts_max})")

    official_plan, compile_probs, structure_problems = _compile_plan_answer(
        answer,
        novel_text,
        known_characters=known_characters,
        character_address_forms=character_address_forms,
    )
    if official_plan is not None:
        content_problems = list(
            plan_acceptance_problems(official_plan, novel_text, budget_max=budget_max) or []
        )
        diag_plan = None
    else:
        diag_plan = None
        try:
            _view = build_view(copy.deepcopy(answer))
            _raw_diag = pc.plan_from_view(_view)
            if isinstance(_raw_diag, dict):
                diag_plan = {
                    **_raw_diag,
                    LEGACY_ACCEPTANCE_FIELD: LIGHTWEIGHT_ACCEPTANCE_VERSION,
                    "lightweight_plan": {
                        "contract_version": CONTRACT_VERSION,
                        "novel_digest": _novel_digest(novel_text),
                        "content_verification": "not_run",
                    },
                    "_diagnostic_only": True,
                    "_freeze_forbidden": True,
                }
        except Exception:  # noqa: BLE001 - best-effort read-only diagnostic projection
            skipped_checks.append("plan_from_view")
        if diag_plan is not None:
            try:
                content_problems = list(
                    plan_acceptance_problems(diag_plan, novel_text, budget_max=budget_max) or []
                )
            except Exception:  # noqa: BLE001 - do not crash diagnostic pass
                skipped_checks.append("plan_acceptance_problems")
        else:
            skipped_checks.append("plan_acceptance_problems")

    try:
        voice_ctx = vr.prepare(answer, novel_text, scope_ids, budget_max=budget_max)
        if voice_ctx:
            voice_budget_problems.append(
                _rec("lightweight_voice_budget", "events", _over_limits(voice_ctx, budget_max=budget_max))
            )
    except Exception:  # noqa: BLE001 - voice check failure recorded as skipped
        skipped_checks.append("voice_budget")

    can_freeze = bool(
        official_plan is not None
        and not structure_problems
        and not compile_probs
        and not content_problems
        and not voice_budget_problems
    )
    return {
        "official_plan": official_plan,
        "diagnostic_plan": diag_plan,
        "structure_problems": list(structure_problems or []),
        "content_problems": content_problems,
        "voice_budget_problems": voice_budget_problems,
        "voice_ctx": voice_ctx,
        "schema_issues": schema_issues,
        "skipped_checks": skipped_checks,
        "can_freeze": can_freeze,
    }


def _compile_plan_answer(
    answer,
    novel_text: str,
    *,
    known_characters=None,
    character_address_forms=None,
    require_death_bindings=False,
) -> tuple:
    """编译回答，只做一次结构校验；返回 `(plan, problems, structural_problems)`.

    `structural_problems` 非空表示回答形状/引用不合法，调用方应跳过后续准备步骤；
    其余编译失败的结构/投影问题仍只在 `problems`，彼此不混同。
    """
    from shared import presentation_contract as pc
    from shared.fact_metadata import LEGACY_ACCEPTANCE_FIELD, LIGHTWEIGHT_ACCEPTANCE_VERSION
    from step01_script_gen.plan_coherence import mark_plan
    _p = answer_problems(
        answer,
        known_characters=known_characters,
        character_address_forms=character_address_forms,
        require_death_bindings=require_death_bindings,
        novel_text=novel_text,
    )
    if _p:
        return None, _p, _p
    _view = build_view(answer)
    try:
        _plan = pc.plan_from_view(_view)
    except pc.PresentationContractError as _exc:
        return None, [_rec(str((x or {}).get("code") or "lightweight_view_invalid"),
                           str((x or {}).get("path") or ""),
                           str((x or {}).get("reason") or "视图投影失败"))
                      for x in (_exc.problems or [])] or [
            _rec("lightweight_view_invalid", "", "视图投影失败")], []
    _speakers = {}
    for _ev in answer["events"]:
        for _b in _ev["beats"]:
            if (_s(_b.get("voice_kind")) or "none") != "none":
                _speakers[_s(_b.get("voice_text"))] = _s(_b.get("speaker"))
    _plan = dict(_plan)
    _raw_fvs = answer.get("fatal_victims")
    if isinstance(_raw_fvs, list):
        _fvs = list(dict.fromkeys(_s(x) for x in _raw_fvs if _s(x)))
        if _fvs:
            _plan["fatal_victims"] = _fvs
    _strip_retired_verification(_plan)  # Phase 2：不再携带旧核验记录
    _plan[LEGACY_ACCEPTANCE_FIELD] = LIGHTWEIGHT_ACCEPTANCE_VERSION
    #: 声音单位的**声明**（说话人来自模型回答，不是核验结论；无 verdict / verified）
    _plan["voice_units"] = (
        [{"unit_uid": u["uid"], "source_kind": "novel_speech",
          "speaker": _speakers.get(u["text"], ""), "echo_text": u["text"],
          "declared_by": "lightweight_outline"} for u in _view["dialogue_units"]]
        + [{"unit_uid": u["uid"], "source_kind": "novel_narration",
            "speaker": u.get("voice_role", ""), "echo_text": u["text"],
            "declared_by": "lightweight_outline"}
           for u in _view["narration_units"]])
    _plan["lightweight_plan"] = {"contract_version": CONTRACT_VERSION,
                                 "novel_digest": _novel_digest(novel_text),
                                 "content_verification": "not_run"}
    # S03：逐声音语义写进计划契约块（`speech_execution.v1`）。旧回答没有
    # `voice_delivery` ⇒ `_speech_deliveries` 返回空表，计划不凭空产生新字段。
    _deliveries, _unit_uids, _delivery_problems = _speech_deliveries(_plan, answer)
    if _delivery_problems:
        return None, _delivery_problems, []
    if _deliveries:
        from shared.speech_execution import write_plan_deliveries
        write_plan_deliveries(_plan, _deliveries, unit_uids=_unit_uids)
    _plan = mark_plan(_plan)
    from step01_script_gen.plan_feasibility import evaluate_plan
    try:
        _rep = evaluate_plan(_plan, novel_text=novel_text)
        _plan["time_budget"] = "台词约%.0f秒，旁白约%.0f秒（代码按语速估算）" % (
            float(_rep.get("dialogue_sec") or 0), float(_rep.get("narration_sec") or 0))
    except Exception:                                                # noqa: BLE001
        _plan["time_budget"] = ""
    from step01_script_gen.outline import _validate_outline
    _orig_dialogue = list(_plan.get("dialogue_lines") or [])
    _ok = _validate_outline(copy.deepcopy(_plan), novel_text)
    if not _ok:
        from step01_script_gen.outline import outline_structure_problems
        return None, (outline_structure_problems(_plan)
                      or [_rec("lightweight_outline_invalid", "",
                               "计划未通过结构净化（台词逐字或字段形状）")]), []
    _kept_dialogue = set(_ok.get("dialogue_lines") or [])
    if len(_kept_dialogue) < len(_orig_dialogue):
        _dropped_probs = []
        _orig_beats = _plan.get("shot_beats") or []
        for _di, _dline in enumerate(_orig_dialogue, 1):
            if _dline in _kept_dialogue:
                continue
            _tag_re = re.compile(rf"｜载体：台词{_di}(?=$|[｜\s])")
            _hit_beats = [
                f"B{_bi}" for _bi, _bt in enumerate(_orig_beats, 1)
                if _tag_re.search(str(_bt or ""))
            ]
            _who = "、".join(_hit_beats) if _hit_beats else f"台词{_di}"
            _dropped_probs.append(_rec(
                "lightweight_voice_not_in_novel",
                f"dialogue_lines[{_di - 1}]",
                f"{_who} 的台词未在原文中逐字找到，请逐字复制原文（含省略号与标点）或改用其他原文台词：「{_dline[:40]}」",
            ))
        if _dropped_probs:
            return None, _dropped_probs, []
    return _ok, [], []


def build_plan(
    answer,
    novel_text: str,
    *,
    known_characters=None,
    character_address_forms=None,
) -> tuple:
    """回答 → 可消费的 `chapter_outline`；返回 `(plan | None, problems)`.

    problems 为空只说明**编译成功**；可执行性由统一验收链判（见 `generate_*`）。
    """
    _plan, _problems, _ = _compile_plan_answer(
        answer,
        novel_text,
        known_characters=known_characters,
        character_address_forms=character_address_forms,
    )
    return _plan, _problems


# ---------------------------------------------------------------------------
# S21：完整关系视图上的**声音/承载重分配**统一编译入口
# ---------------------------------------------------------------------------
#: 编译时**不得改变**的视图块（S27：单一事实源已抽到 `plan_transaction`）。
#: 这里保留别名，旧调用方与测试仍从本模块读取同一份清单。
from step01_script_gen.plan_transaction import (  # noqa: F401 - 兼容别名
    FROZEN_VIEW_BLOCKS, frozen_drift,
    frozen_payload as _frozen_payload, mutable_payload as _rel_view)


def _admission_problems(view) -> list:
    from step01_script_gen.plan_transaction import admission_problems
    return admission_problems(view)


def _fact_texts(plan) -> list:
    from step01_script_gen.plan_feasibility import fact_carrier, strip_fact_carrier
    return [{"claim": strip_fact_carrier(_f), "carrier": fact_carrier(_f)}
            for _f in ((plan or {}).get("required_facts") or [])]


def _voice_rows(plan) -> list:
    from step01_script_gen.plan_feasibility import voice_entry_costs
    return [{"id": str(_r.get("id") or ""), "kind": str(_r.get("kind") or ""),
             "text": str(_r.get("text") or ""), "est_sec": float(_r.get("est_sec") or 0.0),
             "body_sec": float(_r.get("body_sec") or 0.0),
             "representable": bool(_r.get("representable"))}
            for _r in voice_entry_costs(plan or {})]


def _voice_changes(before_rows, after_rows) -> dict:
    """按编号对齐的前后对照：新增 / 删除 / 替换（编号由投影重新派生，故按位置对照）."""
    before = {r["id"]: r for r in before_rows}
    after = {r["id"]: r for r in after_rows}
    added = [after[k] for k in after if k not in before]
    removed = [before[k] for k in before if k not in after]
    replaced = [{"id": k, "before": before[k]["text"], "after": after[k]["text"]}
                for k in after if k in before and before[k]["text"] != after[k]["text"]]
    return {"before_lines": len(before_rows), "after_lines": len(after_rows),
            "before_sec": round(sum(r["body_sec"] for r in before_rows), 2),
            "after_sec": round(sum(r["body_sec"] for r in after_rows), 2),
            "before_han": _han_total(before_rows), "after_han": _han_total(after_rows),
            "replaced": replaced, "added": added, "removed": removed,
            "unrepresentable_after": [r["id"] for r in after_rows if not r["representable"]]}


def _han_total(rows) -> int:
    return sum(len(_VOICE_HAN.findall(str(r.get("text") or ""))) for r in rows)


_VOICE_HAN = __import__("re").compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]")


def _speaker_map(candidate_view, base_view) -> tuple:
    """候选视图的说话人声明 `{dialogue uid: speaker}`；缺失/空/非字符串即拒.

    重分配的说话人是**计划声明**（黑名单式：原文归属仍由核验判），不能由代码从
    人物表猜。调用方必须在视图的 `voice_speakers` 里逐条给出。
    """
    _decl = candidate_view.get("voice_speakers")
    if _decl is None:
        return {}, [("voice_speakers", "候选视图必须给出 `voice_speakers`（台词 uid → 说话人）")]
    if not isinstance(_decl, dict):
        return {}, [("voice_speakers", "`voice_speakers` 必须是对象")]
    _out, _bad = {}, []
    _uids = [str(u.get("uid") or "") for u in (candidate_view.get("dialogue_units") or [])]
    for _uid in _uids:
        _spk = _decl.get(_uid)
        if not isinstance(_spk, str) or not _spk.strip():
            _bad.append((_uid, "台词 %s 缺说话人声明（不能留空/由代码猜）" % _uid))
            continue
        _out[_uid] = _spk.strip()
    _extra = [k for k in _decl if k not in _uids]
    if _extra:
        _bad.append(("voice_speakers", "声明了候选里不存在的台词：%s" % "、".join(sorted(_extra)[:4])))
    return _out, _bad


def compile_reallocated_plan(base_plan, candidate_view, *, novel_text):
    """把**完整关系视图**上的声音替换/承载调整编译成可消费候选（S21 统一入口）.

    契约：
    - **冻结**：事实主张/证据、事件、父子谱系（`source_splits`）、钩子、卡片与出处修正
      必须与基线逐字节相同；编号、`载体：`、`fact_refs`、`voice_units`、预算读数与计划
      身份**全部由本入口重新派生**（调用方不手工维护任何派生引用）；
    - **准入**：候选视图先过 `presentation_contract.view_admission_problems`，再投影；
    - **重验**：投影后跑 `outline.plan_acceptance_problems`（结构/原文/承载/预算）与
      `plan_feasibility.evaluate_plan`，只有零问题才返回候选；失败返回 `None` 并保留
      基线（不产生"半份计划"）；
    - **旧核验失效**：候选一律写 `content_verification=not_run` 并丢弃旧
      `plan_verification`/`content_verification` 记录，防止沿用旧摘要的 supported。

    Args:
        base_plan: 冻结的基线计划（必须是轻量计划；身份块存续）。
        candidate_view: 完整关系视图（可在基线视图上替换声音/调整承载/局部补画面）。
            额外需要 `voice_speakers`：台词 uid → 说话人（计划声明，不由代码猜）。
        novel_text: 本章原文（逐字与预算核验的同一事实源）。

    Returns:
        `(candidate | None, problems, changes)`；`changes` 含前后对照、逐条声音读数与
        拒收候选（失败时 `changes["rejected_candidate"]`，供交付"最接近目标的候选"）。
    """
    from shared import presentation_contract as pc
    from shared.fact_metadata import LEGACY_ACCEPTANCE_FIELD, LIGHTWEIGHT_ACCEPTANCE_VERSION
    from step01_script_gen.plan_coherence import mark_plan
    from step01_script_gen.plan_feasibility import evaluate_plan, plan_identity
    from step01_script_gen.outline import plan_acceptance_problems

    def _fail(code, path, reason, extra=None):
        _p = _rec(code, path, reason)
        return None, [_p], dict(extra or {}, accepted=False, problems=[_p])

    if not isinstance(base_plan, dict) or not base_plan:
        return _fail("realloc_base_missing", "", "基线计划缺失")
    if not str(novel_text or "").strip():
        return _fail("realloc_novel_missing", "", "缺原文，无法重验")
    _idp = identity_problems(base_plan, novel_text)
    if _idp:
        return _fail("realloc_base_identity_invalid", "lightweight_plan", _idp)
    _base_view, _vp = pc.view_from_plan(copy.deepcopy(base_plan))
    if _vp:
        return _fail("realloc_base_view_invalid", "", "基线投影不可读：%s" % _vp[:2])
    if not isinstance(candidate_view, dict) or not candidate_view:
        return _fail("realloc_view_missing", "", "候选视图缺失")
    _adm = _admission_problems(candidate_view)
    if _adm:
        return None, _adm, {"accepted": False, "problems": _adm}
    # ---- 1. 冻结块逐字节比对（内容身份不得在重分配里漂移）----
    _drift = frozen_drift(_base_view, candidate_view)
    if _drift:
        return _fail("realloc_frozen_changed", ",".join(_drift) or "plan_basis",
                     "重分配改动了冻结内容（事实/证据/事件/谱系/钩子/卡片/计划基座）")
    if str((candidate_view or {}).get("mode") or "") != str(_base_view.get("mode") or ""):
        return _fail("realloc_mode_changed", "mode", "重分配不得改变呈现模式")
    # ---- 2. 说话人声明（计划声明，必须逐条给出）----
    _speakers, _sbad = _speaker_map(candidate_view, _base_view)
    if _sbad:
        return None, [_rec("realloc_speaker_invalid", _k, _r) for _k, _r in _sbad], {
            "accepted": False, "problems": [_rec("realloc_speaker_invalid", _k, _r)
                                            for _k, _r in _sbad]}
    # 逐条核**原文引语归属**：可核对到另一个具体角色的声明直接拒收（同姓称谓/代词
    # 核对不了的按既有口径放行，交内容核验）。
    from step01_script_gen import lightweight_voice_repair as _vr
    _chars = [str(x) for x in (base_plan.get("characters") or []) if str(x).strip()]
    _attr = []
    for _u in (candidate_view.get("dialogue_units") or []):
        _uid = str(_u.get("uid") or "")
        _why = _vr.speaker_attribution_problem("dialogue", _u.get("text"),
                                               _speakers.get(_uid), novel_text, _chars)
        if _why:
            _attr.append(_rec("realloc_speaker_attribution", _uid,
                              "台词 %s 声明的说话人 %r 与原文引语归属冲突：%s"
                              % (_uid, _speakers.get(_uid), _why)))
    if _attr:
        return None, _attr, {"accepted": False, "problems": _attr}
    # ---- 3. 投影 + 派生字段重建 ----
    try:
        _plan = pc.plan_from_view(candidate_view)
    except pc.PresentationContractError as _exc:
        _probs = [dict(_rec(str((x or {}).get("code") or "realloc_projection_invalid"),
                           str((x or {}).get("path") or ""),
                           str((x or {}).get("reason") or "视图投影失败")))
                  for x in (_exc.problems or [])]
        return None, _probs, {"accepted": False, "problems": _probs}
    _plan = dict(_plan)
    _plan[LEGACY_ACCEPTANCE_FIELD] = LIGHTWEIGHT_ACCEPTANCE_VERSION
    _plan["voice_units"] = (
        [{"unit_uid": str(u.get("uid") or ""), "source_kind": "novel_speech",
          "speaker": _speakers[str(u.get("uid") or "")],
          "echo_text": str(u.get("text") or ""), "declared_by": "reallocated_view"}
         for u in (candidate_view.get("dialogue_units") or [])]
        + [{"unit_uid": str(u.get("uid") or ""), "source_kind": "novel_narration",
            "speaker": _s(u.get("voice_role")) if u.get("voice_delivery") == "inner_monologue" else "",
            "echo_text": str(u.get("text") or ""), "declared_by": "reallocated_view"}
           for u in (candidate_view.get("narration_units") or [])])
    _plan["lightweight_plan"] = {"contract_version": CONTRACT_VERSION,
                                 "novel_digest": _novel_digest(novel_text),
                                 "content_verification": "not_run"}
    for _stale in ("plan_verification", "content_verification", "source_splits_verdict"):
        _plan.pop(_stale, None)
    # 事件→节拍的分组是**派生**关系：事件表冻结，但 B 编号随候选节拍重排，必须重建
    # （否则 `causal_chain` 仍写着旧分组——"无手工维护派生引用"）。
    _events = [str(x) for x in (candidate_view.get("frozen_events") or [])]
    _beat_events = [list(_b.get("event_uids") or []) for _b in (candidate_view.get("beats") or [])]
    if _events and _beat_events and all(_beat_events):
        _chain = "→".join(
            "%s（%s）" % (_ev, "、".join("B%d" % (_i + 1) for _i, _es in enumerate(_beat_events)
                                        if _ev in _es))
            for _ev in _events)
        if "（）" not in _chain:
            _plan["causal_chain"] = [_chain]
    _plan = mark_plan(_plan)
    try:
        _rep = evaluate_plan(_plan, novel_text=novel_text)
        _plan["time_budget"] = "台词约%.0f秒，旁白约%.0f秒（代码按语速估算）" % (
            float(_rep.get("dialogue_sec") or 0), float(_rep.get("narration_sec") or 0))
    except Exception:                                                # noqa: BLE001
        _plan["time_budget"] = ""
    # ---- 4. 完整重验（统一验收链；不沿用旧核验结论）----
    _accept = list(plan_acceptance_problems(_plan, novel_text=novel_text) or [])
    _changes = {
        "voices": _voice_changes(_voice_rows(base_plan), _voice_rows(_plan)),
        "facts": [{"uid": "f%02d" % (_i + 1), "before": _b["carrier"], "after": _a["carrier"]}
                  for _i, (_b, _a) in enumerate(zip(_fact_texts(base_plan), _fact_texts(_plan)))],
        "beats": {"before": len(base_plan.get("shot_beats") or []),
                  "after": len(_plan.get("shot_beats") or []),
                  "sentences_changed": sum(
                      1 for _x, _y in zip(base_plan.get("shot_beats") or [],
                                          _plan.get("shot_beats") or []) if _x != _y)},
        "plan_identity": {"before": plan_identity(base_plan), "after": plan_identity(_plan)},
        "content_verification": "not_run",
        "accepted": not _accept,
        "problems": _accept,
    }
    if _accept:
        _changes["rejected_candidate"] = _plan
        return None, _accept, _changes
    return _plan, [], _changes


def dialogue_speakers(plan) -> dict:
    """轻量计划声明的说话人：`{台词正文: 说话人}`（非轻量计划返回空表）."""
    if not isinstance(plan, dict) or not isinstance(plan.get("lightweight_plan"), dict):
        return {}
    return {str(u.get("echo_text") or ""): str(u.get("speaker") or "")
            for u in (plan.get("voice_units") or [])
            if isinstance(u, dict) and u.get("source_kind") == "novel_speech"
            and str(u.get("speaker") or "")}


def correct_plan_sources(answer, response, novel_text: str, *, allowed_parents=None) -> tuple:
    """S12 生产接线入口：来源修正回答 → 编译并重验完整计划.

    Returns:
        `(plan | None, problems, corrected_answer | None)`。
    """
    from step01_script_gen.outline import plan_acceptance_problems
    from step01_script_gen.source_claim_fix import apply_source_correction
    _cand, _probs = apply_source_correction(
        answer, response, novel_text, allowed_parents=allowed_parents)
    if _probs or _cand is None:
        return None, list(_probs or []), None
    _plan, _build_probs = build_plan(_cand, novel_text)
    if _build_probs or _plan is None:
        return None, list(_build_probs or []), _cand
    _accept = list(plan_acceptance_problems(_plan, novel_text) or [])
    if _accept:
        return None, _accept, _cand
    return _plan, [], _cand


def rebind_plan_carriers(plan, bindings, *, novel_text: str = "") -> tuple:
    """S16 生产接线入口：在既有节拍上追加事实承载并重验.

    Returns:
        `(new_plan | None, problems, meta)`。
    """
    from step01_script_gen.fact_binding_repair import rebind_fact_carriers
    from step01_script_gen.outline import plan_acceptance_problems
    _new_plan, _probs, _meta = rebind_fact_carriers(plan, bindings, novel_text=novel_text)
    if _probs or _new_plan is None:
        return None, list(_probs or []), dict(_meta or {})
    if novel_text:
        _accept = list(plan_acceptance_problems(_new_plan, novel_text) or [])
        if _accept:
            return None, _accept, dict(_meta or {})
    return _new_plan, [], dict(_meta or {})


# ---------------------------------------------------------------------------
# 生成入口（与 `outline.generate_outline_result` 同一结果契约）
# ---------------------------------------------------------------------------
def _prompt(novel_text: str, *, allow_multi_episode: bool = False,
            budget_max: float | None = None) -> str:
    from shared.config import PROMPT_MAX_CHARS
    from step01_script_gen.plan_feasibility import budget_band, independent_clause_guidance
    from step01_script_gen.timecode import active_shot_cap
    from step01_script_gen import lightweight_voice_repair as vr
    _bmin, _bmax = budget_band()   # 与验收链同源，不另读配置常量
    _lim = vr.voice_limits()
    base = LIGHTWEIGHT_PROMPT.format(cap=float(active_shot_cap()),
                                     clause_guidance=independent_clause_guidance(),
                                     band_min=float(_bmin),
                                     band_max=float(_bmax),
                                     lines=_lim["max_lines"], han=_lim["max_han"],
                                     line_han=_lim["max_line_han"],
                                     target=_lim["target_sec"],
                                     # 声音排程建议上限：目标带中点再留一点画面余量
                                     # （由预算带派生，不写死章节数字）。
                                     goal_hi=max(55.0, float(_lim["target_sec"]) - 12.0),
                                     novel_text=str(novel_text or "")[:PROMPT_MAX_CHARS])
    if allow_multi_episode:
        _cap_val = float(budget_max) if budget_max is not None else float(_bmax)
        _shot_cap = float(active_shot_cap())
        base = (
            base
            + "\n\n# 多集拆分规划补充说明（已启用动态分集）\n"
            + "- 若本章情节信息量大、按单集约 %.0f 秒无法完整承载重要事件，请优先保证事件完整、逐字原文证据与合理断句，按事件自然顺序多事件分段输出（总声音时长允许放宽至 %.0f 秒以内），后续系统将按事件边界自动拆分为多集。"
            % (float(_bmax), _cap_val)
            + "\n- 单条节拍硬上限不变：每条节拍的 `voice_text` 仍必须能在单镜上限 %.0f 秒以内说完；若原文连续多句或长段信息都需要保留，请按完整句末拆分为多条相邻节拍，不要把多句或超长整段塞进同一条节拍；若单句无句末标点且超过单镜上限，优先改选原文中可独立表达该事实的短句，或将纯动作/状态类事实改为 `carrier=\"visual\"`。" % _shot_cap
            + "\n- 心声摘录口径：`voice_delivery=\"inner_monologue\"` 时，`voice_text` 只摘取引号内的角色内心原话，不带引号外的叙述引语。"
        )
    return base


_LOCAL_ACCEPTANCE_VERSION = "2026-12-19.p1d3"


def _cache_key(prompt: str, model) -> str:
    from _text_gen.config import TextGenCfg
    from shared.fact_metadata import LIGHTWEIGHT_ACCEPTANCE_VERSION
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen.outline import _outline_max_tokens
    from step01_script_gen.plan_coherence import VERSION as COHERENCE_VERSION
    from shared.config import duration_band
    _src = {"plan_mode": PLAN_MODE_LIGHTWEIGHT, "contract_version": CONTRACT_VERSION,
            "acceptance_version": LIGHTWEIGHT_ACCEPTANCE_VERSION,
            "local_acceptance_version": _LOCAL_ACCEPTANCE_VERSION,
            "coherence_version": COHERENCE_VERSION, "prompt": prompt,
            "schema": LIGHTWEIGHT_SCHEMA, "provider": TextGenCfg.PROVIDER,
            "model": model or TextGenCfg.default_text_model(), "temperature": 0.3,
            "max_tokens": _outline_max_tokens(),
            # 时长带与声音策略进缓存身份：换 60-90/70-80 或 60-120/85-110、换
            # 10/280 或 12/360，都不能命中旧身份的缓存。
            "duration_band": duration_band(),
            "voice_limits": vr.voice_limits()}
    return hashlib.sha256(json.dumps(_src, ensure_ascii=False, sort_keys=True)
                          .encode("utf-8")).hexdigest()


def cache_path_for(cache_path):
    """轻量模式的缓存**单独成文件**：legacy 读取方永远不会读到它，反之亦然."""
    return None if cache_path is None else Path(cache_path).with_name(CACHE_FILE_NAME)


#: 已退役的核验相关计划键（Phase 2：规划层不再做独立 LLM 内容核验；旧缓存/旧稿上
#: 残留的记录不再参与验收，读取时剥离，避免"旧稿带着过期核验结论"流向下游）。
_RETIRED_PLAN_KEYS = ("plan_verification", "verification_rejected", "verification_context")


def _strip_retired_verification(plan: dict) -> dict:
    """剥离已退役的核验记录键（幂等，不改任何内容字段）."""
    if isinstance(plan, dict):
        for _k in _RETIRED_PLAN_KEYS:
            plan.pop(_k, None)
    return plan


def _read_cache(path, key, novel_text, *, budget_max: float | None = None):
    from step01_script_gen.outline import plan_acceptance_problems
    try:
        _c = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(_c, dict) or _c.get("source_hash") != key \
            or _c.get("plan_mode") != PLAN_MODE_LIGHTWEIGHT:
        return None
    _plan = _c.get("outline")
    if not isinstance(_plan, dict):
        return None
    _strip_retired_verification(_plan)
    if identity_problems(_plan, novel_text):
        return None
    if plan_acceptance_problems(_plan, novel_text, budget_max=budget_max):
        return None
    return _plan


def _write_cache(path, key, plan) -> str:
    _tmp = Path(str(path) + ".tmp")
    try:
        _tmp.parent.mkdir(parents=True, exist_ok=True)
        _tmp.write_text(json.dumps({"source_hash": key, "plan_mode": PLAN_MODE_LIGHTWEIGHT,
                                    "contract_version": CONTRACT_VERSION, "outline": plan},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(_tmp, path)
        return ""
    except OSError as _exc:
        return "%s: %s" % (type(_exc).__name__, _exc)


def _residual_class(code: str) -> str:
    """问题码 → 残余类别（结构化分类，不从文案推断）."""
    c = str(code or "")
    if c.startswith(("budget_", "lightweight_voice_budget", "lightweight_voice_unfixable",
                     "duration_")):
        return "budget"
    if "speaker" in c or "attribution" in c or "ambiguous" in c:
        return "attribution"
    if c.startswith(("source_", "fact_evidence_")):
        return "source"
    if c == "lightweight_voice_truncated":
        # 半句截断 = 选材问题（须重选完整句或补全到句末），不是预算超限。
        return "source"
    if c.startswith(("structure_", "carrier_", "lightweight_fact_carrier", "plan_no_",
                     "acceptance_incomplete")):
        return "structure"
    if c.startswith(("lightweight_voice_edit", "lightweight_voice_declared", "response_not_json")):
        return "protocol"
    return "structure"


def residual_report(problems, claim_pending=()) -> dict:
    """按类分账的残余：{类别: [问题码…]}；`claim_pending` 单列需人工/后续核验的声音编号."""
    out = {k: [] for k in RESIDUAL_CLASSES}
    for p in problems or []:
        code = str((p or {}).get("code") or "")
        cls = _residual_class(code)
        if code not in out[cls]:
            out[cls].append(code)
    out["claim_pending"] = sorted(set(claim_pending))
    return {k: v for k, v in out.items() if v}


def _budget_block(ctx, *, budget_max: float | None = None) -> str:
    """修订请求里的预算读数：硬上限与引导目标分开，条数/字数另列（数字全部由代码算）."""
    from step01_script_gen import lightweight_voice_repair as vr
    _lim = vr.voice_limits()
    ceiling = float(budget_max if budget_max is not None else (ctx.get("ceiling") or _lim["max_sec"]))
    rows = ctx.get("rows") or []
    sec = float(ctx.get("seconds") or 0.0)
    lines, han = len(rows), sum(int(r.get("han") or 0) for r in rows)
    cap = float(_lim["single_shot_sec"])
    out = ["", "# 本稿预算读数（代码按同一估时入口计算）"]
    if sec > ceiling + 0.01:
        out.append("- 声音总时长 %.2fs，**硬上限 %.0fs**：至少减 %.2fs 才不超硬上限；"
                   "软目标约 %.0fs（仅优先，不是硬门）。" % (sec, ceiling, sec - ceiling,
                                                          float(_lim["target_sec"])))
    else:
        out.append("- 声音总时长 %.2fs，未超硬上限 %.0fs（软目标约 %.0fs，仅优先）。"
                   % (sec, ceiling, float(_lim["target_sec"])))
    # Phase 2（2026-12-07）：条数/汉字降为 Prompt 软建议——读数照给（帮模型掌握篇幅），
    # 但**不再作为拒收/硬减量依据**；硬门只剩总时长与单条秒数。措辞保持"建议"口径，
    # 同时明确超出的后果（挤占画面、推爆正片时长），否则模型会大量超发。
    out.append("- 参考篇幅：声音 %d 条（**请压到 ≤ %d 条**；超出不拒收但会推爆时长）、"
               "汉字 %d（**请压到 ≤ %d 字**；同上）。"
               % (lines, _lim["max_lines"], han, _lim["max_han"]))
    # P1（2026-12-07）：单条**硬门只认秒数**。`max_line_han`（42 字）是策略软建议
    # （提示里仍给），但一镜装不装得下由 `single_sec` 与真实估时判——15s 内说得完
    # 的 45–55 字句子不应被字数误杀（第 2 章 D2 即此类）。
    over = [r["id"] for r in rows if vr.row_unrepresentable(r)]
    if over:
        out.append("- 单条超 %.0fs（单镜上限）：%s。" % (cap, "、".join(over)))
    out.append("- 本轮声音菜单只有这一次修订机会，只改允许的声音，保留所有已覆盖的事实。")
    return "\n".join(out)


ACTION_INITIAL = "initial"
ACTION_VOICE_REPAIR = "voice_repair"
ACTION_CARRIER_REPAIR = "carrier_repair"
ACTION_REGENERATE = "regenerate_outline"

#: 修复目标为「声音正文」的问题码（原 `plan_content_repair.SLOT_CODE_KIND` 的活子集；
#: Phase 2 内容核验链退役后只剩下验收链自身产出的这两条）。
VOICE_TEXT_CODES = frozenset({
    "presentation_voice_not_in_novel",
    "source_narration_not_in_novel",
})


def _merge_diagnostics(problems: list, probe: dict) -> list:
    """合并同一稿的结构、事实与时长诊断；不同事实可共用一条声音。"""
    merged = []
    seen = set()
    for problem in (*problems, *probe["content_problems"], *probe["voice_budget_problems"]):
        if not isinstance(problem, dict) or not problem.get("code"):
            continue
        key = (problem["code"], problem.get("required_fact_index"), problem.get("path"),
               str(problem.get("reason") or problem.get("detail") or ""))
        if key not in seen:
            merged.append(problem)
            seen.add(key)
    return merged


def _decide_retry_action(
    problems,
    voice_ctx,
    *,
    carrier_diag: dict | None = None,
    carrier_repair_used: bool = False,
) -> str:
    """单源白名单路由：声音问题走声音修订，纯可局部修复的载体问题走载体修订，其余回整稿重生成."""
    from step01_script_gen import lightweight_voice_repair as vr
    codes = {str((p or {}).get("code") or "") for p in (problems or [])}
    if not codes:
        return "accept"
    # 声音文本族：修复目标为声音正文的码。`carrier_dangling` 只是声音失效的下游后果
    # （旁白表因声音不成立而空），仅当同轮有声音码时才归入声音修订。
    voice_text = {c for c in codes if c in VOICE_TEXT_CODES}
    voice_owned = vr.VOICE_CODES | voice_text
    permitted = voice_owned | {"carrier_dangling"}
    carrier_residuals = {"lightweight_fact_voice_uncovered", "carrier_fact_voice_truncated"}
    if (codes & voice_owned and (codes - permitted) <= carrier_residuals
            and voice_ctx is not None and not voice_ctx.get("blocked")):
        # 这份稿件已经用过唯一的载体修订机会，剩余轮数再多也无法补救锁定事实。
        if carrier_repair_used and codes & carrier_residuals and _needs_separate_carrier_turn(problems, voice_ctx):
            return ACTION_REGENERATE
        return ACTION_VOICE_REPAIR
    if (not carrier_repair_used and isinstance(carrier_diag, dict)
            and carrier_diag.get("eligible")
            and carrier_diag.get("route", carrier_diag.get("kind")) not in ("unrepresentable", "structurally_unrepresentable")
            and carrier_diag.get("kind") in ("binding_error", "content_missing", "mixed")):
        # 前置预算与可表示性守卫：底稿已超声音预算或存在单镜不可表示声音时，
        # 不对 content_missing 追加新台词，直接回退整稿重生成。
        _voice_infeasible = bool(
            isinstance(voice_ctx, dict)
            and (
                voice_ctx.get("blocked")
                or float(voice_ctx.get("seconds") or 0) > float(voice_ctx.get("ceiling") or 0) + 0.01
                or any(vr.row_unrepresentable(r) for r in (voice_ctx.get("rows") or []))
            )
        )
        if carrier_diag.get("kind") in ("content_missing", "mixed") and _voice_infeasible:
            return ACTION_REGENERATE
        if isinstance(voice_ctx, dict) and voice_ctx.get("blocked"):
            return ACTION_REGENERATE
        return ACTION_CARRIER_REPAIR
    return ACTION_REGENERATE


def _needs_separate_carrier_turn(problems, voice_ctx):
    """A locked fact cannot be fixed by editing unrelated voice rows."""
    editable_facts = {
        str(binding["fact_index"])
        for row in ((voice_ctx or {}).get("rows") or ())
        if isinstance(row, dict) and row.get("editable")
        for binding in (row.get("fact_bindings") or ())
        if isinstance(binding, dict) and binding.get("fact_index") is not None
    }
    for problem in (problems or ()):
        code, _, fact, _ = _problem_identity(problem)
        if code in ("lightweight_fact_voice_uncovered", "carrier_fact_voice_truncated"):
            if fact not in editable_facts:
                return True
    return False


def _voice_set_fingerprint(answer: dict | None) -> tuple[str, ...]:
    """R10.10-V-B3 (V5, T11): order-independent fingerprint of all voiced texts in an outline."""
    if not isinstance(answer, dict):
        return ()
    texts: list[str] = []
    for ev in answer.get("events") or []:
        if not isinstance(ev, dict):
            continue
        for bt in ev.get("beats") or []:
            if not isinstance(bt, dict):
                continue
            if _s(bt.get("voice_kind")) in ("dialogue", "narration"):
                vt = "".join(ch for ch in _s(bt.get("voice_text")) if ch.isalnum())
                if vt:
                    texts.append(vt)
    return tuple(sorted(texts))


def _build_regen_feedback(
    problems,
    voice_ctx=None,
    *,
    previous_outline=None,
    schema_issues=None,
    generation_context: dict | None = None,
) -> str:
    """把上一版被拒原因及候选池诊断翻译成重生成时的可执行指令（只描述约束，不引用具体作品）."""
    lines = []
    for p in problems or []:
        reason = str((p or {}).get("reason") or (p or {}).get("code") or "").strip()
        if reason:
            lines.append("- " + reason)
    _facts_over_max = any("facts_exceeds_maxItems" in str(x) for x in (schema_issues or []))
    if not _facts_over_max and isinstance(previous_outline, dict) and isinstance(previous_outline.get("facts"), list):
        _facts_over_max = len(previous_outline["facts"]) > 12
    if _facts_over_max:
        lines.append("- [软约束/schema 观测] 关键事实数量超过 12 条建议上限：可合并次要过渡事实，将全章核心 `facts` 控制在 12 条以内。")
    if isinstance(voice_ctx, dict):
        rows_by_id = {r["id"]: r for r in (voice_ctx.get("rows") or [])}
        fixable = [
            f"{r['id']}({r['sec']}s，可换短候选 {len(r.get('replacements') or [])} 个)"
            for r in (voice_ctx.get("rows") or [])
            if r.get("editable") and (r.get("replacements") or [])
        ]
        if fixable:
            lines.append("- 已有合法短候选的声音（重生成时可直接采用更短完整句）：" + "、".join(fixable[:6]))
        for b in (voice_ctx.get("blocked") or []):
            bid = str(b.get("id") or "")
            breason = str(b.get("reason") or "")
            if bid == "*":
                bcode = str(b.get("code") or "")
                if bcode == "combo_search_capped":
                    kind_label = "菜单组合搜索未完成"
                elif bcode == "menu_infeasible" or (not bcode and "菜单" in breason):
                    kind_label = "菜单组合无解"
                else:
                    kind_label = "总预算无解"
                lines.append(f"- {kind_label}：{breason}")
            else:
                r = rows_by_id.get(bid) or {}
                claims = [str(c) for c in (r.get("claims") or []) if c]
                fact_note = f"（关联事实：{'；'.join(claims[:2])}）" if claims else ""
                lines.append(f"- {bid}{fact_note} 空候选池阻塞：{breason}")
    if not lines and not (isinstance(generation_context, dict) and generation_context.get("notes")):
        return ""
    if any((p or {}).get("code") in {"budget_unrepresentable", "lightweight_voice_budget"}
           for p in problems or []):
        from step01_script_gen.plan_feasibility import independent_clause_guidance
        lines.append("- " + independent_clause_guidance())
    if (
        isinstance(previous_outline, dict)
        and isinstance(previous_outline.get("events"), list)
        and previous_outline["events"]
    ):
        return (
            "\n\n# 上一版未通过确定性校验，请基于下方上一版大纲 JSON 仅定向修正上述报错项，"
            "其余已通过校验的事件、节拍、原文台词与事实原样保留（输出修正后的完整大纲 JSON）\n"
            + "\n".join(lines)
            + "\n\n## 上一版大纲 JSON\n"
            + json.dumps(previous_outline, ensure_ascii=False)
        )
    _ctx_block = ""
    if isinstance(generation_context, dict) and generation_context.get("notes"):
        _ctx_block = (
            "\n\n# 已验证进展与避坑摘要（请勿重复高成本或已失败的声音方案）\n"
            + "\n".join(f"- {n}" for n in generation_context["notes"])
        )
    _budget_codes = {"lightweight_voice_budget", "budget_infeasible", "budget_unrepresentable"}
    _has_budget_issue = any(str((p or {}).get("code") or "") in _budget_codes for p in (problems or []))
    if _has_budget_issue:
        if (
            previous_outline is None
            and isinstance(voice_ctx, dict)
            and float(voice_ctx.get("ceiling") or 0) > 0
            and float(voice_ctx.get("seconds") or 0)
                <= float(voice_ctx.get("ceiling") or 0) + 0.01
        ):
            from step01_script_gen.timecode import active_shot_cap
            _shot_cap = float(active_shot_cap())
            return (
                "\n\n# 上一版未通过确定性校验，请整稿重新输出（不是只改声音）："
                "总声音时长未超硬上限，无需盲目删减总篇幅；请聚焦单镜时长上限修正："
                "不要把超过单镜上限 %.0fs 且无句末标点、不能按句末合法拆分的长句写入 "
                "`voice_text` 或声载体事实的 `evidence`；请改用 ≤%.0fs 的完整短句，"
                "保留不可纯画面表达的事实所需声音与说话人，所有对白逐字取自原文。\n"
                % (_shot_cap, _shot_cap)
                + "\n".join(lines)
                + _ctx_block
            )
        return (
            "\n\n# 上一版未通过确定性校验，请整稿重新输出（不是只改声音）："
            "请精简合并次要节拍与声音，使总声音时长控制在上限以内并留出安全余量，"
            "单条旁白/对白均控制在单镜时长上限以内，且所有对白逐字取自原文。\n"
            + "\n".join(lines)
            + _ctx_block
        )
    return (
        "\n\n# 上一版未通过确定性校验，请整稿重新输出（不是只改声音）\n"
        + "\n".join(lines)
        + _ctx_block
    )


def _over_limits(ctx, *, budget_max: float | None = None) -> str:
    """`lightweight_voice_budget` 的具体超限项（只列**硬门**：总时长与单条秒数）."""
    from step01_script_gen import lightweight_voice_repair as vr
    _lim = vr.voice_limits()
    ceiling = float(budget_max if budget_max is not None else (ctx.get("ceiling") or _lim["max_sec"]))
    rows = ctx.get("rows") or []
    parts = []
    if float(ctx.get("seconds") or 0) > ceiling + 0.01:
        parts.append("总时长 %.2fs > %.0fs" % (ctx["seconds"], ceiling))
    # Phase 2（2026-12-07）：条数/汉字只是 Prompt 软建议，不再进入问题明细。
    cap = float(_lim["single_shot_sec"])
    from step01_script_gen.plan_feasibility_parts.voice_represent import (
        is_unrepresentable_voice_text,
        pure_visual_fallback_allowed,
    )
    splittable, unbreakable = [], []
    for r in rows:
        if not vr.row_unrepresentable(r):
            continue
        item = (
            f"{r['id']}({float(r.get('single_sec') or 0):.1f}s>{cap:g}s:"
            f"「{str(r.get('text') or '')[:40]}」)"
        )
        if is_unrepresentable_voice_text(str(r.get("text") or ""))[0]:
            unbreakable.append((item, r))
        else:
            splittable.append(item)
    if splittable:
        parts.append("单条超限 %s，请缩短或拆分为多条≤%gs的声音"
                     % ("、".join(splittable), cap))
    if unbreakable:
        visual_ok, visual_no = [], []
        for item, r in unbreakable:
            (visual_ok if pure_visual_fallback_allowed(r.get("claims") or [])
             else visual_no).append(item)
        if visual_ok:
            parts.append(
                '单条超限且无合法句末切分点 %s：不可按逗号硬拆；请重选原文中≤%gs的完整短句，'
                '或在可行时改由 carrier="visual" 画面承载'
                % ("、".join(visual_ok), cap)
            )
        if visual_no:
            parts.append(
                "单条超限且无合法句末切分点 %s：不可按逗号硬拆；请保留声载体（勿改为纯画面），"
                "重选原文中≤%gs的完整短句作为证据与声载体"
                % ("、".join(visual_no), cap)
            )
    return "；".join(parts) or "声音超限"


def _claim_pending(first, final, ids) -> list:
    """被事实引用、且正文换成了**非完整绑定证据**的声音编号：出处相关，主张是否完整待核."""
    from collections import defaultdict

    from step01_script_gen import lightweight_voice_repair as vr

    if not isinstance(first, dict) or not isinstance(final, dict):
        return []
    before = vr.voices(first, ids)
    after = vr.voices(final, ids)

    def _identity_key(row: dict) -> tuple:
        return (row["event"], row["kind"], row["speaker"], row["text"])

    # Phase 1: unchanged voices are consumed by content identity, not by
    # position. An inserted carrier beat shifts/re-numbers later rows; that
    # alone is not a claim rewrite.
    before_by_key: dict[tuple, list[int]] = defaultdict(list)
    for index, row in enumerate(before):
        before_by_key[_identity_key(row)].append(index)
    consumed_before: set[int] = set()
    unmatched_after: list[dict] = []
    for row in after:
        candidates = before_by_key.get(_identity_key(row))
        if candidates:
            consumed_before.add(candidates.pop(0))
        else:
            unmatched_after.append(row)

    # Phase 2: associate the remaining rows with unconsumed claimed originals.
    # Prefer stable IDs (via `ids`), then the same original (event, beat), then
    # order-preserving pairing inside the same (event, kind).
    remaining_before = [
        row for index, row in enumerate(before)
        if index not in consumed_before and row["claims"]
    ]
    remaining_after = unmatched_after
    used_before: set[int] = set()

    def _pick(candidates: list[int]) -> int | None:
        for index in candidates:
            if index not in used_before:
                used_before.add(index)
                return index
        return None

    out = []
    for r in remaining_after:
        matched: int | None = None
        # Stable identity after the ids mapping, when it resolves uniquely.
        by_id = [i for i, b in enumerate(remaining_before) if b["id"] == r["id"]]
        if len(by_id) == 1:
            matched = _pick(by_id)
        if matched is None:
            same_pos = [
                i for i, b in enumerate(remaining_before)
                if b["event"] == r["event"] and b["beat"] == r["beat"]
            ]
            matched = _pick(same_pos)
        if matched is None:
            same_bucket = [
                i for i, b in enumerate(remaining_before)
                if b["event"] == r["event"] and b["kind"] == r["kind"]
            ]
            matched = _pick(same_bucket)
        if matched is None:
            continue
        b = remaining_before[matched]
        if r["text"] != b["text"] and r["text"] not in b["evidence"]:
            out.append(r["id"])
    return out


def generate_lightweight_outline_result(novel_text: str, model=None, cache_path=None, *,
                                        deadline_monotonic=None, run_deadline_at=None,
                                        service=None,
                                        prior_handoff: dict | None = None,
                                        budget_max: float | None = None,
                                        known_characters: "list[str] | tuple[str, ...] | None" = None,
                                        character_address_forms: "dict[str, list[dict]] | None" = None,
                                        replan_feedback: "list[dict] | None" = None,
                                        stop_on_stagnation: bool = False,
                                        semantic_reviewer=None,
                                        remaining_calls_fn=None) -> dict:
    """轻量大纲：至多 `MAX_ATTEMPTS` 次请求；返回与 `generate_outline_result` 同形的结果.

    失败（调用失败 / 局部修订未通过 / 过截止）不发分镜请求：`executable=False`，
    由 `_stop_if_outline_unavailable` 按既有诊断停在计划层。
    """
    # Route A Batch 2：默认关闭的独立两阶段入口；单体循环保持原样。
    from step01_script_gen.lightweight_plan_two_stage import (
        maybe_run_two_stage_lightweight_plan,
    )
    _two_stage_result = maybe_run_two_stage_lightweight_plan(
        novel_text, model=model, cache_path=cache_path,
        deadline_monotonic=deadline_monotonic, run_deadline_at=run_deadline_at,
        service=service, prior_handoff=prior_handoff, budget_max=budget_max,
        known_characters=known_characters,
        character_address_forms=character_address_forms,
        replan_feedback=replan_feedback, stop_on_stagnation=stop_on_stagnation,
        semantic_reviewer=semantic_reviewer, remaining_calls_fn=remaining_calls_fn)
    if _two_stage_result is not None:
        return _two_stage_result
    from _text_gen import TextGenerationRequest, create_service
    from step01_script_gen.outline import (_OUTLINE_SYSTEM_PROMPT, _fail,
                                           _outline_max_tokens, _outline_result_skeleton,
                                           _parse_outline_json, plan_acceptance_problems,
                                           round_archive_writer)
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen import plan_carrier_repair as pcr
    from step01_script_gen.plan_revision import problem_records
    _dls = [float(x) for x in (deadline_monotonic, run_deadline_at) if x is not None]
    _dl = min(_dls) if _dls else None
    res = _outline_result_skeleton()
    res["plan_mode"] = PLAN_MODE_LIGHTWEIGHT
    if not novel_text:
        return _fail(res, "outline_invalid", "原文为空（无法规划）")
    _pf = preflight_problems()
    if _pf:
        return _fail(res, "outline_invalid", _pf)
    multi_episode = budget_max is not None
    prompt = _prompt(novel_text, allow_multi_episode=multi_episode, budget_max=budget_max)
    if prior_handoff:  # 前章交接事实只读注入；无前章时提示词保持不变
        from step01_script_gen.chapter_handoff import handoff_prompt_block
        prompt = prompt + "\n" + handoff_prompt_block(prior_handoff)
    _canonical_chars = list(dict.fromkeys(
        str(n).strip() for n in (known_characters or ()) if str(n).strip()
    ))
    _addr_forms = character_address_forms if isinstance(character_address_forms, dict) else {}

    def _compile_current(answer):
        # A multi-episode request needs an explicit death beat, including
        # after local repair and when a provider uses plain JSON. Whole
        # chapters and legacy frozen inputs still support chapter-only names.
        return _compile_plan_answer(
            answer, novel_text, known_characters=_canonical_chars,
            character_address_forms=_addr_forms, require_death_bindings=multi_episode,
        )

    if _canonical_chars:
        from shared.character_bank import CharacterBank

        _roster_items = []
        for _cn in _canonical_chars:
            _hint = CharacterBank.format_address_forms_hint(_addr_forms.get(_cn))
            _roster_items.append(f"{_cn}（{_hint}）" if _hint else _cn)
        prompt = (
            prompt
            + "\n\n## 本章规范角色名册（`characters` 优先写规范名，`speaker` 可按原文场景使用规范名或已登记的通用称谓；"
            + "所有角色名必须逐字精确复制本名册 `identifier` 或已登记 `address_forms`，严禁改写同音字或异体字，"
            + "注意区分不同人物/场景的称谓，严禁另起未登记新名）\n"
            + "、".join(_roster_items)
        )
    _replan_items = [item for item in (replan_feedback or ()) if isinstance(item, dict)]
    if _replan_items:
        _replan_lines = [
            f"- [{item.get('code', 'replan')}] entity={item.get('entity_id', '')} "
            f"shot={item.get('shot_id', '')} detail={item.get('detail') or item.get('message') or item.get('return_path') or ''}"
            for item in _replan_items
        ]
        prompt = (
            prompt
            + "\n\n## 导演/终审回流修订要求（必须在本轮规划中直接修正载体/声音分配，不得原样沿用导致阻塞的旧方案）\n"
            + "\n".join(_replan_lines)
        )
    _cpath = cache_path_for(cache_path)
    _key = _cache_key(prompt, model)
    res["cache"]["key"] = _key
    if _cpath is not None:
        _hit = _read_cache(_cpath, _key, novel_text, budget_max=budget_max)
        if _hit is not None:
            res.update(executable=True, source="cache", plan=_hit, failure=None)
            res["cache"]["hit"] = True
            res["acceptance"] = {"problems": [], "codes": [], "residual_class": "none",
                                 "verdict": "ok"}
            return res
    from step01_script_gen.prop_state_anchor import outline_prop_anchors
    _anchors = outline_prop_anchors(novel_text)
    _svc = service or create_service()
    _archive = round_archive_writer()
    _attempts: list = []
    _last_plan = None
    original = None        # 当前基线：首答，或最近一次被采纳的部分修订
    scope = None
    carrier_scope = None
    _carrier_repair_used = False
    _base_codes: set = set()
    _base_ids: set = set()
    _base_budget_ok: bool = False
    _base_uncovered = set()
    res["revision"]["scope"] = "none"   # replace / trim：基于当前基线的 edits 定点修正
    res["revision"]["voice_progress"] = []
    res["revision"]["convergence"] = []
    _last_problems: list = []
    _carrier_base_problems: list = []
    _prev_round_codes: set[str] = set()
    _prev_round_count: int | None = None
    _prev_stagnation_key: tuple | None = None
    _stagnation_stop = False
    _first_answer = None
    _first_ids = None
    _regen_feedback = ""   # 上一版整稿被拒的原因，只在下一次整稿请求中出现
    _prev_regen_sig = None
    _prev_regen_persistent_ids: set[tuple[str, str]] = set()
    _best_candidate: dict | None = None
    _seen_voice_fps: dict[tuple[str, ...], int] = {}
    _voice_oscillations: list[dict] = []
    _generation_context: dict = {"notes": [], "best_summary": None, "oscillation_count": 0}
    _persistent_unanchor_codes = frozenset({
        "lightweight_voice_budget",
        "budget_infeasible",
        "budget_unrepresentable",
        "lightweight_voice_not_in_novel",
    })

    from step01_script_gen import voice_allocation as va
    _use_va_v2 = os.getenv(va.ENV, "v1").strip().lower() == "v2"

    def _va_limits(answer):
        _lim = dict(vr.voice_limits())
        if budget_max is not None:
            _lim["max_sec"] = float(budget_max)
            if float(budget_max) > float(vr.voice_limits()["max_sec"]):
                _lim["target_sec"] = float(budget_max)
        _lim["current_lines"] = len(vr.voices(answer))
        return _lim

    def _blocked_stop(ctx):
        """修订前就能判定无合法动作：不发请求，给出逐条原因."""
        return [_rec("lightweight_voice_unfixable", str(b["id"]), b["reason"])
                for b in ctx.get("blocked") or []]

    def _reset_regenerate_state(
        voice_ctx=None, *, previous_outline=None, schema_issues=None, problems=None,
    ):
        """下一次整稿请求前统一重置整稿链状态（不触碰基线计划、首答记账与单周期载体修订计数）."""
        nonlocal _regen_feedback, original, scope, carrier_scope
        nonlocal _base_codes, _base_ids, _base_budget_ok, _first_ids, _voice_done, _declared
        nonlocal _carrier_base_problems
        _regen_feedback = _build_regen_feedback(
            _last_problems if problems is None else problems,
            voice_ctx=voice_ctx, previous_outline=previous_outline,
            schema_issues=schema_issues,
            generation_context=_generation_context if previous_outline is None else None,
        )
        original, scope, carrier_scope, _base_codes, _first_ids = None, None, None, set(), None
        _base_ids, _base_budget_ok = set(), False
        _carrier_base_problems = []
        _voice_done = _declared = False

    _deadline_hit = False
    for _n in range(1, MAX_ATTEMPTS + 1):
        if scope and scope.get("blocked") and not _use_va_v2:
            _last_problems = _last_problems + _blocked_stop(scope)
            break
        if _dl is not None and time.monotonic() >= _dl:
            return _fail(res, "deadline_exhausted",
                         "规划截止时刻已到 ⇒ 不发轻量大纲请求（已尝试 %d 次）" % (_n - 1),
                         attempts=_attempts)
        _va_ctx = scope["allocation"] if scope and _use_va_v2 else None
        _action_kind = (ACTION_CARRIER_REPAIR if carrier_scope
                        else (ACTION_VOICE_REPAIR if scope
                              else (ACTION_REGENERATE if _regen_feedback else ACTION_INITIAL)))
        if carrier_scope is not None:
            _user_prompt = pcr.build_carrier_repair_prompt(
                original, novel_text, carrier_scope, _last_problems,
                budget_max=budget_max,
            )
            _req_schema = pcr.CARRIER_REPAIR_SCHEMA
        elif _va_ctx is not None:
            _user_prompt = _va_ctx["prompt"] + _budget_block(scope, budget_max=budget_max)
            _req_schema = va.SCHEMA_NO_DROP
        elif scope:
            # The menu defines the legal edits. Whole-plan diagnostics may
            # prescribe deletion or changes to locked facts and stay in the archive.
            _user_prompt = vr.prompt(scope) + _budget_block(scope, budget_max=budget_max)
            _req_schema = vr.SCHEMA
        else:
            _user_prompt = prompt + _regen_feedback
            if _regen_feedback and _n == MAX_ATTEMPTS:
                _user_prompt += "\n这是最后一次规划机会，请同时修复全部事实承载与声音时长问题。"
            _req_schema = LIGHTWEIGHT_SCHEMA
        _req = TextGenerationRequest(
            system_prompt=_OUTLINE_SYSTEM_PROMPT,
            user_prompt=_user_prompt,
            max_tokens=_outline_max_tokens(), temperature=0.3,
            json_schema=_req_schema,
            model=model, deadline_monotonic=_dl)
        if _dl is not None and time.monotonic() >= _dl:
            return _fail(res, "deadline_exhausted", "构造请求期间已到规划截止时刻", attempts=_attempts)
        res["revision"].setdefault("actions", []).append({"round": _n, "action": _action_kind})
        _baseline_problem_codes = sorted({str(x.get("code") or "") for x in _last_problems if isinstance(x, dict)})
        _round_baseline_obj = original if original is not None else None
        _round_scope_label = (
            ("carrier_repair:" + str((carrier_scope or {}).get("kind") or "repair"))
            if carrier_scope is not None
            else (("voice_repair:" + str((scope or {}).get("scope") or "replace"))
                  if scope else _action_kind)
        )
        _r = _svc.generate(_req)
        res["revision"]["calls"] = _n
        _cid = str(getattr(_r, "call_id", "") or "")
        if not getattr(_r, "success", False):
            _attempts.append({"code": "call_failed", "call_id": _cid,
                              "problems": ["call_failed"], "action": _action_kind,
                              "next_action": "stop"})
            _write_round(_archive, _n, "call_failed", _cid, [], None,
                         action=_action_kind, next_action="stop")
            return _fail(res, "call_failed", str(getattr(_r, "error", "")), attempts=_attempts)
        _data = _parse_outline_json(getattr(_r, "text", ""))
        _plan = None
        _last_problems = []
        _declared = _voice_done = False
        _original_indices = {}
        _checked_menu = None
        if carrier_scope is not None:
            _carrier_repair_used = True
            _cand, _cr_probs = pcr.apply_carrier_repair(
                original, _data, carrier_scope, novel_text=novel_text,
                original_indices_out=_original_indices,
            )
            if _cr_probs or _cand is None:
                _last_problems = list(_cr_probs or [])
            else:
                _data = _cand
            carrier_scope = None
        elif scope and _va_ctx is not None:
            if isinstance(_data, dict) and _data.get("unfixable") and not _data.get("voices"):
                _declared = True
                _last_problems = [
                    _rec("lightweight_voice_declared_unfixable", str(x.get("id") or ""),
                         str(x.get("reason") or "")[:240])
                    for x in (_data.get("unfixable") or []) if isinstance(x, dict)]
            else:
                _cand, _va_probs = va.apply_voice_allocation(
                    original, _data, _va_ctx, novel_text=novel_text,
                    limits=_va_ctx["limits"], allow_drop_facts=False)
                if _va_probs or _cand is None:
                    _last_problems = list(_va_probs or [])
                elif ([(f.get("claim"), f.get("evidence"))
                       for f in (_cand.get("facts") or [])]
                      != [(f.get("claim"), f.get("evidence"))
                          for f in (original.get("facts") or [])]):
                    _last_problems = [_rec("allocation_facts_modified", "facts",
                                           "自动修订入口禁止删改必保留事实")]
                else:
                    _data = _cand
        elif scope:
            try:
                _data = vr.apply(original, scope, _data)
            except vr.DeclaredUnfixable as exc:
                _declared = True
                _last_problems = [_rec("lightweight_voice_declared_unfixable", str(x["id"]),
                                       str(x["reason"])[:240]) for x in exc.items]
            except ValueError as exc:
                _last_problems = [_rec("lightweight_voice_edit_rejected", "edits", str(exc))]
        remaining = None
        if not _last_problems:
            if not isinstance(_data, dict):
                _last_problems = [_rec("response_not_json", "", "回答不是可解析的 JSON 对象")]
            else:
                _backfill_fact_targets_from_carriers(_data)
                _plan, _last_problems, _structure_problems = _compile_current(_data)
                if _plan is not None:
                    _plan["prop_state_candidates"] = _anchors
                    _last_problems = list(
                        plan_acceptance_problems(_plan, novel_text, budget_max=budget_max) or []
                    )
                _struct_codes = {
                    str(p.get("code") or "") if isinstance(p, dict) else str(p or "")
                    for p in (_structure_problems or [])
                }
                if not _structure_problems or _struct_codes <= {"lightweight_fact_voice_uncovered"}:
                    remaining = vr.prepare(
                        _data, novel_text, scope["ids"] if scope else None,
                        budget_max=budget_max,
                    )
                    if remaining:
                        _last_problems.append(_rec("lightweight_voice_budget", "events",
                                                   _over_limits(remaining, budget_max=budget_max)))
                # R10.10-V-B4 (V1): when only carrier-repair-class blockers hide the plan,
                # Diagnostics can reveal additional facts even within the same repair family.
                if (
                    _plan is None
                    and _structure_problems
                    and _struct_codes <= pcr.CARRIER_REPAIR_CODES
                ):
                    _v1_probe = evaluate_lightweight_candidate(
                        _data,
                        novel_text,
                        scope_ids=scope["ids"] if scope else None,
                        budget_max=budget_max,
                        known_characters=_canonical_chars,
                        character_address_forms=_addr_forms,
                    )
                    _last_problems = _merge_diagnostics(_last_problems, _v1_probe)
                # R10.10-V-B4: 0-LLM deterministic rebinding (for truncated carriers and
                # pure same-event binding-uncovered) & legal sentence split before LLM repair.
                if isinstance(_data, dict) and _last_problems:
                    _rebindable_codes = {
                        "carrier_fact_voice_truncated",
                        "lightweight_fact_voice_uncovered",
                    }
                    _rebindable_probs = []
                    for p in _last_problems:
                        if not isinstance(p, dict):
                            continue
                        _pcode = str(p.get("code") or "")
                        if _pcode == "carrier_fact_voice_truncated":
                            _rebindable_probs.append(p)
                            continue
                        if _pcode != "lightweight_fact_voice_uncovered":
                            continue
                        _detail = p.get("detail")
                        if (
                            isinstance(_detail, dict)
                            and _detail.get("carrier_valid")
                            and _detail.get("candidate_beat_refs")
                            and not _detail.get("unmatched_quotes")
                        ):
                            _rebindable_probs.append(p)
                    if _rebindable_probs:
                        _rebound, _rebind_actions = pcr.try_deterministic_rebind_carrier_facts(
                            _data, _rebindable_probs, novel_text=novel_text,
                        )
                        if _rebound is not None and _rebind_actions:
                            _rb_plan, _rb_probs, _rb_struct = _compile_current(_rebound)
                            if _rb_plan is not None:
                                _rb_plan["prop_state_candidates"] = _anchors
                                _rb_probs = list(plan_acceptance_problems(_rb_plan, novel_text, budget_max=budget_max) or [])
                                _rb_rem = vr.prepare(_rebound, novel_text, scope["ids"] if scope else None, budget_max=budget_max)
                                if _rb_rem:
                                    _rb_probs.append(_rec("lightweight_voice_budget", "events",
                                                          _over_limits(_rb_rem, budget_max=budget_max)))
                                _old_rebindable = sum(
                                    1 for p in _last_problems
                                    if isinstance(p, dict) and str(p.get("code") or "") in _rebindable_codes
                                )
                                _new_rebindable = sum(
                                    1 for p in _rb_probs
                                    if isinstance(p, dict) and str(p.get("code") or "") in _rebindable_codes
                                )
                                _old_other = {
                                    _problem_identity(p) for p in _last_problems
                                    if isinstance(p, dict) and str(p.get("code") or "") not in _rebindable_codes
                                }
                                _new_other = {
                                    _problem_identity(p) for p in _rb_probs
                                    if isinstance(p, dict) and str(p.get("code") or "") not in _rebindable_codes
                                }
                                if _new_rebindable < _old_rebindable and _new_other <= _old_other:
                                    _data, _plan, _last_problems, _structure_problems, remaining = (
                                        _rebound, _rb_plan, _rb_probs, _rb_struct, _rb_rem,
                                    )
                            else:
                                _rb_struct_codes = {
                                    str(p.get("code") or "") if isinstance(p, dict) else str(p or "")
                                    for p in (_rb_struct or [])
                                }
                                if _rb_struct_codes <= pcr.CARRIER_REPAIR_CODES:
                                    _rb_probe = evaluate_lightweight_candidate(
                                        _rebound,
                                        novel_text,
                                        scope_ids=scope["ids"] if scope else None,
                                        budget_max=budget_max,
                                        known_characters=_canonical_chars,
                                        character_address_forms=_addr_forms,
                                    )
                                    _rb_rem = _rb_probe["voice_ctx"]
                                    _rb_probs = _merge_diagnostics(_rb_probs, _rb_probe)
                                    _old_rebindable = sum(
                                        1 for p in _last_problems
                                        if isinstance(p, dict)
                                        and str(p.get("code") or "") in _rebindable_codes
                                    )
                                    _new_rebindable = sum(
                                        1 for p in _rb_probs
                                        if isinstance(p, dict)
                                        and str(p.get("code") or "") in _rebindable_codes
                                    )
                                    _old_other = {
                                        _problem_identity(p) for p in _last_problems
                                        if isinstance(p, dict)
                                        and str(p.get("code") or "") not in _rebindable_codes
                                    }
                                    _new_other = {
                                        _problem_identity(p) for p in _rb_probs
                                        if isinstance(p, dict)
                                        and str(p.get("code") or "") not in _rebindable_codes
                                    }
                                    if (
                                        _new_rebindable < _old_rebindable
                                        and _new_other <= _old_other
                                    ):
                                        _data, _plan, _last_problems, _structure_problems, remaining = (
                                            _rebound, None, _rb_probs, _rb_struct, _rb_rem,
                                        )
                    _needs_det_split = (
                        isinstance(remaining, dict)
                        and any(
                            vr.row_unrepresentable(r)
                            for r in (remaining.get("rows") or [])
                        )
                    )
                    if _needs_det_split:
                        _split_cand, _split_rep = pcr.try_deterministic_legal_voice_split(
                            _data, novel_text, budget_max=budget_max,
                        )
                        if _split_cand is not None and _split_rep.get("split"):
                            _sp_plan, _sp_probs, _sp_struct = _compile_current(_split_cand)
                            if _sp_plan is not None:
                                _sp_plan["prop_state_candidates"] = _anchors
                                _sp_probs = list(plan_acceptance_problems(_sp_plan, novel_text, budget_max=budget_max) or [])
                            _sp_rem = vr.prepare(_split_cand, novel_text, scope["ids"] if scope else None, budget_max=budget_max)
                            if _sp_rem:
                                _sp_probs.append(_rec("lightweight_voice_budget", "events",
                                                      _over_limits(_sp_rem, budget_max=budget_max)))
                            _split_old_other = {
                                _problem_identity(p) for p in _last_problems
                                if isinstance(p, dict)
                                and str(p.get("code") or "") != "lightweight_voice_budget"
                            }
                            _split_new_other = {
                                _problem_identity(p) for p in _sp_probs
                                if isinstance(p, dict)
                                and str(p.get("code") or "") != "lightweight_voice_budget"
                            }
                            _old_unrepresentable_rows = sum(
                                1 for r in (remaining.get("rows") or [])
                                if vr.row_unrepresentable(r)
                            )
                            _new_unrepresentable_rows = sum(
                                1 for r in ((_sp_rem or {}).get("rows") or [])
                                if vr.row_unrepresentable(r)
                            )
                            if (
                                _sp_plan is not None
                                and _split_new_other <= _split_old_other
                                and (
                                    _new_unrepresentable_rows < _old_unrepresentable_rows
                                    or len(_sp_probs) < len(_last_problems)
                                    or _sp_rem is None
                                )
                            ):
                                _data, _plan, _last_problems, _structure_problems, remaining = (
                                    _split_cand, _sp_plan, _sp_probs, _sp_struct, _sp_rem,
                                )
        _codes = {str(x.get("code") or "") for x in _last_problems} - vr.VOICE_CODES
        _ids = {
            _problem_identity(x) for x in _last_problems
            if str(x.get("code") or "") not in vr.VOICE_CODES
        }
        _uncovered = {
            p.get("path") for p in _last_problems if p.get("code") == "lightweight_fact_voice_uncovered"
        }
        _new_uncovered = _uncovered - _base_uncovered
        _voice_cov_losses = (
            pcr.voice_coverage_losses(original, _data, novel_text)
            if (
                _action_kind == ACTION_VOICE_REPAIR
                and isinstance(original, dict)
                and isinstance(_data, dict)
                and isinstance(original.get("events"), list)
                and isinstance(_data.get("events"), list)
                and _data != original
            )
            else {}
        )
        if _action_kind == ACTION_VOICE_REPAIR and _new_uncovered and _data != original:
            # 一次压缩不能把原来已编译的事实改成未承载，再以坏稿作为补拍基线。
            _last_problems = [
                _rec("lightweight_voice_edit_regressed", "edits",
                     "声音修订后 voice_text 未覆盖其 claim 或 evidence，请保留原有事实及声音依据。"),
                *(p for p in _last_problems if p.get("path") in _new_uncovered),
            ]
            _data = original
            _plan = None
            remaining = None
        elif _action_kind == ACTION_VOICE_REPAIR and _voice_cov_losses:
            _loss_detail = "、".join(
                "F%d(%s)" % (fi, "、".join(sorted(terms)[:4]))
                for fi, terms in sorted(_voice_cov_losses.items())
            )
            _last_problems = [_rec(
                "lightweight_voice_edit_regressed", "edits",
                "声音修订丢失已覆盖事实词组：%s" % _loss_detail,
            )]
            _plan = None
            _data = original
            remaining = None
        elif _action_kind == ACTION_VOICE_REPAIR and _plan is not None and not _ids <= _base_ids:
            # R10.10-W3 P4: compare concrete problem identities, not code sets alone.
            _added_ids = sorted(_ids - _base_ids)
            _last_problems = [_rec(
                "lightweight_voice_edit_regressed", "edits",
                "修订后出现新问题：%s" % "、".join(f"{c}@{p}" for c, p, _fi, _k in _added_ids[:4]),
            )]
            _plan = None
            _data = original
            remaining = None
        elif (
            _action_kind == ACTION_CARRIER_REPAIR
            and isinstance(_data, dict)
            and isinstance(_data.get("events"), list)
            and _data != original
        ):
            if _original_indices and _plan is not None:
                paths = pcr.original_voice_paths(original, _data, _original_indices)
                _base_ids = _remap_voice_issues(_base_ids, paths)
            _cr_budget = pcr.evaluate_voice_budget_joint(_data, novel_text, budget_max=budget_max)
            if _base_budget_ok and not _cr_budget["feasible"]:
                _cr_voice_ctx = None
                _cr_handoff_reason = ""
                _only_voice_budget = bool(_last_problems) and all(
                    isinstance(problem, dict)
                    and str(problem.get("code") or "") in vr.VOICE_CODES
                    for problem in _last_problems
                )
                if _cr_budget.get("over_chapter"):
                    _cr_handoff_reason = "over_chapter"
                elif _n >= MAX_ATTEMPTS:
                    _cr_handoff_reason = "max_attempts"
                elif _use_va_v2:
                    _cr_handoff_reason = "va_v2"
                elif not _only_voice_budget:
                    _cr_handoff_reason = "non_budget_residual"
                else:
                    _cr_voice_ctx = vr.prepare(
                        _data, novel_text, None, budget_max=budget_max)
                    if _cr_voice_ctx is None:
                        _cr_handoff_reason = "vr_none"
                    elif _cr_voice_ctx.get("blocked"):
                        _cr_handoff_reason = "vr_blocked"
                    elif not pcr.filter_voice_repair_candidates(
                            _data, _cr_voice_ctx, novel_text):
                        _cr_handoff_reason = ("combo_search_capped" if _cr_voice_ctx.get("combo_search_capped")
                                              else "coverage_filter_empty")
                    else:
                        remaining = _checked_menu = _cr_voice_ctx
                if _cr_handoff_reason:
                    _last_problems = [_rec(
                        "carrier_repair_budget_regressed", "events",
                        "载体修订引入预算超限（%s；handoff=%s），已回滚保留原基线"
                        % (_cr_budget["reason"], _cr_handoff_reason),
                    )]
                    _plan = None
                    _data = original
                    remaining = None
            elif _plan is not None and not _ids <= _base_ids:
                _added_cr_ids = sorted(_ids - _base_ids)
                _last_problems = [_rec(
                    "carrier_repair_regressed", "facts",
                    "载体修订引入新问题：%s，已回滚保留原基线"
                    % "、".join(f"{c}@{p}" for c, p, _fi, _k in _added_cr_ids[:4]),
                )]
                _plan = None
                _data = original
                remaining = None
        if _action_kind not in (ACTION_VOICE_REPAIR, ACTION_CARRIER_REPAIR) and isinstance(_data, dict):
            # 每份全新整稿各自拥有一次 carrier_repair 机会。
            _carrier_repair_used = False
            _first_answer = _data          # 整稿（首答或重生成）才会成为局部修订基线
        # 单源路由：声音码走声音修订，可局部修补的载体问题走载体修订，其余回整稿重生成
        _carrier_diag = (pcr.classify_carrier_problems(_data, _last_problems)
                         if isinstance(_data, dict) and _last_problems else None)
        _carrier_voice_ctx = remaining
        _joint_budget = (
            pcr.evaluate_voice_budget_joint(_data, novel_text, budget_max=budget_max)
            if isinstance(_data, dict) and isinstance(_carrier_diag, dict) and _carrier_diag.get("eligible")
            else None
        )
        if isinstance(_carrier_diag, dict) and _carrier_diag.get("eligible") and _joint_budget is not None:
            _has_replan_required = False
            for _tgt in (_carrier_diag.get("targets") or []):
                if not isinstance(_tgt, dict):
                    continue
                _cf = pcr.classify_compound_fact_status(
                    _data, int(_tgt.get("fact_index") or 0),
                    budget_feasible=not bool(_joint_budget.get("over_chapter")),
                )
                _tgt["compound_priority"] = _cf.get("priority")
                if _cf.get("priority") == "replan_required":
                    _has_replan_required = True
            if _has_replan_required:
                _carrier_diag["eligible"] = False
                _carrier_diag["replan_required"] = True
        if (_carrier_voice_ctx is None and isinstance(_data, dict)
                and isinstance(_carrier_diag, dict) and _carrier_diag.get("eligible")):
            _carrier_voice_ctx = vr.prepare(_data, novel_text, None, budget_max=budget_max)
        _action = _decide_retry_action(
            _last_problems, _carrier_voice_ctx,
            carrier_diag=_carrier_diag, carrier_repair_used=_carrier_repair_used,
        )
        if _action == ACTION_VOICE_REPAIR and scope is None and _n < MAX_ATTEMPTS:
            if _use_va_v2:
                allocation = va.build_voice_choices(
                    _data, novel_text, limits=_va_limits(_data), allow_drop_facts=False)
                if any(vr.row_unrepresentable(row) and not allocation["voices"][row["id"]]["units"]
                       for row in _carrier_voice_ctx["rows"]):
                    _action = ACTION_REGENERATE
                else:
                    _carrier_voice_ctx["allocation"] = allocation
            elif (_carrier_voice_ctx is not _checked_menu
                  and not pcr.filter_voice_repair_candidates(_data, _carrier_voice_ctx, novel_text)):
                _action = ACTION_REGENERATE
                capped = _carrier_voice_ctx.get("combo_search_capped")
                reason = ("候选组合搜索已达上限，未验证出保留事实的可行组合" if capped else
                          "现有声音菜单无法同时满足时长和已覆盖的事实，请重新选择完整原文与承载节拍")
                _carrier_voice_ctx["blocked"].append(
                    {"id": "*", "code": "combo_search_capped" if capped else "menu_infeasible", "reason": reason})
            if (_action == ACTION_VOICE_REPAIR and MAX_ATTEMPTS - _n <= 1
                    and _needs_separate_carrier_turn(_last_problems, _carrier_voice_ctx)):
                _action = ACTION_REGENERATE
        _regen_voice_ctx = remaining or _carrier_voice_ctx
        if (
            _action == ACTION_REGENERATE
            and remaining is None
            and isinstance(_carrier_voice_ctx, dict)
            and not any(str((p or {}).get("code") or "") == "lightweight_voice_budget" for p in _last_problems)
        ):
            _last_problems.append(
                _rec("lightweight_voice_budget", "events",
                     _over_limits(_carrier_voice_ctx, budget_max=budget_max))
            )
        if _action == ACTION_CARRIER_REPAIR:
            original, carrier_scope, _base_codes, _base_ids = _data, _carrier_diag, _codes, _ids
            _carrier_base_problems = list(_last_problems)
            _base_budget_ok = bool(_joint_budget.get("feasible")) if isinstance(_joint_budget, dict) else False
            scope = None
            res["revision"]["scope"] = "carrier_" + str(_carrier_diag.get("kind") or "repair")
        elif _action == ACTION_VOICE_REPAIR and scope is None:
            original, scope, _base_codes, _base_ids = _data, (remaining or _carrier_voice_ctx), _codes, _ids
            _base_uncovered = _uncovered
            _first_ids = scope["ids"] if isinstance(scope, dict) else []
            res["revision"]["scope"] = scope["scope"] if isinstance(scope, dict) else ""
        elif _action_kind == ACTION_VOICE_REPAIR and _action != ACTION_REGENERATE and _plan is not None:
            # 声音修订轮的合法结果成为基线（无残余即完成，有残余则记录进展并报残余）；
            # 编号沿用首答，本整稿链内只允许这一次声音修订
            res["revision"]["voice_progress"].append(
                {"round": _n, "from_sec": scope["seconds"],
                 "to_sec": remaining["seconds"] if remaining else vr.total(vr.voices(_data))})
            original, _base_codes, _base_ids, scope = _data, _codes, _ids, remaining
            if remaining:
                res["revision"]["scope"] = remaining["scope"]
            else:
                _voice_done = True
        if _plan is not None and (scope is None or _data is original):
            _last_plan = _plan
        _schema_issues: list[str] = []
        _facts_max = LIGHTWEIGHT_SCHEMA["schema"]["properties"]["facts"].get("maxItems")
        if (isinstance(_data, dict) and isinstance(_data.get("facts"), list)
                and isinstance(_facts_max, int) and len(_data["facts"]) > _facts_max):
            _schema_issues.append(f"facts_exceeds_maxItems({len(_data['facts'])}>{_facts_max})")
        _kind = "ok" if (_plan is not None and not _last_problems) else "illegal"
        _round_problems = list(_last_problems)
        if _action == ACTION_REGENERATE and _regen_voice_ctx and _regen_voice_ctx.get("blocked"):
            _round_problems = _round_problems + _blocked_stop(_regen_voice_ctx)

        _deadline_hit = _dl is not None and time.monotonic() >= _dl
        _final_next = _action
        _stop_now = False
        if _deadline_hit:
            _final_next = "stop"
            _stop_now = True
        elif _kind == "ok":
            _final_next = "accept"
            _stop_now = True
        elif _action == ACTION_REGENERATE and _action_kind == ACTION_VOICE_REPAIR and _plan is None:
            if _n >= MAX_ATTEMPTS or _declared:
                _final_next = "stop"
                _stop_now = True
        elif _action == ACTION_REGENERATE:
            if _n >= MAX_ATTEMPTS:
                _final_next = "stop"
                _stop_now = True
        elif _action == ACTION_CARRIER_REPAIR:
            if _n >= MAX_ATTEMPTS or _declared:
                _final_next = "stop"
                _stop_now = True
        elif (_action_kind == ACTION_VOICE_REPAIR and _plan is not None
              and not _declared and not _voice_done and _n < MAX_ATTEMPTS):
            _final_next = ACTION_REGENERATE
        elif _action_kind == ACTION_VOICE_REPAIR or _declared or _voice_done:
            _final_next = "stop"
            _stop_now = True

        if not _stop_now and _n >= MAX_ATTEMPTS:
            _final_next = "stop"
            _stop_now = True

        _write_round(_archive, _n, _kind, _cid, _round_problems, _plan,
                     action=_action_kind, next_action=_final_next,
                     schema_issues=_schema_issues)
        # R10.10-V-B3 (V5, T10/T11): track non-freezable best_candidate metadata & voice-set oscillation.
        _osc_this_round = False
        if isinstance(_data, dict) and isinstance(_data.get("events"), list):
            _vfp = _voice_set_fingerprint(_data)
            _vsec = round(
                float(_regen_voice_ctx.get("seconds"))
                if isinstance(_regen_voice_ctx, dict) and _regen_voice_ctx.get("seconds") is not None
                else float(vr.total(vr.voices(_data))),
                2,
            )
            if _vfp and _vfp in _seen_voice_fps:
                _osc_this_round = True
                _osc_rec = {
                    "round": _n,
                    "matched_round": _seen_voice_fps[_vfp],
                    "voice_sec": _vsec,
                }
                _voice_oscillations.append(_osc_rec)
                _generation_context["oscillation_count"] = len(_voice_oscillations)
                _note_osc = (
                    f"第 {_n} 轮与第 {_seen_voice_fps[_vfp]} 轮的声音正文集合完全重复"
                    f"（约 {_vsec:.2f}s），请改选更精炼或结构不同的原文句群避免回退振荡。"
                )
                if _note_osc not in _generation_context["notes"]:
                    _generation_context["notes"].append(_note_osc)
            elif _vfp:
                _seen_voice_fps[_vfp] = _n
            _cand_meta = {
                "round": _n,
                "action": _action_kind,
                "problems_count": len(_last_problems),
                "codes": sorted({str(x.get("code") or "") for x in _last_problems}),
                "voice_sec": _vsec,
                "fact_count": len(_data.get("facts") or []) if isinstance(_data.get("facts"), list) else 0,
            }
            if _best_candidate is None:
                _best_candidate = _cand_meta
            else:
                _old_key = (_best_candidate["problems_count"], _best_candidate["voice_sec"])
                _new_key = (_cand_meta["problems_count"], _cand_meta["voice_sec"])
                # Never reward dropping facts to look "better".
                if _new_key < _old_key and _cand_meta["fact_count"] >= _best_candidate["fact_count"]:
                    _best_candidate = _cand_meta
            _generation_context["best_summary"] = dict(_best_candidate)
        _cand_codes = {str(x.get("code") or "") for x in _round_problems if isinstance(x, dict) and (x or {}).get("code")}
        _prev_codes_set = set(_prev_round_codes)
        _resolved_codes = sorted(_prev_codes_set - _cand_codes) if _n > 1 else []
        _introduced_codes = sorted(_cand_codes - _prev_codes_set) if _n > 1 else []
        _affected_facts = sorted({
            str(x.get("path") or "") for x in _round_problems
            if isinstance(x, dict) and str(x.get("path") or "")
        })
        _rollback_reason = ""
        for _xp in _round_problems:
            if not isinstance(_xp, dict):
                continue
            _xc = str(_xp.get("code") or "")
            if _xc in ("lightweight_voice_edit_regressed", "carrier_repair_budget_regressed", "carrier_repair_regressed"):
                _rollback_reason = str(_xp.get("reason") or _xc)[:240]
                break
        _net_progress = (
            _kind == "ok"
            or (_prev_round_count is not None and len(_round_problems) < _prev_round_count)
        )
        _is_fixed_baseline_repair = (
            _action_kind in (ACTION_VOICE_REPAIR, ACTION_CARRIER_REPAIR)
            and _round_baseline_obj is not None
        )
        _cur_digest_src = _round_baseline_obj if _is_fixed_baseline_repair else _data
        try:
            _cur_digest = hashlib.sha256(
                json.dumps(_cur_digest_src, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()[:16] if isinstance(_cur_digest_src, dict) else ""
        except (TypeError, ValueError):
            _cur_digest = ""
        _cur_sig = tuple(sorted(str(x.get("code") or "") for x in _round_problems if isinstance(x, dict)))
        _stagnation_key = (_cur_digest, _cur_sig, _action_kind)
        if (
            not _stop_now
            and _kind != "ok"
            and not _net_progress
            and (_is_fixed_baseline_repair or stop_on_stagnation)
            and _prev_stagnation_key is not None
            and _stagnation_key == _prev_stagnation_key
        ):
            _stagnation_stop = True
            _final_next = "stop"
            _stop_now = True
        _prev_stagnation_key = _stagnation_key
        _prev_round_codes = _cand_codes
        _prev_round_count = len(_round_problems)
        _conv_entry = {
            "round": _n,
            "baseline_problem_codes": _baseline_problem_codes,
            "repair_scope": _round_scope_label,
            "resolved_codes": _resolved_codes,
            "introduced_codes": _introduced_codes,
            "affected_facts": _affected_facts,
            "rollback_reason": _rollback_reason,
            "remaining_attempts": max(0, MAX_ATTEMPTS - _n),
        }
        res["revision"]["convergence"].append(_conv_entry)
        _attempts.append({"code": _kind, "call_id": _cid,
                          "problems": [str(x.get("code") or "") for x in _round_problems],
                          "action": _action_kind,
                          "next_action": _final_next,
                          **_conv_entry,
                          **({"schema_issues": _schema_issues} if _schema_issues else {})})
        if _stop_now:
            if _action == ACTION_REGENERATE and _regen_voice_ctx and _regen_voice_ctx.get("blocked"):
                _last_problems = _last_problems + _blocked_stop(_regen_voice_ctx)
            break
        if _final_next == ACTION_REGENERATE:
            if _action == ACTION_REGENERATE and _regen_voice_ctx and _regen_voice_ctx.get("blocked"):
                _last_problems = _last_problems + _blocked_stop(_regen_voice_ctx)
            _cur_regen_codes = {str(x.get("code") or "") for x in _last_problems if (x or {}).get("code")}
            _ceiling_val = float(_regen_voice_ctx.get("ceiling") or 0) if isinstance(_regen_voice_ctx, dict) else 0.0
            _seconds_val = float(_regen_voice_ctx.get("seconds") or 0) if isinstance(_regen_voice_ctx, dict) else 0.0
            _unrep_count = sum(
                1 for r in (_regen_voice_ctx.get("rows") or [])
                if vr.row_unrepresentable(r)
            ) if isinstance(_regen_voice_ctx, dict) else 0
            _has_chapter_blocker = any(
                str((b or {}).get("id") or "") == "*"
                and (
                    str((b or {}).get("code") or "") not in ("menu_infeasible", "combo_search_capped")
                    or (_ceiling_val > 0 and _seconds_val > _ceiling_val + 10.0)
                )
                for b in ((_regen_voice_ctx or {}).get("blocked") or [])
                if isinstance(b, dict)
            )
            _has_itemized_unrep = "budget_unrepresentable" in _cur_regen_codes
            _cur_regen_persistent_ids: set[tuple[str, str]] = set()
            for _xp in _last_problems:
                if not isinstance(_xp, dict):
                    continue
                _xc = str(_xp.get("code") or "")
                if _xc not in _persistent_unanchor_codes:
                    continue
                if _xc == "lightweight_voice_budget":
                    if (_ceiling_val > 0 and _seconds_val > _ceiling_val) or not _has_itemized_unrep:
                        _cur_regen_persistent_ids.add((_xc, "chapter_or_only"))
                else:
                    _xkey = str((_xp.get("limits") or {}).get("source_text") or _xp.get("path") or "")
                    _cur_regen_persistent_ids.add((_xc, _xkey))
            # A new overlong line can produce exactly the same diagnostic codes.
            # Use the same line identity for both repeat guards.
            _cur_regen_sig = (
                tuple(sorted(str(x.get("code") or "") for x in _last_problems)),
                frozenset(_cur_regen_persistent_ids),
            )
            _exact_repeat = _cur_regen_sig == _prev_regen_sig
            _persistent_repeat = bool(_prev_regen_persistent_ids & _cur_regen_persistent_ids)
            _budget_severe_over = (
                "lightweight_voice_budget" in _cur_regen_codes
                and isinstance(_regen_voice_ctx, dict)
                and (
                    (_ceiling_val > 0 and _seconds_val > _ceiling_val + 10.0)
                    or _unrep_count >= 3
                    or _has_chapter_blocker
                )
            )
            # An accepted partial repair is the next baseline. Never anchor to
            # a rejected patch (even when one rollback record replaced many errors);
            # fall back to the clean pre-carrier `original` outline (with baseline +
            # rejection feedback) unless unanchor safety guards fire.
            _discard_carrier = _action_kind == ACTION_CARRIER_REPAIR and (
                _plan is None or not _net_progress or not _original_indices
            )
            _regen_problems = _last_problems
            if _discard_carrier:
                _valid_original = (
                    isinstance(original, dict)
                    and isinstance(original.get("events"), list)
                    and bool(original.get("events"))
                )
                if _valid_original and not (_exact_repeat or _persistent_repeat or _budget_severe_over):
                    _prev_doc = original
                    _merged: list = []
                    _seen_keys: set[tuple[str, str, str]] = set()
                    for _item in (*_carrier_base_problems, *_last_problems):
                        if not isinstance(_item, dict):
                            continue
                        _key = (
                            str(_item.get("code") or ""),
                            str(_item.get("path") or ""),
                            str(_item.get("reason") or ""),
                        )
                        if _key not in _seen_keys:
                            _seen_keys.add(_key)
                            _merged.append(_item)
                    if _merged:
                        _regen_problems = _merged
                else:
                    _prev_doc = None
            elif _exact_repeat or _persistent_repeat or _budget_severe_over or _osc_this_round:
                _prev_doc = None
            else:
                _prev_doc = _data if isinstance(_data, dict) else original
            _prev_regen_sig = _cur_regen_sig
            _prev_regen_persistent_ids = _cur_regen_persistent_ids
            _reset_regenerate_state(
                _regen_voice_ctx, previous_outline=_prev_doc, schema_issues=_schema_issues,
                problems=_regen_problems,
            )
            continue
    else:
        if scope and scope.get("blocked") and _last_problems:
            _last_problems = _last_problems + _blocked_stop(scope)
    res["plan"] = _last_plan
    _pending = (_claim_pending(_first_answer, original, _first_ids)
                if original is not None and original is not _first_answer else [])
    res["revision"]["claim_pending"] = _pending
    res["revision"]["best_candidate"] = _best_candidate
    res["revision"]["voice_oscillations"] = _voice_oscillations
    res["revision"]["generation_context"] = _generation_context
    res["acceptance"] = {"problems": problem_records(_last_problems),
                         "codes": sorted({str(x.get("code") or "") for x in _last_problems}),
                         "residual_class": "none" if not _last_problems else "content",
                         "residual": residual_report(_last_problems, _pending),
                         "verdict": "ok" if not _last_problems else "blocked"}
    if _deadline_hit:
        return _fail(res, "deadline_exhausted",
                     "规划截止时刻已到（已尝试 %d 次）" % len(_attempts),
                     problems=_last_problems, attempts=_attempts)
    if _stagnation_stop:
        _round_summary = "、".join(
            f"R{i}[{','.join(a.get('problems') or []) or 'ok'}→{a.get('next_action', '')}]"
            for i, a in enumerate(_attempts, 1)
        )
        _head_msg = "；".join(str(x.get("reason") or x.get("code")) for x in _last_problems[:3])
        return _fail(
            res, "stagnation_no_progress",
            f"轻量大纲连续 2 轮同基线同问题同策略无净进展，提前止损（已尝试 {len(_attempts)} 次）："
            f"{_head_msg}（逐轮：{_round_summary}）",
            problems=_last_problems, attempts=_attempts,
        )
    if _last_problems or _last_plan is None:
        _round_summary = "、".join(
            f"R{i}[{','.join(a.get('problems') or []) or 'ok'}→{a.get('next_action', '')}]"
            for i, a in enumerate(_attempts, 1)
        )
        _head_msg = "；".join(str(x.get("reason") or x.get("code")) for x in _last_problems[:3])
        _detail_msg = f"轻量大纲 {len(_attempts)} 次回答都未通过确定性校验：{_head_msg}"
        if len(_attempts) > 1 and _round_summary:
            _detail_msg += f"（逐轮：{_round_summary}）"
        return _fail(res, "outline_invalid",
                     _detail_msg,
                     problems=_last_problems, attempts=_attempts)
    res.update(executable=True, failure=None)
    res["revision"]["stop_reason"] = "ok"
    if _cpath is not None:
        _err = _write_cache(_cpath, _key, _last_plan)
        res["cache"]["written"] = not _err
        res["cache"]["write_error"] = _err or None
    return res


def _write_round(writer, round_no, kind, call_id, problems, plan_out, *,
                 action: str = "", next_action: str = "",
                 schema_issues: list | None = None) -> None:
    if writer is None:
        return
    try:
        writer({"phase": "lightweight_outline", "round": round_no, "kind": kind,
                "call_id": str(call_id or ""), "action": action,
                "next_action": next_action,
                "schema_issues": list(schema_issues or []),
                "plan_in": None, "plan_out": plan_out,
                "problems_out": list(problems or [])})
    except Exception as _exc:                                         # noqa: BLE001
        print("[WARN] 轻量大纲留档失败（证据缺失，裁决不受影响）：%s" % _exc)


__all__ = ["PLAN_MODE_ENV", "PLAN_MODES", "PLAN_MODE_LEGACY", "PLAN_MODE_LIGHTWEIGHT",
           "CONTRACT_VERSION", "MAX_ATTEMPTS", "LIGHTWEIGHT_SCHEMA", "plan_mode_setting",
           "preflight_problems", "identity_problems", "answer_problems", "build_view",
           "build_plan", "compile_reallocated_plan", "correct_plan_sources",
           "rebind_plan_carriers", "dialogue_speakers", "cache_path_for",
           "generate_lightweight_outline_result"]

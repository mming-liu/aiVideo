# -*- coding: utf-8 -*-
"""S04：发声执行契约的**请求侧**消费（提示块、帧要求、身份摘要、预检）.

`shared.speech_execution` 只做契约解析与判定；本模块把同一份 `resolve_speech_execution`
读数翻译成请求侧需要的东西，且**不新增判据**：

- `prompt_block()`：最终视频提示末尾的「发声执行」块（发声顺序 + 口型要求 + 占嘴区间）；
- `shot_speech_digest()` / `execution_digest()`：**确定性**摘要，用于缓存与冻结请求身份；
- `problems_for_shot()` / `speech_shot_verdict()`：`--plan-only` 的逐镜阻断/记录口径；
- `three_way_report()`：源结构（windows/mouth_blocks 原样）、渲染片段、provider 最终提示
  的三方一致性记录。

**旧稿零行为变化**：`status != resolved` 时提示块为空串、摘要为空串、逐镜报告只记状态，
不产生任何口型/占嘴要求。纯函数、无 I/O、无模型调用。
"""
from __future__ import annotations

import copy

from shared import speech_execution as se
from shared.enhancement_io import canonical_json_digest, sha256_text

#: 最终提示里的发声块标题。provider 压缩按它整块切出，**不参与句级截断**。
MARKER = "【发声执行】"

def _shot_entry(execution, shot_index) -> dict:
    shots = (execution or {}).get("shots") or {}
    entry = shots.get(shot_index)
    if entry is None:
        entry = shots.get(str(shot_index))
    return entry if isinstance(entry, dict) else {}


def _ordered(entry: dict) -> tuple:
    windows = sorted((dict(w) for w in (entry.get("windows") or [])
                      if isinstance(w, dict)),
                     key=lambda w: (float(w.get("start_sec") or 0),
                                    float(w.get("end_sec") or 0),
                                    str(w.get("voice_ref") or "")))
    blocks = sorted((dict(b) for b in (entry.get("mouth_blocks") or [])
                     if isinstance(b, dict)),
                    key=lambda b: (float(b.get("start_sec") or 0),
                                   float(b.get("end_sec") or 0),
                                   str(b.get("actor") or "")))
    return windows, blocks


# ---------------------------------------------------------------------------
# 提示块
# ---------------------------------------------------------------------------
def request_lines(execution: dict, shot_index) -> list[str]:
    """该镜的发声要求行（结构里已有的事实，不生成听者表现/不写台词）."""
    if str((execution or {}).get("status") or "") != se.STATUS_RESOLVED:
        return []
    entry = _shot_entry(execution, shot_index)
    windows, blocks = _ordered(entry)
    if not windows and not blocks:
        return []

    order: list[tuple] = []
    for block in blocks:
        order.append((float(block["start_sec"]), 0,
                      "%s 在 %.2f–%.2fs 占嘴（%s），不张口" % (
                          block.get("actor") or "（未知）",
                          float(block["start_sec"]), float(block["end_sec"]),
                          block.get("reason") or "动作占嘴")))
    for window in windows:
        ref = str(window.get("voice_ref") or "")
        who = str(window.get("speaker") or "").strip() or "（旁白）"
        start = float(window["start_sec"])
        end = float(window["end_sec"])
        delivery = str(window.get("voice_delivery") or "")
        mouth = str(window.get("mouth_visibility") or "")
        if delivery == se.DELIVERY_SPOKEN and mouth == se.MOUTH_VISIBLE:
            order.append((start, 1, "%s 在 %.2f–%.2fs 开口说 %s" % (who, start, end, ref)))
        elif delivery == se.DELIVERY_SPOKEN:
            order.append((start, 1, "%s 在 %.2f–%.2fs 发声（%s，嘴部%s），不做口型要求" % (
                who, start, end, ref, mouth or "未知")))
        elif delivery == se.DELIVERY_INNER:
            order.append((start, 1, "%s 在 %.2f–%.2fs 为心声（%s），画内人物不因此张口" % (
                who, start, end, ref)))
        elif delivery == se.DELIVERY_NARRATION:
            order.append((start, 1, "叙述旁白 %s 在 %.2f–%.2fs，画内人物不因此张口" % (
                ref, start, end)))

    order.sort(key=lambda item: (item[0], item[1], item[2]))
    lines: list[str] = []
    if order:
        lines.append("发声顺序：" + "；".join(item[2] for item in order) + "。")

    lip_windows = [w for w in windows
                   if str(w.get("voice_delivery") or "") == se.DELIVERY_SPOKEN
                   and str(w.get("mouth_visibility") or "") == se.MOUTH_VISIBLE]
    if lip_windows:
        parts = ["%s 在 %.2f–%.2fs" % (
            str(w.get("speaker") or "").strip() or "（旁白）",
            float(w["start_sec"]), float(w["end_sec"])) for w in lip_windows]
        lines.append("口型要求：%s 开口；其余时段保持闭口，不提前张口、不延后收口。"
                     % "、".join(parts))
    if any(str(w.get("voice_delivery") or "") in
           (se.DELIVERY_INNER, se.DELIVERY_NARRATION) for w in windows):
        lines.append("心声/旁白不要求口型：画内人物不得因这类声音做开口或念白动作。")
    if blocks:
        lines.append("占嘴约束：" + "；".join(
            "%s 在 %.2f–%.2fs（%s）不得实际开口" % (
                b.get("actor") or "（未知）", float(b["start_sec"]),
                float(b["end_sec"]), b.get("reason") or "动作占嘴") for b in blocks) + "。")

    # 契约自带的逐窗口事实（谁、区间、嘴部可见性、同步等级）原样附上，
    # 与上面的顺序/口型要求同一份读数，避免两套文案各说各话。
    lines.extend(se.render_windows(execution, shot_index))
    return lines


def prompt_block(execution: dict, shot_index) -> str:
    """最终提示末尾的发声执行块；无契约/无该镜事实时返回空串."""
    lines = request_lines(execution, shot_index)
    if not lines:
        return ""
    return MARKER + "\n" + "\n".join("· " + line for line in lines)


def split_prompt_block(prompt: str) -> tuple:
    """把**末尾**的发声块切出 → `(正文, 块)`；块为空时原样返回.

    与 `shared.video_prompt_system.split_reference_block` 同一思路：块必须整块保留，
    句级压缩/硬截断都不得碰到内部字符。
    """
    text = str(prompt or "")
    cut = text.rfind("\n" + MARKER)
    if cut < 0 and text.startswith(MARKER):
        cut = 0
    if cut < 0:
        return text, ""
    if cut == 0:
        return "", text
    return text[:cut], text[cut:]


# ---------------------------------------------------------------------------
# 身份摘要
# ---------------------------------------------------------------------------
def _voice_facts(execution: dict, refs) -> dict:
    voices = (execution or {}).get("voices") or {}
    out = {}
    for ref in sorted(refs):
        record = voices.get(ref) if isinstance(voices, dict) else None
        if not isinstance(record, dict):
            continue
        out[ref] = {key: record.get(key) for key in
                    ("kind", "speaker", "voice_delivery", "text", "unit_uid")}
    return out


def shot_speech_digest(execution: dict, shot_index) -> str:
    """该镜发声事实的确定性短摘要；非 `resolved` ⇒ 空串（旧身份不变）."""
    if str((execution or {}).get("status") or "") != se.STATUS_RESOLVED:
        return ""
    entry = _shot_entry(execution, shot_index)
    windows, blocks = _ordered(entry)
    if not windows and not blocks:
        return ""
    refs = {str(w.get("voice_ref") or "") for w in windows}
    payload = {
        "schema": (execution or {}).get("schema"),
        "version": (execution or {}).get("version"),
        "status": se.STATUS_RESOLVED,
        "shots": {str(shot_index): {
            "windows": [{
                key: w.get(key) for key in
                ("voice_ref", "text_span", "start_sec", "end_sec",
                 "speaker_visibility", "mouth_visibility", "sync_requirement",
                 "voice_delivery", "speaker", "text")
            } for w in windows],
            "mouth_blocks": [{
                key: b.get(key) for key in ("actor", "start_sec", "end_sec", "reason")
            } for b in blocks],
        }},
        "voices": _voice_facts(execution, refs),
    }
    return canonical_json_digest(payload)[:16]


def execution_digest(execution: dict) -> str:
    """整份发声执行的确定性短摘要；非 `resolved` ⇒ 空串."""
    if str((execution or {}).get("status") or "") != se.STATUS_RESOLVED:
        return ""
    shots = (execution or {}).get("shots") or {}
    per_shot = {str(index): shot_speech_digest(execution, index)
                for index in sorted(shots, key=str)}
    payload = {
        "schema": (execution or {}).get("schema"),
        "version": (execution or {}).get("version"),
        "status": se.STATUS_RESOLVED,
        "shots": per_shot,
    }
    return canonical_json_digest(payload)[:16]


# ---------------------------------------------------------------------------
# 逐镜预检（Step02b --plan-only）
# ---------------------------------------------------------------------------
def problems_for_shot(execution: dict, problems, shot_index) -> list:
    """属于该镜的问题：带 `shot_index` 的直接归属；声音级问题按承载镜头归属."""
    out: list = []
    shots = (execution or {}).get("shots") or {}
    for problem in (problems or []):
        if not isinstance(problem, dict):
            continue
        owner = problem.get("shot_index")
        if owner is not None:
            if str(owner) == str(shot_index):
                out.append(problem)
            continue
        ref = problem.get("voice_ref")
        if ref:
            carriers = {
                str(index) for index, entry in shots.items()
                if any(str(w.get("voice_ref") or "") == str(ref)
                       for w in (entry.get("windows") or []))
            }
            if carriers and str(shot_index) not in carriers:
                continue
        out.append(problem)
    return out


def _brief(problem: dict) -> dict:
    return {
        "code": problem.get("code"),
        "shot_index": problem.get("shot_index"),
        "voice_ref": problem.get("voice_ref"),
        "path": problem.get("path"),
        "severity": problem.get("severity"),
        "reason": problem.get("reason") or problem.get("message") or "",
    }


def speech_shot_verdict(execution: dict, problems, shot_index) -> dict:
    """该镜的发声预检结论：reject ⇒ blocked；advisory 只记录."""
    hits = problems_for_shot(execution, problems, shot_index)
    rejected = [_brief(p) for p in hits if p.get("severity") == se.SEVERITY_REJECT]
    advisories = [_brief(p) for p in hits if p.get("severity") != se.SEVERITY_REJECT]
    return {
        "status": (execution or {}).get("status") or "",
        "digest": shot_speech_digest(execution, shot_index),
        "blocked": bool(rejected),
        "rejected": rejected,
        "advisories": advisories,
    }


# ---------------------------------------------------------------------------
# 三方一致性报告
# ---------------------------------------------------------------------------
def source_structure(script: dict, shot_index) -> dict:
    """脚本里该镜 `speech` 块的**原样**结构（未解析、未规范化）."""
    shot = None
    for item in (script or {}).get("shots") or []:
        if isinstance(item, dict) and str(item.get("index")) == str(shot_index):
            shot = item
            break
    block = (shot or {}).get("speech")
    if not isinstance(block, dict):
        return {"present": False, "windows": [], "mouth_blocks": []}
    return {
        "present": True,
        "windows": copy.deepcopy(block.get("windows") or []),
        "mouth_blocks": copy.deepcopy(block.get("mouth_blocks") or []),
    }


def three_way_report(script: dict, execution: dict, shot_index, *,
                     final_prompt: str = "", provider_prompt: str | None = None,
                     provider_available: bool = False) -> dict:
    """源结构 / 渲染片段 / provider 最终提示的三方记录（不一致显式列出）."""
    block = prompt_block(execution, shot_index)
    source = source_structure(script, shot_index)
    final = str(final_prompt or "")
    provider = str(provider_prompt or "") if provider_available else ""
    mismatches: list[dict] = []
    if block:
        if not final:
            mismatches.append({"code": "speech_final_prompt_unavailable"})
        elif block not in final:
            mismatches.append({"code": "speech_block_missing_in_final_prompt"})
        if provider_available:
            if not provider:
                mismatches.append({"code": "speech_provider_prompt_unavailable"})
            elif block not in provider:
                mismatches.append({"code": "speech_block_missing_in_provider_prompt"})
    elif source.get("present"):
        mismatches.append({"code": "speech_rendered_block_empty"})
    report = {
        "status": (execution or {}).get("status") or "",
        "digest": shot_speech_digest(execution, shot_index),
        "source": source,
        "rendered_lines": request_lines(execution, shot_index),
        "rendered_block": block,
        "prompt_len": len(final),
        "final_prompt_len": len(final),
        "final_prompt_sha256": sha256_text(final) if final else "",
        "speech_block_present": bool(block) and block in final,
        "provider_prompt_available": bool(provider_available and provider),
        "provider_prompt_len": len(provider) if provider else None,
        "provider_prompt_sha256": sha256_text(provider) if provider else None,
        "provider_speech_block_present": (
            bool(block) and block in provider if provider else None),
        "mismatches": mismatches,
        "consistent": not mismatches,
    }
    return report


__all__ = [
    "MARKER", "request_lines", "prompt_block", "split_prompt_block",
    "shot_speech_digest", "execution_digest",
    "problems_for_shot", "speech_shot_verdict",
    "source_structure", "three_way_report",
]

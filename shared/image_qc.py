"""图片视觉质检 — OpenCode Go 视觉通道（deepseek-v4.1-flash 直接看图）.

在 step02a 帧生成后对首帧/尾帧/关键帧做内容级质检（人数/角色复制/锚点问答/图文一致性），
结果写 sidecar；视频 QC（step02_video_gen/video_qc.py）对抽帧复用同一入口。

渠道：`QC_PROVIDER` 只支持 `opencode`（默认）与 `off`。2026-11-02 用户决定图片 QC 只走
OpenCode Go；2026-11-21 删除了旧的 ds-vision-skill router 子进程与 agnes/dashscope/ark
视觉链（`.agents/skills/ds-vision-skill`），其他取值返回 ok=False 的显式失败结果。

软失败原则：调用失败 / 解析失败 → QcResult(ok=False)，不阻断流水线，也不写成 clean。

sidecar 契约（与 step02_video_gen/submit_poll.py 的 _check_keyframe_hallucination 兼容）：
    {"has_hallucination": bool, "issues": [{"category","description","severity"}]}

Q04 模块化拆分（无破坏性，2026-12）：本文件保留为薄 facade，实现按职责拆到
`shared/image_qc_parts/`，并在此重新导出基线全部模块级符号（含测试引用/桩化的私有名）：

- `contract_and_sidecar`：QcIssue/QcResult、契约版本与指纹、请求快照、图片身份、
  qc_state 状态机、sidecar 读写；
- `vlm_client`：OpenCode Go 视觉通道（单图/多图 data URL）、受管会话/HTTP 重试、
  grounding 实体检测、二值问答传输；
- `prompting`：build_qc_prompt、parse_verdict、第 3 层语义 QC 入口；
- `legacy_rules`：人数/角色复制/动作对账、claim 检查、修复计划、targeted questions；
- `deterministic_probes`：bbox 几何校验与局部修复选区选择器（零模型纯函数）；
- `compare_v2`：默认图片 QC 路径——单次多图对比画布、严格 JSON 判定解析与
  单次调用入口（显式 `QC_IMAGE_MODE=legacy` 时仍走基线三层路径）。

Q05 模式开关：`QC_IMAGE_MODE`（默认 `compare_v2`）。`compare_v2` = 参考图/上游
基准帧/待检帧拼成一张对比画布后**单次** VLM 调用判定（取代 legacy 的 3 次单图
调用）；`legacy` = 基线三层单图路径，仅在显式 `QC_IMAGE_MODE=legacy` 时选择，
行为与指纹与 bc24b15 逐字节一致。模式标识写入
`current_qc_rule_version()`，跨模式旧 sidecar 自动判 qc_stale。未知取值显式
`ok=False`，不静默回退。

monkeypatch 兼容：tests 仍按名桩化 facade 属性（maybe_qc_sync / _semantic_qc /
_detect_entities / _ask_yes_no / _opencode_vision_chat / _opencode_vision_chat_multi /
_get_qc_session / should_run_qc / write_sidecar / qc_state / frame_identity /
read_sidecar / read_frame_request_snapshot / build_targeted_questions /
build_qc_prompt / build_repair_plan / _ark_image_data_url / compare_v2_qc /
compose_qc_comparison_sheet / QC_ENABLED / QC_WRITE_CRITICAL / QC_PROMPT_VERSION /
QC_IMAGE_MODE / _PERSON_TOLERANCE / os.replace / time.sleep 等）。parts 内部对
可打桩符号一律经 image_qc_parts._facade 在调用时动态解析，禁止模块级 from-import
绑死，否则桩不会生效。
"""

from __future__ import annotations

# ── 兼容命名空间：保留基线的模块级 import 属性（tests 直接经 facade 桩化/读取）──
import base64  # noqa: F401  # 基线模块属性，外部诊断按名访问
import hashlib  # noqa: F401  # 基线模块属性，外部诊断按名访问
import io  # noqa: F401  # 基线模块属性，外部诊断按名访问
import json  # noqa: F401  # 基线模块属性，外部诊断按名访问
import time  # noqa: F401  # tests: monkeypatch.setattr(image_qc.time, "sleep", ...)
import os  # noqa: F401  # tests: monkeypatch.setattr(image_qc.os, "replace", ...)
import re  # noqa: F401  # 基线模块属性，外部诊断按名访问
from dataclasses import dataclass, field  # noqa: F401  # 基线模块属性
from pathlib import Path

import requests  # noqa: F401  # tests: image_qc.requests.exceptions.SSLError
from PIL import Image  # noqa: F401  # 基线模块属性，外部诊断按名访问

from shared.config import (  # noqa: F401  # 基线模块属性（真实使用在 parts/vlm_client）
    QC_OPENCODE_MODEL,
    QC_OPENCODE_TIMEOUT_SEC,
)

# 图片质检配置（与 shared/config.py 保持一致；此处直接读 env，避免循环依赖）
QC_ENABLED = os.getenv("IMAGE_QC_ENABLED", "1").strip() == "1"
# 2026-09-13 审计修复：默认值与 shared/config.py 对齐为 "1"（此前这里默认 "0"、
# config.py 默认 "1"，删显式配置后行为随导入位置漂移）
QC_WRITE_CRITICAL = os.getenv("IMAGE_QC_WRITE_CRITICAL", "1").strip() == "1"

# OpenCode Go 视觉通道的受管会话单例：Q04 拆分后由 facade 持有（tests 直接赋值
# image_qc._QC_SESSION / _QC_SESSION_DIRTY），vlm_client 经 facade 代理读写。
_QC_SESSION = None
_QC_SESSION_DIRTY = False

#: `QC_PROVIDER` 的合法取值（默认 opencode）。其余取值不再有实现。
QC_PROVIDERS = ("opencode", "off")


def qc_provider() -> str:
    """生效的 QC 渠道（单源：maybe_qc_sync 与 vimax_bridge 的 QC 日志共用）."""
    return (os.getenv("QC_PROVIDER", "opencode") or "opencode").strip().lower()


# ── parts 符号重新导出（顺序即依赖：contract -> deterministic/prompting -> legacy/vlm）──
from shared.image_qc_parts.contract_and_sidecar import (  # noqa: F401
    QcIssue, QcResult, sidecar_path, QC_STATUSES, _SETTLED, _sha256_file,
    frame_identity, read_sidecar, QC_CONTRACT_VERSION, QC_PROMPT_VERSION,
    COMPARE_QC_PROTOCOL,
    REQUEST_SNAPSHOT_SCHEMA, current_qc_rule_version, QC_IMAGE_MODES,
    qc_image_mode, _canon_json,
    request_snapshot_path, normalize_effective_refs,
    compute_request_snapshot_digests, write_frame_request_snapshot,
    read_frame_request_snapshot, verify_frame_request_snapshot,
    frame_qc_contract_digest, build_qc_frame_meta, _call_qc_state_compat,
    qc_state, should_run_qc, _emit_qc_event, write_sidecar,
    parse_nonneg_int_env,
)

from shared.image_qc_parts.deterministic_probes import (  # noqa: F401
    _bbox_valid, _is_lying, _is_knife_holder, _ITEM_HOLDING_WORDS,
    _is_item_holder, _knife_contact_zone, _select_bboxes_for_pattern,
    _union_bboxes, _bbox_area_pct,
)

from shared.image_qc_parts.prompting import (  # noqa: F401
    _PHYSICS_VIOLATION_KEYWORDS, _FALLBACK_KEYWORDS, _VALID_CATEGORIES,
    _truncate, _shot_characters, _active_style_head, build_qc_prompt,
    _map_category, _severity_of, parse_verdict, _result_from_json,
    _is_prebuilt_qc_prompt, _semantic_qc, frame_narrative_desc,
)

# P0-6：legacy 容差与 compare_v2 容差共用同一非负整数解析口径（非法/负值不崩溃、归一）。
_PERSON_TOLERANCE = parse_nonneg_int_env("QC_PERSON_TOLERANCE", 0)

from shared.image_qc_parts.legacy_rules import (  # noqa: F401
    _COLOR_WORDS, _EN_COLOR_MAP, _threat_shadow_not_counted, _expected_persons,
    _adjust_expected_for_shadow, _color_of, _LOCALIZED_FIX_PATTERNS,
    build_repair_plan, _assert_action_consistency, _assert_duplicate_chars,
    _CLAIM_SKIP_WORDS, _CLAIM_KEY_WORDS, _LOW_TRIGGERS, _claim_reliability,
    _claim_severity, _NEGATION_TARGETS, _ACTION_EN_ZH, _HOLDING_ALLOWED,
    _split_clauses, build_claim_checks, build_claim_checks_spec,
    _UNWANTED_TEXT_QUESTION, _build_text_watermark_question,
    build_targeted_questions,
)

from shared.image_qc_parts.vlm_client import (  # noqa: F401
    _QC_SESSION_ID, _ARK_MAX_TOKENS, _COMPARE_V2_MAX_TOKENS,
    _compare_v2_max_tokens, _GROUNDING_PROMPT,
    _QC_HTTP_RETRY_STATUS, _QC_HTTP_RETRY_BACKOFF, _QC_SESSION_LOCK,
    _QC_HTTP_ATTEMPTS_LOCK, _QC_HTTP_ATTEMPTS, reset_qc_http_attempts,
    get_qc_http_attempts, _qc_max_http_attempts, _get_qc_session,
    _mark_qc_session_dirty, _qc_http_retries, _qc_retry_after,
    qc_http_attempt_budget,
    _opencode_vision_chat, _opencode_vision_chat_multi, _vision_chat,
    _parse_entity_array, _detect_entities, _ark_image_data_url, _ask_yes_no,
)

from shared.image_qc_parts.compare_v2 import (  # noqa: F401
    SHEET_MAX_SIDE, SHEET_TARGET_BORDER_COLOR, SHEET_TMP_PREFIX,
    DEFAULT_LABEL_TARGET, MAX_COMPARE_REF_PANELS,
    compose_qc_comparison_sheet, _select_compare_panels,
    build_compare_v2_prompt, parse_compare_v2_verdict, compare_v2_qc,
)

from shared.image_qc_parts.qc_policy import (  # noqa: F401
    DIAGNOSTIC_CATEGORIES, HARD_GATE_CATEGORIES, TIER_DIAGNOSTIC, TIER_HARD,
    apply_issue_policy, critical_rights, has_hard_critical, is_hard_critical,
    tier_of_category, tier_of_issue,
)
from shared.image_qc_parts.gates import (  # noqa: F401
    EMPTY_SCENE_HARD_ENV, PHYSICAL_SEVERE_HARD_ENV, check_expected_persons,
    empty_scene_hard_enabled, physical_severe_hard_enabled, severe_physical_issue,
)

# 出站账本接线已随实现迁到 `image_qc_parts/vlm_client.py` 的 `_opencode_vision_chat`
# 发送边界（`begin_phase("vision_qc")` 登记逻辑调用、每次发送前记账 attempt）；
# 静态接线断言直接指向该实现文件，facade 不保留可被误认为实现体的标记文本。

def _semantic_issues_with_hard_gates(semantic_issues) -> list[QcIssue]:
    """第 3 层语义 issue → 出口 issue（Phase B WS2 分层硬门，纯函数可测）.

    - `text_watermark` / `style_drift`：保留 critical（硬门）；
    - `body_deformity`：默认降 warning；`QC_PHYSICAL_SEVERE_HARD=1` 且描述命中
      严重物理词族时，改产出独立类别 `severe_physical_defect` 的 critical
      （**不能**复用 body_deformity，否则出口 apply_issue_policy 会降级——用户复核 P1）；
    - 其余诊断类别：一律 warning。

    出口仍统一走 :func:`apply_issue_policy`，本函数只负责把 L3 结果转成待收口的 issue。
    """
    out: list[QcIssue] = []
    for issue in semantic_issues or ():
        if getattr(issue, "category", "") == "body_deformity":
            _severe = severe_physical_issue(getattr(issue, "description", ""))
            if _severe is not None:
                out.append(_severe)
                continue
        _sev = ("critical" if getattr(issue, "category", "") in
                ("text_watermark", "style_drift") else "warning")
        out.append(QcIssue(category=issue.category,
                           description=f"[opencode] {issue.description}",
                           severity=_sev))
    return out


# 便捷入口：给 vimax_bridge 用
def maybe_qc_sync(frame_path: str | Path, shot: dict, frame_kind: str,
                  characters: list | None = None, empty_scene: bool = False,
                  prompt: str | None = None, kf_index: int | None = None,
                  *, spatial_context: dict | None = None) -> QcResult:
    """同步质检入口（带 should_run_qc 守卫）；由 vimax_bridge 的 async 包装调用.

    spatial_context：本次运行脚本的空间上下文；尺寸变化必须让旧 QC 记录失效，因此写侧与读侧都要传。

    v6.53 三层架构（**显式 legacy 路径**，默认已切 compare_v2；三层都走 OpenCode
    Go 视觉通道）：
      第 1 层  grounding 出实体框+属性行 → **代码**数人数 vs char_layout
               名单（容差 QC_PERSON_TOLERANCE，默认 0）+ 属性指纹查角色复制
      第 2 层  锚点 → 二值问答（build_targeted_questions），关键锚答错 critical
      第 3 层  整体语义质检（_semantic_qc）——**默认只产 warning，无放行权**
    Phase B WS2：哪类 issue 有放行权收敛到 `image_qc_parts/qc_policy.py`
    （hard_gate = extra_person/text_watermark/anchor_mismatch；其余 diagnostic），
    `apply_issue_policy` 在出口强制「诊断类别不得 critical」；确定性人数硬门在
    `image_qc_parts/gates.py`（空镜/严重物理两个新硬门由显式 env 开关控制，默认关）。
    任一层调用失败 → ok=False（不写成 clean）。QC_PROVIDER=off → 跳过；
    其余取值（旧的 auto / ark / router）→ ok=False 显式失败。

    Q05 模式路由：`QC_IMAGE_MODE` 默认 compare_v2 → 1 次多图对比调用（见
    image_qc_parts/compare_v2.py）；显式 `QC_IMAGE_MODE=legacy` → 走上面三层单图
    路径（代码路径与结果不变）；未知取值 → ok=False 显式失败（不静默回退 legacy）。

    prompt: 实际生成图片的最终生成 prompt（将作为预期内容拼入 build_qc_prompt
    的质检指令与 JSON 输出协议中）；None 时由 build_qc_prompt 自动读取磁盘快照
    或 shot["ff_desc_final"]/["lf_desc_final"]）。compare_v2 下作为精简规格的
    生成提示词节选注入对比判定 prompt。

    v6.55 D 方案：第 2 层判定走 _claim_severity 纯函数。
    - reliability 标由 build_claim_checks 出口打定（生成期一次完成）
    - high + key 答错 → critical（现状不变）
    - low  + key 答错 → 累计 streak（shot["_qc_low_streak"]，下划线运行时字段），
      ≥ 2 次答错升级 critical
    - 答对不清零 + unclear 不计次（设计原则）
    - 窄化 B 留痕：high 类关键断言跨 attempt 翻转 → shot["_qc_prev_answers"]
      比对，仅记 unstable_flips（不改 severity，仅审计）
    详见 .aiVideo/references/qc-reliability-calibration.md。
    """
    _expected_frame = (
        build_qc_frame_meta(shot, frame_kind, characters, kf_index=kf_index, frame_path=frame_path,
                            spatial_context=spatial_context)
        if isinstance(shot, dict) else None
    )
    try:
        _run_qc = should_run_qc(frame_path, expected_frame=_expected_frame)
    except TypeError:
        _run_qc = should_run_qc(frame_path)
    if not _run_qc:
        return QcResult(has_hallucination=False, issues=[], ok=True, raw_result="",
                        error="skipped", not_run=True)

    # Q05：QC_IMAGE_MODE 路由（放在 should_run_qc 守卫之后：已结算缓存仍零调用跳过）。
    # 未知取值先于 provider 显式失败，不静默回退 legacy；compare_v2 的 provider
    # 门控与下方 legacy 路径同序同语义（off=跳过、旧渠道=ok=False）。
    _mode = qc_image_mode()
    if _mode not in QC_IMAGE_MODES:
        return QcResult(has_hallucination=False, issues=[], ok=False, raw_result="",
                        error=f"QC_IMAGE_MODE={_mode!r} 不受支持（只支持 legacy / compare_v2）")
    if _mode == "compare_v2":
        _provider = qc_provider()
        if _provider == "off":
            return QcResult(has_hallucination=False, issues=[], ok=True, raw_result="",
                            error="QC_PROVIDER=off", not_run=True)
        if _provider not in QC_PROVIDERS:
            return QcResult(has_hallucination=False, issues=[], ok=False, raw_result="",
                            error=f"QC_PROVIDER={_provider!r} 不受支持（只支持 opencode / off）")
        with qc_http_attempt_budget():
            return compare_v2_qc(frame_path, shot, frame_kind, characters, empty_scene,
                                 prompt, kf_index, spatial_context)

    provider = qc_provider()
    if provider == "off":
        return QcResult(has_hallucination=False, issues=[], ok=True, raw_result="",
                        error="QC_PROVIDER=off", not_run=True)
    if provider not in QC_PROVIDERS:
        # 2026-11-21：router / auto / ark 等旧渠道已删除。显式失败，不当成 clean。
        return QcResult(has_hallucination=False, issues=[], ok=False, raw_result="",
                        error=f"QC_PROVIDER={provider!r} 不受支持（只支持 opencode / off）")

    with qc_http_attempt_budget():
        return _legacy_qc_sync(
            frame_path, shot, frame_kind, characters, empty_scene, prompt, kf_index)


def _legacy_qc_sync(frame_path: str | Path, shot: dict, frame_kind: str,
                    characters: list | None, empty_scene: bool,
                    prompt: str | None, kf_index: int | None) -> QcResult:
    """Explicit `QC_IMAGE_MODE=legacy` three-layer path (行为与基线一致)."""
    try:
        semantic_result = _semantic_qc(frame_path, prompt, shot, frame_kind,
                                       characters, empty_scene, kf_index)
    except Exception as e:
        return QcResult(has_hallucination=False, issues=[], ok=False,
                        raw_result="", error=f"opencode QC 调用失败: {e}")
    if not getattr(semantic_result, "ok", True):
        return QcResult(
            has_hallucination=False,
            issues=[],
            ok=False,
            raw_result=str(getattr(semantic_result, "raw_result", "") or ""),
            error=str(getattr(semantic_result, "error", "") or "opencode 语义质检解析失败"),
        )

    all_issues: list[QcIssue] = []
    person_count: int | None = None
    answers: dict | None = None
    entities: list[dict] | None = None
    ark_ok = True
    ark_error = ""
    # 2026-11-02 修复：原定义在 if questions 内，无问题时第 3 层读它会
    # UnboundLocalError，导致整次 QC 被丢弃（11-01/11-02 多次实证）。
    unstable_flips: list[dict] = []
    try:
        # ── 第 1 层：grounding 出框 + 代码计数/查重 ──
        entries = _detect_entities(frame_path)
        entities = entries
        persons = [e for e in entries if str(e.get("label", "")).lower() == "person"]
        person_count = len(persons)
        expected = _expected_persons(shot, frame_kind, characters, kf_index=kf_index)
        # v6.61（09-05 hook ff 4 次 critical 全烧根因）：prompt 层约束块
        # （style_prefix.add_image_strict_constraints）在「威胁源仅以水下黑影呈现」
        # 时写「仅实体可见角色：威胁源以水下黑影呈现，不计入实体人数」——此时
        # prompt 逼模型画 2 人，QC 名单若仍含威胁源（期望 3 人），**任何输出
        # 都必 critical**（4 次重试全 extra_person 2vs3/2vs3/1vs3/2vs3 实证）。
        # 两侧规格必须同源：约束块判「黑影呈现」→ QC 期望人数同步剔除威胁源。
        # 判定与 style_prefix 同一函数（_threat_visible_in 对本帧叙事 desc），
        # 保证 prompt/QC 两层永不互斥。
        # 09-13：抽 _adjust_expected_for_shadow（防 spec on_screen=false 重复剔除）。
        expected = _adjust_expected_for_shadow(shot, frame_kind, characters,
                                               expected, kf_index=kf_index)
        # Phase B WS2：人数硬门收敛到 gates.check_expected_persons（行为与旧实现
        # 逐字节一致；空镜 0 人硬门由 QC_EMPTY_SCENE_HARD 开关控制，默认关）。
        all_issues.extend(check_expected_persons(
            person_count=person_count, expected=expected,
            tolerance=_PERSON_TOLERANCE, empty_scene=bool(empty_scene)))
        all_issues.extend(_assert_duplicate_chars(
            persons, expected, characters, shot=shot, frame_kind=frame_kind,
            kf_index=kf_index))
        # v6.54 象限 B：图中动作/持物 vs prompt 允许集（推船类失败通用拦截）
        # v6.56：改走 frame_narrative_desc 统一入口——之前 * 优先 final 字段，
        # _assert_action_consistency 会拿到「蒙面/湿衣/持刃」服装锚块，误判
        # 「持刃」为期望动作（与「已没入水中」lf 叙事直接矛盾）。raw desc 同
        # 源，逻辑与 _expected_persons / build_claim_checks 统一。
        _claim_text = frame_narrative_desc(shot, frame_kind) + " " + (shot.get("motion_desc", "") or "")
        all_issues.extend(_assert_action_consistency(persons, _claim_text))

        # ── 第 2 层：锚点 → 二值问答 ──
        questions = build_targeted_questions(shot, frame_kind, kf_index=kf_index)
        if questions:
            answers = _ask_yes_no(frame_path, questions)
            # v6.55 D 方案：low 类断言跨 attempt 累计，streak 存 shot["_qc_low_streak"]
            # （下划线运行时字段，_strip_runtime_fields 已有约定不入盘）。
            # 答对不清零——每次 attempt 是全新图片，"连续"跨图无意义；
            # 累计 ≥ 2 = 该问题跨图反复出现 = 系统性，升级 critical
            streak = shot.setdefault("_qc_low_streak", {})
            # 窄化 B 留痕：high 类跨 attempt 答案翻转（理论上矛盾率 <10%，
            # 出现意味着模型状态异常）→ 记 unstable_flips，仅审计不改 severity
            prev_answers = shot.get("_qc_prev_answers") or {}
            for item in questions:
                got = (answers or {}).get(item["q"], "unclear")
                sev, new_streak = _claim_severity(item, got, streak)
                if sev == "ok":
                    pass  # 答对，streak 维持（low 类不清零）
                elif sev in ("critical", "warning"):
                    all_issues.append(QcIssue(
                        category=str(item.get("category") or "anchor_mismatch"),
                        description=f"「{item['q']}」答 {got}，期望 {item['expect']}",
                        severity=sev,
                    ))
                if new_streak:
                    streak[item["q"]] = new_streak
                # 窄化 B：仅 high + key + 明确 yes/no 翻转记入
                reliability = item.get("reliability") or _claim_reliability(item["q"])
                if reliability == "high" and item.get("key") and got in ("yes", "no"):
                    prev = prev_answers.get(item["q"])
                    if prev in ("yes", "no") and prev != got:
                        unstable_flips.append({
                            "q": item["q"], "prev": prev, "got": got,
                        })
            # 更新 _qc_prev_answers 供下次 attempt 比对
            if answers:
                shot["_qc_prev_answers"] = dict(answers)
    except Exception as e:  # 检测层不可用
        ark_ok = False
        ark_error = f"视觉检测层失败: {e}"

    if not ark_ok:
        # 检测层失败即本次 QC 失败（不拿其他模型兜底，
        # 也不把"没查成"写成 clean sidecar）。
        return QcResult(has_hallucination=False, issues=[], ok=False, raw_result="",
                        error=ark_error)

    # 第 3 层：语义 issue 先按分层策略转成出口 issue（严重物理缺陷开关在
    # _semantic_issues_with_hard_gates 内生效，产出独立硬门类别）。
    all_issues.extend(_semantic_issues_with_hard_gates(semantic_result.issues))

    # 分层收口：只有 hard tier（extra_person/text_watermark/anchor_mismatch/style_drift/
    # severe_physical_defect）保留 critical 放行权；诊断层即使上游误给 critical
    # 也在此降级并留审计标记。
    all_issues = apply_issue_policy(all_issues)
    has_critical = has_hard_critical(all_issues)
    has_hallucination = has_critical
    return QcResult(has_hallucination=has_hallucination, issues=all_issues, ok=True,
                    raw_result=semantic_result.raw_result,
                    error=ark_error,
                    person_count=person_count, answers=answers,
                    entities=entities,
                    unstable_flips=unstable_flips or None)

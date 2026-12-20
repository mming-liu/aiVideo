# -*- coding: utf-8 -*-
"""QC 确定性硬门（Phase B WS2）.

把「不依赖 VLM 语义判断即可定论」的判据集中成纯函数，供图片 QC 编排在
**调用 VLM 之前/之后**统一执行；每条硬门默认行为与现行实现逐字节一致，
新增硬门一律由显式环境开关控制（默认关闭），等 A/B 校准后再改默认值。

环境开关（运行期读取，缺省关闭）：
- ``QC_EMPTY_SCENE_HARD``：空镜（shot 明确声明本帧无人物）出现人物 ⇒
  critical。关闭时沿用现行行为（``expected=None`` ⇒ 人数断言跳过，只留
  L3 语义 warning）。背景：2026-12-08 第 1 集 shot 4 空镜 ff 的 grounding
  报 ``person_count=35`` 仍 qc_passed——现行空镜无人没有硬门。
- ``QC_PHYSICAL_SEVERE_HARD``：L3 描述命中「严重物理缺陷」词族（肢体融合/
  穿透/断裂/多肢体/主体错换）⇒ critical。关闭时一律 warning（现行行为）。
  校准依据：40 帧 sidecar 12 条 body_deformity 全 warning，无真坏帧金标准
  前不得默认打开。
"""
from __future__ import annotations

import os

from shared.image_qc_parts.contract_and_sidecar import QcIssue
from shared.image_qc_parts.qc_policy import TIER_HARD

EMPTY_SCENE_HARD_ENV = "QC_EMPTY_SCENE_HARD"
PHYSICAL_SEVERE_HARD_ENV = "QC_PHYSICAL_SEVERE_HARD"

#: 严重物理缺陷词族（只做**明确严重**证据的硬门候选；不许扩成情绪/风格词）。
SEVERE_PHYSICAL_PATTERNS = (
    "肢体融合", "手臂融合", "双腿融合", "身体融合", "融为一体",
    "穿透身体", "贯穿身体", "透体而出", "肢体穿透",
    "断裂的肢体", "肢体断裂", "躯干断裂", "头颅断裂",
    "多条手臂", "多只手臂", "多条腿", "多只腿", "六指", "畸形手",
    "身体错位", "主体错换", "换成了别人",
)


def _env_flag(name: str) -> bool:
    return (os.getenv(name, "0") or "0").strip() == "1"


def empty_scene_hard_enabled() -> bool:
    return _env_flag(EMPTY_SCENE_HARD_ENV)


def physical_severe_hard_enabled() -> bool:
    return _env_flag(PHYSICAL_SEVERE_HARD_ENV)


def check_expected_persons(*, person_count: int | None, expected: int | None,
                           tolerance: int, empty_scene: bool = False) -> list:
    """实体人数硬门（现行口径 + 空镜开关）.

    - 现行口径（``empty_scene=False`` 或开关关）：``expected is None`` ⇒ 无门；
      ``abs(person_count - expected) > tolerance`` ⇒ critical ``extra_person``。
    - ``QC_EMPTY_SCENE_HARD=1`` 且 ``empty_scene``：期望人数按 0 计——只要
      grounding 检出 ``> tolerance`` 个实体人物即 critical（``expected=0``）。
    """
    if person_count is None:
        return []
    empty_hard = bool(empty_scene) and empty_scene_hard_enabled()
    if empty_hard:
        if int(person_count) > int(tolerance):
            return [QcIssue(
                category="extra_person",
                description=(f"空镜本帧不应出现人物，但 grounding 检出 "
                             f"{person_count} 个实体（容差 {tolerance}）"),
                severity="critical")]
        return []
    if expected is None:
        return []
    if abs(int(person_count) - int(expected)) > int(tolerance):
        return [QcIssue(
            category="extra_person",
            description=f"图中实体人数 {person_count} vs 名单 {expected}（容差 {tolerance}）",
            severity="critical")]
    return []


#: 严重物理缺陷的**独立硬门类别**（2026-12-09 用户复核 P1）：
#: 不能复用 `body_deformity`——该类别属诊断层，出口 `apply_issue_policy` 会把它
#: 降回 warning，导致 QC_PHYSICAL_SEVERE_HARD=1 成为死开关。该类别只由本函数在
#: 开关打开时产出，不会从视觉模型 JSON 直接进入。
SEVERE_PHYSICAL_CATEGORY = "severe_physical_defect"


def severe_physical_issue(description: str) -> QcIssue | None:
    """按开关把「严重物理缺陷」描述提升为 critical；未命中/开关关返回 None.

    产出独立硬门类别 :data:`SEVERE_PHYSICAL_CATEGORY`，因此能穿过出口
    `apply_issue_policy`（诊断层降级只针对 DIAGNOSTIC_CATEGORIES）。
    """
    if not physical_severe_hard_enabled():
        return None
    text = str(description or "")
    hit = next((p for p in SEVERE_PHYSICAL_PATTERNS if p in text), "")
    if not hit:
        return None
    return QcIssue(category=SEVERE_PHYSICAL_CATEGORY,
                   description=f"严重物理缺陷（{hit}）：{text}",
                   severity="critical")


def hard_gate_categories() -> frozenset:
    """硬门类别集合（与 qc_policy 同源的只读视图，避免两处各写一份）."""
    from shared.image_qc_parts.qc_policy import HARD_GATE_CATEGORIES
    return HARD_GATE_CATEGORIES


def compare_v2_hard_gate_categories() -> frozenset:
    """compare_v2 硬门类别集合（与 qc_policy 同源的只读视图）."""
    from shared.image_qc_parts.qc_policy import COMPARE_V2_HARD_GATE_CATEGORIES
    return COMPARE_V2_HARD_GATE_CATEGORIES


def pending_review_status() -> str:
    """待复核状态名（与 qc_policy 同源的只读视图）."""
    from shared.image_qc_parts.qc_policy import PENDING_REVIEW_STATUS
    return PENDING_REVIEW_STATUS


def publish_gate_blocks(status) -> bool:
    """发布门是否必须拦截该 QC 状态（WP2b：pending_review 必须拦）.

    判据单一真源在 `qc_policy.PUBLISH_PASS_STATUSES`：只有 ``qc_passed`` 放行；
    ``qc_needs_review``（待复核）、``qc_rejected``、``qc_call_failed``、未知状态
    一律拦截。既有发布门都按 ``status == "qc_passed"`` 判定，本函数是可测入口，
    供新增消费方复用而不各自写一套状态白名单。
    """
    from shared.image_qc_parts.qc_policy import publish_admits_status
    return not publish_admits_status(status)


__all__ = [
    "EMPTY_SCENE_HARD_ENV",
    "PHYSICAL_SEVERE_HARD_ENV",
    "SEVERE_PHYSICAL_CATEGORY",
    "SEVERE_PHYSICAL_PATTERNS",
    "TIER_HARD",
    "check_expected_persons",
    "compare_v2_hard_gate_categories",
    "empty_scene_hard_enabled",
    "hard_gate_categories",
    "pending_review_status",
    "physical_severe_hard_enabled",
    "publish_gate_blocks",
    "severe_physical_issue",
]

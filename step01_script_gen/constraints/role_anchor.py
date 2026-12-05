"""Prepend a concrete role anchor when the model omitted it."""
from __future__ import annotations

import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from .base import Constraint
from .types import RepairRecord, Severity
from step01_script_gen.weapon_states import RELEASE_MARKERS


_GENERIC_SUBJECTS = ("群演", "人群", "路人", "某男子", "某女子", "主角")

#: 配饰/道具「丢失」判定词（通用释放/坠落动词 + 落水类）.
#: 与 `RELEASE_MARKERS`（武器释放）共用同一份基础词表；这里只补配饰场景的
#: 常见丢失说法，不含任何作品/角色词。
_LOSS_MARKERS = tuple(dict.fromkeys(
    tuple(RELEASE_MARKERS) + (
        "落水", "掉入水中", "落入水中", "掉进水里", "坠入水中", "沉入水中",
        "掉落", "坠落", "坠入", "沉入", "滑落", "脱落", "脱手", "丢失",
        "摔碎", "摔落", "坠地", "掉地", "落地", "丢了",
    )))
#: 重新获得/戴回：恢复后不得再轻薄锚点（合法状态变化，不能当永久丢失）.
_RECOVER_MARKERS = (
    "捡起", "拾起", "拾回", "捡回", "捞起", "捞回", "取回", "找回",
    "重新戴上", "重新插上", "插回", "戴上", "夺回",
)
_CLAUSE_SPLIT = re.compile(r"[，。；、！？\n]")



def _adds_duplicate_block(before: str, after: str) -> bool:
    """`after` 比 `before` 多出「描述块重复注入」（与质量门 C6 同一检测器）."""
    from shared.prompt_contradiction import _check_duplicate_block
    return bool(_check_duplicate_block(after)) and not _check_duplicate_block(before)


def _shot_text(shot: dict) -> str:
    """本镜可用于「丢失事件」判定的全部描述文本（不含角色名/作品词）."""
    parts = [str(shot.get(f) or "") for f in ("prompt", "ff_desc", "lf_desc", "motion_desc")]
    for kf in shot.get("keyframes") or []:
        if isinstance(kf, dict):
            parts.append(str(kf.get("desc") or ""))
    parts.append(str(shot.get("narration_segment") or ""))
    return "。".join(p for p in parts if p)


def _feature_segments(features: str) -> list:
    """角色特征按标点拆段：`斜插一枝步摇` 是独立可剥离的饰物短语."""
    return [s.strip() for s in _CLAUSE_SPLIT.split(str(features or "")) if s.strip()]


def _candidate_terms(segments: list) -> list:
    """段尾候选词（2–6 字，长词优先）：`斜插一枝步摇` → 步摇/枝步摇/一枝步摇…"""
    terms: list = []
    for seg in segments:
        for n in range(min(6, len(seg)), 1, -1):
            term = seg[-n:]
            if term not in terms:
                terms.append(term)
    return sorted(terms, key=len, reverse=True)


def _lost_terms(prior_texts: list, segments: list) -> set:
    """按时间顺序判定哪些饰物短语在**前镜**已丢失且未恢复.

    判据只用稿件里的**明确说法**（同一子句内出现候选中词 + 丢失词），
    不推断意图；后镜出现恢复词（捡起/戴上…）即视为重新获得。
    """
    if not prior_texts:
        return set()
    lost: set = set()
    for term in _candidate_terms(segments):
        state = False
        seen = False
        for text in prior_texts:
            for clause in _CLAUSE_SPLIT.split(text):
                if term not in clause:
                    continue
                seen = True
                if any(k in clause for k in _RECOVER_MARKERS):
                    state = False
                elif any(k in clause for k in _LOSS_MARKERS):
                    state = True
        if seen and state:
            lost.add(term)
    return lost


def _strip_lost_segments(segments: list, lost: set) -> str:
    kept = [s for s in segments if not any(t in s for t in lost)]
    return "，".join(kept)


class RoleAnchorConstraint(Constraint):
    """Add `[name: feature]` to prompt and replace generic subjects."""

    name = "role_anchor"
    severity = Severity.WARN
    fields = ("prompt",)

    @staticmethod
    def _anchor_map(ctx) -> dict[str, str]:
        bank: dict[str, object] = dict(ctx.characters_bank or {})
        characters = ctx.script.get("characters", []) if isinstance(ctx.script, dict) else []
        for character in characters:
            if not isinstance(character, dict):
                continue
            name = str(character.get("identifier") or character.get("name") or "").strip()
            if name:
                bank[name] = character

        anchors: dict[str, str] = {}
        for name, character in bank.items():
            if isinstance(character, dict):
                features = (
                    character.get("static_features")
                    or character.get("appearance")
                    or character.get("desc")
                )
            else:
                features = getattr(character, "static_features", None) or getattr(
                    character, "appearance", None
                )
            features = str(features or "").strip()
            if features:
                # Identity descriptions must retain complete source phrases.
                anchors[str(name)] = features
        return anchors

    @staticmethod
    def _on_screen_names(shot: dict) -> "tuple[set, bool]":
        """本镜**出镜**人物名（来自 frame_layouts；有布局才算“可判定”）.

        2026-10-28（M06/原意见 13）：角色只在旁白/字幕里被**提到**，不等于本镜
        出镜。旧实现把 "主语+关键词+台词" 里出现的名字都加完整外观段，于是
        "听香是杨旭买来的" 这种画外语义也会给杨旭加出镜外观段。布局明确时按
        on_screen 条目判定；没有布局数据时返回 `present=False`，调用方保留旧行为。
        """
        layouts = shot.get("frame_layouts")
        names: set = set()
        present = False
        if isinstance(layouts, dict):
            frames: list = []
            for key in ("ff", "lf"):
                value = layouts.get(key)
                if isinstance(value, list):
                    frames.append(value)
                    present = True
            kfs = layouts.get("kfs")
            if isinstance(kfs, list):
                for frame in kfs:
                    if isinstance(frame, list):
                        frames.append(frame)
                        present = True
            for frame in frames:
                for item in frame:
                    if isinstance(item, dict) and item.get("on_screen") is not False:
                        name = str(item.get("name") or "").strip()
                        if name:
                            names.add(name)
        return names, present

    def apply(self, ctx) -> list[RepairRecord]:
        repairs: list[RepairRecord] = []
        anchors = self._anchor_map(ctx)
        if not anchors:
            return repairs

        names = sorted(anchors, key=len, reverse=True)
        #: 前镜文本累计（丢失事件时间线）；hook 是预告位，不参与丢失累积/剥离。
        prior_texts: list = []
        for shot, is_hook, idx in self.iter_shots_and_hook(ctx):
            subject = str(shot.get("main_subject") or "")
            keywords = shot.get("core_keywords")
            if isinstance(keywords, list):
                keywords = ",".join(str(k) for k in keywords)
            blob = "\n".join(
                [
                    subject,
                    str(keywords or ""),
                    str(shot.get("narration_segment") or ""),
                    str(shot.get("subtitle") or ""),
                ]
            )
            candidates = [n for n in names if n in blob]
            on_screen, has_layout = self._on_screen_names(shot)
            if has_layout:
                # 出镜判定：布局条目 ∪ 本镜主语。仅被台词/旁白提到的人物不建外观段。
                candidates = [n for n in candidates if n in on_screen or n in subject]
            name = candidates[0] if candidates else None
            if not name:
                prior_texts.append(_shot_text(shot))
                continue
            features = anchors[name]
            prompt = str(shot.get("prompt") or "")
            # S10（2026-12-05 实跑）：前镜已明确丢失/落水/脱落的配饰，后续镜头
            # 注入/保留锚点前缀时剥离该饰物短语——否则 `PROP_CONTINUITY` 与
            # 角色静态锚点互锁，修复轮改不掉（锚点由角色库固定）。
            lost = set() if is_hook else _lost_terms(prior_texts, _feature_segments(features))
            if lost:
                features = _strip_lost_segments(_feature_segments(features), lost)
            prefix_re = re.compile(rf"\[{re.escape(name)}[:：]\s*(.*?)\]")
            match = prefix_re.search(prompt)
            candidate = prompt
            if match:
                if lost:
                    if features:
                        candidate = (
                            f"{prompt[:match.start()]}[{name}: {features}]"
                            f"{prompt[match.end():]}"
                        )
                    else:
                        candidate = (
                            f"{prompt[:match.start()]}{prompt[match.end():]}"
                        ).lstrip()
            elif features:
                candidate = f"[{name}: {features}] {prompt}".strip()
                # 2026-11-22（M04）：外观段已在正文里（模型写了「张三脸型瘦削，…」），
                # 再前置一份锚就是同一段描述出现两次——质量门 C6 用同一个检测器判
                # duplicate_injection（S11 40 轮 30 处）。用权威检测器判断：前置后会新增
                # 重复块 ⇒ 身份描述已存在，不再前置。
                if _adds_duplicate_block(prompt, candidate):
                    candidate = prompt
            if candidate != prompt:
                shot["prompt"] = candidate
                repairs.append(
                    RepairRecord(
                        constraint_name=self.name,
                        shot_index=shot.get("index", idx),
                        action="rewrite" if match else "prepend",
                        target="prompt",
                        before=prompt,
                        after=shot["prompt"],
                    )
                )
            generic_subject = subject and name not in subject and any(
                token in subject for token in _GENERIC_SUBJECTS
            )
            if generic_subject:
                subject_before = subject
                shot["main_subject"] = f"{name}，{subject}"
                repairs.append(
                    RepairRecord(
                        constraint_name=self.name,
                        shot_index=shot.get("index", idx),
                        action="rewrite",
                        target="main_subject",
                        before=subject_before,
                        after=shot["main_subject"],
                    )
                )
            prior_texts.append(_shot_text(shot))
        return repairs

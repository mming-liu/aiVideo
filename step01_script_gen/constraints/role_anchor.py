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
from step01_script_gen.script_findings import HAIR_DOWN_MARKERS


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

#: 发型/头饰的**具体**物象词（2026-12-07）。本镜角色已散发时，这些分句不能再
#: 出现在 `[角色名: ...]` 前缀里——否则同镜同时宣告「挽髻斜插步摇」与「披头散发」，
#: 既是自相矛盾（`script_findings.STATE_CONFLICT` 会报），也会被下游当成两套造型。
#:
#: 只放**饰物/发式**词：不含「青丝/头发/长发」这类中性词——「一头乌黑青丝」在
#: 散发态下依然成立，删掉就是丢身份锚点（第 1 章镜 11/13 实测：必须保留脸型五官
#: 与「一袭春衫」）。
_HAIR_ORNAMENT_TERMS = ("髻", "云鬓", "高挽", "挽发", "盘发", "束发", "束冠",
                        "步摇", "簪", "钗", "珠花", "花钿", "发冠", "珠冠",
                        "珠翠", "笄")

#: `frame_layouts` 里逐角色状态字段（有则优先于正文关键词判态）。
_LAYOUT_STATE_KEYS = ("states", "state")


def _layout_states(shot: dict, name: str) -> str:
    """`frame_layouts` 中该角色声明的状态（ff/lf/kfs 全部帧，合并成一段文本）."""
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return ""
    frames: list = []
    for key in ("ff", "lf"):
        value = layouts.get(key)
        if isinstance(value, list):
            frames.append(value)
    for frame in layouts.get("kfs") or []:
        if isinstance(frame, list):
            frames.append(frame)
    parts: list = []
    for frame in frames:
        for item in frame:
            if not isinstance(item, dict):
                continue
            if str(item.get("name") or "").strip() != name:
                continue
            for key in _LAYOUT_STATE_KEYS:
                value = item.get(key)
                if isinstance(value, str):
                    parts.append(value)
                elif isinstance(value, list):
                    parts.extend(str(v) for v in value)
    return "，".join(p for p in parts if p)


def _declares_loose_hair(shot: dict, name: str) -> bool:
    """本镜该角色是否已处于**散发态**（`frame_layouts.states` 或本镜正文同句声明）.

    判据只认**该角色**：布局状态直接归属姓名；正文按分句判，名字与该分句同句才算
    （别人"披头散发"不会牵连本角色）。词表取自 `script_findings` 的发型成对状态，
    不在此另写一份。
    """
    states = _layout_states(shot, name)
    if any(marker in states for marker in HAIR_DOWN_MARKERS):
        return True
    for clause in _CLAUSE_SPLIT.split(_shot_text(shot)):
        if name and name in clause and any(
                marker in clause for marker in HAIR_DOWN_MARKERS):
            return True
    return False


def _strip_hair_ornaments(segments: list) -> list:
    """丢掉发髻/发饰分句（保留脸型、肤色、衣着等其余锚点）."""
    return [s for s in segments if not any(t in s for t in _HAIR_ORNAMENT_TERMS)]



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


def _strip_lost_segments(segments: list, lost: set) -> list:
    """丢掉含已丢失饰物的分句（返回**分句表**，由调用方统一拼接与判空）."""
    return [s for s in segments if not any(t in s for t in lost)]


def _strip_dynamic_segments(segments: list, dyn_segs: list[str]) -> list:
    """闪回/跨时代镜头剥离当前时代 dynamic_features 分句."""
    if not dyn_segs:
        return segments
    return [s for s in segments if not any(d in s or s in d for d in dyn_segs)]


def _strip_inline_dynamic_text(text: str, dyn_segs: list[str]) -> str:
    """从闪回镜头正文中剥离照抄的当前时代 dynamic_features 短语，并清理空括号/多余标点."""
    if not text or not dyn_segs:
        return text
    out = text
    for seg in sorted(dyn_segs, key=len, reverse=True):
        if seg in out:
            out = out.replace(seg, "")
    out = re.sub(r"[，,、；;]{2,}", "，", out)
    out = re.sub(r"([（(])[，,、；;\s]+", r"\1", out)
    out = re.sub(r"[，,、；;\s]+([）)])", r"\1", out)
    out = re.sub(r"[（(]\s*[）)]", "", out)
    out = re.sub(r"([：:])[，,、；;\s]+", r"\1 ", out)
    return out.strip()


class RoleAnchorConstraint(Constraint):
    """Add `[name: feature]` to prompt and replace generic subjects."""

    name = "role_anchor"
    severity = Severity.WARN
    fields = ("prompt",)

    @staticmethod
    def _load_bank_dict(ctx) -> dict[str, object]:
        _raw = ctx.characters_bank
        if hasattr(_raw, "get_all_identifiers") and hasattr(_raw, "get_character"):
            _ids = _raw.get_all_identifiers() or []
            bank: dict[str, object] = {str(name): _raw.get_character(str(name))
                                       for name in _ids}
        else:
            bank = dict(_raw or {})
        characters = ctx.script.get("characters", []) if isinstance(ctx.script, dict) else []
        for character in characters:
            if not isinstance(character, dict):
                continue
            name = str(character.get("identifier") or character.get("name") or "").strip()
            if name:
                bank[name] = character
        return bank

    @staticmethod
    def _anchor_map(ctx) -> dict[str, str]:
        # 角色库有两种投喂形态：修复/提交流程传的是 `CharacterBank` 实例（有
        # get_all_identifiers/get_character），离线单测与旧调用点传 dict。
        # 旧实现只做 `dict(...)`，于是真实提交点在确定性同步阶段抛
        # `TypeError: 'CharacterBank' object is not iterable`（第 1 章实跑命中）。
        bank = RoleAnchorConstraint._load_bank_dict(ctx)
        all_known_names = {str(n).strip() for n in bank.keys() if str(n).strip()}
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
                other_names = {n for n in all_known_names if n != str(name).strip()}
                features = RoleAnchorConstraint._strip_cross_character_comparisons(
                    features, other_names
                )
                # Identity descriptions must retain complete source phrases.
                anchors[str(name)] = features
        return anchors

    @staticmethod
    def _dynamic_features_map(ctx, static_anchors: dict[str, str]) -> dict[str, list[str]]:
        bank = RoleAnchorConstraint._load_bank_dict(ctx)
        dyn_map: dict[str, list[str]] = {}
        for name, character in bank.items():
            raw_dyn = (
                character.get("dynamic_features")
                if isinstance(character, dict)
                else getattr(character, "dynamic_features", None)
            )
            dyn_text = str(raw_dyn or "").strip()
            if not dyn_text:
                continue
            static_segs = set(_feature_segments(static_anchors.get(str(name), "")))
            segs = [
                s for s in _feature_segments(dyn_text)
                if len(s) >= 2 and s not in static_segs
            ]
            if segs:
                dyn_map[str(name)] = segs
        return dyn_map

    @staticmethod
    def _is_flashback_shot(shot: dict) -> bool:
        if not isinstance(shot, dict):
            return False
        probe = " ".join(
            str(shot.get(k) or "") for k in ("context_bridge", "scene", "prompt", "ff_desc")
        )
        return any(m in probe for m in ("闪回", "回忆画面", "回忆片段", "倒叙", "穿越前", "前世", "多年前"))

    @staticmethod
    def _strip_cross_character_comparisons(features: str, other_names: set[str]) -> str:
        """剔除特征描述中引用其他角色名的比较性分句，避免触发画外角色名泄漏."""
        if not features or not other_names:
            return features
        clauses = [c.strip() for c in re.split(r"[，,；;]+", features) if c.strip()]
        if not clauses:
            return features
        kept = [c for c in clauses if not any(other in c for other in other_names)]
        return "，".join(kept) if kept else features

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
        dyn_map = self._dynamic_features_map(ctx, anchors)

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
            prefix_re = re.compile(rf"\[{re.escape(name)}[:：]\s*(.*?)\]")
            match = prefix_re.search(prompt)
            # 清洗对象是**这条前缀实际写的东西**（可能就是模型抄进去的角色卡整段），
            # 不只是角色库的 static_features——残留正是抄进来的 dynamic 部分。
            base_features = (match.group(1).strip() if match else "") or features
            # S10（2026-12-05 实跑）：前镜已明确丢失/落水/脱落的配饰，后续镜头
            # 注入/保留锚点前缀时剥离该饰物短语——否则 `PROP_CONTINUITY` 与
            # 角色静态锚点互锁，修复轮改不掉（锚点由角色库固定）。
            # 丢失候选词仍从**角色库特征**取（那是饰物定义的来源）。
            #
            # P1（2026-12-07）：本镜该角色**已散发**时，同一条前缀里的发髻/发饰
            # 分句也必须去掉。根因：prompts 把角色卡（static+dynamic）拼进全局参考，
            # 模型生成后续镜头时整段抄进 `[角色名: ...]`，而正文已写「披头散发」
            # ——同镜两套造型（第 1 章镜 11/13 的步摇残留）。清洗只删**饰物/发式**
            # 分句，脸型肤色与衣着保留。
            is_flashback = self._is_flashback_shot(shot)
            dyn_segs = dyn_map.get(name, []) if is_flashback else []
            segments = _feature_segments(base_features)
            if is_flashback and dyn_segs:
                segments = _strip_dynamic_segments(segments, dyn_segs)
            if _declares_loose_hair(shot, name):
                segments = _strip_hair_ornaments(segments)
            lost = set() if is_hook else _lost_terms(
                prior_texts, _feature_segments(features))
            if lost:
                segments = _strip_lost_segments(segments, lost)
            cleaned = "，".join(segments)
            features_changed = cleaned != base_features
            candidate = prompt
            if match:
                # 只有**确实删掉过分句**才改写前缀；`lost` 命名的饰物若前缀里本就没有，
                # 重建出的文本与原文相同，不该产生一条 before==after 的修复记录。
                if features_changed:
                    if cleaned:
                        candidate = (
                            f"{prompt[:match.start()]}[{name}: {cleaned}]"
                            f"{prompt[match.end():]}"
                        )
                    else:
                        candidate = (
                            f"{prompt[:match.start()]}{prompt[match.end():]}"
                        ).lstrip()
            elif cleaned:
                candidate = f"[{name}: {cleaned}] {prompt}".strip()
                # 2026-11-22（M04）：外观段已在正文里（模型写了「张三脸型瘦削，…」），
                # 再前置一份锚就是同一段描述出现两次——质量门 C6 用同一个检测器判
                # duplicate_injection（S11 40 轮 30 处）。用权威检测器判断：前置后会新增
                # 重复块 ⇒ 身份描述已存在，不再前置。
                if _adds_duplicate_block(prompt, candidate):
                    candidate = prompt
            if is_flashback and dyn_segs:
                candidate = _strip_inline_dynamic_text(candidate, dyn_segs)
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


def clean_role_anchor_prefixes(
    script: dict,
    *,
    characters_bank: dict | None = None,
    shot_indices: set | frozenset | None = None,
) -> int:
    """修复轮确定性同步：仅清洗 `[角色名: ...]` 前缀里的散发饰物与已丢失道具分句.

    不做猜测型重写：不补加前导锚点、不改写 `main_subject`、不改动非目标镜头。
    返回实际修改的 `prompt` 条数。
    """
    if not isinstance(script, dict):
        return 0
    from types import SimpleNamespace
    anchors = RoleAnchorConstraint._anchor_map(
        SimpleNamespace(script=script, characters_bank=characters_bank or {})
    )
    if not anchors:
        return 0
    names = sorted(anchors, key=len, reverse=True)
    prior_texts: list[str] = []
    changed = 0

    def _in_scope(idx_val, is_hook: bool) -> bool:
        if shot_indices is None:
            return True
        if is_hook:
            return "hook" in shot_indices or 0 in shot_indices
        return idx_val in shot_indices or str(idx_val) in shot_indices

    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    units: list[tuple[dict, bool, object]] = [(s, False, s.get("index")) for s in shots]
    if isinstance(script.get("hook"), dict):
        units.append((script["hook"], True, "hook"))

    for shot, is_hook, idx_val in units:
        if _in_scope(idx_val, is_hook):
            prompt = str(shot.get("prompt") or "")
            if prompt:
                subject = str(shot.get("main_subject") or "")
                keywords = shot.get("core_keywords")
                if isinstance(keywords, list):
                    keywords = ",".join(str(k) for k in keywords)
                blob = "\n".join([
                    subject,
                    str(keywords or ""),
                    str(shot.get("narration_segment") or ""),
                    str(shot.get("subtitle") or ""),
                ])
                candidates = [n for n in names if n in blob]
                on_screen, has_layout = RoleAnchorConstraint._on_screen_names(shot)
                if has_layout:
                    candidates = [n for n in candidates if n in on_screen or n in subject]
                name = candidates[0] if candidates else None
                if name:
                    features = anchors[name]
                    prefix_re = re.compile(rf"\[{re.escape(name)}[:：]\s*(.*?)\]")
                    match = prefix_re.search(prompt)
                    if match:
                        base_features = match.group(1).strip()
                        segments = _feature_segments(base_features)
                        if _declares_loose_hair(shot, name):
                            segments = _strip_hair_ornaments(segments)
                        lost = set() if is_hook else _lost_terms(
                            prior_texts, _feature_segments(features)
                        )
                        if lost:
                            segments = _strip_lost_segments(segments, lost)
                        cleaned = "，".join(segments)
                        if cleaned != base_features:
                            if cleaned:
                                candidate = (
                                    f"{prompt[:match.start()]}[{name}: {cleaned}]"
                                    f"{prompt[match.end():]}"
                                )
                            else:
                                candidate = (
                                    f"{prompt[:match.start()]}{prompt[match.end():]}"
                                ).lstrip()
                            if candidate != prompt:
                                shot["prompt"] = candidate
                                changed += 1
        if not is_hook:
            prior_texts.append(_shot_text(shot))
    return changed


__all__ = ["RoleAnchorConstraint", "clean_role_anchor_prefixes"]

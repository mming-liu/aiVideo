"""Canonicalize character aliases and rebuild char_layout from frame specs.

Threat aliases (刺客/神秘人/黑衣人...) often appear as separate frame_layout
entries for the same person.  Collective placeholders such as 群演 can also be
mistaken for the main role.  This constraint unifies identities *before*
anchor/roster consumers run, merges duplicate frame entries, and rebuilds
char_layout from the canonical ff roster.
"""
from __future__ import annotations

from shared.frame_spec import is_on_screen
from step01_script_gen.scene_anchors import is_valid_facing, is_valid_position

from .base import Constraint
from .types import RepairRecord, Severity, Violation


from step01_script_gen.prompt_semantic.registry import (
    THREAT_ALIASES as _REGISTRY_THREAT_ALIASES,
)

# 2026-10 裁决：威胁别称词表**单源** registry.THREAT_ALIASES
# （= THREAT_VISIBILITY_KEYWORDS + "蒙面黑影"）。此前本处自持 6 词字面量、而
# shared/style_prefix 与 validation 各持 5 词字面量，成员不一致——同一个「蒙面人」
# 在那边算威胁源、在这里不算，属同一事实两套裁决。
_THREAT_ALIASES = _REGISTRY_THREAT_ALIASES
_COLLECTIVES = ("群演", "众佃仆", "佃仆", "庄仆", "村民", "路人")


def _canonical(name: str, identifiers: set[str],
               relations: dict | None = None) -> str:
    name = str(name or "").strip()
    if not name:
        return name
    if name in identifiers:
        return name
    # S12-2：审计**显式声明**的身份关系优先于任何推断（生产者给「表层称谓 ≡
    # 已注册角色」，代码只消费）。目标必须真在注册表里，否则不猜、保持原样。
    _declared = str((relations or {}).get(name) or "").strip()
    if _declared and _declared in identifiers:
        return _declared
    # 威胁泛称（刺客/神秘人/杀手/黑衣人/蒙面人/蒙面黑影/黑影等）只在名册存在
    # **唯一**威胁身份时折叠到它：含 WP2 产出的带限定词威胁登记名（如「水中刺客」
    # 「黑衣蒙面人」），不再要求 identifier 必须是裸词。多威胁角色或无名册威胁
    # 角色时保持原样不猜，避免把不同威胁角色混成一人。
    threat_idents = sorted(
        ident for ident in identifiers
        if any(alias in ident for alias in _THREAT_ALIASES)
    )
    if name in _THREAT_ALIASES and len(threat_idents) == 1:
        return threat_idents[0]
    return name


def _roster_alias_relations(script: dict | None,
                            identifiers: set[str]) -> dict[str, str]:
    """名册 aliases 与全局唯一 address_forms(by=='') → identifier.

    单一来源复用 `quality_issues._build_character_canonical_map`（与质量门同口径）：
    多角色共享同一称呼时不猜；已登记 identifier 优先，不覆盖身份本身。
    """
    from step01_script_gen.quality_issues import _build_character_canonical_map

    chars = script.get("characters") if isinstance(script, dict) else None
    canon = _build_character_canonical_map(chars or [])
    return {
        term: target
        for term, target in canon.items()
        if term not in identifiers and target in identifiers
    }


def _replace_registered_terms(value: str, mapping: dict[str, str],
                              identifiers: set[str]) -> str:
    """单遍最长优先改写表层称谓；已登记 identifier 整段命中时原样保留."""
    if not mapping or not value:
        return value
    tokens = sorted({*mapping.keys(), *(i for i in identifiers if i)},
                    key=len, reverse=True)
    out: list[str] = []
    i, total = 0, len(value)
    while i < total:
        matched = next((tok for tok in tokens if value.startswith(tok, i)), "")
        if not matched:
            out.append(value[i])
            i += 1
            continue
        if matched in mapping and matched not in identifiers:
            out.append(mapping[matched])
        else:
            out.append(matched)
        i += len(matched)
    return "".join(out)


def _replace_threat_aliases(value: str, identifiers: set[str],
                            relations: dict | None = None) -> str:
    """单遍把 main_subject 中的威胁泛称折叠到唯一威胁登记名.

    已登记 identifier（含带限定词威胁名）整段命中时原样保留，避免
    「神秘人→水中刺客」后又被「刺客→水中刺客」二次改写成「水中水中刺客」。
    """
    replacements = {
        alias: canon
        for alias in _THREAT_ALIASES
        if (canon := _canonical(alias, identifiers, relations)) != alias
    }
    if not replacements or not value:
        return value
    tokens = sorted(
        {*replacements.keys(), *(ident for ident in identifiers if ident)},
        key=len, reverse=True,
    )
    out: list[str] = []
    i, total = 0, len(value)
    while i < total:
        matched = next((tok for tok in tokens if value.startswith(tok, i)), "")
        if not matched:
            out.append(value[i])
            i += 1
            continue
        if matched in replacements and matched not in identifiers:
            out.append(replacements[matched])
        else:
            out.append(matched)
        i += len(matched)
    return "".join(out)


def _merge_entry(dst: dict, src: dict, location: str = "") -> list[str]:
    conflicts = []
    for key in ("position", "gaze_target", "surface"):
        if not str(dst.get(key) or "").strip() and str(src.get(key) or "").strip():
            # position 是**被校验字段**（multi_person_staging）：只搬合法空间词，
            # 否则等于把 frame_layouts 里的非法值倒灌进 char_layout。
            if key == "position" and not is_valid_position(str(src[key]), location):
                conflicts.append(key)
                continue
            dst[key] = src[key]
        elif (str(dst.get(key) or "").strip() and str(src.get(key) or "").strip()
              and str(dst.get(key)) != str(src.get(key))):
            conflicts.append(key)
    for key in ("pose", "facing"):
        if key == "facing":
            # facing 是**朝向**字段：pose 文案（「站立目闪」「哄笑」）不得写进来。
            # 旧实现只比长度，长一点的姿态词就会覆盖合法朝向（运行 B shot 23 实测）。
            if not is_valid_facing(str(src.get(key) or "")):
                continue
            if not is_valid_facing(str(dst.get(key) or "")):
                dst[key] = src[key]
                continue
        if len(str(src.get(key) or "")) > len(str(dst.get(key) or "")):
            dst[key] = src[key]
    props = list(dst.get("props") or []) + list(src.get("props") or [])
    dst["props"] = list(dict.fromkeys(str(p) for p in props if str(p).strip()))
    if is_on_screen(dst) != is_on_screen(src):
        # Prefer the entry with stronger visible evidence; do not OR-guess.
        dst_strength = len(str(dst.get("pose") or "")) + len(dst.get("props") or [])
        src_strength = len(str(src.get("pose") or "")) + len(src.get("props") or [])
        if src_strength > dst_strength:
            dst["on_screen"] = is_on_screen(src)
        conflicts.append("on_screen")
    return conflicts


class IdentityUnificationConstraint(Constraint):
    name = "identity_unification"
    severity = Severity.HARD

    @staticmethod
    def _protected(ctx, idx, path: str) -> bool:
        """该镜头是否属于本轮已修复镜头（不重算 char_layout）."""
        fn = getattr(ctx, "is_shot_repaired", None)
        if callable(fn):
            return bool(fn(idx))
        repaired = getattr(ctx, "repair_shot_indices", ()) or ()
        return idx in repaired

    def apply(self, ctx) -> list[RepairRecord]:
        identifiers = {
            str(c.get("identifier") or "").strip()
            for c in (ctx.script.get("characters") or [])
            if isinstance(c, dict) and str(c.get("identifier") or "").strip()
        }
        # S12-2：审计声明的 `{表层称谓: identifier}`（结构化 `character_aliases`）。
        # 只保留目标真在注册表里的条目；其余不猜（与「未声明」等价）。
        _relations_raw = getattr(ctx, "audit_relations", None) or {}
        explicit = {
            str(k).strip(): str(v).strip()
            for k, v in dict(_relations_raw).items()
            if str(k).strip() and str(v).strip()
            and str(v).strip() in identifiers
        }
        # 名册 aliases 与全局唯一 address_forms(by=="") 对齐 quality_issues 规范名口径；
        # 显式审计声明优先于名册自动推断。
        relations = _roster_alias_relations(ctx.script, identifiers)
        relations.update(explicit)
        repairs: list[RepairRecord] = []
        for shot, is_hook, idx in self.iter_shots_and_hook(ctx):
            layouts = shot.get("frame_layouts")
            if not isinstance(layouts, dict):
                continue
            old_names = []
            for bucket in ("ff", "lf"):
                old_names.extend(
                    str(e.get("name") or "")
                    for e in (layouts.get(bucket) or [])
                    if isinstance(e, dict)
                )
            for kfs in (layouts.get("kfs") or []):
                if isinstance(kfs, list):
                    old_names.extend(
                        str(e.get("name") or "")
                        for e in kfs if isinstance(e, dict)
                    )
            changed_names = False
            for bucket in ("ff", "lf"):
                entries = layouts.get(bucket)
                if not isinstance(entries, list):
                    continue
                merged: dict[str, dict] = {}
                order: list[str] = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    canon = _canonical(entry.get("name", ""), identifiers, relations)
                    if canon != str(entry.get("name") or "").strip():
                        changed_names = True
                    if not canon:
                        continue
                    item = dict(entry)
                    item["name"] = canon
                    if canon in merged:
                        _conflicts = _merge_entry(merged[canon], item, str(shot.get('location') or ''))
                        if _conflicts:
                            ctx.record_violation(Violation(
                                constraint_name=self.name,
                                severity=Severity.WARN,
                                shot_index=None if is_hook else shot.get("index", idx),
                                field="frame_layouts",
                                message=(
                                    f"身份 {canon} 合并字段冲突：{_conflicts}；"
                                    "已保留证据更强项，未拼接冲突字段"
                                ),
                                repaired=False,
                            ))
                    else:
                        merged[canon] = item
                        order.append(canon)
                named = [n for n in order if n not in _COLLECTIVES]
                cleaned = []
                for name in order:
                    item = merged[name]
                    if name in _COLLECTIVES:
                        pose = str(item.get("pose") or "").strip()
                        if len(named) >= 2 and (not pose or pose == name or item.get("props") in (None, [])):
                            changed_names = True
                            continue
                    cleaned.append(item)
                layouts[bucket] = cleaned
            kfs = layouts.get("kfs")
            if isinstance(kfs, list):
                new_kfs = []
                for spec in kfs:
                    if not isinstance(spec, list):
                        new_kfs.append(spec)
                        continue
                    merged: dict[str, dict] = {}
                    order: list[str] = []
                    for entry in spec:
                        if not isinstance(entry, dict):
                            continue
                        canon = _canonical(entry.get("name", ""), identifiers, relations)
                        if canon != str(entry.get("name") or "").strip():
                            changed_names = True
                        if not canon:
                            continue
                        item = dict(entry)
                        item["name"] = canon
                        if canon in merged:
                            _conflicts = _merge_entry(merged[canon], item, str(shot.get('location') or ''))
                            if _conflicts:
                                ctx.record_violation(Violation(
                                    constraint_name=self.name,
                                    severity=Severity.WARN,
                                    shot_index=None if is_hook else shot.get("index", idx),
                                    field="frame_layouts.kfs",
                                    message=(
                                        f"身份 {canon} 合并字段冲突：{_conflicts}；"
                                        "已保留证据更强项，未拼接冲突字段"
                                    ),
                                    repaired=False,
                                ))
                        else:
                            merged[canon] = item
                            order.append(canon)
                    named = [n for n in order if n not in _COLLECTIVES]
                    cleaned = []
                    for name in order:
                        item = merged[name]
                        if name in _COLLECTIVES:
                            pose = str(item.get("pose") or "").strip()
                            if len(named) >= 2 and (not pose or pose == name or item.get("props") in (None, [])):
                                changed_names = True
                                continue
                        cleaned.append(item)
                    new_kfs.append(cleaned)
                layouts["kfs"] = new_kfs
            if old_names and changed_names:
                repairs.append(RepairRecord(
                    constraint_name=self.name,
                    shot_index=None if is_hook else shot.get("index", idx),
                    action="rewrite",
                    target="frame_layouts",
                    detail="统一威胁别名并移除无依据群演占位",
                ))
            # Rebuild legacy char_layout from canonical ff roster.
            ff_on = [e for e in (layouts.get("ff") or []) if isinstance(e, dict) and is_on_screen(e)]
            # 修复轮里 char_layout 是本轮授权目标 ⇒ 不重建（重建会覆盖模型刚写好的
            # 站位/朝向，运行 B shot 12/23 的 postprocess_target_lost 就是这样来的）。
            if ff_on and not self._protected(ctx, idx, "char_layout"):
                old_layout = [e for e in (shot.get("char_layout") or []) if isinstance(e, dict)]
                old_by_name = {str(e.get("name") or ""): e for e in old_layout}
                _loc = str(shot.get("location") or "")
                rebuilt = []
                for i, entry in enumerate(ff_on):
                    name = str(entry.get("name") or "").strip()
                    if not name:
                        continue
                    old = old_by_name.get(name) or {}
                    _old_pos = str(old.get("position") or "").strip()
                    _pos = str(entry.get("position") or "").strip()
                    if not is_valid_position(_pos, _loc):
                        _pos = _old_pos if is_valid_position(_old_pos, _loc) else "画中"
                    # facing 只认**朝向词**：绝不把 pose 文案（「站立目闪」）写进来。
                    _facing = str(old.get("facing") or "").strip()
                    if not is_valid_facing(_facing):
                        _cand = str(entry.get("facing") or "").strip()
                        _facing = _cand if is_valid_facing(_cand) else ""
                    rebuilt.append({
                        "name": name,
                        "position": _pos,
                        "facing": _facing,
                        "role": "主" if i == 0 else "次",
                        "surface": old.get("surface") or entry.get("surface") or "",
                    })
                if rebuilt != old_layout:
                    shot["char_layout"] = rebuilt
            main_subject = str(shot.get("main_subject") or "")
            if main_subject:
                new_main = main_subject
                # S12-2：先按审计**声明**/名册别名与称呼的身份关系改写表层称谓
                # （长称谓优先，已登记 identifier 原样保留），再走威胁别名归一。
                new_main = _replace_registered_terms(new_main, relations, identifiers)
                new_main = _replace_threat_aliases(new_main, identifiers, relations)
                if any(x in new_main for x in _COLLECTIVES) and (layouts.get("ff") or []):
                    first = next((str(e.get("name") or "") for e in layouts["ff"]
                                  if isinstance(e, dict) and str(e.get("name") or "") not in _COLLECTIVES), "")
                    if first:
                        new_main = first
                if new_main != main_subject:
                    repairs.append(RepairRecord(
                        constraint_name=self.name,
                        shot_index=None if is_hook else shot.get("index", idx),
                        action="rewrite",
                        target="main_subject",
                        before=main_subject,
                        after=new_main,
                        detail="按审计声明的身份关系归一表层称谓",
                    ))
                shot["main_subject"] = new_main
        return repairs


__all__ = ["IdentityUnificationConstraint"]

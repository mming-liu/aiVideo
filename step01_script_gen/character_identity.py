"""Unified character identity resolution, order-independent dedup, and candidate bank commit."""
from __future__ import annotations

import re

_REVEAL_CONTEXT_MARKERS = ("真名", "本名", "揭晓")


def _infer_revealed_new_ident(
    orig_ident: str,
    forms: list,
    character_bank,
) -> str | None:
    """当模型把 revealed_from 与 identifier 填成同一旧名时，从 address_forms 找唯一揭晓真名."""
    candidates: list[str] = []
    for fm in forms:
        if not isinstance(fm, dict):
            continue
        if str(fm.get("by") or "").strip():
            continue
        ctx = str(fm.get("context") or "")
        if not any(m in ctx for m in _REVEAL_CONTEXT_MARKERS):
            continue
        term = str(fm.get("term") or "").strip()
        if not term or term == orig_ident:
            continue
        if character_bank.get_character(term) is not None:
            continue
        if term not in candidates:
            candidates.append(term)
    return candidates[0] if len(candidates) == 1 else None


def _norm_static(text: object) -> str:
    return re.sub(r"[\s，,、；;。！!？?]+", "", str(text or ""))


def merge_same_batch_alias_entries(
    chars: list[dict],
    character_bank,
) -> list[dict]:
    """同批与库内强证据归并：同姓(2-4字中文名)+静态特征全同+(常服全同或context指认)."""
    if not isinstance(chars, list) or character_bank is None:
        return chars

    batch_known: dict[str, dict] = {}
    for c in chars:
        if not isinstance(c, dict):
            continue
        ident = str(c.get("identifier") or c.get("name") or "").strip()
        if ident and character_bank.get_character(ident) is not None:
            batch_known[ident] = c

    bank_ids = (
        list(character_bank.get_all_identifiers() or [])
        if hasattr(character_bank, "get_all_identifiers")
        else list(batch_known.keys())
    )
    known_candidates: list[tuple[str, dict | None, dict]] = []
    for kid in bank_ids:
        kstr = str(kid).strip()
        if not kstr or not re.fullmatch(r"[\u4e00-\u9fff]{2,4}", kstr):
            continue
        kbank = character_bank.get_character(kstr)
        if isinstance(kbank, dict):
            known_candidates.append((kstr, batch_known.get(kstr), kbank))
    if not known_candidates:
        return chars

    merged_drop: set[int] = set()
    for idx_b, b in enumerate(chars):
        if not isinstance(b, dict):
            continue
        ident_b = str(b.get("identifier") or b.get("name") or "").strip()
        if not ident_b or not re.fullmatch(r"[\u4e00-\u9fff]{2,4}", ident_b):
            continue
        if character_bank.get_character(ident_b) is not None:
            continue
        resolved_b = (
            character_bank.resolve_canonical_name(ident_b)
            if hasattr(character_bank, "resolve_canonical_name")
            else ""
        )
        if resolved_b and resolved_b != ident_b and character_bank.get_character(resolved_b) is not None:
            continue
        static_b = _norm_static(b.get("static_features"))
        if not static_b:
            continue
        dyn_b = _norm_static(b.get("dynamic_features"))

        matched: list[tuple[str, dict | None]] = []
        for ident_a, batch_a, bank_a in known_candidates:
            if ident_a == ident_b or ident_a[0] != ident_b[0]:
                continue
            ref_static = _norm_static((batch_a or {}).get("static_features") or bank_a.get("static_features"))
            if not ref_static or ref_static != static_b:
                continue
            ref_dyn = _norm_static(bank_a.get("dynamic_features") or (batch_a or {}).get("dynamic_features"))
            dyn_match = bool(dyn_b and ref_dyn and dyn_b == ref_dyn)
            ctx_match = bool(
                batch_a is not None
                and any(
                    isinstance(fm, dict) and ident_b in str(fm.get("context") or "")
                    for fm in (batch_a.get("address_forms") or [])
                )
            )
            if not (dyn_match or ctx_match):
                continue
            matched.append((ident_a, batch_a))

        if len(matched) == 1:
            ident_a, batch_a = matched[0]
            if batch_a is not None:
                a_forms = list(batch_a.get("address_forms") or [])
                a_forms.append({"term": ident_b, "by": "", "context": "同批强证据归并异称"})
                for fm in (b.get("address_forms") or []):
                    if isinstance(fm, dict):
                        a_forms.append(fm)
                batch_a["address_forms"] = a_forms
                merged_drop.add(idx_b)
            else:
                b_forms = list(b.get("address_forms") or [])
                b_forms.append({"term": ident_b, "by": "", "context": "库内强证据归并异称"})
                b["identifier"] = ident_a
                if "name" in b:
                    b["name"] = ident_a
                b["is_new"] = False
                b["address_forms"] = b_forms

    if not merged_drop:
        return chars
    return [c for i, c in enumerate(chars) if i not in merged_drop]


def _resolve_entry_identity(
    c: dict,
    character_bank,
    dead_set: set[str],
    *,
    chapter_num: int | None = None,
) -> tuple[str, dict | None, list[dict]]:
    """先解析规范身份（含 revealed_from 揭晓升级与称谓反查），再供死活保护与去重消费."""
    orig_ident = str(c.get("identifier") or c.get("name") or "").strip()
    forms = list(c.get("address_forms") or [])
    if not orig_ident:
        return "", None, forms

    revealed_from = str(c.get("revealed_from") or "").strip()
    if revealed_from and revealed_from not in dead_set:
        rev_char = character_bank.get_character(revealed_from)
        if isinstance(rev_char, dict):
            rev_canon = str(rev_char.get("identifier") or revealed_from).strip()
            if rev_canon and rev_canon not in dead_set:
                target_ident = orig_ident
                if revealed_from == orig_ident:
                    inferred = _infer_revealed_new_ident(orig_ident, forms, character_bank)
                    if inferred:
                        target_ident = inferred
                if target_ident != rev_canon or revealed_from != orig_ident:
                    upgraded = (
                        character_bank.upgrade_canonical_identifier(
                            rev_canon, target_ident, chapter_num=chapter_num,
                        )
                        if hasattr(character_bank, "upgrade_canonical_identifier")
                        else rev_char
                    )
                    if isinstance(upgraded, dict):
                        canon = str(upgraded.get("identifier") or target_ident).strip()
                        if canon != orig_ident:
                            c["identifier"] = canon
                        forms.append({"term": revealed_from, "by": "", "context": "身份揭晓前称谓"})
                        return canon, upgraded, forms

    existing_char = character_bank.get_character(orig_ident)
    if existing_char is not None:
        canon = str(existing_char.get("identifier") or orig_ident).strip()
        if canon != orig_ident:
            c["identifier"] = canon
            forms.append({"term": orig_ident, "by": "", "context": ""})
        return canon, existing_char, forms

    if hasattr(character_bank, "resolve_canonical_name"):
        resolved = character_bank.resolve_canonical_name(orig_ident)
        resolved_char = character_bank.get_character(resolved) if resolved else None
        if isinstance(resolved_char, dict):
            canon = str(resolved_char.get("identifier") or resolved).strip()
            if canon != orig_ident:
                c["identifier"] = canon
                forms.append({"term": orig_ident, "by": "", "context": ""})
            return canon, resolved_char, forms

    if forms:
        matched_canons: list[str] = []
        for form in forms:
            if not isinstance(form, dict):
                continue
            term = str(form.get("term") or "").strip()
            if not term:
                continue
            hit = character_bank.get_character(term)
            if hit is None and hasattr(character_bank, "resolve_canonical_name"):
                rname = character_bank.resolve_canonical_name(term)
                hit = character_bank.get_character(rname) if rname else None
            if isinstance(hit, dict):
                canon = str(hit.get("identifier") or "").strip()
                if canon and canon not in dead_set and canon not in matched_canons:
                    matched_canons.append(canon)
        if len(matched_canons) == 1:
            canon = matched_canons[0]
            existing = character_bank.get_character(canon)
            if canon != orig_ident:
                c["identifier"] = canon
                forms.append({"term": orig_ident, "by": "", "context": ""})
            return canon, existing, forms

    return orig_ident, None, forms


def apply_extracted_characters_to_bank(
    chars: list[dict],
    character_bank,
    chapter_num: int,
    *,
    prior_dead_characters: set[str] | None = None,
    logger=None,
) -> list[dict]:
    """将提取结果安全写入候选角色库：先归一规范身份再检查已故保护，避免别名绕过."""
    dead_set = {str(n).strip() for n in (prior_dead_characters or ()) if str(n).strip()}
    chars = merge_same_batch_alias_entries(chars, character_bank)
    for c in chars:
        if not isinstance(c, dict):
            continue
        ident, existing_char, forms = _resolve_entry_identity(
            c, character_bank, dead_set, chapter_num=chapter_num,
        )
        if not ident:
            continue

        is_dead = ident in dead_set or (
            isinstance(existing_char, dict) and existing_char.get("alive") is False
        )
        if is_dead and existing_char is not None:
            if forms:
                character_bank.update_address_forms(ident, forms)
            if logger is not None:
                logger.warn(
                    f"[WARN] 角色「{ident}」在前章已故（alive=false）且已存在于角色库，"
                    "跳过本章常服覆写与新注册，保留既有常服基线"
                )
            continue

        if existing_char is not None:
            if forms:
                character_bank.update_address_forms(ident, forms)
            if c.get("dynamic_features"):
                character_bank.update_dynamic_features(
                    ident, c.get("dynamic_features", ""),
                )
                character_bank.update_character_chapter(ident, chapter_num)
        else:
            if c.get("is_new") is False and logger is not None:
                logger.warn(
                    f"[WARN] 角色「{ident}」标记 is_new=false 但未在角色库或称谓映射中命中，"
                    "回退为新建注册（避免静默丢弃）"
                )
            character_bank.register_character(
                ident,
                c.get("static_features", ""),
                c.get("dynamic_features", ""),
                chapter_num,
                address_forms=forms,
            )
    return chars


def sync_script_characters_address_forms(
    chars: list[dict],
    character_bank,
    *,
    baseline_bank=None,
) -> list[dict]:
    """顺序无关地同步与归并 script['characters']：属性按规范源与确定性规则裁决."""
    if not isinstance(chars, list) or character_bank is None:
        return chars
    unique_map = (
        character_bank.get_unique_alias_map()
        if hasattr(character_bank, "get_unique_alias_map")
        else {}
    )
    base_ref = baseline_bank if baseline_bank is not None else character_bank
    grouped: dict[str, list[tuple[str, dict, dict]]] = {}
    passthrough: list[dict] = []

    for c in chars:
        if not isinstance(c, dict):
            continue
        ident = str(c.get("identifier") or c.get("name") or "").strip()
        if not ident:
            passthrough.append(c)
            continue
        bank_char = character_bank.get_character(ident)
        if not isinstance(bank_char, dict):
            passthrough.append(c)
            continue
        canon = str(bank_char.get("identifier") or ident).strip()
        grouped.setdefault(canon, []).append((ident, c, bank_char))

    out: list[dict] = list(passthrough)
    for canon in sorted(grouped):
        items = grouped[canon]
        # 确定性主条目选择：优先原始 identifier == canon，其次按原始名排序
        items_sorted = sorted(items, key=lambda it: (it[0] != canon, it[0]))
        _, primary_src, bank_char = items_sorted[0]
        merged = dict(primary_src)
        merged["identifier"] = canon
        if "name" in merged:
            merged["name"] = canon

        all_forms = list(bank_char.get("address_forms") or [])
        all_aliases: list[str] = []
        any_visible = False
        for orig_ident, src, _ in items_sorted:
            if src.get("is_visible") is True:
                any_visible = True
            all_forms.extend(src.get("address_forms") or [])
            if orig_ident != canon:
                all_forms.append({"term": orig_ident, "by": "", "context": ""})
                all_aliases.append(orig_ident)
            all_aliases.extend(src.get("aliases") or [])

        merged_forms = character_bank._normalize_address_forms(all_forms, canonical=canon)
        derived_aliases = [
            f["term"] for f in merged_forms
            if not f.get("by") and (unique_map.get(f["term"]) == canon or f["term"] in all_aliases)
        ]
        if merged_forms or "address_forms" in merged or "address_forms" in bank_char:
            merged["address_forms"] = merged_forms
        if derived_aliases or "aliases" in merged:
            merged["aliases"] = list(dict.fromkeys([*derived_aliases, *all_aliases]))
        if "is_visible" in merged or any_visible:
            merged["is_visible"] = any_visible
        # is_new 由基线库是否存在该实体决定（存在则为 False）
        in_baseline = (
            base_ref.has_character(canon)
            if hasattr(base_ref, "has_character")
            else False
        )
        if "is_new" in merged or in_baseline:
            merged["is_new"] = not in_baseline
        out.append(merged)
    return out


def resolve_extracted_characters_for_outline(
    chars: list[dict],
    character_bank,
    *,
    chapter_num: int | None = None,
    prior_dead_characters: set[str] | None = None,
) -> list[dict]:
    """大纲消费前先对提取角色做统一身份解析（含 revealed_from 升级与称谓反查），避免分裂名册."""
    if not isinstance(chars, list) or character_bank is None:
        return chars or []
    dead_set = {str(n).strip() for n in (prior_dead_characters or ()) if str(n).strip()}
    chars = merge_same_batch_alias_entries(chars, character_bank)
    for c in chars:
        if not isinstance(c, dict):
            continue
        ident, _, forms = _resolve_entry_identity(
            c, character_bank, dead_set, chapter_num=chapter_num,
        )
        if ident:
            c["identifier"] = ident
            if forms:
                c["address_forms"] = forms
    return chars


def commit_candidate_character_bank(
    candidate_bank,
    *,
    status: str,
    best_guard_selected: bool,
    run_id: str,
    call_ids: list[str] | tuple[str, ...],
    logger=None,
    raise_on_failure: bool = False,
) -> bool:
    """仅当本轮正式 COMMITTED 且未回退到历史 BEST-GUARD 旧稿时，才落盘候选角色库."""
    if str(status or "") != "COMMITTED" or best_guard_selected:
        if logger is not None:
            logger.info(
                "[INFO] 本轮未采纳新稿（status=%s, best_guard=%s）⇒ 候选角色库不写盘，保留既有基线"
                % (status, best_guard_selected)
            )
        return False
    ok = bool(candidate_bank.save(run_id=run_id, call_ids=list(call_ids or ())))
    if not ok:
        if logger is not None:
            logger.warn("[WARN] 角色库提交写盘失败（盘上原样保留）")
        if raise_on_failure:
            raise RuntimeError("候选角色库提交写盘失败，中止 COMMITTED 发布")
    return ok


_NON_CHARACTER_SPEAKER_LABELS = frozenset({
    "旁白", "画外音", "内心旁白", "内心独白", "独白", "解说", "系统",
})


def _is_non_character_speaker(name: str) -> bool:
    from shared.dialogue import is_narrator_identity

    s = str(name or "").strip()
    return not s or is_narrator_identity(s) or s in _NON_CHARACTER_SPEAKER_LABELS


def _extract_subject_tokens(ms: str, known_names: set[str] | None = None) -> list[str]:
    """Split `main_subject` without breaking registered names containing `与`/`和` (e.g. `郑和`)."""
    text = str(ms or "").strip()
    if not text:
        return []
    known = known_names or set()
    out: list[str] = []
    for seg in re.split(r"[、，,/]+", text):
        s = seg.strip()
        if not s:
            continue
        if s in known:
            out.append(s)
            continue
        if "与" in s or "和" in s:
            parts = [p.strip() for p in re.split(r"[与和]+", s)]
            if len(parts) >= 2 and all(parts) and (any(p in known for p in parts) or all(len(p) >= 2 for p in parts)):
                out.extend(parts)
                continue
        out.append(s)
    return out


def _collect_script_used_character_names(script: dict) -> list[str]:
    """按出现顺序收集剧本中实际出镜/主语/发声的角色名（过滤非角色声源，去重保序）."""
    if not isinstance(script, dict):
        return []
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(val: object, *, speaker: bool = False) -> None:
        s = str(val or "").strip()
        if not s or s in seen:
            return
        if speaker and _is_non_character_speaker(s):
            return
        seen.add(s)
        ordered.append(s)

    units = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    if isinstance(script.get("hook"), dict):
        units.append(script["hook"])

    roster_names = {
        str(c.get("identifier") or c.get("name") or "").strip()
        for c in (script.get("characters") or []) if isinstance(c, dict)
    }
    scene_excluded: set[str] = set()
    scene_objs = script.get("scene_objects") or {}
    if isinstance(scene_objs, dict):
        for k, obj in scene_objs.items():
            if k:
                scene_excluded.add(str(k).strip())
            if isinstance(obj, dict):
                for term in (obj.get("consistent_terms") or []):
                    if term:
                        scene_excluded.add(str(term).strip())
    for p in (script.get("props") or []):
        if isinstance(p, dict):
            for pk in (p.get("id"), p.get("name")):
                if pk:
                    scene_excluded.add(str(pk).strip())
    for sp in ((script.get("spatial_contract") or {}).get("spaces") or []):
        if isinstance(sp, dict):
            for sk in (sp.get("id"), sp.get("name")):
                if sk:
                    scene_excluded.add(str(sk).strip())

    layout_and_speech_names: set[str] = set()
    subject_tokens_by_shot: list[list[str]] = []
    for shot in units:
        layouts = shot.get("frame_layouts")
        if isinstance(layouts, dict):
            frames = [layouts.get("ff"), *(layouts.get("kfs") or []), layouts.get("lf")]
            for fr in frames:
                if not isinstance(fr, list):
                    continue
                for row in fr:
                    if isinstance(row, dict) and row.get("presence") != "absent":
                        nm = str(row.get("name") or "").strip()
                        if nm:
                            layout_and_speech_names.add(nm)
                            _add(nm)
        speech = shot.get("speech")
        if isinstance(speech, dict):
            for w in speech.get("windows") or []:
                if isinstance(w, dict):
                    sp_nm = str(w.get("speaker") or "").strip()
                    if sp_nm and not _is_non_character_speaker(sp_nm):
                        layout_and_speech_names.add(sp_nm)
                    _add(sp_nm, speaker=True)
        ms = str(shot.get("main_subject") or "").strip()
        toks = [
            tok for tok in _extract_subject_tokens(ms, roster_names | layout_and_speech_names)
            if tok and not _is_non_character_speaker(tok) and tok not in scene_excluded
        ]
        subject_tokens_by_shot.append(toks)
    known_char_names = roster_names | layout_and_speech_names
    for toks in subject_tokens_by_shot:
        for tok in toks:
            if tok in known_char_names:
                _add(tok)
    return ordered


def reconcile_candidate_characters_with_bank(
    script: dict,
    extracted_chars: list[dict],
    character_bank,
    *,
    chapter_num: int = 1,
    baseline_bank=None,
    logger=None,
) -> tuple[list[dict], dict]:
    """WP2：统一实体登记与名册对齐（协调 预提取/候选名册/角色库/镜头布局 三方差异）.

    - 剧本实际出镜/发声但预提取遗漏的已知库角色：自动补入名册；
    - 剧本实际出镜/发声且在原始候选名册中有非空外貌特征的新主体：受控补录至候选库；
    - 无库记录且无外貌特征的幻觉/错字裸名：禁止写库，记入 `unregistered_missing` 留待门禁阻断；
    - 返回 `(对齐后的 script['characters'], roster_diff 诊断摘要)`。
    """
    if not isinstance(script, dict) or character_bank is None:
        return list(extracted_chars or []), {
            "added_from_script": [], "resolved_aliases": [], "unregistered_missing": [],
        }

    raw_by_ident: dict[str, dict] = {}
    for c in (script.get("characters") or []):
        if isinstance(c, dict):
            ident = str(c.get("identifier") or c.get("name") or "").strip()
            if ident and ident not in raw_by_ident:
                raw_by_ident[ident] = c

    working: list[dict] = [dict(c) for c in (extracted_chars or []) if isinstance(c, dict)]
    present_idents: set[str] = set()
    for c in working:
        ident = str(c.get("identifier") or c.get("name") or "").strip()
        if ident:
            bchar = character_bank.get_character(ident)
            canon = str((bchar or {}).get("identifier") or ident).strip()
            present_idents.add(canon)

    used_names = _collect_script_used_character_names(script)
    added_from_script: list[str] = []
    resolved_aliases: list[tuple[str, str]] = []
    unregistered_missing: list[str] = []

    for name in used_names:
        if _is_non_character_speaker(name):
            continue
        bchar = character_bank.get_character(name)
        if not isinstance(bchar, dict) and hasattr(character_bank, "resolve_canonical_name"):
            rname = character_bank.resolve_canonical_name(name)
            if rname and rname != name:
                bchar = character_bank.get_character(rname)
        if isinstance(bchar, dict):
            canon = str(bchar.get("identifier") or name).strip()
            if canon != name:
                resolved_aliases.append((name, canon))
            if canon not in present_idents:
                working.append({
                    "identifier": canon,
                    "static_features": bchar.get("static_features", ""),
                    "dynamic_features": bchar.get("dynamic_features", ""),
                    "address_forms": list(bchar.get("address_forms") or []),
                    "is_visible": True,
                })
                present_idents.add(canon)
                added_from_script.append(canon)
        elif name not in present_idents:
            raw_entry = raw_by_ident.get(name)
            static_f = str((raw_entry or {}).get("static_features") or "").strip()
            dyn_f = str((raw_entry or {}).get("dynamic_features") or "").strip()
            if isinstance(raw_entry, dict) and (static_f or dyn_f):
                forms = list(raw_entry.get("address_forms") or [])
                character_bank.register_character(
                    name, static_f, dyn_f, chapter_num, address_forms=forms,
                )
                working.append({
                    "identifier": name,
                    "static_features": static_f,
                    "dynamic_features": dyn_f,
                    "address_forms": forms,
                    "is_visible": True,
                    "is_new": True,
                })
                present_idents.add(name)
                added_from_script.append(name)
            else:
                unregistered_missing.append(name)

    if added_from_script and logger is not None:
        logger.info(
            f"[WP2] 实体名册对齐补录 {len(added_from_script)} 个剧本在场角色：{added_from_script}"
        )
    if unregistered_missing and logger is not None:
        logger.warn(
            f"[WP2] 发现 {len(unregistered_missing)} 个无库记录且无外貌特征的未登记裸名（禁止写库）：{unregistered_missing}"
        )

    synced = sync_script_characters_address_forms(
        working, character_bank, baseline_bank=baseline_bank,
    )
    return synced, {
        "added_from_script": added_from_script,
        "resolved_aliases": resolved_aliases,
        "unregistered_missing": unregistered_missing,
    }

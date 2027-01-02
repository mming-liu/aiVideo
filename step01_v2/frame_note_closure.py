"""Evidence-backed visual-note normalization before independent final audit.

Never add actors, modify events, rewrite voices, or weaken quality gates. Only
remove standalone explicit cropping declarations about already excluded actors,
and make an independently proven deceased actor's existing passive corpse text
unambiguous. A proposed change must satisfy the same corpse predicate.
"""
from __future__ import annotations

import re
from copy import deepcopy


def _offscreen_clause(text, name):
    # Narrow standalone camera-exclusion phrase, not a generic name scrub.
    # No actions, other subjects or story information are accepted in the span.
    subject = re.escape(name) + r"(?:的)?(?:遗体|尸身|尸体)?"
    pattern = re.compile(r"([，,；;。！？!?]|^)\s*" + subject
                         + r"被裁在画框(?:上方|下方|左侧|右侧)?之外\s*([，,；;。！？!?]|$)")
    def trim(m):
        before, after = m.group(1), m.group(2)
        return after if before else ""
    revised = pattern.sub(trim, text)
    return revised if revised.strip("，,；;。！？!? ") else text


def _neutralize_group_crops(note, frame, rows, actor_names):
    """An entire shared crop clause may be neutralized only as one atomic group."""
    groups = {}
    for crop in frame.get("framing", {}).get("cropped_actors", []):
        basis = crop.get("basis")
        if isinstance(basis, str):
            groups.setdefault(basis, []).append(crop)
    offscreen = {row.get("name") for row in rows if row.get("on_screen") is False}
    visible = {row.get("name") for row in rows if row.get("on_screen") is True}
    changed = []
    for basis, crops in groups.items():
        match = re.fullmatch(r"(.+?)(被紧裁在画外|被裁在画外)", basis)
        # A complete camera-only sentence may name the visible group before
        # the exclusion. Preserve that affirmative prefix verbatim. Only the
        # exact named exclusion of the independently cropped group is neutralized.
        paired = re.fullmatch(r"(画面(?:仅取|只取)([^，。；！？]+)，)([^，。；！？]+)(被紧裁在画外|被裁在画外)([。]?)", basis)
        if (not match and not paired) or len(crops) < 2:
            continue

        def resolve_list(text, allowed):
            result = []
            for label in re.split(r"[、与和]", text):
                matches = [name for name in allowed if name and
                           (label == name or re.fullmatch(re.escape(name) + r"(?:的)?(?:遗体|尸身|尸体|尸首)", label))]
                if len(matches) != 1:
                    return []
                result.append(matches[0])
            return result

        if paired:
            shown = resolve_list(paired.group(2), visible)
            if not shown or len(shown) != len(set(shown)) or set(shown) != visible:
                continue
            names = resolve_list(paired.group(3), offscreen)
        else:
            names = re.split(r"[、与和]", match.group(1))
        resolved = [actor_names.get(c.get("actor_id")) for c in crops]
        if (len(names) != len(set(names)) or len(names) != len(resolved)
                or set(names) != set(resolved) or not set(names) <= offscreen
                or set(names) & visible or note.count(basis) != 1):
            continue
        end_boundary = "" if paired and paired.group(5) else r"(?=[，,；;。！？!?]|$)"
        clause = re.search(r"(^|[，,；;。！？!?])\s*(" + re.escape(basis) + r")\s*" + end_boundary, note)
        if not clause:
            continue
        suffix = paired.group(4) if paired else match.group(2)
        neutral = "画框边缘紧裁切" if suffix == "被紧裁在画外" else "画框边缘裁切"
        if paired:
            neutral = paired.group(1) + neutral + paired.group(5)
        start, stop = clause.span(2)
        note = note[:start] + neutral + note[stop:]
        for crop in crops:
            crop["basis"] = neutral
        changed.extend(names)
    return note, changed


def normalize_frame_notes(source, projected, prior_handoff):
    from step01_script_gen.chapter_handoff import _director_corpse_at_frame, _ACTIVE_LIVING_ACTION_RE, _PASSIVE_CORPSE_POSE_RE
    from step01_script_gen.quality_issues import has_physical_character_mention

    candidate = deepcopy(source)
    records = []
    chars = (prior_handoff or {}).get("characters") or {}
    deaths = (prior_handoff or {}).get("death_evidence") or {}
    dead = {name for name, row in chars.items() if isinstance(row, dict) and row.get("alive") is False and name in deaths}
    aliases = projected.get("director_actor_aliases") or {}
    actor_names = {a["id"]: a["name"] for a in source.get("actors", [])}
    for index, (raw, shot) in enumerate(zip(candidate.get("shots") or [], projected.get("shots") or [], strict=True), 1):
        for field, frame_key, raw_key in (("ff_desc", "ff", "first"), ("lf_desc", "lf", "last")):
            frame = raw["frames"][raw_key]
            old = frame.get("visual_note")
            if not isinstance(old, str) or old != shot.get(field):
                continue
            rows = shot.get("frame_layouts", {}).get(frame_key, [])
            cast = {row.get("name") for row in rows if isinstance(row, dict) and row.get("name")}
            if not cast:
                continue
            revised, cropped = _neutralize_group_crops(old, frame, rows, actor_names)
            records.extend({"shot": index, "frame": frame_key, "actor": name,
                            "kind": "explicit_camera_exclusion"} for name in cropped)
            for row in rows:
                name = row.get("name") if isinstance(row, dict) else None
                if not isinstance(name, str) or not name:
                    continue
                if row.get("on_screen") is False and has_physical_character_mention(revised, name):
                    # Cropped actor has compiler-owned exact note witness. Keep
                    # the same actor ID/location and the explicit camera cut;
                    # remove the name from BOTH note AND basis, not the proof.
                    crops = [c for c in frame.get("framing", {}).get("cropped_actors", []) if actor_names.get(c.get("actor_id")) == name]
                    new = revised
                    if crops:
                        for crop in crops:
                            basis = crop.get("basis", "")
                            match = re.fullmatch(re.escape(name) + r"(?:的)?(?:遗体|尸身|尸体)?(?:被裁在画框(上方|下方|左侧|右侧)?之外|被裁于画外)", basis)
                            # The basis must occupy an entire affirmative
                            # clause. Substrings of negation or another name
                            # are not semantic evidence for this actor.
                            clause = re.search(r"(^|[，,；;。！？!?])\s*(" + re.escape(basis) + r")\s*(?=[，,；;。！？!?]|$)", new) if match else None
                            if clause and new.count(basis) == 1:
                                neutral = "画框" + (match.group(1) or "边缘") + "裁切"
                                start, stop = clause.span(2)
                                new = new[:start] + neutral + new[stop:]
                                crop["basis"] = neutral
                    else:
                        new = _offscreen_clause(revised, name)
                    if new != revised:
                        records.append({"shot": index, "frame": frame_key, "actor": name, "kind": "explicit_camera_exclusion"})
                        revised = new
                elif row.get("on_screen") is True and name in dead:
                    trial = {**shot, field: revised}
                    if _director_corpse_at_frame(row, trial, frame_key, cast, aliases):
                        continue
                    # First require a direct named body and passive description
                    # within the same clause, no active action after its name.
                    pattern = re.compile(r"(?<!已故)" + re.escape(name) + r"(?:的)?(?:遗体|尸身|尸体)([^，,。；;！？!?]*)")
                    for match in list(pattern.finditer(revised)):
                        tail = match.group(1).replace("保持静止", "静止").replace("保持不动", "一动不动")
                        if _ACTIVE_LIVING_ACTION_RE.search(tail) or not (_PASSIVE_CORPSE_POSE_RE.search(tail) or "仰卧不动" in tail or "静卧" in tail):
                            continue
                        replacement = "已故" + (match.group(0)[:len(match.group(0)) - len(match.group(1))] + tail).replace("仰卧不动", "静止仰卧")
                        prefix = revised[:match.start()]
                        # The comma introduces a complete named passive-body
                        # clause; separate it from the preceding living actor.
                        if prefix.endswith(("，", ",")):
                            prefix = prefix[:-1] + "；"
                        new = prefix + replacement + revised[match.end():]
                        if _director_corpse_at_frame(row, {**shot, field: new}, frame_key, cast, aliases):
                            revised = new
                            records.append({"shot": index, "frame": frame_key, "actor": name, "kind": "verified_prior_death_passive_body"})
                            break
            frame["visual_note"] = revised
        # The lifecycle checker also reads full motion text. In an independently
        # verified deceased actor's exact standalone passive-body clause, the
        # word 保持 is not a physical holding action. Preserve motion timing and
        # rewrite only the equivalent passive phrase, never actual movement.
        for seg_index, segment in enumerate(raw.get("segments", [])):
            old_motion = segment.get("motion")
            if not isinstance(old_motion, str):
                continue
            new_motion = old_motion
            for name in sorted(dead):
                pattern = re.compile(r"(^|[；。！？!?])\s*(?P<loc>[\u4e00-\u9fff]{0,16}(?:内|中|上|旁|侧|边|里|下))?"
                                     + re.escape(name) + r"(?:的)?(?:遗体|尸身|尸体)(?P<passive>保持静止|保持不动)(?=\s*[；。！？!?]|$)")
                match = pattern.search(new_motion)
                if not match:
                    continue
                location = match.group("loc") or ""
                if re.search(r"未|不|并非|不是|假装|没有", location) or any(n and n in location for n in actor_names.values()):
                    continue
                start, stop = match.span("passive")
                new_motion = new_motion[:start] + ("静止" if match.group("passive") == "保持静止" else "一动不动") + new_motion[stop:]
            if new_motion != old_motion:
                segment["motion"] = new_motion
                records.append({"shot": index, "segment_index": seg_index, "kind": "verified_prior_death_passive_motion",
                                "before": old_motion, "after": new_motion})
    return candidate, records


def verify_note_only_projection(before, after, records=()):
    """Only source digest, rendered note and text of exact crop witness may differ."""
    left, right = deepcopy(before), deepcopy(after)
    for record in records:
        if record.get("kind") != "verified_prior_death_passive_motion":
            continue
        shot = left["shots"][record["shot"] - 1]
        segment = shot["motion_segments"][record["segment_index"]]
        if segment.get("text") != record["before"] or shot.get("motion_desc", "").count(record["before"]) != 1:
            raise ValueError("Passive motion normalization lacks exact original projection")
        segment["text"] = record["after"]
        shot["motion_desc"] = shot["motion_desc"].replace(record["before"], record["after"], 1)
    for script in (left, right):
        script.pop("step01_v2_source_sha256", None)
        for shot in script["shots"]:
            shot.pop("ff_desc", None)
            shot.pop("lf_desc", None)
            def strip_basis(value):
                if isinstance(value, dict):
                    return {k: strip_basis(v) for k, v in value.items() if k != "basis"}
                if isinstance(value, list):
                    return [strip_basis(v) for v in value]
                return value
            if "director_frame_views" in shot:
                shot["director_frame_views"] = strip_basis(shot["director_frame_views"])
    if left != right:
        raise ValueError("Frame note closure changed physical, speech or other immutable projected content")

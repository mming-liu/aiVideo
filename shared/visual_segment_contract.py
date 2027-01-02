# -*- coding: utf-8 -*-
"""Three-layer Shot Identity Separation & Spatial Continuity Contract (WP1 + WP3).

Separates three distinct identities (Distilled Rule #49):
1. **Narrative Shot**: frozen Step01 shot/voice/fact/beat/motion/time unit.
   Only narrative shots participate in fact or voice verification.
2. **Visual Segment**: continuous space & action interval derived from a
   narrative shot. Non-continuous space jumps, time jumps, or multi-venue
   montages derive explicit ``hard_cut`` visual segments; insufficient
   continuity or cut-boundary evidence blocks generation instead of guessing.
3. **Render Clip**: capability-bounded execution unit derived from a visual
   segment for a specific provider, model, reference mode, and media policy.

Pure, content-agnostic computation (zero hardcoded story/character/location
names, zero network calls, zero disk writes).
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

VISUAL_SEGMENT_SCHEMA = "visual_segment_plan.v1"
DERIVATION_VERSION = "1"

CONTINUITY_SAME_REGION = "continuous_same_region"
CONTINUITY_CROSS_REGION = "continuous_cross_region"
CONTINUITY_HARD_CUT = "hard_cut"
CONTINUITY_INSUFFICIENT = "insufficient_evidence"

CONTINUITY_CLASSES = (
    CONTINUITY_SAME_REGION,
    CONTINUITY_CROSS_REGION,
    CONTINUITY_HARD_CUT,
    CONTINUITY_INSUFFICIENT,
)

# Video clip execution strategies (WP3)
STRATEGY_DIRECT = "direct"
STRATEGY_CONTINUOUS_SPLIT = "continuous_split"
STRATEGY_HARD_CUT_SEGMENT = "hard_cut_segment"
STRATEGY_OVERSAMPLE_TRIM = "oversample_trim"
STRATEGY_STATIC_HOLD = "static_hold"
STRATEGY_BLOCKED = "blocked"


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _to_ms(seconds: Any) -> int:
    try:
        val = float(seconds)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(val) or val < 0:
        return 0
    return int(round(val * 1000.0))


def _parse_space_region(token: Any) -> tuple[str, str]:
    raw = str(token or "").strip()
    if not raw:
        return "", ""
    if ":" in raw:
        sp, reg = raw.split(":", 1)
        return sp.strip(), reg.strip()
    return raw, ""


def assert_narrative_shot_admissible(unit: dict[str, Any]) -> None:
    """Reject derived visual segments / render clips from narrative fact or voice verification."""
    if not isinstance(unit, dict):
        raise ValueError("narrative unit must be a dict")
    if (
        unit.get("is_derived_segment") is True
        or unit.get("is_derived_clip") is True
        or unit.get("admissible_for_narrative_audit") is False
        or unit.get("identity_layer") in ("visual_segment", "render_clip")
    ):
        raise ValueError(
            "derived visual segment or render clip cannot be re-admitted as a narrative shot "
            "for fact/voice verification"
        )


def _spaces_index(spatial_contract: dict[str, Any] | None) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], str]]:
    spaces_by_id: dict[str, dict[str, Any]] = {}
    region_roles: dict[tuple[str, str], str] = {}
    if not isinstance(spatial_contract, dict):
        return spaces_by_id, region_roles
    for sp in spatial_contract.get("spaces") or ():
        if not isinstance(sp, dict):
            continue
        sid = str(sp.get("id") or "").strip()
        if not sid:
            continue
        spaces_by_id[sid] = sp
        for reg in sp.get("regions") or ():
            if isinstance(reg, dict):
                rid = str(reg.get("id") or "").strip()
                if rid:
                    region_roles[(sid, rid)] = str(reg.get("role") or rid).strip()
    return spaces_by_id, region_roles


def _frame_timestamps_ms(shot: dict[str, Any], duration_ms: int) -> dict[str, int]:
    times: dict[str, int] = {"ff": 0, "lf": duration_ms}
    for i, kf in enumerate(shot.get("keyframes") or ()):
        if isinstance(kf, dict):
            t_ms = _to_ms(kf.get("t_sec"))
            times[f"kf{i}"] = t_ms
    return times


def _frame_layout_for(shot: dict[str, Any], frame_key: str) -> list[dict[str, Any]]:
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return []
    if frame_key == "ff":
        rows = layouts.get("ff") or layouts.get("first_frame") or []
        return [r for r in rows if isinstance(r, dict)]
    if frame_key == "lf":
        rows = layouts.get("lf") or layouts.get("last_frame") or []
        return [r for r in rows if isinstance(r, dict)]
    if frame_key.startswith("kf"):
        try:
            idx = int(frame_key[2:])
        except ValueError:
            return []
        kfs = layouts.get("kfs") or []
        if 0 <= idx < len(kfs) and isinstance(kfs[idx], list):
            return [r for r in kfs[idx] if isinstance(r, dict)]
    return []


def _frame_location_and_entities(
    shot: dict[str, Any],
    frame_key: str,
) -> tuple[tuple[str, str], list[str], list[str]]:
    """Extract primary (space_id, region_id), visible entities, and visible props for a frame."""
    rows = _frame_layout_for(shot, frame_key)
    loc: tuple[str, str] = ("", "")
    entities: list[str] = []
    props: list[str] = []
    for row in rows:
        on_screen = row.get("on_screen")
        presence = str(row.get("presence") or "").strip().lower()
        if on_screen is False or presence == "absent":
            continue
        name = str(row.get("name") or "").strip()
        if name and name not in entities:
            entities.append(name)
        for p in row.get("props") or ():
            ps = str(p or "").strip()
            if ps and ps not in props:
                props.append(ps)
        sup = row.get("support")
        if isinstance(sup, dict) and not loc[0]:
            sid = str(sup.get("id") or "").strip()
            rid = str(sup.get("region_id") or "").strip()
            if sid or rid:
                loc = (sid, rid)
    # Fallback to frame_views / director_frame_views if no actor support declared
    if not loc[0]:
        views = shot.get("director_frame_views")
        if isinstance(views, dict):
            view = views.get(frame_key)
            if isinstance(view, dict):
                sid = str(view.get("space_id") or "").strip()
                regs = view.get("included_regions") or []
                rid = str(regs[0] if regs else view.get("region_id") or "").strip()
                if sid or rid:
                    loc = (sid, rid)
    return loc, entities, props


def _extract_motion_segments_ms(shot: dict[str, Any], duration_ms: int) -> list[dict[str, Any]]:
    raw = shot.get("motion_segments")
    segs: list[dict[str, Any]] = []
    if isinstance(raw, list) and raw:
        for i, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            s_ms = _to_ms(item.get("start") if "start" in item else item.get("start_sec"))
            e_ms = _to_ms(item.get("end") if "end" in item else item.get("end_sec"))
            if e_ms > s_ms:
                segs.append({
                    "index": i,
                    "start_ms": s_ms,
                    "end_ms": e_ms,
                    "text": str(item.get("text") or item.get("motion") or "").strip(),
                })
    if not segs and duration_ms > 0:
        # Fallback: parse explicit motion_desc segments via shared.motion_segments
        try:
            from shared.motion_segments import atoms, atom_range, strip_time_label
            motion_desc = str(shot.get("motion_desc") or "").strip()
            if motion_desc:
                for i, atom in enumerate(atoms(motion_desc)):
                    rng = atom_range(atom, duration_ms / 1000.0)
                    if rng is None:
                        continue
                    s_ms = _to_ms(rng[0])
                    e_ms = _to_ms(rng[1])
                    if e_ms > s_ms:
                        segs.append({
                            "index": i,
                            "start_ms": s_ms,
                            "end_ms": e_ms,
                            "text": strip_time_label(atom).strip(),
                        })
        except Exception:  # noqa: BLE001
            pass
    return segs


def _extract_parent_voice_windows(
    shot: dict[str, Any],
    duration_ms: int,
    *,
    ir_shot: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Extract parent shot voice windows without splitting or rewriting text."""
    windows: list[dict[str, Any]] = []
    raw_list: list[dict[str, Any]] = []
    if isinstance(ir_shot, dict) and isinstance(ir_shot.get("speech"), list):
        raw_list = [w for w in ir_shot["speech"] if isinstance(w, dict)]
    elif isinstance(shot.get("speech"), dict) and isinstance(shot["speech"].get("windows"), list):
        raw_list = [w for w in shot["speech"]["windows"] if isinstance(w, dict)]
    elif isinstance(shot.get("speech"), list):
        raw_list = [w for w in shot["speech"] if isinstance(w, dict)]

    for w in raw_list:
        if "start_ms" in w and "end_ms" in w:
            start_ms = int(w["start_ms"])
            end_ms = int(w["end_ms"])
        else:
            start_ms = _to_ms(w.get("start_sec"))
            end_ms = _to_ms(w.get("end_sec"))
        if end_ms <= start_ms:
            continue
        windows.append({
            "voice_ref": str(w.get("voice_ref") or "").strip(),
            "start_ms": start_ms,
            "end_ms": end_ms,
            "text_span": list(w.get("text_span") or []) if isinstance(w.get("text_span"), list) else None,
            "speaker": str(w.get("speaker") or "").strip(),
            "voice_delivery": str(w.get("voice_delivery") or "").strip(),
            "speaker_visibility": str(w.get("speaker_visibility") or "").strip(),
            "mouth_visibility": str(w.get("mouth_visibility") or "").strip(),
            "sync_requirement": str(w.get("sync_requirement") or "").strip(),
        })
    return windows


def intersect_parent_voice_windows(
    parent_windows: list[dict[str, Any]],
    seg_start_ms: int,
    seg_end_ms: int,
) -> list[dict[str, Any]]:
    """Compute exact time intersection of parent voice windows with a derived segment.

    Preserves parent ``voice_ref``, original window bounds, and marks
    ``shared_parent_track=True`` so TTS never splits or re-synthesizes per segment.
    """
    out: list[dict[str, Any]] = []
    for w in parent_windows or ():
        ws = int(w["start_ms"])
        we = int(w["end_ms"])
        ov_s = max(seg_start_ms, ws)
        ov_e = min(seg_end_ms, we)
        if ov_e <= ov_s:
            continue
        out.append({
            "voice_ref": w.get("voice_ref", ""),
            "parent_window_ms": [ws, we],
            "segment_overlap_ms": [ov_s, ov_e],
            "local_overlap_ms": [ov_s - seg_start_ms, ov_e - seg_start_ms],
            "text_span": w.get("text_span"),
            "speaker": w.get("speaker", ""),
            "voice_delivery": w.get("voice_delivery", ""),
            "shared_parent_track": True,
            "re_synthesize_forbidden": True,
        })
    return out


def _regions_declared_walkable(space_def: dict[str, Any] | None, reg_a: str, reg_b: str) -> bool:
    """Check whether spatial_contract explicitly proves two regions are continuously walkable."""
    if not isinstance(space_def, dict) or not reg_a or not reg_b:
        return False
    if reg_a == reg_b:
        return True
    kind = str(space_def.get("kind") or "").strip().lower()
    if kind == "vehicle":
        return True
    links = space_def.get("walkable_links") or space_def.get("connected_regions") or []
    pair = {reg_a, reg_b}
    for link in links:
        if isinstance(link, (list, tuple)) and len(link) == 2 and {str(link[0]), str(link[1])} == pair:
            return True
        if isinstance(link, dict):
            a = str(link.get("from") or link.get("a") or "").strip()
            b = str(link.get("to") or link.get("b") or "").strip()
            if {a, b} == pair and str(link.get("continuity") or "continuous").lower() == "continuous":
                return True
    return False


def _stable_segment_id(
    *,
    parent_binding: dict[str, Any],
    shot_index: int,
    segment_index: int,
    rel_start_ms: int,
    rel_end_ms: int,
    space_id: str,
    region_id: str,
    start_frame_source: dict[str, Any],
    end_frame_source: dict[str, Any],
    motion_segment: dict[str, Any] | None,
    visible_entities: list[str],
    visible_props: list[str],
    media_policy: str,
    capability_digest: str,
) -> str:
    payload = {
        "schema": VISUAL_SEGMENT_SCHEMA,
        "derivation_version": DERIVATION_VERSION,
        "parent_script_revision": str(parent_binding.get("script_revision") or ""),
        "parent_ir_sha256": str(parent_binding.get("ir_sha256") or ""),
        "parent_plan_sha256": str(parent_binding.get("plan_sha256") or ""),
        "shot_index": int(shot_index),
        "segment_index": int(segment_index),
        "rel_start_ms": int(rel_start_ms),
        "rel_end_ms": int(rel_end_ms),
        "space_id": space_id,
        "region_id": region_id,
        "start_frame_source": start_frame_source,
        "end_frame_source": end_frame_source,
        "motion_segment": motion_segment or {},
        "visible_entities": sorted(visible_entities),
        "visible_props": sorted(visible_props),
        "media_policy": str(media_policy or ""),
        "capability_digest": str(capability_digest or ""),
    }
    return f"vseg-{int(shot_index)}-{int(segment_index)}-{_canonical_sha256(payload)[:16]}"


def _contiguous_motion_partition(motion_segments: list[dict[str, Any]], duration_ms: int) -> bool:
    """Verify motion_segments form an exact gapless partition of [0, duration_ms]."""
    if not motion_segments or duration_ms <= 0:
        return False
    if abs(motion_segments[0]["start_ms"] - 0) > 20:
        return False
    if abs(motion_segments[-1]["end_ms"] - duration_ms) > 20:
        return False
    for prev, nxt in zip(motion_segments, motion_segments[1:]):
        if abs(prev["end_ms"] - nxt["start_ms"]) > 20:
            return False
    return True


def derive_visual_segments(
    shot: dict[str, Any],
    *,
    spatial_contract: dict[str, Any] | None = None,
    ir_shot: dict[str, Any] | None = None,
    parent_script_revision: str = "",
    parent_ir_sha256: str = "",
    parent_plan_sha256: str = "",
    media_policy: str = "auto",
    capability_digest: str = "",
) -> dict[str, Any]:
    """Derive visual segments & continuity classification for one narrative shot.

    Rules enforced:
    - Same ``space_id`` alone NEVER proves spatial continuity.
    - Changing ``region_id`` alone does NOT force a cut when continuous movement
      evidence exists (e.g., vehicle interior or explicitly walkable adjacent regions).
    - Non-continuous space jumps or multi-location montage transitions with
      credible ``motion_segments`` boundaries derive ordered ``hard_cut``
      visual segments, each consuming only its own location, entities, and props.
    - An original keyframe inside a segment serves only as ``in_segment_evidence``
      for that segment and is NEVER reused as the prior segment's end frame or
      the next segment's start frame.
    - Missing legal boundary frames are explicitly enumerated in
      ``missing_boundary_frames`` rather than fabricated.
    - Ambiguous/missing cut boundaries or unverified cross-region jumps fail
      closed with ``continuity_class="insufficient_evidence"``,
      ``status="blocked"``, and ``revision_needed=True``.
    """
    shot_idx = int(shot.get("index", 0))
    duration_ms = _to_ms(shot.get("duration_sec") or shot.get("duration") or 0)
    if duration_ms <= 0 and isinstance(ir_shot, dict):
        duration_ms = int(ir_shot.get("duration_ms") or 0)

    spaces_by_id, region_roles = _spaces_index(spatial_contract)
    frame_times = _frame_timestamps_ms(shot, duration_ms)
    motion_segments = _extract_motion_segments_ms(shot, duration_ms)
    parent_voice_windows = _extract_parent_voice_windows(shot, duration_ms, ir_shot=ir_shot)
    parent_binding = {
        "script_revision": str(parent_script_revision or ""),
        "ir_sha256": str(parent_ir_sha256 or ""),
        "plan_sha256": str(parent_plan_sha256 or ""),
    }

    # Collect intra-shot spatial transitions (exclude inter-shot start=="prev")
    raw_transitions = [
        t for t in (shot.get("spatial_transitions") or ())
        if isinstance(t, dict) and str(t.get("start") or "").strip().lower() != "prev"
    ]
    # Also inspect ordered frames (ff, kf0..kfN, lf)
    kf_count = len([k for k in (shot.get("keyframes") or ()) if isinstance(k, dict)])
    ordered_frames = ["ff", *(f"kf{i}" for i in range(kf_count)), "lf"]
    frame_facts: dict[str, dict[str, Any]] = {}
    for fk in ordered_frames:
        loc, ents, props = _frame_location_and_entities(shot, fk)
        frame_facts[fk] = {
            "frame": fk,
            "t_ms": frame_times.get(fk, 0),
            "space_id": loc[0],
            "region_id": loc[1],
            "entities": ents,
            "props": props,
        }

    # Build deduplicated location transitions from spatial_transitions (or frame_facts fallback)
    loc_hops: list[dict[str, Any]] = []
    for idx_t, t in enumerate(raw_transitions):
        f_sp, f_reg = _parse_space_region(t.get("from"))
        t_sp, t_reg = _parse_space_region(t.get("to"))
        if (f_sp, f_reg) != (t_sp, t_reg):
            loc_hops.append({
                "source_path": f"shots[{shot_idx}].spatial_transitions[{idx_t}]",
                "start_frame": str(t.get("start") or "").strip(),
                "end_frame": str(t.get("end") or "").strip(),
                "from": (f_sp, f_reg),
                "to": (t_sp, t_reg),
                "continuity": str(t.get("continuity") or "").strip().lower(),
                "event": str(t.get("event") or "").strip(),
            })
    if not loc_hops:
        # Check frame_facts for undeclared space/region jumps
        prev_fk = None
        for fk in ordered_frames:
            cur = (frame_facts[fk]["space_id"], frame_facts[fk]["region_id"])
            if not cur[0] and not cur[1]:
                continue
            if prev_fk is not None:
                prev_loc = (frame_facts[prev_fk]["space_id"], frame_facts[prev_fk]["region_id"])
                if prev_loc != cur:
                    loc_hops.append({
                        "source_path": f"shots[{shot_idx}].frame_layouts.{prev_fk}->{fk}",
                        "start_frame": prev_fk,
                        "end_frame": fk,
                        "from": prev_loc,
                        "to": cur,
                        "continuity": "",
                        "event": "frame_layout_location_change",
                    })
            prev_fk = fk

    def _single_segment_plan(
        continuity_class: str,
        *,
        status: str = "ready",
        revision_needed: bool = False,
        block_reason: str = "",
        split_reason: str = "single_continuous_shot",
        evidence_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        ff_fact = frame_facts["ff"]
        lf_fact = frame_facts["lf"]
        space_id = ff_fact["space_id"] or lf_fact["space_id"]
        region_id = ff_fact["region_id"] or lf_fact["region_id"]
        all_ents = list(dict.fromkeys(
            e for fk in ordered_frames for e in frame_facts[fk]["entities"]
        ))
        all_props = list(dict.fromkeys(
            p for fk in ordered_frames for p in frame_facts[fk]["props"]
        ))
        in_seg_kfs = [
            {
                "frame": f"kf{i}",
                "t_ms": frame_times.get(f"kf{i}", 0),
                "role": "in_segment_evidence",
                "desc": str((shot.get("keyframes") or [])[i].get("desc") or "").strip(),
            }
            for i in range(kf_count)
        ]
        start_src = {"kind": "existing_frame", "frame": "ff"}
        end_src = {"kind": "existing_frame", "frame": "lf"}
        voice_ivs = intersect_parent_voice_windows(parent_voice_windows, 0, duration_ms)
        seg_id = _stable_segment_id(
            parent_binding=parent_binding,
            shot_index=shot_idx,
            segment_index=0,
            rel_start_ms=0,
            rel_end_ms=duration_ms,
            space_id=space_id,
            region_id=region_id,
            start_frame_source=start_src,
            end_frame_source=end_src,
            motion_segment={"start_ms": 0, "end_ms": duration_ms, "segments": motion_segments},
            visible_entities=all_ents,
            visible_props=all_props,
            media_policy=media_policy,
            capability_digest=capability_digest,
        )
        loc_label = region_roles.get((space_id, region_id)) or str(shot.get("location") or "").strip()
        seg = {
            "identity_layer": "visual_segment",
            "is_derived_segment": True,
            "admissible_for_narrative_audit": False,
            "visual_segment_id": seg_id,
            "parent_shot_index": shot_idx,
            "segment_index": 0,
            "rel_start_ms": 0,
            "rel_end_ms": duration_ms,
            "duration_ms": duration_ms,
            "space_id": space_id,
            "region_id": region_id,
            "location_label": loc_label,
            "connection": "start",
            "continuity_class": continuity_class,
            "start_frame_source": start_src,
            "end_frame_source": end_src,
            "missing_boundary_frames": [],
            "in_segment_keyframes": in_seg_kfs,
            "motion_segment": {"start_ms": 0, "end_ms": duration_ms, "text": str(shot.get("motion_desc") or "").strip()},
            "visible_entities": all_ents,
            "visible_props": all_props,
            "split_reason": split_reason,
            "evidence_paths": list(evidence_paths or []),
            "voice_intersections": voice_ivs,
            "media_policy": media_policy,
            "capability_digest": capability_digest,
            "derivation_version": DERIVATION_VERSION,
            "parent_binding": dict(parent_binding),
            "status": status,
            "revision_needed": revision_needed,
            **({"block_reason": block_reason} if block_reason else {}),
        }
        return {
            "schema": VISUAL_SEGMENT_SCHEMA,
            "parent_shot_index": shot_idx,
            "parent_duration_ms": duration_ms,
            "parent_binding": dict(parent_binding),
            "continuity_class": continuity_class,
            "status": status,
            "revision_needed": revision_needed,
            **({"block_reason": block_reason} if block_reason else {}),
            "segments": [seg],
            "missing_boundary_frames": [],
            "parent_voice_windows": parent_voice_windows,
        }

    # Case 1: No intra-shot space/region transition
    if not loc_hops:
        return _single_segment_plan(CONTINUITY_SAME_REGION)

    # Evaluate whether all hops are provably continuous cross-region within one space
    all_same_space = all(h["from"][0] and h["from"][0] == h["to"][0] for h in loc_hops)
    explicit_hard_cut = any(h["continuity"] in ("hard_cut", "montage", "jump") for h in loc_hops)
    if (
        len(loc_hops) == 1
        and all_same_space
        and not explicit_hard_cut
    ):
        h0 = loc_hops[0]
        sp_def = spaces_by_id.get(h0["from"][0])
        if h0["continuity"] == "continuous" or _regions_declared_walkable(sp_def, h0["from"][1], h0["to"][1]):
            return _single_segment_plan(
                CONTINUITY_CROSS_REGION,
                split_reason="verified_continuous_cross_region",
                evidence_paths=[h0["source_path"]],
            )

    # Otherwise: non-continuous jump or multi-location montage -> require credible cut boundaries
    # Build ordered sequence of locations from hops
    ordered_locs: list[tuple[str, str]] = [loc_hops[0]["from"]]
    chain_valid = True
    for h in loc_hops:
        if h["from"] != ordered_locs[-1]:
            chain_valid = False
            break
        ordered_locs.append(h["to"])

    n_locs = len(ordered_locs)
    evidence_paths = [h["source_path"] for h in loc_hops]

    # Verify exact 1-to-1 alignment between ordered_locs and contiguous motion_segments
    if (
        not chain_valid
        or n_locs < 2
        or len(motion_segments) != n_locs
        or not _contiguous_motion_partition(motion_segments, duration_ms)
    ):
        return _single_segment_plan(
            CONTINUITY_INSUFFICIENT,
            status="blocked",
            revision_needed=True,
            block_reason=(
                "non_continuous_location_change_without_credible_cut_boundaries: "
                f"locations={n_locs}, motion_segments={len(motion_segments)}, chain_valid={chain_valid}"
            ),
            split_reason="insufficient_cut_boundary_evidence",
            evidence_paths=evidence_paths,
        )

    # Validate that every frame's timestamp falls inside the segment whose location matches that frame
    seg_frame_map: dict[int, list[str]] = {i: [] for i in range(n_locs)}
    for fk in ordered_frames:
        f_loc = (frame_facts[fk]["space_id"], frame_facts[fk]["region_id"])
        t_ms = frame_facts[fk]["t_ms"]
        if fk == "ff":
            target_seg = 0
        elif fk == "lf":
            target_seg = n_locs - 1
        else:
            target_seg = next(
                (i for i, ms in enumerate(motion_segments) if ms["start_ms"] <= t_ms <= ms["end_ms"]),
                -1,
            )
        if target_seg < 0:
            return _single_segment_plan(
                CONTINUITY_INSUFFICIENT,
                status="blocked",
                revision_needed=True,
                block_reason=f"frame_{fk}_timestamp_outside_segments",
                split_reason="insufficient_cut_boundary_evidence",
                evidence_paths=evidence_paths,
            )
        # If frame has an explicit location, it must match the segment's location
        if (f_loc[0] or f_loc[1]) and f_loc != ordered_locs[target_seg]:
            return _single_segment_plan(
                CONTINUITY_INSUFFICIENT,
                status="blocked",
                revision_needed=True,
                block_reason=(
                    f"frame_{fk}_location_{f_loc}_mismatches_segment_{target_seg}_{ordered_locs[target_seg]}"
                ),
                split_reason="insufficient_cut_boundary_evidence",
                evidence_paths=evidence_paths,
            )
        seg_frame_map[target_seg].append(fk)

    # Derive the N hard-cut visual segments
    segments: list[dict[str, Any]] = []
    all_missing_boundaries: list[dict[str, Any]] = []
    for seg_i in range(n_locs):
        ms = motion_segments[seg_i]
        sp_id, reg_id = ordered_locs[seg_i]
        seg_frames = seg_frame_map[seg_i]
        seg_start = ms["start_ms"]
        seg_end = ms["end_ms"]

        # Entities and props strictly from frames belonging to THIS segment only
        seg_entities = list(dict.fromkeys(
            e for fk in seg_frames for e in frame_facts[fk]["entities"]
        ))
        seg_props = list(dict.fromkeys(
            p for fk in seg_frames for p in frame_facts[fk]["props"]
        ))

        # Original keyframes strictly interior to this segment are in-segment evidence ONLY
        in_seg_kfs: list[dict[str, Any]] = []
        for fk in seg_frames:
            if fk.startswith("kf"):
                kf_idx = int(fk[2:])
                kf_obj = (shot.get("keyframes") or [])[kf_idx]
                in_seg_kfs.append({
                    "frame": fk,
                    "t_ms": frame_facts[fk]["t_ms"],
                    "role": "in_segment_evidence",
                    "may_substitute_boundary": False,
                    "desc": str(kf_obj.get("desc") or "").strip(),
                })

        missing_here: list[dict[str, Any]] = []
        if seg_i == 0:
            start_src = {"kind": "existing_frame", "frame": "ff"}
        else:
            start_src = {
                "kind": "missing_boundary_frame",
                "boundary": "start",
                "frame_id": f"shot-{shot_idx}:seg{seg_i}:ff",
                "at_ms": seg_start,
            }
            missing_here.append({
                "shot_index": shot_idx,
                "segment_index": seg_i,
                "boundary": "start",
                "frame_id": f"shot-{shot_idx}:seg{seg_i}:ff",
                "at_ms": seg_start,
                "space_id": sp_id,
                "region_id": reg_id,
                "reason": "hard_cut_segment_start_boundary_missing",
            })

        if seg_i == n_locs - 1:
            end_src = {"kind": "existing_frame", "frame": "lf"}
        else:
            end_src = {
                "kind": "missing_boundary_frame",
                "boundary": "end",
                "frame_id": f"shot-{shot_idx}:seg{seg_i}:lf",
                "at_ms": seg_end,
            }
            missing_here.append({
                "shot_index": shot_idx,
                "segment_index": seg_i,
                "boundary": "end",
                "frame_id": f"shot-{shot_idx}:seg{seg_i}:lf",
                "at_ms": seg_end,
                "space_id": sp_id,
                "region_id": reg_id,
                "reason": "hard_cut_segment_end_boundary_missing",
            })

        all_missing_boundaries.extend(missing_here)
        voice_ivs = intersect_parent_voice_windows(parent_voice_windows, seg_start, seg_end)
        seg_id = _stable_segment_id(
            parent_binding=parent_binding,
            shot_index=shot_idx,
            segment_index=seg_i,
            rel_start_ms=seg_start,
            rel_end_ms=seg_end,
            space_id=sp_id,
            region_id=reg_id,
            start_frame_source=start_src,
            end_frame_source=end_src,
            motion_segment=ms,
            visible_entities=seg_entities,
            visible_props=seg_props,
            media_policy=media_policy,
            capability_digest=capability_digest,
        )
        loc_label = region_roles.get((sp_id, reg_id)) or reg_id or sp_id
        seg_ev_paths = [f"shots[{shot_idx}].motion_segments[{seg_i}]"]
        if seg_i > 0:
            seg_ev_paths.append(loc_hops[seg_i - 1]["source_path"])
        if seg_i < len(loc_hops):
            seg_ev_paths.append(loc_hops[seg_i]["source_path"])

        segments.append({
            "identity_layer": "visual_segment",
            "is_derived_segment": True,
            "admissible_for_narrative_audit": False,
            "visual_segment_id": seg_id,
            "parent_shot_index": shot_idx,
            "segment_index": seg_i,
            "rel_start_ms": seg_start,
            "rel_end_ms": seg_end,
            "duration_ms": seg_end - seg_start,
            "space_id": sp_id,
            "region_id": reg_id,
            "location_label": loc_label,
            "connection": "start" if seg_i == 0 else "hard_cut",
            "continuity_class": CONTINUITY_HARD_CUT,
            "start_frame_source": start_src,
            "end_frame_source": end_src,
            "missing_boundary_frames": missing_here,
            "in_segment_keyframes": in_seg_kfs,
            "motion_segment": dict(ms),
            "visible_entities": seg_entities,
            "visible_props": seg_props,
            "split_reason": "non_continuous_location_hard_cut",
            "evidence_paths": seg_ev_paths,
            "voice_intersections": voice_ivs,
            "media_policy": media_policy,
            "capability_digest": capability_digest,
            "derivation_version": DERIVATION_VERSION,
            "parent_binding": dict(parent_binding),
            "status": "needs_boundary_frames" if missing_here else "ready",
            "revision_needed": False,
        })

    return {
        "schema": VISUAL_SEGMENT_SCHEMA,
        "parent_shot_index": shot_idx,
        "parent_duration_ms": duration_ms,
        "parent_binding": dict(parent_binding),
        "continuity_class": CONTINUITY_HARD_CUT,
        "status": "needs_boundary_frames" if all_missing_boundaries else "ready",
        "revision_needed": False,
        "segments": segments,
        "missing_boundary_frames": all_missing_boundaries,
        "parent_voice_windows": parent_voice_windows,
    }


def derive_script_visual_segments(
    script: dict[str, Any],
    *,
    ir: dict[str, Any] | None = None,
    only_indices: set[int] | None = None,
    parent_script_revision: str = "",
    parent_ir_sha256: str = "",
    parent_plan_sha256: str = "",
    media_policy: str = "auto",
    capability_digest: str = "",
) -> dict[str, Any]:
    """Derive visual segment plans across all selected narrative shots in a script."""
    spatial_contract = script.get("spatial_contract") if isinstance(script, dict) else None
    if not isinstance(spatial_contract, dict) and isinstance(ir, dict):
        spatial_contract = {"spaces": ir.get("spaces") or []}
    ir_shots = list((ir or {}).get("shots") or ()) if isinstance(ir, dict) else []
    rev = str(parent_script_revision or (script or {}).get("script_revision") or "")
    ir_sha = str(parent_ir_sha256 or (script or {}).get("step01_v2_source_sha256") or "")
    plan_sha = str(parent_plan_sha256 or (ir or {}).get("plan_sha256") or "")

    by_shot: dict[int, dict[str, Any]] = {}
    all_segments: list[dict[str, Any]] = []
    all_missing: list[dict[str, Any]] = []
    blocked_shots: list[int] = []
    hard_cut_shots: list[int] = []

    for pos, shot in enumerate((script or {}).get("shots") or ()):
        if not isinstance(shot, dict):
            continue
        idx = int(shot.get("index", pos + 1))
        if only_indices is not None and idx not in only_indices:
            continue
        ir_shot = ir_shots[pos] if pos < len(ir_shots) and isinstance(ir_shots[pos], dict) else None
        plan = derive_visual_segments(
            shot,
            spatial_contract=spatial_contract,
            ir_shot=ir_shot,
            parent_script_revision=rev,
            parent_ir_sha256=ir_sha,
            parent_plan_sha256=plan_sha,
            media_policy=media_policy,
            capability_digest=capability_digest,
        )
        by_shot[idx] = plan
        all_segments.extend(plan["segments"])
        all_missing.extend(plan["missing_boundary_frames"])
        if plan["status"] == "blocked":
            blocked_shots.append(idx)
        if plan["continuity_class"] == CONTINUITY_HARD_CUT:
            hard_cut_shots.append(idx)

    return {
        "schema": VISUAL_SEGMENT_SCHEMA,
        "derivation_version": DERIVATION_VERSION,
        "parent_binding": {
            "script_revision": rev,
            "ir_sha256": ir_sha,
            "plan_sha256": plan_sha,
        },
        "shots": by_shot,
        "segments": all_segments,
        "missing_boundary_frames": all_missing,
        "hard_cut_shots": hard_cut_shots,
        "blocked_shots": blocked_shots,
    }


def quantize_segment_frames_cumulative(
    segment_durations_ms: list[int],
    fps: int = 24,
) -> list[dict[str, Any]]:
    """Quantize segment durations to integer frames using cumulative boundaries (WP3).

    Allocates frames from ``round(cum_end_ms * fps / 1000) - prev_cum_frames``
    so per-segment rounding never accumulates drift across a parent shot.
    """
    if fps <= 0:
        raise ValueError(f"fps must be positive, got {fps!r}")
    out: list[dict[str, Any]] = []
    cum_ms = 0
    prev_frames = 0
    for i, dur_ms in enumerate(segment_durations_ms):
        if dur_ms <= 0:
            raise ValueError(f"segment {i} duration_ms must be > 0, got {dur_ms!r}")
        next_cum_ms = cum_ms + int(dur_ms)
        next_frames = int(round((next_cum_ms * fps) / 1000.0))
        seg_frames = max(1, next_frames - prev_frames)
        # Ensure cumulative frame boundary advances monotonically
        actual_next_frames = prev_frames + seg_frames
        out.append({
            "index": i,
            "start_ms": cum_ms,
            "end_ms": next_cum_ms,
            "duration_ms": int(dur_ms),
            "start_frame": prev_frames,
            "end_frame": actual_next_frames,
            "frames": seg_frames,
            "quantized_duration_sec": round(seg_frames / float(fps), 9),
        })
        cum_ms = next_cum_ms
        prev_frames = actual_next_frames
    return out


def plan_render_clips_for_segment(
    segment: dict[str, Any],
    *,
    provider: str,
    model_id: str,
    duration_range: tuple[int, int],
    reference_mode: str = "image",
    media_policy: str = "auto",
    capability_digest: str = "",
    accepts_fractional_duration: bool = False,
    allow_oversample_trim: bool = False,
    oversample_action_completion_proven: bool = False,
    allow_static_hold: bool = False,
    is_static_hold_eligible: bool = False,
    audio_mode: str = "tts_mix",
    native_audio_cross_clip_verified: bool = False,
    motion_sub_boundaries_ms: list[int] | None = None,
) -> dict[str, Any]:
    """Adapt a single visual segment to capability-legal render clips (WP3 + Rule #50).

    Three strategies by cause (never silent truncation, never one-size-fits-all):
    1. ``min_dur <= seg_dur <= max_dur`` (and legal granularity): 1 direct clip.
    2. ``seg_dur > max_dur`` (continuous single-space long segment): split at
       credible intermediate motion boundaries so each clip lies in ``[min_dur, max_dur]``.
       If no credible split exists -> block (never silently clamp!).
    3. ``seg_dur < min_dur`` (below provider minimum, e.g. 3.4s segment on a 5s-min model):
       - If ``allow_oversample_trim`` AND ``oversample_action_completion_proven``:
         request ``min_dur`` and record exact ``trim_window_ms=[0, seg_dur_ms]``.
       - Else if ``allow_static_hold`` AND ``is_static_hold_eligible``:
         use static hold (zero video generation) for non-motion content.
       - Otherwise: fail closed (``status="blocked"``).
    4. Native audio mode across multi-clip splits requires
       ``native_audio_cross_clip_verified=True``; otherwise blocks without
       silently mutating the user's audio contract.
    """
    min_s, max_s = int(duration_range[0]), int(duration_range[1])
    if min_s <= 0 or max_s < min_s:
        return {
            "visual_segment_id": segment.get("visual_segment_id", ""),
            "parent_shot_index": segment.get("parent_shot_index"),
            "status": "blocked",
            "strategy": STRATEGY_BLOCKED,
            "block_reason": f"invalid_provider_duration_range:{duration_range!r}",
            "clips": [],
        }

    seg_start_ms = int(segment.get("rel_start_ms", 0))
    seg_end_ms = int(segment.get("rel_end_ms", 0))
    seg_dur_ms = seg_end_ms - seg_start_ms
    seg_dur_sec = seg_dur_ms / 1000.0
    vseg_id = str(segment.get("visual_segment_id") or "")
    parent_idx = segment.get("parent_shot_index")
    seg_idx = int(segment.get("segment_index", 0))
    voice_ivs = list(segment.get("voice_intersections") or ())

    def _clip_record(
        clip_i: int,
        c_start_ms: int,
        c_end_ms: int,
        req_dur: float | int,
        strategy: str,
        *,
        trim_window_ms: list[int] | None = None,
        status: str = "ready",
        block_reason: str = "",
    ) -> dict[str, Any]:
        payload = {
            "visual_segment_id": vseg_id,
            "clip_index": clip_i,
            "rel_start_ms": c_start_ms,
            "rel_end_ms": c_end_ms,
            "requested_duration_sec": req_dur,
            "strategy": strategy,
            "trim_window_ms": trim_window_ms,
            "provider": provider,
            "model_id": model_id,
            "reference_mode": reference_mode,
            "media_policy": media_policy,
            "capability_digest": capability_digest,
        }
        cid = f"rclip-{parent_idx}-{seg_idx}-{clip_i}-{_canonical_sha256(payload)[:16]}"
        return {
            "identity_layer": "render_clip",
            "is_derived_clip": True,
            "admissible_for_narrative_audit": False,
            "render_clip_id": cid,
            "visual_segment_id": vseg_id,
            "parent_shot_index": parent_idx,
            "segment_index": seg_idx,
            "clip_index": clip_i,
            "rel_start_ms": c_start_ms,
            "rel_end_ms": c_end_ms,
            "duration_ms": c_end_ms - c_start_ms,
            "requested_duration_sec": req_dur,
            "strategy": strategy,
            "trim_window_ms": trim_window_ms,
            "provider": provider,
            "model_id": model_id,
            "reference_mode": reference_mode,
            "media_policy": media_policy,
            "capability_digest": capability_digest,
            "voice_intersections": intersect_parent_voice_windows(
                [
                    {
                        "voice_ref": v.get("voice_ref", ""),
                        "start_ms": v["parent_window_ms"][0],
                        "end_ms": v["parent_window_ms"][1],
                        "text_span": v.get("text_span"),
                        "speaker": v.get("speaker", ""),
                        "voice_delivery": v.get("voice_delivery", ""),
                    }
                    for v in voice_ivs
                    if isinstance(v, dict) and isinstance(v.get("parent_window_ms"), list)
                ],
                c_start_ms,
                c_end_ms,
            ),
            "status": status,
            **({"block_reason": block_reason} if block_reason else {}),
        }

    # If the visual segment itself is blocked, propagate block
    if segment.get("status") == "blocked":
        return {
            "visual_segment_id": vseg_id,
            "parent_shot_index": parent_idx,
            "status": "blocked",
            "strategy": STRATEGY_BLOCKED,
            "block_reason": str(segment.get("block_reason") or "visual_segment_blocked"),
            "clips": [],
        }

    # Case A: Segment shorter than provider min duration
    if seg_dur_sec < min_s - 1e-9:
        if allow_oversample_trim and oversample_action_completion_proven:
            clip = _clip_record(
                0,
                seg_start_ms,
                seg_end_ms,
                min_s,
                STRATEGY_OVERSAMPLE_TRIM,
                trim_window_ms=[0, seg_dur_ms],
            )
            return {
                "visual_segment_id": vseg_id,
                "parent_shot_index": parent_idx,
                "status": "ready",
                "strategy": STRATEGY_OVERSAMPLE_TRIM,
                "clips": [clip],
            }
        if allow_static_hold and is_static_hold_eligible:
            clip = _clip_record(
                0,
                seg_start_ms,
                seg_end_ms,
                round(seg_dur_sec, 3),
                STRATEGY_STATIC_HOLD,
            )
            return {
                "visual_segment_id": vseg_id,
                "parent_shot_index": parent_idx,
                "status": "ready",
                "strategy": STRATEGY_STATIC_HOLD,
                "clips": [clip],
            }
        return {
            "visual_segment_id": vseg_id,
            "parent_shot_index": parent_idx,
            "status": "blocked",
            "strategy": STRATEGY_BLOCKED,
            "block_reason": (
                f"segment_below_provider_min_duration: {seg_dur_sec:.2f}s < {min_s}s "
                "(requires proven oversample_trim action completion or verified static_hold)"
            ),
            "clips": [],
        }

    # Case B: Fits directly inside [min_s, max_s]
    if seg_dur_sec <= max_s + 1e-9:
        req_dur: float | int = round(seg_dur_sec, 3) if accepts_fractional_duration else int(math.ceil(seg_dur_sec))
        if req_dur > max_s:
            # e.g., 7.6s ceil->8s is OK for max_s=8; 8.1s already caught in Case C
            req_dur = max_s
        trim_win = None if abs(float(req_dur) - seg_dur_sec) <= 1e-6 else [0, seg_dur_ms]
        clip = _clip_record(
            0,
            seg_start_ms,
            seg_end_ms,
            req_dur,
            STRATEGY_HARD_CUT_SEGMENT if segment.get("continuity_class") == CONTINUITY_HARD_CUT else STRATEGY_DIRECT,
            trim_window_ms=trim_win,
        )
        return {
            "visual_segment_id": vseg_id,
            "parent_shot_index": parent_idx,
            "status": "ready",
            "strategy": clip["strategy"],
            "clips": [clip],
        }

    # Case C: Continuous segment exceeds provider max_s -> split at credible intermediate boundaries
    if str(audio_mode or "").strip().lower() == "native" and voice_ivs and not native_audio_cross_clip_verified:
        return {
            "visual_segment_id": vseg_id,
            "parent_shot_index": parent_idx,
            "status": "blocked",
            "strategy": STRATEGY_BLOCKED,
            "block_reason": (
                "native_audio_cross_clip_continuity_unverified: cannot split voiced segment "
                "under native audio mode without verified cross-clip audio continuity "
                "(refusing to mutate user audio contract)"
            ),
            "clips": [],
        }

    # Find legal split boundaries inside (seg_start_ms, seg_end_ms)
    candidates = sorted({
        int(b) for b in (motion_sub_boundaries_ms or ())
        if seg_start_ms < int(b) < seg_end_ms
    })
    if not candidates:
        return {
            "visual_segment_id": vseg_id,
            "parent_shot_index": parent_idx,
            "status": "blocked",
            "strategy": STRATEGY_BLOCKED,
            "block_reason": (
                f"long_segment_exceeds_model_cap_without_credible_split_boundaries: "
                f"{seg_dur_sec:.2f}s > {max_s}s (refusing silent clamp)"
            ),
            "clips": [],
        }

    # Dynamic programming over [seg_start_ms, *candidates, seg_end_ms] to find minimal valid clip chain
    nodes = [seg_start_ms, *candidates, seg_end_ms]
    n_nodes = len(nodes)
    dp: list[tuple[int, int] | None] = [None] * n_nodes  # (clip_count, prev_node)
    dp[0] = (0, -1)
    for j in range(1, n_nodes):
        best: tuple[int, int] | None = None
        for i in range(j):
            if dp[i] is None:
                continue
            span_sec = (nodes[j] - nodes[i]) / 1000.0
            req_d = span_sec if accepts_fractional_duration else float(math.ceil(span_sec))
            if span_sec >= min_s - 1e-9 and req_d <= max_s + 1e-9:
                cand_count = dp[i][0] + 1
                if best is None or cand_count < best[0]:
                    best = (cand_count, i)
        dp[j] = best

    if dp[-1] is None:
        return {
            "visual_segment_id": vseg_id,
            "parent_shot_index": parent_idx,
            "status": "blocked",
            "strategy": STRATEGY_BLOCKED,
            "block_reason": (
                f"no_capability_legal_clip_partition_within_[{min_s},{max_s}]s "
                f"for {seg_dur_sec:.2f}s segment with boundaries={candidates}"
            ),
            "clips": [],
        }

    # Reconstruct optimal clip intervals
    intervals: list[tuple[int, int]] = []
    cur = n_nodes - 1
    while cur > 0:
        prev = dp[cur][1]
        intervals.append((nodes[prev], nodes[cur]))
        cur = prev
    intervals.reverse()

    clips: list[dict[str, Any]] = []
    for ci, (cs, ce) in enumerate(intervals):
        span_ms = ce - cs
        span_sec = span_ms / 1000.0
        req_dur = round(span_sec, 3) if accepts_fractional_duration else int(math.ceil(span_sec))
        trim_win = None if abs(float(req_dur) - span_sec) <= 1e-6 else [0, span_ms]
        clips.append(_clip_record(
            ci,
            cs,
            ce,
            req_dur,
            STRATEGY_CONTINUOUS_SPLIT,
            trim_window_ms=trim_win,
        ))

    return {
        "visual_segment_id": vseg_id,
        "parent_shot_index": parent_idx,
        "status": "ready",
        "strategy": STRATEGY_CONTINUOUS_SPLIT,
        "clips": clips,
    }


def build_script_clip_adaptation_plan(
    script: dict[str, Any],
    *,
    provider: str,
    model_id: str,
    duration_range: tuple[int, int],
    reference_mode: str = "image",
    media_policy: str = "auto",
    audio_mode: str = "tts_mix",
    ir: dict[str, Any] | None = None,
    only_indices: set[int] | None = None,
    capability_digest: str = "",
    accepts_fractional_duration: bool = False,
    allow_oversample_trim: bool = False,
    oversample_proven_shots: set[int] | None = None,
    allow_static_hold: bool = False,
    static_hold_shots: set[int] | None = None,
    native_audio_cross_clip_verified: bool = False,
    fps: int = 24,
) -> dict[str, Any]:
    """Plan capability-legal render clips across a script with per-cause strategy & cumulative FPS."""
    vseg_plan = derive_script_visual_segments(
        script,
        ir=ir,
        only_indices=only_indices,
        media_policy=media_policy,
        capability_digest=capability_digest,
    )
    shots_by_idx = {
        int(sh.get("index", pos + 1)): sh
        for pos, sh in enumerate((script or {}).get("shots") or ())
        if isinstance(sh, dict)
    }
    proven_os = set(oversample_proven_shots or ())
    static_ok = set(static_hold_shots or ())

    all_clips: list[dict[str, Any]] = []
    shot_plans: dict[int, dict[str, Any]] = {}
    ready_shots: list[int] = []
    blocked_shots: list[int] = []

    for shot_idx, s_plan in sorted(vseg_plan["shots"].items()):
        shot = shots_by_idx.get(shot_idx) or {}
        dur_ms = int(s_plan.get("parent_duration_ms") or 0)
        motion_segs = _extract_motion_segments_ms(shot, dur_ms)
        sub_bounds = sorted({
            int(ms["end_ms"]) for ms in motion_segs if 0 < int(ms["end_ms"]) < dur_ms
        })
        seg_clip_results: list[dict[str, Any]] = []
        shot_clips: list[dict[str, Any]] = []
        shot_blocked_reasons: list[str] = []

        for seg in s_plan["segments"]:
            res = plan_render_clips_for_segment(
                seg,
                provider=provider,
                model_id=model_id,
                duration_range=duration_range,
                reference_mode=reference_mode,
                media_policy=media_policy,
                capability_digest=capability_digest,
                accepts_fractional_duration=accepts_fractional_duration,
                allow_oversample_trim=allow_oversample_trim,
                oversample_action_completion_proven=(shot_idx in proven_os),
                allow_static_hold=allow_static_hold,
                is_static_hold_eligible=(shot_idx in static_ok),
                audio_mode=audio_mode,
                native_audio_cross_clip_verified=native_audio_cross_clip_verified,
                motion_sub_boundaries_ms=sub_bounds,
            )
            seg_clip_results.append(res)
            if res["status"] != "ready":
                shot_blocked_reasons.append(str(res.get("block_reason") or "segment_clip_blocked"))
            else:
                shot_clips.extend(res["clips"])

        # Apply cumulative FPS quantization across all clips of this shot when ready
        if not shot_blocked_reasons and shot_clips:
            q_frames = quantize_segment_frames_cumulative([int(c["duration_ms"]) for c in shot_clips], fps=fps)
            for clip_obj, qf in zip(shot_clips, q_frames):
                clip_obj["quantized_frames"] = qf["frames"]
                clip_obj["quantized_duration_sec"] = qf["quantized_duration_sec"]
                clip_obj["cumulative_frame_window"] = [qf["start_frame"], qf["end_frame"]]
            all_clips.extend(shot_clips)
            ready_shots.append(shot_idx)
        else:
            blocked_shots.append(shot_idx)

        shot_plans[shot_idx] = {
            "shot_index": shot_idx,
            "parent_duration_ms": dur_ms,
            "continuity_class": s_plan["continuity_class"],
            "visual_segment_count": len(s_plan["segments"]),
            "clip_count": len(shot_clips),
            "status": "ready" if not shot_blocked_reasons else "blocked",
            "block_reasons": shot_blocked_reasons,
            "segment_plans": seg_clip_results,
            "clips": shot_clips,
            "parent_voice_windows": s_plan["parent_voice_windows"],
        }

    return {
        "schema": "video_clip_adaptation_plan.v1",
        "provider": provider,
        "model_id": model_id,
        "duration_range": list(duration_range),
        "reference_mode": reference_mode,
        "media_policy": media_policy,
        "audio_mode": audio_mode,
        "fps": fps,
        "visual_segments": vseg_plan,
        "shots": shot_plans,
        "clips": all_clips,
        "ready_shots": ready_shots,
        "blocked_shots": blocked_shots,
    }

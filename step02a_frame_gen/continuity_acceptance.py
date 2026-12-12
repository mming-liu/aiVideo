"""Read-only, digest-bound visual acceptance for image pairs."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from shared.frame_precheck import precheck_pair
from shared.motion_segments import atoms, raw_atom_span, strip_time_label
from step01_script_gen.weapon_states import asserted_marker
from step01_script_gen.constraints.world_state import replay_world_state

SCHEMA = "step02a.visual_continuity/3"
_VALID_CHECKS = frozenset(("pass", "needs_review", "reject"))
_CAMERA_STATIC = frozenset(("locked", "static", "fixed", "固定", "固定机位", "镜头固定"))
_CAMERA_DYNAMIC = frozenset(("push_in", "pull_out", "pan", "tracking", "zoom", "推镜", "拉镜",
                            "推进", "拉远", "横移", "摇镜", "跟拍"))

# Compare affirmative *endpoint* evidence, not general motion anywhere in a
# video. A movement that returns to its start pose between the two frames
# cannot reliably be verified by just those frames.
_ENDPOINT_ACTIONS = (
    "侧头", "扭头", "转头", "回头", "转身", "抬手", "伸手", "收手", "挥手", "举起",
    "探向", "挪动", "迈步", "走向", "跑向", "后退", "俯身", "站起", "跪下",
    "合上", "打开", "放下", "松手", "落下", "脱手", "滑落", "坠落",
    "晃动", "摇摆", "浮沉", "荡开", "洒出", "哄笑", "笑起来", "张口", "闭上眼",
    "turns", "raises", "lowers", "steps", "laughs", "drops",
)
_CLAUSE_SPLIT = re.compile(r"[，。；;！?！？,\n]")
_NONVISUAL = re.compile(r"^(?:画外|只闻|只听|闻声|环境音|旁白|内心|OS\b)|(?:没有入画|未入画|画外传来)", re.I)
_UNCONFIRMED_MOTION = re.compile(
    r"未(?:核对|验收|验证|检查|确认|观察|比较)|没(?:有)?(?:核对|检查|验证|确认)"
    r"|(?:无法|难以|不能)(?:确认|辨认|判断|核对|验证)|看不清|not (?:checked|verified|assessed)",
    re.I,
)


def _visible_action_markers(text):
    return {
        marker
        for clause in _CLAUSE_SPLIT.split(text.lower())
        if not _NONVISUAL.search(clause.strip())
        for marker in _ENDPOINT_ACTIONS
        if asserted_marker(clause, (marker,))
    }


def _planned_endpoint_motion(shot):
    first = str(shot.get("ff_desc") or "").strip()
    last = str(shot.get("lf_desc") or "").strip()
    if not first or not last or first == last:
        return []
    segments = atoms(str(shot.get("motion_desc") or ""))
    timed = [strip_time_label(part) for part in segments if raw_atom_span(part)]
    later = timed[1:] if len(timed) > 1 else [strip_time_label(part) for part in segments]
    planned = _visible_action_markers("；".join(later))
    return sorted((planned & _visible_action_markers(last)) - _visible_action_markers(first))



_PAIR_SHOT_FIELDS = (
    "index", "scene", "location", "ff_desc", "lf_desc", "motion_desc",
    "camera_movement", "shot_scale", "clip_transition", "visual_pair_contract",
    "frame_layouts", "frame_coverage", "frame_assets", "frame_prop_states",
    "spatial_continuity", "spatial_transitions", "keyframes",
)


def _pair_shot_contract(shot):
    # The generator adds transient paths, sidecars and QcResult objects to shot.
    # They are not contract facts, and must not affect a digest across runs.
    return {key: shot[key] for key in _PAIR_SHOT_FIELDS if key in shot}



def _digest(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


def _same_pixels(a, b):
    if (a.get("width"), a.get("height")) != (b.get("width"), b.get("height")):
        return False
    if a["sha256"] == b["sha256"]:
        return True
    from PIL import Image, ImageChops
    try:
        with Image.open(a["path"]) as first, Image.open(b["path"]) as last:
            return all(ch.getbbox() is None for ch in ImageChops.difference(
                first.convert("RGBA"), last.convert("RGBA")
            ).split())
    except OSError:
        return False


def _within_requirements(shot):
    contract = shot.get("visual_pair_contract")
    contract = contract if isinstance(contract, dict) else {}
    camera = str(contract.get("camera") or shot.get("camera_movement") or "").strip().lower()
    expected = []
    if contract.get("motion_required") is True or camera in _CAMERA_DYNAMIC:
        expected.append("required_motion")
    if camera in _CAMERA_STATIC:
        expected.append("fixed_camera_geometry")
    return expected


def _visible_prop_changes(before, after):
    """Changes such as a held object falling/lost, only with visible prior use."""
    initial = before.get("props") or {}
    final = after.get("props") or {}
    visible = before.get("visibility") or {}
    for name in initial.keys() & final.keys():
        old, new = initial[name], final[name]
        if (old["state"] in ("held", "placed") and new["state"] in ("lost", "altered")
                and visible.get(old["holder"]) == "on_screen"):
            return True
    return False


def _common_visible_vehicles(left, right, script):
    """Same registered asset in both views, not two unrelated boats/cars."""
    from shared.vimax_bridge_parts.contract_and_refs import _object_visual_category

    shared = set(left.get("assets") or ()) & set(right.get("assets") or ())
    if not shared:
        return {}
    objects = script.get("scene_objects")
    contract = script.get("spatial_contract")
    spaces = contract.get("spaces") if isinstance(contract, dict) else None
    if not isinstance(objects, dict) or not isinstance(spaces, list):
        return {}
    result = {}
    for space in spaces:
        if not isinstance(space, dict) or space.get("id") not in shared:
            continue
        name = space.get("scene_object")
        spec = objects.get(name)
        if isinstance(spec, dict) and _object_visual_category(name, spec) in ("boat", "carriage"):
            result[space["id"]] = spec
    return result


def _local_world_findings(replay, shot_id, frame):
    return [f for f in replay["findings"] if str(f.get("shot_id")) == str(shot_id)
            and f.get("frame_id") == frame and f.get("severity") == "hard"]


def _pair(work, pair_id, left, right, checks, contract, evidence, world_issues=()):
    left_id, left_role = left
    right_id, right_role = right
    report = {
        "pair_id": pair_id, "left": {"shot": left_id, "frame": left_role},
        "right": {"shot": right_id, "frame": right_role}, "required_checks": checks,
        "contract_sha256": _digest({"schema": SCHEMA, "checks": checks, "contract": contract}),
        "status": "not_applicable", "issues": [],
    }
    if not checks and not world_issues:
        return report

    paths = [work / "shots" / str(sid) / ("first_frame.png" if role == "ff" else "last_frame.png")
             for sid, role in (left, right)]
    pre = precheck_pair(*paths)
    a, b = pre["ff"], pre["lf"]
    report["left"]["sha256"] = a.get("sha256")
    report["right"]["sha256"] = b.get("sha256")
    report["pixel_warnings"] = pre["warnings"]
    if world_issues:
        return {**report, "status": "reject", "issues": list(world_issues)}
    if any(not f.get("sha256") or f.get("error") for f in (a, b)):
        return {**report, "status": "needs_review", "issues": [{"code": "pair_frame_unavailable"}]}
    if "required_motion" in checks and _same_pixels(a, b):
        return {**report, "status": "reject", "issues": [{"code": "required_motion_identical_pixels"}]}
    # A low-level pixel metric never proves action, geometry, or continuity.
    entry = (evidence or {}).get(pair_id)
    if not isinstance(entry, dict) or (
        entry.get("left_sha256"), entry.get("right_sha256"), entry.get("contract_sha256")
    ) != (a["sha256"], b["sha256"], report["contract_sha256"]):
        return {**report, "status": "needs_review", "issues": [{"code": "pair_evidence_missing_or_stale"}]}
    if entry.get("source") not in ("human", "vision"):
        return {**report, "status": "needs_review", "issues": [{"code": "pair_evidence_source_invalid"}]}
    answers = entry.get("checks")
    if not isinstance(answers, dict):
        answers = {}
    for key in checks:
        result = answers.get(key)
        if not isinstance(result, dict) or result.get("status") not in _VALID_CHECKS or not str(
            result.get("observation") or ""
        ).strip():
            report["issues"].append({"code": "pair_check_unanswered", "check": key,
                                     "status": "needs_review"})
            continue
        if (key == "required_motion" and result["status"] == "pass"
                and _UNCONFIRMED_MOTION.search(str(result["observation"]))):
            report["issues"].append({"code": "pair_motion_unconfirmed", "check": key,
                                     "status": "needs_review"})
            continue
        if result["status"] != "pass":
            report["issues"].append({"code": "pair_check_" + result["status"], "check": key,
                                     "status": result["status"], "observation": result["observation"]})
    statuses = {item["status"] for item in report["issues"]}
    report["status"] = "reject" if "reject" in statuses else "needs_review" if statuses else "pass"
    return report


def build_continuity_acceptance(script, work_dir, *, only_indices=None, evidence=None):
    """Build a report without launching vision or writing outputs.

    Evidence is keyed by pair_id, with source=human/vision, left_sha256,
    right_sha256, contract_sha256, and checks={name: {status, observation}}.
    Only cuts entirely covered by the requested set are blocking candidates.
    """
    work = Path(work_dir)
    replay = replay_world_state(script)
    selected = set(map(str, only_indices)) if only_indices is not None else None

    def in_scope(sid):
        return selected is None or str(sid) in selected

    shots = [(s.get("index", i), s) for i, s in enumerate(script.get("shots") or [], 1)
             if isinstance(s, dict)]
    within, adjacent = [], []
    for sid, shot in shots:
        if in_scope(sid):
            expected = _within_requirements(shot)
            frames = replay["shots"].get(str(sid), {})
            before, after = frames.get("ff", {}), frames.get("lf", {})
            first, last = before.get("poses", {}), after.get("poses", {})
            endpoint_motion = _planned_endpoint_motion(shot)
            if "required_motion" not in expected and (
                endpoint_motion or
                any(first[n] and last[n] and first[n] != last[n] for n in first.keys() & last.keys())
                or _visible_prop_changes(before, after)
            ):
                expected.append("required_motion")
            pair_contract = _pair_shot_contract(shot)
            if endpoint_motion:
                pair_contract["endpoint_motion"] = endpoint_motion
            vehicles = _common_visible_vehicles(before, after, script) if replay["typed"] else {}
            if vehicles:
                expected.append("vehicle_geometry_continuity")
                pair_contract["vehicle_specs"] = vehicles
            if not expected and not replay["typed"]:
                expected.append("motion_contract_unknown")
            within.append(_pair(work, f"shot-{sid}:ff-lf", (sid, "ff"), (sid, "lf"),
                                expected, pair_contract, evidence))
    for (pid, prev), (sid, shot) in zip(shots, shots[1:]):
        if not (in_scope(pid) and in_scope(sid)):
            continue
        edge = shot.get("spatial_continuity")
        edge = edge if isinstance(edge, dict) else {}
        matches = any(prev.get(field) and prev.get(field) == shot.get(field)
                      for field in ("scene", "location"))
        linked = replay["typed"] and edge.get("mode") == "continuous" and edge.get("prev_shot") == pid
        reset = replay["typed"] and edge.get("mode") == "reset" and str(edge.get("basis") or "").strip()
        issues = (_local_world_findings(replay, sid, "ff") if linked or matches and not reset else [])
        checks = ["cast_and_prop_continuity"] if linked else ["continuity_scope"] if matches and not reset else []
        before = replay["shots"].get(str(pid), {}).get("lf", {})
        after = replay["shots"].get(str(sid), {}).get("ff", {})
        context = {"previous_shot": _pair_shot_contract(prev),
                   "current_shot": _pair_shot_contract(shot),
                   "before": before,
                   "after": after}
        vehicles = _common_visible_vehicles(before, after, script) if linked else {}
        if vehicles:
            checks.append("vehicle_geometry_continuity")
            context["vehicle_specs"] = vehicles
        adjacent.append(_pair(work, f"cut-{pid}-{sid}:lf-ff", (pid, "lf"), (sid, "ff"),
                              checks, context, evidence, issues))
    counts = {status: sum(row["status"] == status for row in within + adjacent)
              for status in ("pass", "needs_review", "reject", "not_applicable")}
    status = "BLOCK" if counts["reject"] else "NEEDS_REVIEW" if counts["needs_review"] else "PASS"
    return {"schema": SCHEMA, "status": status, "counts": counts,
            "within_shot": within, "adjacent_cuts": adjacent}


def apply_continuity_gate(payload, script, work_dir, only_indices):
    """Attach a read-only pair report and fail closed for evidence-bearing contracts.

    Existing legacy scripts missing a shot contract still report needs_review;
    scoped legacy probes do not turn unknown intent into a fabricated hard
    contradiction. A full signed chapter may not use missing evidence as PASS.
    """
    work = Path(work_dir)
    evidence_file = work / "visual_continuity_evidence.json"
    try:
        data = json.loads(evidence_file.read_text(encoding="utf-8")) if evidence_file.is_file() else {}
        evidence = data.get("pairs", {}) if isinstance(data, dict) else {}
        report = build_continuity_acceptance(script, work, only_indices=only_indices, evidence=evidence)
    except (OSError, ValueError, TypeError) as error:
        report = {"schema": SCHEMA, "status": "NEEDS_REVIEW", "within_shot": [],
                  "adjacent_cuts": [], "error": str(error)[:300]}
    payload["visual_continuity"] = report
    signed_full = bool(script.get("script_revision")) and (
        only_indices is None or set(map(str, only_indices)) == {
            str(s.get("index", i)) for i, s in enumerate(script.get("shots") or [], 1)
            if isinstance(s, dict)
        }
    )
    unknown = {"motion_contract_unknown", "continuity_scope"}
    blocked = []
    for row in report["within_shot"] + report["adjacent_cuts"]:
        strict = bool(set(row["required_checks"]) - unknown) or signed_full
        if row["status"] == "reject" or (strict and row["status"] == "needs_review"):
            blocked.append(f"continuity {row['pair_id']}: {row['status']}")
    if report.get("error"):
        blocked.append("continuity evidence unreadable: " + report["error"])
    if blocked:
        payload["missing"] = list(payload.get("missing") or []) + blocked
        payload.update(status="BLOCK", admission_status="BLOCK", admitted=False, blocking=True)
    return payload

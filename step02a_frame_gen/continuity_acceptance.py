"""Read-only, digest-bound visual acceptance for image pairs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from shared.frame_precheck import precheck_pair
from step01_script_gen.constraints.world_state import replay_world_state

SCHEMA = "step02a.visual_continuity/4"
_VALID_CHECKS = frozenset(("pass", "needs_review", "reject"))
_CAMERA_STATIC = frozenset(("locked", "static", "fixed", "固定", "固定机位", "镜头固定"))

_ENDPOINT_CHECKS = frozenset(("required_motion", "endpoint_intent"))

_PAIR_REVIEW_INSTRUCTIONS = """审查这两张实际图片与镜头合同。先说明依据合同，两个端点是否应有可见变化；
再分别写清首端和尾端图上看到了什么。不因某个动词、画外声音、中途发生但已复位的动作、合法裁切或固定机位而推定端点必须不同。
机位一致不等于动作正确；与预期无关的像素变化也不算动作完成。看不清、帧证据不足时标 needs_review，不猜。
每个要求项使用 status（pass / needs_review / reject）及 observation。
端点项通过时另给 assessment（change_visible 或 intentional_static）和 evidence 对象，
其中 expected、left、right 分别为合同预期、首端观察、尾端观察，均须有内容。
仅在合同允许并且有两幅图的证据时用 intentional_static；required_motion 不得用静止通过。
视觉拒绝必须指明可见冲突和它违反的合同，不能把没有核对当成失败。"""


def render_pair_review_prompt(contract, checks):
    """Prompt for a human or VLM reviewing the actual evidence pair."""
    return _PAIR_REVIEW_INSTRUCTIONS + "\n" + json.dumps(
        {"checks": checks, "contract": contract}, ensure_ascii=False, sort_keys=True)


def _endpoint_pass_has_evidence(key, result, *, identical_pixels):
    assessment = result.get("assessment")
    if assessment == "change_visible":
        if identical_pixels:
            return False
    elif assessment != "intentional_static" or key == "required_motion":
        return False
    evidence = result.get("evidence")
    return isinstance(evidence, dict) and all(
        isinstance(evidence.get(field), str) and evidence[field].strip()
        for field in ("expected", "left", "right")
    )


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
    if contract.get("motion_required") is True:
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
        if (old["state"] in ("held", "worn", "placed") and new["state"] in ("lost", "altered")
                and visible.get(old["holder"]) == "on_screen"):
            return True
    return False


def _common_visible_vehicles(left, right, script):
    """Same registered asset in both views, not two unrelated boats/cars."""
    from step01_script_gen.constraints.staging import registered_vehicle_asset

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
        spec = registered_vehicle_asset(space, objects)
        if spec is not None:
            result[space["id"]] = spec
    return result


def _local_world_findings(replay, shot_id, frame):
    return [f for f in replay["findings"] if str(f.get("shot_id")) == str(shot_id)
            and f.get("frame_id") == frame and f.get("severity") == "hard"]


def _pair(work, pair_id, left, right, checks, contract, evidence, world_issues=(),
          *, include_review_prompt=False):
    left_id, left_role = left
    right_id, right_role = right
    related = list(dict.fromkeys(s for s in (left_id, right_id) if s is not None))
    report = {
        "pair_id": pair_id, "left": {"shot": left_id, "frame": left_role},
        "right": {"shot": right_id, "frame": right_role}, "required_checks": checks,
        "related_shots": related, "shots": list(related),
        "contract_sha256": _digest({"schema": SCHEMA, "checks": checks, "contract": contract}),
        "status": "not_applicable", "issues": [],
    }
    if not checks and not world_issues:
        return report
    if include_review_prompt:
        report["review_prompt"] = render_pair_review_prompt(contract, checks)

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
    identical_pixels = bool(_ENDPOINT_CHECKS.intersection(checks)) and _same_pixels(a, b)
    if "required_motion" in checks and identical_pixels:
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
        raw_status = result.get("status") if isinstance(result, dict) else None
        if not isinstance(result, dict) or not isinstance(raw_status, str) or raw_status not in _VALID_CHECKS or not str(
            result.get("observation") or ""
        ).strip():
            report["issues"].append({"code": "pair_check_unanswered", "check": key,
                                     "status": "needs_review"})
            continue
        if (key in _ENDPOINT_CHECKS and raw_status == "pass"
                and not _endpoint_pass_has_evidence(key, result, identical_pixels=identical_pixels)):
            report["issues"].append({"code": "pair_endpoint_evidence_incomplete", "check": key,
                                     "status": "needs_review"})
            continue
        if raw_status != "pass":
            report["issues"].append({"code": "pair_check_" + result["status"], "check": key,
                                     "status": result["status"], "observation": result["observation"]})
    statuses = {item["status"] for item in report["issues"]}
    report["status"] = "reject" if "reject" in statuses else "needs_review" if statuses else "pass"
    return report


def _pair_specs(script, only_indices=None):
    """Compute expected continuity pair specs (pure, digest-bound contract)."""
    replay = replay_world_state(script)
    selected = set(map(str, only_indices)) if only_indices is not None else None

    def in_scope(sid):
        return selected is None or str(sid) in selected

    shots = [(s.get("index", i), s) for i, s in enumerate(script.get("shots") or [], 1)
             if isinstance(s, dict)]
    specs: list[dict] = []
    for sid, shot in shots:
        if not in_scope(sid):
            continue
        expected = _within_requirements(shot)
        frames = replay["shots"].get(str(sid), {})
        before, after = frames.get("ff", {}), frames.get("lf", {})
        if "required_motion" not in expected:
            expected.append("required_motion" if _visible_prop_changes(before, after)
                            else "endpoint_intent")
        pair_contract = _pair_shot_contract(shot)
        vehicles = _common_visible_vehicles(before, after, script) if replay["typed"] else {}
        if vehicles:
            expected.append("vehicle_geometry_continuity")
            pair_contract["vehicle_specs"] = vehicles
        specs.append({
            "kind": "within",
            "pair_id": f"shot-{sid}:ff-lf",
            "left": (sid, "ff"),
            "right": (sid, "lf"),
            "required_checks": list(expected),
            "contract": pair_contract,
            "contract_sha256": _digest({"schema": SCHEMA, "checks": expected,
                                        "contract": pair_contract}),
            "world_issues": (),
            "related_shots": [sid],
        })
    for (pid, prev), (sid, shot) in zip(shots, shots[1:]):
        pid_in, sid_in = in_scope(pid), in_scope(sid)
        if not pid_in and not sid_in:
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
        if not (pid_in and sid_in):
            # 局部镜头准入：跨出范围的切点不再静默丢弃——只要该关联镜头需要
            # 硬性跨镜证据（typed/linked 检查或已 reject），就纳入目标范围复核。
            if not issues and not (set(checks) - _unknown_scope_checks(script)):
                continue
        specs.append({
            "kind": "adjacent",
            "pair_id": f"cut-{pid}-{sid}:lf-ff",
            "left": (pid, "lf"),
            "right": (sid, "ff"),
            "required_checks": list(checks),
            "contract": context,
            "contract_sha256": _digest({"schema": SCHEMA, "checks": checks,
                                        "contract": context}),
            "world_issues": tuple(issues),
            "related_shots": list(dict.fromkeys(s for s in (pid, sid) if s is not None)),
        })
    return specs


def build_continuity_acceptance(script, work_dir, *, only_indices=None, evidence=None,
                                include_review_prompts=False):
    """Build a report without launching vision or writing outputs.

    Evidence is keyed by pair_id, with source=human/vision, left_sha256,
    right_sha256, contract_sha256, and checks={name: {status, observation}}.
    Endpoint checks also require assessment and per-frame evidence for PASS.
    Optionally include prompts to send with the actual image pairs; no calls
    are made here. Only cuts entirely in scope are blocking candidates.
    """
    work = Path(work_dir)
    within, adjacent = [], []
    for spec in _pair_specs(script, only_indices=only_indices):
        row = _pair(
            work, spec["pair_id"], spec["left"], spec["right"],
            spec["required_checks"], spec["contract"], evidence,
            spec["world_issues"],
            include_review_prompt=include_review_prompts,
        )
        if spec["kind"] == "within":
            within.append(row)
        else:
            adjacent.append(row)
    counts = {status: sum(row["status"] == status for row in within + adjacent)
              for status in ("pass", "needs_review", "reject", "not_applicable")}
    status = "BLOCK" if counts["reject"] else "NEEDS_REVIEW" if counts["needs_review"] else "PASS"
    return {"schema": SCHEMA, "status": status, "counts": counts,
            "within_shot": within, "adjacent_cuts": adjacent}


def _unknown_scope_checks(script) -> set[str]:
    from shared.spatial_contract import is_v1
    unknown = {"continuity_scope"}
    if not is_v1(script):
        unknown.add("endpoint_intent")
    return unknown


def _cut_affects_scope_admission(row: dict, script) -> bool:
    """局部范围外的关联切点是否携带必须复核的硬条件（typed/linked 或 reject）."""
    status = str(row.get("status") or "").strip().lower()
    if status == "reject":
        return True
    checks = set(row.get("required_checks") or ())
    return bool(checks - _unknown_scope_checks(script))


def pair_related_shots(row: dict) -> list:
    """连续性问题绑定的关联镜头集合（旧报告按 pair_id / left·right 回退解析）."""
    if not isinstance(row, dict):
        return []
    related = row.get("related_shots")
    if not isinstance(related, (list, tuple)) or not related:
        related = row.get("shots")
    if isinstance(related, (list, tuple)):
        out = [s for s in related if s is not None]
        if out:
            return out
    shots: list = []
    for side in ("left", "right"):
        info = row.get(side) if isinstance(row.get(side), dict) else {}
        sid = info.get("shot")
        if sid is not None and sid not in shots:
            shots.append(sid)
    if shots:
        return shots
    pair_id = str(row.get("pair_id") or "")
    if pair_id.startswith("shot-"):
        head = pair_id[5:].split(":", 1)[0]
        return [head] if head else []
    if pair_id.startswith("cut-"):
        head = pair_id[4:].split(":", 1)[0]
        parts = head.split("-")
        if len(parts) >= 2:
            return [parts[0], parts[1]]
    return []


def pair_blocks_admission(row: dict, *, signed_full: bool = False,
                          is_v1_script: bool = False) -> bool:
    """单条连续性项是否阻断准入（reject 恒阻断；needs_review 在硬条件/签署全章时阻断）."""
    if not isinstance(row, dict):
        return False
    status = str(row.get("status") or "").strip().lower()
    if status == "reject":
        return True
    if status != "needs_review":
        return False
    unknown = {"continuity_scope"}
    if not is_v1_script:
        unknown.add("endpoint_intent")
    raw_checks = row.get("required_checks")
    strict = bool(set(raw_checks or ()) - unknown) or bool(signed_full)
    if raw_checks is None:
        # 结构缺失的连续性项无法证明只需软复核，按硬条件 fail-closed。
        strict = True
    return strict


_UNSET = object()


def _default_required_pair_ids(script, only_indices=None) -> set[str] | None:
    if not isinstance(script, dict):
        return None
    try:
        from shared.video_media_plan import active_media_policy, required_frames
        try:
            frames = set(required_frames(active_media_policy()))
        except Exception:
            frames = {"ff", "lf"}
        if not {"ff", "lf"} <= frames:
            return set()
        return {spec["pair_id"] for spec in _pair_specs(script, only_indices=only_indices)}
    except Exception:
        return None


def _continuity_structure_problems(continuity, *, required_pair_ids=None,
                                   script=None) -> list[str]:
    """Check required pair completeness, duplicates, pair/frame identity and contract bindings."""
    problems: list[str] = []
    if not isinstance(continuity, dict):
        required = sorted(required_pair_ids or ())
        if required:
            problems.append(
                "visual_continuity missing (required pairs: " + ", ".join(required) + ")"
            )
        return problems
    if str(continuity.get("status") or "").strip().upper() == "BLOCK":
        problems.append("visual_continuity BLOCK")
    if continuity.get("schema") != SCHEMA:
        problems.append(
            f"visual_continuity evidence version changed: "
            f"{continuity.get('schema') or 'missing'} != {SCHEMA}"
        )
    rows: list = []
    for bucket in ("within_shot", "adjacent_cuts"):
        part = continuity.get(bucket)
        if part is None:
            continue
        if not isinstance(part, list):
            problems.append(f"visual_continuity {bucket} is not a list")
            continue
        rows.extend(part)
    if not rows and required_pair_ids:
        problems.append(
            "visual_continuity has no pair rows (required pairs: "
            + ", ".join(sorted(required_pair_ids)) + ")"
        )
    seen_ids: set[str] = set()
    seen_frames: set[tuple] = set()
    row_by_id: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            problems.append("visual_continuity contains invalid row")
            continue
        pid = str(row.get("pair_id") or "").strip()
        if not pid:
            problems.append("visual_continuity row missing pair_id")
            continue
        if pid in seen_ids:
            problems.append(f"duplicate continuity pair_id: {pid}")
            continue
        seen_ids.add(pid)
        row_by_id[pid] = row
        left = row.get("left") if isinstance(row.get("left"), dict) else {}
        right = row.get("right") if isinstance(row.get("right"), dict) else {}
        lshot, lframe = str(left.get("shot")), str(left.get("frame"))
        rshot, rframe = str(right.get("shot")), str(right.get("frame"))
        if not lshot or not rshot or lframe not in ("ff", "lf") or rframe not in ("ff", "lf"):
            problems.append(f"continuity pair {pid} invalid frame identity")
        frame_key = (lshot, lframe, rshot, rframe)
        if frame_key in seen_frames:
            problems.append(f"duplicate continuity frame pair: {pid}")
        seen_frames.add(frame_key)
        expected_tuple = None
        if pid.startswith("shot-") and pid.endswith(":ff-lf"):
            sid = pid[5:-6]
            expected_tuple = (sid, "ff", sid, "lf")
        elif pid.startswith("cut-"):
            body = pid[4:]
            left_part, sep, rest = body.partition(":")
            if sep == "lf-ff" and "-" in left_part:
                prev_sid, _, sid = left_part.rpartition("-")
                if prev_sid and sid:
                    expected_tuple = (prev_sid, "lf", sid, "ff")
        if expected_tuple is not None and expected_tuple != (lshot, lframe, rshot, rframe):
            problems.append(f"continuity pair {pid} frame identity mismatch")
    required_ids = set(map(str, required_pair_ids or ()))
    specs_by_id = {}
    if isinstance(script, dict) and required_ids:
        try:
            for spec in _pair_specs(script, only_indices=None):
                if spec["pair_id"] in required_ids:
                    specs_by_id[spec["pair_id"]] = spec
        except Exception:
            specs_by_id = {}
    for pid in sorted(required_ids):
        row = row_by_id.get(pid)
        if row is None:
            problems.append(f"missing continuity pair {pid}")
            continue
        left = row.get("left") if isinstance(row.get("left"), dict) else {}
        right = row.get("right") if isinstance(row.get("right"), dict) else {}
        spec = specs_by_id.get(pid)
        spec_is_na = bool(
            isinstance(spec, dict)
            and not spec.get("required_checks")
            and not spec.get("world_issues")
        )
        row_status = str(row.get("status") or "")
        if not spec_is_na:
            if not str(left.get("sha256") or "") or not str(right.get("sha256") or ""):
                problems.append(f"continuity pair {pid} missing frame sha256")
        elif row_status != "not_applicable":
            problems.append(f"continuity pair {pid} expected not_applicable status")
        if not str(row.get("contract_sha256") or ""):
            problems.append(f"continuity pair {pid} missing contract_sha256")
        if spec is not None:
            exp_l = (str(spec["left"][0]), str(spec["left"][1]))
            exp_r = (str(spec["right"][0]), str(spec["right"][1]))
            if (str(left.get("shot")), str(left.get("frame"))) != exp_l or (
                    str(right.get("shot")), str(right.get("frame"))) != exp_r:
                problems.append(f"continuity pair {pid} frame identity mismatch")
            checks = row.get("required_checks")
            if not isinstance(checks, list) or set(map(str, checks)) != set(
                    spec["required_checks"]):
                problems.append(f"continuity pair {pid} required_checks mismatch")
            if str(row.get("contract_sha256") or "") != spec["contract_sha256"]:
                problems.append(f"continuity pair {pid} contract_sha256 mismatch")
        if row_status not in (
                "pass", "needs_review", "reject", "not_applicable"):
            problems.append(f"continuity pair {pid} invalid status")
    return problems


def continuity_admission_problems(continuity: dict | None, *, script=None,
                                  only_indices=None, signed_full: bool | None = None,
                                  required_pair_ids=_UNSET) -> list[str]:
    """返回连续性报告中阻断准入的条目（按关联镜头集合筛选局部范围）."""
    if required_pair_ids is _UNSET:
        required_pair_ids = _default_required_pair_ids(script, only_indices=only_indices)
    if not isinstance(continuity, dict):
        return _continuity_structure_problems(None, required_pair_ids=required_pair_ids)
    if str(continuity.get("status") or "").strip().upper() == "BLOCK":
        return ["visual_continuity BLOCK"]
    from shared.spatial_contract import is_v1 as _is_v1
    is_v1_script = bool(_is_v1(script)) if isinstance(script, dict) else False
    if signed_full is None:
        signed_full = False
    wanted = set(map(str, only_indices)) if only_indices is not None else None
    problems: list[str] = _continuity_structure_problems(
        continuity, required_pair_ids=required_pair_ids, script=script,
    )
    problems = [p for p in problems if p != "visual_continuity BLOCK"]
    rows = list(continuity.get("within_shot") or []) + list(continuity.get("adjacent_cuts") or [])
    if str(continuity.get("status") or "").strip().upper() != "PASS" and not rows:
        problems.append(
            f"visual_continuity status={continuity.get('status') or 'missing'} has no pair evidence")
    for row in rows:
        if not isinstance(row, dict):
            continue
        related = pair_related_shots(row)
        if wanted is not None and related and not (set(map(str, related)) & wanted):
            continue
        if pair_blocks_admission(row, signed_full=bool(signed_full), is_v1_script=is_v1_script):
            problems.append(f"continuity {row.get('pair_id') or '?'}: {row.get('status')}")
    if continuity.get("error"):
        problems.append("continuity evidence unreadable: " + str(continuity.get("error"))[:300])
    return list(dict.fromkeys(problems))


def _infer_report_work_dir(report: dict) -> Path | None:
    outputs = report.get("outputs") if isinstance(report, dict) else None
    if not isinstance(outputs, dict):
        return None
    candidates: list[str] = []
    for row in outputs.values():
        if not isinstance(row, dict):
            continue
        for key in ("ff", "lf"):
            val = row.get(key)
            if isinstance(val, str) and val:
                candidates.append(val)
            elif isinstance(val, dict) and val.get("path"):
                candidates.append(str(val["path"]))
        kfs = row.get("keyframes")
        if isinstance(kfs, dict):
            for val in kfs.values():
                if isinstance(val, str) and val:
                    candidates.append(val)
                elif isinstance(val, dict) and val.get("path"):
                    candidates.append(str(val["path"]))
    for raw in candidates:
        try:
            p = Path(raw)
            if p.parent.parent.name == "shots" and p.parent.name:
                return p.parent.parent.parent
        except (OSError, ValueError):
            continue
    return None


def report_required_frame_map(report: dict, script: dict, *,
                              target_shots: list[str],
                              policy_source: str | None = None) -> dict[str, set[str]]:
    """Recompute required frame roles per shot from actual media policy & shot scope."""
    from shared.video_media_plan import (
        active_media_policy,
        kf_consumption_enabled,
        required_frames,
        resolve_shot_media_policy_detail,
        selected_frame_roles_for_admission,
    )
    scope = report.get("scope") if isinstance(report, dict) and isinstance(
        report.get("scope"), dict) else {}
    policies = scope.get("policies") if isinstance(scope.get("policies"), dict) else {}
    outputs = report.get("outputs") if isinstance(report.get("outputs"), dict) else {}
    shot_by_key: dict[str, dict] = {}
    for i, shot in enumerate(script.get("shots") or [], 1):
        if isinstance(shot, dict):
            shot_by_key[str(shot.get("index", i))] = shot
    result: dict[str, set[str]] = {}
    for raw_key in target_shots:
        key = str(raw_key)
        shot = shot_by_key.get(key, {})
        raw_policy = None
        if key in policies:
            raw_policy = policies.get(key)
        elif raw_key in policies:
            raw_policy = policies.get(raw_key)
        else:
            scope_policy = scope.get("media_policy")
            if scope_policy and str(scope_policy).strip().lower() != "per_shot":
                raw_policy = scope_policy
        policy: str
        if raw_policy is None:
            if (policy_source or "").strip().lower() == "step02a":
                try:
                    policy, _ = resolve_shot_media_policy_detail(
                        int(key), qa_report=report, policy_source="step02a")
                except Exception:
                    try:
                        policy = active_media_policy()
                    except Exception:
                        policy = "first_last"
            else:
                try:
                    policy = active_media_policy()
                except Exception:
                    policy = "first_last"
        else:
            policy = str(raw_policy).strip().lower()
            if policy == "auto" and (policy_source or "").strip().lower() == "step02a":
                try:
                    policy, _ = resolve_shot_media_policy_detail(
                        int(key), qa_report=report, policy_source="step02a")
                except Exception:
                    pass
        try:
            frames = set(required_frames(policy))
        except Exception:
            frames = {"ff", "lf"}
        if policy == "reference":
            has_kf = any(
                isinstance(k, dict) and str(k.get("desc") or "").strip()
                for k in (shot.get("keyframes") or [])
            )
            row = outputs.get(key)
            if not isinstance(row, dict):
                row = outputs.get(int(key)) if str(key).lstrip("-").isdigit() else {}
            row = row if isinstance(row, dict) else {}
            qc_states = row.get("qc_states") if isinstance(row.get("qc_states"), dict) else {}

            def _present(role: str) -> bool:
                return bool(row.get(role)) or role in qc_states

            frames = set(selected_frame_roles_for_admission(
                policy, has_ff=_present("ff"), has_lf=_present("lf"),
                has_keyframes=has_kf and kf_consumption_enabled(policy),
            ))
        result[key] = frames
    return result


def _report_target_shots(report: dict, script: dict, output_indices=None) -> list[str]:
    scope = report.get("scope") if isinstance(report, dict) and isinstance(
        report.get("scope"), dict) else {}
    valid: list[str] = []
    for i, shot in enumerate(script.get("shots") or [], 1):
        if isinstance(shot, dict):
            valid.append(str(shot.get("index", i)))
    valid_set = set(valid)
    if output_indices is not None:
        raw_items = list(output_indices)
    elif isinstance(scope.get("shots"), list) and scope.get("shots"):
        raw_items = list(scope.get("shots") or [])
    else:
        outputs = report.get("outputs") if isinstance(report, dict) else None
        raw_items = list(outputs.keys()) if isinstance(outputs, dict) and outputs else list(valid)
    out: list[str] = []
    for item in raw_items:
        key = str(item)
        if key in valid_set and key not in out:
            out.append(key)
    return out


def continuity_binding_problems(report: dict, *, script: dict,
                                output_indices=None,
                                policy_source: str | None = None,
                                work_dir: str | Path | None = None,
                                required_frames_by_shot: dict | None = None) -> list[str]:
    """Full P0-3 validation: recompute required pairs and verify evidence binding."""
    if not isinstance(report, dict) or not isinstance(script, dict):
        return []
    target_shots = _report_target_shots(report, script, output_indices=output_indices)
    if not target_shots:
        return []
    if required_frames_by_shot is None:
        frame_map = report_required_frame_map(
            report, script, target_shots=target_shots, policy_source=policy_source,
        )
    else:
        frame_map = {
            str(k): set(v) for k, v in required_frames_by_shot.items()
            if isinstance(v, (list, tuple, set))
        }
    within_required = [
        sid for sid in target_shots if {"ff", "lf"} <= frame_map.get(str(sid), set())
    ]
    if not within_required:
        return []
    expected_specs = _pair_specs(script, only_indices=within_required)
    expected_by_id = {spec["pair_id"]: spec for spec in expected_specs}
    if not expected_by_id:
        return []
    continuity = report.get("visual_continuity")
    problems = _continuity_structure_problems(
        continuity, required_pair_ids=set(expected_by_id), script=script,
    )
    if not isinstance(continuity, dict):
        return list(dict.fromkeys(problems))
    rows = list(continuity.get("within_shot") or []) + list(
        continuity.get("adjacent_cuts") or [])
    row_by_id = {
        str(row.get("pair_id") or ""): row
        for row in rows if isinstance(row, dict)
    }
    # Evidence / disk binding: recompute authoritative report with current script,
    # frame files and visual_continuity_evidence.json. Fail-closed on unresolved
    # work_dir or recomputation exception for any evidence-requiring pair.
    evidence_required_ids = [
        pid for pid, spec in expected_by_id.items()
        if spec.get("required_checks") or spec.get("world_issues")
    ]
    wd = Path(work_dir) if work_dir is not None else _infer_report_work_dir(report)
    if wd is None:
        if evidence_required_ids:
            problems.append(
                "continuity work_dir unresolved for evidence-required pairs: "
                + ", ".join(sorted(evidence_required_ids))
            )
        return list(dict.fromkeys(problems))
    try:
        evidence = load_continuity_evidence(wd)
        authoritative = build_continuity_acceptance(
            script, wd, only_indices=within_required, evidence=evidence,
        )
        auth_rows = {
            row["pair_id"]: row
            for row in (list(authoritative.get("within_shot") or [])
                        + list(authoritative.get("adjacent_cuts") or []))
        }
    except Exception as exc:  # noqa: BLE001
        problems.append(
            f"continuity authoritative recomputation failed: {type(exc).__name__}: {exc}"
        )
        return list(dict.fromkeys(problems))
    for pid, spec in expected_by_id.items():
        row = row_by_id.get(pid)
        if not isinstance(row, dict):
            continue
        auth = auth_rows.get(pid)
        if not isinstance(auth, dict):
            problems.append(
                f"continuity pair {pid} not derivable from current script/evidence"
            )
            continue
        if str(row.get("status") or "") != str(auth.get("status") or ""):
            problems.append(
                f"continuity pair {pid} evidence mismatch: "
                f"report={row.get('status')} recomputed={auth.get('status')}"
            )
        spec_is_na = not spec.get("required_checks") and not spec.get("world_issues")
        if not spec_is_na:
            for side in ("left", "right"):
                rsha = str((row.get(side) or {}).get("sha256") or "")
                asha = str((auth.get(side) or {}).get("sha256") or "")
                if rsha != asha:
                    problems.append(
                        f"continuity pair {pid} {side} frame identity/sha256 mismatch"
                    )
        if str(row.get("contract_sha256") or "") != str(
                auth.get("contract_sha256") or ""):
            problems.append(
                f"continuity pair {pid} contract evidence mismatch"
            )
        row_checks = row.get("required_checks")
        if isinstance(row_checks, list) and set(map(str, row_checks)) != set(
                spec["required_checks"]):
            problems.append(f"continuity pair {pid} required_checks mismatch")
    return list(dict.fromkeys(problems))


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
    from shared.spatial_contract import is_v1

    is_v1_script = bool(is_v1(script))
    blocked: list[str] = []
    blocked_shots: dict[str, list[str]] = {}
    for row in report["within_shot"] + report["adjacent_cuts"]:
        if pair_blocks_admission(row, signed_full=signed_full, is_v1_script=is_v1_script):
            msg = f"continuity {row['pair_id']}: {row['status']}"
            blocked.append(msg)
            for sid in pair_related_shots(row):
                blocked_shots.setdefault(str(sid), []).append(msg)
    if report.get("error"):
        blocked.append("continuity evidence unreadable: " + report["error"])
    if blocked:
        payload["missing"] = list(payload.get("missing") or []) + blocked
        issues_by_shot = payload.get("issues_by_shot")
        if isinstance(issues_by_shot, dict):
            issues_by_shot = {
                str(k): (list(v) if isinstance(v, list) else [])
                for k, v in issues_by_shot.items()
            }
            for sid, reasons in blocked_shots.items():
                bucket = issues_by_shot.setdefault(sid, [])
                for reason in reasons:
                    if reason not in bucket:
                        bucket.append(reason)
            payload["issues_by_shot"] = issues_by_shot
        payload.update(status="BLOCK", admission_status="BLOCK", admitted=False, blocking=True)
    else:
        already_blocked = bool(
            payload.get("blocking")
            or payload.get("missing")
            or payload.get("admitted") is False
            or str(payload.get("status") or "PASS").strip().upper() not in ("", "PASS")
            or str(payload.get("admission_status") or "PASS").strip().upper() not in ("", "PASS")
        )
        if already_blocked:
            payload.update(status="BLOCK", admission_status="BLOCK", admitted=False, blocking=True)
        else:
            payload.update(status="PASS", admission_status="PASS", admitted=True, blocking=False)
    return payload


# ---------------------------------------------------------------------------
# QC-R3 (P0-4): visual_continuity_evidence.json 自动视觉生产者
# ---------------------------------------------------------------------------

EVIDENCE_FILENAME = "visual_continuity_evidence.json"
EVIDENCE_SCHEMA = "step02a.visual_continuity_evidence/1"

_PRODUCER_JSON_FOOTER = """
只返回一个严格 JSON 对象，不要任何其他文字、解释或代码块：
{"checks": {"<check_name>": {"status": "pass|needs_review|reject", "observation": "<中文视觉观察>", "assessment": "change_visible|intentional_static", "evidence": {"expected": "<合同预期>", "left": "<左图观察>", "right": "<右图观察>"}}}}
注：非端点检查项（如 fixed_camera_geometry / cast_and_prop_continuity / vehicle_geometry_continuity / continuity_scope）可省略 assessment 与 evidence，仅返回 status 与 observation；端点检查项（required_motion / endpoint_intent）status 为 pass 时必须提供 assessment 与非空 evidence（expected/left/right）。"""


def load_continuity_evidence(work_dir: str | Path) -> dict:
    """读取现有 visual_continuity_evidence.json 的 pairs 映射（缺失/损坏返回空 dict）."""
    path = Path(work_dir) / EVIDENCE_FILENAME
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    pairs = raw.get("pairs")
    return dict(pairs) if isinstance(pairs, dict) else {}


def save_continuity_evidence(work_dir: str | Path, pairs: dict) -> Path:
    """原子写入 visual_continuity_evidence.json（仅持久化合法 pairs 映射）."""
    import os
    import time
    from uuid import uuid4

    path = Path(work_dir) / EVIDENCE_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": EVIDENCE_SCHEMA,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pairs": pairs if isinstance(pairs, dict) else {},
    }
    tmp = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return path


def _extract_json_object(raw_text: str) -> dict | None:
    text = str(raw_text or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def _parse_pair_review_response(
    raw_text: str, checks: list[str], *, identical_pixels: bool = False,
) -> dict | None:
    """解析 VLM 连续性审查 JSON，返回规范化 checks 映射；字段缺失或非法返回 None."""
    obj = _extract_json_object(raw_text)
    if not isinstance(obj, dict):
        return None
    raw_checks = obj.get("checks") if isinstance(obj.get("checks"), dict) else obj
    if not isinstance(raw_checks, dict):
        return None
    normalized: dict[str, dict] = {}
    for key in checks:
        item = raw_checks.get(key)
        if not isinstance(item, dict):
            return None
        status = str(item.get("status") or "").strip().lower()
        obs = str(item.get("observation") or "").strip()
        if status not in _VALID_CHECKS or not obs:
            return None
        entry: dict = {"status": status, "observation": obs}
        if key in _ENDPOINT_CHECKS:
            assessment = str(item.get("assessment") or "").strip()
            if assessment:
                entry["assessment"] = assessment
            ev = item.get("evidence")
            if isinstance(ev, dict):
                entry["evidence"] = {
                    field: str(ev.get(field) or "").strip()
                    for field in ("expected", "left", "right")
                }
            if status == "pass" and not _endpoint_pass_has_evidence(
                key, entry, identical_pixels=identical_pixels,
            ):
                return None
        normalized[key] = entry
    return normalized


def _pair_image_paths(work: Path, row: dict) -> tuple[Path, Path] | None:
    left = row.get("left") if isinstance(row.get("left"), dict) else {}
    right = row.get("right") if isinstance(row.get("right"), dict) else {}
    l_shot, l_role = left.get("shot"), left.get("frame")
    r_shot, r_role = right.get("shot"), right.get("frame")
    if l_shot is None or r_shot is None or l_role not in ("ff", "lf") or r_role not in ("ff", "lf"):
        return None
    l_path = work / "shots" / str(l_shot) / ("first_frame.png" if l_role == "ff" else "last_frame.png")
    r_path = work / "shots" / str(r_shot) / ("first_frame.png" if r_role == "ff" else "last_frame.png")
    if not (l_path.is_file() and r_path.is_file()):
        return None
    return l_path, r_path


def _has_fresh_pair_evidence(row: dict, existing: dict) -> bool:
    if row.get("status") not in ("pass", "reject"):
        return False
    pair_id = str(row.get("pair_id") or "")
    entry = existing.get(pair_id)
    if not isinstance(entry, dict):
        return False
    if entry.get("source") not in ("human", "vision"):
        return False
    left_sha = (row.get("left") or {}).get("sha256")
    right_sha = (row.get("right") or {}).get("sha256")
    checks = entry.get("checks")
    if not isinstance(checks, dict):
        return False
    required = list(row.get("required_checks") or [])
    if any(k not in checks for k in required):
        return False
    return (
        entry.get("left_sha256") == left_sha
        and entry.get("right_sha256") == right_sha
        and entry.get("contract_sha256") == row.get("contract_sha256")
    )


def _continuity_qc_disabled_reason() -> str:
    """P0-2：QC 渠道关闭/禁用/模式非法时，连续性生产者必须零模型调用."""
    import os
    try:
        from shared.image_qc_parts._facade import facade
        enabled = bool(getattr(facade, "QC_ENABLED", True))
        provider_fn = getattr(facade, "qc_provider", None)
        provider = provider_fn() if callable(provider_fn) else os.getenv("QC_PROVIDER", "opencode")
    except Exception:
        enabled = os.getenv("IMAGE_QC_ENABLED", "1").strip() == "1"
        provider = os.getenv("QC_PROVIDER", "opencode")
    if not enabled:
        return "qc_disabled"
    env_enabled = os.getenv("IMAGE_QC_ENABLED", "1").strip().lower()
    if env_enabled not in ("1", "true", "yes", "on"):
        return "qc_disabled"
    provider = str(provider or "opencode").strip().lower()
    if provider != "opencode":
        return f"qc_provider_{provider or 'off'}"
    mode = os.getenv("QC_IMAGE_MODE", "compare_v2").strip().lower()
    if mode not in ("legacy", "compare_v2"):
        return f"qc_mode_{mode or 'unset'}"
    return ""


def _call_default_vision(sheet_path: Path, prompt_text: str):
    """Default VLM call; passes return_meta=True when the channel supports it."""
    import inspect
    from shared.image_qc import _opencode_vision_chat

    kwargs: dict = {}
    try:
        sig = inspect.signature(_opencode_vision_chat)
        params = sig.parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()) or (
                "return_meta" in params):
            kwargs["return_meta"] = True
    except (TypeError, ValueError):
        kwargs = {}
    return _opencode_vision_chat(str(sheet_path), prompt_text, **kwargs)


async def produce_continuity_evidence(
    script: dict,
    work_dir: str | Path,
    *,
    only_indices=None,
    vlm_fn=None,
    overwrite_valid: bool = False,
    only_pair_ids=None,
) -> dict:
    """P0-4/P0-2：为缺失或过期的连续性对自动生成并持久化 visual_continuity_evidence.json.

    规则：
    - 已存在且摘要匹配（left_sha256/right_sha256/contract_sha256 一致）的条目幂等跳过；
    - 帧缺失、同像素硬拒、世界状态硬冲突等确定性结论不调用 VLM；
    - QC 关闭（QC_ENABLED/IMAGE_QC_ENABLED/QC_PROVIDER=off/非法模式）零模型调用；
    - VLM 返回 finish_reason=length/截断或非法 JSON 时绝不伪造 PASS；
    - 仅在有新增/更新条目时原子落盘，同时保留其他镜头已有证据。
    """
    import inspect
    import time
    from shared.image_qc_parts.compare_canvas import compose_qc_comparison_sheet

    work = Path(work_dir)
    existing = load_continuity_evidence(work)
    initial_report = build_continuity_acceptance(
        script, work, only_indices=only_indices, evidence=existing, include_review_prompts=True,
    )
    rows = list(initial_report.get("within_shot") or []) + list(initial_report.get("adjacent_cuts") or [])
    allowed_pair_ids = (
        {str(p) for p in only_pair_ids} if only_pair_ids is not None else None
    )
    updated_pairs = dict(existing)
    produced: list[str] = []
    skipped_valid: list[str] = []
    skipped_deterministic: list[str] = []
    skipped_disabled: list[str] = []
    failed: list[dict] = []

    disabled_reason = _continuity_qc_disabled_reason()
    if disabled_reason:
        for row in rows:
            pair_id = str(row.get("pair_id") or "")
            if allowed_pair_ids is not None and pair_id not in allowed_pair_ids:
                continue
            checks = list(row.get("required_checks") or [])
            if not checks or row.get("status") == "not_applicable":
                skipped_deterministic.append(pair_id)
            elif not overwrite_valid and _has_fresh_pair_evidence(row, existing):
                skipped_valid.append(pair_id)
            else:
                skipped_disabled.append(pair_id)
        final_report = build_continuity_acceptance(
            script, work, only_indices=only_indices, evidence=updated_pairs,
        )
        return {
            "evidence_path": str(work / EVIDENCE_FILENAME),
            "produced": [],
            "skipped_valid": skipped_valid,
            "skipped_deterministic": skipped_deterministic,
            "skipped_disabled": skipped_disabled,
            "failed": [],
            "disabled": True,
            "disabled_reason": disabled_reason,
            "report": final_report,
        }

    if vlm_fn is None:
        import asyncio

        async def _default_vlm(sheet_path: Path, prompt_text: str):
            return await asyncio.to_thread(_call_default_vision, sheet_path, prompt_text)

        vlm_fn = _default_vlm

    for row in rows:
        pair_id = str(row.get("pair_id") or "")
        if allowed_pair_ids is not None and pair_id not in allowed_pair_ids:
            continue
        checks = list(row.get("required_checks") or [])
        if not checks or row.get("status") == "not_applicable":
            skipped_deterministic.append(pair_id)
            continue
        if not overwrite_valid and _has_fresh_pair_evidence(row, existing):
            skipped_valid.append(pair_id)
            continue
        issue_codes = {str(i.get("code") or "") for i in (row.get("issues") or []) if isinstance(i, dict)}
        if row.get("status") == "reject" or "pair_frame_unavailable" in issue_codes:
            skipped_deterministic.append(pair_id)
            continue
        paths = _pair_image_paths(work, row)
        if paths is None:
            skipped_deterministic.append(pair_id)
            continue
        left_path, right_path = paths
        left_label = f"LEFT ({row['left']['shot']}:{row['left']['frame']})"
        right_label = f"RIGHT ({row['right']['shot']}:{row['right']['frame']})"
        left_sha = (row.get("left") or {}).get("sha256")
        right_sha = (row.get("right") or {}).get("sha256")
        identical_pixels = bool(left_sha and left_sha == right_sha)
        prompt = str(row.get("review_prompt") or "") + _PRODUCER_JSON_FOOTER
        sheet: Path | None = None
        try:
            if identical_pixels:
                import tempfile
                from PIL import Image
                with Image.open(left_path) as im_l, Image.open(right_path) as im_r:
                    im_l = im_l.convert("RGB")
                    im_r = im_r.convert("RGB")
                    h = max(im_l.height, im_r.height)
                    canvas = Image.new("RGB", (im_l.width + im_r.width + 8, h), (24, 24, 24))
                    canvas.paste(im_l, (0, 0))
                    canvas.paste(im_r, (im_l.width + 8, 0))
                    fd, tmp_name = tempfile.mkstemp(prefix="qc_pair_", suffix=".png")
                    import os
                    os.close(fd)
                    sheet = Path(tmp_name)
                    canvas.save(sheet)
            else:
                sheet = compose_qc_comparison_sheet(
                    right_path,
                    prev_frame_path=left_path,
                    labels=[left_label, right_label],
                )
            raw_out = vlm_fn(sheet, prompt)
            if inspect.isawaitable(raw_out):
                raw_out = await raw_out
            finish_reason = ""
            truncated = False
            if isinstance(raw_out, dict) and (
                    "content" in raw_out or "finish_reason" in raw_out or "truncated" in raw_out):
                raw_text = str(raw_out.get("content") or "")
                finish_reason = str(raw_out.get("finish_reason") or "").strip().lower()
                truncated = bool(raw_out.get("truncated", False) or finish_reason == "length")
            else:
                raw_text = str(raw_out or "")
            if truncated or finish_reason == "length":
                failed.append({
                    "pair_id": pair_id,
                    "reason": "truncated_finish_reason_length",
                    "finish_reason": finish_reason or "length",
                })
                continue
            parsed_checks = _parse_pair_review_response(
                raw_text, checks, identical_pixels=identical_pixels,
            )
            if not parsed_checks:
                failed.append({"pair_id": pair_id, "reason": "invalid_vlm_json"})
                continue
            updated_pairs[pair_id] = {
                "source": "vision",
                "left_sha256": row["left"]["sha256"],
                "right_sha256": row["right"]["sha256"],
                "contract_sha256": row["contract_sha256"],
                "checks": parsed_checks,
                "produced_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            produced.append(pair_id)
        except Exception as exc:  # noqa: BLE001
            failed.append({"pair_id": pair_id, "reason": str(exc)[:200]})
        finally:
            if sheet is not None:
                try:
                    sheet.unlink(missing_ok=True)
                except OSError:
                    pass

    evidence_path = work / EVIDENCE_FILENAME
    if produced:
        evidence_path = save_continuity_evidence(work, updated_pairs)
    final_report = build_continuity_acceptance(
        script, work, only_indices=only_indices, evidence=updated_pairs,
    )
    return {
        "evidence_path": str(evidence_path),
        "produced": produced,
        "skipped_valid": skipped_valid,
        "skipped_deterministic": skipped_deterministic,
        "skipped_disabled": skipped_disabled,
        "failed": failed,
        "report": final_report,
    }

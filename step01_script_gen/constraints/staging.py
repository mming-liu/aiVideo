"""High-confidence contradictions in typed Step01 blocking; no story edits."""
from __future__ import annotations

import re

from step01_script_gen.subject_attribution import leading_named_span

from shared.frame_spec import shot_scale_evidence

CLAUSES = r"[，。；！？、,\n;]"
_NEGATED = re.compile(r"看不见|无法|不是|并非|不拍|不见|未见|没有|未能|未|只见|仅见|想要|试图|虚晃|作势|差点|准备|即将|不要|禁止|假装|并未|若是|如果")
_WHOLE = re.compile(
    r"(?:整(?:条|艘|只|辆|个)?(?:[木小马客货]{0,3})[船舟车筏轿]|"
    r"[船舟车筏轿](?:身|体|厢)?(?:整体|全貌|全轮廓|完整))"
    r"|(?:[船舟]头|车头)[^，。；]{0,14}(?:[船舟](?:尾|梢)|车尾)")
_VIEW = re.compile(r"入画|入镜|取景|画面|看见|看到|能见|可见|拍到|拍全|看清|纳入|展现|呈现|露出|全貌|全轮廓")
_CROPPED = re.compile(r"局部|只拍|仅拍|只取|不拍|裁去|裁掉|出画|出框|看不见|画外")
_OCCLUSION = re.compile(r"遮住|遮挡|挡住|遮蔽|遮掩|半隐|露出.{0,6}一角")
_FIXED = frozenset({"固定机位", "固定镜头", "机位固定", "镜头固定", "static", "locked"})
_ZONES = (
    re.compile(r"船首|船头|舟头|车头|^(?:bow|front)(?:_|$)", re.I),
    re.compile(r"中舱|中段|中部|^(?:cabin|midship|middle)(?:_|$)", re.I),
    re.compile(r"船尾|船梢|舟尾|车尾|^(?:stern|rear)(?:_|$)", re.I),
)
_VEHICLE = re.compile(r"[船舟车筏轿]|载具|\b(?:vehicle|skiff|boat|cart|carriage)\b", re.I)
_HIDDEN = re.compile(r"收纳|暗格|座(?:板|位)?下|坐板下|板下|甲板下|车底")
_CONTACT = r"(?:掌掴|一掌(?:打|击)|扇(?:了)?(?:一个|一记|一)?(?:耳光|巴掌)|搀扶|扶住|抱住|握住[^，。；]{0,6}(?:手|腕))"
_LOOK = re.compile(r"(?:看向|望向|瞥向|转眼望向|目光投向|视线落向)")
_LANDMARK = re.compile(r"^(?:画外的|远处的|越来越近的|逼近的)?(?:岸边|岸上|岸灯)")
_ESTABLISH = re.compile(r"(?:全景|远景)(?:建立|交代)|(?:建立|交代)[^，。；]{0,12}(?:全景|远景)")
_SCALE_CHANGE = re.compile(r"由近及远|从近景|从特写|从局部|先近后远|从中景|先.{0,6}(?:近景|特写)|首帧.{0,5}(?:近景|特写)")
_DIMENSION = re.compile(
    r"(?P<kind>[船舟筏轿]|(?:马|木|客|货)?车)[^，。；又另]{0,5}[（(]\s*"
    r"长\s*(?P<length>[0-9]+(?:\.[0-9]+)?)\s*米"
    r"(?:[、，, ×x]*宽\s*(?P<width>[0-9]+(?:\.[0-9]+)?)\s*米)?"
)

_SIZE_NEGATED = re.compile(r"不要|不应|不该|不得|不可|不能|禁止|切勿|避免|并非|不是|别(?:画|把|写|做)")
_SIZE_BOUNDARY = re.compile(CLAUSES + r"|但是|但|不过|而是")


def _cropped_vehicle(text):
    return any(_CROPPED.search(c) and _VEHICLE.search(c) for c in re.split(CLAUSES, text))


def _has_whole_vehicle(text):
    # Mere mention of a load ("装了整车货") is not a framing instruction.
    return not _cropped_vehicle(text) and any(
        _WHOLE.search(c) and _VIEW.search(c) and not _NEGATED.search(c)
        for c in re.split(CLAUSES, text)
    )


def _occludes_zone(text, label):
    for clause in re.split(CLAUSES, text):
        match = _OCCLUSION.search(clause)
        if match and label in clause and not _NEGATED.search(clause[:match.start()]):
            return True
    return False


def _zone(label, region):
    return next((i for i, pattern in enumerate(_ZONES)
                 if pattern.search(label) or pattern.search(region)), None)


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0
    return n if 0 < n < float("inf") else 0


def _pair(text, layouts):
    # Realized physical contact, with the agent and patient anchored in the
    # same clause. No inference from a gesture, intention or a pronoun alone.
    tokens = "|".join(re.escape(name) for name in sorted(layouts, key=len, reverse=True))
    if not tokens:
        return
    for clause in re.split(CLAUSES, text):
        if _NEGATED.search(clause):
            continue
        passive = re.search(rf"(?P<target>{tokens})\s*被\s*(?P<actor>{tokens}).{{0,6}}?{_CONTACT}", clause)
        active = re.search(
            rf"(?P<actor>{tokens})\s*(?:把|将)\s*(?P<target>{tokens}).{{0,6}}?{_CONTACT}"
            rf"|(?P<direct>{tokens})\s*{_CONTACT}\s*(?P<object>{tokens})", clause)
        match = passive or active
        if match:
            hits = match.groupdict()
            actor = hits["actor"] or hits.get("direct")
            target = hits["target"] or hits.get("object")
            if actor != target:
                yield actor, target


def registered_vehicle_asset(registered, scene_objects):
    """A space's registered scene object, or None for non-vehicle spaces."""
    asset_id = registered.get("scene_object") or registered.get("name") or ""
    obj = scene_objects.get(asset_id) if isinstance(asset_id, str) else None
    obj = obj if isinstance(obj, dict) else {}
    category = str(obj.get("category") or "").strip()
    # A declared category outranks descriptive names (e.g. 车站 is a location).
    if category:
        return obj if _VEHICLE.search(category) else None
    names = "%s %s" % (asset_id, registered.get("name") or "")
    return obj if _VEHICLE.search(names) else None


def staging_findings(shot, frame_text, coverage, assets, layout, spaces, scene_objects):
    """Yield (code, frame, entity, field, message) for one v1 shot."""
    fixed = str(shot.get("camera_movement") or "").strip().lower() in _FIXED
    prompt = str(shot.get("prompt") or "")
    bridge = str(shot.get("context_bridge") or "")
    moving = str(shot.get("motion_desc") or "")
    scale = shot_scale_evidence(shot)
    wide_request = _has_whole_vehicle(frame_text["ff"]) or _has_whole_vehicle(prompt)
    visible = {fid: {n: (entry["space"], entry["region"]) for n, entry in rows.items()}
               for fid, rows in layout.items()}
    used_vehicles = {}
    used_spaces = {place[0] for at in visible.values() for place in at.values()}
    used_spaces.update(a for at in assets.values() for a in at if isinstance(a, str))
    for space_id in sorted(used_spaces & spaces.keys()):
        registered = spaces[space_id]
        obj = registered_vehicle_asset(registered, scene_objects)
        if obj is None:
            continue
        regions = registered.get("regions")
        labels = {r["id"]: str(r.get("name") or r["id"]) for r in regions
                  if isinstance(r, dict) and isinstance(r.get("id"), str)} if isinstance(regions, list) else {}
        used_vehicles[space_id] = (obj, labels)
    for fid, text in frame_text.items():
        cov = coverage[fid]
        space_id = cov.get("space_id")
        if (not isinstance(space_id, str) or space_id not in used_vehicles
                or len(({p[0] for p in visible[fid].values()} | {
                    a for a in assets[fid] if isinstance(a, str)
                }) & used_vehicles.keys()) != 1
                or not (space_id in assets[fid] or any(p[0] == space_id for p in visible[fid].values()))):
            continue
        _, labels = used_vehicles[space_id]
        mode = cov.get("coverage")
        inc = cov.get("included_regions")
        exc = cov.get("excluded_regions")
        covered = {rid for rid in inc if isinstance(rid, str)} if isinstance(inc, list) else set()
        end_zones = {_zone(labels[rid], rid) for rid in covered if rid in labels}
        # The image wide template demands a whole asset. Both registered ends
        # explicitly covered make a missing midsection contradictory even
        # when prose does not repeat "整船入画". One end behind reeds is legal.
        wide_both_ends = scale == "wide" and {0, 2} <= end_zones
        if not (_has_whole_vehicle(text) or not _cropped_vehicle(text)
                and (fixed and wide_request or wide_both_ends)):
            continue
        # A broad zone may have separately registered, more specific subareas.
        covered_labels = set(labels[rid] for rid in covered if rid in labels)
        covered.update(rid for rid, label in labels.items()
                       if label in {"船头", "船尾", "中舱", "车头", "车尾"}
                       and any(child.startswith(label) for child in covered_labels))
        missing = [label for rid, label in labels.items()
                   if not _HIDDEN.search(label)
                   and (isinstance(exc, list) and rid in exc or mode != "full"
                        and not (mode == "partial" and rid in covered))
                   and not (_occludes_zone(text, label)
                            or fixed and _occludes_zone(frame_text["ff"], label))]
        if missing:
            yield ("world_vehicle_coverage_conflict", fid, space_id, f"frame_coverage.{fid}",
                   "画面明确要求完整载具，但覆盖漏掉了可见区域：%s。校正覆盖并补齐该区域的持续道具和在场人物，或明确真实裁切/遮挡。"
                   % "、".join(missing))

    if used_vehicles and scale and scale != "wide" and (_has_whole_vehicle(frame_text["ff"])
            or _ESTABLISH.search(bridge)) and not _SCALE_CHANGE.search(frame_text["ff"] + moving + bridge):
        yield ("world_establishing_scale_conflict", "ff", "景别", "shot_scale",
               "首帧要用全景建立空间或展示完整载具，但生效景别模板要求近取；对齐构图合同，或明确先近后远的机位轨迹。")

    if len(used_vehicles) == 1:
        space_id, (obj, _) = next(iter(used_vehicles.items()))
        for match in _DIMENSION.finditer(prompt):
            before = _SIZE_BOUNDARY.split(prompt[:match.start()])[-1]
            if _SIZE_NEGATED.search(before):
                continue
            if ("车" in match["kind"]) != ("车" in str(obj.get("category") or "")):
                continue
            changed = [(field, match[field], obj.get(f"{field}_m")) for field in ("length", "width")
                       if _number(match[field]) and _number(obj.get(f"{field}_m"))
                       and abs(_number(match[field]) - _number(obj.get(f"{field}_m"))) > 0.05]
            if changed:
                yield ("world_vehicle_dimensions_conflict", "", space_id, "prompt",
                       "镜头元素尺寸与同一登记载具不符（%s）；引用资产尺寸，不在每镜另写一套。"
                       % "、".join(f"{'长' if f == 'length' else '宽'} {local}m ≠ {canonical}m"
                                    for f, local, canonical in changed))
                break

    # Opposite ends of a measured, three-zone vehicle, unchanged throughout the
    # known timeline. An intervening real frame staging the approach suffices.
    for actor, target in sorted(set(_pair(frame_text["lf"], visible["lf"]))):
        space_id, _ = visible["lf"][actor]
        obj, regions = used_vehicles.get(space_id, ({}, {}))
        if _number(obj.get("length_m")) < 3 or not any(
            _zone(label, rid) == 1 for rid, label in regions.items()
        ):
            continue
        sides = tuple(_zone(regions.get(visible["lf"][n][1], ""), visible["lf"][n][1])
                      for n in (actor, target))
        if set(sides) != {0, 2}:
            continue
        anchored = True
        for at in visible.values():
            positions = (at.get(actor), at.get(target))
            if (any(not pos or pos[0] != space_id or pos[1] not in regions for pos in positions)
                    or tuple(_zone(regions[pos[1]], pos[1]) for pos in positions) != sides):
                anchored = False
                break
        if anchored:
            yield ("world_contact_out_of_reach", "lf", f"{actor}→{target}", "frame_layouts",
                   "确认接触的两人各帧仍在同一载具的相反端，中间有独立区域；补可见的靠近与空间转移，保留原动作，不靠缩小载具完成。")


    # An explicit look at a landmark cannot be implemented by an unchanged
    # actor-to-actor gaze in the same frame. Unknown or synonymous landmarks
    # are not rejected, and static frames without a named action remain legal.
    for fid, text in frame_text.items():
        rows = layout[fid]
        for clause in re.split(CLAUSES, text):
            actor, owned = leading_named_span(clause, list(rows))
            look = _LOOK.search(owned)
            if not actor or not look or _NEGATED.search(owned[:look.end()]):
                continue
            target = clause.strip()[look.end():].strip()
            gaze = rows[actor]["gaze"]
            if (not _LANDMARK.match(target) or gaze not in rows or gaze == actor
                    or any(name in target for name in rows)
                    or rows[actor]["space"] not in used_vehicles
                    or rows[gaze]["space"] != rows[actor]["space"]):
                continue
            yield ("world_frame_gaze_conflict", fid, actor, f"frame_layouts.{fid}",
                   f"帧描述要求{actor}看向环境中的『{target}』，布局却仍盯着{gaze}；同步本帧目光，不照搬前一帧。")

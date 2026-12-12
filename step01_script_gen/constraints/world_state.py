"""Deterministic, read-only Step01 continuity replay.

Reuse spatial_contract's space/region IDs and presence/coverage. Omission
never means departure; only an explicit absent state or a justified reset
ends the carry. Uncertain legacy prose does not create authoritative events.
"""
from __future__ import annotations

import re

from shared.frame_world_projection import frame_hair_override, persistent_injury_state
from shared.spatial_contract import frame_entries_of, is_v1
from step01_script_gen.constraints.staging import registered_vehicle_asset, staging_findings
from step01_script_gen.weapon_states import asserted_marker

PROP_STATES = frozenset({"held", "placed", "lost", "altered"})
GENERATION_CONTRACT = """
【跨镜空间与持久状态】同一载具实例出现在多镜时，必须输出 spatial_contract={"version":1,"spaces":[...]}，
为每个实例登记稳定 id、name、regions；support.id 引用该 id，support.region_id 对应所在区域。
相关帧必须逐帧写 frame_coverage、frame_assets、frame_prop_states；确实没有入画资产或持久道具才写空数组，
不能省字段；无法确定取景时 coverage 写 unknown，不能把画外当作离场。连续空间用 spatial_continuity 指向前序；
只有明确跳时/转场才用 reset 并写依据。普通空间切换不重置人物已发生的外貌改变、伤势或遗失记录；
明确回到过去的镜头写明是闪回/倒叙，回到当前时间线时明确注明。人物在场不等于出镜：可见为 present/on_screen=true；
遮挡或画外为 present/on_screen=false 并填 visibility_reason（occluded 另填遮挡物和位置）；
明确离场才标 absent 并记录转移。不把没动作的人写成离场。frame_coverage 记录实际覆盖区域。
frame_assets 的 ff/lf/kfs 分别登记各帧实拍到的空间实例 id，空载具同样登记；
未到场的资产不提前写入。frame_prop_states 分帧记录关键道具 id；state 只能是 held、placed、lost、altered。佩戴用 placed 加持有人及佩戴位置；嵌入或破损用 altered 加外观，不自造 worn/embedded 等状态。
写明谁持有或放在哪一空间/区域，失物重现需写明确拾回/替换事件。角色放下、交接或失去关键道具，
声明具体事件与终态，不能省略一条布局记录就视为释放；仍是手持的道具不能停在持有人已离开的区域。
小舟/马车等载具的尺寸以 scene_objects 登记为准，禁止在每镜写另一套尺寸。全景建立镜与景别标签必须一致；
明确拍到载具全貌或前后两端时，取景须覆盖可见的中段并承接其中的道具；局部裁剪/真实遮挡写清是哪一区和原因。
需要触碰、搀扶等近身动作时，不能让人物始终留在相反区域；在动作发生前用关键帧的位置和 spatial_transitions 写明靠近。
同一载具的承载面、船头/中舱/尾部或座舱分区须跨镜一致；镜头局部裁切时不要为省事把必要反应角色
排出画面，动作受影响的角色可只见局部或由紧邻反应镜承载。没有证据不编造事件。
**每条 frame_layouts 人物都须填 presence：可见 on_screen=true 时写 present 并填本帧 support；
仍在场但裁切/遮挡写 present + on_screen=false + visibility_reason，确实离开才写 absent。
coverage 只认 full/partial/unknown；远景 wide 属于景别，不是覆盖类型。不把前镜/中间帧的人塞进画外。
仍在可见范围的 placed 道具必须逐帧续记原 id、位置与状态，只有明确转移、遗失或出画才停止续记。
仅写根级 spatial_contract 不算完成**：重复出现的载具在每个相关镜头都要有下列镜级字段，
和 frame_layouts 并列，不写进 prompt 字符串。以下是假设只有一个关键帧、仅尾帧放下物件的结构示例；
请换成实际的镜号、空间/区域 id、持有人和动作，不能照抄示例事实：
{"spatial_continuity":{"mode":"continuous","prev_shot":1},
 "frame_coverage":{"ff":{"coverage":"partial","space_id":"v1","included_regions":["a"]},
                   "lf":{"coverage":"partial","space_id":"v1","included_regions":["a"]},
                   "kfs":[{"coverage":"partial","space_id":"v1","included_regions":["a"]}]},
 "frame_assets":{"ff":["v1"],"lf":["v1"],"kfs":[["v1"]]},
 "frame_prop_states":{"ff":[{"id":"p1","state":"held","holder":"甲","space_id":"v1","region_id":"a"}],
                      "lf":[{"id":"p1","state":"placed","space_id":"v1","region_id":"a","event":"甲将它放在原位"}],
                      "kfs":[[{"id":"p1","state":"held","holder":"甲","space_id":"v1","region_id":"a"}]]},
 "spatial_transitions":[]}
交稿前逐镜逐帧核对：三个分帧字段的 ff、lf、kfs 均在；三个 kfs 都与 keyframes 等长、同序；
不是把全镜压成一份清单。没有空间转移可写 spatial_transitions=[]；有则按实写人物、from/to、start/end 与 event。
""".strip()

_STANDING = re.compile(r"站起|站立|直起身")
_KNEELING = re.compile(r"半跪|跪坐|跪地|屈膝下跪|跪着")
_VEHICLE_SUPPORT_KINDS = ("船", "舟", "车", "轿", "筏", "辇", "载具")
_POSE_EXCEPTION = re.compile(r"并未|没有|不曾|未能|尚未|再次|重新|又|回忆|倒叙|回放")


def _obj(value):
    return value if isinstance(value, dict) else {}


def _seq(value):
    return value if isinstance(value, list) else []


def _s(value):
    return value.strip() if isinstance(value, str) else ""


def _at(shot, field, fid):
    table = _obj(shot.get(field))
    if not fid.startswith("kf"):
        return table.get(fid)
    entries = _seq(table.get("kfs"))
    index = int(fid[2:])
    return entries[index] if index < len(entries) else None


def _space(entry):
    support = _obj(entry.get("support"))
    return _s(support.get("id")), _s(support.get("region_id"))


def _covered(cov, space, region, register):
    if not space or space not in register or _s(cov.get("space_id")) != space:
        return False
    if region and region in _seq(cov.get("excluded_regions")):
        return False
    return cov.get("coverage") == "full" or (
        cov.get("coverage") == "partial" and bool(region)
        and region in _seq(cov.get("included_regions"))
    )


def _registrations(script):
    return {_s(row.get("id")) for row in _seq(_obj(script.get("spatial_contract")).get("spaces"))
            if isinstance(row, dict) and _s(row.get("id"))}


def _declared_names(script):
    aliases = {}
    for row in _seq(script.get("characters")):
        if not isinstance(row, dict):
            continue
        name = _s(row.get("name")) or _s(row.get("identifier"))
        if not name:
            continue
        for label in {name, *(_s(a) for a in _seq(row.get("aliases")))} - {""}:
            if len(label) >= 2:
                aliases.setdefault(label, set()).add(name)
    return {label: next(iter(owners)) for label, owners in aliases.items() if len(owners) == 1}


def _explicitly_visible(desc, aliases):
    """Narrow named visible-actor or explicitly handled/covered actor evidence."""
    for text in re.split(r"[。；，、！？;\n]", desc):
        if re.search(r"画外音|位于画外|在画外|不入镜|未入画|无人出镜|未曾", text):
            continue
        for alias, name in aliases.items():
            token = re.escape(alias)
            if re.match(rf"^\s*{token}(?:仰卧|站在|跪在|坐在|躺在|立于)", text) or re.search(
                rf"(?:把|将)[^，。；]{{0,15}}{token}(?:扶|搀|抬|托|抱)", text
            ):
                yield name


def _view(entry):
    if entry.get("presence") == "absent":
        return "departed"
    if entry.get("on_screen") is True:
        return "on_screen"
    if entry.get("visibility_reason") == "occluded":
        return "occluded"
    if entry.get("visibility_reason") == "outside_frame":
        return "off_screen"
    return "unknown"


def _pose(entry):
    text = _s(entry.get("pose"))
    if _POSE_EXCEPTION.search(text):
        return ""
    stand, kneel = bool(_STANDING.search(text)), bool(_KNEELING.search(text))
    return "standing" if stand and not kneel else "kneeling" if kneel and not stand else ""


_REWIND = re.compile(r"闪回|倒叙|回到过去|回到事发前|回忆中的|flashback|rewind", re.I)
_PRESENT = re.compile(r"回到现在|回到现实|回到当下|切回现实|切回当下|回到当前时间线|回忆结束|闪回结束|结束闪回|结束回忆|return to present", re.I)
_RESTYLED = re.compile(r"(?:重新|再次)(?:梳|挽|盘|束|扎|绾)[^，。；]{0,8}(?:发|髻|辫)")
_RECOVERED = re.compile(r"找回|寻回|拾回|捡回|拾获|拾起|捡起|捞回|捞起|取回|拿回|领回|取来.{0,4}新的|补买|换上|换成|购入新的|替换|归还|重新获得|reacquir|retriev|replac", re.I)


def prop_recovery_event(value):
    for clause in re.split(r"[。；，！？;,.]", _s(value)):
        for match in _RECOVERED.finditer(clause):
            if not re.search(r"未能|没有|尚未|未|没|不曾|无法|不能|未曾|不再|计划|准备|想要|打算|尝试|试图|设法|不许|禁止",
                             clause[max(0, match.start() - 8):match.start()]):
                return True
    return False


_WORN = re.compile(r"(?:佩戴|戴于|佩于|插在|簪在)(?:其|角色的)?(?:发髻|头上|头发|发间|发上)(?:上|中)?")


def _person_appearance(layout, aliases, appearance):
    """Appearance/injury only; no reuse of pose, emotion or location."""
    for name, row in layout.items():
        if row.get("presence") == "absent":
            continue
        facts = [s for s in _seq(row.get("states")) if isinstance(s, str)]
        hair = frame_hair_override(facts)
        injuries = list(dict.fromkeys(x for s in facts if (x := persistent_injury_state(s))))
        if not (hair or injuries or any(_RESTYLED.search(s) for s in facts)):
            continue
        ident = aliases.get(name, name)
        data = dict(appearance.get(ident) or {})
        if hair:
            data["hair"] = hair
        elif any(_RESTYLED.search(s) and not re.search(r"未|没|尚未|并非", s) for s in facts):
            data.pop("hair", None)
        if injuries:
            data["injuries"] = list(dict.fromkeys((*data.get("injuries", ()), *injuries)))
        if data:
            appearance[ident] = data
        else:
            appearance.pop(ident, None)


def temporal_reset_transition(edge):
    """Explicit temporal boundary, separate from an ordinary scene reset."""
    edge = _obj(edge)
    basis = _s(edge.get("basis"))
    if edge.get("mode") != "reset" or not basis:
        return ""
    for label, marker in (("present", _PRESENT), ("rewind", _REWIND)):
        if any(not re.search(r"不(?:是|做|会)?|未|无|非|没有|避免", basis[max(0, m.start() - 4):m.start()])
               for m in marker.finditer(basis)):
            return label
    return ""


def present_timeline_shot_positions(shots):
    """Zero-based shot positions that may contribute to the present handoff."""
    historical = False
    for position, shot in enumerate(shots):
        boundary = temporal_reset_transition(_obj(shot).get("spatial_continuity"))
        if boundary:
            historical = boundary == "rewind"
        if not historical:
            yield position



_GRIP_ACTION = r"(?:抓紧|紧抓|抓住|抓着|攥住|攥紧|拉住|揪住|拽住|扣住)"
_GRIP_PART = r"(?:头发|长发|衣袖|袖口|衣襟|手腕|胳膊|手臂)"
_GRIP_END = ("松手", "放手", "抽回手", "松开", "放开", "抽出", "挣脱", "甩开")
_CUT_TIME = re.compile(r"片刻后|过了一会儿|转眼已|半晌后|一炷香后|一会儿后|许久后|随后过了")


def _unresolved_contact_cut(previous, shot, current_names):
    # Absence of grip evidence warrants review, not a hard conclusion that
    # contact broke. Require a previously asserted owner, recipient and part.
    previous_names = {row["name"] for row in _seq(_at(previous, "frame_layouts", "lf"))
                      if isinstance(row, dict) and _s(row.get("name")) and _view(row) == "on_screen"}
    names = sorted(previous_names & current_names, key=lambda name: (-len(name), name))
    if len(names) < 2:
        return
    current = [_s(shot.get(k)) for k in ("ff_desc", "context_bridge", "motion_desc")]
    if any(_CUT_TIME.search(text) for text in current[:2]):
        return
    tokens = "|".join(re.escape(n) for n in names)
    grip = re.compile(rf"^(?P<actor>{tokens})(?P<body>[^，。；]{{0,10}}?){_GRIP_ACTION}"
                      rf"\s*(?P<target>{tokens})(?:的)?(?P<part>{_GRIP_PART})")
    for clause in re.split(r"[，。；！？]", _s(previous.get("lf_desc"))):
        m = grip.match(clause.strip())
        if not m or m["actor"] == m["target"] or re.search(r"未|没|不|想|准备|差点", m["body"]):
            continue
        actor, target, part = m["actor"], m["target"], m["part"]
        parts = ("头发", "长发") if part in ("头发", "长发") else (part,)
        sentences = re.split(r"[，。；！？]", "。".join(current))
        released = any(asserted_marker(c, _GRIP_END) and (
            c.strip().startswith(actor) and not any(
                n in c for n in names if n not in (actor, target)
            )
            or target in c and any(p in c for p in parts)
        ) for c in sentences)
        retained = any(found and (found["actor"], found["target"]) == (actor, target)
                       and found["part"] in parts
                       for c in re.split(r"[，。；！？]", current[0]) if (found := grip.match(c.strip())))
        if not (released or retained):
            yield actor, target, part

def replay_world_state(script: dict) -> dict:
    """Replay all linked shots; return JSON-serializable snapshots/findings.

    The temporal join is an explicit predecessor; carry is not inferred from
    an editorial cut or a similar place name. On legacy shots, report only
    advisory posture observations, never new hard present/absent assumptions.
    """
    script = _obj(script)
    typed = is_v1(script)
    spaces = {_s(row.get("id")): row for row in
              _seq(_obj(script.get("spatial_contract")).get("spaces"))
              if isinstance(row, dict) and _s(row.get("id"))}
    register = set(spaces)
    objects = _obj(script.get("scene_objects"))
    aliases = _declared_names(script)
    shots, findings = {}, []
    previous = {}
    appearance, lost, worn = {}, {}, {}
    present_timeline = None
    timeline, lanes = 0, {}
    for order, shot in enumerate(_seq(script.get("shots")), 1):
        if not isinstance(shot, dict):
            continue
        sid = shot.get("index", order)
        if not isinstance(sid, (str, int)) or isinstance(sid, bool):
            continue
        edge = _obj(shot.get("spatial_continuity"))
        linked = typed and edge.get("mode") == "continuous"
        prior_id = edge.get("prev_shot")
        prior = (shots.get(str(prior_id), {}).get("lf", {})
                 if linked and isinstance(prior_id, int) and not isinstance(prior_id, bool) else {})
        scene = (_s(shot.get("scene")), _s(shot.get("location")))
        frame_ids = ["ff", *(f"kf{i}" for i, _ in enumerate(_seq(shot.get("keyframes")))), "lf"]
        if typed:
            staging = staging_findings(
                shot,
                {fid: _s(_obj(_seq(shot.get("keyframes"))[int(fid[2:])]).get("desc"))
                 if fid.startswith("kf") else _s(shot.get(f"{fid}_desc")) for fid in frame_ids},
                {fid: _obj(_at(shot, "frame_coverage", fid)) for fid in frame_ids},
                {fid: _seq(_at(shot, "frame_assets", fid)) for fid in frame_ids},
                {fid: {_s(row.get("name")): {
                    "space": _space(row)[0], "region": _space(row)[1],
                    "gaze": _s(row.get("gaze_target")),
                }
                       for row in _seq(_at(shot, "frame_layouts", fid))
                       if isinstance(row, dict) and _view(row) == "on_screen" and _s(row.get("name"))}
                 for fid in frame_ids},
                spaces, objects,
            )
            for code, fid, entity, path, reason in staging:
                findings.append({"code": code, "severity": "hard",
                                 "message": f"镜 {sid}/{fid or 'shot'}：{reason}",
                                 "shot_id": sid, "frame_id": fid, "entity_id": entity,
                                 "field_path": path, "repairable": True})
        space_ids = {
            _space(row)[0] for fid in frame_ids
            for row in _seq(_at(shot, "frame_layouts", fid))
            if isinstance(row, dict)
        } | {
            _s(_obj(_at(shot, "frame_coverage", fid)).get("space_id")) for fid in frame_ids
        } | {_s(a) for fid in frame_ids for a in _seq(_at(shot, "frame_assets", fid))}
        space_ids &= register
        # Dropping an edge must not silently clear a known shared vehicle.
        link_missing = (typed and not edge and any(scene) and scene == previous.get("scene")
                        and bool(space_ids & previous.get("spaces", set())))
        if link_missing:
            prior = previous["lf"]
        reset = (typed and edge.get("mode") == "reset" and bool(_s(edge.get("basis"))))
        temporal = temporal_reset_transition(edge) if reset else ""
        if temporal == "present":
            if present_timeline is not None:
                appearance, lost, worn = present_timeline
                present_timeline = None
                timeline = 0
        elif temporal == "rewind":
            if present_timeline is None:
                present_timeline = (appearance, lost, worn)
            appearance, lost, worn = {}, {}, {}
            timeline = order
        if linked and lanes.get(str(prior_id)) != timeline:
            prior = {}
        lanes[str(sid)] = timeline
        people = dict(prior.get("people", {}))
        inherited_props = prior.get("props", {})
        props = {pid: row for pid, row in inherited_props.items() if row.get("state") != "lost"}
        # Loss is a chronological fact, not occupancy. The chronological lane
        # overrides a stale linked spatial predecessor and never carries geography.
        props.update(lost)
        shots[str(sid)] = frames = {}
        same_legacy_scene = (not typed and any(scene) and scene == previous.get("scene"))
        prev_poses = prior.get("poses", {}) if linked else (
            previous.get("poses", {}) if same_legacy_scene else {})
        for fid in frame_ids:
            layout = {row["name"].strip(): row for row in _seq(_at(shot, "frame_layouts", fid))
                      if isinstance(row, dict) and _s(row.get("name"))}
            coverage = _obj(_at(shot, "frame_coverage", fid))
            poses = {name: _pose(row) for name, row in layout.items()
                     if row.get("on_screen") is True}
            shot_context = " ".join(_s(shot.get(k)) for k in ("ff_desc", "context_bridge"))

            def add(code, entity, path, reason, *, advisory=False):
                findings.append({
                    "code": code, "severity": "advisory" if advisory else "hard",
                    "message": f"镜 {sid}/{fid}：{entity} {reason}",
                    "shot_id": sid, "frame_id": fid, "entity_id": entity,
                    "field_path": path, "repairable": not advisory,
                })

            if fid == "ff" and linked and previous and prior_id == previous.get("index"):
                names_in_frame = {n for n, row in layout.items() if _view(row) == "on_screen"}
                for actor, target, part in _unresolved_contact_cut(previous["source"], shot, names_in_frame):
                    add("world_contact_carry_unresolved", f"{actor}→{target}", "ff_desc",
                        f"上一镜尾帧明确抓着对方的{part}；核对本镜是否仍抓着，或写明对应人物何时松开",
                        advisory=True)
            if fid == "ff" and link_missing:
                add("world_continuity_link_missing", "空间状态", "spatial_continuity",
                    "同一场景继续拍已登记空间，但未声明前序或有依据的 reset")

            if fid == "ff" and not reset and not _POSE_EXCEPTION.search(shot_context):
                for name in sorted(poses):
                    if poses[name] == "kneeling" and prev_poses.get(name) == "standing":
                        add("world_pose_rewind", name, "frame_layouts.ff",
                            "由前镜尾帧站姿回到跪姿，未注明再次跪下", advisory=not linked)

            desc = _s(shot.get(f"{fid}_desc")) if fid in ("ff", "lf") else ""
            for name in sorted(set(_explicitly_visible(desc, aliases))):
                if _view(layout.get(name, {})) not in ("on_screen", "occluded"):
                    add("world_described_person_missing", name, f"frame_layouts.{fid}",
                        "帧描述明确入画或被扶/抬，但布局没有可见或遮挡记录",
                        advisory=not typed)

            if typed:
                _person_appearance(layout, aliases, appearance)
                for name, (space, region) in sorted(people.items()):
                    if name not in layout and _covered(coverage, space, region, register):
                        add("world_visible_person_missing", name, f"frame_layouts.{fid}",
                            f"仍在 {space}/{region}，本帧拍到该区域但没有布局或遮挡记录")
                for name, row in sorted(layout.items()):
                    if row.get("presence") == "present":
                        space, region = _space(row)
                        if space in register:
                            people[name] = (space, region)
                    elif row.get("presence") == "absent" and name in people:
                        space, region = people[name]
                        origin = f"{space}:{region}" if region else space
                        event = any(
                            isinstance(t, dict) and t.get("name") == name and t.get("end") == fid
                            and t.get("to") == "absent" and t.get("from") == origin
                            and bool(_s(t.get("event")))
                            for t in _seq(shot.get("spatial_transitions"))
                        )
                        if event:
                            people.pop(name, None)
                        else:
                            add("world_departure_unverified", name, "spatial_transitions",
                                "直接标为离场但缺少同一实例的离场转移，保留上一已知在场状态")
                    if _view(row) == "off_screen" and _covered(coverage, *_space(row), register):
                        add("world_offscreen_inside_coverage", name, f"frame_layouts.{fid}",
                            "所处区域明确入镜，但角色被标为画外；若遮挡，注明遮挡物和位置")
                    # unknown does not erase a previously known location.
                visible_props = {}
                for row in _seq(_at(shot, "frame_prop_states", fid)):
                    if not isinstance(row, dict):
                        continue
                    pid = _s(row.get("id"))
                    state = _s(row.get("state"))
                    if not pid or state not in PROP_STATES:
                        continue
                    path = f"frame_prop_states.{fid}"
                    if pid in visible_props:
                        add("world_prop_duplicate", pid, path, "同一实例在本帧有两条状态记录")
                        continue
                    data = {k: _s(row.get(k)) for k in ("holder", "space_id", "region_id", "appearance")}
                    data["state"] = state
                    if state == "held" and any(asserted_marker(clause, ("脱手", "离手", "掉落", "坠地"))
                                                for clause in re.split(r"[，。；！？]", data["appearance"])):
                        add("world_held_prop_release_conflict", pid, path,
                            "本帧仍标手持，但外观已发生脱手/落地，须对齐动作阶段；不能把尾帧终态抄回首帧")
                    if state == "held" and not data["holder"]:
                        add("world_prop_holder_missing", pid, path, "手持状态缺少持有人")
                    if state == "placed" and data["space_id"] not in register:
                        add("world_prop_space_unknown", pid, path, "放置状态缺少登记的空间实例")
                    if pid in lost and state != "lost" and not prop_recovery_event(row.get("event")):
                        add("world_lost_prop_reappeared", pid, path, "上一已知状态为遗失，本帧恢复却缺拾回或替换事件")
                        continue
                    holder = aliases.get(data["holder"], data["holder"])
                    if state == "lost":
                        # Only a typed prior placement that indicated wearing (or
                        # an established lost record) binds an accessory to its wearer.
                        owner = worn.pop(pid, "") or lost.get(pid, {}).get("worn_by", "")
                        if owner:
                            data["worn_by"] = owner
                        lost[pid] = {**data, "holder": "", "space_id": "", "region_id": ""}
                    else:
                        lost.pop(pid, None)
                        if holder and _WORN.fullmatch(data["appearance"]):
                            worn[pid] = holder
                        elif not (state == "altered" and holder == worn.get(pid)):
                            worn.pop(pid, None)
                    visible_props[pid] = data
                for pid, prop in sorted(props.items()):
                    if pid not in visible_props and prop["state"] == "placed" and _covered(
                        coverage, prop["space_id"], prop["region_id"], register
                    ):
                        add("world_placed_prop_missing", pid, f"frame_prop_states.{fid}",
                            "仍在本帧取景覆盖的区域，但未记录保留或变化")
                props.update(visible_props)
            assets = sorted({_s(x) for x in _seq(_at(shot, "frame_assets", fid)) if _s(x)})
            if typed:
                for asset in assets:
                    if asset not in register:
                        add("world_asset_unknown", asset, f"frame_assets.{fid}", "未登记空间实例")
            frames[fid] = {
                "people": dict(people), "props": dict(props), "assets": assets, "poses": poses,
                **({"persistent_appearance": dict(appearance)} if appearance else {}),
                "visibility": {name: _view(row) for name, row in sorted(layout.items())},
            }
        previous = {"index": sid, "source": shot, "scene": scene, "poses": frames["lf"]["poses"],
                    "spaces": space_ids, "lf": frames["lf"]}
    return {"typed": typed, "shots": shots, "findings": findings}


def _recurring_vehicle_frames(script):
    """Collect repeated IDs from registered frame assets, coverage and support."""
    script = _obj(script)
    objects = _obj(script.get("scene_objects"))
    registry = _seq(_obj(script.get("spatial_contract")).get("spaces"))
    registered_vehicles = {
        _s(row.get("id")) for row in registry
        if isinstance(row, dict) and _s(row.get("id"))
        and registered_vehicle_asset(row, objects) is not None
    }
    frames: dict = {}
    shot_ids_by_space: dict = {}
    for shot in _seq(script.get("shots")):
        sid = _obj(shot).get("index")
        if type(sid) is not int:
            continue
        layouts = dict(frame_entries_of(shot))
        kf_count = max(
            len(_seq(shot.get("keyframes"))),
            *(len(_seq(_obj(shot.get(field)).get("kfs")))
              for field in ("frame_layouts", "frame_assets", "frame_coverage")),
        )
        for fid in ("ff", *(f"kf{i}" for i in range(kf_count)), "lf"):
            ids = {_s(asset) for asset in _seq(_at(shot, "frame_assets", fid))}
            cov = _obj(_at(shot, "frame_coverage", fid))
            if cov.get("coverage") in ("full", "partial"):
                ids.add(_s(cov.get("space_id")))
            vehicles = ids & registered_vehicles
            for row in layouts.get(fid, []):
                row = _obj(row)
                if row.get("presence") == "absent":
                    continue
                support = _obj(row.get("support"))
                space = _s(support.get("id"))
                if space and (space in registered_vehicles
                              or any(k in _s(support.get("kind")) for k in _VEHICLE_SUPPORT_KINDS)):
                    vehicles.add(space)
            if vehicles:
                frames[sid, fid] = vehicles
                for space in vehicles:
                    shot_ids_by_space.setdefault(space, set()).add(sid)
    recurring = {space for space, shot_ids in shot_ids_by_space.items() if len(shot_ids) >= 2}
    return {key: ids & recurring for key, ids in frames.items() if ids & recurring}


def _linked_predecessors(shots, sid):
    """Walk the explicit chain; a reset or malformed pointer breaks the carry."""
    while (edge := _obj(shots.get(sid, {}).get("spatial_continuity"))).get("mode") == "continuous":
        prev = edge.get("prev_shot")
        if type(prev) is not int or prev >= sid or prev not in shots:
            break
        yield prev
        sid = prev


def requires_generated_world_state(script: dict) -> bool:
    """Only fresh candidates with evidence of a recurring vehicle need this opt-in."""
    return bool(_recurring_vehicle_frames(script))


def generated_world_state_findings(script: dict) -> list[dict]:
    """Fresh-entry admission: an explicit contract must make the replay applicable.

    Scope is frozen by the caller from the generated candidate. Do not call
    this gate for legacy read-only consumption. Do not infer missing events,
    or require a role, asset or prop to be visible just because it is present.
    """
    frames = _recurring_vehicle_frames(script)
    findings: list[dict] = []

    def add(code, path, message, *, sid=None, fid=""):
        findings.append({"code": code, "severity": "blocking", "message": message,
                         "field_path": path, "shot_id": sid, "frame_id": fid})

    if not is_v1(script) or not frames:
        add("world_generation_contract_missing", "spatial_contract",
            "新稿有跨镜载具承接证据：须输出 v1 空间登记及相关帧的状态；不能降回旧格式。")
        return findings

    registered = _registrations(script)
    shots = {s["index"]: s for s in _seq(script.get("shots"))
             if isinstance(s, dict) and type(s.get("index")) is int}
    prev_by_space = {}
    checked_edges = set()
    predecessors: dict = {}
    for (sid, fid), spaces in frames.items():
        shot = shots[sid]
        edge = _obj(shot.get("spatial_continuity"))
        reset = edge.get("mode") == "reset" and _s(edge.get("basis"))
        for space in sorted(spaces):
            if (sid, space) in checked_edges:
                continue
            checked_edges.add((sid, space))
            prev = prev_by_space.get(space)
            if prev is not None and not reset:
                if sid not in predecessors:
                    predecessors[sid] = set(_linked_predecessors(shots, sid))
                if prev not in predecessors[sid]:
                    add("world_generation_edge_missing", "spatial_continuity",
                        f"镜 {sid} 再次使用空间 {space}，须承接镜 {prev} 或注明重置依据。", sid=sid)
            prev_by_space[space] = sid

        for space in sorted(spaces - registered):
            add("world_generation_space_missing", "spatial_contract.spaces",
                f"镜 {sid}/{fid} 的载具空间 {space} 未登记。", sid=sid, fid=fid)
        cov = _obj(_at(shot, "frame_coverage", fid))
        mode = cov.get("coverage")
        if mode not in ("full", "partial", "unknown") or (
            mode != "unknown" and _s(cov.get("space_id")) not in registered
        ):
            add("world_generation_coverage_missing", f"frame_coverage.{fid}",
                f"镜 {sid}/{fid} 须显式记录取景覆盖；不能确定时注明 unknown。", sid=sid, fid=fid)
        assets = _at(shot, "frame_assets", fid)
        if (not isinstance(assets, list)
                or any(_s(asset) not in registered for asset in assets)
                or (mode == "full" and _s(cov.get("space_id")) in spaces
                    and _s(cov.get("space_id")) not in assets)):
            add("world_generation_assets_missing", f"frame_assets.{fid}",
                f"镜 {sid}/{fid} 须记录已登记的入画资产（包括完整入画的载具）。", sid=sid, fid=fid)
        props = _at(shot, "frame_prop_states", fid)
        if not isinstance(props, list) or any(
            not _s(_obj(row).get("id")) or _s(_obj(row).get("state")) not in PROP_STATES
            for row in props
        ):
            add("world_generation_props_missing", f"frame_prop_states.{fid}",
                f"镜 {sid}/{fid} 须显式记录已知持续道具，确无才填空数组。", sid=sid, fid=fid)
    return findings


def changed_world_shots(script, baseline) -> set[str]:
    """Compare propagated snapshots, not just the edited descriptions."""
    after, before = (replay_world_state(s)["shots"] for s in (script, baseline))
    return {key for key in set(after) | set(before) if after.get(key) != before.get(key)}

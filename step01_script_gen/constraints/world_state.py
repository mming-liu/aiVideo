"""Deterministic, read-only Step01 continuity replay.

Reuse spatial_contract's space/region IDs and presence/coverage. Omission
never means departure; only a verified departure or a justified reset
ends the carry. Uncertain legacy prose does not create authoritative events.
"""
from __future__ import annotations

from collections import Counter
import re
from typing import NamedTuple

from shared.frame_world_projection import frame_hair_override, persistent_injury_state
from shared.spatial_contract import (
    ABSENT, _check_coverage, _register_spaces, _shot_timeline, _spatial_shots,
    frame_entries_of, is_v1, spatial_contract_findings, verified_spatial_transition_indexes,
)
from step01_script_gen.constraints.staging import is_vehicle_category, registered_vehicle_asset

PROP_STATES = frozenset({"held", "worn", "placed", "lost", "altered"})
GENERATION_CONTRACT = """
【跨镜空间与持久状态】同一载具实例出现在多镜时，必须输出 spatial_contract={"version":1,"spaces":[...]}，
为使用到的载具、区域或承载空间实例登记稳定 id、name、regions。空间 kind 若填写，仅可为 "vehicle" | "area" | "support"。
regions 必须是 [{"id":"zone_1","name":"区域显示名"}] 这样的对象数组，使用 id 而非 region_id 作登记键。
support.id、frame_assets、frame_coverage.space_id、frame_prop_states.space_id 引用已登记的空间实例 id；
support.region_id、included_regions、excluded_regions 与 frame_prop_states.region_id 引用该实例下已登记的分区 id。
不要用区域显示名、空间与区域的拼接串或未登记 id 代替引用。scene_objects 的资产库条目名用于关联分类和尺寸，不是空间实例 id；
载具用资产库类别识别或在空间登记写 kind="vehicle"，不得只把被引用的载具登记成别的空间的分区。
首尾必须表现可见状态差才填写 visual_pair_contract.motion_required=true；
中段发生但两端合法相同、纯画外动作或仅有声音变化不算首尾必须不同。
相关帧必须逐帧写 frame_coverage、frame_assets、frame_prop_states；没有入画资产、没有需要在本帧明记的道具时，分别写空数组，
不能省字段；无法确定取景时 coverage 写 unknown，不能把画外当作离场。不要求逐镜写 spatial_continuity；依据不足时省略，不猜前序。
只有明确跳时/转场才用 reset，并在 basis 写依据。普通空间切换不重置人物已发生的外貌改变、伤势或遗失记录；
明确回到过去的镜头写明是闪回/倒叙，回到当前时间线时明确注明。人物在场不等于出镜：可见为 present/on_screen=true；
遮挡或画外为 present/on_screen=false 并填 visibility_reason（occluded 另填遮挡物和位置）；
明确离场才标 absent，并在画面或动作中交代离场。不把没动作的人写成离场。frame_coverage 记录实际覆盖区域。
frame_assets 的 ff/lf/kfs 分别登记各帧实拍到的空间实例 id，空载具同样登记；
未到场的资产不提前写入。frame_prop_states.id 记录关键道具自身 id，道具登记不替代空间实例登记；state 只能是 held、placed、lost、altered。佩戴用 placed 加持有人及佩戴位置；嵌入或破损用 altered 加外观，不自造 worn/embedded 等状态。
写明谁持有或放在哪一空间/区域，失物重现需写明确拾回/替换事件。角色放下、交接或失去关键道具，
声明具体事件与终态，不能省略一条布局记录就视为释放；仍是手持的道具不能停在持有人已离开的区域。
载具的尺寸以 scene_objects 登记为准，禁止在每镜写另一套尺寸。全景建立镜与景别标签必须一致；
明确拍到载具全貌或前后两端时，取景须覆盖可见的中段并承接其中的道具；局部裁剪/真实遮挡写清是哪一区和原因。
需要触碰、搀扶等近身动作时，不能让人物始终留在相反区域；在动作发生前用关键帧的位置写明靠近。
同一载具的承载面与已登记分区须跨镜一致；镜头局部裁切时不要为省事把必要反应角色
排出画面，动作受影响的角色可只见局部或由紧邻反应镜承载。没有证据不编造事件。
每条 frame_layouts 人物都须填 presence：依赖已登记空间的在场人物要绑定 support；
已明确站在普通独立地面且本帧不依赖登记空间，可用 support={"kind":"ground"}（不填 id/region_id）。不确定的位置不编造支撑；
仍在场但裁切/遮挡写 present + on_screen=false + visibility_reason，确实离开才写 absent。
coverage 只认 full/partial/unknown；远景 wide 属于景别，不是覆盖类型。不把前镜/中间帧的人塞进画外。
coverage 为 "full" 或 "partial" 时必须同时填写已登记的 space_id；
画面不对应任何已登记空间实例或无法确定取景覆盖时，coverage 一律写 "unknown"，不填 space_id。
已有可信来源、同一时空且未变化的无持有人/非穿戴 placed 道具可继承，不必复抄；每帧道具数组槽不得省略。首次放置及持有、转移、遗失、恢复等真实变化必须显式记录。
交稿前逐镜逐帧核对：正片：frame_coverage、frame_assets、frame_prop_states 各有 ff/lf/kfs，三个 kfs 都与 keyframes 等长、同序。
仅有据且准确的承接才写 spatial_continuity，跳时/转场用有据且带 basis 的 reset；spatial_transitions 仅写可核实的真实事件，非整章必填。
仅写根级 spatial_contract 不算完成；hook 不写正片镜级空间字段，不进承接链；禁止 prev_shot: 0。
""".strip()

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


def _director_crop_witness(script, shot, fid, row, coverage):
    """Recognize only the compiled frame-local crop evidence, never a bare flag.

    Native commit compares director_frame_views with source IR; replay also
    checks exact location, coverage, registry label and current frame text.
    A missing or altered witness retains the original contradiction finding.
    """
    digest = script.get("step01_v2_source_sha256")
    if (not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
            or coverage.get("coverage") != "partial"):
        return False
    view = _obj(_at(shot, "director_frame_views", fid))
    scopes = _seq(view.get("scopes"))
    if not scopes or scopes[0] != coverage:
        return False
    matches = [item for item in _seq(view.get("actor_crops"))
               if isinstance(item, dict) and item.get("name") == row.get("name")]
    if len(matches) != 1:
        return False
    crop = matches[0]
    aid = crop.get("actor_id")
    basis = crop.get("basis")
    sid, rid = _space(row)
    if fid.startswith("kf"):
        index = int(fid[2:])
        frames = _seq(shot.get("keyframes"))
        note = _obj(frames[index]).get("desc") if index < len(frames) else None
    else:
        note = shot.get(f"{fid}_desc")
    return (crop.keys() == {"actor_id", "name", "location", "basis"}
            and isinstance(aid, str) and bool(aid.strip())
            and aid not in _seq(view.get("explicit_visible_actor_ids"))
            and crop.get("location") == {"space_id": sid, "region_id": rid}
            and isinstance(basis, str) and len(basis) >= 4 and isinstance(note, str) and basis in note)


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
    from shared.director_timeline import ENTRY, FIELD, RETURN, illustration_phase
    edge = _obj(edge)
    basis = _s(edge.get("basis"))
    if FIELD in edge or basis in (ENTRY, RETURN):
        return {"enter": "illustration", "return": "illustration_return"}.get(illustration_phase(edge), "")
    if edge.get("mode") != "reset" or not basis:
        return ""
    for label, marker in (("present", _PRESENT), ("rewind", _REWIND)):
        if any(not re.search(r"不(?:是|做|会)?|未|无|非|没有|避免", basis[max(0, m.start() - 4):m.start()])
               for m in marker.finditer(basis)):
            return label
    return ""


def present_timeline_shot_positions(shots, *, script=None):
    """Zero-based shot positions that may contribute to the present handoff."""
    from shared.director_timeline import reviewed_illustration_contexts
    # No typed exclusions based only on author-supplied reset prose.
    contexts = reviewed_illustration_contexts(script) if script is not None else {}
    historical = False
    for position, shot in enumerate(shots):
        boundary = temporal_reset_transition(_obj(shot).get("spatial_continuity"))
        if boundary == "illustration" and contexts.get(position + 1) == "enter":
            historical = True
        elif boundary == "illustration_return" and contexts.get(position + 1) == "return":
            historical = False
        elif boundary in ("rewind", "present"):
            historical = boundary == "rewind"
        if not historical:
            yield position



WORLD_SOURCE_CODES = frozenset({
    "world_visible_person_missing", "world_placed_prop_missing", "world_departure_unverified",
})


class _Source(NamedTuple):
    first: str = ""
    last: str = ""
    inherited_since: str = ""
    unverified_since: str = ""


class _WorldSourceTrace:
    """Optional evidence only; read the same accepted declarations as the replay."""

    def __init__(self, records):
        self.targets = {(str(r.get("shot_id")), r.get("frame_id"), r.get("code"), r.get("entity_id"))
                        for r in records}
        self.tails = {}
        self.groups = {}

    def observe(self, sid, fid, code, entity, position, evidence):
        if (str(sid), fid, code, entity) not in self.targets:
            return
        kind = "道具" if code == "world_placed_prop_missing" else "人物"
        row = self.groups.setdefault((kind, entity, position, evidence), {})
        label = "未核实离场帧" if code == "world_departure_unverified" else "继承待核帧"
        row.setdefault(label, {}).setdefault(str(sid), []).append(fid)

    def summary(self):
        rows = []
        for (kind, entity, (space, region), source), targets in self.groups.items():
            rows.append({
                "实体": f"{kind}：{entity}",
                "占用位置": f"{space}/{region}" if region else space,
                ("首次显式放置" if kind == "道具" else "首次显式在场"):
                    source.first or "无可证实的显式来源",
                "最后显式确认": source.last or "无可证实的显式来源",
                **({"仅继承始于": source.inherited_since} if source.inherited_since else {}),
                **({"未核实离场始于": source.unverified_since} if source.unverified_since else {}),
                **{k: [f"{sid}/{','.join(fids)}" for sid, fids in v.items()] for k, v in targets.items()},
            })
        return rows


def summarize_world_state_sources(script: dict, records: list[dict]) -> list[dict]:
    """Explain existing selected findings, without inferring state from a cut."""
    if not records:
        return []
    trace = _WorldSourceTrace(records)
    replay_world_state(script, _trace=trace)
    return trace.summary()


def replay_world_state(script: dict, *, _trace: _WorldSourceTrace | None = None,
                       _projectable_placed: dict | None = None) -> dict:
    """Replay all linked shots; return JSON-serializable snapshots/findings.

    The temporal join is an explicit predecessor; carry is not inferred from
    an editorial cut or a similar place name. Descriptions are evidence for
    semantic review, not a source of inferred contact, focus or body movement.
    """
    script = _obj(script)
    typed = is_v1(script)
    verified_transitions = verified_spatial_transition_indexes(script) if typed else {}
    spaces = {_s(row.get("id")): row for row in
              _seq(_obj(script.get("spatial_contract")).get("spaces"))
              if isinstance(row, dict) and _s(row.get("id"))}
    register = set(spaces)
    aliases = _declared_names(script)
    shots, findings = {}, []
    previous = {}
    appearance, lost, worn = {}, {}, {}
    present_timeline = None
    illustration_prior_id = None
    from shared.director_timeline import reviewed_illustration_contexts
    try:
        illustration_contexts = reviewed_illustration_contexts(script)
    except ValueError as exc:
        illustration_contexts = {}
        findings.append({"code": "world_continuity_timeline_conflict", "severity": "hard",
                         "message": str(exc), "field_path": "spatial_continuity", "repairable": False})
    timeline, lanes = 0, {}
    static_tails = {}
    authored_ids = Counter(s["index"] for s in _seq(script.get("shots"))
                           if isinstance(s, dict) and type(s.get("index")) is int)
    registration_findings = []
    regions = _register_spaces(script, registration_findings) if typed else {}
    if registration_findings:
        regions = {}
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
        space_ids = {
            _space(row)[0] for fid in frame_ids
            for row in _seq(_at(shot, "frame_layouts", fid))
            if isinstance(row, dict)
        } | {
            _s(_obj(_at(shot, "frame_coverage", fid)).get("space_id")) for fid in frame_ids
        } | {_s(a) for fid in frame_ids for a in _seq(_at(shot, "frame_assets", fid))}
        space_ids &= register
        # Nearby use is a diagnostic candidate, never a source of occupancy
        # or held/placed state. An explicit link is the only spatial carry.
        shared_spaces = space_ids & previous.get("spaces", set())
        link_missing = (typed and shot.get("spatial_continuity") is None and any(scene)
                        and scene == previous.get("scene") and bool(shared_spaces))
        possible_people = dict(previous["lf"]["people"]) if link_missing else {}
        reset = (typed and edge.get("mode") == "reset" and bool(_s(edge.get("basis"))))
        temporal = temporal_reset_transition(edge) if reset else ""
        if temporal == "illustration" and illustration_contexts.get(order) == "enter":
            present_timeline = (appearance, lost, worn)
            illustration_prior_id = previous.get("sid")
            appearance, lost, worn = {}, {}, {}
            timeline = order
        elif temporal == "illustration_return" and illustration_contexts.get(order) == "return":
            if present_timeline is not None:
                appearance, lost, worn = present_timeline
                present_timeline = None
                timeline = 0
            # Resume the actual preceding present tail, never the illustrative one.
            prior_id = illustration_prior_id
            prior = shots.get(str(prior_id), {}).get("lf", {})
            linked = bool(prior)
            illustration_prior_id = None
        elif temporal == "present":
            if present_timeline is not None:
                appearance, lost, worn = present_timeline
                present_timeline = None
                timeline = 0
        elif temporal == "rewind":
            if present_timeline is None:
                present_timeline = (appearance, lost, worn)
            appearance, lost, worn = {}, {}, {}
            timeline = order
        crosses_timeline = (linked and str(prior_id) in lanes and lanes[str(prior_id)] != timeline)
        if linked and lanes.get(str(prior_id)) != timeline:
            prior = {}
        lanes[str(sid)] = timeline
        if crosses_timeline:
            findings.append({
                "code": "world_continuity_timeline_conflict", "severity": "hard",
                "message": f"镜 {sid} 声明承接镜 {prior_id}，但两镜属于不同的已声明时间线。",
                "shot_id": sid, "field_path": "spatial_continuity", "repairable": True,
            })
        if _trace is not None:
            sources = dict(_trace.tails.get(str(prior_id), {})) if prior else {}
        unique_shot = type(sid) is int and authored_ids[sid] == 1
        static_props = (set(static_tails.get(prior_id, ()))
                        if regions and unique_shot and prior and linked else set())
        coverage_findings = []
        if regions:
            _check_coverage(shot, sid, regions, coverage_findings)
        bad_coverage = {row.get("frame_id") for row in coverage_findings}
        people = dict(prior.get("people", {}))
        inherited_props = prior.get("props", {})
        props = {pid: row for pid, row in inherited_props.items() if row.get("state") != "lost"}
        # Loss is a chronological fact, not occupancy. The chronological lane
        # overrides a stale linked spatial predecessor and never carries geography.
        props.update(lost)
        transitions = _seq(shot.get("spatial_transitions"))
        departures = {
            (tr["name"], tr["end"], tr["from"])
            for i, tr in enumerate(transitions)
            if i in verified_transitions.get(sid, ()) and tr["to"] == "absent"
        }
        departed_props_by_frame: dict[str, set[str]] = {}
        for change in _seq(_obj(shot.get("director_state_delta")).get("changes")):
            if not isinstance(change, dict) or change.get("kind") != "prop_state":
                continue
            after = change.get("after")
            if not isinstance(after, dict) or after.get("state") not in ("not_present", "unknown"):
                continue
            frame = _s(change.get("frame"))
            prop_id = _s(change.get("id"))
            if frame and prop_id:
                departed_props_by_frame.setdefault(frame, set()).add(prop_id)
        shots[str(sid)] = frames = {}
        for fid in frame_ids:
            if _trace is not None:
                point = f"{sid}/{fid}"
                for key, source in sources.items():
                    if not source.inherited_since:
                        sources[key] = source._replace(inherited_since=point)
            # A local observation supersedes a prior-cut candidate for the rest of this shot.
            layout = {row["name"].strip(): row for row in _seq(_at(shot, "frame_layouts", fid))
                      if isinstance(row, dict) and _s(row.get("name"))}
            coverage = _obj(_at(shot, "frame_coverage", fid))
            poses = {name: _s(row.get("pose")) for name, row in layout.items()
                     if _view(row) == "on_screen" and _s(row.get("pose"))}

            def add(code, entity, path, reason, *, unconfirmed=False):
                row = {
                    "code": code, "severity": "hard",
                    "message": f"镜 {sid}/{fid}：{entity} {reason}",
                    "shot_id": sid, "frame_id": fid, "entity_id": entity,
                    "field_path": path, "repairable": True,
                }
                findings.append(_advisory(row) if unconfirmed else row)

            if fid == "ff" and link_missing:
                add("world_continuity_link_missing", "空间状态", "spatial_continuity",
                    "相邻镜使用同一已登记空间，但未声明承接；本镜独立回放", unconfirmed=True)

            if typed:
                for name, (space, region) in sorted(possible_people.items()):
                    if (name not in layout and name not in people and space in shared_spaces
                            and _covered(coverage, space, region, register)):
                        add("world_visible_person_missing", name, f"frame_layouts.{fid}",
                            f"相邻镜在 {space}/{region}，本帧拍到该区域但承接未确认",
                            unconfirmed=True)
                        if _trace is not None:
                            _trace.observe(sid, fid, "world_visible_person_missing", name,
                                           (space, region), _Source())
                _person_appearance(layout, aliases, appearance)
                for name, (space, region) in sorted(people.items()):
                    if name not in layout and _covered(coverage, space, region, register):
                        add("world_visible_person_missing", name, f"frame_layouts.{fid}",
                            f"仍在 {space}/{region}，本帧拍到该区域但没有布局或遮挡记录",
                            unconfirmed=(coverage.get("coverage") == "partial"))
                        if _trace is not None:
                            _trace.observe(sid, fid, "world_visible_person_missing", name, (space, region),
                                           sources.get(("person", name), _Source()))
                for name, row in sorted(layout.items()):
                    possible_people.pop(name, None)
                    if row.get("presence") == "present":
                        space, region = _space(row)
                        if space in register:
                            people[name] = (space, region)
                            if _trace is not None:
                                key = ("person", name)
                                first = sources.get(key, _Source()).first
                                sources[key] = _Source(first or point, point)
                    elif row.get("presence") == "absent" and name in people:
                        space, region = people[name]
                        origin = f"{space}:{region}" if region else space
                        if (name, fid, origin) in departures:
                            people.pop(name, None)
                            if _trace is not None:
                                sources.pop(("person", name), None)
                        else:
                            add("world_departure_unverified", name, "spatial_transitions",
                                "直接标为离场但缺少同一实例的离场转移，保留上一已知在场状态",
                                unconfirmed=True)
                            if _trace is not None:
                                key = ("person", name)
                                source = sources.get(key, _Source())
                                evidence = sources[key] = source._replace(
                                    unverified_since=source.unverified_since or point)
                                _trace.observe(sid, fid, "world_departure_unverified", name, (space, region),
                                               evidence)
                    if (_view(row) == "off_screen" and _covered(coverage, *_space(row), register)
                            and not _director_crop_witness(script, shot, fid, row, coverage)):
                        add("world_offscreen_inside_coverage", name, f"frame_layouts.{fid}",
                            "所处区域明确入镜，但角色被标为画外；若遮挡，注明遮挡物和位置",
                            unconfirmed=(coverage.get("coverage") == "partial"))
                    # unknown does not erase a previously known location.
                visible_props = {}
                prop_slot = _at(shot, "frame_prop_states", fid)
                valid_prop_slot = isinstance(prop_slot, list) and all(
                    isinstance(row, dict) and _s(row.get("id")) and _s(row.get("state")) in PROP_STATES
                    for row in prop_slot
                )
                authored_props = set()
                duplicate_props = set()
                for row in _seq(prop_slot):
                    if not isinstance(row, dict):
                        continue
                    pid = _s(row.get("id"))
                    state = _s(row.get("state"))
                    if pid:
                        static_props.discard(pid)
                        if pid in authored_props:
                            duplicate_props.add(pid)
                        authored_props.add(pid)
                    if not pid or state not in PROP_STATES:
                        continue
                    path = f"frame_prop_states.{fid}"
                    if pid in visible_props:
                        add("world_prop_duplicate", pid, path, "同一实例在本帧有两条状态记录")
                        continue
                    data = {k: _s(row.get(k)) for k in ("holder", "space_id", "region_id", "appearance")}
                    data["state"] = state
                    if state == "held" and not data["holder"]:
                        add("world_prop_holder_missing", pid, path, "手持状态缺少持有人")
                    current_wearer = _s(row.get("worn_by"))
                    former_wearer = _s(row.get("former_worn_by"))
                    if state == "worn":
                        if not current_wearer or data["holder"]:
                            add("world_prop_wearer_invalid", pid, path, "佩戴状态必须有明确佩戴者，不能计为手持")
                        if current_wearer:
                            data["worn_by"] = aliases.get(current_wearer, current_wearer)
                    if former_wearer:
                        data["former_worn_by"] = aliases.get(former_wearer, former_wearer)
                        if data.get("worn_by") == data["former_worn_by"]:
                            add("world_prop_wearer_invalid", pid, path, "现佩戴人与已脱离佩戴人不能相同")
                    if state == "placed" and data["space_id"] not in register:
                        if data["space_id"] or coverage.get("coverage") != "unknown":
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
                        if state == "worn" and data.get("worn_by"):
                            worn[pid] = data["worn_by"]
                        elif holder and _WORN.fullmatch(data["appearance"]):
                            worn[pid] = holder
                        elif not (state == "altered" and holder == worn.get(pid)):
                            worn.pop(pid, None)
                    visible_props[pid] = data
                    region = data["region_id"]
                    if (valid_prop_slot and state == "placed" and not data["holder"]
                            and not row.get("worn_by") and pid not in worn
                            and data["space_id"] in regions and (not region or region in regions[data["space_id"]])):
                        static_props.add(pid)
                    if _trace is not None:
                        key = ("prop", pid)
                        if state == "placed" and data["space_id"] in register:
                            before = props.get(pid, {})
                            same_place = all(before.get(k) == data[k] for k in ("state", "space_id", "region_id"))
                            first = sources.get(key, _Source()).first if same_place else ""
                            sources[key] = _Source(first or point, point)
                        else:
                            sources.pop(key, None)
                static_props.difference_update(duplicate_props)
                # Director availability is not occupancy or a claim of loss.
                # Carry only an explicitly replayed former wearer as an
                # appearance exclusion; do not invent a location or holder.
                detached = {}
                for row in _seq(shot.get("director_prop_availability")):
                    if not isinstance(row, dict) or row.get("frame") != fid:
                        continue
                    pid, owner = _s(row.get("id")), _s(row.get("former_worn_by"))
                    if pid and owner and row.get("state") == "not_present":
                        detached[pid] = {"state": "not_present", "appearance": _s(row.get("label")),
                                         "former_worn_by": aliases.get(owner, owner),
                                         "holder": "", "space_id": "", "region_id": ""}
                for pid in set(departed_props_by_frame.get(fid, ())) | set(detached):
                    if pid in visible_props:
                        continue
                    props.pop(pid, None)
                    static_props.discard(pid)
                    worn.pop(pid, None)
                    if _trace is not None:
                        sources.pop(("prop", pid), None)
                for pid, prop in sorted(props.items()):
                    if pid not in visible_props and prop["state"] == "placed" and _covered(
                        coverage, prop["space_id"], prop["region_id"], register
                    ):
                        if (pid in static_props and valid_prop_slot
                                and None not in bad_coverage and fid not in bad_coverage):
                            continue
                        add("world_placed_prop_missing", pid, f"frame_prop_states.{fid}",
                            "仍在本帧取景覆盖的区域，但未记录保留或变化")
                        if _trace is not None:
                            _trace.observe(sid, fid, "world_placed_prop_missing", pid,
                                           (prop["space_id"], prop["region_id"]),
                                           sources.get(("prop", pid), _Source()))
                props.update(detached)
                props.update(visible_props)
                if (_projectable_placed is not None and unique_shot and valid_prop_slot
                        and None not in bad_coverage and fid not in bad_coverage):
                    candidates = frozenset(
                        pid for pid in static_props
                        if _covered(coverage, props[pid]["space_id"], props[pid]["region_id"], register)
                    )
                    if candidates:
                        _projectable_placed[(str(sid), fid)] = candidates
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
        if _trace is not None:
            _trace.tails[str(sid)] = sources
        if unique_shot:
            static_tails[sid] = static_props
        previous = {"scene": scene, "spaces": space_ids, "lf": frames["lf"], "sid": sid}
    if typed:
        findings.extend(row for row in _generation_admission(script) if row["severity"] == "advisory")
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
                if space and (space in registered_vehicles or is_vehicle_category(support.get("kind"))):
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
    """Raw generated-contract findings, including every structural missing edge.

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
                    has_temporal_reset = any(
                        prev < mid < sid
                        and mid in shots
                        and temporal_reset_transition(_obj(shots[mid].get("spatial_continuity")))
                        for mid in predecessors[sid]
                    )
                    if not has_temporal_reset:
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


def _advisory(row):
    return {**row, "severity": "advisory", "repairable": False}


def _generation_admission(script):
    declared = {s.get("index") for s in _seq(_obj(script).get("shots"))
                if isinstance(s, dict) and type(s.get("index")) is int
                and s.get("spatial_continuity") is not None}
    return [
        _advisory(row) if row["code"] == "world_generation_edge_missing"
        and row["shot_id"] not in declared else row
        for row in generated_world_state_findings(script)
    ]


def blocking_generated_world_state_findings(script: dict) -> list[dict]:
    """Shared admission for entry, regen, recovery and staged commit."""
    return [r for r in _generation_admission(script) if r["severity"] == "blocking"]


def _local_ground(shot, fid, name, registered, *, vehicle_spaces=()):
    """Positive local evidence, not a blanket exemption for null/empty support.

    Mixed-space framing (e.g. boat/vehicle passengers + shore/road characters in
    the same shot) allows `kind="ground"` alongside `vehicle` peers as long as
    frame_coverage / frame_assets / frame_prop_states do not force the whole
    frame inside a registered space.
    """
    entries = _seq(_at(shot, "frame_layouts", fid))
    matching = [row for row in entries if _s(_obj(row).get("name")) == name]
    if len(matching) != 1:
        return False
    support = _obj(matching[0].get("support"))
    if support.get("kind") != "ground" or any(support.get(k) is not None for k in ("id", "region_id")):
        return False
    coverage = _obj(_at(shot, "frame_coverage", fid))
    v_set = set(vehicle_spaces or ())
    peer_spaces = {_space(row)[0] for row in entries if isinstance(row, dict) and _space(row)[0]}
    non_vehicle_peers = peer_spaces - v_set
    if non_vehicle_peers:
        return False
    cov_sp = _s(coverage.get("space_id"))
    cov_kind = coverage.get("coverage")
    if cov_kind == "partial" and cov_sp in v_set:
        # Partial framing of a vehicle (e.g. boat/carriage + shore/road):
        # allow ground coexistence unless a non-vehicle registered space is referenced.
        non_v_assets = [a for a in _seq(_at(shot, "frame_assets", fid)) if _s(a) in registered and _s(a) not in v_set]
        non_v_props = [
            row for row in _seq(_at(shot, "frame_prop_states", fid))
            if _s(_obj(row).get("space_id")) in registered and _s(_obj(row).get("space_id")) not in v_set
        ]
        return not non_v_assets and not non_v_props
    return (cov_kind in (None, "unknown")
            and not cov_sp
            and not any(_s(a) in registered for a in _seq(_at(shot, "frame_assets", fid)))
            and not any(_s(_obj(row).get("space_id")) in registered
                        for row in _seq(_at(shot, "frame_prop_states", fid))))


def normalize_unique_spatial_supports(script: dict) -> list[dict]:
    """严格唯一推导的确定性空间归位（仅处理 v1 且 presence=='present' 的条目）."""
    if not isinstance(script, dict) or not is_v1(script):
        return []
    regions = _register_spaces(script, [])
    if not regions:
        return []
    region_to_spaces: dict[str, set[str]] = {}
    for sid, rset in regions.items():
        for rid in rset:
            region_to_spaces.setdefault(rid, set()).add(sid)

    units = [(shot.get("index", idx), shot)
             for idx, shot in enumerate(_seq(script.get("shots")), 1)
             if isinstance(shot, dict)]

    changes: list[dict] = []
    for shot_idx, shot in units:
        kf_count = max(
            len(_seq(shot.get("keyframes"))),
            len(_seq(_obj(shot.get("frame_layouts")).get("kfs"))),
        )
        frame_ids = ("ff", *(f"kf{i}" for i in range(kf_count)), "lf")
        for fid in frame_ids:
            entries = _seq(_at(shot, "frame_layouts", fid))
            if not entries:
                continue
            cov = _obj(_at(shot, "frame_coverage", fid))
            cov_space = _s(cov.get("space_id"))
            if cov_space not in regions:
                cov_space = ""
            other_spaces = {
                _space(r)[0] for r in entries
                if isinstance(r, dict) and _space(r)[0] in regions
            }
            unique_other = next(iter(other_spaces)) if len(other_spaces) == 1 else ""
            for row in entries:
                if not isinstance(row, dict) or row.get("presence") != "present":
                    continue
                sup = row.get("support")
                if sup is None:
                    inferred = cov_space or unique_other
                    if inferred:
                        row["support"] = {"id": inferred}
                        changes.append({
                            "shot_index": shot_idx,
                            "frame_id": fid,
                            "entity": _s(row.get("name")),
                            "action": "fill_space_id",
                            "space_id": inferred,
                        })
                    continue
                if not isinstance(sup, dict):
                    continue
                sid_val = _s(sup.get("id"))
                if not sid_val and sup.get("kind") != "ground":
                    inferred = cov_space or unique_other
                    if inferred:
                        sup["id"] = inferred
                        changes.append({
                            "shot_index": shot_idx,
                            "frame_id": fid,
                            "entity": _s(row.get("name")),
                            "action": "fill_space_id",
                            "space_id": inferred,
                        })
                elif sid_val and sid_val not in regions:
                    cand_spaces = region_to_spaces.get(sid_val) or set()
                    if len(cand_spaces) == 1:
                        target_space = next(iter(cand_spaces))
                        sup["id"] = target_space
                        if not _s(sup.get("region_id")):
                            sup["region_id"] = sid_val
                        changes.append({
                            "shot_index": shot_idx,
                            "frame_id": fid,
                            "entity": _s(row.get("name")),
                            "action": "migrate_region_to_space",
                            "space_id": target_space,
                            "region_id": sid_val,
                        })
    return changes


def _ledger_structure_findings(script, shots, regions):
    """Validate authored slot/instance identity, without converting legacy names to IDs."""
    raw_props = script.get("props")

    def finding(code, message, path, *, sid=None, fid="", entity=""):
        return {"code": code, "severity": "hard", "message": message, "field_path": path,
                "shot_id": sid, "frame_id": fid, "entity_id": entity, "repairable": False}

    prop_ids = Counter()
    if raw_props is not None and not isinstance(raw_props, list):
        yield finding("world_prop_registry_invalid", "根级 props 必须是登记列表。", "props")
    for i, prop in enumerate(_seq(raw_props)):
        if isinstance(prop, str):  # Read-only compatibility; these are display names, not IDs.
            continue
        pid = _s(_obj(prop).get("id"))
        if (not pid or prop["id"] != pid or not _s(prop.get("name"))):
            yield finding("world_prop_registry_invalid", "道具实例须有非空且无首尾空格的 id 和非空 name。",
                          f"props.{i}")
            continue
        prop_ids[pid] += 1
        if prop_ids[pid] > 1:
            yield finding("world_prop_registry_duplicate", f"根级道具实例 id 重复：{pid}。",
                          f"props.{i}.id", entity=pid)
    for sid, shot in shots.items():
        frame_ids = ("ff", *(f"kf{i}" for i, _ in enumerate(_seq(shot.get("keyframes")))), "lf")
        for field in ("frame_layouts", "frame_coverage", "frame_assets", "frame_prop_states"):
            table = _obj(shot.get(field))
            if "kfs" in table and (
                not isinstance(table["kfs"], list) or len(table["kfs"]) != len(frame_ids) - 2
            ):
                yield finding("spatial_kfs_misaligned", "kfs 必须与 keyframes 等长同序。",
                              f"{field}.kfs", sid=sid)
        for fid in frame_ids:
            path = f"frame_prop_states.{fid}"
            for row in _seq(_at(shot, "frame_prop_states", fid)):
                prop = _obj(row)
                pid = _s(prop.get("id"))
                if not pid or prop.get("id") != pid or not prop_ids[pid]:
                    yield finding("world_prop_id_unknown", f"帧道具引用未登记实例 id：{pid!r}。",
                                  path, sid=sid, fid=fid, entity=pid)
                space, region = _s(prop.get("space_id")), _s(prop.get("region_id"))
                if space and space not in regions and prop.get("state") != "placed":
                    yield finding("world_prop_space_unknown", f"帧道具 {pid} 的空间 {space!r} 未登记。",
                                  path, sid=sid, fid=fid, entity=pid)
                if region and (space not in regions or region not in regions[space]):
                    yield finding("spatial_ref_unknown", f"帧道具 {pid} 的区域 {region!r} 不属于空间 {space!r}。",
                                  path + ".region_id", sid=sid, fid=fid, entity=pid)


def _explicit_ground_support(shot: dict, fid: str, name: str) -> bool:
    """条目已显式声明 support={\"kind\": \"ground\"}（不含 id/region_id）."""
    entries = _seq(_at(shot, "frame_layouts", fid))
    matching = [row for row in entries if _s(_obj(row).get("name")) == name]
    if not matching:
        return False
    for row in matching:
        support = _obj(row.get("support"))
        if support.get("kind") != "ground":
            return False
        if any(support.get(key) is not None for key in ("id", "region_id")):
            return False
    return True


def _ground_rejection_message(shot: dict, fid: str, name: str, registered: dict) -> str:
    """已填 ground 却仍被拒时，列出本帧命中的已登记空间依据并给精确改法."""
    entries = _seq(_at(shot, "frame_layouts", fid))
    matching = [row for row in entries if _s(_obj(row).get("name")) == name]
    reasons: list[str] = []
    candidates: list[str] = []

    def _add_space(space_id: str) -> None:
        if space_id and space_id not in candidates:
            candidates.append(space_id)

    if len(matching) != 1:
        reasons.append(f"本帧同名条目重复（{name} 出现 {len(matching)} 条），无法唯一定位")
    coverage = _obj(_at(shot, "frame_coverage", fid))
    cov_mode = coverage.get("coverage")
    cov_space = _s(coverage.get("space_id"))
    if cov_space:
        if cov_space in registered:
            reasons.append(f"frame_coverage.{fid}.space_id 已声明已登记空间「{cov_space}」")
            _add_space(cov_space)
        else:
            reasons.append(f"frame_coverage.{fid}.space_id={cov_space!r} 非空且未登记")
    if cov_mode not in (None, "unknown"):
        reasons.append(f"frame_coverage.{fid}.coverage={cov_mode!r} 非空/unknown")
    assets: list[str] = []
    for raw in _seq(_at(shot, "frame_assets", fid)):
        asset = _s(raw)
        if asset in registered and asset not in assets:
            assets.append(asset)
            _add_space(asset)
    if assets:
        reasons.append(f"frame_assets.{fid} 已引用已登记空间 {assets}")
    other_spaces: list[str] = []
    for row in entries:
        if not isinstance(row, dict) or _s(row.get("name")) == name:
            continue
        sid = _space(row)[0]
        if sid:
            if sid not in other_spaces:
                other_spaces.append(sid)
            if sid in registered:
                _add_space(sid)
    if other_spaces:
        reasons.append(f"同帧其他角色的 support.id 已引用空间 {other_spaces}")
    prop_spaces: list[str] = []
    for row in _seq(_at(shot, "frame_prop_states", fid)):
        sid = _s(_obj(row).get("space_id"))
        if sid in registered and sid not in prop_spaces:
            prop_spaces.append(sid)
            _add_space(sid)
    if prop_spaces:
        reasons.append(f"frame_prop_states.{fid} 已引用已登记空间 {prop_spaces}")
    if not reasons:
        reasons.append("本帧存在已登记空间依据，不满足 ground 豁免条件")
    prop_only = bool(prop_spaces) and not cov_space and not assets and not other_spaces
    if prop_only:
        fix = (
            f"本帧仅 frame_prop_states.{fid} 引用了空间 {prop_spaces}，"
            f"请优先核对这些道具的 space_id/region_id 是否误绑到了他处空间"
            f"（若是请清空道具的错误空间引用并保留 {name} 的 ground 站位）；"
            f'仅当本帧确属该空间时，再将 {name} 的 support 改为 {{"id": "{candidates[0]}"}}'
        )
    elif len(candidates) == 1:
        fix = (f'请将本帧 {name} 的 support 改为 {{"id": "{candidates[0]}"}}'
               "（按需补 region_id；不得编造未登记的 id）")
    elif candidates:
        listed = "、".join(f'{{"id": "{cid}"}}' for cid in candidates)
        fix = (f"请按本帧实际归属将 support 改填已登记空间 id 之一（候选：{listed}，"
               "按需补 region_id；不得编造未登记的 id），或修正本帧取景/资产/他角色空间字段")
    else:
        fix = ("请先修正本帧 frame_coverage / frame_assets / 他角色 support 等空间字段，"
               '使本帧只对应已登记空间后，再为该角色填 {"id": "<space_id>"}')
    return (
        f'{name} 在 {fid} 已显式填 support={{"kind": "ground"}}，'
        "但本帧存在已登记空间依据，ground 不成立：" + "；".join(reasons) + "。" + fix
    )


def _raw_entry_state(entry, registered):
    """Raw state including explicit ground, used only for deterministic alignment evidence."""
    if not isinstance(entry, dict):
        return None
    presence = entry.get("presence")
    if presence == "absent":
        return ABSENT
    if presence == "unknown" or presence is None:
        return None
    space_id, region_id = _space(entry)
    if space_id in registered:
        if region_id:
            return f"{space_id}:{region_id}" if region_id in registered[space_id] else None
        return space_id
    support = _obj(entry.get("support"))
    if (presence == "present" and support.get("kind") == "ground"
            and not _s(support.get("id"))):
        return "ground"
    return None


def _raw_frame_state(shot, fid, name, registered):
    entries = _seq(_at(shot, "frame_layouts", fid))
    for row in entries:
        if isinstance(row, dict) and _s(row.get("name")) == name:
            return _raw_entry_state(row, registered)
    return None


def _previous_shot(shots, shot_id, shot):
    continuity = _obj(shot.get("spatial_continuity"))
    if continuity.get("mode") == "continuous":
        prev = continuity.get("prev_shot")
        if type(prev) is int and prev in shots:
            return shots.get(prev)
    if type(shot_id) is int and shot_id - 1 in shots:
        return shots.get(shot_id - 1)
    return None


def _previous_shot_lf_ground(shots, shot_id, shot, name, registered):
    prev_shot = _previous_shot(shots, shot_id, shot)
    if not isinstance(prev_shot, dict):
        return False
    entries = _seq(_obj(prev_shot.get("frame_layouts")).get("lf"))
    matching = [row for row in entries
                if isinstance(row, dict) and _s(row.get("name")) == name]
    return len(matching) == 1 and _raw_entry_state(matching[0], registered) == "ground"


def _external_ground_endpoint(value):
    endpoint = _s(value)
    return endpoint == "ground" or endpoint.startswith("ground:")


def _ground_before_entry_allowed(shots, shot_id, shot, fid, name, registered):
    """Allow pre-entry ground when peers occupy a registered space and entry is evidenced."""
    entries = _seq(_at(shot, "frame_layouts", fid))
    matching = [row for row in entries
                if isinstance(row, dict) and _s(row.get("name")) == name]
    if len(matching) != 1 or _raw_entry_state(matching[0], registered) != "ground":
        return False
    peer_spaces = {
        _space(row)[0] for row in entries
        if isinstance(row, dict) and _s(row.get("name")) != name
        and row.get("presence") != "absent" and row.get("on_screen") is not False
        and _space(row)[0] in registered
    }
    if not peer_spaces:
        return False
    kf_count = max(
        len(_seq(shot.get("keyframes"))),
        len(_seq(_obj(shot.get("frame_layouts")).get("kfs"))),
    )
    frame_ids = ("ff", *(f"kf{i}" for i in range(kf_count)), "lf")
    positions = {fid_: i for i, fid_ in enumerate(frame_ids)}
    current_pos = positions.get(fid)
    if current_pos is None:
        return False
    for tr in _seq(shot.get("spatial_transitions")):
        if not isinstance(tr, dict) or _s(tr.get("name")) != name:
            continue
        origin, destination = _s(tr.get("from")), _s(tr.get("to"))
        if not (origin == ABSENT or _external_ground_endpoint(origin)):
            continue
        destination_space = destination.partition(":")[0]
        if destination_space not in peer_spaces:
            continue
        start_fid, end_fid = _s(tr.get("start")), _s(tr.get("end"))
        if start_fid not in positions or end_fid not in positions:
            continue
        start_idx, end_idx = positions[start_fid], positions[end_fid]
        if start_idx > end_idx:
            continue
        if _raw_frame_state(shot, end_fid, name, registered) != destination:
            continue
        landing_idx = next(
            (i for i in range(start_idx, end_idx + 1)
             if _raw_frame_state(shot, frame_ids[i], name, registered) == destination),
            None,
        )
        if landing_idx is None:
            continue
        prev_ground = _previous_shot_lf_ground(
            shots, shot_id, shot, name, registered
        )
        if current_pos < landing_idx or (
            prev_ground and current_pos <= start_idx < end_idx
        ):
            return True
    return False


def spatial_admission_findings(script: dict) -> list[dict]:
    """Classify for Step01 without changing raw spatial proof/legacy verification."""
    records = spatial_contract_findings(script)
    if not is_v1(script):
        return records
    shots = {s.get("index", i): s for i, s in enumerate(_seq(script.get("shots")), 1)
             if isinstance(s, dict) and type(s.get("index", i)) is int}
    if isinstance(script.get("hook"), dict):
        shots["hook"] = script["hook"]
    regions = _register_spaces(script, [])
    vehicle_spaces = {
        _s(sp.get("id"))
        for sp in _seq(_obj(script.get("spatial_contract")).get("spaces"))
        if isinstance(sp, dict) and sp.get("kind") == "vehicle" and _s(sp.get("id"))
    }
    rows: list[dict] = []
    for row in records:
        if row["code"] == "spatial_transition_missing":
            rows.append(_advisory(row))
            continue
        if row["code"] == "spatial_support_missing":
            shot = shots.get(row["shot_id"], {})
            if _local_ground(shot, row["frame_id"], row["entity_id"], regions,
                             vehicle_spaces=vehicle_spaces) or _ground_before_entry_allowed(
                shots, row["shot_id"], shot, row["frame_id"],
                row["entity_id"], regions,
            ):
                rows.append(_advisory(row))
                continue
            if _explicit_ground_support(shot, row["frame_id"], row["entity_id"]):
                row = {
                    **row,
                    "message": _ground_rejection_message(
                        shot, row["frame_id"], row["entity_id"], regions
                    ),
                }
        rows.append(row)
    return [*rows, *_ledger_structure_findings(script, shots, regions)]


_SPATIAL_BINDING_CODES = frozenset({
    "spatial_contract_version_invalid", "spatial_space_invalid", "spatial_region_id_conflict",
    "spatial_space_kind_invalid",
    "spatial_scene_object_unknown", "spatial_ref_unknown", "spatial_coverage_region_unknown",
    "world_asset_unknown", "world_prop_space_unknown", "spatial_transition_endpoint_unknown",
    "world_prop_registry_invalid", "world_prop_registry_duplicate", "world_prop_id_unknown",
})


def spatial_binding_findings(script: dict) -> list[dict]:
    """Deterministic registry errors that make a semantic audit premature."""
    records = spatial_admission_findings(script)
    if is_v1(script):
        records += replay_world_state(script)["findings"]
    return [r for r in records if r["code"] in _SPATIAL_BINDING_CODES and r["severity"] == "hard"]


def changed_world_shots(script, baseline) -> set[str]:
    """Compare propagated snapshots, not just the edited descriptions."""
    after, before = (replay_world_state(s)["shots"] for s in (script, baseline))
    return {key for key in set(after) | set(before) if after.get(key) != before.get(key)}


_TRANSITION_STATE_PLACEHOLDERS = frozenset({"", "present", "on_screen", "off_screen", "ground"})


def _parent_child_space_states(first: str, second: str, regions: dict[str, set]) -> bool:
    """Whether two concrete states are only parent space vs one of its regions."""
    if first in regions and second.startswith(first + ":"):
        return second[len(first) + 1:] in regions[first]
    if second in regions and first.startswith(second + ":"):
        return first[len(second) + 1:] in regions[second]
    return False


def repair_linked_spatial_bindings(script: dict) -> list[dict]:
    """确定性联动修复：补齐空缺空间绑定，收口已核实无位移的同域转移自环.

    只处理空缺 props/ground support、状态词转移端点，以及可从实际起止帧状态
    确定收口的 ``from == to`` 自环；另在真实落地帧已到站且紧邻前一帧符合出发态
    时，把误移到到站帧的转移区间对齐到实际跃迁的相邻帧。其余跨空间矛盾原样
    留给空间契约硬拦截。
    """
    if not isinstance(script, dict) or not is_v1(script):
        return []
    regions = _register_spaces(script, [])
    if not regions:
        return []
    space_kinds = {
        _s(sp.get("id")): _s(sp.get("kind"))
        for sp in _seq(_obj(script.get("spatial_contract")).get("spaces"))
        if isinstance(sp, dict) and _s(sp.get("id"))
    }
    space_names = {
        _s(sp.get("id")): _s(sp.get("name"))
        for sp in _seq(_obj(script.get("spatial_contract")).get("spaces"))
        if isinstance(sp, dict) and _s(sp.get("id"))
    }
    scene_name_to_ids: dict[str, list[str]] = {}
    for sp in _seq(_obj(script.get("spatial_contract")).get("spaces")):
        if isinstance(sp, dict) and sp.get("kind") != "vehicle":
            sp_id, sp_name = _s(sp.get("id")), _s(sp.get("name"))
            if sp_id and sp_name:
                scene_name_to_ids.setdefault(sp_name, []).append(sp_id)
    unique_scene_spaces = {
        sname: ids[0] for sname, ids in scene_name_to_ids.items() if len(ids) == 1
    }
    valid_endpoints = set(regions) | {ABSENT}
    for sid, rset in regions.items():
        valid_endpoints.update(f"{sid}:{rid}" for rid in rset)

    units = [s for s in _seq(script.get("shots")) if isinstance(s, dict)]
    if isinstance(script.get("hook"), dict):
        units.append(script["hook"])
    shots_by_index = {
        shot.get("index"): shot for shot in _seq(script.get("shots"))
        if isinstance(shot, dict) and shot.get("index") is not None
    }
    if isinstance(script.get("hook"), dict):
        shots_by_index["hook"] = script["hook"]

    changes: list[dict] = []
    for shot in units:
        sid_shot = "hook" if shot is script.get("hook") else shot.get("index")
        kf_count = max(
            len(_seq(shot.get("keyframes"))),
            len(_seq(_obj(shot.get("frame_layouts")).get("kfs"))),
        )
        frame_ids = ("ff", *(f"kf{i}" for i in range(kf_count)), "lf")

        if type(sid_shot) is int:
            earlier_shot_exists = any(
                type(key) is int and key < sid_shot for key in shots_by_index
            )
            continuity = shot.get("spatial_continuity")
            if (not earlier_shot_exists and isinstance(continuity, dict)
                    and continuity.get("mode") == "continuous"):
                prev_shot = continuity.get("prev_shot")
                valid_previous = (
                    type(prev_shot) is int
                    and prev_shot < sid_shot
                    and prev_shot in shots_by_index
                )
                if prev_shot is None or not valid_previous:
                    shot.pop("spatial_continuity", None)
                    changes.append({
                        "shot_id": sid_shot,
                        "field": "spatial_continuity",
                        "action": "drop_impossible_first_shot_continuity",
                        "from": continuity,
                    })

        def _person_endpoint(name: str, fid_hint: str, *, allow_absent: bool = False) -> str:
            order = [fid_hint, *frame_ids] if fid_hint in frame_ids else list(frame_ids)
            for fid in order:
                cov_f = _obj(_at(shot, "frame_coverage", fid))
                cov_sp = _s(cov_f.get("space_id"))
                if cov_sp not in regions:
                    cov_sp = ""
                entries_f = _seq(_at(shot, "frame_layouts", fid))
                l_spaces = {_space(r)[0] for r in entries_f if isinstance(r, dict) and _space(r)[0] in regions}
                u_lsp = next(iter(l_spaces)) if len(l_spaces) == 1 else ""
                sc_sp = unique_scene_spaces.get(_s(shot.get("scene")), "")
                f_sp = cov_sp or u_lsp or sc_sp
                for row in entries_f:
                    if not isinstance(row, dict) or _s(row.get("name")) != name:
                        continue
                    sp_sid, sp_rid = _space(row)
                    if sp_sid in regions:
                        return f"{sp_sid}:{sp_rid}" if sp_rid and sp_rid in regions[sp_sid] else sp_sid
                    if row.get("presence") == "present" and f_sp and (
                        space_kinds.get(f_sp) != "vehicle" or cov_f.get("coverage") == "full"
                    ):
                        sup = row.get("support")
                        if sup is None or (isinstance(sup, dict) and sup.get("kind") == "ground" and not sup.get("id")):
                            row["support"] = {"id": f_sp}
                            changes.append({
                                "shot_id": sid_shot, "frame_id": fid,
                                "field": "frame_layouts.support",
                                "entity": name, "to": f_sp,
                            })
                        return f_sp
                    if allow_absent and fid == fid_hint and row.get("presence") == "absent":
                        return ABSENT
            return ""

        for fid in frame_ids:
            cov = _obj(_at(shot, "frame_coverage", fid))
            cov_space = _s(cov.get("space_id"))
            if cov_space not in regions:
                cov_space = ""
            entries = _seq(_at(shot, "frame_layouts", fid))
            layout_spaces = {
                _space(r)[0] for r in entries
                if isinstance(r, dict) and _space(r)[0] in regions
            }
            unique_layout_space = next(iter(layout_spaces)) if len(layout_spaces) == 1 else ""
            scene_space = unique_scene_spaces.get(_s(shot.get("scene")), "")
            frame_space = cov_space or unique_layout_space or scene_space

            cov_unknown = cov.get("coverage") in (None, "unknown") and not cov_space
            asset_spaces = {
                _s(a) for a in _seq(_at(shot, "frame_assets", fid)) if _s(a) in regions
            }
            shot_scene = _s(shot.get("scene"))
            shot_location = _s(shot.get("location"))
            prop_rows = _seq(_at(shot, "frame_prop_states", fid))
            for prow in prop_rows:
                if not isinstance(prow, dict) or _s(prow.get("state")) != "placed":
                    continue
                if _s(prow.get("holder")):
                    prow["state"] = "held"
                    changes.append({
                        "shot_id": sid_shot, "frame_id": fid,
                        "field": "frame_prop_states.state",
                        "entity": _s(prow.get("id")), "from": "placed", "to": "held",
                    })
                    continue
                cur_sp = _s(prow.get("space_id"))
                # 若本帧无任何空间取景/资产/人物依据，且道具所绑空间名与镜头场景明显跨场冲突，
                # 撤销该无依据的道具空间引用，避免污染同帧合法 ground 站位。
                if cur_sp and cur_sp in regions:
                    sp_name = space_names.get(cur_sp, "")
                    scene_match = bool(
                        sp_name and (
                            (shot_scene and (sp_name in shot_scene or shot_scene in sp_name))
                            or (shot_location and (sp_name in shot_location or shot_location in sp_name))
                        )
                    )
                    if (cov_unknown and cur_sp not in asset_spaces
                            and cur_sp not in layout_spaces
                            and space_kinds.get(cur_sp) != "vehicle"
                            and sp_name and (shot_scene or shot_location) and not scene_match):
                        prow["space_id"] = ""
                        if "region_id" in prow:
                            prow["region_id"] = ""
                        changes.append({
                            "shot_id": sid_shot, "frame_id": fid,
                            "field": "frame_prop_states.space_id",
                            "entity": _s(prow.get("id")),
                            "action": "clear_unfounded_prop_space",
                            "from": cur_sp, "to": "",
                        })
                    continue
                # Only backfill missing/empty space_id; preserve unknown/fabricated IDs for hard rejection.
                if cur_sp:
                    continue
                if frame_space:
                    prow["space_id"] = frame_space
                    changes.append({
                        "shot_id": sid_shot, "frame_id": fid,
                        "field": "frame_prop_states.space_id",
                        "entity": _s(prow.get("id")), "to": frame_space,
                    })

            if frame_space and (
                space_kinds.get(frame_space) != "vehicle" or cov.get("coverage") == "full"
            ):
                for lrow in entries:
                    if not isinstance(lrow, dict) or lrow.get("presence") != "present":
                        continue
                    sup = lrow.get("support")
                    if sup is None or (isinstance(sup, dict) and sup.get("kind") == "ground" and not sup.get("id")):
                        if (isinstance(sup, dict) and sup.get("kind") == "ground"
                                and not sup.get("id")
                                and _ground_before_entry_allowed(
                                    shots_by_index, sid_shot, shot, fid,
                                    _s(lrow.get("name")), regions,
                                )):
                            continue
                        lrow["support"] = {"id": frame_space}
                        changes.append({
                            "shot_id": sid_shot, "frame_id": fid,
                            "field": "frame_layouts.support",
                            "entity": _s(lrow.get("name")), "to": frame_space,
                        })

        pruned_trs = []
        timeline_lookup = None
        for tr in _seq(shot.get("spatial_transitions")):
            if not isinstance(tr, dict):
                pruned_trs.append(tr)
                continue
            name = _s(tr.get("name"))
            if not name:
                pruned_trs.append(tr)
                continue
            fr = _s(tr.get("from"))
            fr_was_state = fr.lower() in _TRANSITION_STATE_PLACEHOLDERS
            if fr_was_state and fr not in valid_endpoints:
                inferred_from = _person_endpoint(name, _s(tr.get("start")) or "ff", allow_absent=False)
                if inferred_from:
                    tr["from"] = inferred_from
                    changes.append({
                        "shot_id": sid_shot, "field": "spatial_transitions.from",
                        "entity": name, "from": fr, "to": inferred_from,
                    })
            to = _s(tr.get("to"))
            to_was_state = to.lower() in _TRANSITION_STATE_PLACEHOLDERS
            if to_was_state and to not in valid_endpoints:
                inferred_to = _person_endpoint(name, _s(tr.get("end")) or "lf", allow_absent=True)
                if inferred_to:
                    tr["to"] = inferred_to
                    changes.append({
                        "shot_id": sid_shot, "field": "spatial_transitions.to",
                        "entity": name, "from": to, "to": inferred_to,
                    })
            if (fr_was_state or to_was_state) and _s(tr.get("from")) == ABSENT and _s(tr.get("to")) == ABSENT:
                changes.append({
                    "shot_id": sid_shot, "field": "spatial_transitions",
                    "entity": name, "action": "prune_noop_absent_transition",
                })
                continue
            origin, destination = _s(tr.get("from")), _s(tr.get("to"))
            if origin and origin == destination and origin in valid_endpoints:
                if timeline_lookup is None:
                    _shots, by_index = _spatial_shots(script)
                    timeline = _shot_timeline(sid_shot, shot, by_index)
                    timeline_lookup = (
                        {fid: i for i, (fid, _states) in enumerate(timeline)},
                        {fid: states for fid, states in timeline},
                    )
                order, frame_states = timeline_lookup
                start_fid, end_fid = _s(tr.get("start")), _s(tr.get("end"))
                if (start_fid in order and end_fid in order
                        and order[start_fid] < order[end_fid]):
                    actual_from = frame_states[start_fid].get(name)
                    actual_to = frame_states[end_fid].get(name)
                    if actual_from not in valid_endpoints:
                        actual_from = None
                    if actual_to not in valid_endpoints:
                        actual_to = None
                    if actual_from is not None and actual_to is not None:
                        if actual_from == actual_to:
                            changes.append({
                                "shot_id": sid_shot, "field": "spatial_transitions",
                                "entity": name, "action": "prune_noop_self_loop",
                                "from": origin, "to": destination,
                            })
                            continue
                        if _parent_child_space_states(actual_from, actual_to, regions):
                            if origin != actual_from:
                                tr["from"] = actual_from
                                changes.append({
                                    "shot_id": sid_shot, "field": "spatial_transitions.from",
                                    "entity": name, "from": origin, "to": actual_from,
                                })
                            if destination != actual_to:
                                tr["to"] = actual_to
                                changes.append({
                                    "shot_id": sid_shot, "field": "spatial_transitions.to",
                                    "entity": name, "from": destination, "to": actual_to,
                                })
            origin, destination = _s(tr.get("from")), _s(tr.get("to"))
            start_fid, end_fid = _s(tr.get("start")), _s(tr.get("end"))
            if ((origin in valid_endpoints or _external_ground_endpoint(origin))
                    and destination in valid_endpoints
                    and origin != destination and start_fid and end_fid):
                if timeline_lookup is None:
                    _shots, by_index = _spatial_shots(script)
                    timeline = _shot_timeline(sid_shot, shot, by_index)
                    timeline_lookup = (
                        {fid: i for i, (fid, _states) in enumerate(timeline)},
                        {fid: states for fid, states in timeline},
                    )
                order, _ = timeline_lookup
                if start_fid in order and end_fid in order:
                    start_idx, end_idx = order[start_fid], order[end_fid]
                    raw_states: list[tuple[str, dict]] = []
                    for fid, _states in timeline:
                        if fid == "prev":
                            prev_shot = _previous_shot(shots_by_index, sid_shot, shot)
                            prev_frames = frame_entries_of(prev_shot) if isinstance(prev_shot, dict) else []
                            prev_entries = prev_frames[-1][1] if prev_frames else []
                            state = None
                            for row in prev_entries:
                                if isinstance(row, dict) and _s(row.get("name")) == name:
                                    state = _raw_entry_state(row, regions)
                                    break
                        else:
                            state = _raw_frame_state(shot, fid, name, regions)
                        raw_states.append((fid, {name: state} if state is not None else {}))
                    if (0 <= start_idx <= end_idx < len(raw_states)
                            and raw_states[start_idx][1].get(name) == destination
                            and raw_states[end_idx][1].get(name) == destination
                            and start_idx > 0):
                        prev_fid, prev_states = raw_states[start_idx - 1]
                        prev_state = prev_states.get(name)
                        external_origin = (
                            origin == ABSENT or _external_ground_endpoint(origin)
                        )
                        prev_matches_origin = (
                            prev_state == origin
                            or (external_origin and prev_state in (ABSENT, "ground"))
                        )
                        new_start, new_end = prev_fid, start_fid
                        if (prev_matches_origin
                                and (tr.get("start"), tr.get("end")) != (new_start, new_end)):
                            old_start, old_end = tr.get("start"), tr.get("end")
                            tr["start"], tr["end"] = new_start, new_end
                            changes.append({
                                "shot_id": sid_shot, "field": "spatial_transitions",
                                "entity": name, "action": "align_transition_to_adjacent_frames",
                                "start": old_start, "end": old_end,
                                "new_start": new_start, "new_end": new_end,
                            })
            pruned_trs.append(tr)
        if isinstance(shot.get("spatial_transitions"), list) and len(pruned_trs) != len(shot["spatial_transitions"]):
            shot["spatial_transitions"] = pruned_trs

    return changes

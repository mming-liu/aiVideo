"""S02/S03：跨镜空间契约（在场 / 出镜 / 取景覆盖 / 空间身份 / 转移）。

全部使用匿名样本（人物 A、B；空间 V、V2；区域 R1、R2），不依赖任何章节数据。
"""
from __future__ import annotations

import pytest

from shared.spatial_contract import spatial_contract_findings, spatial_contract_verified
from shared.script_preflight import check_layout_presence
from step01_script_gen.cross_field_checks import _sandwich_issues
from step01_script_gen.quality_issues import collect_structured_issues


def _e(name, *, presence="present", on_screen=True, reason=None, region="R1", space="V",
       occluded_by=None):
    entry = {"name": name, "on_screen": on_screen, "position": "画中", "pose": "站立",
             "gaze_target": "无", "props": []}
    if presence is not None:
        entry["presence"] = presence
    if reason is not None:
        entry["visibility_reason"] = reason
    if occluded_by is not None:
        entry["occluded_by"] = occluded_by
    if region is not None:
        entry["support"] = {"id": space, "region_id": region}
    return entry


def _script(shots, *, spaces=None):
    spaces = spaces if spaces is not None else [
        {"id": "V", "name": "甲空间", "scene_object": "物体甲",
         "regions": [{"id": "R1", "name": "区域一"}, {"id": "R2", "name": "区域二"}]},
        {"id": "V2", "name": "乙空间", "scene_object": "物体甲",
         "regions": [{"id": "R1", "name": "区域一"}, {"id": "R2", "name": "区域二"}]},
    ]
    return {
        "spatial_contract": {"version": 1, "spaces": spaces},
        "scene_objects": {"物体甲": {"length_m": 6, "width_m": 1.5}},
        "shots": shots,
    }


def _shot(index, ff, lf, *, kfs=None, cont=None, trans=None, coverage=None):
    shot = {"index": index, "frame_layouts": {"ff": ff, "lf": lf, "kfs": kfs or []},
            "keyframes": [{"desc": "关键帧"} for _ in (kfs or [])]}
    if cont is not None:
        shot["spatial_continuity"] = cont
    if trans is not None:
        shot["spatial_transitions"] = trans
    if coverage is not None:
        shot["frame_coverage"] = coverage
    return shot


def _hard(script):
    return [f["code"] for f in spatial_contract_findings(script) if f["severity"] == "hard"]


def _codes(script):
    return [(f["code"], f["severity"]) for f in spatial_contract_findings(script)]


def _tr(name, start, end, frm, to, event="情节依据：离开"):
    return {"name": name, "start": start, "end": end, "from": frm, "to": to, "event": event}


# ---------------------------------------------------------------------------
# 合法路径：画外在场不是离场
# ---------------------------------------------------------------------------

def test_legal_offscreen_present_person_passes():
    s1 = _shot(1, ff=[_e("A", region="R1"), _e("B", region="R2")],
               lf=[_e("A", region="R1"), _e("B", region="R2")])
    off = _e("B", on_screen=False, reason="outside_frame", region="R2")
    s2 = _shot(
        2,
        ff=[_e("A", region="R1"), dict(off)],
        lf=[_e("A", region="R1"), dict(off)],
        cont={"mode": "continuous", "prev_shot": 1},
        coverage={"ff": {"coverage": "partial", "space_id": "V",
                         "included_regions": ["R1"], "excluded_regions": ["R2"]},
                  "lf": {"coverage": "partial", "space_id": "V",
                         "included_regions": ["R1"], "excluded_regions": ["R2"]}},
    )
    s = _script([s1, s2])
    assert _hard(s) == []
    assert spatial_contract_verified(s)


def test_legal_occlusion_and_time_jump_pass():
    s1 = _shot(1, ff=[_e("A", region="R1"), _e("B", region="R1")],
               lf=[_e("A", region="R1"), _e("B", region="R1")])
    occ = _e("B", on_screen=False, reason="occluded", occluded_by="某遮挡物", region="R1")
    s2 = _shot(2, ff=[_e("A", region="R1"), dict(occ)], lf=[_e("A", region="R1"), dict(occ)],
               cont={"mode": "continuous", "prev_shot": 1})
    s3 = _shot(3, ff=[_e("A", region="R2")], lf=[_e("A", region="R2")],
               cont={"mode": "reset", "basis": "时间跳跃：章内转场"})
    assert _hard(_script([s1, s2, s3])) == []


def test_no_contract_is_not_judged_and_not_verified():
    s = {"shots": [_shot(1, ff=[_e("A", presence=None)], lf=[_e("A", presence=None)])]}
    assert spatial_contract_findings(s) == []
    assert not spatial_contract_verified(s)


# ---------------------------------------------------------------------------
# 拒收：确定性矛盾（字段级）
# ---------------------------------------------------------------------------

def test_missing_presence_under_v1_is_hard():
    s = _script([_shot(1, ff=[_e("A", presence=None)], lf=[_e("A", region="R1")])])
    assert "spatial_presence_missing" in _hard(s)


def test_absent_but_on_screen_conflicts():
    s = _script([_shot(1, ff=[_e("A", presence="absent", on_screen=True)], lf=[])])
    assert "spatial_presence_conflict" in _hard(s)


def test_present_offscreen_without_reason_is_hard():
    s = _script([_shot(1, ff=[_e("A", on_screen=False)], lf=[])])
    assert "spatial_visibility_reason_missing" in _hard(s)


def test_present_offscreen_unknown_reason_is_advisory_only():
    s = _script([_shot(1, ff=[_e("A", on_screen=False, reason="unknown")], lf=[])])
    assert _hard(s) == []
    assert ("spatial_visibility_unverified", "advisory") in _codes(s)


def test_occluded_without_occluder_is_hard():
    s = _script([_shot(1, ff=[_e("A", on_screen=False, reason="occluded")], lf=[])])
    assert "spatial_occluder_missing" in _hard(s)


def test_present_without_space_id_is_hard():
    s = _script([_shot(1, ff=[_e("A", region=None)], lf=[])])
    assert "spatial_support_missing" in _hard(s)


def test_full_frame_rejects_unexplained_offscreen_person():
    s = _script([_shot(
        1,
        ff=[_e("A", region="R1"), _e("B", on_screen=False, reason="outside_frame", region="R2")],
        lf=[],
        coverage={"ff": {"coverage": "full", "space_id": "V",
                         "included_regions": ["R1", "R2"], "excluded_regions": []}},
    )])
    assert "spatial_offscreen_in_full_frame" in _hard(s)


def test_excluded_region_must_not_show_visible_person():
    s = _script([_shot(
        1, ff=[_e("A", region="R2")], lf=[],
        coverage={"ff": {"coverage": "partial", "space_id": "V",
                         "included_regions": ["R1"], "excluded_regions": ["R2"]}},
    )])
    assert "spatial_excluded_region_visible" in _hard(s)


def test_exclusion_applies_only_to_its_own_space():
    """V 排除 R2；人物实际在 V2/R2，不应被 V 的排除规则误判。"""
    s = _script([_shot(
        1, ff=[_e("A", region="R2", space="V2")], lf=[],
        coverage={"ff": {"coverage": "partial", "space_id": "V",
                         "included_regions": ["R1"], "excluded_regions": ["R2"]}},
    )])
    assert _hard(s) == []


def test_full_coverage_cannot_exclude_regions():
    s = _script([_shot(
        1, ff=[_e("A", region="R1")], lf=[],
        coverage={"ff": {"coverage": "full", "space_id": "V",
                         "included_regions": ["R1"], "excluded_regions": ["R2"]}},
    )])
    assert "spatial_coverage_contradiction" in _hard(s)


def test_unknown_region_and_space_references_are_rejected():
    assert "spatial_ref_unknown" in _hard(_script([_shot(1, ff=[_e("A", region="R9")], lf=[])]))
    assert "spatial_ref_unknown" in _hard(
        _script([_shot(1, ff=[_e("A", region="R1", space="X")], lf=[])]))


def test_scene_object_must_exist_and_space_ids_unique():
    spaces = [{"id": "V", "scene_object": "不存在的物体", "regions": [{"id": "R1"}]}]
    assert "spatial_scene_object_unknown" in _hard(_script([], spaces=spaces))
    dup = [{"id": "V1", "regions": [{"id": "R1"}]}, {"id": "V1", "regions": []}]
    assert "spatial_space_invalid" in _hard(_script([], spaces=dup))


def test_same_kind_spaces_keep_distinct_identity():
    spaces = [
        {"id": "V1", "scene_object": "物体甲", "regions": [{"id": "R1"}]},
        {"id": "V2", "scene_object": "物体甲", "regions": [{"id": "R1"}]},
    ]
    assert _hard(_script([], spaces=spaces)) == []


# ---------------------------------------------------------------------------
# 拒收：跨镜与同镜的状态改变必须有合法转移
# ---------------------------------------------------------------------------

def test_cross_space_move_without_transition_is_rejected():
    """同区域号 R1 但空间实例不同：位置改变，必须有转移。"""
    s1 = _shot(1, ff=[_e("A", region="R1", space="V")], lf=[_e("A", region="R1", space="V")])
    s2 = _shot(2, ff=[_e("A", region="R1", space="V2")], lf=[_e("A", region="R1", space="V2")],
               cont={"mode": "continuous", "prev_shot": 1})
    assert "spatial_transition_missing" in _hard(_script([s1, s2]))


def test_continuous_shot_dropping_person_needs_transition():
    s1 = _shot(1, ff=[_e("A", region="R1"), _e("B", region="R2")],
               lf=[_e("A", region="R1"), _e("B", region="R2")])
    s2 = _shot(2, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")],
               cont={"mode": "continuous", "prev_shot": 1})
    assert "spatial_transition_missing" in _hard(_script([s1, s2]))


def test_legal_transition_covers_leaving_at_first_frame():
    s1 = _shot(1, ff=[_e("A", region="R1"), _e("B", region="R2")],
               lf=[_e("A", region="R1"), _e("B", region="R2")])
    gone = _e("B", presence="absent", on_screen=False, region=None)
    s2 = _shot(
        2,
        ff=[_e("A", region="R1"), dict(gone)],
        lf=[_e("A", region="R1"), dict(gone)],
        cont={"mode": "continuous", "prev_shot": 1},
        trans=[_tr("B", "prev", "ff", "V:R2", "absent")],
    )
    assert _hard(_script([s1, s2])) == []


def test_transition_from_future_frame_does_not_excuse_first_frame_loss():
    """尾帧写了 B 离开，但首帧已经消失：起止帧与状态不符，必须拒收。"""
    s1 = _shot(1, ff=[_e("A", region="R1"), _e("B", region="R2")],
               lf=[_e("A", region="R1"), _e("B", region="R2")])
    gone = _e("B", presence="absent", on_screen=False, region=None)
    s2 = _shot(
        2,
        ff=[_e("A", region="R1"), dict(gone)],
        lf=[_e("A", region="R1"), dict(gone)],
        cont={"mode": "continuous", "prev_shot": 1},
        trans=[_tr("B", "ff", "lf", "V:R2", "absent")],
    )
    hard = _hard(_script([s1, s2]))
    assert "spatial_transition_missing" in hard  # prev→ff 段没有覆盖转移
    assert "spatial_transition_mismatch" in hard  # ff→lf 段起止状态相同，记录不成立


def test_same_shot_disappearance_between_ff_and_lf_needs_transition():
    gone = _e("B", presence="absent", on_screen=False, region=None)
    s = _script([_shot(1, ff=[_e("A", region="R1"), _e("B", region="R2")],
                       lf=[_e("A", region="R1"), dict(gone)])])
    assert "spatial_transition_missing" in _hard(s)


def test_transition_with_wrong_states_is_rejected():
    s1 = _shot(1, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")])
    s2 = _shot(2, ff=[_e("A", region="R2")], lf=[_e("A", region="R2")],
               cont={"mode": "continuous", "prev_shot": 1},
               trans=[_tr("A", "prev", "ff", "V:R2", "V:R2")])
    assert "spatial_transition_mismatch" in _hard(_script([s1, s2]))


def test_transition_requires_event_and_valid_frames():
    s = _script([_shot(1, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")],
                       trans=[{"name": "A", "start": "ff", "end": "lf", "from": "V:R1",
                               "to": "V:R1"}])])
    assert "spatial_transition_invalid" in _hard(s)
    s2 = _script([_shot(1, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")],
                        trans=[_tr("A", "lf", "ff", "V:R1", "V:R1")])])
    assert "spatial_transition_invalid" in _hard(s2)


# ---------------------------------------------------------------------------
# 结构化引用：非法值须报 finding，不得抛异常
# ---------------------------------------------------------------------------

def test_malformed_prev_shot_values_become_findings_not_exceptions():
    for bad in ([], {}, True, "1", None):
        s = _script([
            _shot(1, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")]),
            _shot(2, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")],
                  cont={"mode": "continuous", "prev_shot": bad}),
        ])
        hard = _hard(s)
        assert "spatial_continuity_invalid" in hard, bad


def test_prev_shot_must_be_earlier_and_exist():
    s = _script([
        _shot(1, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")],
              cont={"mode": "continuous", "prev_shot": 2}),
        _shot(2, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")]),
    ])
    assert "spatial_continuity_invalid" in _hard(s)
    s2 = _script([_shot(1, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")],
                        cont={"mode": "continuous", "prev_shot": 9})])
    assert "spatial_continuity_prev_unknown" in _hard(s2)


def test_reset_requires_basis():
    s = _script([_shot(1, ff=[_e("A", region="R1")], lf=[], cont={"mode": "reset"})])
    assert "spatial_reset_basis_missing" in _hard(s)


# ---------------------------------------------------------------------------
# S03：检查器入口与既有连戏门禁口径
# ---------------------------------------------------------------------------

def test_collect_structured_issues_reports_spatial_finding_with_location():
    s = _script([_shot(1, ff=[_e("A", presence="absent", on_screen=True)], lf=[])])
    issues, failed, _ = collect_structured_issues(
        s, blocking_categories=set(), video_only_categories=set(),
        checklist_runner=lambda script: {"results": {}})
    assert not failed
    spatial = [i for i in issues if i.code == "spatial_presence_conflict"]
    assert spatial and spatial[0].severity == "hard"
    assert spatial[0].shot_id == 1 and spatial[0].entity_id == "A"
    assert spatial[0].frame_id == "ff"


def _mid_offscreen_shot(reason="outside_frame"):
    off = _e("B", on_screen=False, reason=reason, region="R2")
    return _shot(
        1,
        ff=[_e("A", region="R1"), _e("B", region="R2")],
        lf=[_e("A", region="R1"), _e("B", region="R2")],
        kfs=[[_e("A", region="R1"), _e("B", region="R2")],
             [_e("A", region="R1"), dict(off)],
             [_e("A", region="R1"), _e("B", region="R2")]],
    )


def test_verified_contract_lets_offscreen_present_person_pass_gap_checks():
    s = _script([_mid_offscreen_shot()])
    assert spatial_contract_verified(s)
    assert check_layout_presence(s["shots"][0], verified=True) == []
    assert _sandwich_issues(s["shots"][0], 1, verified=True) == []


def test_unverified_presence_does_not_excuse_gap():
    """没有空间契约时，presence=present 不能豁免原有空洞检查。"""
    shot = _mid_offscreen_shot()
    assert [i.entity_id for i in _sandwich_issues(shot, 1)] == ["B"]
    assert check_layout_presence(shot) != []
    assert check_layout_presence(shot, verified=False) != []


def test_unverified_script_with_bogus_presence_still_reports_through_checker():
    """端到端：脚本无 spatial_contract，仅在中间帧加 presence/on_screen=false。"""
    shot = _mid_offscreen_shot()
    shot["index"] = 1
    script = {"shots": [shot]}
    issues, _failed, _ = collect_structured_issues(
        script, blocking_categories=set(), video_only_categories=set(),
        checklist_runner=lambda s: {"results": {}})
    assert any(i.code == "frame_presence_gap" and i.entity_id == "B" for i in issues)


def test_verified_script_removes_the_gap_end_to_end():
    script = _script([_mid_offscreen_shot()])
    issues, _failed, _ = collect_structured_issues(
        script, blocking_categories=set(), video_only_categories=set(),
        checklist_runner=lambda s: {"results": {}})
    assert not [i for i in issues if i.code in ("frame_presence_gap", "layout_presence_gap")]


def test_sandwich_gap_still_flags_person_who_really_left_without_transit():
    shot = _shot(
        1,
        ff=[_e("A", region="R1"), _e("B", region="R2")],
        lf=[_e("A", region="R1"), _e("B", region="R2")],
        kfs=[[_e("A", region="R1"), _e("B", presence="absent", on_screen=False, region=None)]],
    )
    assert [i.entity_id for i in _sandwich_issues(shot, 1, verified=True)] == ["B"]


# ---------------------------------------------------------------------------
# S02：严格 schema 声明与读取往返
# ---------------------------------------------------------------------------

def test_frame_schema_declares_spatial_fields_as_optional():
    from _text_gen.deepseek_schema import _FRAME_SPEC_ITEM
    props = _FRAME_SPEC_ITEM["properties"]
    for key in ("presence", "visibility_reason", "occluded_by", "support"):
        assert key in props
        assert key not in _FRAME_SPEC_ITEM["required"]
    assert props["presence"]["enum"] == ["present", "absent", "unknown"]
    assert props["visibility_reason"]["enum"] == ["outside_frame", "occluded", "unknown"]


def test_spatial_fields_survive_frame_spec_reader():
    from shared.frame_spec import inspect_frame_spec
    entry = _e("B", on_screen=False, reason="outside_frame", region="R2")
    shot = _shot(1, ff=[entry], lf=[])
    record = inspect_frame_spec(shot, "ff")
    assert record["status"] == "valid"
    got = record["entries"][0]
    assert got["presence"] == "present"
    assert got["visibility_reason"] == "outside_frame"
    assert got["support"] == {"id": "V", "region_id": "R2"}

def test_shot_and_root_schema_declare_spatial_contract_keys():
    from _text_gen.deepseek_schema import _SHOT, _HOOK, SCRIPT_SCHEMA
    for holder in (_SHOT["properties"], _HOOK["properties"]):
        for key in ("spatial_continuity", "frame_coverage", "spatial_transitions"):
            assert key in holder
            assert key not in _SHOT["required"]
    root = SCRIPT_SCHEMA["schema"]["properties"]
    assert "spatial_contract" in root

# ---------------------------------------------------------------------------
# S04：显式空间上下文，尺寸锚点不再隐式读取正式脚本
# ---------------------------------------------------------------------------

_BOAT = {"物体甲": {"category": "船", "subtype": "窄身舴艋舟", "length_m": 7.0, "width_m": 1.6}}


def test_size_anchor_uses_only_the_explicit_context(monkeypatch):
    from shared import paths
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge import _inject_object_size_anchor

    def _no_formal_read(*a, **k):
        raise AssertionError("不得隐式读取正式脚本")

    monkeypatch.setattr(paths, "script_file", _no_formal_read)
    shot = {"location": "物体甲上", "ff_desc": "近景，甲仰卧船头"}
    ctx = build_spatial_context({"scene_objects": _BOAT})
    out = _inject_object_size_anchor(shot, "近景", spatial_context=ctx)
    assert "长7" in out and "宽1.6" in out


def test_size_anchor_without_context_degrades_and_injects_nothing(monkeypatch):
    from shared import paths
    from shared.vimax_bridge import _inject_object_size_anchor

    def _no_formal_read(*a, **k):
        raise AssertionError("不得隐式读取正式脚本")

    monkeypatch.setattr(paths, "script_file", _no_formal_read)
    shot = {"location": "物体甲上", "ff_desc": "近景"}
    assert _inject_object_size_anchor(shot, "近景") == "近景"


def test_candidate_context_wins_over_formal_sizes():
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge import _inject_object_size_anchor
    shot = {"location": "物体甲上", "ff_desc": "近景"}
    formal = build_spatial_context({"scene_objects": _BOAT})
    cand_objs = {"物体甲": dict(_BOAT["物体甲"], length_m=9.0, width_m=2.0)}
    candidate = build_spatial_context({"scene_objects": cand_objs})
    assert "长7" in _inject_object_size_anchor(shot, "近景", spatial_context=formal)
    out = _inject_object_size_anchor(shot, "近景", spatial_context=candidate)
    assert "长9" in out and "宽2" in out


def test_context_digest_tracks_sizes_and_spaces():
    from shared.spatial_contract import build_spatial_context
    a = build_spatial_context({"scene_objects": _BOAT})
    b = build_spatial_context({"scene_objects": _BOAT})
    assert a["digest"] == b["digest"]
    changed = {"物体甲": dict(_BOAT["物体甲"], width_m=1.7)}
    assert build_spatial_context({"scene_objects": changed})["digest"] != a["digest"]
    spaces_script = {"scene_objects": _BOAT, "spatial_contract": {
        "version": 1, "spaces": [{"id": "V", "name": "甲", "regions": [{"id": "R1", "name": "一"}]}]}}
    assert build_spatial_context(spaces_script)["digest"] != a["digest"]


def test_missing_script_yields_no_context():
    from shared.spatial_contract import build_spatial_context, load_spatial_context
    assert build_spatial_context(None) is None
    assert load_spatial_context("no-such-file-for-s04.json") is None


def test_plan_context_round_trip_and_tamper_detection():
    from shared.spatial_contract import build_spatial_context
    from step02a_frame_gen.execution_plan import _restore_plan_spatial_context
    ctx = build_spatial_context({"scene_objects": _BOAT})
    plan = {"spatial_context": {"digest": ctx["digest"], "contract_version": None,
                                "scene_objects": ctx["scene_objects"], "spaces": []}}
    issues: list = []
    restored = _restore_plan_spatial_context(plan, issues)
    assert issues == [] and restored["digest"] == ctx["digest"]

    plan["spatial_context"]["scene_objects"]["物体甲"]["width_m"] = 9.9
    issues = []
    assert _restore_plan_spatial_context(plan, issues) is None
    assert [i["code"] for i in issues] == ["plan_spatial_context_drift"]

    issues = []
    assert _restore_plan_spatial_context({}, issues) is None
    assert [i["code"] for i in issues] == ["plan_spatial_context_missing"]

# ---------------------------------------------------------------------------
# S05：空间上下文进入帧缓存判据；无关镜头的哈希保持不变
# ---------------------------------------------------------------------------

def test_frame_hash_follows_the_shots_own_size_anchor(tmp_path):
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge_parts.paths_and_cache import _get_frame_content_hash
    shot = {"index": 1, "location": "物体甲上", "main_subject": "甲", "scene": "",
            "ff_desc": "近景，甲仰卧船头", "core_keywords": []}
    base = _get_frame_content_hash(shot, False, [], frame_kind="first_frame")
    same = _get_frame_content_hash(shot, False, [], frame_kind="first_frame",
                                   spatial_context=build_spatial_context({"scene_objects": _BOAT}))
    resized = {"物体甲": dict(_BOAT["物体甲"], width_m=1.9)}
    changed = _get_frame_content_hash(shot, False, [], frame_kind="first_frame",
                                      spatial_context=build_spatial_context({"scene_objects": resized}))
    assert same != base          # 本镜有尺寸行：进入哈希
    assert changed != same       # 尺寸变化必须让旧帧失效


def test_unrelated_object_change_keeps_hash_for_shots_without_size_line():
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge_parts.paths_and_cache import _get_frame_content_hash
    shot = {"index": 2, "location": "院落", "main_subject": "丙", "scene": "",
            "ff_desc": "丙坐在院中", "core_keywords": []}
    a = _get_frame_content_hash(shot, False, [], frame_kind="first_frame",
                                spatial_context=build_spatial_context({"scene_objects": _BOAT}))
    other = {"物体乙": {"category": "车", "length_m": 3.0, "width_m": 1.0}}
    b = _get_frame_content_hash(shot, False, [], frame_kind="first_frame",
                                spatial_context=build_spatial_context({"scene_objects": other}))
    none = _get_frame_content_hash(shot, False, [], frame_kind="first_frame")
    assert a == b == none

def _bound_shot(space="V"):
    """文本只写「船头」、地点不含物体名：文本匹配找不到船，只能靠空间绑定。"""
    return {"index": 5, "location": "湖面", "scene": "", "main_subject": "甲",
            "ff_desc": "近景，甲仰卧船头", "lf_desc": "", "motion_desc": "",
            "frame_layouts": {"ff": [_e("A", region="R1", space=space)], "lf": [], "kfs": []}}


def test_size_anchor_binds_through_support_id_when_text_does_not_name_the_object():
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge import _inject_object_size_anchor
    script = {"scene_objects": _BOAT, "spatial_contract": {"version": 1, "spaces": [
        {"id": "V", "name": "甲", "scene_object": "物体甲", "regions": [{"id": "R1", "name": "一"}]}]}}
    out = _inject_object_size_anchor(_bound_shot(), "近景", spatial_context=build_spatial_context(script))
    assert "长7" in out and "宽1.6" in out


def test_unbound_shot_with_same_text_gets_no_size_from_a_contract_space():
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge import _inject_object_size_anchor
    script = {"scene_objects": _BOAT, "spatial_contract": {"version": 1, "spaces": [
        {"id": "V", "name": "甲", "scene_object": "物体甲", "regions": [{"id": "R1", "name": "一"}]}]}}
    shot = _bound_shot(space="OTHER")
    # 引用了未登记的空间实例是非法绑定，不能当作“没有绑定”降级为文本匹配
    from shared.spatial_contract import SpatialBindingError
    with pytest.raises(SpatialBindingError):
        _inject_object_size_anchor(shot, "近景", spatial_context=build_spatial_context(script),
                                   frame_id="ff")


def test_binding_to_missing_scene_object_injects_nothing():
    from shared.spatial_contract import build_spatial_context, bound_scene_object_names
    script = {"scene_objects": {}, "spatial_contract": {"version": 1, "spaces": [
        {"id": "V", "name": "甲", "scene_object": "不存在", "regions": [{"id": "R1", "name": "一"}]}]}}
    ctx = build_spatial_context(script)
    assert bound_scene_object_names(_bound_shot(), ctx) == ["不存在"]
    from shared.spatial_contract import SpatialBindingError
    from shared.vimax_bridge import _inject_object_size_anchor
    import pytest
    with pytest.raises(SpatialBindingError):
        _inject_object_size_anchor(_bound_shot(), "近景", spatial_context=ctx, frame_id="ff")

# ---------------------------------------------------------------------------
# 审阅修复（2026-12）：按帧尺寸、多空间、转移区间、非法引用、参考策略与阻断
# ---------------------------------------------------------------------------

_VEH = {"甲载具": {"category": "船", "subtype": "甲型", "length_m": 6.0, "width_m": 1.5},
        "乙载具": {"category": "船", "subtype": "乙型", "length_m": 10.0, "width_m": 2.0}}


def _two_space_script(**space_extra):
    return {"scene_objects": _VEH, "spatial_contract": {"version": 1, "spaces": [
        {"id": "V1", "name": "甲", "scene_object": "甲载具", "regions": [{"id": "R1", "name": "一"}],
         **space_extra},
        {"id": "V2", "name": "乙", "scene_object": "乙载具", "regions": [{"id": "R1", "name": "一"}]},
    ]}}


def _moving_shot():
    """首帧在甲载具 V1，尾帧转到乙载具 V2：同一镜、不同帧绑定不同载具。"""
    ff = [_e("A", region="R1", space="V1")]
    lf = [_e("A", region="R1", space="V2")]
    return {"index": 7, "location": "湖面", "scene": "", "main_subject": "甲",
            "ff_desc": "甲站在船头", "lf_desc": "甲站在另一条船上", "motion_desc": "",
            "frame_layouts": {"ff": ff, "lf": lf, "kfs": []}}


def test_frame_selects_its_own_bound_vehicle_size():
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge import _inject_object_size_anchor
    ctx = build_spatial_context(_two_space_script())
    ff = _inject_object_size_anchor(_moving_shot(), "首帧", spatial_context=ctx, frame_id="ff")
    lf = _inject_object_size_anchor(_moving_shot(), "尾帧", spatial_context=ctx, frame_id="lf")
    assert "长6" in ff and "长10" not in ff
    assert "长10" in lf and "长6" not in lf


def test_one_frame_bound_to_two_spaces_keeps_both_identities():
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge import _inject_object_size_anchor
    shot = _moving_shot()
    shot["frame_layouts"]["ff"] = [_e("A", region="R1", space="V1"),
                                   _e("B", region="R1", space="V2")]
    ctx = build_spatial_context(_two_space_script())
    out = _inject_object_size_anchor(shot, "首帧", spatial_context=ctx, frame_id="ff")
    assert "长6" in out and "长10" in out


def test_transition_spanning_an_intermediate_space_is_rejected():
    """V:R1 → V2:R1 → V:R2：只写首尾 V:R1→V:R2 的记录，途经 V2 必须拒收。"""
    s = _script([_shot(
        1,
        ff=[_e("A", region="R1", space="V")],
        kfs=[[_e("A", region="R1", space="V2")]],
        lf=[_e("A", region="R2", space="V")],
        trans=[_tr("A", "ff", "lf", "V:R1", "V:R2")],
    )])
    assert "spatial_transition_mismatch" in _hard(s)


def test_collapsed_repeats_are_covered_by_one_direct_record():
    """A→A→B→B 可由一条 A→B 覆盖（相邻重复折叠后仍是 A、B）。"""
    s = _script([_shot(
        1,
        ff=[_e("A", region="R1", space="V")],
        kfs=[[_e("A", region="R1", space="V")], [_e("A", region="R2", space="V")]],
        lf=[_e("A", region="R2", space="V")],
        trans=[_tr("A", "ff", "lf", "V:R1", "V:R2")],
    )])
    assert _hard(s) == []


def test_step_by_step_records_cover_a_path_through_another_space():
    s = _script([_shot(
        1,
        ff=[_e("A", region="R1", space="V")],
        kfs=[[_e("A", region="R1", space="V2")]],
        lf=[_e("A", region="R2", space="V")],
        trans=[_tr("A", "ff", "kf0", "V:R1", "V2:R1"),
               _tr("A", "kf0", "lf", "V2:R1", "V:R2")],
    )])
    assert _hard(s) == []


def test_unknown_state_in_span_is_advisory_not_evidence():
    s = _script([_shot(
        1,
        ff=[_e("A", region="R1", space="V")],
        kfs=[[_e("A", presence=None, region=None)]],
        lf=[_e("A", region="R2", space="V")],
        trans=[_tr("A", "ff", "lf", "V:R1", "V:R2")],
    )])
    assert ("spatial_transition_unverified", "advisory") in _codes(s)


def test_list_valued_start_is_a_finding_not_an_exception():
    from shared.spatial_contract import spatial_contract_findings
    s = _script([_shot(1, ff=[_e("A", region="R1")], lf=[_e("A", region="R1")],
                       trans=[{"name": "A", "start": [], "end": "lf", "from": "V:R1",
                               "to": "V:R1", "event": "x"}])])
    codes = [f["code"] for f in spatial_contract_findings(s)]
    assert "spatial_transition_invalid" in codes


def test_invalid_reference_policy_is_a_hard_finding():
    s = _two_space_script(reference="maybe")
    assert "spatial_reference_policy_invalid" in _hard(s)


def _fake_prop_bank(monkeypatch, entries, resolve_ok=True):
    import shared.assets_bank as ab

    class _Bank:
        def __init__(self, *a, **k):
            pass

        def load(self, **k):
            return None

        def get_all_identifiers(self):
            return list(entries)

        def get_prop(self, pid):
            return {"category": "交通工具"} if pid in entries else None

        def resolve_prop(self, pid):
            if not resolve_ok:
                return {"ok": False, "reason": "style"}
            return {"ok": True, "images": {"image": entries[pid]}}

    monkeypatch.setattr(ab, "PropAssetsBank", _Bank)


def test_required_missing_reference_blocks_the_frame(monkeypatch, tmp_path):
    from shared.spatial_contract import build_spatial_context, SpatialBindingError
    from shared.vimax_bridge_parts.contract_and_refs import _collect_space_object_refs
    _fake_prop_bank(monkeypatch, {})
    ctx = build_spatial_context(_two_space_script(reference="required"))
    with pytest.raises(SpatialBindingError):
        _collect_space_object_refs(_moving_shot(), spatial_context=ctx, frame_id="ff")


def test_preferred_missing_reference_degrades_without_blocking(monkeypatch):
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge_parts.contract_and_refs import _collect_space_object_refs
    _fake_prop_bank(monkeypatch, {})
    ctx = build_spatial_context(_two_space_script())
    assert _collect_space_object_refs(_moving_shot(), spatial_context=ctx, frame_id="ff") == []


def test_bound_reference_is_resolved_through_the_prop_bank(monkeypatch, tmp_path):
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge_parts.contract_and_refs import _collect_space_object_refs
    img = tmp_path / "boat.png"
    img.write_bytes(b"png")
    _fake_prop_bank(monkeypatch, {"甲载具": str(img)})
    ctx = build_spatial_context(_two_space_script())
    assert _collect_space_object_refs(_moving_shot(), spatial_context=ctx, frame_id="ff") == [str(img)]


def test_text_only_space_takes_no_image(monkeypatch, tmp_path):
    from shared.spatial_contract import build_spatial_context
    from shared.vimax_bridge_parts.contract_and_refs import _collect_space_object_refs
    img = tmp_path / "boat.png"
    img.write_bytes(b"png")
    _fake_prop_bank(monkeypatch, {"甲载具": str(img)})
    ctx = build_spatial_context(_two_space_script(reference="text_only"))
    assert _collect_space_object_refs(_moving_shot(), spatial_context=ctx, frame_id="ff") == []

# ---------------------------------------------------------------------------
# 审阅修复（2026-12-b）：参考容量分配不挤掉人物身份；无物体映射仍校验引用
# ---------------------------------------------------------------------------

def test_optional_space_refs_do_not_displace_portrait_identity():
    from shared.vimax_bridge_parts.contract_and_refs import allocate_frame_refs
    tiers = [("preferred", "s1.png"), ("preferred", "s2.png"), ("preferred", "s3.png")]
    out = allocate_frame_refs(space_tiers=tiers, identity_refs=["p1.png", "p2.png"],
                              other_refs=["ff.png"], limit=3, frame_id="kf0")
    assert "p1.png" in out and "p2.png" in out
    assert len(out) == 3 and out[:2] == ["p1.png", "p2.png"]


def test_required_plus_identity_over_limit_blocks_explicitly():
    from shared.spatial_contract import SpatialBindingError
    from shared.vimax_bridge_parts.contract_and_refs import allocate_frame_refs
    with pytest.raises(SpatialBindingError):
        allocate_frame_refs(space_tiers=[("required", "boat.png")],
                            identity_refs=["p1.png", "p2.png", "p3.png"],
                            other_refs=[], limit=3, frame_id="kf1")


def test_required_space_is_kept_ahead_of_identity_when_it_fits():
    from shared.vimax_bridge_parts.contract_and_refs import allocate_frame_refs
    out = allocate_frame_refs(space_tiers=[("required", "boat.png")],
                              identity_refs=["p1.png"], other_refs=["ff.png", "prop.png"],
                              limit=3, frame_id="kf1")
    assert out[0] == "boat.png" and "p1.png" in out and len(out) == 3


def test_unknown_reference_is_rejected_when_no_object_mapping_exists():
    """v1 契约登记了房间，但没有 scene_object 映射：帧引用未登记空间仍必须拒收。"""
    from shared.spatial_contract import SpatialBindingError, bound_space_specs, build_spatial_context
    script = {"scene_objects": {}, "spatial_contract": {"version": 1, "spaces": [
        {"id": "ROOM", "name": "房间", "regions": [{"id": "R1", "name": "一"}]}]}}
    ctx = build_spatial_context(script)
    shot = {"index": 1, "frame_layouts": {"ff": [], "lf": [], "kfs": [[
        {"name": "甲", "on_screen": True, "presence": "present", "position": "画中",
         "pose": "站立", "gaze_target": "无", "props": [],
         "support": {"id": "UNKNOWN", "region_id": "R1"}}]]}}
    with pytest.raises(SpatialBindingError):
        bound_space_specs(shot, ctx, "kf0")


def test_cut_to_other_space_does_not_turn_omission_into_departure_or_entry():
    from shared.spatial_contract import spatial_contract_findings

    def cut(index, space, person):
        shot = _shot(index, ff=[_e(person, space=space, region="R1")],
                     lf=[_e(person, space=space, region="R1")],
                     cont={"mode": "continuous", "prev_shot": index - 1} if index > 1 else None)
        shot["frame_assets"] = {"ff": [space], "lf": [space]}
        shot["frame_coverage"] = {
            fid: {"coverage": "full", "space_id": space} for fid in ("ff", "lf")}
        return shot

    cutaway = _script([cut(1, "V", "A"), cut(2, "V2", "B"), cut(3, "V", "A")])
    assert not _hard(cutaway)
    cutaway["shots"][1]["frame_coverage"]["ff"] = {"coverage": "unknown"}
    missing = [i for i in spatial_contract_findings(cutaway) if i["code"] == "spatial_transition_missing"]
    assert [i["entity_id"] for i in missing] == ["A"]
    assert "不能推定离场" in missing[0]["message"]


def test_known_space_change_cannot_be_hidden_by_an_unobserved_frame():
    shot = _shot(1, ff=[_e("A", space="V", region="R1")],
                 kfs=[[_e("B", space="V", region="R1")]],
                 lf=[_e("A", space="V2", region="R1")])
    assert "spatial_transition_missing" in _hard(_script([shot]))

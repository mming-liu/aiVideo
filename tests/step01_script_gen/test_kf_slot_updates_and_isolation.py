"""Offline tests for unified kf slot updates and isolated prop_additions rollback."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from step01_script_gen.constraints import world_state as ws
from step01_script_gen.orchestrator import repair_apply, repair_round
from step01_script_gen.repair_fields import FRAME_SLOT_TABLES, normalize_frame_slot_path
from tests.step01_script_gen._repair_test_helpers import complete_shot


def _shot_with_slots(index=1, *, num_kfs=2):
    s = complete_shot(index)
    actor = {
        "name": "乙",
        "presence": "present",
        "on_screen": True,
        "position": "画中",
        "pose": "站立",
        "props": [],
        "support": {"id": "yard"},
    }
    s["keyframes"] = [{"t_sec": float(i + 1), "desc": f"kf{i}-orig"} for i in range(num_kfs)]
    s["frame_layouts"] = {
        "ff": [deepcopy(actor)],
        "lf": [deepcopy(actor)],
        "kfs": [[deepcopy(actor)] for _ in range(num_kfs)],
    }
    s["frame_prop_states"] = {
        "ff": [{"id": "p_orig_ff", "state": "placed"}],
        "lf": [{"id": "p_orig_lf", "state": "placed"}],
        "kfs": [[{"id": f"p_orig_kf{i}", "state": "placed"}] for i in range(num_kfs)],
    }
    s["frame_coverage"] = {
        "ff": {"space_id": "yard", "coverage": "full"},
        "lf": {"space_id": "yard", "coverage": "full"},
        "kfs": [{"space_id": "yard", "coverage": f"kf{i}"} for i in range(num_kfs)],
    }
    s["frame_assets"] = {
        "ff": ["yard"],
        "lf": ["yard"],
        "kfs": [["yard"] for _ in range(num_kfs)],
    }
    return s


def test_normalize_frame_slot_path_covers_all_tables_and_keyframes():
    for table in FRAME_SLOT_TABLES:
        assert normalize_frame_slot_path(f"{table}.kf0") == f"{table}.kfs.0"
        assert normalize_frame_slot_path(f"{table}.kf12.0.props") == f"{table}.kfs.12.0.props"
        assert normalize_frame_slot_path(f"{table}.kfs[2].0.pose") == f"{table}.kfs.2.0.pose"
        assert normalize_frame_slot_path(f"{table}.ff") == f"{table}.ff"
        assert normalize_frame_slot_path(f"{table}.lf") == f"{table}.lf"
        assert normalize_frame_slot_path(f"{table}.kfs") == f"{table}.kfs"
    assert normalize_frame_slot_path("keyframes.kf0.desc") == "keyframes.0.desc"
    assert normalize_frame_slot_path("keyframes[1].desc") == "keyframes.1.desc"


def test_apply_updates_dict_dot_paths_and_slot_merge_for_all_tables():
    shot = _shot_with_slots(1, num_kfs=2)
    repair_apply._apply_updates_dict(shot, {
        "frame_layouts.kf1": [{"name": "乙", "presence": "present", "on_screen": True, "pose": "转身"}],
        "frame_prop_states.kf0": [{"id": "p_new", "state": "held", "holder": "乙"}],
        "frame_coverage.kf1": {"space_id": "yard", "coverage": "partial"},
        "frame_assets.kf0": ["yard", "boat"],
        "keyframes.kf0.desc": "kf0-updated",
    })
    assert shot["frame_layouts"]["kfs"][1][0]["pose"] == "转身"
    assert shot["frame_layouts"]["kfs"][0][0]["pose"] == "站立"
    assert shot["frame_prop_states"]["kfs"][0] == [{"id": "p_new", "state": "held", "holder": "乙"}]
    assert shot["frame_prop_states"]["kfs"][1] == [{"id": "p_orig_kf1", "state": "placed"}]
    assert shot["frame_coverage"]["kfs"][1] == {"space_id": "yard", "coverage": "partial"}
    assert shot["frame_coverage"]["kfs"][0] == {"space_id": "yard", "coverage": "kf0"}
    assert shot["frame_assets"]["kfs"][0] == ["yard", "boat"]
    assert shot["frame_assets"]["kfs"][1] == ["yard"]
    assert shot["keyframes"][0]["desc"] == "kf0-updated"
    assert shot["keyframes"][1]["desc"] == "kf1-orig"
    for table in FRAME_SLOT_TABLES:
        assert set(shot[table].keys()) == {"ff", "lf", "kfs"}

    # Local dict merge preserves untouched ff/lf/kfs slots.
    repair_apply._apply_updates_dict(shot, {
        "frame_layouts": {"kf0": [{"name": "乙", "presence": "present", "on_screen": True, "pose": "蹲下"}], "lf": []},
        "frame_prop_states": {"ff": [], "kf1": [{"id": "p_kf1_new", "state": "placed"}]},
    })
    assert shot["frame_layouts"]["kfs"][0][0]["pose"] == "蹲下"
    assert shot["frame_layouts"]["kfs"][1][0]["pose"] == "转身"
    assert shot["frame_layouts"]["lf"] == []
    assert len(shot["frame_layouts"]["ff"]) == 1
    assert shot["frame_prop_states"]["ff"] == []
    assert shot["frame_prop_states"]["kfs"][1] == [{"id": "p_kf1_new", "state": "placed"}]
    assert len(shot["frame_prop_states"]["lf"]) == 1


@pytest.mark.parametrize("bad_updates", [
    {"frame_prop_states.kf9": []},
    {"frame_layouts.kf2": []},
    {"frame_coverage.kf5": {}},
    {"frame_assets.kf3": []},
    {"keyframes.kf9.desc": "bad"},
    {"frame_layouts": {"kfs": [], "kf0": []}},
    {"frame_prop_states": {"unknown_slot": []}},
    {"frame_layouts.bad_slot": []},
    {"nonexistent.field": 1},
])
def test_apply_updates_dict_rejects_invalid_or_oob_paths_explicitly(bad_updates):
    shot = _shot_with_slots(1, num_kfs=2)
    with pytest.raises(ValueError):
        repair_apply._apply_updates_dict(shot, bad_updates)


def test_apply_shot_replacements_rejects_bad_update_without_affecting_other_shots():
    s1 = _shot_with_slots(1, num_kfs=2)
    s2 = _shot_with_slots(2, num_kfs=2)
    script = {"shots": [s1, s2]}
    merged, applied, rejected = repair_apply._apply_shot_replacements(
        script,
        [
            {"shot_id": "1", "updates": {"frame_prop_states.kf9": []}},
            {"shot_id": "2", "updates": {"frame_coverage.kf0": {"space_id": "yard", "coverage": "tight"}}},
        ],
        allowed_targets={"shot_1", "shot_2"},
    )
    assert applied == 1
    assert [r["id"] for r in rejected] == ["shot_1"]
    assert merged["shots"][0] == s1
    assert merged["shots"][1]["frame_coverage"]["kfs"][0]["coverage"] == "tight"


def test_check_subject_updates_accepts_normalized_kf_and_rejects_oob():
    shot = _shot_with_slots(1, num_kfs=2)
    repair_apply._check_subject_updates(shot, {
        "frame_layouts.kf0": [{"name": "乙"}],
        "keyframes.kf1.desc": "新描述",
    })
    with pytest.raises(ValueError):
        repair_apply._check_subject_updates(shot, {"frame_layouts.kf2": [{"name": "乙"}]})
    with pytest.raises(ValueError):
        repair_apply._check_subject_updates(shot, {"keyframes.kf2.desc": "越界"})


def test_shot19_kf0_kf1_prop_addition_commits_cleanly(monkeypatch):
    novel = "甲遗落灯笼，后来乙提着红灯笼站在岸边。"
    s1 = complete_shot(1)
    s1.update(
        narration_segment="甲遗落灯笼，",
        timecode={"start": 0.0, "end": 6.0},
        keyframes=[],
        frame_layouts={"ff": [{"name": "甲", "presence": "present", "on_screen": True, "support": {"id": "yard"}}], "lf": [], "kfs": []},
        frame_prop_states={"ff": [{"id": "p_lantern", "state": "lost"}], "lf": [], "kfs": []},
        frame_coverage={"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}, "kfs": []},
        frame_assets={"ff": ["yard"], "lf": ["yard"], "kfs": []},
    )
    s19 = _shot_with_slots(19, num_kfs=2)
    s19["narration_segment"] = "后来乙提着红灯笼站在岸边。"
    s19["timecode"] = {"start": 6.0, "end": 12.0}
    s19["frame_layouts"]["kfs"][0][0].pop("support", None)
    s19["frame_coverage"] = {
        "ff": {"coverage": "unknown"},
        "lf": {"coverage": "unknown"},
        "kfs": [{"coverage": "unknown"}, {"coverage": "unknown"}],
    }
    s19["frame_prop_states"] = {
        "ff": [],
        "lf": [],
        "kfs": [
            [{"id": "p_lantern", "state": "held", "holder": "乙"}],
            [{"id": "p_lantern", "state": "held", "holder": "乙"}],
        ],
    }
    draft = {
        "spatial_contract": {"version": 1, "spaces": [{"id": "yard", "kind": "area", "name": "院"}]},
        "props": [{"id": "p_lantern", "name": "灯笼"}],
        "shots": [s1, s19],
    }

    def native(doc):
        return ws.spatial_admission_findings(doc) + ws.replay_world_state(doc)["findings"]

    payload = {
        "shot_replacements": [{
            "shot_id": "19",
            "updates": {
                "frame_layouts.kf0": [{"name": "乙", "presence": "present", "on_screen": True, "position": "画中", "pose": "提灯", "props": ["红灯笼"], "support": {"id": "yard"}}],
                "frame_layouts.kf1": [{"name": "乙", "presence": "present", "on_screen": True, "position": "画中", "pose": "提灯", "props": ["红灯笼"], "support": {"id": "yard"}}],
                "frame_prop_states.kf0": [{"id": "p_lantern_19", "state": "held", "holder": "乙"}],
                "frame_prop_states.kf1": [{"id": "p_lantern_19", "state": "held", "holder": "乙"}],
            },
        }],
        "prop_additions": [{"id": "p_lantern_19", "name": "红灯笼"}],
    }
    monkeypatch.setattr(repair_round._msc, "_collect_repair_warnings", lambda doc, _: {"issues": native(doc)})
    monkeypatch.setattr(
        repair_round._mrt, "create_service",
        lambda *_: SimpleNamespace(generate=lambda _req: SimpleNamespace(success=True, text=json.dumps(payload, ensure_ascii=False), usage=None)),
    )
    diag = []
    result = repair_round._repair_shot_warnings(draft, novel, max_rounds=1, repair_diag=diag)
    decision = next(row for row in diag if row["kind"] == "per_shot_commit")
    assert decision["accepted_targets"] == ["shot_19"]
    assert [p["id"] for p in result["props"]] == ["p_lantern", "p_lantern_19"]
    assert result["shots"][1]["frame_prop_states"]["kfs"][0][0]["id"] == "p_lantern_19"
    assert result["shots"][1]["frame_prop_states"]["kfs"][1][0]["id"] == "p_lantern_19"


def test_invalid_prop_addition_does_not_block_other_valid_shots_or_next_round(monkeypatch):
    novel = "甲在院中站立。乙在船头。丙在岸边。丁在门前。"
    narrs = ["甲在院中站立。", "乙在船头。", "丙在岸边。", "丁在门前。"]
    shots = []
    for idx in (1, 2, 3, 4):
        sh = _shot_with_slots(idx, num_kfs=1)
        sh["narration_segment"] = narrs[idx - 1]
        sh["timecode"] = {"start": 6.0 * (idx - 1), "end": 6.0 * idx}
        sh["time_of_day"] = "day" if idx < 2 else "night"
        sh["frame_prop_states"] = {"ff": [], "lf": [], "kfs": [[]]}
        sh["frame_coverage"] = {
            "ff": {"coverage": "unknown"},
            "lf": {"coverage": "unknown"},
            "kfs": [{"coverage": "unknown"}],
        }
        shots.append(sh)
    # Shot 4 has a witnessed lost->held prop reappearance, while shots 1-3 have time_of_day/desc issues.
    shots[0]["frame_prop_states"]["ff"] = [{"id": "p_old", "state": "lost"}]
    shots[3]["frame_prop_states"]["ff"] = [{"id": "p_old", "state": "held", "holder": "乙"}]
    draft = {
        "spatial_contract": {"version": 1, "spaces": [{"id": "yard", "kind": "area", "name": "院"}]},
        "props": [{"id": "p_old", "name": "灯笼"}],
        "shots": shots,
    }

    def collect(doc, _):
        issues = ws.spatial_admission_findings(doc) + ws.replay_world_state(doc)["findings"]
        for sh in doc["shots"]:
            if sh.get("ff_desc") != "fixed":
                issues.append({
                    "code": "test_fix_needed", "severity": "hard",
                    "shot_id": str(sh["index"]), "field_path": "ff_desc",
                })
        return {"issues": issues}

    calls = {"n": 0}
    round1_payload = {
        "shot_replacements": [
            {"shot_id": "1", "updates": {"ff_desc": "fixed"}},
            {"shot_id": "2", "updates": {"ff_desc": "fixed"}},
            {"shot_id": "3", "updates": {"ff_desc": "fixed"}},
            # Shot 4 uses an invalid prop_addition (label not in novel excerpt).
            {"shot_id": "4", "updates": {"ff_desc": "fixed", "frame_prop_states.ff": [{"id": "p_bad_4", "state": "held", "holder": "乙"}]}},
        ],
        "prop_additions": [{"id": "p_bad_4", "name": "不存在的道具"}],
    }
    round2_payload = {
        "shot_replacements": [
            {"shot_id": "4", "updates": {"ff_desc": "fixed", "frame_prop_states.ff": []}},
        ],
    }

    def generate(_req):
        calls["n"] += 1
        body = round1_payload if calls["n"] == 1 else round2_payload
        return SimpleNamespace(success=True, text=json.dumps(body, ensure_ascii=False), usage=None)

    monkeypatch.setattr(repair_round._msc, "_collect_repair_warnings", collect)
    monkeypatch.setattr(repair_round._mrt, "create_service", lambda *_: SimpleNamespace(generate=generate))
    diag = []
    result = repair_round._repair_shot_warnings(draft, novel, max_rounds=2, repair_diag=diag)

    decisions = [row for row in diag if row["kind"] == "per_shot_commit"]
    assert len(decisions) == 2
    assert set(decisions[0]["accepted_targets"]) == {"shot_1", "shot_2", "shot_3"}
    assert "shot_4" in decisions[0]["rejected_targets"] or any(
        r["id"] == "shot_4" for r in decisions[0]["invalid_replacements"]
    )
    assert decisions[1]["accepted_targets"] == ["shot_4"]
    assert calls["n"] == 2
    assert result["shots"][0]["ff_desc"] == "fixed"
    assert result["shots"][3]["frame_prop_states"]["ff"] == []
    assert [p["id"] for p in result["props"]] == ["p_old"]


def test_narrow_prop_split_not_blocked_by_extra_top_level_prop_additions(monkeypatch):
    novel = "甲遗落木盒，后来乙提着布包走近。他说：“请留步。”"
    s1 = complete_shot(1)
    s1.update(
        narration_segment="甲遗落木盒，",
        timecode={"start": 0.0, "end": 6.0},
        keyframes=[],
        frame_layouts={"ff": [{"name": "甲", "presence": "present", "on_screen": True, "support": {"id": "yard"}}], "lf": [], "kfs": []},
        frame_prop_states={"ff": [{"id": "old", "state": "lost"}], "lf": [], "kfs": []},
        frame_coverage={"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}, "kfs": []},
        frame_assets={"ff": ["yard"], "lf": ["yard"], "kfs": []},
    )
    s2 = complete_shot(2)
    s2.update(
        narration_segment="后来乙提着布包走近。他说：“请留步。”",
        timecode={"start": 6.0, "end": 12.0},
        keyframes=[],
        frame_layouts={"ff": [{"name": "乙", "presence": "present", "on_screen": True, "props": ["木盒"], "support": {"id": "yard"}}], "lf": [], "kfs": []},
        frame_prop_states={"ff": [{"id": "old", "state": "held", "holder": "乙"}], "lf": [], "kfs": []},
        frame_coverage={"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}, "kfs": []},
        frame_assets={"ff": ["yard"], "lf": ["yard"], "kfs": []},
    )
    draft = {
        "spatial_contract": {"version": 1, "spaces": [{"id": "yard", "kind": "area", "name": "院"}]},
        "props": [{"id": "old", "name": "木盒"}],
        "shots": [s1, s2],
    }
    payload = {
        "shot_replacements": [
            {"shot_id": "2", "prop_split": {"old_id": "old", "frames": ["ff"], "new_prop": {"id": "new_bag", "name": "布包"}}},
        ],
        "prop_additions": [{"id": "stray_extra", "name": "多余道具"}],
    }
    monkeypatch.setattr(
        repair_round._msc, "_collect_repair_warnings",
        lambda doc, _: {"issues": ws.spatial_admission_findings(doc) + ws.replay_world_state(doc)["findings"]},
    )
    monkeypatch.setattr(
        repair_round._mrt, "create_service",
        lambda *_: SimpleNamespace(generate=lambda _req: SimpleNamespace(success=True, text=json.dumps(payload, ensure_ascii=False), usage=None)),
    )
    diag = []
    result = repair_round._repair_shot_warnings(draft, novel, max_rounds=1, repair_diag=diag)
    decision = next(row for row in diag if row["kind"] == "per_shot_commit")
    assert decision["accepted_targets"] == ["shot_2"]
    assert [p["id"] for p in result["props"]] == ["old", "new_bag"]
    assert result["shots"][1]["frame_prop_states"]["ff"][0]["id"] == "new_bag"


def test_same_old_id_second_prop_addition_succeeds_after_first_rolls_back():
    from step01_script_gen.orchestrator import repair_props

    novel_s2 = "乙在院中。"
    novel_s3 = "丙提着布包。"
    s1 = complete_shot(1)
    s1.update(
        timecode={"start": 0.0, "end": 6.0},
        keyframes=[],
        frame_layouts={"ff": [{"name": "甲", "presence": "present", "on_screen": True, "support": {"id": "yard"}}], "lf": [], "kfs": []},
        frame_prop_states={"ff": [{"id": "old", "state": "lost"}], "lf": [], "kfs": []},
        frame_coverage={"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}, "kfs": []},
        frame_assets={"ff": ["yard"], "lf": ["yard"], "kfs": []},
    )
    s2 = complete_shot(2)
    s2.update(
        timecode={"start": 6.0, "end": 12.0},
        keyframes=[],
        frame_layouts={"ff": [{"name": "乙", "presence": "present", "on_screen": True, "props": ["不存在的包"], "support": {"id": "yard"}}], "lf": [], "kfs": []},
        frame_prop_states={"ff": [{"id": "old", "state": "held", "holder": "乙"}], "lf": [], "kfs": []},
        frame_coverage={"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}, "kfs": []},
        frame_assets={"ff": ["yard"], "lf": ["yard"], "kfs": []},
    )
    s3 = complete_shot(3)
    s3.update(
        timecode={"start": 12.0, "end": 18.0},
        keyframes=[],
        frame_layouts={"ff": [{"name": "丙", "presence": "present", "on_screen": True, "props": ["布包"], "support": {"id": "yard"}}], "lf": [], "kfs": []},
        frame_prop_states={"ff": [{"id": "old", "state": "held", "holder": "丙"}], "lf": [], "kfs": []},
        frame_coverage={"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}, "kfs": []},
        frame_assets={"ff": ["yard"], "lf": ["yard"], "kfs": []},
    )
    before = {
        "spatial_contract": {"version": 1, "spaces": [{"id": "yard", "kind": "area", "name": "院"}]},
        "props": [{"id": "old", "name": "木盒"}],
        "shots": [s1, s2, s3],
    }
    candidate = deepcopy(before)
    candidate["shots"][1]["frame_prop_states"]["ff"][0]["id"] = "bad_2"
    candidate["shots"][2]["frame_prop_states"]["ff"][0]["id"] = "good_3"

    witnesses = repair_props.addition_witnesses(
        before, ws.replay_world_state(before)["findings"], ("shot_2", "shot_3"),
    )
    owners, rolled_back, rejected, _stripped = repair_props.stage_prop_additions_isolated(
        before,
        candidate,
        [{"id": "bad_2", "name": "不存在的包"}, {"id": "good_3", "name": "布包"}],
        witnesses,
        {"shot_2", "shot_3"},
        {"shot_2": novel_s2, "shot_3": novel_s3},
    )
    assert rolled_back == {"shot_2"}
    assert [r["id"] for r in rejected] == ["shot_2"]
    assert owners == {"good_3": "shot_3"}
    assert [p["id"] for p in candidate["props"]] == ["old", "good_3"]
    assert candidate["shots"][1] == before["shots"][1]
    assert candidate["shots"][2]["frame_prop_states"]["ff"][0]["id"] == "good_3"

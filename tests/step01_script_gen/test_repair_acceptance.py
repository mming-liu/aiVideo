# -*- coding: utf-8 -*-
"""Phase 1 按镜独立提交（Per-Shot Commit）与 3 项确定性同步核心单测."""
from __future__ import annotations

import copy
import json

from step01_script_gen.constraints.context import ConstraintContext
from step01_script_gen.constraints.group_actor_continuity import GroupActorContinuityConstraint
from step01_script_gen.orchestrator.repair_accept import evaluate_per_shot_commit
from step01_script_gen.orchestrator.repair_round import (
    _apply_repair_deterministic_syncs,
    _repair_shot_warnings,
)


def _shot(index: int, *, prompt: str = "中景，甲立于船头",
          ff_pose: str = "站立", dur: float = 5.0,
          bad_tag: str = "") -> dict:
    return {
        "index": index,
        "duration": dur,
        "duration_sec": dur,
        "narration_segment": f"第{index}镜台词。",
        "subtitle": f"第{index}镜字幕。",
        "scene": "江面",
        "location": "画舫船头",
        "main_subject": "甲",
        "prompt": f"{prompt}{bad_tag}",
        "ff_desc": "甲立于船头",
        "lf_desc": "甲望向江面",
        "motion_desc": f"0-{dur:g}秒：甲立于船头望向江面",
        "keyframes": [],
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True, "position": "画中",
                    "pose": ff_pose, "gaze_target": "画左", "props": []}],
            "lf": [{"name": "甲", "on_screen": True, "position": "画中",
                    "pose": "望向江面", "gaze_target": "画左", "props": []}],
            "kfs": [],
        },
        "char_layout": [{"name": "甲", "position": "画中", "role": "主"}],
    }


def _collect_by_tags(script: dict) -> dict:
    issues = []
    shots_map = {}
    for s in script.get("shots") or []:
        sid = str(s["index"])
        p = str(s.get("prompt") or "")
        if "[BAD_A]" in p:
            issues.append({
                "code": "det_bad_a", "severity": "hard", "shot_id": sid,
                "frame_id": "", "entity_id": "", "field_path": "prompt",
                "message": "存在 BAD_A",
            })
            shots_map.setdefault(f"shot_{sid}", []).append("[det_bad_a] 存在 BAD_A")
        if "[BAD_B]" in p:
            issues.append({
                "code": "det_bad_b", "severity": "hard", "shot_id": sid,
                "frame_id": "", "entity_id": "", "field_path": "prompt",
                "message": "存在 BAD_B",
            })
            shots_map.setdefault(f"shot_{sid}", []).append("[det_bad_b] 存在 BAD_B")
        if "[NEW_HARD]" in p:
            issues.append({
                "code": "det_new_hard", "severity": "hard", "shot_id": sid,
                "frame_id": "", "entity_id": "", "field_path": "prompt",
                "message": "新增硬错 NEW_HARD",
            })
            shots_map.setdefault(f"shot_{sid}", []).append("[det_new_hard] 新增硬错")
    return {"_has_hard": bool(issues), "shots": shots_map, "issues": issues}


def test_per_shot_commit_keeps_good_shot_when_sibling_introduces_new_blocking():
    """核心用例：shot 1 blocking 减少（2->0, new=0）且 shot 2 新增阻塞（1->2, new=1）
    -> 独立接收 shot 1，仅回退 shot 2（彻底废除整轮全撤）.
    """
    before = {"shots": [
        _shot(1, bad_tag="[BAD_A][BAD_B]"),
        _shot(2, bad_tag="[BAD_A]"),
    ]}
    after = copy.deepcopy(before)
    after["shots"][0]["prompt"] = "中景，甲立于船头（已修好）"
    after["shots"][1]["prompt"] = "中景，甲立于船头[NEW_HARD]"

    dec = evaluate_per_shot_commit(
        before, after, ["shot_1", "shot_2"],
        collect_fn=_collect_by_tags,
    )
    assert dec["accepted"] is True
    assert dec["reason"] == "partial_accept"
    assert dec["accepted_targets"] == ["shot_1"]
    assert dec["rejected_targets"] == ["shot_2"]
    assert dec["resolved_count"] == 2
    assert dec["script"]["shots"][0]["prompt"] == "中景，甲立于船头（已修好）"
    assert dec["script"]["shots"][1]["prompt"] == before["shots"][1]["prompt"]


def test_per_shot_commit_handles_audit_only_and_no_net_reduction():
    """纯模型审计目标（before=0）修改且 0 新增通过；未净减少（1->1）仅回退该镜."""
    before = {"shots": [_shot(1), _shot(2, bad_tag="[BAD_A]")]}
    after = copy.deepcopy(before)
    after["shots"][0]["prompt"] = "中景，甲正身立于船头"
    after["shots"][1]["prompt"] = "中景，甲微侧立于船头[BAD_A]"

    dec = evaluate_per_shot_commit(
        before, after, ["shot_1", "shot_2"],
        collect_fn=_collect_by_tags,
    )
    assert dec["accepted"] is True
    assert dec["accepted_targets"] == ["shot_1"]
    assert dec["rejected_targets"] == ["shot_2"]
    assert dec["per_shot"]["shot_1"]["reason"] == "audit_target_clean"
    assert dec["per_shot"]["shot_2"]["reason"] == "no_net_reduction"


def test_partial_rollback_recomputes_timecode_continuously():
    """部分按镜回退后必须按最终时长重算 timecode/timeline，不得出现时间轴断层.

    回归：好镜按新时长（5.0 -> 8.0s）排、坏镜回退到旧版本（旧 timecode 5.0-10.0），
    结果 shot1 0-8、shot2 5-10 重叠；且 `timeline_consistency` 是 hard 门，
    会把断层记成新增全局阻塞并连带剥离已修好的好镜。
    """
    from step01_script_gen.timecode import write_timeline_from_durations

    before = {"hook": None, "shots": [_shot(1, dur=5.0), _shot(2, dur=5.0, bad_tag="[BAD_A]")]}
    write_timeline_from_durations(before)
    assert before["shots"][1]["timecode"] == {"start": 5.0, "end": 10.0}

    after = copy.deepcopy(before)
    after["shots"][0]["duration"] = 8.0
    after["shots"][0]["duration_sec"] = 8.0
    after["shots"][1]["prompt"] = "中景，甲立于船头[NEW_HARD]"
    write_timeline_from_durations(after)

    dec = evaluate_per_shot_commit(
        before, after, ["shot_1", "shot_2"],
        collect_fn=_collect_by_tags,
    )
    assert dec["accepted_targets"] == ["shot_1"]
    assert dec["rejected_targets"] == ["shot_2"]

    script = dec["script"]
    assert script["shots"][0]["duration_sec"] == 8.0
    assert script["shots"][1]["duration_sec"] == 5.0  # 坏镜已回退旧时长
    # 关键断言：坏镜 timecode 必须按回退后的时长接在好镜之后，而不是保留旧 5-10
    assert script["shots"][0]["timecode"] == {"start": 0.0, "end": 8.0}
    assert script["shots"][1]["timecode"] == {"start": 8.0, "end": 13.0}
    assert [e["start"] for e in script["timeline"]] == [0.0, 8.0]
    assert script["total_duration"] == 13.0


def test_three_deterministic_syncs_and_no_group_actor_in_repair_loop():
    """修复轮仅做 3 项确定性同步（duration/char_layout/role_anchor 散发失物清洗），
    不跑 group_actor_continuity 猜测型重写.
    """
    shot1 = _shot(1, dur=6.0)
    shot1["prompt"] = "[甲: 瓜子脸，高挽云鬓，斜插步摇，青衣] 甲披头散发转身。群演哄笑"
    shot1["ff_desc"] = "甲披头散发站在船头，群演们哄笑"
    shot1["frame_layouts"]["ff"] = [
        {"name": "甲", "on_screen": True, "position": "画右",
         "pose": "散发立姿", "gaze_target": "画左", "props": []},
    ]
    shot1["char_layout"] = []
    script = {
        "shots": [shot1],
        "characters": [{"identifier": "甲", "static_features": "瓜子脸，高挽云鬓，斜插步摇，青衣"}],
        "hook": None,
    }

    _apply_repair_deterministic_syncs(script, changed_tids={"shot_1"})

    # 1. duration / duration_sec + timecode 同步
    assert script["shots"][0]["duration"] == 6.0
    assert script["shots"][0]["duration_sec"] == 6.0
    assert script["shots"][0]["timecode"] == {"start": 0.0, "end": 6.0}
    # 2. char_layout 从 frame_layouts 派生更新 position
    assert script["shots"][0]["char_layout"][0]["position"] == "画右"
    # 3. role_anchor 清洗散发状态下的发饰前缀词（保留青衣/脸型）
    assert "云鬓" not in script["shots"][0]["prompt"]
    assert "步摇" not in script["shots"][0]["prompt"]
    assert "青衣" in script["shots"][0]["prompt"]
    # group_actor_continuity 退出修复轮：不得在 is_in_repair_loop=True 时补入群体条目
    ctx = ConstraintContext.from_script(script, is_in_repair_loop=True)
    repairs = GroupActorContinuityConstraint().apply(ctx)
    assert repairs == []
    assert [e["name"] for e in script["shots"][0]["frame_layouts"]["ff"]] == ["甲"]

    # 且修复后的镜头在 finalize(repair_shot_indices={1}) 时同样受保护不被重建
    ctx_final = ConstraintContext.from_script(script, is_final_pass=True, repair_shot_indices={1})
    assert GroupActorContinuityConstraint().apply(ctx_final) == []


def test_repair_shot_warnings_per_shot_commit_end_to_end(monkeypatch):
    """端到端 _repair_shot_warnings：1 镜修好、2 镜引入新阻塞 → 返回保留 1 镜修改并仅回退 2 镜."""
    import step01_script_gen.main as m

    s1 = _shot(1, bad_tag="[BAD_A]")
    s2 = _shot(2, bad_tag="[BAD_A]")
    base = {"shots": [s1, s2], "hook": None, "fps": 24, "total_duration": 10.0}

    rep1 = copy.deepcopy(s1)
    rep1["prompt"] = "中景，甲立于船头（修复完成）"
    rep2 = copy.deepcopy(s2)
    rep2["prompt"] = "中景，甲立于船头[NEW_HARD]"

    class _Resp:
        success = True
        error = ""
        truncated = False
        usage = {"output_tokens": 100, "reasoning_tokens": 20, "total_tokens": 200}
        text = json.dumps({
            "shot_replacements": [
                {"shot_id": "1", "shot": rep1},
                {"shot_id": "2", "shot": rep2},
            ],
            "hook_replacement": None,
        }, ensure_ascii=False)

    class _Svc:
        def generate(self, req):
            return _Resp()

    monkeypatch.setattr(m, "create_service", lambda *a, **k: _Svc())
    monkeypatch.setattr(m, "_collect_repair_warnings", lambda s, nt="": _collect_by_tags(s))
    monkeypatch.setattr(m, "resolve_model_prompt_profile", lambda *a, **k: ("", "SYS"))

    diag = []
    eff = {}
    out = _repair_shot_warnings(
        base, "", max_rounds=1, repair_diag=diag, effect_state=eff,
    )
    assert out["shots"][0]["prompt"] == "中景，甲立于船头（修复完成）"
    assert out["shots"][1]["prompt"] == s2["prompt"]
    assert eff["repaired_shot_indices"] == {1}
    tx = [d for d in diag if d.get("kind") == "per_shot_commit"]
    assert tx and tx[0]["accepted_targets"] == ["shot_1"]
    assert tx[0]["rejected_targets"] == ["shot_2"]

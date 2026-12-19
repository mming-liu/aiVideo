"""R5-C: 首次语义终审无损输入精简与离线请求体拆解测试."""
from __future__ import annotations

import json

from step01_script_gen import audit


def _sample_script() -> dict:
    return {
        "total_duration": 18.0,
        "hook": {
            "index": 0,
            "duration_sec": 4.0,
            "main_subject": "主角甲",
            "ff_desc": "巷口夜雨",
            "lf_desc": "回头看门",
            "motion_desc": "推门进院",
            "prompt": "雨夜推门",
            "clip_transition": None,
            "context_bridge": None,
            "dialogue_windows": [],
            "narration_windows": [],
            "frame_prop_states": {},
            "internal_debug_blob": "不应进入送审载荷的内部调试字段" * 20,
        },
        "shots": [
            {
                "index": 1,
                "duration_sec": 7.0,
                "main_subject": "主角甲",
                "ff_desc": "庭院石阶站立",
                "lf_desc": "举起木匣",
                "motion_desc": "弯腰拾起木匣",
                "prompt": "主角甲拾起木匣",
                "scene": "庭院",
                "location": "石阶前",
                "clip_transition": None,
                "context_bridge": None,
                "plan_refs": ["F1", "B1"],
                "speech": [{"speaker": "主角甲", "text": "东西在这里。"}],
                "dialogue_windows": [{"start": 0.5, "end": 2.5, "text": "东西在这里。"}],
                "narration_windows": [],
                "narration_segment": "",
                "frame_prop_states": {},
                "spatial_transitions": [],
                "extra_unlisted_field": "不应进入送审",
            },
            {
                "index": 2,
                "duration_sec": 7.0,
                "main_subject": "配角乙",
                "ff_desc": "廊下站立",
                "lf_desc": "点头应声",
                "motion_desc": "上前接过木匣",
                "prompt": "配角乙接过木匣",
                "scene": "庭院",
                "location": "廊下",
                "clip_transition": "cut",
                "context_bridge": "tight_continuous",
                "plan_refs": ["F2", "B2"],
                "frame_layouts": {"ff": [{"name": "配角乙", "on_screen": True}]},
                "keyframes": [{"t": 3.5, "desc": "伸手接匣"}],
                "speech": [{"speaker": "配角乙", "text": "交给我。"}],
                "dialogue_windows": [],
                "narration_windows": [],
                "frame_assets": None,
            },
        ],
    }


def _sample_plan() -> dict:
    return {
        "required_facts": ["F1: 主角甲拾起木匣", "F2: 配角乙接过木匣"],
        "shot_beats": [{"id": "B1", "summary": "拾匣"}, {"id": "B2", "summary": "接匣"}],
        "dialogue_lines": [{"id": "D1", "speaker": "主角甲", "text": "东西在这里。"}],
    }


def test_r5c_compact_shot_drops_empty_optionals_but_keeps_explicit_null_bridges():
    script = _sample_script()
    compact = audit._compact_script(script)

    shot1 = compact["shots"][0]
    assert shot1["index"] == 1
    assert shot1["plan_refs"] == ["F1", "B1"]
    assert shot1["speech"] == [{"speaker": "主角甲", "text": "东西在这里。"}]
    assert shot1["dialogue_windows"] == [{"start": 0.5, "end": 2.5, "text": "东西在这里。"}]
    # 衔接字段必须显式保留 null 语义
    assert "clip_transition" in shot1 and shot1["clip_transition"] is None
    assert "context_bridge" in shot1 and shot1["context_bridge"] is None
    # 空可选字段被无损剥离，非白名单字段不进入送审
    assert "narration_windows" not in shot1
    assert "narration_segment" not in shot1
    assert "frame_prop_states" not in shot1
    assert "spatial_transitions" not in shot1
    assert "extra_unlisted_field" not in shot1

    # hook 同步走 _compact_audit_shot，剥离内部冗余字段且保留正文
    assert compact["hook"]["main_subject"] == "主角甲"
    assert "internal_debug_blob" not in compact["hook"]
    assert "dialogue_windows" not in compact["hook"]
    assert compact["body_duration"] == 14.0
    assert compact["hook_duration"] == 4.0


def test_r5c_compact_shot_preserves_falsy_zero_and_false_values():
    shot = {
        "index": 0,
        "duration_sec": 0.0,
        "main_subject": "主角甲",
        "ff_desc": "画面",
        "lf_desc": "画面",
        "motion_desc": "画面",
        "prompt": "画面",
        "clip_transition": None,
        "context_bridge": None,
        "subtitle": False,
    }
    compact = audit._compact_audit_shot(shot, director=False)
    assert compact["index"] == 0
    assert compact["duration_sec"] == 0.0
    assert compact["subtitle"] is False


def test_r5c_prompt_uses_compact_json_and_reduces_bytes():
    script = _sample_script()
    plan = _sample_plan()
    meta = {"chapter": "chapter_004", "episode": 4}
    prompt = audit.build_audit_prompt("夜雨庭院，主角甲拾起木匣交给配角乙。", plan, script, metadata=meta)

    # 元数据不再使用 indent=2 多行展开
    assert json.dumps(meta, ensure_ascii=False, separators=(",", ":")) in prompt
    assert '  "chapter":' not in prompt
    # 关键语义字段完整保留
    assert "东西在这里。" in prompt
    assert "配角乙" in prompt
    assert "tight_continuous" in prompt
    assert "internal_debug_blob" not in prompt


def test_r5c_cost_breakdown_and_verify_only_compatibility():
    script = _sample_script()
    plan = _sample_plan()
    full_bd = audit.audit_prompt_cost_breakdown("原文内容", plan, script)
    assert full_bd["mode"] == "full"
    assert full_bd["shot_count"] == 2
    assert full_bd["total"]["bytes"] > full_bd["user_prompt"]["bytes"] > 0
    assert full_bd["script"]["bytes"] > 0
    assert full_bd["plan"]["bytes"] > 0

    verify_bd = audit.audit_prompt_cost_breakdown(
        "原文内容",
        plan,
        script,
        verify_only=True,
        changed_shots={1},
        pending_issues=[{"code": "FACT_MISSING", "shot_id": "1", "message": "缺事实"}],
    )
    assert verify_bd["mode"] == "verify_only"
    assert verify_bd["total"]["bytes"] > 0

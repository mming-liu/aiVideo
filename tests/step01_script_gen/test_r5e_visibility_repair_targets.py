"""R5-E 收口: 可见性与画外命名泄漏门禁的 repair_targets 完整性测试."""
from __future__ import annotations

from shared.spatial_contract import spatial_contract_findings
from step01_script_gen.quality_issues import _offscreen_name_leak_issues


def test_spatial_visibility_reason_missing_emits_frame_layout_repair_target():
    script = {
        "spatial_contract": {"version": 1, "spaces": {}},
        "shots": [
            {
                "index": 4,
                "frame_layouts": {
                    "ff": [
                        {
                            "name": "主角甲",
                            "presence": "present",
                            "on_screen": True,
                            "support": {"kind": "ground"},
                        }
                    ],
                    "lf": [
                        {
                            "name": "主角甲",
                            "presence": "present",
                            "on_screen": False,
                            "support": {"kind": "ground"},
                        }
                    ],
                },
            }
        ],
    }
    findings = spatial_contract_findings(script)
    hit = [f for f in findings if f.get("code") == "spatial_visibility_reason_missing"]
    assert len(hit) == 1
    assert hit[0]["shot_id"] == 4
    assert hit[0]["frame_id"] == "lf"
    assert hit[0]["repair_targets"] == [{"shot_id": "4", "field_path": "frame_layouts.lf"}]
    assert "on_screen" in hit[0]["message"]


def test_offscreen_name_leak_includes_frame_layouts_in_repair_targets():
    shot = {
        "index": 4,
        "ff_desc": "主角甲站在土坡上",
        "lf_desc": "主角甲双手搭膝，神情平静",
        "prompt": "主角甲在土坡上停手坐定",
        "frame_layouts": {
            "ff": [{"name": "主角甲", "on_screen": True}],
            "lf": [{"name": "主角甲", "on_screen": False}],
        },
    }
    script = {"characters": [{"identifier": "主角甲"}], "shots": [shot]}
    issues = _offscreen_name_leak_issues(script, shot, 4)
    lf_hits = [i for i in issues if i.code == "offscreen_character_name_leak" and i.frame_id == "lf"]
    assert len(lf_hits) == 1
    assert lf_hits[0].repair_targets == [
        {"shot_id": "4", "field_path": "lf_desc"},
        {"shot_id": "4", "field_path": "frame_layouts.lf"},
    ]

    # prompt 级画外命名泄漏同样包含 frame_layouts 修复目标
    shot_prompt_only = {
        "index": 5,
        "ff_desc": "空旷土坡",
        "lf_desc": "空旷土坡",
        "prompt": "主角甲在土坡上转身",
        "frame_layouts": {
            "ff": [{"name": "主角甲", "on_screen": False}],
            "lf": [{"name": "主角甲", "on_screen": False}],
        },
    }
    script2 = {"characters": [{"identifier": "主角甲"}], "shots": [shot_prompt_only]}
    issues2 = _offscreen_name_leak_issues(script2, shot_prompt_only, 5)
    p_hits = [i for i in issues2 if i.code == "offscreen_character_name_leak" and i.field_path == "prompt"]
    assert len(p_hits) == 1
    assert p_hits[0].repair_targets == [
        {"shot_id": "5", "field_path": "prompt"},
        {"shot_id": "5", "field_path": "frame_layouts"},
    ]

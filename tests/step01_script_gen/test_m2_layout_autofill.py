# -*- coding: utf-8 -*-
"""M2.1：ff/lf/kfs 在场角色布局确定性补齐."""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _script():
    return {
        "characters": [{"identifier": "阿甲"}, {"identifier": "阿乙"}],
        "shots": [{
            "index": 1,
            "ff_desc": "阿甲画左站立，阿乙在画右",
            "lf_desc": "阿甲画右坐下",
            "frame_layouts": {
                "ff": [{"name": "阿乙", "on_screen": True, "pose": "站立",
                        "position": "画右", "props": [],
                        "support": {"id": "boat_1", "kind": "小船", "surface": "船板"},
                        "states": ["站立"]}],
                "lf": [],
                "kfs": [],
            },
            "keyframes": [{"desc": "阿甲转身，阿乙看着他"}],
        }],
    }


def test_autofill_ff_lf_kfs():
    from step01_script_gen.main import _sync_missing_onscreen_layout_entries
    script = _script()
    assert _sync_missing_onscreen_layout_entries(script) == 4
    shot = script["shots"][0]
    ff = [e["name"] for e in shot["frame_layouts"]["ff"]]
    lf = [e["name"] for e in shot["frame_layouts"]["lf"]]
    kf = [e["name"] for e in shot["frame_layouts"]["kfs"][0]]
    assert ff == ["阿乙", "阿甲"]
    assert lf == ["阿甲"]
    assert kf == ["阿甲", "阿乙"]
    jia = shot["frame_layouts"]["ff"][1]
    assert jia["support"]["id"] == "boat_1"
    assert jia["on_screen"] is True


def test_negation_context_is_not_filled():
    from step01_script_gen.main import _sync_missing_onscreen_layout_entries
    script = _script()
    script["shots"][0]["ff_desc"] = "空无一人，不见阿甲，只有阿乙在画右"
    before = len(script["shots"][0]["frame_layouts"]["ff"])
    _sync_missing_onscreen_layout_entries(script)
    assert len(script["shots"][0]["frame_layouts"]["ff"]) == before


def test_gaze_object_is_not_autofilled_and_seat_not_borrowed():
    """S14 M04：视线/指向的宾语不是在场证据；补齐条目不借用别人的座位."""
    from step01_script_gen.main import _sync_missing_onscreen_layout_entries
    seat = {"id": "t1", "kind": "方桌", "surface": "桌左侧长凳"}
    script = {"characters": [{"identifier": "阿甲"}, {"identifier": "阿乙"}],
              "shots": [{"index": 1, "ff_desc": "阿甲坐于画左，目光射向画中偏左的阿乙",
                         "lf_desc": "阿甲右手指向画右，阿乙在画右起身", "keyframes": [],
                         "frame_layouts": {
                             "ff": [{"name": "阿甲", "on_screen": True, "position": "画左",
                                     "support": seat}],
                             "lf": [{"name": "阿甲", "on_screen": True, "position": "画左",
                                     "support": seat}], "kfs": []}}]}
    _sync_missing_onscreen_layout_entries(script)
    lay = script["shots"][0]["frame_layouts"]
    assert [e["name"] for e in lay["ff"]] == ["阿甲"]
    added = [e for e in lay["lf"] if e["name"] == "阿乙"]
    assert added and added[0]["support"] == {"id": "t1", "kind": "方桌"}


def test_prompt_positive_onscreen_autofills_missing_frames_and_syncs_char_layout():
    """P1-2：prompt 明确写出已注册角色肯定在场、frame_layouts 漏登记 → 自动补齐并同步 char_layout."""
    from step01_script_gen.main import _sync_missing_onscreen_layout_entries
    from step01_script_gen.quality_issues import collect_structured_issues

    script = {
        "characters": [{"identifier": "阿甲"}, {"identifier": "阿乙"}],
        "shots": [{
            "index": 9,
            "duration_sec": 5.0,
            "prompt": "夜色江畔，阿甲立于船尾，阿乙仰卧船头",
            "ff_desc": "夜色江畔，阿甲立于船尾，微风吹动衣袍",
            "lf_desc": "夜色江畔，阿甲仍立于船尾，俯身持桨",
            "motion_desc": "0-5秒：阿甲立于船尾俯身持桨",
            "keyframes": [{"t_sec": 2.5, "stage": "climax", "desc": "阿甲微倾身"}],
            "char_layout": [{"name": "阿甲", "position": "船尾", "facing": "面向画面内"}],
            "frame_layouts": {
                "ff": [{"name": "阿甲", "on_screen": True, "position": "船尾",
                        "support": {"id": "boat_1", "kind": "木船", "surface": "船尾甲板"}}],
                "lf": [{"name": "阿甲", "on_screen": True, "position": "船尾",
                        "support": {"id": "boat_1", "kind": "木船", "surface": "船尾甲板"}}],
                "kfs": [[{"name": "阿甲", "on_screen": True, "position": "船尾",
                          "support": {"id": "boat_1", "kind": "木船", "surface": "船尾甲板"}}]],
            },
        }],
    }
    added = _sync_missing_onscreen_layout_entries(script)
    assert added == 3
    shot = script["shots"][0]
    for bucket in (shot["frame_layouts"]["ff"], shot["frame_layouts"]["lf"],
                   shot["frame_layouts"]["kfs"][0]):
        yi = [e for e in bucket if e["name"] == "阿乙"]
        assert len(yi) == 1 and yi[0]["on_screen"] is True
        assert yi[0]["position"] == "船头"
        assert yi[0]["support"] == {"id": "boat_1", "kind": "木船"}
    cl = {c["name"]: c for c in shot["char_layout"]}
    assert "阿乙" in cl and cl["阿乙"]["position"] == "船头"
    # 幂等：第二遍不再修改
    assert _sync_missing_onscreen_layout_entries(script) == 0
    issues, failed, _ = collect_structured_issues(
        script, set(), set(), checklist_runner=lambda _s: {"results": {}})
    assert not failed
    codes = {i.code for i in issues}
    assert "offscreen_character_name_leak" not in codes
    assert "frame_presence_gap" not in codes
    assert "static_subject_frame_gap" not in codes


def test_explicit_offscreen_false_is_never_overwritten():
    """P1-2 反例：帧中已显式标 on_screen=false 时绝不覆盖，保留 offscreen_character_name_leak."""
    from step01_script_gen.main import _sync_missing_onscreen_layout_entries
    from step01_script_gen.quality_issues import collect_structured_issues

    script = {
        "characters": [{"identifier": "阿甲"}, {"identifier": "阿乙"}],
        "shots": [{
            "index": 16,
            "duration_sec": 5.0,
            "prompt": "船头夜色，阿甲站立，阿乙仰卧船头",
            "ff_desc": "船头夜色，阿甲站立，阿乙仰卧船头",
            "lf_desc": "船头夜色，阿甲站立，阿乙仰卧船头",
            "frame_layouts": {
                "ff": [{"name": "阿甲", "on_screen": True, "position": "船尾"},
                       {"name": "阿乙", "on_screen": False, "position": "船头"}],
                "lf": [{"name": "阿甲", "on_screen": True, "position": "船尾"},
                       {"name": "阿乙", "on_screen": False, "position": "船头"}],
                "kfs": [],
            },
        }],
    }
    assert _sync_missing_onscreen_layout_entries(script) == 0
    assert script["shots"][0]["frame_layouts"]["ff"][1]["on_screen"] is False
    assert script["shots"][0]["frame_layouts"]["lf"][1]["on_screen"] is False
    issues, _, _ = collect_structured_issues(
        script, set(), set(), checklist_runner=lambda _s: {"results": {}})
    assert any(i.code == "offscreen_character_name_leak" and i.entity_id == "阿乙"
               for i in issues)


def test_offscreen_voice_and_unregistered_keep_leak_blocking():
    """P1-2 反例：真正画外音/未现身/未注册角色绝不补齐，保留 offscreen_character_name_leak."""
    from step01_script_gen.main import _sync_missing_onscreen_layout_entries
    from step01_script_gen.quality_issues import collect_structured_issues

    for bad_prompt in (
        "船头夜色，阿甲立于船尾，画外传来阿乙的呼喊",
        "船头夜色，阿甲立于船尾，阿乙的声音从画面外传来",
        "船头夜色，阿甲立于船尾，阿乙在画面外等候",
    ):
        script = {
            "characters": [{"identifier": "阿甲"}, {"identifier": "阿乙"}],
            "shots": [{
                "index": 20,
                "duration_sec": 5.0,
                "prompt": bad_prompt,
                "ff_desc": "船头夜色，阿甲立于船尾",
                "lf_desc": "船头夜色，阿甲低头张望",
                "frame_layouts": {
                    "ff": [{"name": "阿甲", "on_screen": True, "position": "船尾"}],
                    "lf": [{"name": "阿甲", "on_screen": True, "position": "船尾"}],
                    "kfs": [],
                },
            }],
        }
        assert _sync_missing_onscreen_layout_entries(script) == 0, bad_prompt
        issues, _, _ = collect_structured_issues(
            script, set(), set(), checklist_runner=lambda _s: {"results": {}})
        assert any(i.code == "offscreen_character_name_leak" and i.entity_id == "阿乙"
                   for i in issues), bad_prompt

    # 未注册角色即使出现在 prompt/ff_desc 也不自动补齐
    unreg = {
        "characters": [{"identifier": "阿甲"}],
        "shots": [{
            "index": 21,
            "duration_sec": 5.0,
            "prompt": "船头夜色，阿甲与路人甲同框",
            "ff_desc": "船头夜色，阿甲立于船尾，路人甲立于船头",
            "lf_desc": "船头夜色，阿甲立于船尾",
            "frame_layouts": {
                "ff": [{"name": "阿甲", "on_screen": True, "position": "船尾"}],
                "lf": [{"name": "阿甲", "on_screen": True, "position": "船尾"}],
                "kfs": [],
            },
        }],
    }
    assert _sync_missing_onscreen_layout_entries(unreg) == 0


def test_project_for_commit_syncs_prompt_onscreen_and_char_layout(monkeypatch):
    """P1-2 真实提交投影入口：project_for_commit 自动补齐 prompt 在场角色并同步 char_layout."""
    import step01_script_gen.main as m
    monkeypatch.setenv("STEP01_LAYOUT_AUTOFILL", "1")
    script = {
        "title": "t",
        "characters": [{"identifier": "阿甲"}, {"identifier": "阿乙"}],
        "hook": None,
        "shots": [{
            "index": 1,
            "duration_sec": 5.0,
            "duration": 5.0,
            "prompt": "[中景] 夜色船头，阿甲立于船尾，阿乙仰卧船头",
            "ff_desc": "夜色船头，阿甲立于船尾，衣摆微动",
            "lf_desc": "夜色船头，阿甲仍立于船尾，低头俯视",
            "motion_desc": "0-2秒：阿甲立于船尾；2-5秒：阿甲低头俯视",
            "narration_segment": "",
            "subtitle": "",
            "main_subject": "阿甲",
            "scene": "江面",
            "location": "船头",
            "keyframes": [{"desc": "阿甲微低头", "stage": "approach", "t_sec": 2.5}],
            "char_layout": [{"name": "阿甲", "position": "船尾", "facing": "面向画面内"}],
            "frame_layouts": {
                "ff": [{"name": "阿甲", "on_screen": True, "position": "船尾",
                        "pose": "站立", "gaze_target": "画面内", "props": []}],
                "lf": [{"name": "阿甲", "on_screen": True, "position": "船尾",
                        "pose": "站立", "gaze_target": "画面内", "props": []}],
                "kfs": [[{"name": "阿甲", "on_screen": True, "position": "船尾",
                          "pose": "低头", "gaze_target": "画面内", "props": []}]],
            },
        }],
    }
    projected, errs = m.project_for_commit(script, "", label="pytest-p1-2")
    assert errs == []
    shot = projected["shots"][0]
    for bucket in (shot["frame_layouts"]["ff"], shot["frame_layouts"]["lf"],
                   shot["frame_layouts"]["kfs"][0]):
        assert any(e["name"] == "阿乙" and e["on_screen"] is True for e in bucket)
    assert any(c["name"] == "阿乙" for c in shot["char_layout"])


def test_parse_response_derives_char_layout_when_model_omits_it():
    """Phase 4-2：模型 JSON 不含 char_layout ⇒ parse_response 由 frame_layouts.ff 派生.

    生成 schema / 提示词已不再要求模型手写 char_layout（唯一事实源是 frame_layouts）。
    该用例锁死「缺字段不被拒收 + 派生结果与 ff 布局一致」。
    """
    import json

    from shared.frame_spec import derive_char_layout
    from step01_script_gen.validation import parse_response

    raw_shot = {
        "index": 1,
        "scene": "江面",
        "location": "船头",
        "main_subject": "阿甲",
        "prompt": "夜色船头，阿甲站立",
        "motion_desc": "0-3秒：阿甲站立",
        "ff_desc": "夜色船头，阿甲站立",
        "lf_desc": "夜色船头，阿甲仍在船头站立",
        "narration_segment": "",
        "subtitle": "",
        "duration": 3.0,
        "duration_sec": 3.0,
        "keyframes": [],
        "frame_layouts": {
            "ff": [{"name": "阿甲", "on_screen": True, "position": "画中",
                    "pose": "站立", "gaze_target": "画左", "props": []}],
            "lf": [{"name": "阿甲", "on_screen": True, "position": "画中",
                    "pose": "站立", "gaze_target": "画左", "props": []}],
            "kfs": [],
        },
    }
    raw = {"title": "t", "characters": [{"identifier": "阿甲"}],
           "shots": [raw_shot]}
    assert "char_layout" not in json.dumps(raw, ensure_ascii=False)

    out = parse_response(json.dumps(raw, ensure_ascii=False), "")
    shot = out["shots"][0]
    # parse 后可能有约束修复（补 surface/pose、facing 归一），派生视图核名单/站位结构即可
    assert shot["char_layout"], "char_layout 应已由 ff 派生"
    ff_onscreen = [e["name"] for e in shot["frame_layouts"]["ff"] if e.get("on_screen")]
    assert [c["name"] for c in shot["char_layout"]] == ff_onscreen
    assert shot["char_layout"][0]["position"] == "画中"
    assert derive_char_layout(shot)  # 派生入口仍可用（消费方兼容）


def test_autofill_pose_stops_before_other_character_and_avoids_dangling_tail():
    """补齐 pose 时不在他角色衣着片段处截断成「…与」，也不跨人串词."""
    from step01_script_gen.main import _sync_missing_onscreen_layout_entries

    script = {
        "characters": [
            {"identifier": "甲"},
            {"identifier": "乙"},
            {"identifier": "丙"},
            {"identifier": "丁"},
            {"identifier": "戊"},
        ],
        "shots": [{
            "index": 1,
            "prompt": (
                "昏暗室内，丙（高大男子，深色长袍）居画左前倾桌面。"
                "背景虚化，甲青色衣角与乙团花衫轮廓分列画中与画右。"
                "角落里，丁双手抱臂且指节泛白站立而等待与身旁的戊一同离开"
            ),
            "ff_desc": "丙居画左前倾桌面。",
            "lf_desc": "丙居画左前倾桌面。",
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "丙", "on_screen": True, "position": "画左", "pose": "端坐"}],
                "lf": [{"name": "丙", "on_screen": True, "position": "画左", "pose": "端坐"}],
                "kfs": [],
            },
        }],
    }
    _sync_missing_onscreen_layout_entries(script)
    by_name = {e["name"]: e for e in script["shots"][0]["frame_layouts"]["lf"]}
    assert by_name["甲"]["pose"] == "青色衣角"
    assert "乙" not in by_name["甲"]["pose"]
    assert not by_name["甲"]["pose"].endswith(("与", "和", "、", "的"))
    assert by_name["乙"]["pose"] == "团花衫轮廓"
    assert not by_name["丁"]["pose"].endswith(("与", "和", "的", "于", "在"))
    assert "戊" not in by_name["丁"]["pose"]


def test_autofill_pose_strips_completed_paren_or_unclosed_paren_and_prefers_visible_clause():
    """前文仅作视线宾语时取后续在场分句；紧接括号外貌块时先剥括号."""
    from step01_script_gen.main import _sync_missing_onscreen_layout_entries

    script = {
        "characters": [{"identifier": "甲"}, {"identifier": "乙"}, {"identifier": "丙"}],
        "shots": [{
            "index": 2,
            "prompt": "甲看向乙，随即乙（神情冷峻）抱臂立于门侧，丙（体态微胖，深青圆领）双手负后而立",
            "ff_desc": "",
            "lf_desc": "",
            "keyframes": [],
            "frame_layouts": {"ff": [], "lf": [], "kfs": []},
        }],
    }
    _sync_missing_onscreen_layout_entries(script)
    by_name = {e["name"]: e for e in script["shots"][0]["frame_layouts"]["ff"]}
    assert by_name["乙"]["pose"] == "抱臂立于门侧"
    assert not by_name["丙"]["pose"].startswith("（")
    assert by_name["丙"]["pose"] == "按本帧描述"

# -*- coding: utf-8 -*-
"""WP1（2026-12-10）：实发 prompt 三处自相矛盾 + QC 账本假 clean_pass 的回归测试.

覆盖的工作包根因（全部使用匿名角色/通用道具，不依赖任何具体作品内容）：

- WP1-1：刺**后**首帧仍被注入「尚未刺中任何人」→ 模型被迫画回持刃/未刺前态；
- WP1-2：道具已嵌入/附着（心口插刃）却仍注入「单独摆放」→ 同帧互斥指令；
  失能角色（仰卧/中刃）仍被写成「手持X」→ 半坐起持物幻觉；
- WP1-3：无武器帧把「徒手空拳、手中禁止握持任何物品」强加到有合法手持物
  （缰绳）的帧 → 与「手持缰绳」同帧互斥；
- QC 账本：结构化硬故障（分身/切边/踩踏）与人数偏差存在时不得记 clean_pass。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.style_prefix import add_image_strict_constraints  # noqa: E402


def _chars() -> list[dict]:
    return [
        {"identifier": "甲", "gender": "male", "static_features": "国字脸，黑发束冠"},
        {"identifier": "乙", "gender": "male", "static_features": "清秀，黑发束髻"},
        {"identifier": "刺客", "gender": "male", "static_features": "瘦削，眼神冷厉"},
    ]


def _base_shot(**over):
    shot = {
        "index": 12,
        "scene": "湖湾",
        "location": "湖湾水面",
        "main_subject": "刺客",
        "ff_desc": "刺客空手扣住船舷，双足蓄势",
        "lf_desc": "水面已不见刺客身影，水花飞溅",
        "motion_desc": "前2秒：刺客倒纵离船；2-4秒：他扎入水中",
        "context_bridge": "承接短刃刺入，刺客抽身遁走",
        "frame_layouts": {"ff": [], "lf": [], "kfs": []},
    }
    shot.update(over)
    return shot


def _prop_script(tmp_path: Path, monkeypatch, props: dict) -> None:
    import shared.paths as paths

    script = tmp_path / "script_result.json"
    script.write_text(json.dumps({"prop_assets": props}, ensure_ascii=False),
                      encoding="utf-8")
    monkeypatch.setattr(paths, "script_file", lambda: script)


# ============================================================================
# WP1-1 威胁源事件状态
# ============================================================================

def test_done_stab_first_frame_drops_pending_stab_wording():
    """刺后首帧：不得再断言「尚未刺中」，也不再要求「只有刺客一个人拿武器」."""
    out = add_image_strict_constraints(
        "【基础画面】刺客空手扣住船舷", "首帧",
        shot=_base_shot(), characters=_chars())
    assert "尚未刺中" not in out
    assert "未刺中任何人" not in out
    assert "刺杀事件已在上一镜完成" in out
    assert "只有刺客一个人拿武器" not in out
    assert "双手空着、未持任何兵器" in out


def test_pre_stab_first_frame_keeps_pending_stab_wording():
    """刺前首帧（描述明确动作前态）保留历史文案，不误改."""
    shot = _base_shot(
        ff_desc="刺客右手短刃扬起半空，乙仰卧未及反应",
        context_bridge="承接刺客跃上船头，杀机骤起",
    )
    out = add_image_strict_constraints(
        "【基础画面】短刃扬起半空", "首帧", shot=shot, characters=_chars())
    assert "未刺中任何人" in out
    assert "刺杀事件已在上一镜完成" not in out


def test_done_but_armed_keeps_weapon_ownership_constraint():
    """刺后仍持械（回身/补刀）时保留武器归属，避免把武器契约一刀切删掉."""
    shot = _base_shot(ff_desc="刺客手持短刃向后退去")
    out = add_image_strict_constraints(
        "【基础画面】刺客手持短刃", "首帧", shot=shot, characters=_chars())
    assert "只有刺客一个人拿武器" in out or "武器（短刃、刀、剑）只能由刺客持有" in out


def test_normal_first_frame_unaffected():
    """无威胁源的普通首帧不因事件状态判定产生任何武器文案回归."""
    shot = {
        "index": 1, "scene": "湖湾", "location": "湖湾水面", "main_subject": "甲",
        "ff_desc": "甲独自立于岸边", "lf_desc": "甲转身离去",
        "motion_desc": "甲转身", "frame_layouts": {"ff": [], "lf": [], "kfs": []},
    }
    out = add_image_strict_constraints("【基础画面】", "首帧", shot=shot,
                                       characters=_chars())
    assert "尚未刺中" not in out
    assert "刺杀事件已在上一镜完成" not in out


# ============================================================================
# WP1-2 道具绑定态 / 失能角色持物
# ============================================================================

def test_bound_prop_is_not_written_as_single_placement(tmp_path, monkeypatch):
    """已插入身体的兵器 → 输出「已固定在<角色><部位>」，绝不写「单独摆放」."""
    import shared.vimax_bridge as bridge

    _prop_script(tmp_path, monkeypatch, {
        "短刃": {"consistent_terms": [], "category": "道具"},
        "灯笼": {"consistent_terms": [], "category": "道具"},
    })
    shot = {
        "index": 16, "scene": "湖湾", "location": "湖湾水面", "main_subject": "乙",
        "ff_desc": "乙心口插着短刃仰卧船头，灯笼倒在岸边地上",
        "lf_desc": "乙心口插着短刃仰卧船头，灯笼仍倒在岸边地上",
        "motion_desc": "乙仰卧",
    }
    block = bridge._extract_prop_layout(
        shot, _chars(), role_scan_text=shot["lf_desc"])
    assert "单独摆放" not in block
    assert "短刃已固定在乙心口" in block
    # 真正独立置放的灯笼仍保留方位锚定
    assert "灯笼在地上" in block


def test_inert_entity_props_are_not_written_as_handheld(tmp_path, monkeypatch):
    """仰卧/中刃的失能角色不再被写成「手持<道具>」（半坐起持物幻觉根因）."""
    import shared.vimax_bridge as bridge

    _prop_script(tmp_path, monkeypatch, {
        "钓杆": {"consistent_terms": [], "category": "道具"},
    })
    shot = {
        "index": 11, "scene": "湖湾", "location": "湖湾水面", "main_subject": "乙",
        "ff_desc": "乙仰卧，甲俯身查看",
        "lf_desc": "乙仰卧双目圆睁，甲俯身查看",
        "motion_desc": "甲俯身查看乙",
        "frame_layouts": {
            "ff": [],
            "lf": [
                {"name": "乙", "on_screen": True, "position": "船头",
                 "pose": "仰卧双目圆睁", "props": ["钓杆"],
                 "states": ["仰卧", "心口中刃"]},
            ],
            "kfs": [],
        },
    }
    block = bridge._extract_prop_layout(
        shot, _chars(), frame_kind="last_frame",
        role_scan_text=shot["lf_desc"])
    assert "手持钓杆" not in block
    assert "乙手持" not in block


# ============================================================================
# WP1-3 禁武器 ≠ 禁手持物
# ============================================================================

def test_legal_handheld_prop_splits_weapon_ban():
    """无武器帧存在合法手持物（缰绳）时，只禁兵器，不得要求「手中禁止握持任何物品」."""
    shot = {
        "index": 22, "scene": "别庄门前", "location": "门前青石路",
        "main_subject": "甲",
        "ff_desc": "甲坐车辕执缰，马车平稳行进",
        "lf_desc": "车马远去",
        "motion_desc": "前2秒：马车驶离；2-5秒：甲执缰驾车远去",
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True, "position": "画中",
                    "pose": "坐车辕执缰", "props": ["缰绳"]}],
            "lf": [{"name": "甲", "on_screen": False, "position": "画左",
                    "pose": "驾车远去"}],
            "kfs": [],
        },
    }
    out = add_image_strict_constraints("【基础画面】甲坐车辕执缰", "首帧",
                                       shot=shot, characters=_chars())
    assert "手中禁止握持任何物品" not in out
    assert "徒手空拳" not in out
    assert "本帧合法手持物：缰绳" in out


def test_explicit_empty_hand_keeps_empty_hand_constraint():
    """帧描述明确要求空手动作时，仍输出空手约束（WP1-3 保留分支）."""
    shot = {
        "index": 12, "scene": "湖湾", "location": "湖湾水面", "main_subject": "甲",
        "ff_desc": "甲空手扣住船舷，双足蓄势", "lf_desc": "甲跃入水中",
        "motion_desc": "甲空手倒纵离船",
        "frame_layouts": {"ff": [{"name": "甲", "on_screen": True,
                                  "position": "画左", "pose": "空手扣舷"}],
                          "lf": [], "kfs": []},
    }
    out = add_image_strict_constraints("【基础画面】", "首帧", shot=shot,
                                       characters=_chars())
    assert "本帧角色明确空手动作" in out


def test_no_handheld_evidence_keeps_legacy_weapon_ban():
    """无任何手持物证据的普通帧保持历史「徒手空拳」约束（行为不回归）."""
    shot = {
        "index": 2, "scene": "门前", "location": "青石路", "main_subject": "甲",
        "ff_desc": "甲独自前行", "lf_desc": "甲独自前行", "motion_desc": "甲独行",
        "frame_layouts": {"ff": [{"name": "甲", "on_screen": True}],
                          "lf": [{"name": "甲", "on_screen": True}], "kfs": []},
    }
    out = add_image_strict_constraints("【基础画面】", "首帧", shot=shot,
                                       characters=_chars())
    assert "手中禁止握持任何物品" in out


# ============================================================================
# WP1-2 QC 账本：结构化硬故障 / 人数偏差不得记 clean_pass
# ============================================================================

def _qc_frame(tmp_path: Path) -> Path:
    from PIL import Image

    path = tmp_path / "shots" / "2" / "first_frame.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (160, 120), (90, 70, 50)).save(path)
    return path


def _qc_shot() -> dict:
    return {
        "index": 2, "scene": "湖湾", "main_subject": "甲",
        "ff_desc": "甲站在船头", "lf_desc": "甲蹲在船尾",
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True, "position": "画左"}],
            "lf": [{"name": "甲", "on_screen": True, "position": "船尾"}],
            "kfs": [],
        },
    }


def _write_qc_sidecar(frame: Path, *, categories=(), person_count=1) -> None:
    from shared import image_qc as iq

    shot, chars = _qc_shot(), _chars()
    issues = [iq.QcIssue(category=cat, description=f"{cat} 实测", severity="warning")
              for cat in categories]
    result = iq.QcResult(has_hallucination=False, issues=issues, ok=True,
                         person_count=person_count)
    meta = iq.build_qc_frame_meta(shot, "first_frame", chars, frame_path=frame)
    iq.write_sidecar(frame, result, frame_meta=meta)


def _ledger_verdict(frame: Path):
    from shared.vimax_bridge_parts.ledger_and_errors import _resolve_ledger_qc_verdict

    return _resolve_ledger_qc_verdict(
        frame, _qc_shot(), "first_frame", _chars(), qc_critical=False)


def test_ledger_does_not_clean_pass_structured_fault(tmp_path):
    for cat in ("duplicate_character_clone", "subject_edge_crop",
                "body_overlap_trample"):
        frame = _qc_frame(tmp_path / cat)
        _write_qc_sidecar(frame, categories=[cat], person_count=1)
        defect, verdict, detail = _ledger_verdict(frame)
        assert verdict == "qc_rejected", (cat, verdict, detail)
        assert "qc_rejected" == verdict and defect and verdict != "qc_passed"


def test_ledger_does_not_clean_pass_person_count_deviation(tmp_path):
    frame = _qc_frame(tmp_path / "count")
    _write_qc_sidecar(frame, categories=(), person_count=2)  # 名单只 1 人
    defect, verdict, detail = _ledger_verdict(frame)
    assert verdict == "qc_rejected"
    assert "person_count_mismatch" in detail


def test_ledger_clean_pass_requires_no_issues(tmp_path):
    frame = _qc_frame(tmp_path / "clean")
    _write_qc_sidecar(frame, categories=(), person_count=1)
    defect, verdict, detail = _ledger_verdict(frame)
    assert (defect, verdict, detail) == ("none", "qc_passed", "clean_pass")


def test_ledger_warning_only_is_not_clean_pass(tmp_path):
    frame = _qc_frame(tmp_path / "warn")
    _write_qc_sidecar(frame, categories=["action_mismatch"], person_count=1)
    defect, verdict, detail = _ledger_verdict(frame)
    assert verdict == "qc_passed"
    assert detail == "warning_only_pass"


def test_ledger_state_unavailable_never_fakes_clean_pass(tmp_path, monkeypatch):
    from shared import image_qc as iq
    from shared.vimax_bridge_parts import ledger_and_errors

    monkeypatch.setattr(iq, "qc_state",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    frame = _qc_frame(tmp_path / "boom")
    _write_qc_sidecar(frame, categories=(), person_count=1)
    defect, verdict, detail = ledger_and_errors._resolve_ledger_qc_verdict(
        frame, _qc_shot(), "first_frame", _chars(), qc_critical=False)
    assert verdict == "qc_call_failed"
    assert "ledger_qc_state_failed" in detail
    assert verdict != "qc_passed"

def test_offscreen_threat_does_not_inject_a_character_or_water_setting():
    shot = _base_shot(scene="前厅", location="柜台", main_subject="乙",
                      ff_desc="乙站在柜台边。", lf_desc="刺客举起短刃。",
                      motion_desc="门开后刺客冲进前厅。", context_bridge="",
                      frame_layouts={"ff": [{"name": "乙", "on_screen": True},
                                            {"name": "刺客", "on_screen": False}],
                                     "lf": [], "kfs": []})
    prompt = add_image_strict_constraints("乙站在柜台边。", "首帧", shot=shot, characters=_chars())
    assert "首帧禁血" in prompt
    assert "刺客" not in prompt and "出水" not in prompt

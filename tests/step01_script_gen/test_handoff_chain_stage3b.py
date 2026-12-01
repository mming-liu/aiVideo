# -*- coding: utf-8 -*-
"""主链接线（交接链）：前章解析、交接读取（缺失/损坏 fail-closed）、提示词块、门禁问题。

匿名合成样本与 tmp_path 沙箱；零模型调用。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen import chapter_handoff as ch  # noqa: E402


def _e(name, *, on=True, pose="站立", props=None, states=None):
    return {"name": name, "on_screen": on, "pose": pose, "props": list(props or []),
            "states": list(states or []), "support": {}, "position": "画中", "gaze_target": "画下"}


def _shot(index, *, location, ff, lf, motion="前2秒：甲乙对峙", ff_desc="甲乙对峙", lf_desc="甲退后"):
    return {"index": index, "location": location, "motion_desc": motion, "ff_desc": ff_desc,
            "lf_desc": lf_desc, "prompt": "", "keyframes": [],
            "frame_layouts": {"ff": ff, "lf": lf, "kfs": []}}


def _prior_script():
    s1 = _shot(1, location="湾", ff=[_e("甲", props=["步摇"]), _e("乙")], lf=[_e("甲", props=["步摇"]), _e("乙")])
    s2 = _shot(2, location="湾", ff=[_e("甲"), _e("乙", props=["寒刃"])],
               lf=[_e("甲", pose="仰卧", states=["气息全无"], props=[]), _e("乙", props=["寒刃"])],
               motion="前2秒：步摇被甩落水中；2-4秒：甲倒地")
    return {"shots": [s1, s2]}


def _write_prior(root: Path):
    """root/chapter_001 持有合法交接文件；返回 root/chapter_002 作为本章目录。"""
    prior = root / "chapter_001"
    prior.mkdir(parents=True)
    handoff = ch.export_handoff(_prior_script(), chapter_index=1, revision="r", rule_fingerprint="f")
    (prior / ch.HANDOFF_FILENAME).write_text(json.dumps(handoff, ensure_ascii=False), encoding="utf-8")
    cur = root / "chapter_002"
    cur.mkdir()
    return cur


# ---------------------------------------------------------------------------
# 前章解析
# ---------------------------------------------------------------------------
def test_first_chapter_has_no_prior_positive(tmp_path):
    cur = tmp_path / "chapter_001"
    cur.mkdir()
    assert ch.prior_chapter_dir(cur) is None
    assert ch.load_prior_handoff(cur)["status"] == "first_chapter"
    assert ch.handoff_gate_problems(_prior_script(), cur) == []


def test_prior_dir_is_previous_chapter_in_same_part_positive(tmp_path):
    cur = tmp_path / "part_01" / "chapter_005"
    assert ch.prior_chapter_dir(cur) == tmp_path / "part_01" / "chapter_004"


def test_unparseable_chapter_name_has_no_prior_negative(tmp_path):
    assert ch.prior_chapter_dir(tmp_path / "随便的目录") is None


# ---------------------------------------------------------------------------
# 交接读取：缺失/损坏必须 fail-closed
# ---------------------------------------------------------------------------
def test_loaded_prior_handoff_positive(tmp_path):
    cur = _write_prior(tmp_path)
    info = ch.load_prior_handoff(cur)
    assert info["status"] == "loaded"
    assert info["handoff"]["characters"]["甲"]["alive"] is False


def test_missing_prior_handoff_is_blocking_negative(tmp_path):
    cur = tmp_path / "chapter_002"
    cur.mkdir()
    (tmp_path / "chapter_001").mkdir()  # 前章目录在，但没有交接文件
    issues = ch.handoff_gate_problems(_prior_script(), cur)
    assert [i["code"] for i in issues] == ["handoff_prior_missing"]
    assert issues[0]["severity"] == "visual_risk"


def test_corrupt_prior_handoff_is_blocking_negative(tmp_path):
    cur = tmp_path / "chapter_002"
    cur.mkdir()
    prior = tmp_path / "chapter_001"
    prior.mkdir()
    (prior / ch.HANDOFF_FILENAME).write_text("{坏的", encoding="utf-8")
    assert ch.load_prior_handoff(cur)["status"] == "missing"


# ---------------------------------------------------------------------------
# 门禁问题：硬拦截与告警分级
# ---------------------------------------------------------------------------
def test_gate_passes_continuing_chapter_positive(tmp_path):
    cur = _write_prior(tmp_path)
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("乙", props=["寒刃"])], lf=[_e("乙")])]}
    assert ch.handoff_gate_problems(nxt, cur) == []


def test_gate_dead_character_on_screen_is_blocking_negative(tmp_path):
    cur = _write_prior(tmp_path)
    nxt = {"shots": [_shot(1, location="湾", ff=[_e("甲"), _e("乙")], lf=[_e("乙")])]}
    issues = ch.handoff_gate_problems(nxt, cur)
    assert any(i["code"] == "handoff_entry_conflict" and i["severity"] == "visual_risk" for i in issues)


def test_gate_location_jump_is_advisory_positive(tmp_path):
    cur = _write_prior(tmp_path)
    nxt = {"shots": [_shot(1, location="城门", ff=[_e("乙")], lf=[_e("乙")])]}
    issues = ch.handoff_gate_problems(nxt, cur)
    assert issues and all(i["severity"] == "advisory" for i in issues)


# ---------------------------------------------------------------------------
# 生成注入：提示词块
# ---------------------------------------------------------------------------
def test_prompt_block_lists_facts_positive(tmp_path):
    h = ch.export_handoff(_prior_script(), chapter_index=1, revision="r", rule_fingerprint="f")
    block = ch.handoff_prompt_block(h)
    assert "甲：已故（尸身）" in block
    assert "步摇" in block and "章末场景：湾" in block


def test_prompt_block_without_losses_has_no_lost_line_negative():
    h = {"characters": {}, "lost_props": [], "scene_tail": {"location": ""}}
    assert "失落" not in ch.handoff_prompt_block(h)

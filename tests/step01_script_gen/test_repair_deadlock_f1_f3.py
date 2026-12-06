# -*- coding: utf-8 -*-
"""Step01 修复回路死锁回归（F1–F3，2026-12-05；匿名夹具、离线）.

F1  `multi_person_staging` 假路径 `field_path` + 缺布局字段授权 → 修复死锁；
    以及 Layer 1 `frame_layouts → char_layout` 单向派生（修 A 不再反手炸 B）。
    2026-12-05（Wave 1）：判据与授权面统一为唯一事实源 `frame_layouts`
    （派生视图 `char_layout` 已退场）。
F2  C6 跨字段禁复制红线写进修复 Prompt；跨字段重复回喂具体字段对。
F3  Layer 1 深拷贝不得把缺 `support.surface` 的残缺条目塞回 kfs（删补乒乓）。
"""
from __future__ import annotations

import inspect
import pathlib

from step01_script_gen import repair_fields, validation
from step01_script_gen.orchestrator import finalize as _fin
from step01_script_gen.orchestrator import repair_round as _rr
from step01_script_gen.quality_issues import Issue
from shared.script_preflight import check_duplicate_injection

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHARS = [{"identifier": "角色甲"}, {"identifier": "角色乙"}]
TWO_PERSON_TEXT = "角色甲立于画左船头，角色乙仰卧在画右甲板"


def _shot(**overrides) -> dict:
    shot = {
        "index": 1,
        "scene": "船上",
        "location": "船头甲板",
        "prompt": TWO_PERSON_TEXT,
        "ff_desc": "角色甲立于画左船头，角色乙仰卧在画右甲板，晨光斜照",
        "lf_desc": "角色甲仍立画左，角色乙保持仰卧，衣角被风掀动",
        "main_subject": "角色甲",
        "motion_desc": "角色甲守住船头，角色乙始终未起身",
        "duration_sec": 5.0,
        "keyframes": [{"desc": "两人保持各自位置", "t_sec": 1.0, "stage": "pre"}],
        "char_layout": [],
    }
    shot.update(overrides)
    return shot


def _staging_record(shot: dict) -> dict:
    res = validation._check_multi_person_staging([shot], None, CHARS)
    records = [r for r in res.get("structured_issues") or []
               if r.get("code") == "multi_person_staging"]
    assert records, "多人同框缺 frame_layouts.ff 必须发射 multi_person_staging"
    return records[0]


def _staging_allowed_fields(shot: dict, record: dict) -> set:
    issue = Issue(**record)
    return repair_fields.allowed_repair_fields(
        [record["message"]], [issue],
        target_shot_id="shot_1", shots_by_id={"shot_1": shot})


# ---------------------------------------------------------------------------
# F1：检测器真实字段路径 + 授权面 + Layer1 单向派生
# ---------------------------------------------------------------------------
def test_staging_emits_real_frame_layouts_path_and_pair_target():
    record = _staging_record(_shot())
    assert record["field_path"] == "frame_layouts"
    assert record["repair_targets"] == [{"shot_id": 1, "field_path": "frame_layouts"}]
    assert record["severity"] == "visual_risk"


def test_staging_authorization_grants_frame_layouts():
    shot = _shot()
    allowed = _staging_allowed_fields(shot, _staging_record(shot))
    assert "frame_layouts" in allowed, (
        "修复授权必须包含检测器真正要求补的 frame_layouts；否则模型只能改文本、"
        "撞 C6 硬拒绝 → 三轮 BLOCK 死锁")
    # 派生视图不在授权面内：改它不改画面
    assert "char_layout" not in allowed


def test_staging_missing_frame_layouts_key_is_also_authorized():
    shot = _shot()
    shot.pop("char_layout", None)
    shot.pop("frame_layouts", None)             # 该镜根本没有布局键
    record = _staging_record(shot)
    allowed = _staging_allowed_fields(shot, record)
    assert "frame_layouts" in allowed, "缺失键也必须可新建（否则同样不可修）"


def test_layer1_derives_char_layout_and_clears_staging_blocking():
    frame_entries = [
        {"name": "角色甲", "on_screen": True, "position": "画左船头"},
        {"name": "角色乙", "on_screen": True, "position": "画右甲板"},
    ]
    shot = _shot()
    shot.pop("char_layout", None)
    shot["frame_layouts"] = {
        "ff": [dict(e) for e in frame_entries],
        "lf": [dict(e) for e in frame_entries],
        "kfs": [[dict(e) for e in frame_entries]],
    }
    script = {"characters": CHARS, "shots": [shot]}

    stats = _fin.apply_layer1_deterministic_sync(script)

    assert stats["char_layout"] == 1
    assert {item["name"] for item in shot["char_layout"]} == {"角色甲", "角色乙"}
    res = validation._check_multi_person_staging([shot], None, CHARS)
    assert [r for r in res.get("structured_issues") or []
            if r.get("code") == "multi_person_staging"] == []
    # 幂等：第二遍不再改动
    assert _fin.apply_layer1_deterministic_sync(script)["char_layout"] == 0


def test_layer1_does_not_overwrite_existing_char_layout_entry():
    shot = _shot(char_layout=[{"name": "角色甲", "position": "画中", "facing": "面向画右"}])
    shot["frame_layouts"] = {
        "ff": [{"name": "角色甲", "on_screen": True, "position": "画左船头"}],
        "lf": [{"name": "角色甲", "on_screen": True, "position": "画左船头"}],
        "kfs": [[]],
    }
    script = {"characters": CHARS, "shots": [shot]}
    _fin.apply_layer1_deterministic_sync(script)
    assert shot["char_layout"][0]["position"] == "画中"


# ---------------------------------------------------------------------------
# F2：C6 红线进修复 Prompt；跨字段重复回喂字段对
# ---------------------------------------------------------------------------
def test_repair_prompt_contains_c6_cross_field_redline():
    redline = _rr._C6_CROSS_FIELD_REDLINE
    assert "跨字段禁复制红线" in redline
    assert "duplicate_injection" in redline
    assert "整轮回滚" in redline
    # 054396f 口径：只禁「单字段内部重复」与「prompt↔motion_desc 整块搬运」；
    # ff↔lf（同人同貌）与 prompt↔ff/lf（总构图与分帧同源）是合法复用，
    # 不能再写成「只有 ff↔lf 合法」。
    assert "prompt ↔ motion_desc" in redline
    assert "ff_desc ↔ lf_desc" in redline
    assert "`prompt ↔ ff_desc/lf_desc`" in redline
    assert "合法复用" in redline
    coupling = _rr._FRAME_COUPLING_REDLINE
    assert "改名与离场联动红线" in coupling
    # 身份合并时新名字不得写进空镜帧描述（会触发 offscreen_character_name_leak）
    assert "offscreen_character_name_leak" in coupling
    assert "尚未现身" in coupling
    # 中途离场时保留 lf 布局条目并置 on_screen=false（否则 static_subject_frame_gap）
    assert "static_subject_frame_gap" in coupling
    assert "on_screen=false" in coupling
    # R4-2.5：红线常量与两条 Prompt 构造拆入 repair_prompt——断言目标随之迁移：
    # 结构化修复 Prompt 与单行回退 Prompt 都必须带 C6 红线（两处引用都在
    # repair_prompt.build_repair_turn / build_fallback_prompt 里）。
    from step01_script_gen.orchestrator import repair_prompt as _rpr
    rp_source = inspect.getsource(_rpr)
    assert rp_source.count("_C6_CROSS_FIELD_REDLINE") >= 2, (
        "结构化修复 Prompt 与单行回退 Prompt 都必须带 C6 红线")
    assert rp_source.count("_FRAME_COUPLING_REDLINE") >= 2, (
        "结构化修复 Prompt 与单行回退 Prompt 都必须带改名/离场联动红线")


def test_cross_field_duplicate_exposes_field_pair():
    shot = {
        "index": 5,
        "prompt": "画面开始，船身长约四米五、宽约一米三，船板上积着浅浅一层水，映着天光",
        "motion_desc": "另外，船身长约四米五、宽约一米三，船板上积着浅浅一层水，"
                       "映着天光，他身形稳如磐石",
    }
    dups = [i for i in check_duplicate_injection(shot)
            if i.get("code") == "duplicate_injection"]
    assert dups, "跨字段整块搬运必须判 duplicate_injection"
    record = dups[0]
    assert record["severity"] == "hard"
    assert record["frame"] == "prompt↔motion_desc"
    assert record["fields"] == ["prompt", "motion_desc"]
    assert "prompt" in record["message"] and "motion_desc" in record["message"]


def test_new_blocking_feedback_describes_duplicate_pair():
    text = _rr._describe_blocking_key(
        ("duplicate_injection", "5", "prompt↔motion_desc", "", ""))
    assert "duplicate_injection" in text
    assert "prompt↔motion_desc" in text


# ---------------------------------------------------------------------------
# F3：Layer1 深拷贝不得重建缺 surface 的残缺 kfs 条目
# ---------------------------------------------------------------------------
def _sandwich_script(*, sibling_surface: str = "") -> dict:
    ff = {"name": "角色甲", "on_screen": True, "pose": "站立"}
    lf = {"name": "角色甲", "on_screen": True, "pose": "站立"}
    if sibling_surface:
        lf["support"] = {"surface": sibling_surface}
    shot = {
        "index": 2,
        "scene": "船上",
        "location": "船头甲板",
        "prompt": "角色甲立在船头",
        "ff_desc": "角色甲立在船头，衣袍被风掀起",
        "lf_desc": "角色甲仍立在船头，衣袍渐落",
        "main_subject": "角色甲",
        "motion_desc": "角色甲始终站立不动",
        "duration_sec": 5.0,
        "keyframes": [{"desc": "角色甲立在船头", "t_sec": 2.0, "stage": "pre"}],
        "char_layout": [{"name": "角色甲", "position": "画左", "facing": "面向画右"}],
        "frame_layouts": {"ff": [ff], "lf": [lf], "kfs": [[]]},
    }
    return {"characters": [{"identifier": "角色甲"}], "shots": [shot]}


def test_layer1_syncs_surface_less_sandwich_entry_without_blocking_gap():
    from step01_script_gen.cross_field_checks import _sandwich_issues
    script = _sandwich_script()
    stats = _fin.apply_layer1_deterministic_sync(script)
    # 两端均无 support.surface（如背景群演）时，仍须同步补齐 kfs 消除 frame_presence_gap blocking
    assert stats["sandwich_gaps"] == 1
    kfs0 = script["shots"][0]["frame_layouts"]["kfs"][0]
    assert len(kfs0) == 1 and kfs0[0]["name"] == "角色甲"
    assert [i for i in _sandwich_issues(script["shots"][0], 2)
            if i.code == "frame_presence_gap"] == []


def test_layer1_clone_fills_surface_from_same_shot_sibling():
    script = _sandwich_script(sibling_surface="船尾甲板")
    stats = _fin.apply_layer1_deterministic_sync(script)
    assert stats["sandwich_gaps"] == 1
    cloned = script["shots"][0]["frame_layouts"]["kfs"][0]
    assert len(cloned) == 1
    assert cloned[0].get("support", {}).get("surface") == "船尾甲板"

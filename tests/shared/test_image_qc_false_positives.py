# -*- coding: utf-8 -*-
"""回归单测：Step02a legacy QC 4 类系统性误杀源治理."""
from __future__ import annotations

from shared.image_qc_parts import legacy_rules, prompting


def test_assert_action_consistency_all_verbs_downgraded_to_warning():
    """强动作词表（holding/carrying/pulling/riding）统一降为 warning，不产 critical."""
    persons = [
        {"label": "person", "desc": "child holding hat"},
        {"label": "person", "desc": "porter carrying box"},
        {"label": "person", "desc": "farmer pulling rope"},
        {"label": "person", "desc": "boy riding ox"},
    ]
    issues = legacy_rules._assert_action_consistency(persons, "空镜描述")
    assert len(issues) == 4
    assert all(i.severity == "warning" for i in issues), issues


def test_duplicate_chars_n_ge_3_with_synonym_roster_is_warning_only():
    """角色表写「玄衣/墨袍」且 n>=3 时仅产 warning，不触发 critical."""
    chars = [{"identifier": "甲", "static_features": "玄衣墨袍", "dynamic_features": ""}]
    persons = [
        {"label": "person", "desc": "black robe standing"},
        {"label": "person", "desc": "black coat walking"},
        {"label": "person", "desc": "black tunic background"},
    ]
    issues = legacy_rules._assert_duplicate_chars(persons, 3, chars)
    assert issues and all(i.severity == "warning" for i in issues), issues


def test_support_and_absence_questions_are_low_reliability():
    """承载面与缺席问句 reliability 必须为 low（首错 warning、连错才 critical）."""
    shot = {
        "index": 5,
        "ff_desc": "甲立于门前石阶，乙不在画面中",
        "frame_layouts": {
            "ff": [
                {"name": "甲", "on_screen": True, "support": {"kind": "石阶", "surface": "台阶"}},
                {"name": "乙", "on_screen": False},
            ]
        },
    }
    qs = legacy_rules.build_claim_checks_spec(shot, "first_frame")
    support_qs = [q for q in qs if "未落在该承载面外侧" in q["q"]]
    absence_qs = [q for q in qs if q["q"].startswith("画面中是否已无")]
    assert support_qs and all(q["reliability"] == "low" for q in support_qs)
    assert absence_qs and all(q["reliability"] == "low" for q in absence_qs)


def test_conservative_text_watermark_exempts_natural_scene_text():
    """conservative 模式豁免自然建筑匾额/灯笼/招牌；forbid_all 保持严格禁止."""
    q_cons = legacy_rules._build_text_watermark_question({"mode": "conservative"})
    assert "建筑匾额" in q_cons["q"] and "灯笼" in q_cons["q"] and "招牌" in q_cons["q"]
    q_forbid = legacy_rules._build_text_watermark_question({"mode": "forbid_all"})
    assert "任何文字" in q_forbid["q"]

    shot_cons = {"scene": "府门前", "main_subject": "甲", "ff_desc": "甲立于门前",
                 "frame_text_spec": {"ff": {"mode": "conservative"}}}
    p_cons = prompting.build_qc_prompt(shot_cons, frame_kind="first_frame")
    assert "不得归类为 text_watermark" in p_cons
    shot_forbid = {"scene": "府门前", "main_subject": "甲", "ff_desc": "甲立于门前",
                   "frame_text_spec": {"ff": {"mode": "forbid_all"}}}
    p_forbid = prompting.build_qc_prompt(shot_forbid, frame_kind="first_frame")
    assert "不得归类为 text_watermark" not in p_forbid

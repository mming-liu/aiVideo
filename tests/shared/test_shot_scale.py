"""景别三层根治（SC1–SC4）：解析、实体相容、向后兼容、9:16 模板、QC 视线豁免、隔离刷新守卫。

全部为离线确定性测试：不调用模型，不读取正式 output/，历史样本以字面量内嵌。
"""
from __future__ import annotations

import pytest

from shared import frame_spec as fs

# 历史第 6 镜（未写 shot_scale）的 prompt 头，字面量内嵌，不依赖正式产物
LEGACY_SHOT6_PROMPT = (
    "[特写][甲某: 青年男子，弱冠之年，面如冠玉，身着素白色轻袍] "
    "夜色水湾，敞口小舟船头，素白轻袍青年公子仰卧，心口衣料暗红洇痕，钓竿在手。"
)
LEGACY_SHOT6_FF = "公子仰卧，左手握钓竿，眼中惊恐"


def _legacy_shot6():
    return {"index": 6, "prompt": LEGACY_SHOT6_PROMPT, "ff_desc": LEGACY_SHOT6_FF,
            "duration": 4.0}


# ---------------------------------------------------------------------------
# SC1：解析与枚举
# ---------------------------------------------------------------------------
def test_explicit_shot_scale_wins_over_label():
    shot = {"shot_scale": "wide", "prompt": "[特写]人物近景"}
    assert fs.resolve_shot_scale(shot) == "wide"


@pytest.mark.parametrize("label, expected", [
    ("远景", "wide"), ("全景", "wide"), ("大远景", "wide"), ("中远景", "medium_long"),
    ("中景", "medium"), ("中近景", "medium"), ("近景", "medium"),
    ("特写", "close_up"), ("大特写", "extreme_close_up"),
])
def test_label_mapping_uses_full_bracket_text(label, expected):
    assert fs.resolve_shot_scale({"prompt": "[%s]描述" % label}) == expected


def test_prompt_head_takes_priority_over_visual_desc():
    shot = {"prompt": "[中景]a", "visual_desc": "[特写]b"}
    assert fs.resolve_shot_scale(shot) == "medium"


def test_visual_desc_head_is_second_fallback():
    assert fs.resolve_shot_scale({"visual_desc": "[远景]江面"}) == "wide"


def test_missing_everything_defaults_to_medium():
    assert fs.resolve_shot_scale({"index": 1, "ff_desc": "无标签"}) == "medium"


def test_invalid_explicit_value_is_ignored_and_reported():
    shot = {"index": 3, "shot_scale": "huge", "prompt": "[远景]x"}
    assert fs.resolve_shot_scale(shot) == "wide"  # 非法视同缺失，回落标签
    codes = [i["code"] for i in fs.shot_scale_problems(shot)]
    assert codes == ["SHOT_SCALE_INVALID"]


def test_shot_scale_enum_is_exactly_five_values():
    assert fs.SHOT_SCALES == ("wide", "medium_long", "medium", "close_up", "extreme_close_up")


# ---------------------------------------------------------------------------
# SC2：实体相容
# ---------------------------------------------------------------------------
def test_legacy_shot6_reports_scale_entity_conflict_as_review():
    issues = fs.scale_entity_issues(_legacy_shot6())
    assert [i["code"] for i in issues] == ["SCALE_ENTITY_CONFLICT"]
    assert issues[0]["severity"] == "review"  # 词表命中只复核，不阻断
    assert {"舟", "仰卧"} <= set(issues[0]["terms"])


def test_same_content_at_wide_scale_has_no_conflict():
    shot = _legacy_shot6()
    shot["shot_scale"] = "medium_long"
    assert fs.scale_entity_issues(shot) == []


def test_close_up_without_large_entity_is_clean():
    shot = {"shot_scale": "close_up", "prompt": "人脸特写，眼神凝重", "ff_desc": "眼神凝重"}
    assert fs.scale_entity_issues(shot) == []


def test_micro_expression_at_wide_gives_warning_only():
    shot = {"shot_scale": "wide", "prompt": "眼神微动，瞳孔收缩", "ff_desc": "眼神微动"}
    issues = fs.scale_entity_issues(shot)
    assert [(i["code"], i["severity"]) for i in issues] == [("SCALE_MICRO_WIDE", "warning")]


def test_wide_with_environment_subject_is_not_micro_warned():
    shot = {"shot_scale": "wide", "prompt": "眼神微动，小舟漂在河面", "ff_desc": ""}
    assert fs.scale_entity_issues(shot) == []


def test_scale_plan_issues_reviews_but_never_blocks_on_wordlist():
    shots = [_legacy_shot6(), {"index": 7, "prompt": "[中景]对话"}]
    issues = fs.scale_plan_issues(shots)
    assert [i["shot"] for i in issues if i["severity"] == "review"] == [6]
    assert [i for i in issues if i["severity"] == "error"] == []


def test_invalid_enum_is_the_only_blocking_scale_error():
    shots = [{"index": 2, "shot_scale": "huge", "prompt": "[中景]x"}]
    errors = [i["code"] for i in fs.scale_plan_issues(shots) if i["severity"] == "error"]
    assert errors == ["SHOT_SCALE_INVALID"]


# ---------------------------------------------------------------------------
# 向后兼容：无景别证据不注入；帧头旧标签与显式字段同一套模板（WP2b）
# ---------------------------------------------------------------------------
def test_legacy_shot_without_scale_evidence_gets_no_template_block():
    """无 shot_scale 字段也无 [景别] 标签：默认 medium 不算证据，不注入模板."""
    shot = {"index": 7, "prompt": "夜色河面，人物站在岸边", "ff_desc": "人物站在岸边"}
    assert fs.resolve_shot_scale(shot) == "medium"
    assert fs.shot_scale_evidence(shot) is None
    assert fs.shot_scale_template_block(shot) == ""


def test_legacy_label_shot_gets_same_block_as_explicit_scale():
    """旧 [特写] 标签稿与显式 shot_scale=close_up 注入同一份模板."""
    labeled = _legacy_shot6()
    explicit = {"index": 6, "shot_scale": "close_up"}
    assert fs.resolve_shot_scale(labeled) == "close_up"
    assert fs.shot_scale_evidence(labeled) == "close_up"
    assert fs.shot_scale_template_block(labeled) == fs.shot_scale_template_block(explicit)
    assert fs.shot_scale_template_block(labeled) == fs.SHOT_SCALE_9x16_TEMPLATES["close_up"]


@pytest.mark.parametrize("label, scale", [
    ("远景", "wide"), ("全景", "wide"), ("大远景", "wide"),
    ("中远景", "medium_long"),
    ("中景", "medium"), ("中近景", "medium"), ("近景", "medium"),
    ("特写", "close_up"), ("大特写", "extreme_close_up"),
])
def test_every_legacy_label_shares_explicit_template(label, scale):
    """SC3/WP2b：所有旧 [景别] 标签与对应显式枚举返回同一份模板（不再两套规则）."""
    labeled = {"index": 6, "prompt": "[%s]描述" % label}
    explicit = {"index": 6, "shot_scale": scale}
    expected = fs.SHOT_SCALE_9x16_TEMPLATES[scale]
    assert fs.shot_scale_template_block(labeled) == expected
    assert fs.shot_scale_template_block(explicit) == expected


def test_legacy_shot_has_no_shot_scale_problems():
    assert fs.shot_scale_problems(_legacy_shot6()) == []


# ---------------------------------------------------------------------------
# SC3：9:16 模板与 QC 视线豁免
# ---------------------------------------------------------------------------
def test_explicit_medium_long_template_is_conditional_and_ratio_free():
    block = fs.shot_scale_template_block({"shot_scale": "medium_long"})
    assert "9:16" not in block  # 画幅以实际请求为准
    assert "若本帧含船/车等载具" in block  # 只在输入有载具时要求局部构图
    assert "35%–45%" in block
    assert "完整入画" not in block  # 完整入画只属于 wide（WP2b）


def test_each_explicit_scale_has_a_template():
    for scale in fs.SHOT_SCALES:
        assert fs.shot_scale_template_block({"shot_scale": scale})


def _spec_shot(scale_fields: dict) -> dict:
    shot = {
        "index": 6, "ff_desc": "甲某斜倚船中", "prompt": "中远景船中人物",
        "frame_layouts": {"ff": [{"name": "甲某", "on_screen": True,
                                  "position": "船中", "pose": "斜倚",
                                  "gaze_target": "水面浮标", "props": []}]},
    }
    shot.update(scale_fields)
    return shot


def test_qc_gaze_question_is_not_exempted_by_scale():
    # 视线豁免已撤回：景别不改变 QC 问句，直到 QC 身份与校准一并绑定
    from shared.image_qc import build_claim_checks_spec
    qs = build_claim_checks_spec(_spec_shot({"shot_scale": "wide"}), "ff")
    assert any("视线看向" in q.get("q", "") for q in qs)


def test_qc_keeps_gaze_question_for_unlabeled_legacy_shot():
    from shared.image_qc import build_claim_checks_spec
    shot = _spec_shot({})
    shot.pop("prompt")  # 无景别标签 → 默认 medium，保持历史行为
    qs = build_claim_checks_spec(shot, "ff")
    assert any("视线看向" in q.get("q", "") for q in qs)


# ---------------------------------------------------------------------------
# SC4：隔离刷新只允许 .tmp/ 下的章节
# ---------------------------------------------------------------------------
def test_isolated_refresh_refuses_paths_outside_tmp():
    from pathlib import Path
    from tools import production_context as pc
    # The pytest basetemp can legitimately live under the repository's .tmp.
    never_allowed = Path(pc.__file__).resolve().parent.parent / "not-under-dot-tmp"
    with pytest.raises(pc.ContextError) as exc:
        pc.refresh_isolated_quality(never_allowed)
    assert exc.value.code == "isolated_refresh_outside_tmp"


def test_isolated_refresh_refuses_formal_output(tmp_path):
    from tools import production_context as pc
    from pathlib import Path
    formal = Path(pc.__file__).resolve().parent.parent / "output" / "x" / "y" / "z"
    with pytest.raises(pc.ContextError) as exc:
        pc.refresh_isolated_quality(formal)
    assert exc.value.code == "isolated_refresh_outside_tmp"

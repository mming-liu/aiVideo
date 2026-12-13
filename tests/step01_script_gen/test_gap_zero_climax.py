"""GAP「零高潮覆盖」检测 —— v6.62.4（09-08）.

修的两个真实缺陷（09-08 chapter_001 实测）：

1. **零边界漏洞**：`analyze_shot_distribution` 旧代码写
   `if has_climax_coverage and climax_shots_count < 3`——`count == 0` 时
   `has_climax_coverage` 为 False，整个蒙太奇检查被**跳过**。于是
   「1-2 个高潮镜」FAIL 而「0 个高潮镜」PASS，还打印「✅ 质量优秀」。
   实测：正片 11 镜零高潮（刺客/刺杀/匕首/心口/破水/尖叫/死 全 0 次），
   GAP 报 status=pass、反馈为空，LLM 永远收不到「补高潮」指令。

2. **检测面近乎全盲**：只扫 narration_segment + subtitle + core_keywords，
   而实测 7/11 镜 narration_segment 为空——高潮若只写在 motion_desc /
   main_subject 就检测不到。

3. **反馈二次遮蔽**：`prompts._load_gap_analysis_context` 把高潮分支嵌在
   `if not dist["valid"]` 内，零高潮时 valid=True → 分支正好在该报的场景失效。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen.gap_analysis import (
    analyze_shot_distribution, build_gap_report, gap_needs_full_regen, generate_gap_report,
    validate_script_gap,
)
from step01_script_gen.prompts import _load_gap_analysis_context
from tests.step01_script_gen.conftest import make_script, make_shot


def _dist(shots):
    """跑分布分析（novel_text 不参与高潮检测，传空串即可）."""
    script = make_script(shots)
    # 本夹具历史上依赖“破水而出”这一特化词；G05 起生产 fallback 已清空，
    # 由夹具显式提供 meta，生产代码不再保留作品词。
    script["meta"] = {"climax_keywords": ["破水而出"]}
    return analyze_shot_distribution(script, "")


# ---------------------------------------------------------------------------
# 1. 零边界：0 个高潮镜必须 fail（比 1-2 个更严重，不能静默通过）
# ---------------------------------------------------------------------------

def test_zero_climax_shots_fails():
    """零高潮覆盖 → status != pass 且报「零高潮」."""
    shots = [
        make_shot(index=i, narration_segment="", main_subject="空镜·环境",
                  motion_desc="镜头缓慢平移，荷叶轻晃")
        for i in range(1, 6)
    ]
    d = _dist(shots)
    assert d["climax_shots"] == 0
    assert d["status"] != "pass", "零高潮不能判 pass（v6.62.4 修的零边界漏洞）"
    assert any("零高潮" in m for m in d["messages"])


def test_zero_climax_does_not_claim_excellent():
    """零高潮时不得输出「质量优秀」（旧行为的直接回归防护）."""
    shots = [make_shot(index=i, main_subject="群演") for i in range(1, 5)]
    d = _dist(shots)
    assert not any("质量优秀" in m for m in d["messages"])


# ---------------------------------------------------------------------------
# 2. 不回归：1-2 个高潮镜仍走原有蒙太奇告警；>=3 个仍 pass
# ---------------------------------------------------------------------------

def test_single_climax_shot_still_warns_montage():
    """1 个高潮镜 → 保留原「建议拆分为至少 3 个」告警（口径不变）.

    注意用词：GAP 词表（climax_words._CLIMAX_WORDS_GAP_NO_META 23 词）收的是
    「刺杀/寒光/鲜血/破水而出」等，**不含「刺客」**（角色名不是事件词）。
    """
    shots = [make_shot(index=1, narration_segment="寒光一闪，公子遭刺杀")]
    shots += [make_shot(index=i, main_subject="空镜") for i in range(2, 5)]
    d = _dist(shots)
    assert d["climax_shots"] == 1
    assert d["status"] != "pass"
    assert any("至少 3 个" in m for m in d["messages"])
    # 不应误报成「零高潮」
    assert not any("零高潮" in m for m in d["messages"])


def test_three_climax_shots_pass():
    """>=3 个高潮镜 → 蒙太奇检查通过."""
    shots = [
        make_shot(index=1, narration_segment="刺客破水而出", main_subject="刺客"),
        make_shot(index=2, narration_segment="寒光一闪，刺入心口", main_subject="刺客"),
        make_shot(index=3, narration_segment="鲜血涌出，反转揭露", main_subject="那男子"),
    ]
    d = _dist(shots)
    assert d["climax_shots"] >= 3
    assert not any("零高潮" in m or "至少 3 个" in m for m in d["messages"])


# ---------------------------------------------------------------------------
# 3. 扩检测面：高潮只写在 motion_desc / main_subject 也要能检出
# ---------------------------------------------------------------------------

def test_climax_detected_in_motion_desc_only():
    """narration_segment 全空、高潮只在 motion_desc → 仍应检出（治全盲）."""
    shots = [
        make_shot(index=1, narration_segment="", subtitle="",
                  motion_desc="前2秒：刺客破水而出；2-4秒：挥刀刺入"),
        make_shot(index=2, narration_segment="", motion_desc="追逐，快马疾驰"),
        make_shot(index=3, narration_segment="", main_subject="刺杀现场特写"),
    ]
    d = _dist(shots)
    assert d["climax_shots"] == 3, f"应 3 镜命中，实际 {d['climax_shots']}"


def test_single_char_keyword_not_matched_in_new_fields():
    """单字词（跑/杀/死）在新增字段不算命中——防误报.

    实测 shot1 的 prompt 曾因单字「跑」假命中。新字段只认 >=2 字关键词。
    """
    shots = [
        make_shot(index=i, narration_segment="", subtitle="",
                  motion_desc="老汉挑担快跑过田埂", main_subject="群演")
        for i in range(1, 5)
    ]
    d = _dist(shots)
    assert d["climax_shots"] == 0, "单字「跑」不应在 motion_desc 触发高潮命中"


def test_single_char_keyword_still_matched_in_narration():
    """单字词在 narration_segment/subtitle 仍生效（老口径不动）."""
    shots = [make_shot(index=1, narration_segment="他跑了")]
    d = _dist(shots)
    assert d["climax_shots"] == 1


# ---------------------------------------------------------------------------
# 4. 反馈解遮蔽：valid=True 时零高潮反馈也必须到达 LLM
# ---------------------------------------------------------------------------

def test_feedback_emitted_even_when_valid_true():
    """dist.valid=True + climax_shots=0 → 反馈非空（旧实现此处恒空）."""
    validation = {
        "low_coverage_shots": [],
        "distribution": {
            "status": "pass",
            "valid": True,             # 关键：旧代码在这里被挡住
            "has_climax_coverage": False,
            "climax_shots": 0,
            "messages": [],
        },
    }
    fb = _load_gap_analysis_context(validation)
    assert fb.strip(), "零高潮反馈不能为空"
    assert "零高潮" in fb
    assert "至少 3 镜" in fb


def test_feedback_for_one_or_two_climax_shots():
    """0 < count < 3 → 报「少于 3 个」而非「零高潮」."""
    validation = {
        "low_coverage_shots": [],
        "distribution": {
            "status": "fail", "valid": False,
            "has_climax_coverage": True, "climax_shots": 2, "messages": [],
        },
    }
    fb = _load_gap_analysis_context(validation)
    assert "少于 3 个" in fb
    assert "零高潮" not in fb


def test_feedback_silent_when_climax_ok():
    """>=3 个高潮镜 → 不产生分布反馈."""
    validation = {
        "low_coverage_shots": [],
        "distribution": {
            "status": "pass", "valid": True,
            "has_climax_coverage": True, "climax_shots": 4, "messages": [],
        },
    }
    fb = _load_gap_analysis_context(validation)
    assert "镜头分布问题" not in fb


def test_feedback_no_distribution_key_is_silent():
    """distribution 缺失（非 GAP 路径调用）→ 不误报零高潮."""
    fb = _load_gap_analysis_context({"low_coverage_shots": []})
    assert "零高潮" not in fb


# ---------------------------------------------------------------------------
# 5. 软告警不触发整稿重生（09-15 chapter_001 实测：锚点 warning 白耗 216s）
# ---------------------------------------------------------------------------

def _validation(messages, *, low_coverage=None, climax_shots=9, has_climax=True):
    return {
        "overall_pass": False,
        "low_coverage_shots": low_coverage or [],
        "distribution": {
            "status": "warning",
            "valid": False,
            "has_climax_coverage": has_climax,
            "climax_shots": climax_shots,
            "messages": messages,
        },
    }


def test_gap_anchor_warning_only_skips_full_regen():
    """仅角色特征锚点 warning → 下游确定性约束可修，不整稿重生."""
    v = _validation([
        "⚠️ 警告：镜头 [2, 3] 的主体是已知角色，但 Prompt 中缺少 "
        "[角色名: 特征] 格式的锚点，可能导致生成的人物不一致。"
    ])
    assert gap_needs_full_regen(v) is False


def test_gap_low_coverage_still_requires_full_regen():
    """存在低覆盖镜头 → 即使只有锚点 warning，也必须整稿重生."""
    v = _validation(
        ["⚠️ 警告：Prompt 中缺少 [角色名: 特征] 格式的锚点"],
        low_coverage=[{"index": 2, "coverage_rate": 0.2}],
    )
    assert gap_needs_full_regen(v) is True


def test_gap_zero_climax_still_requires_full_regen():
    """零高潮/高潮不足仍是结构缺口，必须整稿重生."""
    assert gap_needs_full_regen(_validation([], climax_shots=0, has_climax=False)) is True
    assert gap_needs_full_regen(_validation([], climax_shots=2)) is True


def test_gap_non_soft_warning_still_requires_full_regen():
    """高潮全哑不是软告警，仍走整稿重生."""
    v = _validation(["⚠️ 警告：高潮镜全部无台词，违反 R1(c)"])
    assert gap_needs_full_regen(v) is True


@pytest.mark.parametrize(
    ("opening_texture", "has_anchor", "climax_count", "silent", "low_coverage", "expected"),
    [
        (False, True, 3, False, False, (True, False)),
        (True, False, 3, False, False, (False, False)),
        (False, False, 3, False, False, (False, False)),
        (False, True, 0, False, False, (False, True)),
        (False, True, 2, False, False, (False, True)),
        (False, True, 3, False, True, (True, False)),
        (True, True, 3, False, True, (True, False)),
        (False, True, 0, False, True, (False, True)),
        (False, True, 2, False, True, (False, True)),
        (False, True, 3, True, True, (False, True)),
        (True, False, 3, False, True, (False, True)),
        (False, True, 3, True, False, (False, True)),
        (True, True, 3, False, False, (True, False)),
    ],
    ids=[
        "only-opening", "only-anchor", "opening-and-anchor", "zero-climax",
        "insufficient-climax", "low-coverage", "low-coverage-with-opening",
        "low-coverage-zero-climax", "low-coverage-insufficient-climax",
        "low-coverage-silent-climax", "low-coverage-anchor", "silent-climax", "legal",
    ],
)
def test_gap_opening_composition_does_not_control_full_regen(
    opening_texture, has_anchor, climax_count, silent, low_coverage, expected,
):
    subject = "演练员"
    action = "总闸落下"
    shots = [
        make_shot(
            index=i,
            main_subject="表盘特写" if opening_texture and i == 1 else subject,
            prompt=f"[{subject}: 工装]" if has_anchor else "近景",
            motion_desc=action if i <= climax_count else "查看仪表",
            narration_segment="启动备用电路" if i <= climax_count and not silent else "",
            core_keywords=["应急指示灯"] if i == 4 and low_coverage else [],
        )
        for i in range(1, 5)
    ]
    # The keyword can be present in a keyframe but absent from the coverage search pool.
    if low_coverage:
        shots[3]["keyframes"] = [{"desc": "应急指示灯亮起", "t_sec": 1.0}]
    script = make_script(shots, characters=[{"identifier": subject}])
    script["meta"] = {"climax_keywords": [action]}
    validation = validate_script_gap(script, "")
    assert validation["distribution"]["climax_shots"] == climax_count
    assert bool(validation["low_coverage_shots"]) is low_coverage
    assert (validation["overall_pass"], gap_needs_full_regen(validation)) == expected
    assert not any("开篇前 3 个镜头" in m for m in validation["distribution"]["messages"])


def test_gap_standalone_path_reader_matches_in_memory_report(tmp_path, monkeypatch):
    from shared import chapter_reader

    source = "倒计时结束，机房备用电路切换完成。"
    draft = make_script([make_shot(index=1, narration_segment=source)])
    script_path, novel_path = str(tmp_path / "draft.json"), str(tmp_path / "source.txt")
    Path(script_path).write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    reads = []

    def read(path, chapter):
        reads.append((path, chapter))
        return source

    monkeypatch.setattr(chapter_reader, "extract_section", read)
    expected = build_gap_report(
        draft, source, chapter=2, script_path=script_path, novel_path=novel_path)
    assert reads == []
    assert generate_gap_report(script_path, novel_path, 2) == expected
    assert reads == [(novel_path, 2)]

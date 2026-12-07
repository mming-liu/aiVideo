"""rules_index.py 防腐烂校验（硬编码清理 2026-09-06 P0）.

RULES_INDEX 是「prompt 铁律 / constraint / validation / tests」的单一事实源。
索引本身若引用了不存在的 constraint 名、测试路径或 md 锚点，就会静默腐烂——
本测试把不变量锁死：索引里写的每一条引用都必须真实存在。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# ---------------------------------------------------------------------------
# R4（2026-12-06 constraints 收敛）退场豁免
# ---------------------------------------------------------------------------
# RULES_INDEX 是**版本历史**：条目里写的名字是「该版本引入/改动过什么」，
# 退场不改写历史（见 rules_index.py 顶部「退场登记」注释）。R4 把 45 个纯报告/
# 死约束连模块文件一并删除（登记见 constraints/__init__.py 顶部 R4 块）——历史
# 条目里这些名字与对应测试路径按登记豁免，除此之外仍必须全部可解析。
R4_RETIRED_CONSTRAINT_NAMES = frozenset({
    "axis_jump", "boat_width", "char_layout_sync", "char_side_continuity",
    "climax_completeness", "core_keyword_coverage", "dialogue_grounding",
    "duplicate_shot_merge", "duration_budget", "emotion_visualization_repair",
    "facing_to_gaze", "ff_lf_redundancy", "ff_lf_temporal", "frame_layouts_required",
    "frame_spec_consistency", "framing_jump", "hook_duration", "injury_continuity",
    "kf_blood_monotonic", "kf_event_order", "kf_frame_redundancy", "kf_monotonic",
    "kf_pose_anchor", "kf_pre_post_conflict", "kf_t_sec_bounds",
    "kf_time_window_alignment", "kf_timeline_normalize", "lf_desc_length",
    "motion_segment_kf_align", "motion_time_bounds", "motion_time_integrity",
    "multi_char_layout_depth", "opening_character_presence",
    "opening_empty_shot_cap", "opening_empty_shot_insert",
    "opening_empty_shot_remove", "opening_hook", "prop_position",
    "punch_density", "redguo_scene_char_limit", "restrained_emotion_chain",
    "short_shot_merge", "shot_count_bounds", "split_content_similarity",
    "weapon_state_consistency",
    # 约束名 ≠ 模块名的三个（injury_continuity / prop_position /
    # kf_pre_post_conflict 的 Constraint.name）
    "fatal_wound_continuity", "prop_spatial_anchor", "kf_temporal_consistency",
})

R4_RETIRED_TEST_PATHS = frozenset({
    "tests/step01_script_gen/constraints/test_motion_segment_kf_align.py",
    "tests/step01_script_gen/constraints/test_short_shot_merge.py",
    "tests/step01_script_gen/constraints/test_kf_monotonic.py",
    "tests/step01_script_gen/constraints/test_kf_t_sec_bounds.py",
    "tests/step01_script_gen/constraints/test_hook_duration.py",
    "tests/step01_script_gen/constraints/test_full_hardfix_kf_idempotency.py",
    "tests/step01_script_gen/constraints/test_duration_budget.py",
    "tests/step01_script_gen/constraints/test_ff_lf_temporal.py",
    "tests/step01_script_gen/constraints/test_framing_jump.py",
    "tests/step01_script_gen/constraints/test_opening_hook.py",
    # Phase 1（2026-12-07 整镜替换重构）退场测试：
    "tests/step01_script_gen/test_repair_shot_replacements.py",
})


# 2026-12-07（Phase 4-2 仓库坏债清理）：历史索引中指向**已清理测试**的条目豁免。
# 两类来源，均不属于"本仓库可运行测试"：
#   · O10（2026-11-28）把含作品词的旧用例隔离到本地 `tests_local/`（不入库），
#     该本地目录已随坏债清理清空 —— 24 个路径；
#   · 更早历史迭代的路径从未进入当前仓库历史（历史被重写/压缩）—— 24 个路径；
# RULES_INDEX 是版本历史，不回溯改写；测试若需恢复，在 tests_local/ 重建后从本表移除。
RETIRED_UNAVAILABLE_TEST_PATHS = frozenset({
    "tests/_video_gen/test_camera_movement_provider.py",
    "tests/shared/test_frame_spec.py",
    "tests/shared/test_kf_refs_per_frame.py",
    "tests/shared/test_motion_segments.py",
    "tests/shared/test_quality_gate.py",
    "tests/shared/test_semantic_barrier.py",
    "tests/step01_script_gen/constraints/test_axis_jump.py",
    "tests/step01_script_gen/constraints/test_climax_completeness.py",
    "tests/step01_script_gen/constraints/test_constraint_order_dependency.py",
    "tests/step01_script_gen/constraints/test_core_keyword_pollution_cleanup.py",
    "tests/step01_script_gen/constraints/test_emotion_visualization_repair.py",
    "tests/step01_script_gen/constraints/test_final_quality_normalizer.py",
    "tests/step01_script_gen/constraints/test_frame_anchor_rebuild.py",
    "tests/step01_script_gen/constraints/test_frame_spec_repair.py",
    "tests/step01_script_gen/constraints/test_group_actor_continuity.py",
    "tests/step01_script_gen/constraints/test_identity_unification.py",
    "tests/step01_script_gen/constraints/test_kf_event_order.py",
    "tests/step01_script_gen/constraints/test_kf_frame_redundancy.py",
    "tests/step01_script_gen/constraints/test_kf_pose_anchor.py",
    "tests/step01_script_gen/constraints/test_kf_pre_post_conflict.py",
    "tests/step01_script_gen/constraints/test_kf_time_window_alignment.py",
    "tests/step01_script_gen/constraints/test_kf_timeline_normalize.py",
    "tests/step01_script_gen/constraints/test_opening_empty_shot_cap.py",
    "tests/step01_script_gen/constraints/test_opening_empty_shot_remove.py",
    "tests/step01_script_gen/constraints/test_prop_position.py",
    "tests/step01_script_gen/constraints/test_redguo_scene_char_limit.py",
    "tests/step01_script_gen/constraints/test_restrained_emotion_chain.py",
    "tests/step01_script_gen/constraints/test_shot_index_renumber.py",
    "tests/step01_script_gen/constraints/test_split_content_similarity.py",
    "tests/step01_script_gen/constraints/test_split_continuity.py",
    "tests/step01_script_gen/constraints/test_structure_fixes_0912.py",
    "tests/step01_script_gen/constraints/test_surface_backfill.py",
    "tests/step01_script_gen/constraints/test_threat_gaze_coupling.py",
    "tests/step01_script_gen/test_action_load.py",
    "tests/step01_script_gen/test_golden_chapter_001.py",
    "tests/step01_script_gen/test_hook_quality_gate.py",
    "tests/step01_script_gen/test_hook_time_invariant.py",
    "tests/step01_script_gen/test_multi_person_staging_actions.py",
    "tests/step01_script_gen/test_person_boat_position.py",
    "tests/step01_script_gen/test_postfix_roots_0912.py",
    "tests/step01_script_gen/test_projected_timecode_score.py",
    "tests/step01_script_gen/test_regen_acceptance_gates.py",
    "tests/step01_script_gen/test_repair_mask_baseline.py",
    "tests/step01_script_gen/test_repair_patches.py",
    "tests/step01_script_gen/test_split_frame_layouts_kfs.py",
    "tests/step01_script_gen/test_split_shot_differentiation.py",
    "tests/step01_script_gen/test_timecode_split_gate.py",
    "tests/step01_script_gen/test_weapon_holder.py",
})

def _real_constraint_names() -> set[str]:
    """全部合法 Constraint 名：全局注册表（所有 provider 共用）."""
    from step01_script_gen.constraints import engine as eng
    return {c.name for c in eng.ALL_CONSTRAINTS}


def test_all_constraint_names_resolve():
    """constraints 字段里的每个名字必须是真实 Constraint.name 或独立检测器模块."""
    from step01_script_gen.rules_index import RULES_INDEX
    real = _real_constraint_names()
    bad: list[str] = []
    for version, entry in RULES_INDEX.items():
        for name in entry.get("constraints", []):
            # 合法性二选一：Constraint.name 命中，或 constraints/<name>.py 存在
            # （conflict_detector 等由 engine 直调的独立检测器）
            if name in real or (_PROJECT_ROOT / "step01_script_gen" / "constraints" / f"{name}.py").exists():
                continue
            if name in R4_RETIRED_CONSTRAINT_NAMES:
                continue
            bad.append(f"{version}: {name!r} 既非 Constraint.name 也无对应模块文件")
    assert not bad, "索引引用了不存在的 constraint：\n" + "\n".join(bad)


def test_all_test_paths_exist():
    """tests 字段里每个路径（文件或目录）必须真实存在.

    2026-11-28 O10：`tests/` 的 `.gitignore` 白名单清零后，含作品词的旧测试被统一
    隔离到 `tests_local/`（不入库、默认不收集）。索引里指向它们的历史条目**不再**
    视为腐烂：只要 `tests_local/` 下同名路径还在，就说明该验证点仍在本地可跑；
    两处都不存在才算真的过期。
    """
    from step01_script_gen.rules_index import RULES_INDEX
    bad: list[str] = []
    for version, entry in RULES_INDEX.items():
        for tp in entry.get("tests", []):
            if (_PROJECT_ROOT / tp).exists():
                continue
            relative = tp[len("tests/"):] if tp.startswith("tests/") else tp
            if (_PROJECT_ROOT / "tests_local" / relative).exists():
                continue
            if tp in R4_RETIRED_TEST_PATHS or tp in RETIRED_UNAVAILABLE_TEST_PATHS:
                continue
            bad.append(f"{version}: 测试路径不存在 {tp!r}")
    assert not bad, "索引引用了不存在的测试路径：\n" + "\n".join(bad)


def test_prompt_sections_resolve():
    """prompt_sections 的 `文件:锚点` 引用必须能在对应 md 中找到锚点文字.

    规则：`文件`（相对 step01_script_gen/ 包，兼容项目根）必须存在；带 `:锚点`
    的条目在锚点文字 ≥4 字时校验其出现（短文本/整文件引用不校验内容）。
    行号引用已废弃（md 一改就漂移），若出现 `（第N行）` 字样直接判失败。
    """
    from step01_script_gen.rules_index import RULES_INDEX
    bad: list[str] = []
    for version, entry in RULES_INDEX.items():
        for ref in entry.get("prompt_sections", []):
            if "（第" in ref and "行）" in ref:
                bad.append(f"{version}: prompt_sections 禁止行号引用（易漂移），改用锚点文字: {ref!r}")
                continue
            path_part, _, anchor = ref.partition(":")
            md = _PROJECT_ROOT / "step01_script_gen" / path_part
            if not md.exists():
                md = _PROJECT_ROOT / path_part
            if not md.exists():
                bad.append(f"{version}: prompt 文件不存在 {path_part!r}")
                continue
            anchor = anchor.strip().strip("（）()")
            # 2026-11-19：main.py 的实现已拆到 orchestrator/，锚点在编排源码整体里查
            if path_part.strip() == "main.py":
                from tests.verification_helpers import step01_source_text
                text = step01_source_text()
            else:
                text = md.read_text(encoding="utf-8")
            if len(anchor) >= 4 and anchor not in text:
                bad.append(f"{version}: 锚点 {anchor!r} 在 {path_part} 中找不到")
    assert not bad, "prompt_sections 引用失效：\n" + "\n".join(bad)


def test_index_dates_and_descending_order():
    """date 字段格式统一 YYYY-MM-DD；条目按版本号降序（最新在前）."""
    from step01_script_gen.rules_index import RULES_INDEX
    versions = list(RULES_INDEX.keys())
    for version, entry in RULES_INDEX.items():
        date = entry.get("date", "")
        if date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise AssertionError(f"{version}: date 格式应为 YYYY-MM-DD，得 {date!r}")

    def _vkey(v: str) -> tuple[int, int]:
        m = re.fullmatch(r"v(\d+)\.(\d+)", v)
        assert m, f"版本号格式应为 v<主>.<次>: {v!r}"
        return (int(m.group(1)), int(m.group(2)))

    keys = [_vkey(v) for v in versions]
    assert keys == sorted(keys, reverse=True), (
        f"条目应按版本号降序排列（最新在前），当前顺序: {versions}"
    )


def test_helper_functions():
    """get_rule_version 模糊匹配 / latest_version / all_constraint_names 基本语义."""
    from step01_script_gen.rules_index import (
        all_constraint_names,
        get_rule_version,
        latest_version,
    )
    # latest_version 语义断言：数值最大者（不写死版本号——写死是 change
    # detector，每次加版本都要改测试却测不到任何行为）
    from step01_script_gen.rules_index import RULES_INDEX, _version_key
    assert latest_version() == max(RULES_INDEX.keys(), key=_version_key)
    assert get_rule_version("v6.5") is not None  # 模糊匹配 → v6.5x 最新
    assert get_rule_version("v9.99") is None
    assert "ff_lf_temporal" in all_constraint_names()


def test_version_sort_is_numeric():
    """数值序回归（09-13）：字符串字典序在 v6.100 边界翻车（"v6.100"<"v6.70"）."""
    from step01_script_gen.rules_index import _version_key
    assert _version_key("v6.100") > _version_key("v6.70")
    assert _version_key("v6.100") > _version_key("v6.99")
    assert _version_key("v7.1") > _version_key("v6.100")

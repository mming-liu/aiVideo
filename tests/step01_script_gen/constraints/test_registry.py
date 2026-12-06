from __future__ import annotations


def test_registry_names_are_unique_and_provider_neutral():
    from step01_script_gen.constraints import ALL_CONSTRAINTS

    names = [constraint.name for constraint in ALL_CONSTRAINTS]
    assert len(names) == len(set(names))
    assert names
    assert not any(name.startswith("doubao_") for name in names)


def test_registry_has_no_provider_specific_repair_marker():
    from step01_script_gen.constraints import ALL_CONSTRAINTS

    markers = [constraint.repair_marker for constraint in ALL_CONSTRAINTS if constraint.repair_marker]
    assert markers
    assert not any("_DOUBAO_FIX_" in marker for marker in markers)


def test_shared_constraints_are_registered():
    from step01_script_gen.constraints import ALL_CONSTRAINTS

    names = {constraint.name for constraint in ALL_CONSTRAINTS}
    # `opening_empty_shot_insert` 已于 2026-12-05 退场（旧短剧开篇口径、纯报告、
    # 判据是固定词表）——不再属于「共享约束」；开场节奏仍由 opening_empty_shot_cap 守。
    # R4（2026-12-06 constraints 收敛）：`core_keyword_coverage`（纯报告）随
    # 关键词覆盖检测迁往质量门后一并退场，也不在此列。
    expected = {
        "role_anchor",
        "climax_distribution",
        "overshoulder_consistency",
        "frame_spec_repair",
        "mandatory_biz_fields",
        "narration_subtitle_consistency",
    }
    assert expected <= names

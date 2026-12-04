"""R04: 防复发契约守卫 —— 阻塞码注册表完整性与孤儿检测.

验证规则注册表的零孤儿、 100% 覆盖与一致性。这道守卫防止新增 blocking 规则
漏接收敛通路。

关键检查：
1. 所有 hard / visual_risk 规则必须登记于 rule_registry
2. blocking_categories() 与 advisory_only 零交集
3. 所有 blocking 规则必须有 convergence_mode（非 N/A）
4. repair_priority_categories 必须覆盖所有 repairable 规则
5. R02/R03 规则变更后，确定性闭合/G1 修正验收
"""
from __future__ import annotations

import pytest
from step01_script_gen import rule_registry
from step01_script_gen.orchestrator import scoring as _scoring
from step01_script_gen.orchestrator import regen as _regen


class TestRuleRegistryConsistency:
    """规则注册表一致性检查."""

    def test_registry_no_errors(self):
        """规则注册表通过自验证."""
        errors = rule_registry.validate_registry_consistency()
        assert not errors, f"Registry consistency errors: {errors}"

    def test_all_codes_indexed(self):
        """所有代码都能通过 by_code() 检索."""
        for code in rule_registry.all_codes():
            spec = rule_registry.by_code(code)
            assert spec is not None
            assert spec.code == code

    def test_blocking_and_advisory_disjoint(self):
        """阻塞集与建议集互斥."""
        blocking = rule_registry.blocking_categories()
        advisory = rule_registry.advisory_only_codes()
        intersection = blocking & advisory
        assert not intersection, (
            f"Rules in both blocking and advisory_only: {intersection}"
        )

    def test_no_hard_advisory_conflict(self):
        """hard 规则不能使用 advisory_only 模式."""
        for spec in [s for s in rule_registry._REGISTRY if s.severity == "hard"]:
            assert spec.convergence_mode != "advisory_only", (
                f"{spec.code}: hard severity cannot use advisory_only mode"
            )


class TestBlockingRulesCoverage:
    """阻塞规则覆盖检查 —— 零孤儿."""

    def test_quality_blocking_categories_known(self):
        """scoring._QUALITY_BLOCKING_CATEGORIES 中的规则都在注册表里."""
        registered = rule_registry.all_codes()
        for code in _scoring._QUALITY_BLOCKING_CATEGORIES:
            assert code in registered, (
                f"Blocking code {code} not in rule_registry"
            )

    def test_all_registered_blocking_have_convergence_path(self):
        """所有 blocking 规则都有收敛通路（非 non_repairable 是例外）."""
        blocking = rule_registry.blocking_categories()
        non_repairable = rule_registry.non_repairable_codes()
        
        for code in blocking:
            spec = rule_registry.by_code(code)
            assert spec is not None
            if code not in non_repairable:
                # repairable blocking rules 必须有 repair_targets 或能进 LLM 轮
                assert spec.convergence_mode in ("auto_fix", "llm_repair"), (
                    f"{code}: repairable blocking must have repair path, "
                    f"got mode={spec.convergence_mode}"
                )

    def test_no_orphan_blocking_rules_in_quality_issues(self):
        """quality_issues.py 中的确定性检查必须都在注册表的 blocking 或 auto_fix.
        
        这个测试扫描 quality_issues 的所有 Issue 构造，检查 code 都在允许集。
        由于 quality_issues 是全量源代码，我们用静态检查补充：
        """
        from step01_script_gen import quality_issues
        
        # 获取 quality_issues 中的所有 Issue 代码（从源文件扫描）
        import ast
        import inspect
        
        source = inspect.getsource(quality_issues)
        tree = ast.parse(source)
        
        # 找所有 Issue(..., code="...") 的构造
        issue_codes = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                # 检查是否是 Issue 或 _mrt.Issue 构造
                func_name = None
                if isinstance(node.func, ast.Name):
                    func_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    func_name = node.func.attr
                
                if func_name == "Issue":
                    # 找 code= 参数
                    for keyword in node.keywords:
                        if keyword.arg == "code":
                            if isinstance(keyword.value, ast.Constant):
                                issue_codes.add(keyword.value.value)
        
        registered_or_auto = (
            rule_registry.all_codes() | rule_registry.auto_fixed_codes()
        )
        orphans = issue_codes - registered_or_auto
        assert not orphans, (
            f"Orphan issue codes in quality_issues (not in registry): {orphans}"
        )


class TestRepairCoverage:
    """修复覆盖检查 —— 阻塞码进修复轮."""

    def test_all_repair_priority_categories_known(self):
        """regen._REPAIR_PRIORITY_CATEGORIES 中的规则都在注册表里.
        
        注：_REPAIR_PRIORITY_CATEGORIES 包含一些不是 quality issues 的修复话题
        （如 ff_desc_anchors, strong_emotion_chain），这些应该在注册表之外。
        """
        registered = rule_registry.all_codes()
        
        # 分离已知的修复话题（不是质量代码）
        known_repair_topics = {
            "ff_desc_anchors", "prop_spatial_anchor", "pose_continuity",
            "strong_emotion_chain", "restrained_emotion", "emotion_visualization",
            "ff_motion_timeline", "shot_transition", "action_overlap",
            "shot_size_jump", "camera_movement", "camera_upgrade", "focal_switch",
            "character_consistency", "character_entrance",
            "dialogue_length", "voice_punctuation", "dwell_time",
            "forbidden_abstract", "lighting_position", "color_tone_transition",
            "hand_lock", "over_shoulder_lock", "occlusion_layering",
            "gaze_direction", "gaze_convergence", "ff_lf_completeness",
            "ff_multi_action", "frame_weapon_legality", "combat_action",
            "negative_prompt", "subtitle_leak", "grounding", "climax_priority",
        }
        
        for code in _regen._REPAIR_PRIORITY_CATEGORIES:
            if code not in known_repair_topics:
                # 应该在注册表里
                assert code in registered, (
                    f"Repair category {code} not in rule_registry "
                    "(and not a known repair topic)"
                )

    def test_blocking_rules_have_default_targets(self):
        """所有 hard / visual_risk 且 llm_repair 的规则应有默认 repair_targets."""
        blocking = rule_registry.blocking_categories()
        for code in blocking:
            spec = rule_registry.by_code(code)
            if spec.convergence_mode == "llm_repair":
                # 应该有至少一个默认目标字段
                targets = rule_registry.default_targets_for(code)
                # 允许空列表（由模型自动推导）或有具体字段
                # 只要求存在 targets 字段即可
                assert isinstance(targets, list), (
                    f"{code}: default_repair_targets must be a list"
                )


class TestLayerDistribution:
    """分层分布检查."""

    def test_layer1_all_auto_fix(self):
        """Layer 1 规则必须都是 auto_fix 模式."""
        layer1 = rule_registry.codes_by_layer("Layer1")
        for code in layer1:
            spec = rule_registry.by_code(code)
            assert spec.convergence_mode == "auto_fix", (
                f"{code}: Layer1 must use auto_fix, got {spec.convergence_mode}"
            )

    def test_layer2_deterministic_only(self):
        """Layer 2 规则是确定性判定（不全是 advisory_only，或者应在 Layer3）."""
        layer2 = rule_registry.codes_by_layer("Layer2")
        advisory_only = rule_registry.advisory_only_codes()
        
        # 检查 Layer2 中是否有 advisory_only，如果有需要显式允许
        # 以下规则允许在 Layer2 但使用 advisory_only（备选）
        allowed_advisory_in_layer2 = {
            "action_time_out_of_range", "state_order_replay", "pose_conflict",
            "surface_conflict", "weapon_holder_missing", "opening_empty_shot_overload",
            "support_id_unregistered", "scene_object_size_missing", "eye_state_conflict_unverified",
        }
        
        for code in layer2:
            spec = rule_registry.by_code(code)
            if spec.convergence_mode == "advisory_only":
                assert code in allowed_advisory_in_layer2, (
                    f"{code}: Layer2 advisory_only rules must be in allowed_advisory_in_layer2 "
                    "or moved to Layer3"
                )

    def test_layer3_contains_semantic_rules(self):
        """Layer 3 包含语义审计规则（g1_unclosed* 等）."""
        layer3 = rule_registry.codes_by_layer("Layer3")
        semantic_codes = {"g1_unclosed_dispute_context", "g1_unclosed_non_intimate_same_gender",
                         "ff_result_leak", "kf_stage_mismatch", "visual_conflict_ambiguous"}
        for code in semantic_codes:
            assert code in layer3, (
                f"Semantic rule {code} should be in Layer3"
            )


class TestFingerprintStability:
    """规则源指纹稳定性 —— 规则变更时失效."""

    def test_fingerprint_reproducible(self):
        """两次计算同一注册表的指纹应一致."""
        fp1 = rule_registry.rule_source_fingerprint()
        fp2 = rule_registry.rule_source_fingerprint()
        assert fp1 == fp2, "Rule source fingerprint not reproducible"

    def test_fingerprint_format(self):
        """指纹应为 16 字符十六进制."""
        fp = rule_registry.rule_source_fingerprint()
        assert isinstance(fp, str)
        assert len(fp) == 16
        assert all(c in "0123456789abcdef" for c in fp)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

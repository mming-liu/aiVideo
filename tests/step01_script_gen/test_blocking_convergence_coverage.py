"""R04: 防复发契约守卫 —— 阻塞码注册表完整性、孤儿检测与 R03 校准门禁.

验证规则注册表的零孤儿、100% 覆盖与一致性，并锁死 R01–R03 全部行为边界。
"""
from __future__ import annotations

import ast
import copy
from pathlib import Path

from step01_script_gen import audit as _audit
from step01_script_gen import cross_field_checks as _cfc
from step01_script_gen import prompts as _prompts
from step01_script_gen import quality_issues as _qi
from step01_script_gen import rule_registry
from step01_script_gen import validation as _val
from step01_script_gen.orchestrator import regen as _regen
from step01_script_gen.orchestrator import repair_accept as _ra
from step01_script_gen.orchestrator import scoring as _scoring
from step01_script_gen.repair_fields import validate_repair_targets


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
    """阻塞规则全扫描覆盖检查 —— 零孤儿."""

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
                assert spec.convergence_mode in ("auto_fix", "llm_repair"), (
                    f"{code}: repairable blocking must have repair path, "
                    f"got mode={spec.convergence_mode}"
                )

    def test_no_orphan_blocking_rules_across_step01(self):
        """全量扫描 step01_script_gen/ 全部确定性 Issue 构造、CROSS_FIELD_CODES 与预检码，零孤儿."""
        registered = rule_registry.all_codes()
        root = Path(_qi.__file__).resolve().parent
        issue_codes: set[str] = set()
        for py_path in root.rglob("*.py"):
            source = py_path.read_text(encoding="utf-8-sig")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func_name = None
                if isinstance(node.func, ast.Name):
                    func_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    func_name = node.func.attr
                if func_name != "Issue":
                    continue
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    issue_codes.add(node.args[0].value)
                for keyword in node.keywords:
                    if keyword.arg == "code" and isinstance(keyword.value, ast.Constant):
                        if isinstance(keyword.value.value, str):
                            issue_codes.add(keyword.value.value)

        all_det_codes = (
            issue_codes
            | set(_cfc.CROSS_FIELD_CODES)
            | set(_qi._PREFLIGHT_GATE_CODES)
        )
        orphans = all_det_codes - registered
        assert not orphans, f"Orphan rule codes in step01_script_gen: {orphans}"


class TestRepairCoverage:
    """修复覆盖检查 —— 阻塞码进修复轮."""

    def test_all_repair_priority_categories_known(self):
        """regen._REPAIR_PRIORITY_CATEGORIES 中的规则都在注册表里."""
        registered = rule_registry.all_codes()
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
                assert code in registered, (
                    f"Repair category {code} not in rule_registry "
                    "(and not a known repair topic)"
                )

    def test_blocking_rules_have_default_targets(self):
        """R3：`default_repair_targets` 死字段已退场（**防回潮**）.

        退场依据：生产代码零消费（仅 accessor 与测试自检）；全部 41 条非空值
        过不了 `validate_repair_targets` 成对形状校验（v6.119 起要求成对对象，
        旧 `keyframes[*]` 通配格式早已退役）——它是与显式 repair_targets
        并存的**双轨授权假源**。

        授权唯一真源 = `repair_fields._REPAIR_CODE_FIELDS`（码表）+
        检测器**显式** `repair_targets`（按镜精确授权，如 `duration_budget`
        的可压缩余量分配），各由专属强断言测试覆盖（test_repair_targets /
        test_result_action_repair_targets 等）。
        """
        fields = rule_registry.RuleConvergenceSpec.__dataclass_fields__
        assert "default_repair_targets" not in fields
        assert not hasattr(rule_registry, "default_targets_for")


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
        """Layer 2 仅允许明确白名单的 advisory_only 规则."""
        layer2 = rule_registry.codes_by_layer("Layer2")
        # WP3（2026-12-10）：`action_time_out_of_range` 已按检测器口径改为
        # visual_risk/llm_repair，不再是 advisory_only，故从白名单移除
        # （`TestWp3ActionGateAlignment` 锁死新口径）。
        allowed_advisory_in_layer2 = {
            "state_order_replay", "pose_conflict",
            "surface_conflict", "weapon_holder_missing", "opening_empty_shot_overload",
            "support_id_unregistered", "scene_object_size_missing", "eye_state_conflict_unverified",
            "cross_shot_time_reversal", "cross_shot_lighting_conflict", "adjacent_state_break",
            "location_drift", "stage_progress_mismatch", "image_prompt_leak",
            "structural_write_sanctioned", "stale_prior_handoff", "ff_lf_static_layout",
        }
        for code in layer2:
            spec = rule_registry.by_code(code)
            if spec.convergence_mode == "advisory_only":
                assert code in allowed_advisory_in_layer2, (
                    f"{code}: Layer2 advisory_only rules must be in allowed_advisory_in_layer2 "
                    "or moved to Layer3"
                )

    def test_layer3_contains_semantic_rules(self):
        """Layer 3 包含语义审计规则与降级长度规则."""
        layer3 = rule_registry.codes_by_layer("Layer3")
        semantic_codes = {
            "g1_unclosed_dispute_context", "g1_unclosed_non_intimate_same_gender",
            "ff_result_leak", "kf_stage_mismatch", "visual_conflict_ambiguous",
            "ff_desc_length", "prompt_length_budget",
        }
        for code in semantic_codes:
            assert code in layer3, f"Semantic rule {code} should be in Layer3"


class TestWp3ActionGateAlignment:
    """WP3（2026-12-10）：动作/发声门的注册表口径必须与**检测器**一致."""

    def test_action_time_out_of_range_matches_detector(self):
        """`action_time_out_of_range` 曾标 advisory_only，与检测器 visual_risk 矛盾."""
        spec = rule_registry.by_code("action_time_out_of_range")
        assert spec is not None
        assert spec.severity == "visual_risk"
        assert spec.convergence_mode == "llm_repair"
        assert "action_time_out_of_range" in rule_registry.blocking_categories()
        assert "action_time_out_of_range" in rule_registry.repair_priority_categories()
        assert "action_time_out_of_range" not in rule_registry.advisory_only_codes()
        # 端到端：检测器实际产出的 severity/repairable 与注册表同口径。
        shot = {"index": 1, "duration_sec": 3.0,
                "motion_desc": "前2秒：阿甲静立；2-5秒：阿甲转身走出门外"}
        script = {"characters": [{"identifier": "阿甲"}], "shots": [shot]}
        issues, failed, _ = _qi.collect_structured_issues(
            script, set(), set(), checklist_runner=lambda _s: {"results": {}})
        assert not failed
        hits = [i for i in issues if i.code == "action_time_out_of_range"]
        assert hits, [i.code for i in issues]
        for issue in hits:
            assert issue.severity == spec.severity
            assert _qi.is_blocking(issue) is True
            assert issue.repairable is True
            assert issue.field_path == "motion_desc"

    def test_wp3_speech_and_motion_codes_registered_with_repair_path(self):
        """新增硬门/视觉风险码必须在注册表里且可交定向修复（零孤儿口径）."""
        expected = {
            "speech_speaker_not_on_screen": "hard",
            "mouth_block_actor_not_on_screen": "hard",
            "speech_window_text_not_in_shot_text": "hard",
            "subtitle_narration_mismatch": "hard",
            "speech_mouth_conflict": "visual_risk",
            "motion_time_label_invalid": "visual_risk",
        }
        blocking = rule_registry.blocking_categories()
        repairable = rule_registry.repair_priority_categories()
        for code, severity in expected.items():
            spec = rule_registry.by_code(code)
            assert spec is not None, f"{code} not registered"
            assert spec.severity == severity, (code, spec.severity)
            assert spec.convergence_mode == "llm_repair", (code, spec.convergence_mode)
            assert code in blocking, code
            assert code in repairable, code


class TestFingerprintStability:
    """规则源指纹稳定性."""

    def test_fingerprint_reproducible(self):
        fp1 = rule_registry.rule_source_fingerprint()
        fp2 = rule_registry.rule_source_fingerprint()
        assert fp1 == fp2

    def test_fingerprint_format(self):
        fp = rule_registry.rule_source_fingerprint()
        assert isinstance(fp, str)
        assert len(fp) == 16
        assert all(c in "0123456789abcdef" for c in fp)


# ============================================================================
# R03 专项正反例验收
# ============================================================================


class TestR03G1StructuralAndFlaky:
    """R03a: G1 精确结构字段实质变更关闭 + 整镜字节未改波动分流 + 改无关字段仍阻断."""

    def _make_issue(self, *, shot_id="1", field_path="frame_layouts.ff[0].on_screen",
                    evidence="角色甲站在船头"):
        return _qi.Issue(
            code="model_audit_OFFSCREEN_ACTIVE_STATE",
            severity="visual_risk",
            message="离场状态未同步",
            shot_id=shot_id,
            frame_id="ff",
            entity_id="角色甲",
            field_path=field_path,
            evidence=evidence,
            repair_targets=[{"shot_id": shot_id, "field_path": field_path}],
            repairable=True,
        )

    def test_g1_exact_structural_field_change_closes_even_when_prose_word_remains(self):
        """正例：精确结构字段实质变更 ⇒ G1 关闭（即使文案常见词仍在）."""
        issue = self._make_issue(
            field_path="frame_layouts.ff[0].on_screen",
            evidence="角色甲站在船头",
        )
        before = {
            "shots": [{
                "index": 1,
                "ff_desc": "角色甲站在船头望向江面",
                "prompt": "角色甲站在船头",
                "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}]},
            }]
        }
        after = copy.deepcopy(before)
        after["shots"][0]["frame_layouts"]["ff"][0]["on_screen"] = False

        flaky: list = []
        unclosed = _ra._g1_unclosed_issues(
            [issue], set(), after,
            prev_det_families=set(), now_det_families=set(),
            det_checked=True, prev_script=before,
            same_temperature=True, flaky_downgraded=flaky,
        )
        assert unclosed == []
        assert flaky == []

    def test_g1_unrelated_field_change_still_blocks(self):
        """反例：改了无关字段（如 duration_sec），结构字段未变且证据仍在 ⇒ 仍阻断."""
        issue = self._make_issue(
            field_path="frame_layouts.ff[0].on_screen",
            evidence="角色甲站在船头",
        )
        before = {
            "shots": [{
                "index": 1,
                "duration_sec": 5.0,
                "ff_desc": "角色甲站在船头望向江面",
                "prompt": "角色甲站在船头",
                "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}]},
            }]
        }
        after = copy.deepcopy(before)
        after["shots"][0]["duration_sec"] = 6.0

        flaky: list = []
        unclosed = _ra._g1_unclosed_issues(
            [issue], set(), after,
            prev_det_families=set(), now_det_families=set(),
            det_checked=True, prev_script=before,
            same_temperature=True, flaky_downgraded=flaky,
        )
        assert unclosed == [issue]
        assert flaky == []

    def test_g1_prose_field_change_without_evidence_disappearance_still_blocks(self):
        """反例：只改自由文本字段 prompt 且问题证据未消 ⇒ 不算精确结构字段关闭，仍阻断."""
        issue = self._make_issue(
            field_path="prompt",
            evidence="角色甲站在船头",
        )
        before = {
            "shots": [{
                "index": 1,
                "prompt": "角色甲站在船头（旧）",
                "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}]},
            }]
        }
        after = copy.deepcopy(before)
        after["shots"][0]["prompt"] = "角色甲站在船头（新）"

        flaky: list = []
        unclosed = _ra._g1_unclosed_issues(
            [issue], set(), after,
            prev_det_families=set(), now_det_families=set(),
            det_checked=True, prev_script=before,
            same_temperature=True, flaky_downgraded=flaky,
        )
        assert unclosed == [issue]
        assert flaky == []

    def test_g1_unchanged_shot_bytes_flaky_downgraded_to_advisory(self):
        """正例：整镜字节未改且同温复审不再报 ⇒ 分流至 flaky_downgraded 记 advisory."""
        issue = self._make_issue(field_path="prompt", evidence="角色甲站在船头")
        script = {
            "shots": [{
                "index": 1,
                "prompt": "角色甲站在船头",
                "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}]},
            }]
        }
        flaky: list = []
        unclosed = _ra._g1_unclosed_issues(
            [issue], set(), script,
            prev_det_families=set(), now_det_families=set(),
            det_checked=True, prev_script=copy.deepcopy(script),
            same_temperature=True, flaky_downgraded=flaky,
        )
        assert unclosed == []
        assert len(flaky) == 1
        assert flaky[0].severity == "advisory"
        assert flaky[0].code == issue.code


class TestR03MultiPersonStagingAndAudit:
    """R03b: multi_person_staging 2人降 advisory / ≥3人保持 visual_risk + 审计规则."""

    def _collect(self, shots):
        script = {
            "characters": [
                {"identifier": "甲"},
                {"identifier": "乙"},
                {"identifier": "丙"},
            ],
            "shots": shots,
        }
        issues, failed, _ = _qi.collect_structured_issues(
            script, _scoring._QUALITY_BLOCKING_CATEGORIES, _scoring._VIDEO_ONLY_CATEGORIES,
            checklist_runner=lambda s: {"results": {"multi_person_staging": _val._check_multi_person_staging(s["shots"], None, s["characters"])}},
        )
        assert not failed
        return [i for i in issues if i.code == "multi_person_staging"]

    def test_two_people_same_side_downgraded_to_advisory(self):
        shot = {
            "index": 1,
            "location": "厅堂",
            "ff_desc": "甲和乙并肩站立",
            "lf_desc": "甲和乙微笑",
            "prompt": "甲和乙并肩站立",
            "char_layout": [
                {"name": "甲", "position": "画左", "facing": "面向画右"},
                {"name": "乙", "position": "画左", "facing": "面向画右"},
            ],
        }
        hits = self._collect([shot])
        assert len(hits) == 1
        assert hits[0].severity == "advisory"
        assert not _qi.is_blocking(hits[0])

    def test_three_people_same_side_stays_visual_risk(self):
        shot = {
            "index": 2,
            "location": "厅堂",
            "ff_desc": "甲乙丙站立",
            "lf_desc": "甲乙丙站立",
            "prompt": "甲乙丙站立",
            "char_layout": [
                {"name": "甲", "position": "画左", "facing": "面向画右"},
                {"name": "乙", "position": "画左", "facing": "面向画右"},
                {"name": "丙", "position": "画左", "facing": "面向画右"},
            ],
        }
        hits = self._collect([shot])
        assert len(hits) == 1
        assert hits[0].severity == "visual_risk"
        assert _qi.is_blocking(hits[0])

    def test_audit_rules_include_two_person_semantic_dispute_rule(self):
        rules = _audit._AUDIT_RULES_TEMPLATE
        assert "2 人争吵/对峙/博弈" in rules
        assert "非亲密同性同席排同侧无纵深" in rules
        assert "visual_risk" in rules


class TestR03RepairTargetsAndPromptRule:
    """R03c: 3 个阻塞码填充有效 repair_targets + prompts 禁用离场角色名."""

    def test_repair_targets_populated_and_valid(self):
        shot = {
            "index": 1,
            "duration_sec": 6.0,
            "motion_desc": "前3秒：阿甲凝望远处；3-6秒：阿甲抬手挥动",
            "ff_desc": "黄昏院中，阿甲坐在石凳上，双手放在膝头，阿乙已退到画外",
            "lf_desc": "黄昏院中，阿甲坐在石凳上，双手放在膝头，阿乙已退到画外，保持姿势",
            "prompt": "黄昏院中，阿甲坐在石凳上，阿乙不在画面里",
            "keyframes": [{"t_sec": 3.0, "desc": "阿甲抬手", "stage": "approach"}],
            "frame_layouts": {
                "ff": [
                    {"name": "阿甲", "on_screen": True, "props": ["酒壶"]},
                    {"name": "阿乙", "on_screen": False, "props": []},
                ],
                "kfs": [[{"name": "阿甲", "on_screen": True, "props": []}]],
                "lf": [{"name": "阿甲", "on_screen": True, "props": ["酒壶"]}],
            },
            "char_layout": [{"name": "阿甲"}, {"name": "阿乙"}],
        }
        script = {
            "characters": [{"identifier": "阿甲"}, {"identifier": "阿乙"}],
            "shots": [shot],
        }
        issues, failed, _ = _qi.collect_structured_issues(
            script, _scoring._QUALITY_BLOCKING_CATEGORIES, _scoring._VIDEO_ONLY_CATEGORIES,
            checklist_runner=lambda _s: {"results": {}},
        )
        assert not failed
        by_code = {}
        for iss in issues:
            by_code.setdefault(iss.code, []).append(iss)

        shots_map = {"shot_1": shot}
        for code in ("offscreen_character_name_leak", "prop_sandwich_gap", "ff_lf_near_duplicate"):
            assert code in by_code, f"Expected {code} to fire"
            for iss in by_code[code]:
                assert iss.repair_targets, f"{code} must populate non-empty repair_targets"
                valid, rejected = validate_repair_targets(iss.repair_targets, shots_map)
                assert valid and not rejected, (code, valid, rejected)

    def test_prompts_include_offscreen_negation_no_name_rule(self):
        assert "离场否定描述禁用角色名" in _prompts.PROMPT_TEMPLATE
        assert "禁用角色名" in _prompts.OFFSCREEN_NEGATION_RULE
        rendered = _prompts.build_prompt("测试小说文本")
        assert "离场否定描述禁用角色名" in rendered

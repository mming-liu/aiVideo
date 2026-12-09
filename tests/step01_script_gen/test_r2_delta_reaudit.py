# -*- coding: utf-8 -*-
"""R1.1 边角补丁 + R2 修复轮局部增量终审（2026-12-06，零模型 / 零网络）.

R1.1（`master @ 98f30a6` 整函数复核挖出的 2 处接缝漏洞）：
  1. 补帧（`added_indices`）新增帧绕过基线名册检查 → 塞基线外角色必须拒收；
  2. 非目标 `hook` 镜未纳入非目标布局扫描 → 改 hook 布局必须拒收。

R2（把修复轮 25 分钟压到 ~6 分钟）：
  3. `_delta_reaudit_scope`：单镜改动 delta={s-1,s,s+1}；0 改动空集；
     >40% 或 hook 变化回退全章；
  4. `_delta_audit_context_block` / `build_audit_prompt(audit_shot_indices=…)`：
     提示词体积显著缩小、delta 内镜头完整 JSON、范围外单行索引；
  5. `_merge_delta_issues`：scope 外旧条目保留 / scope 内丢弃 / 同键去重；
  6. 默认参数（`audit_shot_indices=None`）下提示词与旧版逐字一致。
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step01_script_gen.audit import (                      # noqa: E402
    _delta_audit_context_block, build_audit_prompt,
)
from step01_script_gen.orchestrator.commit import (         # noqa: E402
    _delta_reaudit_scope,
)
from step01_script_gen.orchestrator.final_audit import (    # noqa: E402
    _merge_delta_issues,
)


# ---------------------------------------------------------------------------
# 夹具：匿名自足样本
# ---------------------------------------------------------------------------
def _shot(index, *, ff_pose="站立", kfs=2):
    return {
        "index": index, "prompt": "中景", "ff_desc": "甲站立", "lf_desc": "甲转身",
        "motion_desc": "", "narration_segment": "旁白", "subtitle": "字幕",
        "audio_cue": "",
        "keyframes": [{"t_sec": 1.0 + i, "desc": "第%d段" % (i + 1), "stage": "pre"}
                      for i in range(kfs)],
        "frame_layouts": {
            "ff": [{"name": "甲", "on_screen": True, "pose": ff_pose}],
            "lf": [{"name": "甲", "on_screen": True, "pose": "转身"}],
            "kfs": [[{"name": "甲", "on_screen": True, "pose": "站立"}],
                    [{"name": "甲", "on_screen": True, "pose": "转身"}]][:kfs]},
    }


def _script(n=6):
    return {"hook": None, "fps": 24, "total_duration": float(n),
            "shots": [_shot(i) for i in range(1, n + 1)],
            "characters": [{"identifier": "甲"}]}


# ---------------------------------------------------------------------------
# R2：增量终审范围决策
# ---------------------------------------------------------------------------
class TestDeltaReauditScope:
    def test_zero_change_returns_empty_set(self):
        prev = _script(6)
        assert _delta_reaudit_scope(copy.deepcopy(prev), prev) == set()

    def test_single_shot_change_covers_neighbors(self):
        prev = _script(6)
        cur = copy.deepcopy(prev)
        cur["shots"][3]["ff_desc"] = "甲换了个站法"     # 镜 4
        assert _delta_reaudit_scope(cur, prev) == {3, 4, 5}

    def test_more_than_40_percent_falls_back_to_full_audit(self):
        prev = _script(6)
        cur = copy.deepcopy(prev)
        for i in range(4):                               # 4/6 > 40%（cap=2）
            cur["shots"][i]["ff_desc"] = "镜%d改了" % (i + 1)
        assert _delta_reaudit_scope(cur, prev) is None

    def test_hook_change_falls_back_to_full_audit(self):
        prev = _script(6)
        cur = copy.deepcopy(prev)
        cur["hook"] = {"prompt": "新钩子"}
        assert _delta_reaudit_scope(cur, prev) is None

    def test_no_prev_script_returns_none(self):
        assert _delta_reaudit_scope(_script(6), None) is None

    def test_boundary_shot_neighbors_are_clamped_to_legal_ids(self):
        """镜 1 的左邻（镜 0 不存在）不出现在 scope 里."""
        prev = _script(6)
        cur = copy.deepcopy(prev)
        cur["shots"][0]["ff_desc"] = "改了首镜"
        assert _delta_reaudit_scope(cur, prev) == {1, 2}


# ---------------------------------------------------------------------------
# R2：增量提示词
# ---------------------------------------------------------------------------
class TestDeltaAuditPrompt:
    def _full_prompt(self, script):
        return build_audit_prompt("原文", {"goal": "x"}, script)

    def test_delta_prompt_is_substantially_smaller(self):
        script = _script(25)
        full = self._full_prompt(script)
        delta = build_audit_prompt("原文", {"goal": "x"}, script,
                                   audit_shot_indices={12})
        assert len(delta) < len(full) * 0.6, (len(delta), len(full))

    def test_in_scope_shots_have_full_json_out_of_scope_are_indexed(self):
        script = _script(6)
        text = build_audit_prompt("原文", {}, script, audit_shot_indices={3})
        assert "镜 3" in text                                   # 范围声明
        # delta 内镜头完整 JSON（含 frame_layouts）且只有 1 镜
        ctx = _delta_audit_context_block("原文", {}, script, {3})
        assert ctx.count("frame_layouts") == 1
        assert "镜1" in text                                    # 范围外单行索引

    def test_default_none_keeps_prompt_byte_identical(self):
        """`audit_shot_indices=None`（默认）= 全章行为与旧版逐字一致."""
        script = _script(6)
        assert (build_audit_prompt("原文", {"goal": "x"}, script)
                == self._full_prompt(script))

    def test_delta_context_rules_and_novel_are_kept(self):
        """规则段、原文、故事规划**不裁剪**（跨镜连戏仍需上下文）."""
        script = _script(6)
        text = _delta_audit_context_block("第一行原文", {"goal": "x"},
                                          script, {2})
        assert "第一行原文" in text and "goal" in text
        assert "仅作上下文参考" in text or "不送审" in text

    def test_delta_context_carries_full_chapter_duration_fields(self):
        """时长规则判 `body_duration`，delta 视图必须给**全章**三个口径.

        旧实现只传 `total_duration`，增量终审只能拿它或「范围内几镜之和」冒充
        正片时长——规则 6 判的不是这两个数。
        """
        script = {"hook": {"duration_sec": 5.0}, "total_duration": 120.0,
                  "shots": [{"index": 1, "duration_sec": 40.0},
                            {"index": 2, "duration_sec": 45.0},
                            {"index": 3, "duration_sec": 30.0}]}
        ctx = _delta_audit_context_block("原文", {}, script, {2})
        assert '"body_duration": 115.0' in ctx, ctx
        assert '"hook_duration": 5.0' in ctx, ctx
        assert '"total_duration": 120.0' in ctx, ctx
        assert "只按 `body_duration` 判" in ctx
        assert "不重复判定全章总时长" in ctx


# ---------------------------------------------------------------------------
# R2：增量 issue 合并
# ---------------------------------------------------------------------------
class TestMergeDeltaIssues:
    def test_out_of_scope_prev_issues_are_kept(self):
        prev = [{"code": "A", "shot_id": "3", "severity": "hard"}]
        merged, diag = _merge_delta_issues(prev, [], {4})
        assert [i["code"] for i in merged] == ["A"]
        assert diag["carried"] == 1

    def test_in_scope_prev_issues_are_dropped(self):
        prev = [{"code": "B", "shot_id": "4", "severity": "hard"}]
        merged, diag = _merge_delta_issues(prev, [], {3, 4, 5})
        assert merged == []
        assert diag["dropped_in_scope"] == 1

    def test_cross_scope_prev_issue_is_dropped(self):
        """落点**横跨** scope 边界的旧条目 → 丢弃（增量结论对该镜说了算）."""
        prev = [{"code": "C", "severity": "hard",
                 "repair_targets": [{"shot_id": "2"}, {"shot_id": "4"}]}]
        merged, diag = _merge_delta_issues(prev, [], {4})
        assert merged == [] and diag["dropped_in_scope"] == 1

    def test_same_key_prev_issue_yields_to_new(self):
        """scope **外**同键旧条目被新条目覆盖（模型越界重报同一条时，新结论为准）."""
        prev = [{"code": "D", "shot_id": "9", "field_path": "ff_desc",
                 "severity": "warning"}]
        new = [{"code": "D", "shot_id": "9", "field_path": "ff_desc",
                "severity": "hard"}]
        merged, diag = _merge_delta_issues(prev, new, {3})
        assert len(merged) == 1 and merged[0]["severity"] == "hard"
        assert diag["dropped_dup"] == 1

    def test_no_shot_prev_issue_is_kept(self):
        """无落点（全局/结构类）旧条目 → 保留（交确定性门与提交判定处置）."""
        prev = [{"code": "G", "severity": "hard", "message": "全局结构"}]
        merged, diag = _merge_delta_issues(prev, [], {4})
        assert [i["code"] for i in merged] == ["G"] and diag["carried"] == 1

    def test_prefixed_shot_id_is_normalized_to_bare_index(self):
        """R2 收尾：`"shot_9"` 旧记法落点应归一化成裸镜号 `"9"`.

        delta_scope 是裸序号（`_delta_reaudit_scope` 产出），旧 issue 若带
        前缀记法且不归一，会与 scope 失配 → scope 内旧条目被误判 scope 外
        僵尸保留。repair_targets 与顶层 shot_id 两侧都要归一。
        """
        # 顶层 shot_id 带前缀：镜 9 在 scope 内 → 必须丢弃
        prev = [{"code": "A", "shot_id": "shot_9", "severity": "hard"}]
        merged, diag = _merge_delta_issues(prev, [], {"8", "9", "10"})
        assert merged == [] and diag["dropped_in_scope"] == 1
        # scope 外（镜 9 ∉ {10,11}）→ 保留
        merged2, diag2 = _merge_delta_issues(prev, [], {"10", "11"})
        assert [i["code"] for i in merged2] == ["A"] and diag2["carried"] == 1
        # repair_targets[*].shot_id 带前缀：跨 scope 边界 → 丢弃
        prev3 = [{"code": "B", "severity": "hard",
                  "repair_targets": [{"shot_id": "shot_8"}, {"shot_id": "9"}]}]
        merged3, diag3 = _merge_delta_issues(prev3, [], {9})
        assert merged3 == [] and diag3["dropped_in_scope"] == 1


class TestDeltaReasoningEffort:
    """Phase 4-1：未设增量 env 时沿用 AUDIT_REASONING_EFFORT；显式设 none 时仅 R2 生效且身份同步."""

    def test_delta_inherits_global_effort_when_unset_and_respects_explicit_none(self, monkeypatch):
        from step01_script_gen import audit as au
        from step01_script_gen import commit_gate as cg
        from step01_script_gen.orchestrator import final_audit as fa
        from _text_gen import models as tm

        monkeypatch.setenv("AUDIT_REASONING_EFFORT", "low")
        monkeypatch.delenv("AUDIT_DELTA_REASONING_EFFORT", raising=False)
        monkeypatch.setenv("AUDIT_PARSE_RETRIES", "0")

        efforts: list[str | None] = []

        class _Svc:
            def generate(self, req):
                efforts.append(req.reasoning_effort)
                return tm.TextGenerationResult(success=True, text='{"issues": []}')

        monkeypatch.setattr(au, "create_service", lambda *a, **k: _Svc())
        monkeypatch.setattr(cg, "pre_audit_enabled", lambda: False)
        monkeypatch.setattr(fa, "_write_audit_adjudication", lambda *a, **k: None)

        sc = _script(4)
        res_full = fa._run_final_semantic_audit(sc, "原文", {})
        res_delta_default = fa._run_final_semantic_audit(
            sc, "原文", {}, delta_scope={2}, prev_audit=res_full,
        )
        assert res_full["status"] == "ok" and res_delta_default["status"] == "ok"
        assert efforts == ["low", "low"]

        monkeypatch.setenv("AUDIT_DELTA_REASONING_EFFORT", "none")
        res_full_still_low = fa._run_final_semantic_audit(sc, "原文", {})
        res_delta_none = fa._run_final_semantic_audit(
            sc, "原文", {}, delta_scope={2}, prev_audit=res_full_still_low,
        )
        assert efforts[2:] == ["low", "none"]
        assert res_delta_default["content_identity"] != res_delta_none["content_identity"]

    def test_delta_identity_respects_delta_env_override(self, monkeypatch):
        from step01_script_gen import audit as au

        monkeypatch.setenv("AUDIT_REASONING_EFFORT", "low")
        monkeypatch.delenv("AUDIT_DELTA_REASONING_EFFORT", raising=False)
        sc = _script(4)
        id_inherited = au.final_audit_request_identity(
            "原文", {}, sc, audit_shot_indices={2},
        )
        monkeypatch.setenv("AUDIT_DELTA_REASONING_EFFORT", "none")
        id_none = au.final_audit_request_identity(
            "原文", {}, sc, audit_shot_indices={2},
        )
        assert id_inherited != id_none


# ---------------------------------------------------------------------------
# 单调收敛：Round 0 开放初审 → Round 1+ verify_only 窄化验修 + Tier-1/2 分层
# ---------------------------------------------------------------------------
class TestVerifyOnlyMonotonicConvergence:
    """覆写第 1 章 R3→R4 真实故障场景，锁定单调收敛不变量."""

    def test_verify_only_prompt_and_identity_isolate_from_open_audit(self):
        from step01_script_gen import audit as au
        from step01_script_gen.orchestrator.final_audit import _final_audit_identity

        sc = _script(10)
        pending = [{
            "code": "model_audit_PROP_CONTINUITY",
            "shot_id": "8",
            "frame_id": "ff",
            "entity_id": "角色乙",
            "field_path": "prompt",
            "evidence": "斜插一枝步摇",
            "message": "镜7已落水，镜8仍写佩戴",
            "repair_targets": [{"shot_id": "8", "field_path": "prompt"}],
        }]
        prompt = au.build_audit_prompt(
            "原文", {}, sc,
            audit_shot_indices={7, 8, 9},
            verify_only=True,
            changed_shots={"8"},
            pending_issues=pending,
        )
        assert "VERIFICATION_ONLY" in prompt
        assert "PROP_CONTINUITY" in prompt
        assert "model_audit_PROP_CONTINUITY" not in prompt
        assert "斜插一枝步摇" in prompt
        assert "本轮改动镜头（changed_shots）完整内容" in prompt
        # changed_shots 只有镜 8 给完整 frame_layouts JSON，邻镜 7/9 只给单行摘要
        assert prompt.count('"frame_layouts"') == 1
        assert "镜7 [" in prompt and "镜9 [" in prompt
        assert "严禁" in prompt

        id_open = au.final_audit_request_identity("原文", {}, sc, audit_shot_indices={7, 8, 9})
        id_verify = au.final_audit_request_identity(
            "原文", {}, sc,
            audit_shot_indices={7, 8, 9},
            verify_only=True,
            changed_shots={"8"},
            pending_issues=pending,
        )
        id_verify_other = au.final_audit_request_identity(
            "原文", {}, sc,
            audit_shot_indices={7, 8, 9},
            verify_only=True,
            changed_shots={"8"},
            pending_issues=[],
        )
        assert id_open != id_verify
        assert id_verify != id_verify_other
        # orchestrator `_final_audit_identity` 同源隔离
        assert _final_audit_identity(
            sc, "原文", {}, [], "m", "r1", verify_only=False,
        ) != _final_audit_identity(
            sc, "原文", {}, [], "m", "r1",
            verify_only=True, changed_shots={"8"}, pending_issues=pending,
        )

    def test_merge_stops_whack_a_mole_on_ch1_r3_to_r4_replay(self):
        """单测 2（纯函数口径）：复现第 1 章 R3→R4 场景，合并后 0 blocking 直接收敛."""
        from step01_script_gen.orchestrator.final_audit import _audit_blocking_records

        pending = [{
            "code": "model_audit_PROP_CONTINUITY",
            "shot_id": "8",
            "frame_id": "ff",
            "entity_id": "角色乙",
            "field_path": "prompt",
            "evidence": "斜插一枝步摇",
            "severity": "visual_risk",
        }]
        # R3 旧结论：shot 7/9 为 0 blocking，shot 8 有 1 条旧 warning + 1 条 PROP_CONTINUITY
        prev_issues = [
            {
                "code": "model_audit_KF_STAGE_MISMATCH",
                "shot_id": "8",
                "frame_id": "kf0",
                "entity_id": "神秘人",
                "field_path": "keyframes[0].desc",
                "evidence": "水面平静",
                "severity": "warning",
            },
            dict(pending[0]),
        ]
        # R4 模型：shot 8 的 PROP_CONTINUITY 已修好省略；但对未改 7/9 新报 Tier-2 blocking，
        # 且把 shot 8 旧 warning 升级为 blocking。
        r4_new_issues = [
            {"code": "model_audit_FF_RESULT_LEAK", "shot_id": "7", "frame_id": "ff",
             "field_path": "ff_desc", "evidence": "鱼线绷直钓竿弯下", "severity": "blocking"},
            {"code": "model_audit_KF_STAGE_MISMATCH", "shot_id": "7", "frame_id": "kf1",
             "field_path": "keyframes[1].desc", "evidence": "步摇已落水", "severity": "blocking"},
            {"code": "model_audit_KF_STAGE_MISMATCH", "shot_id": "9", "frame_id": "kf1",
             "field_path": "keyframes[1].desc", "evidence": "画右船舷已空无一人", "severity": "blocking"},
            {"code": "model_audit_KF_STAGE_MISMATCH", "shot_id": "8", "frame_id": "kf0",
             "field_path": "keyframes[0].desc", "evidence": "水面平静", "severity": "blocking"},
        ]
        merged, diag = _merge_delta_issues(
            prev_issues, r4_new_issues, {7, 8, 9},
            verify_only=True, changed_shots={"8"}, pending_issues=pending,
        )
        assert diag["verify_only"] is True
        assert _audit_blocking_records({"issues": merged}) == []
        assert merged == []

    def test_merge_filters_unchanged_neighbor_even_when_tier1_hallucinated(self):
        """即使 verify_only 模型对未改动邻镜新报了 Tier-1 编码，单镜新条目仍被确定性过滤."""
        from step01_script_gen.orchestrator.final_audit import _audit_blocking_records

        new_issues = [{
            "code": "model_audit_SUBJECT_DISAPPEAR",
            "shot_id": "7",
            "frame_id": "lf",
            "entity_id": "老农",
            "field_path": "frame_layouts.lf",
            "evidence": "消失",
            "severity": "blocking",
            "repair_targets": [{"shot_id": "7", "field_path": "frame_layouts.lf"}],
        }]
        merged, diag = _merge_delta_issues(
            [], new_issues, {7, 8, 9},
            verify_only=True, changed_shots={"8"}, pending_issues=[],
        )
        assert diag["filtered_unchanged_shot"] == 1
        assert _audit_blocking_records({"issues": merged}) == []

    def test_tier1_regression_on_changed_shot_or_cross_shot_is_blocked(self):
        """单测 3：修复 shot_8 引入 Tier-1 新致命错（本镜或跨镜关联）仍保留为 blocking 拦截."""
        from step01_script_gen.orchestrator.final_audit import _audit_blocking_records

        direct_tier1 = {
            "code": "model_audit_DEAD_CHARACTER_PRESENT",
            "shot_id": "8",
            "frame_id": "ff",
            "entity_id": "刺客",
            "field_path": "prompt",
            "evidence": "刺客站在船头",
            "severity": "blocking",
            "repair_targets": [{"shot_id": "8", "field_path": "prompt"}],
        }
        cross_tier1 = {
            "code": "model_audit_SUBJECT_DISAPPEAR",
            "shot_id": "9",
            "frame_id": "ff",
            "entity_id": "角色乙",
            "field_path": "frame_layouts.ff",
            "evidence": "从船头消失",
            "severity": "blocking",
            "related_shot_ids": ["8"],
            "repair_targets": [{"shot_id": "9", "field_path": "frame_layouts.ff"}],
        }
        merged, _ = _merge_delta_issues(
            [], [direct_tier1, cross_tier1], {7, 8, 9},
            verify_only=True, changed_shots={"8"}, pending_issues=[],
        )
        assert [i["code"] for i in _audit_blocking_records({"issues": merged})] == [
            "model_audit_DEAD_CHARACTER_PRESENT",
            "model_audit_SUBJECT_DISAPPEAR",
        ]

    def test_end_to_end_commit_converges_on_ch1_r3_to_r4_replay(self, tmp_path, monkeypatch):
        """提交闭环端到端：R0 含 Tier-1 + Tier-2 → R1 走 verify_only，哪怕模型翻案 7/9 并升级 8 旧告警，仍 0 blocking 收敛 COMMITTED."""
        import step01_script_gen.audit as au
        import step01_script_gen.main as m
        from step01_script_gen.quality_issues import Issue, RULE_VERSION
        from tests.step01_script_gen.test_step01_commit import _script as _full_script

        ch_dir = tmp_path / "part_01_b" / "chapter_001"
        ch_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(m, "CHAPTER_DIR", ch_dir)
        monkeypatch.setattr(m, "OUTPUT_FILE", ch_dir / "script_result.json")
        monkeypatch.setattr(m, "collect_structured_issues", lambda *a, **k: ([], False, RULE_VERSION))
        monkeypatch.setattr(m, "_score_script", lambda s, t="": {"total": 100.0})
        monkeypatch.setattr(m, "_step01_now", lambda: "2026-12-08T12:00:00")
        monkeypatch.setattr(m, "_step01_run_id", lambda: "monotonic-test-run")

        sc = _full_script(10)
        sc["shots"][7]["prompt"] = "[中景] 甲佩戴旧玉佩站在庭院"
        sc["shots"][7]["keyframes"][0]["desc"] = "风起云涌"

        audit_calls: list[dict] = []
        repair_seen_issues: list[list] = []

        def fake_audit(novel, plan, script, **kwargs):
            audit_calls.append({
                "verify_only": bool(kwargs.get("verify_only")),
                "changed_shots": set(kwargs.get("changed_shots") or ()),
                "pending_codes": [i.get("code") for i in (kwargs.get("pending_issues") or [])],
            })
            n = len(audit_calls)
            res = au.AuditResult("ok", [], "")
            if n == 1:
                res.issues = [
                    Issue(code="model_audit_PROP_CONTINUITY", severity="visual_risk",
                          message="玉佩前镜已碎", shot_id="8", frame_id="ff", entity_id="甲",
                          field_path="prompt", evidence="佩戴旧玉佩",
                          repair_targets=[{"shot_id": "8", "field_path": "prompt"}], repairable=True),
                    Issue(code="model_audit_KF_STAGE_MISMATCH", severity="advisory",
                          message="建议描写人物动作", shot_id="8", frame_id="kf0",
                          field_path="keyframes[0].desc", evidence="风起云涌",
                          repair_targets=[{"shot_id": "8", "field_path": "keyframes[0].desc"}], repairable=True),
                    Issue(code="model_audit_FF_RESULT_LEAK", severity="visual_risk",
                          message="非Tier1微瑕", shot_id="9", frame_id="ff",
                          field_path="ff_desc", evidence="甲站立",
                          repair_targets=[{"shot_id": "9", "field_path": "ff_desc"}], repairable=True),
                ]
            else:
                res.issues = [
                    Issue(code="model_audit_FF_RESULT_LEAK", severity="visual_risk",
                          message="翻案7", shot_id="7", field_path="ff_desc", evidence="甲站立",
                          repair_targets=[{"shot_id": "7", "field_path": "ff_desc"}], repairable=True),
                    Issue(code="model_audit_KF_STAGE_MISMATCH", severity="visual_risk",
                          message="翻案9", shot_id="9", field_path="keyframes[0].desc", evidence="第一帧",
                          repair_targets=[{"shot_id": "9", "field_path": "keyframes[0].desc"}], repairable=True),
                    Issue(code="model_audit_KF_STAGE_MISMATCH", severity="visual_risk",
                          message="升级8旧warning", shot_id="8", field_path="keyframes[0].desc", evidence="风起云涌",
                          repair_targets=[{"shot_id": "8", "field_path": "keyframes[0].desc"}], repairable=True),
                ]
            return res

        monkeypatch.setattr(au, "run_same_model_audit_with_status", fake_audit)

        def fake_repair(script, novel_text, **kw):
            repair_seen_issues.append([
                (str(getattr(i, "shot_id", "")), getattr(i, "code", ""), getattr(i, "severity", ""))
                for i in (kw.get("audit_issues") or [])
            ])
            out = copy.deepcopy(script)
            out["shots"][7]["prompt"] = "[中景] 甲空手站在庭院"
            return out

        monkeypatch.setattr(m, "_repair_shot_warnings", fake_repair)
        _, summary = m._commit_step01_outputs(sc, "")

        assert summary["status"] == "COMMITTED", summary
        assert len(audit_calls) == 2
        assert audit_calls[0]["verify_only"] is False
        assert audit_calls[1]["verify_only"] is True
        assert audit_calls[1]["changed_shots"] == {"8"}
        assert audit_calls[1]["pending_codes"] == ["model_audit_PROP_CONTINUITY"]
        assert ("8", "model_audit_PROP_CONTINUITY", "visual_risk") in repair_seen_issues[0]
        assert ("8", "model_audit_KF_STAGE_MISMATCH", "advisory") in repair_seen_issues[0]
        assert not any(sid == "9" for sid, _, _ in repair_seen_issues[0])

    def test_end_to_end_commit_blocks_new_tier1_introduced_during_repair(self, tmp_path, monkeypatch):
        """端到端反例：修复 shot_8 时引入 Tier-1 新致命错 `DEAD_CHARACTER_PRESENT`，必须拦截而非误过滤."""
        import step01_script_gen.audit as au
        import step01_script_gen.main as m
        from step01_script_gen.quality_issues import Issue, RULE_VERSION
        from tests.step01_script_gen.test_step01_commit import _script as _full_script

        ch_dir = tmp_path / "part_01_d" / "chapter_001"
        ch_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(m, "CHAPTER_DIR", ch_dir)
        monkeypatch.setattr(m, "OUTPUT_FILE", ch_dir / "script_result.json")
        monkeypatch.setattr(m, "collect_structured_issues", lambda *a, **k: ([], False, RULE_VERSION))
        monkeypatch.setattr(m, "_score_script", lambda s, t="": {"total": 100.0})

        sc = _full_script(10)
        sc["shots"][7]["prompt"] = "[中景] 甲佩戴旧玉佩站在庭院"

        def fake_audit(novel, plan, script, **kwargs):
            res = au.AuditResult("ok", [], "")
            if not kwargs.get("verify_only"):
                res.issues = [
                    Issue(code="model_audit_PROP_CONTINUITY", severity="visual_risk",
                          message="玉佩前镜已碎", shot_id="8", frame_id="ff", entity_id="甲",
                          field_path="prompt", evidence="佩戴旧玉佩",
                          repair_targets=[{"shot_id": "8", "field_path": "prompt"}], repairable=True),
                ]
            else:
                res.issues = [
                    Issue(code="model_audit_DEAD_CHARACTER_PRESENT", severity="visual_risk",
                          message="已故角色再次活人出场", shot_id="8", frame_id="ff", entity_id="亡者",
                          field_path="prompt", evidence="亡者站在门旁",
                          repair_targets=[{"shot_id": "8", "field_path": "prompt"}], repairable=True),
                ]
            return res

        monkeypatch.setattr(au, "run_same_model_audit_with_status", fake_audit)

        round_no = {"n": 0}

        def fake_repair(script, novel_text, **kw):
            round_no["n"] += 1
            out = copy.deepcopy(script)
            if round_no["n"] == 1:
                out["shots"][7]["prompt"] = "[中景] 亡者站在门旁"
            return out  # 后续不再变化 → no_progress 阻断

        monkeypatch.setattr(m, "_repair_shot_warnings", fake_repair)
        _, summary = m._commit_step01_outputs(sc, "")
        assert summary["status"] == "BLOCK", summary
        assert [b["code"] for b in summary["blocking"]] == ["model_audit_DEAD_CHARACTER_PRESENT"]

    def test_round0_only_tier2_commits_immediately_without_repair(self, tmp_path, monkeypatch):
        """提交门绝不因 Tier-2 残留而 BLOCK：Round 0 只有 Tier-2 时零修复直接 COMMITTED."""
        import step01_script_gen.audit as au
        import step01_script_gen.main as m
        from step01_script_gen.quality_issues import Issue, RULE_VERSION
        from tests.step01_script_gen.test_step01_commit import _script as _full_script

        ch_dir = tmp_path / "part_01_c" / "chapter_001"
        ch_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(m, "CHAPTER_DIR", ch_dir)
        monkeypatch.setattr(m, "OUTPUT_FILE", ch_dir / "script_result.json")
        monkeypatch.setattr(m, "collect_structured_issues", lambda *a, **k: ([], False, RULE_VERSION))
        monkeypatch.setattr(m, "_score_script", lambda s, t="": {"total": 100.0})

        def fake_audit(*a, **kw):
            res = au.AuditResult("ok", [], "")
            res.issues = [
                Issue(code="model_audit_FF_RESULT_LEAK", severity="visual_risk",
                      message="m", shot_id="1", field_path="ff_desc", evidence="甲站立",
                      repair_targets=[{"shot_id": "1", "field_path": "ff_desc"}], repairable=True),
                Issue(code="model_audit_SPATIAL_CONTINUITY_CONFLICT", severity="visual_risk",
                      message="m", shot_id="2", field_path="motion_desc", evidence="转身",
                      repair_targets=[{"shot_id": "2", "field_path": "motion_desc"}], repairable=True),
            ]
            return res

        monkeypatch.setattr(au, "run_same_model_audit_with_status", fake_audit)
        repairs = {"n": 0}
        monkeypatch.setattr(m, "_repair_shot_warnings", lambda *a, **k: repairs.__setitem__("n", repairs["n"] + 1))

        _, summary = m._commit_step01_outputs(_full_script(3), "")
        assert summary["status"] == "COMMITTED", summary
        assert repairs["n"] == 0
        assert summary["audit_repair_rounds"] == 0
        on_disk = json.loads((ch_dir / "step01_audit.json").read_text(encoding="utf-8"))
        assert on_disk["tier2_downgrades"] == {
            "count": 2,
            "codes": ["FF_RESULT_LEAK", "SPATIAL_CONTINUITY_CONFLICT"],
        }

    def test_verify_only_parser_strips_double_prefix_and_preserves_message_fallback(self, monkeypatch):
        """模型在 verify_only 下若回写 model_audit_ 前缀或只写 message，解析器不产生双前缀也不吞掉建议."""
        from types import SimpleNamespace
        import step01_script_gen.audit as au

        payload = {
            "issues": [
                {
                    "code": "model_audit_DEAD_CHARACTER_ON_SCREEN",
                    "severity": "blocking",
                    "shot_id": "18",
                    "frame_id": "",
                    "entity_id": "角色甲",
                    "field_path": "prompt",
                    "evidence": "素白色轻袍的角色甲仰靠车壁",
                    "message": "角色甲在第8镜已死，本镜不得作为活人倚靠；请将正文与布局改作尸体状态或置为 on_screen=false。",
                    "repair_targets": [{"shot_id": "18", "field_path": "prompt"}],
                },
                {
                    "code": "model_audit_model_audit_PROP_CONTINUITY",
                    "severity": "blocking",
                    "shot_id": "18",
                    "frame_id": "ff",
                    "entity_id": "角色丙",
                    "field_path": "ff_desc",
                    "evidence": "长刀",
                    "impact": "道具未连续",
                    "minimal_fix": "保留长刀",
                    "repair_targets": [{"shot_id": "18", "field_path": "ff_desc"}],
                },
            ]
        }

        seen_reqs = []

        class _FakeService:
            def generate(self, req):
                seen_reqs.append(req)
                return SimpleNamespace(
                    success=True,
                    text=json.dumps(payload, ensure_ascii=False),
                    error="",
                    truncated=False,
                    usage={"output_tokens": 120},
                )

        monkeypatch.setattr(au, "create_service", lambda *a, **k: _FakeService())
        sc = {"shots": [{"index": 18, "duration_sec": 5.0}]}
        res = au.run_same_model_audit_with_status(
            "原文", {}, sc,
            model="m",
            verify_only=True,
            changed_shots={"18"},
            pending_issues=[{"code": "model_audit_DEAD_CHARACTER_ON_SCREEN", "shot_id": "18"}],
        )
        assert res.status == "ok"
        assert len(seen_reqs) == 1
        assert "model_audit_DEAD_CHARACTER_ON_SCREEN" not in seen_reqs[0].user_prompt
        assert "DEAD_CHARACTER_ON_SCREEN" in seen_reqs[0].user_prompt
        assert "不要用 `message` 代替 `impact` 与 `minimal_fix`" in seen_reqs[0].system_prompt
        assert len(res.issues) == 2
        i0, i1 = res.issues
        assert i0.code == "model_audit_DEAD_CHARACTER_ON_SCREEN"
        assert "角色甲在第8镜已死" in i0.message
        assert i0.message != "；建议："
        assert i1.code == "model_audit_PROP_CONTINUITY"
        assert i1.message == "道具未连续；建议：保留长刀"



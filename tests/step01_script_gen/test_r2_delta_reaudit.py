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

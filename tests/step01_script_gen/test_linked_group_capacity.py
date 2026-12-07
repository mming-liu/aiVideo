# -*- coding: utf-8 -*-
"""联动组容量与 Phase 1 按镜独立接收测试（无网络）."""
from __future__ import annotations

import json
import re as _re

from step01_script_gen.quality_issues import Issue
from tests.step01_script_gen._repair_test_helpers import complete_shot as _complete_shot

REAL_GROUP = ("4", "5", "7", "8", "9")


def _tx(diag: list) -> list:
    return [r for r in diag if r.get("kind") == "per_shot_commit" or "groups" in r]


def _group_issue(targets=None, *, located: str = "4") -> Issue:
    pairs = targets or [(s, "ff_desc" if s == "4" else "prompt") for s in REAL_GROUP]
    return Issue(
        code="model_audit_STATE_CONTRADICTION",
        severity="visual_risk",
        message="跨镜状态矛盾",
        shot_id=located,
        frame_id="ff",
        entity_id="甲",
        field_path="ff_desc",
        evidence="shot3 lf_desc与shot4 ff_desc状态矛盾",
        repair_targets=[{"shot_id": s, "field_path": f} for s, f in pairs],
    )


def _warnings_fn(*, new_block_on: str | None = None):
    def _fn(_script, _novel):
        shots = {str(x.get("index")): x for x in (_script.get("shots") or [])}
        issues: list = []
        ws: dict = {}
        if "2" in shots:
            issues.append({
                "code": "kf_time_window_alignment", "severity": "visual_risk",
                "shot_id": "2", "frame_id": "", "entity_id": "",
                "field_path": "kf_time_window_alignment", "message": "shot 2 时段缺关键帧",
            })
            ws["shot_2"] = ["[kf_time_window_alignment] shot 2 时段缺关键帧"]
        if "圆睁" not in str((shots.get("4") or {}).get("ff_desc") or ""):
            issues.append({
                "code": "state_chain_static", "severity": "visual_risk",
                "shot_id": "4", "frame_id": "ff", "entity_id": "",
                "field_path": "ff_desc", "message": "shot 4 状态链断裂",
            })
            ws["shot_4"] = ["[state_chain_static] shot 4 状态链断裂"]
        if new_block_on and "触发新阻塞" in str((shots.get(new_block_on) or {}).get("prompt") or ""):
            issues.append({
                "code": "kf_event_window_mismatch", "severity": "visual_risk",
                "shot_id": new_block_on, "frame_id": "kf1", "entity_id": "",
                "field_path": "keyframes.desc", "message": "新引入的阻塞",
            })
            ws[f"shot_{new_block_on}"] = ["[kf_event_window_mismatch] 新引入的阻塞"]
        return {"_has_hard": bool(issues), "shots": ws, "issues": issues}

    return _fn


def _group_replacements(*, new_block_on: str | None = None) -> list:
    out = []
    for idx in REAL_GROUP:
        shot = _complete_shot(int(idx))
        if idx == "4":
            shot["ff_desc"] = "甲双目圆睁仰卧船头"
        else:
            shot["prompt"] = f"中景，甲双目圆睁（{idx}）" + (
                "触发新阻塞" if new_block_on == idx else ""
            )
        out.append({"shot_id": idx, "shot": shot})
    return out


class _Harness:
    """跑真实 `_repair_shot_warnings`（LLM / 检查器 / 日志打桩）."""

    def __init__(self, monkeypatch, *, audit_issues, indexes, warnings_fn,
                 replacements=None, script=None):
        import step01_script_gen.main as m

        self.m = m
        self.logs: list = []
        self.calls = {"n": 0}
        self.diag: list = []
        self.block: list = []
        self.reqs: list = []
        logs = self.logs
        reqs = self.reqs
        calls = self.calls

        class _Ok:
            success = True
            error = ""
            text = json.dumps({
                "shot_replacements": replacements if replacements is not None else _group_replacements(),
                "hook_replacement": None,
            }, ensure_ascii=False)

        class _Svc:
            def generate(self, req):
                calls["n"] += 1
                reqs.append(req)
                return _Ok()

        class _Log:
            def info(self, msg, *a, **k):
                logs.append(str(msg))

            def warn(self, msg, *a, **k):
                logs.append(str(msg))

            def error(self, msg, *a, **k):
                logs.append(str(msg))

            def verbose(self, msg, *a, **k):
                pass

            def console(self, msg, *a, **k):
                logs.append(str(msg))

        monkeypatch.setattr(m, "_logger", _Log())
        monkeypatch.setattr(m, "_console", lambda msg, *a, **k: logs.append(str(msg)))
        monkeypatch.setattr(m, "create_service", lambda *a, **k: _Svc())
        monkeypatch.setattr(m, "resolve_model_prompt_profile",
                            lambda *a, **k: (lambda *a, **k: "PROMPT", "SYS"))
        monkeypatch.setattr(m, "_collect_repair_warnings", warnings_fn)
        for fn in ("_metrics_inc", "_metrics_set", "_metrics_update"):
            monkeypatch.setattr(m, fn, lambda *a, **k: None)

        self.script = script or {
            "shots": [_complete_shot(i) for i in indexes],
            "hook": None,
            "fps": 24,
            "total_duration": 36,
        }
        self.audit_issues = list(audit_issues)

    def run(self):
        self.out = self.m._repair_shot_warnings(
            self.script, "novel", audit_issues=self.audit_issues,
            max_rounds=1, repair_diag=self.diag, block_reasons=self.block,
        )
        return self

    @property
    def picked_line(self) -> str:
        lines = [l for l in self.logs if "镜待修" in l]
        assert lines, f"没有走到修复轮：{self.logs[:12]}"
        return lines[0]

    def feedback(self) -> dict:
        assert self.reqs, "没有发出任何修复请求"
        turn = self.reqs[-1].user_inputs[1]["content"]
        match = _re.search(r"```json\n(.*?)\n```", turn, _re.S)
        assert match, turn[:400]
        return json.loads(match.group(1))

    def prompt_text(self) -> str:
        assert self.reqs, "没有发出任何修复请求"
        req = self.reqs[-1]
        return "\n".join([req.system_prompt or "", req.user_prompt or ""] + [
            str(x.get("content") or "") for x in (req.user_inputs or [])
        ])

    def shots(self) -> dict:
        return {str(x.get("index")): x for x in self.out["shots"]}


def test_five_shot_group_takes_the_round_and_is_applied(monkeypatch):
    _h = _Harness(
        monkeypatch, audit_issues=[_group_issue()],
        indexes=(2, 4, 5, 7, 8, 9), warnings_fn=_warnings_fn(),
    ).run()

    assert _h.calls["n"] == 1
    assert not _h.block
    for sid in REAL_GROUP:
        assert f"shot_{sid}" in _h.picked_line
    assert "shot_2" not in _h.picked_line
    assert any("独占本轮名额" in l for l in _h.logs)
    shots = _h.shots()
    assert "圆睁" in shots["4"]["ff_desc"]
    for sid in ("5", "7", "8", "9"):
        assert "圆睁" in shots[sid]["prompt"]


def test_member_without_own_warnings_gets_the_issue_context(monkeypatch):
    _h = _Harness(
        monkeypatch, audit_issues=[_group_issue()],
        indexes=(4, 5, 7, 8, 9), warnings_fn=_warnings_fn(),
    ).run()

    fb = _h.feedback()["shots"]
    for sid in ("5", "7", "8", "9"):
        ai = fb[f"shot_{sid}"]["audit_issues"]
        assert ai
        assert "状态矛盾" in ai[0]["message"]
    assert "跨镜状态矛盾" in _h.prompt_text()


def test_per_shot_commit_keeps_good_shots_and_reverts_only_bad_shot(monkeypatch):
    """Phase 1 按镜独立提交：shot 8 引入新阻塞 → 仅回退 shot 8，其余 4/5/7/9 保留提交."""
    _h = _Harness(
        monkeypatch, audit_issues=[_group_issue()],
        indexes=(4, 5, 7, 8, 9),
        warnings_fn=_warnings_fn(new_block_on="8"),
        replacements=_group_replacements(new_block_on="8"),
    ).run()

    assert _h.calls["n"] == 1
    tx = _tx(_h.diag)
    assert tx and tx[0]["accepted"] is True
    assert tx[0]["rejected_targets"] == ["shot_8"]
    assert set(tx[0]["accepted_targets"]) == {"shot_4", "shot_5", "shot_7", "shot_9"}
    shots = _h.shots()
    assert "触发新阻塞" not in shots["8"]["prompt"]
    assert "圆睁" in shots["4"]["ff_desc"]
    for sid in ("5", "7", "9"):
        assert "圆睁" in shots[sid]["prompt"]


def test_two_independent_groups_big_one_takes_the_round(monkeypatch):
    small = _group_issue(targets=[("2", "ff_desc"), ("3", "prompt")], located="2")
    _h = _Harness(
        monkeypatch, audit_issues=[_group_issue(), small],
        indexes=(2, 3, 4, 5, 7, 8, 9), warnings_fn=_warnings_fn(),
    ).run()

    assert _h.calls["n"] == 1 and not _h.block
    for sid in REAL_GROUP:
        assert f"shot_{sid}" in _h.picked_line
    assert "shot_3" not in _h.picked_line


def test_group_already_fully_picked_is_still_registered(monkeypatch):
    four = _group_issue(targets=[(s, "ff_desc" if s == "4" else "prompt") for s in ("4", "5", "7", "8")])

    def _warn_all(_script, _novel):
        shots = {str(x.get("index")): x for x in (_script.get("shots") or [])}
        issues, ws = [], {}
        for i in ("4", "5", "7", "8"):
            if i not in shots:
                continue
            if "圆睁" not in str(shots[i].get("ff_desc") or "") and "圆睁" not in str(shots[i].get("prompt") or ""):
                issues.append({
                    "code": "state_chain_static", "severity": "visual_risk",
                    "shot_id": i, "frame_id": "ff", "entity_id": "",
                    "field_path": "ff_desc", "message": f"shot {i} 状态链断裂",
                })
                ws[f"shot_{i}"] = [f"[state_chain_static] shot {i} 状态链断裂"]
        return {"_has_hard": bool(issues), "shots": ws, "issues": issues}

    repls = []
    for i in ("4", "5", "7", "8"):
        shot = _complete_shot(int(i))
        if i == "4":
            shot["ff_desc"] = f"甲双目圆睁仰卧（{i}）"
        else:
            shot["prompt"] = f"中景，圆睁（{i}）"
        repls.append({"shot_id": i, "shot": shot})

    _h = _Harness(
        monkeypatch, audit_issues=[four], indexes=(4, 5, 7, 8),
        warnings_fn=_warn_all, replacements=repls,
    ).run()

    assert _h.diag and _tx(_h.diag)[0]["groups"] == [["shot_4", "shot_5", "shot_7", "shot_8"]]


def test_merged_group_over_the_ceiling_blocks_without_an_llm_call(monkeypatch):
    a = _group_issue(targets=[(s, "prompt") for s in ("4", "5", "7", "8", "9")])
    b = _group_issue(targets=[(s, "prompt") for s in ("5", "9", "10", "11")], located="5")
    _h = _Harness(
        monkeypatch, audit_issues=[a, b],
        indexes=(4, 5, 7, 8, 9, 10, 11), warnings_fn=_warnings_fn(),
    ).run()

    assert _h.calls["n"] == 0
    assert _h.block
    assert "上限 6" in _h.block[0] and "7 镜" in _h.block[0]


def test_group_ceiling_and_round_cap_are_distinct_constants():
    import step01_script_gen.main as m

    assert m._REPAIR_MAX_SHOTS_PER_ROUND == 4
    assert m._REPAIR_MAX_SHOTS_PER_GROUP == 6


def test_group_ceiling_is_the_single_lever(monkeypatch):
    import step01_script_gen.main as m

    monkeypatch.setattr(m, "_REPAIR_MAX_SHOTS_PER_GROUP", 4)
    _h = _Harness(
        monkeypatch, audit_issues=[_group_issue()],
        indexes=(2, 4, 5, 7, 8, 9), warnings_fn=_warnings_fn(),
    ).run()
    assert _h.calls["n"] == 0
    assert _h.block and "上限 4" in _h.block[0]

# -*- coding: utf-8 -*-
"""`tools/reparse_final_audit.py` 的回归（夹具驱动，零调用）.

这个脚本把已经落盘的审计原始响应**重新解析**一遍：审计结论的 `severity` 映射
（`blocking` → `visual_risk`，其余 `advisory`）与 `status`（`ok` / `parse_failed`）
由它盖章。解析口径错一格，历史审计的阻塞数会被静默改写，所以它自己必须有用例。

约束（2026-11-29 复核修正）：
- 目标必须显式指定（`--path` / `--chapter-dir`），不再自动选择章节；
- 输入审计文件只读，结果写入隔离候选（默认 `.tmp/reparse_final_audit/...`）；
- 不提供原位写回，正式产物更新须走既有提交机制。
夹具是最小协议响应，不含作品内容，全部写在 tmp_path。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
for _p in (str(ROOT), str(ROOT / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import reparse_final_audit as tool                       # noqa: E402


def _payload(issues) -> dict:
    return {"schema": "step01_audit.v1", "status": "pending",
            "raw_response": json.dumps({"issues": issues}, ensure_ascii=False),
            "issues": [], "error": ""}


def _write(path: Path, issues) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_payload(issues), ensure_ascii=False), encoding="utf-8")
    return path


ISSUES = [
    {"code": "AUDIO_CONTINUITY", "severity": "blocking", "shot_id": 3, "frame_id": "ff",
     "impact": "blocking：音效与画面乐器不一致", "minimal_fix": "把笛声改成箫声",
     "evidence": "音效写笛声，画面持箫"},
    {"code": "PROP_CHAIN", "severity": "warning", "shot_id": 5, "frame_id": "kf2",
     "impact": "道具在中途消失", "minimal_fix": "补回道具", "evidence": "kf1 有、kf2 无"},
]


def _candidate(out_arg: Path) -> dict:
    return json.loads(out_arg.read_text(encoding="utf-8"))


def test_writes_candidate_and_leaves_input_untouched(tmp_path):
    path = _write(tmp_path / "step01_audit.json", ISSUES)
    before = path.read_bytes()
    out = tmp_path / "cand" / "step01_audit.json"
    assert tool.main(["--path", str(path), "--out", str(out)]) == 0
    assert path.read_bytes() == before, "输入审计文件必须只读"
    payload = _candidate(out)
    assert payload["status"] == "ok"
    assert len(payload["issues"]) == 2
    first = payload["issues"][0]
    assert first["severity"] == "visual_risk"
    assert first["code"] == "model_audit_AUDIO_CONTINUITY"
    assert first["shot_id"] == "3"
    assert first["repairable"] is True


def test_default_output_is_isolated_candidate(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(tool, "CANDIDATE_ROOT", tmp_path / "candidates")
    path = _write(tmp_path / "step01_audit.json", ISSUES)
    before = path.read_bytes()
    assert tool.main(["--path", str(path)]) == 0
    assert path.read_bytes() == before
    out = tool.default_out(path)
    assert tool.CANDIDATE_ROOT in out.parents
    assert _candidate(out)["status"] == "ok"
    assert str(out) in capsys.readouterr().out


def test_warning_maps_to_advisory(tmp_path):
    path = _write(tmp_path / "step01_audit.json", ISSUES)
    out = tmp_path / "c.json"
    tool.main(["--path", str(path), "--out", str(out)])
    assert _candidate(out)["issues"][1]["severity"] == "advisory"


def test_impact_prefix_promotes_to_visual_risk(tmp_path):
    """`severity` 写 warning、但 impact 以 blocking 开头 —— 仍按阻塞算。"""
    issues = [{"code": "X", "severity": "warning", "shot_id": 1,
               "impact": "Blocking：结构性缺陷", "minimal_fix": "-", "evidence": "-"}]
    path = _write(tmp_path / "step01_audit.json", issues)
    out = tmp_path / "c.json"
    assert tool.main(["--path", str(path), "--out", str(out)]) == 0
    assert _candidate(out)["issues"][0]["severity"] == "visual_risk"


def test_chapter_dir_resolves_the_standard_filename(tmp_path):
    path = _write(tmp_path / "chapter_001" / "step01_audit.json", ISSUES)
    out = tmp_path / "c.json"
    assert tool.main(["--chapter-dir", str(path.parent), "--out", str(out)]) == 0
    assert _candidate(out)["status"] == "ok"


def test_parse_failure_exits_2_and_clears_issues(tmp_path):
    """坏响应不能被当成「审计通过」：status=parse_failed + exit 2。"""
    path = tmp_path / "step01_audit.json"
    path.write_text(json.dumps({"raw_response": "这不是 JSON"}), encoding="utf-8")
    out = tmp_path / "c.json"
    assert tool.main(["--path", str(path), "--out", str(out)]) == 2
    payload = _candidate(out)
    assert payload["status"] == "parse_failed"
    assert payload["issues"] == []


def test_shape_violation_is_parse_failed(tmp_path):
    """`severity` 不在 blocking/warning/info 里 ⇒ 整份拒收（不是"零问题"）。"""
    path = tmp_path / "step01_audit.json"
    path.write_text(json.dumps({
        "raw_response": json.dumps({"issues": [{"code": "X", "severity": "fatal",
                                               "impact": "?"}]})}), encoding="utf-8")
    assert tool.main(["--path", str(path), "--out", str(tmp_path / "c.json")]) == 2


def test_empty_issue_list_is_ok_not_failure(tmp_path):
    path = _write(tmp_path / "step01_audit.json", [])
    out = tmp_path / "c.json"
    assert tool.main(["--path", str(path), "--out", str(out)]) == 0
    payload = _candidate(out)
    assert payload["status"] == "ok" and payload["issues"] == []


def test_missing_file_is_refused(tmp_path):
    with pytest.raises(SystemExit):
        tool.main(["--path", str(tmp_path / "nope.json")])


def test_no_target_is_refused_instead_of_picking_a_chapter():
    """取消自动选择：不给目标时必须拒绝，不得去扫描任何 output 章节。"""
    with pytest.raises(SystemExit) as exc:
        tool.main([])
    assert "必须指定" in str(exc.value)
    with pytest.raises(SystemExit):
        tool.resolve_target("", "")


def test_out_equal_to_input_is_refused(tmp_path):
    path = _write(tmp_path / "step01_audit.json", ISSUES)
    before = path.read_bytes()
    with pytest.raises(SystemExit):
        tool.main(["--path", str(path), "--out", str(path)])
    assert path.read_bytes() == before


def test_resolve_target_prefers_explicit_path(tmp_path):
    explicit = tmp_path / "a.json"
    assert tool.resolve_target(str(explicit), str(tmp_path)) == explicit
    assert tool.resolve_target("", str(tmp_path)) == tmp_path / "step01_audit.json"

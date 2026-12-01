# -*- coding: utf-8 -*-
"""产品验收按本次请求的帧过滤：小样只请求首帧时，不把未请求的尾帧判为缺失（匿名夹具，临时目录）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from PIL import Image

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from step02a_frame_gen import image_prompt_quality as ipq  # noqa: E402


def _png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), (30, 80, 120)).save(path)


def _work(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    _png(work / "shots" / "1" / "first_frame.png")          # 只有首帧
    return work


def _script() -> dict:
    return {"characters": [], "shots": [{"index": 1, "ff_desc": "立于岸边", "lf_desc": "收势",
                                         "keyframes": []}]}


def _lf_missing(result: dict) -> list:
    return [m for m in result.get("missing") or [] if "last_frame" in m]


def test_requested_first_frame_only_does_not_flag_last_frame_positive(tmp_path, monkeypatch):
    monkeypatch.setattr(ipq, "chapter_dir", lambda *a, **k: tmp_path)
    result = ipq.build_image_product_quality(
        _script(), _work(tmp_path), only_indices=None, require_keyframes=False,
        media_policy="image", requested_frames={"ff"})
    assert _lf_missing(result) == [], "未请求的尾帧不得判为缺失"


def test_default_run_still_requires_last_frame_negative(tmp_path, monkeypatch):
    monkeypatch.setattr(ipq, "chapter_dir", lambda *a, **k: tmp_path)
    result = ipq.build_image_product_quality(
        _script(), _work(tmp_path), only_indices=None, require_keyframes=False,
        media_policy="image", requested_frames=None)
    assert _lf_missing(result), "全量运行仍按策略要求尾帧（原行为不变）"


# ---------------------------------------------------------------------------
# 下游门禁：局部帧验收不得穿透 Step02b（覆盖判据 = 策略要求 ∪ 报告声明）
# ---------------------------------------------------------------------------
def _report(*, frames_qc: dict, requested: list, partial: bool, policy: str = "first_last"):
    return {
        "schema_version": "step02a.product_acceptance/2",
        "outputs": {"1": {"ff": {"path": "x"}, "lf": {"path": "y"},
                          "qc_states": frames_qc}},
        "scope": {"shots": [1], "media_policy": policy,
                  "requirements": {"frames": requested, "keyframes": False},
                  "partial_frames": partial, "required_frames": ["ff", "lf"]},
    }


def test_gate_rejects_narrowed_requirement_even_without_partial_flag_negative():
    """反例 1：报告把需求收窄到 ff，但 first_last 策略要求 lf；盘上 lf 已 qc_rejected → 必须拒收。"""
    from shared.quality_gate import QualityGateError, _validate_step02a_qc_binding
    report = _report(frames_qc={"ff": {"status": "qc_passed"},
                                "lf": {"status": "qc_rejected"}},
                     requested=["ff"], partial=False)
    with pytest.raises(QualityGateError):
        _validate_step02a_qc_binding(report, verify_outputs=True)


def test_gate_rejects_partial_report_even_when_requested_frame_passed_negative():
    """反例 2：只请求 lf 的局部报告，ff 是 qc_rejected；显式局部标记必须整体拒收。"""
    from shared.quality_gate import QualityGateError, _validate_step02a_qc_binding
    report = _report(frames_qc={"ff": {"status": "qc_rejected"},
                                "lf": {"status": "qc_passed"}},
                     requested=["lf"], partial=True)
    with pytest.raises(QualityGateError):
        _validate_step02a_qc_binding(report, verify_outputs=True)


def test_gate_accepts_full_frame_acceptance_positive():
    """正例：first_last 下 ff/lf 均 qc_passed 且为全帧验收，门禁放行。"""
    from shared.quality_gate import _validate_step02a_qc_binding
    report = _report(frames_qc={"ff": {"status": "qc_passed"},
                                "lf": {"status": "qc_passed"}},
                     requested=["ff", "lf"], partial=False)
    _validate_step02a_qc_binding(report, verify_outputs=False)


def test_step02b_scope_refuses_partial_frame_report_negative():
    """Step02b 范围核对：局部帧报告不得直接放行视频生成。"""
    from shared.quality_gate import QualityGateError
    from step02b_video_gen.main import _assert_step02a_scope
    report = _report(frames_qc={"ff": {"status": "qc_passed"}, "lf": {"status": "qc_passed"}},
                     requested=["ff"], partial=True)
    script = {"shots": [{"index": 1}], "characters": []}
    with pytest.raises(QualityGateError):
        _assert_step02a_scope(report, {1}, script, policy_source="env")


def test_gate_uses_per_shot_policy_for_mixed_reports_positive():
    """混合策略正例：镜头 1 的逐镜策略是 first_only（只需首帧），报告全局策略 first_last 不得误判。"""
    from shared.quality_gate import _validate_step02a_qc_binding
    report = _report(frames_qc={"ff": {"status": "qc_passed"}}, requested=["ff"], partial=False)
    report["scope"]["policies"] = {"1": "first_only"}
    _validate_step02a_qc_binding(report, verify_outputs=False)
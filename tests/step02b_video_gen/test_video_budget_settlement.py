"""视频预算结算与隔离快照的离线测试（不发请求，账本与章目录均为 tmp_path）."""
import json

import pytest

from shared import post_budget as pb


@pytest.fixture
def chapter(tmp_path, monkeypatch):
    ch = tmp_path / "chapter_001"
    ch.mkdir()
    monkeypatch.setattr("shared.paths.chapter_dir", lambda *a, **k: ch)
    monkeypatch.setenv("STEP02B_VIDEO_BUDGET_TOTAL", "2")
    pb.reset("video")
    return ch


def _ledger(ch):
    return json.loads((ch / "step02b_video_budget.json").read_text(encoding="utf-8"))


def test_success_settles_pending_as_generated_ok(chapter):
    from _video_gen.volcengine_provider import _record_video_budget

    pb.acquire("video")
    assert _ledger(chapter)["pending"] == 1
    _record_video_budget("generated_ok", "cgt-1")
    data = _ledger(chapter)
    assert data["pending"] == 0
    assert data["outcomes"]["generated_ok"] == 1
    assert data["used"] == 1


def test_quota_refusal_is_recorded_as_account_quota_refused(chapter):
    from _video_gen.volcengine_provider import _record_video_budget

    pb.acquire("video")
    _record_video_budget("account_quota_refused", "", status_code=403)
    data = _ledger(chapter)
    assert data["pending"] == 0
    assert data["outcomes"]["account_quota_refused"] == 1


def test_invalid_outcome_is_not_guessed_and_does_not_raise(chapter):
    from _video_gen.volcengine_provider import _record_video_budget

    pb.acquire("video")
    _record_video_budget("guessed_outcome", "cgt-2")   # 非法分类：不得猜测回写，也不得打断生成结果
    assert _ledger(chapter)["pending"] == 1             # 保持 pending 待人工核对


def test_snapshot_excludes_only_budget_ledger(chapter, monkeypatch):
    import step02b_video_gen.main as m

    empty = chapter / "_none"
    monkeypatch.setattr("shared.paths.clips_dir", lambda *a, **k: empty)
    monkeypatch.setattr("shared.paths.vimax_shots_dir", lambda *a, **k: empty)
    monkeypatch.setattr("shared.paths.audio_dir", lambda *a, **k: empty)
    pb.acquire("video")                                  # 写出 step02b_video_budget.json
    (chapter / "step02b_formal_report.json").write_text("{}", encoding="utf-8")

    snap = m.production_snapshot(1)
    names = {p.rsplit("\\", 1)[-1] for p in snap}
    assert "step02b_video_budget.json" not in names      # 预算记账不算产物改动
    assert "step02b_formal_report.json" in names         # 真正的正式产物仍被监控

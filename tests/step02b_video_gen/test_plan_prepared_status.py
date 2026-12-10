# -*- coding: utf-8 -*-
from __future__ import annotations
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def test_unsupported_prepared_is_pending_not_ready(tmp_path, monkeypatch):
    from PIL import Image
    from _video_gen.models import PreparedVideoRequest
    from step02b_video_gen import main

    shot_dir = tmp_path / "shots" / "1"
    shot_dir.mkdir(parents=True)
    Image.new("RGB", (8, 8), "white").save(shot_dir / "first_frame.png")
    Image.new("RGB", (8, 8), "black").save(shot_dir / "last_frame.png")

    class _Svc:
        def supports_prepared(self):
            return True

        def prepare_request(self, req, context=None):
            return PreparedVideoRequest.unsupported("stub", "not adapted")

    monkeypatch.setattr("_video_gen.create_service", lambda provider=None: _Svc())
    script = {"shots": [{"index": 1, "ff_desc": "甲", "lf_desc": "乙",
                         "camera_movement": "固定机位", "motion_desc": "镜头掠过"}]}
    plan = main.build_plan(script, tmp_path / "shots", only_indices={1},
                           chapter=1, provider="stub")
    entry = plan["shots"][0]
    assert entry["verdict"] == "pending"
    assert entry["code"] == "prepared_pending_verification"
    assert "request" in entry, "entry 契约：request 键必须始终存在"
    assert entry["request"] is None
    assert entry["generations"] == 0
    assert plan["ready"] == 0


def test_identical_first_last_frames_block_plan_and_record_ledger(tmp_path):
    from PIL import Image
    from step02b_video_gen import main

    shot_dir = tmp_path / "shots" / "1"
    shot_dir.mkdir(parents=True)
    Image.new("RGB", (8, 8), "white").save(shot_dir / "first_frame.png")
    Image.new("RGB", (8, 8), "white").save(shot_dir / "last_frame.png")
    ledger = tmp_path / "precheck.json"

    script = {"shots": [{"index": 1, "ff_desc": "甲", "lf_desc": "乙"}]}
    plan = main.build_plan(script, tmp_path / "shots", only_indices={1},
                           chapter=1, provider="stub", precheck_ledger=ledger)

    entry = plan["shots"][0]
    assert entry["verdict"] == "blocked"
    assert entry["code"] == "frames_identical"
    assert "request" in entry, "entry 契约：request 键必须始终存在"
    assert entry["request"] is None
    assert plan["estimated_generations"] == 0
    assert ledger.exists(), "预检结果必须持久化"

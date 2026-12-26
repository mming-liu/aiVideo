# -*- coding: utf-8 -*-
"""R4-2：并发预提取不得因为单个 worker 卡住而永久等待."""
from __future__ import annotations

import threading
import time

from step01_script_gen.concurrent_extract import (
    DEFAULT_WAIT_TIMEOUT_SEC,
    _env_seconds,
    extract_all_concurrent,
)


def test_outline_worker_timeout_returns_structured_failure(monkeypatch):
    release = threading.Event()

    def _stuck(*a, **k):
        release.wait(10)
        return {"never": True}

    monkeypatch.setattr(
        "step01_script_gen.lightweight_plan.generate_lightweight_outline_result", _stuck)
    started = time.monotonic()
    try:
        out = extract_all_concurrent(
            "原文", None, None,
            enable_characters=False, enable_scene_objects=False,
            enable_outline=True, wait_timeout_sec=0.1)
    finally:
        release.set()
    elapsed = time.monotonic() - started
    assert elapsed < 3.0, "worker 卡住时入口必须自己返回，不能等满 10s"
    assert isinstance(out.get("outline"), dict)
    assert out["outline"]["failure"]["code"] == "worker_timeout"
    assert out["outline"]["executable"] is False


def test_default_wait_timeout_covers_slow_content_verification():
    """兜底上限必须容得下「核验 + 槽位修订 + 再核验」，且与审计上限对齐.

    2026-12-07 第 1 章实跑：单次核验 44.8–47.6s，叠加修订后撞满 300s 兜底
    （日志 `worker_timeout` 300.1s）→ 无计划缓存的新章节必踩。
    """
    from step01_script_gen.orchestrator.runtime import AUDIT_TIMEOUT_CAP_SEC

    assert DEFAULT_WAIT_TIMEOUT_SEC == 600.0
    assert DEFAULT_WAIT_TIMEOUT_SEC >= float(AUDIT_TIMEOUT_CAP_SEC)
    # 至少容得下 2 轮「核验 + 修订」的实测耗时（2 × (48 + 48) = 192s）并留出再核验余量
    assert DEFAULT_WAIT_TIMEOUT_SEC >= 400.0


def test_env_seconds_reads_override_and_rejects_bad_value(monkeypatch):
    """`PRE_EXTRACT_WAIT_TIMEOUT_SEC` 可覆盖；非法/非正值回退默认（兜底不许被配置关掉）."""
    monkeypatch.setenv("PRE_EXTRACT_WAIT_TIMEOUT_SEC", "900")
    assert _env_seconds("PRE_EXTRACT_WAIT_TIMEOUT_SEC", 600.0) == 900.0
    for bad in ("", "abc", "0", "-5"):
        monkeypatch.setenv("PRE_EXTRACT_WAIT_TIMEOUT_SEC", bad)
        assert _env_seconds("PRE_EXTRACT_WAIT_TIMEOUT_SEC", 600.0) == 600.0



def test_extracted_props_are_written_to_script_and_asset_bank(monkeypatch, tmp_path):
    from shared.assets_bank import PropAssetsBank, SceneAssetsBank
    from step01_script_gen import asset_extractor
    from step01_script_gen.orchestrator import persist

    names = [f"道具样件{i:02d}" for i in range(13)]
    extracted = [
        {
            "identifier": name,
            "category": "道具",
            "appearance": f"{name}的外观",
            "consistent_terms": [name],
            "is_new": True,
        }
        for name in names
    ]
    script = {"props": ["原有道具声明"], "shots": [{"prompt": "、".join(names)}]}
    prop_dir = tmp_path / "props"
    captured_banks = []

    def _make_prop_bank():
        b = PropAssetsBank(str(prop_dir))
        captured_banks.append(b)
        return b

    monkeypatch.setattr(persist._mrt, "PropAssetsBank", _make_prop_bank)
    monkeypatch.setattr(
        persist._mrt, "SceneAssetsBank", lambda: SceneAssetsBank(str(tmp_path / "scenes")),
    )
    monkeypatch.setattr(persist._mrt, "PROP_ASSET_EXTRACTION_ENABLED", True)
    monkeypatch.setattr(persist._mrt, "SCENE_ASSET_EXTRACTION_ENABLED", False)
    monkeypatch.setattr(persist._mrt, "NOVEL_CHAPTER", 1)
    # Stub only the model-facing extraction; retain concurrent dispatch,
    # registration, script writeback and deferred commit-time bank isolation.
    monkeypatch.setattr(asset_extractor, "extract_props", lambda *_: extracted)

    persist._extract_assets_and_update_script(script)

    assert script["props"] == ["原有道具声明"]
    assert set(script["prop_assets"]) == set(names)
    # Candidate bank holds all extracted props in memory; disk bank is NOT mutated before commit.
    assert len(captured_banks) == 1
    assert set(captured_banks[0].get_all_identifiers()) == set(names)
    reloaded = PropAssetsBank(str(prop_dir))
    reloaded.load(read_only=True)
    assert set(reloaded.get_all_identifiers()) == set()
    for row in extracted:
        name = row["identifier"]
        fields = {key: row[key] for key in ("category", "appearance", "consistent_terms")}
        assert script["prop_assets"][name] == fields
        saved = captured_banks[0].get_prop(name)
        assert {key: saved[key] for key in fields} == fields

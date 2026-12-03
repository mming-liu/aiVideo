# -*- coding: utf-8 -*-
"""Q01：首尾帧"结构雷同"探针（0 元、确定性）.

背景：原 ``shared.frame_precheck`` 只用下采样灰度平均绝对差（MAD）判"几乎静止"。
MAD 量不出"两张图是不是同一个构图"——整帧亮度/色温微调即可把 MAD 推过 0.01
门槛，但结构完全一致，Step02b 仍会把它当成合法动作差。本组用例锁定新判据：

- ``structure_correlation`` 对纯色/无方差图像返回 ``comparable=False``（不误报）；
- 结构高度雷同（``corr >= 0.94``）即使 MAD 已超过门槛，也产
  ``near_duplicate_ff_lf`` 告警与 ``recommended_mode="first_only"``（只告警，不硬拦）；
- 阈值 ``FRAME_PRECHECK_CORR_THRESHOLD`` 可覆盖，非法值回退默认；
- Step02a ``gen_shot_frames`` 生成完 ff/lf 后即调用同一判据并把诊断字段写回返回值。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from PIL import Image

from shared import frame_precheck


# ---------------------------------------------------------------- 合成图片工具

def _gradient_png(path, size=(160, 120)):
    """二维渐变+对角线暗带：既有结构又有足够方差，避免落入"纯色"分支."""
    img = Image.new("RGB", size)
    px = img.load()
    w, h = size
    for y in range(h):
        for x in range(w):
            r = (x * 255) // max(1, w - 1)
            g = (y * 255) // max(1, h - 1)
            b = 255 - ((x + y) * 255) // max(1, w + h - 2)
            px[x, y] = (r, g, b)
    img.save(path)
    return path


def _stripes_png(path, size=(160, 120), period=8):
    """棋盘格条纹：与渐变图结构完全无关（正例的"明显不同"对照）."""
    img = Image.new("RGB", size)
    px = img.load()
    w, h = size
    for y in range(h):
        for x in range(w):
            v = 255 if ((x // period + y // period) % 2 == 0) else 0
            px[x, y] = (v, 255 - v, (v * 2) // 3)
    img.save(path)
    return path


def _brightness_shifted(src, dst, delta=5):
    """整体亮度 +delta：MAD 已超过 0.01，但构图/结构逐像素一致（corr≈1）."""
    img = Image.open(src).convert("RGB")
    px = img.load()
    w, h = img.size
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            px[x, y] = (min(255, r + delta), min(255, g + delta),
                        min(255, b + delta))
    img.save(dst)
    return dst


def _solid_png(path, color, size=(64, 64)):
    Image.new("RGB", size, color).save(path)
    return path


def _warning_codes(result):
    return [w.get("code") for w in (result.get("warnings") or [])]


def _warning(result, code):
    for item in result.get("warnings") or []:
        if item.get("code") == code:
            return item
    raise AssertionError(f"缺少告警 {code}: {result.get('warnings')}")


# ---------------------------------------------------------------- structure_correlation

def test_structure_correlation_distinguishes_layouts(tmp_path):
    ff = _gradient_png(tmp_path / "ff.png")
    lf = _stripes_png(tmp_path / "lf.png")

    result = frame_precheck.structure_correlation(ff, lf)

    assert result["comparable"] is True
    assert result["corr"] is not None and result["corr"] < 0.85
    assert result["sample_size"] == [32, 32]
    # 对称：交换入参不改变结构相关
    swapped = frame_precheck.structure_correlation(lf, ff)
    assert swapped["corr"] == result["corr"]


def test_structure_correlation_is_invariant_to_global_brightness(tmp_path):
    ff = _gradient_png(tmp_path / "ff.png")
    lf = _brightness_shifted(ff, tmp_path / "lf.png")

    result = frame_precheck.structure_correlation(ff, lf)

    assert result["comparable"] is True
    assert result["corr"] >= 0.99          # 结构一致
    assert result["luma_similarity"] < 1.0  # 亮度确实变了


def test_solid_color_frames_are_not_comparable(tmp_path):
    black = _solid_png(tmp_path / "black.png", "black")
    white = _solid_png(tmp_path / "white.png", "white")

    result = frame_precheck.structure_correlation(black, white)

    assert result["comparable"] is False
    assert result["corr"] is None
    assert result["reason"] == "structure_flat"


def test_identical_solid_frames_are_not_comparable(tmp_path):
    a = _solid_png(tmp_path / "a.png", "black")
    b = _solid_png(tmp_path / "b.png", "black")

    result = frame_precheck.structure_correlation(a, b)

    assert result["comparable"] is False
    assert result["corr"] is None


def test_unreadable_image_is_not_comparable_without_raising(tmp_path):
    good = _gradient_png(tmp_path / "ff.png")

    result = frame_precheck.structure_correlation(good, tmp_path / "missing.png")

    assert result["comparable"] is False
    assert result["corr"] is None
    assert result["reason"].startswith("decode_failed")


# ---------------------------------------------------------------- precheck_pair 判据

def test_brightness_tweak_flags_near_duplicate_first_only(tmp_path):
    """反例（计划 §Q01 反例 1）：MAD 已过门槛、但结构高度雷同 → 必须产告警."""
    ff = _gradient_png(tmp_path / "first_frame.png")
    lf = _brightness_shifted(ff, tmp_path / "last_frame.png")

    result = frame_precheck.precheck_pair(ff, lf)

    assert result["verdict"] == "ready"      # 只告警，不硬拦
    assert result["difference"]["pixel_diff"] > frame_precheck.LOW_DIFF_THRESHOLD
    item = _warning(result, "near_duplicate_ff_lf")
    assert item["recommended_mode"] == "first_only"
    assert item["corr"] >= frame_precheck.NEAR_DUPLICATE_CORR_THRESHOLD
    assert item["pixel_diff"] == result["difference"]["pixel_diff"]
    assert result["structure"]["comparable"] is True


def test_different_layouts_do_not_flag_near_duplicate(tmp_path):
    """正例：动作/构图明显不同 → 无 near_duplicate 告警."""
    ff = _gradient_png(tmp_path / "first_frame.png")
    lf = _stripes_png(tmp_path / "last_frame.png")

    result = frame_precheck.precheck_pair(ff, lf)

    assert result["verdict"] == "ready"
    assert "near_duplicate_ff_lf" not in _warning_codes(result)
    assert result["structure"]["corr"] < 0.85


def test_solid_frames_do_not_flag_near_duplicate(tmp_path):
    """反例 2：纯色图不可比较 → 不误报、不除零崩溃."""
    ff = _solid_png(tmp_path / "first_frame.png", "black")
    lf = _solid_png(tmp_path / "last_frame.png", "white")

    result = frame_precheck.precheck_pair(ff, lf)

    assert result["verdict"] == "ready"
    assert "near_duplicate_ff_lf" not in _warning_codes(result)
    assert result["structure"]["comparable"] is False


def test_identical_frames_still_block_on_sha(tmp_path):
    """既有判据不变：同一张图（SHA 相同）仍 blocked，不追加雷同告警."""
    ff = _gradient_png(tmp_path / "first_frame.png")
    lf = tmp_path / "last_frame.png"
    lf.write_bytes(ff.read_bytes())

    result = frame_precheck.precheck_pair(ff, lf)

    assert result["verdict"] == "blocked"
    assert result["code"] == "frames_identical"
    assert "near_duplicate_ff_lf" not in _warning_codes(result)


# ---------------------------------------------------------------- 阈值 env 覆盖

def test_corr_threshold_env_override(tmp_path, monkeypatch):
    ff = _gradient_png(tmp_path / "first_frame.png")
    lf = _brightness_shifted(ff, tmp_path / "last_frame.png")

    monkeypatch.setenv("FRAME_PRECHECK_CORR_THRESHOLD", "1.01")
    suppressed = frame_precheck.precheck_pair(ff, lf)
    assert "near_duplicate_ff_lf" not in _warning_codes(suppressed)

    monkeypatch.setenv("FRAME_PRECHECK_CORR_THRESHOLD", "0.90")
    flagged = frame_precheck.precheck_pair(ff, lf)
    assert _warning(flagged, "near_duplicate_ff_lf")["threshold"] == 0.90


def test_invalid_corr_threshold_env_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME_PRECHECK_CORR_THRESHOLD", "not-a-float")

    assert (frame_precheck.near_duplicate_corr_threshold()
            == frame_precheck.NEAR_DUPLICATE_CORR_THRESHOLD)


# ---------------------------------------------------------------- Step02a 生成后接线

def test_gen_shot_frames_writes_frame_precheck_diagnostic(tmp_path, monkeypatch):
    """真实入口：gen_shot_frames 生成完 ff/lf 后调用同一判据并写回诊断字段."""
    import shared.vimax_bridge as vb

    shots_dir = tmp_path / "shots"
    shot_dir = shots_dir / "1"
    shot_dir.mkdir(parents=True)
    ff_img = _gradient_png(shot_dir / "first_frame.png")
    lf_img = _brightness_shifted(ff_img, shot_dir / "last_frame.png")

    async def _fake_ff(*args, **kwargs):
        return ff_img

    async def _fake_lf(*args, **kwargs):
        return lf_img

    def _fake_collect(*args, **kwargs):
        if kwargs.get("return_buckets"):
            return {"buckets": [], "omissions": []}
        return []

    monkeypatch.setattr(vb, "_gen_first_frame_async", _fake_ff)
    monkeypatch.setattr(vb, "_gen_last_frame_async", _fake_lf)
    monkeypatch.setattr(vb, "_collect_frame_refs_for_shot", _fake_collect)
    monkeypatch.setattr("shared.ref_compose.fit_refs", lambda *a, **k: [])
    monkeypatch.setattr("shared.ref_compose.active_image_ref_limit", lambda: 3)

    shot = {
        "index": 1,
        "ff_desc": "甲站在船头",
        "lf_desc": "甲抬手示意",
        "motion_desc": "甲抬手",
    }
    result = asyncio.run(vb.gen_shot_frames(
        shot, shots_dir, object(), None, characters=[], frames={"ff", "lf"}))

    assert Path(result["ff_path"]) == ff_img
    assert Path(result["lf_path"]) == lf_img
    precheck = result["frame_precheck"]
    assert precheck["verdict"] == "ready"
    assert "near_duplicate_ff_lf" in _warning_codes(precheck)
    assert _warning(precheck, "near_duplicate_ff_lf")["recommended_mode"] == "first_only"


def test_gen_shot_frames_without_lf_has_no_frame_precheck(tmp_path, monkeypatch):
    """first_only 语义（只生成 ff）：不触发首尾预检，返回不带该字段."""
    import shared.vimax_bridge as vb

    shots_dir = tmp_path / "shots"
    shot_dir = shots_dir / "1"
    shot_dir.mkdir(parents=True)
    ff_img = _gradient_png(shot_dir / "first_frame.png")

    async def _fake_ff(*args, **kwargs):
        return ff_img

    def _fake_collect(*args, **kwargs):
        return []

    monkeypatch.setattr(vb, "_gen_first_frame_async", _fake_ff)
    monkeypatch.setattr(vb, "_collect_frame_refs_for_shot", _fake_collect)

    shot = {"index": 1, "ff_desc": "空镜", "motion_desc": ""}
    result = asyncio.run(vb.gen_shot_frames(
        shot, shots_dir, object(), None, characters=[], frames={"ff"}))

    assert Path(result["ff_path"]) == ff_img
    assert result["lf_path"] is None
    assert "frame_precheck" not in result


# ---------------------------------------------------------------- 不可用分支

def test_precheck_helper_returns_none_for_missing_files(tmp_path):
    import shared.vimax_bridge as vb

    ff = _gradient_png(tmp_path / "ff.png")

    assert vb._precheck_generated_frames(None, str(ff)) is None
    assert vb._precheck_generated_frames(str(ff), None) is None
    assert vb._precheck_generated_frames(str(ff), str(tmp_path / "nope.png")) is None


def test_precheck_helper_reports_unavailable_on_exception(tmp_path, monkeypatch):
    """预检自身抛异常 ⇒ unavailable 诊断，不向上抛（不阻断生成流程）."""
    import shared.vimax_bridge as vb

    ff = _gradient_png(tmp_path / "ff.png")
    lf = _gradient_png(tmp_path / "lf.png")

    def _boom(*_a, **_k):
        raise RuntimeError("precheck exploded")

    monkeypatch.setattr(frame_precheck, "precheck_pair", _boom)

    result = vb._precheck_generated_frames(str(ff), str(lf), shot_index=1)

    assert result["verdict"] == "unavailable"
    assert "precheck exploded" in result["error"]

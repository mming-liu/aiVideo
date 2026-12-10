# -*- coding: utf-8 -*-
"""配置单源回归（2026-11-27 配置解耦）.

覆盖：画幅比例、分辨率兜底、时长下限、RENDER_FPS→成片帧率、参考图上限。
这些断言只证明配置被正确消费；真实生成效果仍需按阶段入口另行验收。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _run(code: str, **env_overrides: str) -> str:
    env = dict(os.environ)
    env.pop("RENDER_FPS", None)
    for key in ("VIDEO_SIZE", "RENDER_RESOLUTION", "DURATION_MIN_SEC", "IMAGE_MAX_REFS"):
        env.pop(key, None)
    env.update(env_overrides)
    proc = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    assert proc.returncode == 0, proc.stderr[-800:]
    return proc.stdout.strip()


def _run_isolated(code: str, **env_overrides: str) -> subprocess.CompletedProcess:
    """子进程按**纯代码默认**导入配置，屏蔽开发机 `.env*` 漂移.

    `dotenv.load_dotenv` 在导入 `shared.config` 之前被替换为空操作，因此
    `.env.content` 里的现场值（如 `DURATION_MAX_SEC=170`）不会渗入；`DURATION_*` /
    `EPISODE_*` 一律先从继承的 shell env 清理，再由用例显式覆盖。
    """
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("DURATION_", "EPISODE_"))}
    env.update(env_overrides)
    env["PYTHONIOENCODING"] = "utf-8"
    preamble = ("import dotenv\n"
                "dotenv.load_dotenv = lambda *args, **kwargs: None\n")
    return subprocess.run([sys.executable, "-c", preamble + code], cwd=str(REPO),
                          env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)


def test_frame_canvas_ratio_follows_video_size(monkeypatch):
    from shared.config import DEFAULT_VIDEO_SIZE
    from shared.style_prefix import frame_canvas_ratio

    monkeypatch.setenv("VIDEO_SIZE", "1280*720")
    assert frame_canvas_ratio() == "16:9"
    monkeypatch.setenv("VIDEO_SIZE", "1440*2560")
    assert frame_canvas_ratio() == "9:16"
    monkeypatch.delenv("VIDEO_SIZE", raising=False)
    assert frame_canvas_ratio() == "9:16"
    w, h = (int(x) for x in DEFAULT_VIDEO_SIZE.replace("*", "x").split("x"))
    assert frame_canvas_ratio() == ("16:9" if w > h else "9:16")


def test_global_render_config_resolution_from_config(monkeypatch):
    from shared.config import DEFAULT_VIDEO_SIZE
    from shared.style_prefix import get_global_render_config

    monkeypatch.delenv("RENDER_RESOLUTION", raising=False)
    monkeypatch.setenv("VIDEO_SIZE", "1280*720")
    assert get_global_render_config()["resolution"] == "1280*720"
    monkeypatch.delenv("VIDEO_SIZE", raising=False)
    assert get_global_render_config()["resolution"] == DEFAULT_VIDEO_SIZE


def test_prompt_paths_use_frame_ratio_not_hardcoded():
    """两条视频路径都必须经 frame_canvas_ratio()，不得再写死 ratio=\"9:16\"."""
    files = [REPO / "step02_video_gen" / "prompt_builder.py",
             # S07：submit_poll 的冻结请求/哈希实现迁到 parts/frozen.py（父模块只 re-export）
             REPO / "step02_video_gen" / "parts" / "frozen.py"]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert 'style_profile(ratio="9:16")' not in text, path.name
        assert "frame_canvas_ratio()" in text, path.name


def test_global_render_config_ratio_from_video_size(monkeypatch):
    from shared.style_prefix import get_global_render_config

    monkeypatch.delenv("RENDER_RATIO", raising=False)
    monkeypatch.setenv("VIDEO_SIZE", "1280*720")
    config = get_global_render_config()
    assert config["resolution"] == "1280*720"
    assert config["ratio"] == "16:9"


def test_invalid_render_fps_keeps_default(monkeypatch):
    from shared.style_prefix import get_global_render_config

    monkeypatch.setenv("RENDER_FPS", "abc")
    assert get_global_render_config()["fps"] == 24


def test_non_positive_render_fps_keeps_default(monkeypatch):
    """`RENDER_FPS=0/-5` 与 `abc` 同口径（2026-11-28 O1：6a4a3e7 只拦了非数字）."""
    from shared.style_prefix import get_global_render_config

    for raw in ("0", "-5", "0.0", ""):
        monkeypatch.setenv("RENDER_FPS", raw)
        assert get_global_render_config()["fps"] == 24, raw


def test_size_ratio_is_a_single_shared_parser(monkeypatch):
    """画幅解析只有一个实现（shared.config），frame_canvas_ratio 复用它."""
    from shared.config import parse_size, size_ratio
    from shared.style_prefix import frame_canvas_ratio

    assert parse_size("1440x2560") == (1440, 2560)
    assert parse_size("1440*2560") == (1440, 2560)
    assert parse_size("9:16") == (9, 16)
    assert parse_size("  ") is None
    assert parse_size("0x100") is None
    assert size_ratio("1440x2560") == "9:16"
    assert size_ratio("2560*1440") == "16:9"
    assert size_ratio("nope") is None
    monkeypatch.setenv("VIDEO_SIZE", "2560*1440")
    assert frame_canvas_ratio() == size_ratio("2560*1440") == "16:9"


def test_image_request_ratio_follows_size(monkeypatch):
    from shared.vimax_adapters import ImageGeneratorAiVideoAdapter

    adapter = ImageGeneratorAiVideoAdapter.__new__(ImageGeneratorAiVideoAdapter)
    adapter.size = "1280x720"
    adapter.negative_prompt = ""
    adapter._skip_prefix = False
    adapter._skip_sanitize = True
    adapter._enable_hallucination_lock = False
    req = adapter.prepare_single_image("测试画面", [])
    assert req.ratio == "16:9"
    assert req.frame_contract["ratio"] == req.ratio


def test_ref_limit_rejects_invalid_env(monkeypatch):
    from shared.ref_compose import get_ref_limit

    for raw in ("0", "-1", "abc"):
        monkeypatch.setenv("IMAGE_MAX_REFS", raw)
        assert get_ref_limit("seedream-5-0-pro") == 10, raw


def test_duration_floor_follows_config():
    out = _run("from shared.config import DURATION_MIN_SEC;"
               "from step01_script_gen.timecode import MIN_TOTAL_SHOTS_DURATION;"
               "print(DURATION_MIN_SEC, MIN_TOTAL_SHOTS_DURATION)",
               DURATION_MIN_SEC="30")
    assert out.split() == ["30.0", "30.0"]


def test_merge_fps_follows_render_fps():
    assert _run("from shared.config import RENDER_FPS;"
                "from shared.media_contract import MERGE_FPS;"
                "print(RENDER_FPS, MERGE_FPS)", RENDER_FPS="30").split() == ["30", "30"]
    assert _run("from shared.media_contract import MERGE_FPS;print(MERGE_FPS)").strip() == "24"


def test_ref_limit_honours_image_max_refs(monkeypatch):
    from shared.ref_compose import get_ref_limit

    monkeypatch.setenv("IMAGE_MAX_REFS", "3")
    assert get_ref_limit("seedream-5-0-pro") == 3       # 注册模型能力 10，被配置压到 3
    assert get_ref_limit("unknown-image-model") == 3
    monkeypatch.delenv("IMAGE_MAX_REFS", raising=False)
    assert get_ref_limit("seedream-5-0-pro") == 10      # 未显式配置时保留模型能力


def test_tts_speech_rate_single_source(monkeypatch):
    """Phase B WS1：DASHSCOPE_TTS_RATE 只由 shared.config.tts_speech_rate 解析."""
    import pytest

    from shared.config import tts_speech_rate

    monkeypatch.setenv("TTS_PROVIDER", "dashscope_sdk")   # 能力表声明 supports_rate
    monkeypatch.delenv("DASHSCOPE_TTS_RATE", raising=False)
    assert tts_speech_rate() == 1.0                       # 未配置 = 中性
    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "0.8")
    assert tts_speech_rate() == 0.8
    assert tts_speech_rate("dashscope_sdk") == 0.8

    # 未声明 supports_rate 的 provider：配置不下发（不假装生效）
    assert tts_speech_rate("bogus_provider") == 1.0

    # 非法值确定性失败，不静默降级
    for raw in ("abc", "0", "-1", "2.5", "nan", "inf"):
        monkeypatch.setenv("DASHSCOPE_TTS_RATE", raw)
        with pytest.raises(ValueError, match="DASHSCOPE_TTS_RATE"):
            tts_speech_rate()


def test_tts_rate_has_no_second_parser():
    """单源校验：tts/config.py 不得再自读 DASHSCOPE_TTS_RATE（防第二份解析分叉）."""
    text = (REPO / "tts" / "config.py").read_text(encoding="utf-8")
    assert "DASHSCOPE_TTS_RATE" not in text


# --------------------------------------------------------------------------
# WP3-4c：动态分集时长带单一事实源（EPISODE_* 从 DURATION_* 派生）
# --------------------------------------------------------------------------
_EPISODE_SNAPSHOT_CODE = (
    "import json\n"
    "from shared import config as c\n"
    "print(json.dumps({\n"
    "    'duration': [c.DURATION_MIN_SEC, c.DURATION_MAX_SEC,\n"
    "                 c.DURATION_TARGET_MIN_SEC, c.DURATION_TARGET_MAX_SEC],\n"
    "    'episode': [c.EPISODE_MIN_SEC, c.EPISODE_TARGET_COMFORT_SEC,\n"
    "                c.EPISODE_HARD_MAX_SEC],\n"
    "    'settings': c.episode_split_settings(),\n"
    "}))\n"
)


def _episode_snapshot(tmp_path, **env_overrides: str) -> dict:
    proc = _run_isolated(
        _EPISODE_SNAPSHOT_CODE,
        OUTPUT_BASE=str(tmp_path / "out"),
        NOVEL_NAME="匿名测试作品",
        BOOK_NAME="第一卷",
        BOOK_INDEX="1",
        NOVEL_CHAPTER="1",
        **env_overrides)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_episode_band_defaults_derive_from_duration_contract(tmp_path):
    """未配置 EPISODE_* 时：min←DURATION_MIN、hard←DURATION_MAX，舒适值封顶硬上限."""
    data = _episode_snapshot(tmp_path)
    duration_min, duration_max, _target_min, _target_max = data["duration"]
    episode_min, comfort, hard_max = data["episode"]
    assert episode_min == duration_min
    assert hard_max == duration_max
    assert comfort == min(150.0, duration_max)
    settings = data["settings"]
    assert settings["min_sec"] == episode_min
    assert settings["target_comfort_sec"] == comfort
    assert settings["hard_max_sec"] == hard_max
    assert settings["min_sec"] <= settings["target_comfort_sec"] <= settings["hard_max_sec"]


def test_episode_band_follows_field_duration_max_170(tmp_path):
    """现场 DURATION_MAX_SEC=170：分集硬上限随之为 170（不再写死 180）."""
    data = _episode_snapshot(tmp_path, DURATION_MAX_SEC="170")
    assert data["duration"][1] == 170.0
    assert data["episode"][2] == 170.0
    assert data["settings"]["hard_max_sec"] == 170.0
    assert data["settings"]["target_comfort_sec"] == 150.0


@pytest.mark.parametrize("overrides,expected_key", [
    ({"DURATION_MAX_SEC": "170", "EPISODE_HARD_MAX_SEC": "180"},
     "EPISODE_HARD_MAX_SEC"),
    ({"DURATION_MIN_SEC": "60", "EPISODE_MIN_SEC": "30"},
     "EPISODE_MIN_SEC"),
    ({"DURATION_MAX_SEC": "170", "EPISODE_TARGET_COMFORT_SEC": "200"},
     "EPISODE_TARGET_COMFORT_SEC"),
    ({"DURATION_MAX_SEC": "170", "DURATION_MIN_SEC": "60",
      "EPISODE_MIN_SEC": "160"}, "EPISODE_TARGET_COMFORT_SEC"),
])
def test_illegal_episode_band_raises_value_error(tmp_path, overrides, expected_key):
    """非法组合显式 ValueError（点名越界键），不静默夹取到合法带."""
    proc = _run_isolated(
        "from shared import config\n"
        "config.episode_split_settings()\n",
        OUTPUT_BASE=str(tmp_path / "out"),
        NOVEL_NAME="匿名测试作品",
        **overrides)
    assert proc.returncode != 0
    combined = proc.stdout + proc.stderr
    assert "动态分集时长带非法" in combined, combined[-1500:]
    assert expected_key in combined, combined[-1500:]

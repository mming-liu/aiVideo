# -*- coding: utf-8 -*-
"""跨键配置一致性预检（shared.env_guard，2026-11-28 O1）.

覆盖 8 类规则的正反例、阶段过滤、strict / 非 strict 行为，以及
`tools/print_effective_config.py --check` 的真实进程退出码。

全部为纯函数调用：显式传 env 映射、不写文件、不发请求；唯一的外部动作是最后
一个用例按生产语义跑一次只读 CLI。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.env_guard import (ConfigConsistencyError, assert_config_consistent,
                              validate_config_consistency)

#: 与当前 .env.content 一致的「干净」配置；各用例只覆盖被测键。
BASE = {
    "VIDEO_SIZE": "1440*2560",
    "VIDEO_PROVIDER": "volcengine",
    "VIDEO_REFERENCE_MODE": "image",
    "VIDEO_MODEL_VOICE": "0",
    "VOLCENGINE_I2V_MODEL": "doubao-seedance-1-0-pro-250528",
    "MERGE_AUDIO_MODE": "tts_mix",
    "MERGE_RESOLUTION": "1440x2560",
    "VIDEO_STYLE": "gufeng",
    "RENDER_STYLE": "古风真人",
}


def env(**overrides: object) -> dict[str, str]:
    out = dict(BASE)
    out.update({key: str(value) for key, value in overrides.items()})
    return out


def codes(issues) -> list[str]:
    return [issue.code for issue in issues]


# --------------------------------------------------------------------------
# 基线
# --------------------------------------------------------------------------
def test_clean_config_reports_nothing():
    assert validate_config_consistency(env()) == []


# --------------------------------------------------------------------------
# 1) VIDEO_VOICE_UNSUPPORTED
# --------------------------------------------------------------------------
def test_voice_flag_on_silent_model_is_error():
    issues = validate_config_consistency(env(VIDEO_MODEL_VOICE="1"))
    assert codes(issues) == ["VIDEO_VOICE_UNSUPPORTED"]
    assert issues[0].severity == "error"
    assert "VIDEO_MODEL_VOICE" in issues[0].keys


def test_voice_flag_on_audible_model_is_fine():
    issues = validate_config_consistency(
        env(VIDEO_MODEL_VOICE="1",
            VOLCENGINE_I2V_MODEL="doubao-seedance-1-5-pro-251215"))
    assert issues == []


def test_voice_flag_off_never_complains():
    assert validate_config_consistency(env(VIDEO_MODEL_VOICE="0")) == []


# --------------------------------------------------------------------------
# 2) VIDEO_R2V_UNSUPPORTED
# --------------------------------------------------------------------------
def test_r2v_on_model_without_reference_image_is_error():
    issues = validate_config_consistency(env(VIDEO_REFERENCE_MODE="r2v"))
    assert codes(issues) == ["VIDEO_R2V_UNSUPPORTED"]
    assert issues[0].severity == "error"


def test_r2v_on_capable_model_is_fine():
    issues = validate_config_consistency(
        env(VIDEO_REFERENCE_MODE="r2v",
            VOLCENGINE_I2V_MODEL="doubao-seedance-2-0-260128"))
    assert issues == []


def test_image_mode_never_triggers_r2v_rule():
    assert validate_config_consistency(env(VIDEO_REFERENCE_MODE="image")) == []


# --------------------------------------------------------------------------
# 3) RATIO_CONFLICT_PROVIDER
# --------------------------------------------------------------------------
def test_provider_ratio_override_against_canvas_is_warning():
    issues = validate_config_consistency(env(VOLCENGINE_VIDEO_RATIO="16:9"))
    assert codes(issues) == ["RATIO_CONFLICT_PROVIDER"]
    assert issues[0].severity == "warning"


def test_provider_ratio_matching_canvas_is_fine():
    assert validate_config_consistency(env(VOLCENGINE_VIDEO_RATIO="9:16")) == []


def test_provider_ratio_empty_means_derive():
    assert validate_config_consistency(env(VOLCENGINE_VIDEO_RATIO="")) == []


def test_provider_ratio_garbage_is_reported():
    issues = validate_config_consistency(env(VOLCENGINE_VIDEO_RATIO="169"))
    assert codes(issues) == ["RATIO_CONFLICT_PROVIDER"]


def test_provider_ratio_only_checks_active_provider():
    # 非当前供应商的 ratio 配置不参与判定（避免误导性告警）
    assert validate_config_consistency(env(BAILIAN_VIDEO_RATIO="16:9")) == []


# --------------------------------------------------------------------------
# 4) RATIO_CONFLICT_MERGE
# --------------------------------------------------------------------------
def test_merge_resolution_opposite_orientation_is_warning():
    issues = validate_config_consistency(env(MERGE_RESOLUTION="2560x1440"))
    assert codes(issues) == ["RATIO_CONFLICT_MERGE"]
    assert issues[0].severity == "warning"


def test_merge_resolution_same_orientation_is_fine():
    assert validate_config_consistency(env(MERGE_RESOLUTION="1440x2560")) == []


def test_merge_resolution_garbage_is_reported():
    issues = validate_config_consistency(env(MERGE_RESOLUTION="1440*2560*2"))
    assert codes(issues) == ["RATIO_CONFLICT_MERGE"]


def test_merge_resolution_square_is_not_a_conflict():
    assert validate_config_consistency(env(MERGE_RESOLUTION="1440x1440")) == []


# --------------------------------------------------------------------------
# 5) AUDIO_MODE_VOICE_CONFLICT
# --------------------------------------------------------------------------
def test_unknown_audio_mode_is_error():
    issues = validate_config_consistency(env(MERGE_AUDIO_MODE="tts-mix"))
    assert codes(issues) == ["AUDIO_MODE_VOICE_CONFLICT"]
    assert issues[0].severity == "error"


def test_native_mode_with_voice_off_is_warning():
    issues = validate_config_consistency(env(MERGE_AUDIO_MODE="native",
                                             VIDEO_MODEL_VOICE="0"))
    assert codes(issues) == ["AUDIO_MODE_VOICE_CONFLICT"]
    assert issues[0].severity == "warning"


def test_native_mode_with_voice_on_is_fine():
    issues = validate_config_consistency(
        env(MERGE_AUDIO_MODE="native", VIDEO_MODEL_VOICE="1",
            VOLCENGINE_I2V_MODEL="doubao-seedance-1-5-pro-251215"))
    assert issues == []


# --------------------------------------------------------------------------
# 6) INVALID_NUMERIC_CONFIG
# --------------------------------------------------------------------------
@pytest.mark.parametrize("key,value", [
    ("RENDER_FPS", "0"),
    ("RENDER_FPS", "-5"),
    ("RENDER_FPS", "abc"),
    ("DURATION_MIN_SEC", "0"),
    ("IMAGE_MAX_REFS", "0"),
    ("IMAGE_MULTI_REF", "-2"),
    ("VIDEO_MAX_RETRIES", "-1"),
    ("VIDEO_MAX_RETRIES", "abc"),
])
def test_invalid_numeric_value_is_error(key, value):
    issues = validate_config_consistency(env(**{key: value}))
    assert "INVALID_NUMERIC_CONFIG" in codes(issues), (key, value, issues)
    assert all(i.severity == "error" for i in issues)


def test_duration_bounds_inverted_is_error():
    issues = validate_config_consistency(
        env(DURATION_MIN_SEC="90", DURATION_MAX_SEC="60"))
    assert codes(issues) == ["INVALID_NUMERIC_CONFIG"]
    assert set(issues[0].keys) == {"DURATION_MIN_SEC", "DURATION_MAX_SEC"}


def test_video_max_retries_zero_is_legal():
    # 0 = 不重试（submit_poll 里 range(max_retries + 1) 仍会尝试一次）
    assert validate_config_consistency(env(VIDEO_MAX_RETRIES="0")) == []


def test_unset_numeric_keys_use_code_defaults():
    assert validate_config_consistency(env()) == []


# --------------------------------------------------------------------------
# 6b) EPISODE_BAND_INCONSISTENT（WP3-4c：动态分集带 ↔ DURATION_* 单源）
# --------------------------------------------------------------------------
def test_episode_hard_max_above_duration_ceiling_is_error():
    issues = validate_config_consistency(
        env(DURATION_MIN_SEC="60", DURATION_MAX_SEC="170",
            EPISODE_HARD_MAX_SEC="180"))
    assert codes(issues) == ["EPISODE_BAND_INCONSISTENT"]
    assert issues[0].severity == "error"
    assert set(issues[0].keys) == {"EPISODE_HARD_MAX_SEC", "DURATION_MAX_SEC"}


def test_episode_min_below_duration_floor_is_error():
    # 未显式给 DURATION_MIN_SEC：按代码默认（conftest 固定 60）比较
    issues = validate_config_consistency(env(EPISODE_MIN_SEC="30"))
    assert codes(issues) == ["EPISODE_BAND_INCONSISTENT"]
    assert issues[0].keys == ("EPISODE_MIN_SEC", "DURATION_MIN_SEC")


def test_episode_comfort_above_hard_max_is_error():
    issues = validate_config_consistency(
        env(DURATION_MIN_SEC="60", DURATION_MAX_SEC="170",
            EPISODE_HARD_MAX_SEC="160", EPISODE_TARGET_COMFORT_SEC="180"))
    assert codes(issues) == ["EPISODE_BAND_INCONSISTENT"]
    assert set(issues[0].keys) == {"EPISODE_MIN_SEC", "EPISODE_TARGET_COMFORT_SEC",
                                   "EPISODE_HARD_MAX_SEC"}


def test_episode_numeric_garbage_is_error():
    for key, value in (("EPISODE_MIN_SEC", "abc"),
                       ("EPISODE_HARD_MAX_SEC", "0"),
                       ("EPISODE_MAX_COUNT", "3.5")):
        issues = validate_config_consistency(env(**{key: value}))
        assert codes(issues) == ["EPISODE_BAND_INCONSISTENT"], (key, value, issues)
        assert issues[0].keys == (key,), (key, issues)


def test_episode_band_consistent_is_clean():
    assert validate_config_consistency(
        env(DURATION_MIN_SEC="60", DURATION_MAX_SEC="170",
            EPISODE_MIN_SEC="60", EPISODE_TARGET_COMFORT_SEC="150",
            EPISODE_HARD_MAX_SEC="170", EPISODE_MAX_COUNT="3")) == []


def test_episode_band_rule_is_stage_scoped():
    bad = env(DURATION_MAX_SEC="170", EPISODE_HARD_MAX_SEC="180")
    assert validate_config_consistency(bad, stage="step02a") == []
    assert codes(validate_config_consistency(bad, stage="step01")) == \
        ["EPISODE_BAND_INCONSISTENT"]


# --------------------------------------------------------------------------
# 7) IMAGE_REFS_BELOW_MULTI
# --------------------------------------------------------------------------
def test_ref_cap_below_multi_ref_is_warning():
    issues = validate_config_consistency(
        env(IMAGE_MAX_REFS="2", IMAGE_MULTI_REF="3"))
    assert codes(issues) == ["IMAGE_REFS_BELOW_MULTI"]
    assert issues[0].severity == "warning"


def test_ref_cap_above_multi_ref_is_fine():
    assert validate_config_consistency(
        env(IMAGE_MAX_REFS="10", IMAGE_MULTI_REF="3")) == []


def test_ref_cap_unset_skips_rule():
    assert validate_config_consistency(env(IMAGE_MULTI_REF="3")) == []


# --------------------------------------------------------------------------
# 8) STYLE_LABEL_MISMATCH
# --------------------------------------------------------------------------
def test_style_label_pointing_to_another_preset_is_warning():
    issues = validate_config_consistency(
        env(VIDEO_STYLE="anime", RENDER_STYLE="古风真人"))
    assert codes(issues) == ["STYLE_LABEL_MISMATCH"]
    assert issues[0].severity == "warning"


def test_style_label_matching_preset_is_fine():
    assert validate_config_consistency(
        env(VIDEO_STYLE="gufeng", RENDER_STYLE="古风真人")) == []


def test_custom_render_style_is_not_judged():
    assert validate_config_consistency(
        env(VIDEO_STYLE="gufeng", RENDER_STYLE="用户自定义画风")) == []


def test_unknown_video_style_is_reported():
    issues = validate_config_consistency(env(VIDEO_STYLE="no-such-preset"))
    assert codes(issues) == ["STYLE_LABEL_MISMATCH"]
    assert issues[0].keys == ("VIDEO_STYLE",)


# --------------------------------------------------------------------------
# 阶段过滤与 strict
# --------------------------------------------------------------------------
def test_stage_filter_keeps_only_relevant_rules():
    mapping = env(VOLCENGINE_VIDEO_RATIO="16:9", MERGE_RESOLUTION="2560x1440")
    assert codes(validate_config_consistency(mapping, stage="step02b")) == \
        ["RATIO_CONFLICT_PROVIDER"]
    assert codes(validate_config_consistency(mapping, stage="step04")) == \
        ["RATIO_CONFLICT_MERGE"]
    assert set(codes(validate_config_consistency(mapping))) == \
        {"RATIO_CONFLICT_PROVIDER", "RATIO_CONFLICT_MERGE"}


def test_unknown_stage_is_rejected():
    with pytest.raises(ValueError):
        validate_config_consistency(env(), stage="step09")


def test_assert_is_non_blocking_by_default(monkeypatch):
    monkeypatch.delenv("CONFIG_GUARD_STRICT", raising=False)
    issues = assert_config_consistent(env(MERGE_AUDIO_MODE="tts-mix"))
    assert codes(issues) == ["AUDIO_MODE_VOICE_CONFLICT"]


def test_assert_strict_raises_on_error(monkeypatch):
    monkeypatch.delenv("CONFIG_GUARD_STRICT", raising=False)
    with pytest.raises(ConfigConsistencyError) as excinfo:
        assert_config_consistent(env(MERGE_AUDIO_MODE="tts-mix"), strict=True)
    assert codes(excinfo.value.issues) == ["AUDIO_MODE_VOICE_CONFLICT"]


def test_assert_strict_switch_comes_from_env(monkeypatch):
    monkeypatch.setenv("CONFIG_GUARD_STRICT", "1")
    with pytest.raises(ConfigConsistencyError):
        assert_config_consistent(env(RENDER_FPS="0"))


def test_assert_strict_ignores_warnings(monkeypatch):
    monkeypatch.setenv("CONFIG_GUARD_STRICT", "1")
    issues = assert_config_consistent(env(MERGE_RESOLUTION="2560x1440"))
    assert codes(issues) == ["RATIO_CONFLICT_MERGE"]          # 只警告，不阻断


# --------------------------------------------------------------------------
# CLI：--check 的真实退出码与 JSON 字段
# --------------------------------------------------------------------------
def test_print_effective_config_check_is_clean_on_current_env():
    proc = subprocess.run(
        [sys.executable, "tools/print_effective_config.py",
         "--stage", "all", "--check", "--json"],
        cwd=str(_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=300,
        env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    assert proc.returncode == 0, proc.stderr[-800:]
    start = proc.stdout.index("{")
    report = json.loads(proc.stdout[start:])
    assert report["consistency_ok"] is True
    assert report["consistency_issues"] == []

# --------------------------------------------------------------------------
# 9) BGM 配置收口（O14-prep）
# --------------------------------------------------------------------------
def test_bgm_enabled_without_path_is_error():
    issues = validate_config_consistency(env(MERGE_BGM_ENABLED="1"))
    assert codes(issues) == ["BGM_ENABLED_WITHOUT_PATH"]
    assert issues[0].severity == "error"


def test_bgm_duck_above_base_is_error():
    issues = validate_config_consistency(
        env(MERGE_BGM_BASE_GAIN_DB="-26", MERGE_BGM_DUCK_GAIN_DB="-16"))
    assert codes(issues) == ["BGM_GAIN_ORDER"]


def test_bgm_negative_and_non_numeric_are_errors():
    for key, value in (("MERGE_BGM_FADE_IN_SEC", "-1"),
                       ("MERGE_BGM_ATTACK_SEC", "nan"),
                       ("MERGE_BGM_RELEASE_SEC", "abc")):
        issues = validate_config_consistency(env(**{key: value}))
        assert codes(issues) == ["BGM_INVALID_NUMERIC"], key


def test_bgm_enabled_missing_file_is_warning(tmp_path):
    issues = validate_config_consistency(
        env(MERGE_BGM_ENABLED="1", MERGE_BGM_PATH=str(tmp_path / "absent.wav")))
    assert codes(issues) == ["BGM_PATH_MISSING"]
    assert issues[0].severity == "warning"


def test_bgm_disabled_with_path_is_warning(tmp_path):
    issues = validate_config_consistency(
        env(MERGE_BGM_ENABLED="0", MERGE_BGM_PATH=str(tmp_path / "bgm.wav")))
    assert codes(issues) == ["BGM_DISABLED_WITH_PATH"]
    assert issues[0].severity == "warning"


def test_bgm_clean_when_enabled_with_existing_file(tmp_path):
    bgm = tmp_path / "bgm.wav"
    bgm.write_bytes(b"RIFF")
    assert validate_config_consistency(
        env(MERGE_BGM_ENABLED="1", MERGE_BGM_PATH=str(bgm))) == []


def test_bgm_rule_is_stage_scoped():
    bad = env(MERGE_BGM_ENABLED="1")
    assert validate_config_consistency(bad, stage="step01") == []
    assert codes(validate_config_consistency(bad, stage="step04")) == \
        ["BGM_ENABLED_WITHOUT_PATH"]


def _run_with_env(args: list[str], overrides: dict[str, str]) -> subprocess.CompletedProcess:
    env2 = os.environ.copy()
    env2.update(overrides)
    env2["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, *args], cwd=_ROOT, env=env2,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


def test_bgm_invalid_numeric_reports_issue_without_import_crash():
    proc = _run_with_env(
        [str(_ROOT / "tools" / "print_effective_config.py"),
         "--stage", "step04", "--check"],
        {"MERGE_BGM_BASE_GAIN_DB": "abc"})
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 2, combined[-2000:]
    assert "BGM_INVALID_NUMERIC" in combined
    assert "MERGE_BGM_BASE_GAIN_DB" in combined
    assert "Traceback" not in combined, "导入期裸 float() 会让预检直接崩掉"


def test_bgm_import_survives_invalid_numeric_and_config_reports_key():
    env = {"MERGE_BGM_DUCK_GAIN_DB": "abc"}
    imported = _run_with_env(["-c", "import shared.config as c; print('imported')"], env)
    assert imported.returncode == 0, imported.stdout + imported.stderr
    assert "imported" in imported.stdout

    called = _run_with_env(["-c", "import shared.config as c; c.bgm_config()"], env)
    combined = called.stdout + called.stderr
    assert called.returncode != 0
    assert "MERGE_BGM_DUCK_GAIN_DB" in combined
    assert "不是合法数字" in combined


# --------------------------------------------------------------------------
# 10) EPISODE_BAND_INCONSISTENT：CLI 报告而不在 import 期崩溃
# --------------------------------------------------------------------------
def test_episode_band_invalid_reports_issue_without_import_crash():
    proc = _run_with_env(
        [str(_ROOT / "tools" / "print_effective_config.py"),
         "--stage", "step01", "--check"],
        {"DURATION_MIN_SEC": "60", "DURATION_MAX_SEC": "170",
         "DURATION_TARGET_MIN_SEC": "85", "DURATION_TARGET_MAX_SEC": "110",
         "EPISODE_HARD_MAX_SEC": "180"})
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 2, combined[-2000:]
    assert "EPISODE_BAND_INCONSISTENT" in combined
    assert "EPISODE_HARD_MAX_SEC" in combined
    assert "Traceback" not in combined, "运行期校验不得让预检在 import 期直接崩掉"

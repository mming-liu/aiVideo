# -*- coding: utf-8 -*-
"""肖像批次离线验收（零网络）。

保留真实 `build_working_dir`、真实 `_generate_missing_portraits`、真实肖像生成器与
火山提供方；只替换最底层的 HTTP 发送（`requests.post` / `requests.get`）。
断言目标视图、零生成对象、失败后的资产状态、发送上限与禁用回退。
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

NOVEL = "测试小说"
VIEWS = ("base", "side", "back", "face")
TOKEN = {"角色甲": "角色甲专属特征Q1", "角色乙": "角色乙专属特征Q2", "角色丙": "角色丙专属特征Q3"}
LEGACY_COLOR = (200, 30, 30)


def _png_bytes(color, size=(360, 640), noise=False) -> bytes:
    from PIL import Image
    if noise:
        # 含噪声的图片体积足够大，满足下载体积下限（5KB）。
        img = Image.effect_noise(size, 64).convert("RGB")
    else:
        img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _char_entry(name: str, portraits_dir: Path, views, *, stamped: bool) -> dict:
    portraits = {}
    for view in views:
        path = portraits_dir / name / ("%s.png" % view)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_png_bytes(LEGACY_COLOR if not stamped else (20, 20, 220)))
        rec = {"path": str(path.resolve())}
        if stamped:
            rec.update({"video_style": "gufeng", "asset_contract_version": 2})
        portraits[view] = rec
    entry = {"identifier": name, "asset_id": name, "static_features": TOKEN[name],
             "dynamic_features": "沉静", "first_chapter": 1, "last_chapter": 1,
             "portraits": portraits}
    if stamped:
        entry.update({"video_style": "gufeng", "asset_contract_version": 2})
    return entry


def _anchor(out_root: Path) -> None:
    style_dir = out_root / NOVEL / "global" / "style_bank"
    style_dir.mkdir(parents=True, exist_ok=True)
    anchor = style_dir / "style_anchor.png"
    anchor.write_bytes(_png_bytes((90, 90, 90), size=(64, 64)))
    (style_dir / "style_bank.json").write_text(json.dumps({
        "style_anchor_chapter": 1, "style_anchor_image": str(anchor), "is_locked": True,
        "anchor_kind": "environment", "allow_characters": False, "video_style": "gufeng",
        "asset_contract_version": 2,
        "meta": {"style_stamp": {"video_style": "gufeng", "asset_contract_version": 2,
                                 "stamped_at": "2026-11-29T22:31:24"}},
    }, ensure_ascii=False), encoding="utf-8")


class _Resp:
    def __init__(self, status=200, payload=None, content=b"", text=""):
        self.status_code = status
        self._payload = payload or {}
        self.content = content
        self.text = text or json.dumps(self._payload, ensure_ascii=False)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP %d" % self.status_code)


class _FakeHttp:
    """替换发送端：记录每次 POST（含重试），并可对指定序号返回失败。"""

    def __init__(self, fail_post_numbers=()):
        self.posts: list[dict] = []
        self.fail = set(fail_post_numbers)
        self.image_bytes = _png_bytes(None, size=(360, 640), noise=True)

    def post(self, url, json=None, headers=None, timeout=None):
        n = len(self.posts) + 1
        self.posts.append({"n": n, "model": (json or {}).get("model"),
                           "prompt": (json or {}).get("prompt") or ""})
        if n in self.fail:
            return _Resp(400, text='{"error":{"code":"InvalidParameter","message":"test"}}')
        return _Resp(200, {"data": [{"url": "https://fake.invalid/%d.png" % n}]})

    def get(self, url, timeout=None):
        return _Resp(200, content=self.image_bytes)


_BATCH_ENV_KEYS = ("VOLCENGINE_IMAGE_NO_FALLBACK", "VOLCENGINE_IMAGE_MAX_POSTS",
                   "VOLCENGINE_IMAGE_MAX_ATTEMPTS", "STEP02A_FAIL_FAST")


def _isolate_batch_env(monkeypatch) -> None:
    """护栏会直接写 os.environ；先 setenv 再 delenv，使 monkeypatch 登记原值并在结束后还原。"""
    for key in _BATCH_ENV_KEYS:
        monkeypatch.setenv(key, "x")
        monkeypatch.delenv(key)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    # 干净检出没有 .env.keys：测试用占位密钥，实际请求全部由假的 HTTP 层接管。
    monkeypatch.setenv("VOLCENGINE_API_KEY", "test-key")
    out = tmp_path / "out"
    monkeypatch.setenv("OUTPUT_BASE", str(out))
    monkeypatch.setenv("NOVEL_NAME", NOVEL)
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    monkeypatch.setenv("ASSET_STYLE_STRICT", "1")
    monkeypatch.setenv("NOVEL_CHAPTER", "1")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "第一部")
    _isolate_batch_env(monkeypatch)
    monkeypatch.delenv("STEP02A_IMAGE_BUDGET_TOTAL", raising=False)
    monkeypatch.setenv("STEP02A_IMAGE_ALLOW_UNBOUNDED", "1")
    import _image_gen.volcengine_provider as vp
    monkeypatch.setattr(vp, "VOLCENGINE_API_KEY", "test-key")
    monkeypatch.setattr(vp, "VOLCENGINE_IMAGE_RPM", 6000)
    monkeypatch.setattr(vp, "VOLCENGINE_T2I_FALLBACK_MODELS", ["fallback-model-x"])
    # 进程级 POST 计数是一次运行的批次预算；测试之间必须各自从 0 开始。
    monkeypatch.setattr(vp, "_POSTS_USED", [0])
    return out


def _setup_bank(out: Path, entries: dict) -> Path:
    """entries: {name: (views, stamped)}。返回 characters_bank.json 路径。"""
    bank_dir = out / NOVEL / "global" / "characters_bank"
    chars = {}
    for name, (views, stamped) in entries.items():
        chars[name] = _char_entry(name, bank_dir, views, stamped=stamped)
    (bank_dir / "characters_bank.json").write_text(json.dumps(
        {"characters": chars, "meta": {"last_updated_chapter": 1,
                                       "total_characters": len(chars)}},
        ensure_ascii=False), encoding="utf-8")
    return bank_dir


def _script(tmp_path: Path, names) -> Path:
    shots = [{"index": 1, "ff_desc": "%s 立于船头" % names[0], "lf_desc": "收势",
              "main_subject": names[0], "prompt": "立于船头", "duration_sec": 5.0,
              "scene": "河边", "location": "河边", "narration_segment": "",
              "subtitle": "", "audio_cue": "", "fx_effect": "无", "framing": "中景",
              "camera_movement": "固定机位", "keyframes": [], "motion_desc": "",
              "core_keywords": []}]
    chars = [{"identifier": n, "static_features": TOKEN[n], "dynamic_features": "沉静",
              "is_visible": True} for n in names]
    path = tmp_path / "script_result.json"
    path.write_text(json.dumps({"characters": chars, "shots": shots}, ensure_ascii=False),
                    encoding="utf-8")
    return path


def _run_build(monkeypatch, script_path: Path, work: Path, http: _FakeHttp):
    import requests
    monkeypatch.setattr(requests, "post", http.post)
    monkeypatch.setattr(requests, "get", http.get)
    from shared.vimax_adapters import ImageGeneratorAiVideoAdapter
    from shared.vimax_bridge import build_working_dir
    from shared.vimax_bridge_parts import paths_and_cache as pc

    async def _qc_pass(*args, **kwargs):
        return {"status": "qc_passed", "critical": False, "result": None, "shot": {}}

    monkeypatch.setattr(pc, "_qc_portrait_candidate", _qc_pass)
    asyncio.run(build_working_dir(script_path, work, ImageGeneratorAiVideoAdapter(),
                                  force_first_frame=False, skip_frames=True))


def _bank_json(bank_dir: Path) -> dict:
    return json.loads((bank_dir / "characters_bank.json").read_text(encoding="utf-8"))


def _backups(out_root: Path, name: str) -> list[str]:
    """旧图备份清册：区 B `<OUTPUT_BASE>/_work/backups/<ts>_legacy_portrait/` 下按角色名筛选."""
    root = out_root / "_work" / "backups"
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.glob("*/%s__*" % name))


# ---------------------------------------------------------------------------
# 正例：未盖章的两个角色整组重生成；已盖章的角色甲零生成
# ---------------------------------------------------------------------------
def test_legacy_characters_are_regenerated_and_stamped_character_untouched(
        env, tmp_path, monkeypatch):
    _anchor(env)
    bank_dir = _setup_bank(env, {"角色甲": (VIEWS, True), "角色乙": (VIEWS, False),
                                 "角色丙": (VIEWS, False)})
    before_yang = {v: _sha(bank_dir / "角色甲" / ("%s.png" % v)) for v in VIEWS}
    legacy = {n: {v: _sha(bank_dir / n / ("%s.png" % v)) for v in VIEWS}
              for n in ("角色乙", "角色丙")}
    script = _script(tmp_path, ["角色甲", "角色乙", "角色丙"])
    http = _FakeHttp()
    _run_build(monkeypatch, script, tmp_path / "work", http)

    prompts = [p["prompt"] for p in http.posts]
    assert len(http.posts) == 8, "角色乙 4 视图 + 角色丙 4 视图，角色甲零生成"
    assert not [p for p in prompts if TOKEN["角色甲"] in p], "角色甲不得出现在任何生成请求中"
    # 生成按角色顺序进行：每个角色的 4 次请求连续发出（角色乙在前、角色丙在后）。
    # 侧/背/面的文本是通用描述，角色归属依据调用分组而不是文本标记。
    group_listen, group_zhang = prompts[0:4], prompts[4:8]
    assert TOKEN["角色乙"] in group_listen[0] and TOKEN["角色丙"] in group_zhang[0]
    assert not [p for p in group_listen if TOKEN["角色丙"] in p]
    assert not [p for p in group_zhang if TOKEN["角色乙"] in p]

    bank = _bank_json(bank_dir)["characters"]
    for name in ("角色乙", "角色丙"):
        recs = bank[name]["portraits"]
        assert sorted(v for v in recs if v in VIEWS) == sorted(VIEWS)
        for v in VIEWS:
            assert recs[v]["video_style"] == "gufeng"
            assert _sha(bank_dir / name / ("%s.png" % v)) != legacy[name][v], "旧图必须被替换"
        assert len(_backups(env, name)) == 4, "旧图移入区 B _work/backups，不删除"
    assert {v: _sha(bank_dir / "角色甲" / ("%s.png" % v)) for v in VIEWS} == before_yang
    assert _backups(env, "角色甲") == []
    assert not (bank_dir / "角色甲" / "base.new.png").exists()


# ---------------------------------------------------------------------------
# 只补缺失视图：基础图与侧面可用时，只生成背面与面部
# ---------------------------------------------------------------------------
def test_only_missing_views_are_generated_when_base_is_usable(env, tmp_path, monkeypatch):
    _anchor(env)
    bank_dir = _setup_bank(env, {"角色甲": (("base", "side"), True)})
    before = {v: _sha(bank_dir / "角色甲" / ("%s.png" % v)) for v in ("base", "side")}
    script = _script(tmp_path, ["角色甲"])
    http = _FakeHttp()
    _run_build(monkeypatch, script, tmp_path / "work", http)

    assert len(http.posts) == 2, "只补 back 与 face"
    assert {v: _sha(bank_dir / "角色甲" / ("%s.png" % v)) for v in ("base", "side")} == before
    recs = _bank_json(bank_dir)["characters"]["角色甲"]["portraits"]
    assert sorted(v for v in recs if v in VIEWS) == sorted(VIEWS)
    assert _backups(env, "角色甲") == [], "可用视图不得被移动或替换"


# ---------------------------------------------------------------------------
# 预演与真实执行一致：基础图缺失、侧面可用时，两边都应整组重做 4 视图
# ---------------------------------------------------------------------------
def test_plan_count_matches_real_posts_when_base_missing(env, tmp_path, monkeypatch):
    from step02a_frame_gen.main import _plan_only_report
    _anchor(env)
    _setup_bank(env, {"角色甲": (("side",), True)})
    script_path = _script(tmp_path, ["角色甲"])
    report = _plan_only_report(json.loads(script_path.read_text(encoding="utf-8")),
                               tmp_path / "work", None, None, scope=None,
                               portraits_only=True)
    planned = {p["character"]: p["to_generate"] for p in report["portraits"]}
    assert planned["角色甲"] == list(VIEWS), "预演必须与真实规则一致：基础图缺失即整组重做"
    http = _FakeHttp()
    _run_build(monkeypatch, script_path, tmp_path / "work", http)
    assert len(http.posts) == len(planned["角色甲"]) == 4


def test_stamped_character_missing_only_side_generates_side_only_positive(env, tmp_path, monkeypatch):
    _anchor(env)
    bank_dir = _setup_bank(env, {"角色甲": (("base", "back", "face"), True)})
    before = {v: _sha(bank_dir / "角色甲" / ("%s.png" % v)) for v in ("base", "back", "face")}
    script_path = _script(tmp_path, ["角色甲"])
    http = _FakeHttp()
    _run_build(monkeypatch, script_path, tmp_path / "work", http)
    assert len(http.posts) == 1, "只缺侧面：只生成 side"
    assert {v: _sha(bank_dir / "角色甲" / ("%s.png" % v)) for v in before} == before
    recs = _bank_json(bank_dir)["characters"]["角色甲"]["portraits"]
    assert sorted(v for v in recs if v in VIEWS) == sorted(VIEWS)


def test_base_success_then_side_failure_never_mixes_old_side_negative(env, tmp_path, monkeypatch):
    """基础图重生成成功、侧面失败：旧侧面不得被登记或盖新画风章，且原样留在磁盘上。"""
    _anchor(env)
    bank_dir = _setup_bank(env, {"角色乙": (VIEWS, False)})
    legacy_side = _sha(bank_dir / "角色乙" / "side.png")
    script_path = _script(tmp_path, ["角色乙"])
    http = _FakeHttp(fail_post_numbers=[2])          # 第 2 次 POST = 侧面
    _run_build(monkeypatch, script_path, tmp_path / "work", http)
    recs = _bank_json(bank_dir)["characters"]["角色乙"]["portraits"]
    assert "side" not in recs, "失败的侧面不得登记"
    assert recs["base"]["video_style"] == "gufeng", "新基础图按当前画风登记"
    assert _sha(bank_dir / "角色乙" / "side.png") == legacy_side, "旧侧面原样保留、未被覆盖或盖章"


# ---------------------------------------------------------------------------
# 失败后的资产状态：面部失败时，旧图保留、不登记，其余新视图登记且已盖章
# ---------------------------------------------------------------------------
def test_failed_view_keeps_legacy_file_and_is_not_registered(env, tmp_path, monkeypatch):
    _anchor(env)
    bank_dir = _setup_bank(env, {"角色乙": (VIEWS, False)})
    face_before = _sha(bank_dir / "角色乙" / "face.png")
    script = _script(tmp_path, ["角色乙"])
    http = _FakeHttp(fail_post_numbers=[4])          # 第 4 次 POST = 面部特写
    _run_build(monkeypatch, script, tmp_path / "work", http)

    assert len(http.posts) == 4
    recs = _bank_json(bank_dir)["characters"]["角色乙"]["portraits"]
    assert sorted(v for v in recs if v in VIEWS) == ["back", "base", "side"]
    assert all(recs[v]["video_style"] == "gufeng" for v in ("base", "side", "back"))
    assert "face" not in recs, "失败视图不得登记为当前画风资产"
    assert _sha(bank_dir / "角色乙" / "face.png") == face_before, "失败时旧 face 原样保留"


# ---------------------------------------------------------------------------
# 发送上限：POST 总数（含失败）不超过批次上限
# ---------------------------------------------------------------------------
def test_post_cap_limits_total_posts_including_failures(env, tmp_path, monkeypatch):
    _anchor(env)
    _setup_bank(env, {"角色乙": (VIEWS, False), "角色丙": (VIEWS, False)})
    monkeypatch.setenv("VOLCENGINE_IMAGE_MAX_POSTS", "3")
    script = _script(tmp_path, ["角色乙", "角色丙"])
    http = _FakeHttp()
    _run_build(monkeypatch, script, tmp_path / "work", http)
    assert len(http.posts) == 3, "上限 3：第 4 次起必须在发送前拒绝"


# ---------------------------------------------------------------------------
# 回退禁用：主模型可用，回退列表不生效
# ---------------------------------------------------------------------------
def test_fallback_models_are_disabled_for_portrait_batch(env, monkeypatch):
    import _image_gen.volcengine_provider as vp
    svc = vp.VolcengineImageService()
    assert len(svc._model_queue) == 2, "未禁用时保留主模型 + 回退模型"
    assert svc._model_queue[1].endswith("fallback-model-x")
    monkeypatch.setenv("VOLCENGINE_IMAGE_NO_FALLBACK", "1")
    svc_off = vp.VolcengineImageService()
    assert len(svc_off._model_queue) == 1, "禁用回退后只保留主模型"


def test_portrait_batch_guard_and_plan_share_one_definition(env, monkeypatch):
    from step02a_frame_gen.main import (PORTRAIT_BATCH_POST_CAP, _apply_portrait_batch_limits,
                                        _portrait_batch_plan)
    _isolate_batch_env(monkeypatch)
    plan = _portrait_batch_plan()
    assert plan["fallback_models"] == [] and plan["post_cap"] == PORTRAIT_BATCH_POST_CAP == 8
    assert plan["max_attempts"] == 1 and plan["fail_fast"] is True
    guard = _apply_portrait_batch_limits()
    assert guard == {"fallback_models": [], "post_cap": 8, "max_attempts": 1, "fail_fast": True}
    import os
    assert os.environ["VOLCENGINE_IMAGE_NO_FALLBACK"] == "1"
    assert os.environ["VOLCENGINE_IMAGE_MAX_POSTS"] == "8"
    assert os.environ["VOLCENGINE_IMAGE_MAX_ATTEMPTS"] == "1"
    assert os.environ["STEP02A_FAIL_FAST"] == "1"


def test_single_attempt_does_not_retry_server_error_positive(env, tmp_path, monkeypatch):
    """MAX_ATTEMPTS=1：5xx 不会在同一次生成内再次 POST（重试不另开额度）。"""
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setenv("VOLCENGINE_IMAGE_MAX_ATTEMPTS", "1")
    _anchor(env)
    _setup_bank(env, {"角色乙": (VIEWS, False)})
    script = _script(tmp_path, ["角色乙"])
    http = _FakeHttp()
    original_post = http.post

    def server_error_first(url, json=None, headers=None, timeout=None):
        resp = original_post(url, json=json, headers=headers, timeout=timeout)
        if len(http.posts) == 1:
            return _Resp(500, text="upstream busy")
        return resp

    http.post = server_error_first
    _run_build(monkeypatch, script, tmp_path / "work", http)
    # 基础图失败即跳过该角色（不再派生侧/背/面），且 5xx 未在同一次生成内重试：恰好 1 次 POST。
    assert len(http.posts) == 1, "5xx 后不得在同一次生成内重试，也不得派生其余视图"


def test_fail_fast_keeps_fresh_base_and_drops_old_side_positive(env, tmp_path, monkeypatch):
    """快停 + 第 2 张（侧面）失败：已花钱画好的新基础图必须写回库（不浪费 POST），
    旧侧面不得被登记，也不得出现新基础图 + 旧派生图混装。"""
    _anchor(env)
    bank_dir = _setup_bank(env, {"角色乙": (VIEWS, False)})
    legacy_side = _sha(bank_dir / "角色乙" / "side.png")
    script_path = _script(tmp_path, ["角色乙"])
    monkeypatch.setenv("STEP02A_FAIL_FAST", "1")
    http = _FakeHttp(fail_post_numbers=[2])          # 第 2 次 POST = 侧面
    with pytest.raises(Exception):
        _run_build(monkeypatch, script_path, tmp_path / "work", http)
    assert len(http.posts) == 2, "快停后不得继续请求其余视图"
    recs = _bank_json(bank_dir)["characters"]["角色乙"]["portraits"]
    assert recs["base"]["video_style"] == "gufeng", "新基础图必须随快停一并登记"
    assert "side" not in recs and "back" not in recs and "face" not in recs
    assert _sha(bank_dir / "角色乙" / "side.png") == legacy_side


def test_fail_fast_aborts_batch_on_first_view_failure_negative(env, tmp_path, monkeypatch):
    """STEP02A_FAIL_FAST=1：第一张失败即中止整批，后续角色不发请求。"""
    _anchor(env)
    _setup_bank(env, {"角色乙": (VIEWS, False), "角色丙": (VIEWS, False)})
    monkeypatch.setenv("STEP02A_FAIL_FAST", "1")
    script = _script(tmp_path, ["角色乙", "角色丙"])
    http = _FakeHttp(fail_post_numbers=[1])
    with pytest.raises(Exception):
        _run_build(monkeypatch, script, tmp_path / "work", http)
    assert len(http.posts) == 1, "首个失败后不得继续请求其他视图或角色"

# -*- coding: utf-8 -*-
"""studio_server 的离线用例：合成夹具 + 桩替换门禁重建，不读生产 output、不调模型.

覆盖：
1. 帧缓存判据与 step02a --plan-only 同源（cached/stale/missing 三态一致）；
2. 「保持此图」把当前哈希写回、且旧哈希有备份；
3. 「标记重抽」先备份再移除图与哈希；
4. 锁定镜头拒绝补丁（409），锁定状态落在 _production/ui_review_state.json；
5. 补丁落盘：备份 -> 写四份门禁 + 脚本（门禁重建用桩，验证的是本模块的写入顺序）；
6. HTTP 层：overview / 首页 / media Range(206) / 越界 media(403)。
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from tools import production_context as pc
from tools import studio_server as ss


# ---------------------------------------------------------------------------
# 夹具：一个最小的"已采纳"章节（内容匿名，与任何具体小说无关）
# ---------------------------------------------------------------------------
@pytest.fixture()
def clean_env(monkeypatch):
    for key in pc.CONTEXT_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    yield


def _shot(index=1):
    return {
        "index": index,
        "main_subject": "a lone figure",
        "location": "empty street",
        "core_keywords": ["rain", "lamp"],
        "ff_desc": "wide shot, figure standing at the corner",
        "lf_desc": "wide shot, figure walking away",
        "motion_desc": "walks forward slowly",
        "camera_movement": "static",
        "prompt": "cinematic, muted colors",
        "duration_sec": 8.0,
        "subtitle": "line %d" % index,
        "narration_segment": "narration %d" % index,
    }


def _build_chapter(root: Path) -> tuple[Path, dict]:
    from shared import config, quality_gate
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    ch = root / "output" / "novel" / "part_01_book" / "chapter_001"
    ch.mkdir(parents=True)
    script = {"shots": [_shot(1)], "characters": [], "hook": None,
              "timeline": [{"index": 1}], "chapter_index": 1, "total_duration": 60.0}
    revision = quality_gate.ensure_script_revision(script)
    (ch / "script_result.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    band = config.duration_band()
    quality = {"status": "PASS", "report_type": "quality_gate", "script_revision": revision,
               "rule_version": quality_gate.QUALITY_RULE_VERSION,
               "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
               "duration_band": band, "blocking": []}
    (ch / "step01_quality.json").write_text(json.dumps(quality, ensure_ascii=False), encoding="utf-8")
    audit = {"status": "ok", "input_revision": revision,
             "rule_source_fingerprint": RULE_SOURCE_FINGERPRINT,
             "audit_scope": "final_after_deterministic_fixes", "duration_band": band,
             "issues": []}
    (ch / "step01_audit.json").write_text(json.dumps(audit, ensure_ascii=False), encoding="utf-8")
    manifest = quality_gate.build_step01_commit_manifest(
        run_id="run-test", created_at="2026-11-01T00:00:00+08:00", revision=revision,
        rule_source_fingerprint=RULE_SOURCE_FINGERPRINT,
        rule_version=quality_gate.QUALITY_RULE_VERSION,
        audit_scope="final_after_deterministic_fixes", chapter_dir=ch, status="COMMITTED")
    quality_gate.write_step01_commit_manifest(ch, manifest)
    receipt = {
        "schema": pc.RECEIPT_SCHEMA, "status": "adopted_and_verified",
        "formal_chapter": str(ch), "output_base_override": str(ch.parents[2]),
        "script_revision": revision,
        "scope": {"novel": "novel", "book_index": 1, "book_name": "book", "chapter": 1},
        "formal_sha256": {"script_result.json": pc._sha256_file(ch / "script_result.json")},
        "effective_config": {},
    }
    (ch / "step01_adoption.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
    return ch, script


@pytest.fixture()
def studio(tmp_path, clean_env):
    ch, _script = _build_chapter(tmp_path)
    return ss.Studio(ch / "step01_adoption.json")


def _write_frame(studio: ss.Studio, kind="ff") -> Path:
    """放一张真实 PNG + 用生成链入口算出的哈希（不手填哈希）."""
    from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME
    shot_dir = studio.shot_dir(1)
    shot_dir.mkdir(parents=True, exist_ok=True)
    name = FIRST_FRAME_FILENAME if kind == "ff" else LAST_FRAME_FILENAME
    png = (b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    # 尾帧哈希把首帧当作参考图入键，所以判据要求首帧已存在。
    if kind == "lf":
        (shot_dir / FIRST_FRAME_FILENAME).write_bytes(png)
    (shot_dir / name).write_bytes(png)
    info = studio.frame_state(studio.unit(1), kind)
    assert info["current_hash"], info
    hash_name = "frame_hash.txt" if kind == "ff" else "last_frame_hash.txt"
    (shot_dir / hash_name).write_text(info["current_hash"] + chr(10), encoding="utf-8")
    return shot_dir


# ---------------------------------------------------------------------------
# 1) 判据同源
# ---------------------------------------------------------------------------
def test_frame_state_matches_plan_only(studio):
    from step02a_frame_gen.main import _plan_frame_state

    shot_dir = _write_frame(studio, "ff")
    unit = studio.unit(1)
    assert studio.frame_state(unit, "ff")["state"] == "cached"
    assert _plan_frame_state(unit, shot_dir, studio.characters(), "first_frame") == "cached"

    (shot_dir / "frame_hash.txt").write_text("stale-hash" + chr(10), encoding="utf-8")
    assert studio.frame_state(unit, "ff")["state"] == "stale"
    assert _plan_frame_state(unit, shot_dir, studio.characters(), "first_frame") == "generate"

    (shot_dir / "frame_hash.txt").unlink()
    assert studio.frame_state(unit, "ff")["state"] == "stale"
    assert _plan_frame_state(unit, shot_dir, studio.characters(), "first_frame") == "generate"

    (shot_dir / "first_frame.png").unlink()
    assert studio.frame_state(unit, "ff")["state"] == "missing"
    assert _plan_frame_state(unit, shot_dir, studio.characters(), "first_frame") == "generate"


# ---------------------------------------------------------------------------
# 2) 保持此图
# ---------------------------------------------------------------------------
def test_frame_keep_writes_hash_and_backs_up(studio):
    shot_dir = _write_frame(studio, "ff")
    hash_path = shot_dir / "frame_hash.txt"
    hash_path.write_text("outdated" + chr(10), encoding="utf-8")
    assert studio.frame_state(studio.unit(1), "ff")["state"] == "stale"

    result = studio.frame_keep(1, "ff")
    assert result["ok"] and result["hash"]
    assert hash_path.read_text(encoding="utf-8").strip() == result["hash"]
    assert studio.frame_state(studio.unit(1), "ff")["state"] == "cached"
    backup = Path(result["backup"])
    assert (backup / "frame_hash.txt").read_text(encoding="utf-8").strip() == "outdated"
    assert json.loads((backup / "manifest.json").read_text(encoding="utf-8"))["model_sends"] == 0
    assert studio.is_kept("step02a", "1:ff")


# ---------------------------------------------------------------------------
# 3) 标记重抽
# ---------------------------------------------------------------------------
def test_frame_regen_backs_up_then_removes(studio):
    shot_dir = _write_frame(studio, "lf")
    image = shot_dir / "last_frame.png"
    result = studio.frame_regen(1, "lf")
    assert result["ok"]
    assert not image.exists()
    assert not (shot_dir / "last_frame_hash.txt").exists()
    backup = Path(result["backup"])
    assert (backup / "last_frame.png").is_file()
    assert studio.frame_state(studio.unit(1), "lf")["state"] == "missing"


# ---------------------------------------------------------------------------
# 4) 锁定状态
# ---------------------------------------------------------------------------
def test_keep_state_persists_and_blocks_patch(studio):
    studio.set_keep("step01", "1", True)
    state_path = studio.chapter / "_production" / "ui_review_state.json"
    assert state_path.is_file()
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["schema"] == ss.STATE_SCHEMA
    assert state["keep"]["step01"] == ["1"]
    assert state["history"][-1]["model_sends"] == 0

    with pytest.raises(ss.StudioError) as exc:
        studio.patch_shot(1, {"prompt": "changed"}, apply=False)
    assert exc.value.code == "shot_kept"
    assert exc.value.status == 409

    studio.set_keep("step01", "1", False)
    assert not studio.is_kept("step01", "1")


# ---------------------------------------------------------------------------
# 5) 补丁落盘（门禁重建用桩：只验本模块的写入顺序与备份）
# ---------------------------------------------------------------------------
def test_patch_apply_writes_gate_and_script(studio, monkeypatch):
    called = {}

    def fake_gate(receipt, new_script, *, patch_meta, novel_file=None):
        called["meta"] = patch_meta
        ch = Path(receipt["formal_chapter"])
        files = {}
        for name in ("step01_quality.json", "step01_audit.json",
                     "step01_commit.json", "step01_adoption.json"):
            files[name] = (ch / name).read_text(encoding="utf-8")
        return files, {"formal_sha256": {}}, "rev-after-patch"

    monkeypatch.setattr(studio.pc, "build_shot_patch_gate", fake_gate)

    dry = studio.patch_shot(1, {"prompt": "new prompt"}, apply=False)
    assert dry["dry_run"] is True and dry["revision"] == "rev-after-patch"
    assert not (studio.chapter / "_production" / "shot_patches").exists()

    applied = studio.patch_shot(1, {"prompt": "new prompt"}, apply=True)
    assert applied["ok"] and applied["written"]
    assert Path(applied["backup"], "script_result.json").is_file()
    script = json.loads((studio.chapter / "script_result.json").read_text(encoding="utf-8"))
    assert script["shots"][0]["prompt"] == "new prompt"
    assert called["meta"]["changed_fields"] == ["prompt"]
    records = list((studio.chapter / "_production" / "shot_patches").glob("*.json"))
    assert len(records) == 1
    assert json.loads(records[0].read_text(encoding="utf-8"))["model_sends"] == 0


def test_patch_rejects_disallowed_field(studio):
    with pytest.raises(ss.StudioError) as exc:
        studio.patch_shot(1, {"subtitle": "nope"}, apply=False)
    assert exc.value.code == "patch_field_not_allowed"


# ---------------------------------------------------------------------------
# 6) HTTP 层
# ---------------------------------------------------------------------------
@pytest.fixture()
def http_server(studio):
    ss.StudioHandler.studio = studio
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ss.StudioHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    try:
        yield base, studio
    finally:
        httpd.shutdown()
        httpd.server_close()


def _get(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    return urllib.request.urlopen(request, timeout=10)


def test_http_overview_and_index(http_server):
    base, studio = http_server
    with _get(base + "/api/overview") as res:
        assert res.status == 200
        payload = json.loads(res.read().decode("utf-8"))
    assert payload["ok"] is True
    assert payload["schema"] == ss.OVERVIEW_SCHEMA
    assert payload["counts"]["shots"] == 1
    assert payload["safety"]["model_sends"] == 0
    with _get(base + "/") as res:
        body = res.read().decode("utf-8")
    assert "aiVideo Studio" in body


def test_http_media_range_and_traversal(http_server, tmp_path):
    base, studio = http_server
    shot_dir = _write_frame(studio, "ff")
    image = shot_dir / "first_frame.png"
    url = base + "/media?path=" + urllib.parse.quote(str(image))
    with _get(url, {"Range": "bytes=0-3"}) as res:
        assert res.status == 206
        assert res.headers["Content-Range"] == "bytes 0-3/%d" % image.stat().st_size
        assert len(res.read()) == 4
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"x")
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(base + "/media?path=" + urllib.parse.quote(str(outside)))
    assert exc.value.code == 403


def test_http_keep_endpoint(http_server):
    base, studio = http_server
    payload = json.dumps({"stage": "step01", "key": "1", "keep": True}).encode("utf-8")
    request = urllib.request.Request(base + "/api/keep", data=payload,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as res:
        body = json.loads(res.read().decode("utf-8"))
    assert body["ok"] is True and body["keep"] is True
    assert studio.is_kept("step01", "1")


def test_http_plan_returns_per_shot_frames_zero_sends(http_server):
    """X5-03 的数据源：/api/plan 逐镜 shot_frames 且 model_sends=0（前端只读渲染）."""
    base, _studio = http_server
    request = urllib.request.Request(
        base + "/api/plan", data=b"{}",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as res:
        body = json.loads(res.read().decode("utf-8"))
    assert body["ok"] is True
    assert body["model_sends"] == 0
    report = body["report"]
    rows = report["shot_frames"]
    assert [row["shot"] for row in rows] == [1]
    assert rows[0]["ff"] in ("generate", "cached", "locked")
    assert rows[0]["lf"] in ("generate", "cached", "locked")
    assert "images_total" in report["totals"]

# ---------------------------------------------------------------------------
# 7) 素材策略 / 单镜审校 / 别名端点 / 单镜合成
# ---------------------------------------------------------------------------
def test_overview_media_policy_and_review(studio, monkeypatch):
    monkeypatch.delenv("VIDEO_MEDIA_POLICY", raising=False)
    ov = studio.overview()
    mp = ov["shots"][0]["media_policy"]
    assert mp["policy"] == "auto"
    assert mp["required"] == ["ff", "lf"]
    _write_frame(studio, "ff")
    rv = studio.review(1)
    assert rv["frames"]["ff"]["state"] == "cached"
    assert rv["media_policy"]["mode"]
    assert rv["prompts"]
    assert rv["model_sends"] == 0


def test_step03_units_and_files(studio):
    info = studio.step03()
    assert info["ok"] is True
    assert isinstance(info["units"], list)
    assert isinstance(info["files"], list)
    assert info["model_sends"] == 0


def test_http_review_and_alias_sync_hash(http_server):
    base, studio = http_server
    _write_frame(studio, "ff")
    with _get(base + "/api/review?shot=1") as res:
        payload = json.loads(res.read().decode("utf-8"))
    assert payload["ok"] is True
    assert payload["frames"]["ff"]["state"] == "cached"

    body = json.dumps({"shot": 1, "kind": "ff"}).encode("utf-8")
    request = urllib.request.Request(
        base + "/api/frame/sync_hash", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as res:
        out = json.loads(res.read().decode("utf-8"))
    assert out["ok"] is True and out["hash"]
    assert studio.frame_state(studio.unit(1), "ff")["state"] == "cached"


def test_http_alias_save_uses_stub_gate(http_server, monkeypatch):
    base, studio = http_server

    def fake_gate(receipt, new_script, *, patch_meta, novel_file=None):
        ch = Path(receipt["formal_chapter"])
        files = {name: (ch / name).read_text(encoding="utf-8")
                 for name in ("step01_quality.json", "step01_audit.json",
                              "step01_commit.json", "step01_adoption.json")}
        return files, {"formal_sha256": {}}, "rev-alias"

    monkeypatch.setattr(studio.pc, "build_shot_patch_gate", fake_gate)
    body = json.dumps({"shot": 1, "fields": {"prompt": "alias prompt"}}).encode("utf-8")
    request = urllib.request.Request(
        base + "/api/shot/save", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as res:
        out = json.loads(res.read().decode("utf-8"))
    assert out["ok"] and out["revision"] == "rev-alias"
    script = json.loads((studio.chapter / "script_result.json").read_text(encoding="utf-8"))
    assert script["shots"][0]["prompt"] == "alias prompt"


def test_http_merge_shot_with_stub_ffmpeg(http_server, monkeypatch):
    from types import SimpleNamespace

    base, studio = http_server
    shot_dir = studio.shot_dir(1)
    shot_dir.mkdir(parents=True, exist_ok=True)
    (shot_dir / "video.mp4").write_bytes(b"video")

    def fake_run(cmd, **kwargs):
        out = Path(cmd[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"merged")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ss.subprocess, "run", fake_run)
    body = json.dumps({"shot": 1}).encode("utf-8")
    request = urllib.request.Request(
        base + "/api/shot/merge", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as res:
        out = json.loads(res.read().decode("utf-8"))
    assert out["ok"] is True
    assert Path(out["output"]).is_file()
    assert out["model_sends"] == 0


# ---------------------------------------------------------------------------
# 7) X5：锁保帧（点击即锁）与 CP1–CP4 断点
# ---------------------------------------------------------------------------
def test_frame_lock_writes_marker_and_review_reports_it(studio):
    from shared.vimax_bridge import _frame_is_protected

    _write_frame(studio, "ff")
    out = studio.frame_lock(1, "ff", True)
    assert out["ok"] is True and out["locked"] is True
    marker = studio.shot_dir(1) / ".lock_frame_first_frame"
    assert marker.is_file()
    assert studio.review(1)["frames"]["ff"]["locked"] is True

    # 与生成链同源：这个标记必须真的被 `_frame_is_protected` 认出来，
    # 否则"点了锁"只是写了个没人读的文件。
    assert _frame_is_protected({}, studio.shot_dir(1) / "first_frame.png",
                               "first_frame") is True

    out2 = studio.frame_lock(1, "ff", False)
    assert out2["locked"] is False
    assert not marker.exists()
    assert studio.review(1)["frames"]["ff"]["locked"] is False
    assert _frame_is_protected({}, studio.shot_dir(1) / "first_frame.png",
                               "first_frame") is False


def test_whole_shot_lock_covers_both_frames(studio):
    _write_frame(studio, "ff")
    _write_frame(studio, "lf")
    studio.frame_lock(1, "", True)
    locks = studio._lock_state(1)
    assert locks["whole"] is True
    assert locks["ff"] is True and locks["lf"] is True
    assert studio.review(1)["lock"]["whole"] is True


def test_frame_lock_rejects_unknown_kind(studio):
    with pytest.raises(ss.StudioError):
        studio.frame_lock(1, "kf", True)


def test_checkpoints_reports_cp_stages(studio):
    from shared import step01_checkpoint as ck

    info = studio.checkpoints()
    assert info["ok"] is True
    assert all(v["present"] is False for v in info["stages"].values())

    ck.write(studio.chapter, ck.CP1_PLAN_VERIFIED)
    ck.write(studio.chapter, ck.CP4_REPAIR_ROUND_K_DONE, round_no=2)
    info = studio.checkpoints()
    assert info["stages"][ck.CP1_PLAN_VERIFIED]["present"] is True
    cp4 = info["stages"][ck.CP4_REPAIR_ROUND_K_DONE]
    assert cp4["present"] is True and cp4["round"] == 2
    assert str(info["latest"].get("key") or "").startswith(ck.CP4_REPAIR_ROUND_K_DONE)
    # overview 里也带断点，页面轮询即可反映"跑到哪一步"
    assert "checkpoints" in studio.overview()


def test_http_checkpoints_and_frame_lock(http_server):
    base, studio = http_server
    with _get(base + "/api/checkpoints") as res:
        payload = json.loads(res.read().decode("utf-8"))
    assert payload["ok"] is True and "stages" in payload

    body = json.dumps({"shot": 1, "kind": "lf", "locked": True}).encode("utf-8")
    request = urllib.request.Request(
        base + "/api/frame/lock", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as res:
        out = json.loads(res.read().decode("utf-8"))
    assert out["ok"] is True and out["locked"] is True
    assert (studio.shot_dir(1) / ".lock_frame_last_frame").is_file()


# ---------------------------------------------------------------------------
# 7) S06 视频/声音/费用展示
# ---------------------------------------------------------------------------
def test_video_table_reports_stale_identity(studio):
    shot_dir = studio.shot_dir(1)
    shot_dir.mkdir(parents=True, exist_ok=True)
    (shot_dir / "frozen_request.json").write_text(json.dumps({
        "request_key": "k" * 64, "media_mode": "first",
        "source": {"script_revision": "old-revision"}}), encoding="utf-8")
    row = studio.video_table()["rows"][0]
    assert row["state"] == "snapshot_only" and row["video_exists"] is False

    (shot_dir / "video.mp4").write_bytes(b"v" * (21 * 1024))
    table = studio.video_table()
    row = table["rows"][0]
    assert row["state"] == "stale_identity" and row["stale"] is True
    assert table["model_sends"] == 0


def test_voice_table_missing_report_then_plan(studio, tmp_path):
    table = studio.voice_table()
    assert table["source"] == "script_derived"
    assert table["report_missing"] is True
    assert table["model_sends"] == 0

    plan = tmp_path / "speech_units.json"
    plan.write_text(json.dumps({
        "script_revision": studio.receipt.get("script_revision"),
        "units": [{"unit_id": "narration-N1", "kind": "narration",
                   "text": "旁白一句。", "chars": 5, "locator": "narration_lines[1]",
                   "planned_window": [0.0, 2.0],
                   "voice_profile_id": "legacy-voice-1", "model_id": "m-1",
                   "speaker": ""}]}, ensure_ascii=False), encoding="utf-8")
    studio.voice_plan = str(plan)
    table = studio.voice_table()
    assert table["source"] == "step03_plan"
    assert table["report_missing"] is False
    assert table["unit_count"] == 1
    assert table["rows"][0]["audio_exists"] is False
    assert table["rows"][0]["stale"] is False


def test_cost_prep_readonly(studio, tmp_path):
    bill = tmp_path / "cache_bill.json"
    bill.write_text(json.dumps({
        "ready_generations": 2, "ready_duration_sec": 12, "ready_references": 3,
        "full_chapter": {"blocked": 11},
        "billing": {"price": "pending_provider_quote",
                    "automatic_retries": 3, "human_approved_attempt_cap": 1}}),
        encoding="utf-8")
    studio.video_bill = str(bill)
    res = studio.cost_prep()
    assert res["authorization"] == "not_granted"
    assert res["bill_source"] == "cache_bill"
    assert res["bill"]["ready_generations"] == 2
    assert res["model_sends"] == 0


def test_bill_freshness_detects_revision_policy_and_key(studio, tmp_path):
    from shared.quality_gate import compute_script_revision

    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"shots": [{"shot_index": 1, "request_key": "k1"}]}),
                    encoding="utf-8")
    (studio.chapter / "step02a_quality.json").write_text(json.dumps({
        "scope": {"shots": [1], "policies": {"1": "auto"}}}), encoding="utf-8")
    bill = {
        "chapter": str(studio.chapter),
        "script_revision": compute_script_revision(studio.script()),
        "policies": {"1": "auto"},
        "request_keys": {"1": "k1"},
        "plan_paths": {"1": str(plan)},
    }
    fresh = studio._bill_freshness(bill)
    assert fresh["state"] == "fresh", fresh
    assert fresh["reasons"] == []
    for mutate, expected in (
            (lambda b: b.__setitem__("chapter", str(tmp_path / "other")),
             "chapter_mismatch"),
            (lambda b: b.__setitem__("script_revision", "deadbeef"),
             "script_revision_mismatch"),
            (lambda b: b["policies"].__setitem__("1", "first_last"),
             "policy_mismatch:shot1"),
            (lambda b: b["request_keys"].__setitem__("1", "k2"),
             "request_key_mismatch:shot1")):
        import copy
        broken = copy.deepcopy(bill)
        mutate(broken)
        stale = studio._bill_freshness(broken)
        assert stale["state"] == "stale"
        assert expected in stale["reasons"], (expected, stale["reasons"])


def test_http_video_voice_cost_and_plan_stage(http_server):
    base, studio = http_server
    for path in ("/api/video", "/api/voice", "/api/cost"):
        with _get(base + path) as res:
            payload = json.loads(res.read().decode("utf-8"))
        assert payload["ok"] is True, path
        assert payload["model_sends"] == 0, path
    # /api/plan 仍是 Step02a 的 POST 入口；阶段归属由返回体声明。
    assert studio.plan_step02a(None)["stage"] == "step02a"


# ---------------------------------------------------------------------------
# 7) 全链路看板 API（O12，2026-11-28）
# ---------------------------------------------------------------------------
def test_shots_review_reports_all_shots(studio):
    _write_frame(studio, "ff")
    payload = studio.shots_review()
    assert payload["ok"] is True and payload["schema"] == "studio.shots_review/1"
    assert payload["chapter"] == 1
    assert payload["shot_count"] == len(payload["rows"]) == 1
    row = payload["rows"][0]
    assert row["shot"] == 1
    assert row["subtitle"] == "line 1"
    assert row["frames"]["ff"]["exists"] is True
    assert row["qc"]["status"] == "not_checked"
    # 没有视频时如实标"未生成"
    assert row["filters"]["missing_video"] is True
    assert row["video"]["exists"] is False
    assert payload["provider_calls"] == 0


def test_shots_review_flags_qc_rejection(studio):
    shot_dir = studio.shot_dir(1)
    shot_dir.mkdir(parents=True, exist_ok=True)
    (shot_dir / "ff_hallucination.json").write_text(
        json.dumps({"person_count": 2, "status": "rejected",
                    "reasons": [{"message": "extra person"}]}, ensure_ascii=False),
        encoding="utf-8")
    payload = studio.shots_review()
    row = payload["rows"][0]
    assert row["qc"]["status"] == "rejected"
    assert row["qc"]["person_count"] == 2
    assert "extra person" in row["qc"]["reasons"]
    assert row["filters"]["qc_rejected"] is True
    assert payload["filter_counts"]["qc_rejected"] == 1


def test_config_health_reports_fingerprint_and_consistency(studio):
    from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT

    payload = studio.config_health()
    assert payload["ok"] is True and payload["schema"] == "studio.config_health/1"
    assert payload["fingerprint"]["live"] == RULE_SOURCE_FINGERPRINT
    assert payload["fingerprint"]["adopted"] == RULE_SOURCE_FINGERPRINT
    assert payload["fingerprint"]["matches"] is True
    assert set(payload["consistency"]) >= {"ok", "issues", "error_count", "warning_count"}
    assert payload["provider_calls"] == 0


def test_pipeline_report_wraps_chapter_report(studio):
    payload = studio.pipeline_report()
    assert payload["ok"] is True
    assert payload["schema"] == "pipeline.chapter_report/1"
    assert payload["chapter"] == 1
    assert payload["stage_status"]["step01"] in ("complete", "partial")
    assert payload["totals"]["paid_requests_total"] == 0


def test_http_chapter_and_health_endpoints(http_server):
    base, studio = http_server
    with _get(base + "/api/chapter/1/pipeline_report") as res:
        assert res.status == 200
        assert json.loads(res.read().decode("utf-8"))["ok"] is True
    with _get(base + "/api/chapter/chapter_001/shots_review") as res:
        assert res.status == 200
        payload = json.loads(res.read().decode("utf-8"))
    assert payload["shot_count"] == 1
    with _get(base + "/api/system/config_health") as res:
        assert res.status == 200
        assert json.loads(res.read().decode("utf-8"))["fingerprint"]["live"]


def test_http_chapter_api_rejects_foreign_and_traversal_ids(http_server):
    base, studio = http_server
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(base + "/api/chapter/999/pipeline_report")
    assert exc.value.code == 404
    body = json.loads(exc.value.read().decode("utf-8"))
    assert body["code"] == "chapter_not_open"
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(base + "/api/chapter/not-a-number/shots_review")
    assert exc.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(base + "/api/chapter/../../etc/pipeline_report")
    assert exc.value.code == 404
    # 百分号编码的穿越同样被 id 白名单挡下（不是靠路径归一化）
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(base + "/api/chapter/%2e%2e/pipeline_report")
    assert exc.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(base + "/api/chapter/1/unknown_endpoint")
    assert exc.value.code == 404


def test_index_html_references_review_endpoints(http_server):
    base, studio = http_server
    with _get(base + "/") as res:
        body = res.read().decode("utf-8")
    assert "/api/system/config_health" in body
    assert "/shots_review" in body
    assert "审片" in body


# ---------------------------------------------------------------------------
# 8) 审片页字幕/旁白单元格去重（仅展示层；用 node 执行页面中的真实函数）
# ---------------------------------------------------------------------------
def test_subtitle_narration_cell_dedupes_in_page(tmp_path):
    import json as _json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("环境无 node，无法执行审片页前端函数；未运行本项断言")
    html = (Path(__file__).resolve().parents[2] / "tools" / "studio_ui" / "index.html")
    text = html.read_text(encoding="utf-8")
    start = text.index("  function stripNarrationLabel")
    end = text.index("  // 角色布局")
    cases = [
        ["这儿是A。", "旁白：这儿是A。", ["旁白：这儿是A。"]],          # 单前缀，正文同
        ["旁白：这儿是A。", "旁白：这儿是A。", ["旁白：这儿是A。"]],    # 双前缀，不得叠成“旁白：旁白：”
        ["这儿是A。", "这儿是A。", ["旁白：这儿是A。"]],               # 无前缀，正文同
        ["", "", ["—"]],                                              # 空字段
        ["对白内容", "", ["对白内容"]],                               # 只有字幕
        ["", "旁白：旁白文", ["旁白：旁白文"]],                       # 只有旁白且自带前缀
        ["张三：你好", "这儿是A。", ["字幕：张三：你好", "旁白：这儿是A。"]],  # 内容不同：分别标明
        ["他说旁白内容", "他说旁白内容", ["旁白：他说旁白内容"]],     # 正文中的“旁白”二字不删
    ]
    script = (
        text[start:end]
        + "\nfunction h(tag, attrs, children) { return {tag: tag, attrs: attrs || {}, children: children || []}; }\n"
        + "function cellText(value) { return {tag: 'div', attrs: {class: 'cell', text: String(value)}, children: []}; }\n"
        + "var cases = " + _json.dumps([[c[0], c[1]] for c in cases], ensure_ascii=False) + ";\n"
        + "var out = cases.map(function (c) {\n"
        + "  return subtitleNarrationCell(c[0], c[1]).map(function (n) { return n.attrs.text; });\n"
        + "});\n"
        + "console.log(JSON.stringify(out));\n"
    )
    script_path = tmp_path / "cell_check.js"
    script_path.write_text(script, encoding="utf-8")
    proc = subprocess.run([node, str(script_path)], capture_output=True, text=True,
                          encoding="utf-8", timeout=30)
    assert proc.returncode == 0, proc.stderr
    got = _json.loads(proc.stdout)
    for case, actual in zip(cases, got):
        assert actual == case[2], (case[0], case[1], actual)

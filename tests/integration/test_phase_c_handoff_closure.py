# -*- coding: utf-8 -*-
"""Phase C 闭环验收（全离线、零模型调用、匿名合成夹具）.

覆盖三项上下承接：
- C1：step02a_frame_gen 将 frame_precheck 推荐策略写入 step02a_quality.json，
      step02b_video_gen 在 VIDEO_MEDIA_POLICY=auto 且未被 --verify-policies / 手工策略覆盖时
      自动采纳并记账来源 step02a_precheck_recommended；
- C2：step02_video_gen.video_qc.build_contact_sheet_prompt 在 VIDEO_STYLE != gufeng 时
      必查「中后段非真人画风写实化漂移」与「手持/核心交互道具突兀消失」，gufeng 保持原口径；
- C3：step01_script_gen.orchestrator.commit 在 step01_commit.json 记录 prior_handoff_revision，
      前章重跑更新 chapter_handoff_state.json 后，门禁与预检显式输出 stale_prior_handoff 告警。
"""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from _video_gen import agent_plan_provider, volcengine_provider
from _video_gen.models import VideoGenerationResult
from shared.publish_txn import check_stale_prior_handoff
from shared.quality_gate import (
    QUALITY_RULE_VERSION,
    compute_script_revision,
)
from shared.video_media_plan import resolve_shot_media_policy_detail
from step01_script_gen.orchestrator import commit as step01_commit
from step01_script_gen.orchestrator import scoring as step01_scoring
from step02_video_gen import submit_poll
from step02_video_gen.video_qc import (
    build_contact_sheet_prompt,
    parse_contact_sheet_verdict,
)
from step02a_frame_gen.image_prompt_quality import build_image_product_quality
from step02a_frame_gen.verify_acceptance import merge_acceptances
from step02b_video_gen import cli, main as step02b_main
from tests._content_binding import assert_clean
from tests.integration.downstream_fixtures import (
    build_anonymous_story_pack,
    install_committed_chapter,
    make_test_mp4,
)


def _ready_request(entry: dict, idx: int) -> dict:
    """消费 plan entry 的显式契约：``request`` 只在 ready/完成组装的 entry 上非空.

    未 ready 时显式失败并给出 verdict/code，不把缺失的 ``request`` 吞成空 dict，
    也不让 KeyError 替我们报告「这一镜没 ready」。
    """
    verdict, code = entry.get("verdict"), entry.get("code")
    if verdict != "ready" or entry.get("request") is None:
        pytest.fail(f"shot {idx} 未 ready：verdict={verdict} code={code}")
    return entry["request"]


def _draw_textured_frame(path: Path, *, variant: str) -> Path:
    """构造非纯色高对比合成图（确保 structure_correlation comparable=True）."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (96, 96), (20, 30, 45))
    draw = ImageDraw.Draw(img)
    if variant == "base":
        draw.rectangle([8, 8, 44, 88], fill=(220, 210, 190))
        draw.ellipse([50, 16, 86, 62], fill=(90, 170, 230))
        draw.line([0, 95, 95, 0], fill=(240, 120, 60), width=4)
    elif variant == "near_dup":
        # 与 base 结构高度同构，仅轻微提亮局部（触发 near_duplicate_ff_lf）
        draw.rectangle([8, 8, 44, 88], fill=(235, 225, 205))
        draw.ellipse([50, 16, 86, 62], fill=(105, 185, 240))
        draw.line([0, 95, 95, 0], fill=(250, 130, 70), width=4)
    else:
        # 构图完全不同（低相关性，不触发 near_duplicate_ff_lf）
        draw.rectangle([48, 48, 92, 92], fill=(240, 220, 70))
        draw.ellipse([4, 4, 42, 42], fill=(60, 210, 140))
        draw.line([0, 0, 95, 95], fill=(220, 50, 180), width=6)
    img.save(path)
    return path


def _sign_frame(shot: dict, frame_path: Path, frame_kind: str, characters: list) -> None:
    from shared.image_qc import (
        QcResult,
        build_qc_frame_meta,
        write_frame_request_snapshot,
        write_sidecar,
    )

    write_frame_request_snapshot(
        frame_path,
        shot=shot,
        frame_kind=frame_kind,
        prompt=shot.get("ff_desc" if frame_kind == "first_frame" else "lf_desc") or frame_kind,
        refs=[],
    )
    meta = build_qc_frame_meta(shot, frame_kind, characters, frame_path=frame_path)
    write_sidecar(
        frame_path,
        QcResult(ok=True, has_hallucination=False, issues=[]),
        frame_meta=meta,
        status="qc_passed",
    )


def _setup_c1_chapter(tmp_path: Path, monkeypatch, *, chapter: int = 12):
    monkeypatch.setenv("OUTPUT_BASE", str(tmp_path / "out"))
    monkeypatch.setenv("NOVEL_NAME", "匿名样本作品")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "匿名测试卷")
    monkeypatch.setenv("NOVEL_CHAPTER", str(chapter))
    monkeypatch.setenv("VIDEO_PROVIDER", "volcengine")
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "image")
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "auto")
    monkeypatch.delenv("VIDEO_MEDIA_POLICY_SOURCE", raising=False)
    monkeypatch.setenv("VOLCENGINE_T2V_MODEL", "doubao-seedance-1-0-pro-250528")
    monkeypatch.setenv("VOLCENGINE_I2V_MODEL", "doubao-seedance-1-0-pro-250528")
    monkeypatch.setenv("VOLCENGINE_API_KEY", "test-volc-key")
    monkeypatch.setattr(volcengine_provider, "VOLCENGINE_API_KEY", "test-volc-key")
    monkeypatch.setattr(volcengine_provider.config, "validate", lambda: True)
    monkeypatch.setattr(agent_plan_provider, "AGENT_PLAN_API_KEY", "test-ap-key")
    monkeypatch.setattr(agent_plan_provider.config, "validate", lambda: True)

    pack = build_anonymous_story_pack("compact", chapter=chapter)
    ch_dir = tmp_path / "out" / "匿名样本作品" / "part_01_匿名测试卷" / f"chapter_{chapter:03d}"
    installed = install_committed_chapter(ch_dir, pack)
    script = installed["script"]
    work_dir = ch_dir / "vimax_working"
    shots_dir = work_dir / "shots"
    shots_by_idx = {int(s["index"]): s for s in script["shots"]}
    characters = list(script.get("characters") or [])

    # Shot 1: 构图差异大（不应触发 recommended_media_policy）
    d1 = shots_dir / "1"
    _sign_frame(shots_by_idx[1], _draw_textured_frame(d1 / "first_frame.png", variant="base"), "first_frame", characters)
    _sign_frame(shots_by_idx[1], _draw_textured_frame(d1 / "last_frame.png", variant="different"), "last_frame", characters)

    # Shot 2: 首尾帧结构雷同（触发 near_duplicate_ff_lf -> recommended_mode=first_only）
    d2 = shots_dir / "2"
    _sign_frame(shots_by_idx[2], _draw_textured_frame(d2 / "first_frame.png", variant="base"), "first_frame", characters)
    _sign_frame(shots_by_idx[2], _draw_textured_frame(d2 / "last_frame.png", variant="near_dup"), "last_frame", characters)

    qa = build_image_product_quality(script, work_dir, only_indices={1, 2}, require_keyframes=False)
    (ch_dir / "step02a_quality.json").write_text(
        json.dumps(qa, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return ch_dir, work_dir, shots_dir, script, qa


# ---------------------------------------------------------------------------
# C1：Step02a -> Step02b 策略自动承接 + 显式覆盖优先
# ---------------------------------------------------------------------------
def test_c1_step02a_records_recommendation_and_step02b_auto_adopts(tmp_path, monkeypatch):
    ch_dir, work_dir, shots_dir, script, qa = _setup_c1_chapter(tmp_path, monkeypatch, chapter=12)

    assert qa["status"] == "PASS"
    assert "recommended_media_policy" not in qa["outputs"]["1"]
    assert qa["outputs"]["2"]["recommended_media_policy"] == "first_only"
    assert qa["outputs"]["2"]["reason"]

    # build_plan 在 VIDEO_MEDIA_POLICY=auto 且未指定 policy_source 时自动从 step02a_quality.json 继承
    plan = step02b_main.build_plan(
        script,
        shots_dir,
        only_indices={1, 2},
        chapter=12,
        provider="volcengine",
        model_id="doubao-seedance-1-0-pro-250528",
        scope={"chapter": 12, "book_index": 1, "book_name": "匿名测试卷"},
    )
    by_idx = {int(s["shot_index"]): s for s in plan["shots"]}
    assert by_idx[1]["media_policy"] == "auto"
    assert by_idx[1]["media_policy_source"] == "env"
    assert by_idx[2]["media_policy"] == "first_only"
    assert by_idx[2]["media_policy_source"] == "step02a_precheck_recommended"
    assert by_idx[2]["media_policy_reason"]
    assert [r["role"] for r in _ready_request(by_idx[1], 1)["references"]] == [
        "first_frame", "last_frame"]
    assert [r["role"] for r in _ready_request(by_idx[2], 2)["references"]] == [
        "first_frame"]

    # 真实单命令候选执行路径：验证提交材料与 prepared.source["media_policy_source"]
    monkeypatch.setenv("VIDEO_QC_ENABLED", "0")
    monkeypatch.setattr(submit_poll, "INITIAL_POLL_DELAY", 0.0)
    monkeypatch.setattr(submit_poll, "POLL_BASE_INTERVAL", 0.01)
    recorded: dict[int, dict] = {}
    good_mp4 = make_test_mp4(tmp_path / "good_c1.mp4", 5.0)

    class _CapturingSvc(volcengine_provider.VolcengineVideoService):
        def create_prepared_task(self, prepared, context=None):
            idx = int((prepared.source or {}).get("shot_index") or 0)
            recorded[idx] = {
                "media_mode": prepared.media_mode,
                "media_policy": (prepared.source or {}).get("media_policy"),
                "media_policy_source": (prepared.source or {}).get("media_policy_source"),
                "roles": [m.role for m in prepared.materials],
            }
            return f"task_c1_{idx}"

        def restore_task_binding(self, task_id, binding):
            return True

    class _Adapter:
        def __init__(self):
            self._svc = _CapturingSvc()
            self.service = self._svc

        def get_key_index(self):
            return 0

        def get_task_binding(self, task_id):
            return {"status": "ok", "key_slot": 0, "provider": "volcengine"}

        async def fetch_result(self, req, task_id):
            out = Path(req.candidate_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(good_mp4.read_bytes())
            return VideoGenerationResult(clip_index=req.clip_index, success=True, save_path=str(out))

    monkeypatch.setattr(step02b_main, "VideoGeneratorAiVideoAdapter", _Adapter)

    cand_root = ch_dir / "_enhancement" / "exp_c1" / "video"
    opts = cli.parse_args(["--chapter", "12", "--shots", "1,2", "--candidate-root", str(cand_root)])
    with pytest.raises(SystemExit) as exc_info:
        step02b_main.main(opts)
    assert exc_info.value.code == 0
    assert recorded[1]["media_policy"] == "auto"
    assert recorded[1]["media_policy_source"] == "env"
    assert recorded[1]["roles"] == ["first_frame", "last_frame"]
    assert recorded[2]["media_policy"] == "first_only"
    assert recorded[2]["media_policy_source"] == "step02a_precheck_recommended"
    assert recorded[2]["media_mode"] == "first"
    assert recorded[2]["roles"] == ["first_frame"]


def test_c1_explicit_override_and_verify_policies_win(tmp_path, monkeypatch):
    _ch_dir, work_dir, shots_dir, script, qa = _setup_c1_chapter(tmp_path, monkeypatch, chapter=13)

    # 1) 显式 --verify-policies 覆盖（shot 2 被人工指定回 auto）：不采纳 precheck 建议
    p1 = build_image_product_quality(script, work_dir, only_indices={1}, require_keyframes=False)
    p2 = build_image_product_quality(script, work_dir, only_indices={2}, require_keyframes=False)
    merged = merge_acceptances({1: p1, 2: p2}, {1: "auto", 2: "auto"}, script)
    assert merged["outputs"]["2"]["recommended_media_policy"] == "first_only"
    pol_env, src_env = resolve_shot_media_policy_detail(2, qa_report=merged, policy_source="env")
    assert (pol_env, src_env) == ("auto", "env")
    pol_s2a, src_s2a = resolve_shot_media_policy_detail(2, qa_report=merged, policy_source="step02a")
    assert (pol_s2a, src_s2a) == ("auto", "step02a")

    # 2) 显式手工 VIDEO_MEDIA_POLICY=first_last：优先生效，不被 precheck 推荐覆盖
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")
    pol_manual, src_manual = resolve_shot_media_policy_detail(2, qa_report=qa, policy_source="env")
    assert (pol_manual, src_manual) == ("first_last", "env")
    plan_manual = step02b_main.build_plan(
        script,
        shots_dir,
        only_indices={2},
        chapter=13,
        provider="volcengine",
        model_id="doubao-seedance-1-0-pro-250528",
        scope={"chapter": 13, "book_index": 1, "book_name": "匿名测试卷"},
    )
    assert plan_manual["shots"][0]["media_policy"] == "first_last"
    assert plan_manual["shots"][0]["media_policy_source"] == "env"


# ---------------------------------------------------------------------------
# C2：video_qc contact sheet 非真人画风防漂移与道具消失必查维度
# ---------------------------------------------------------------------------
def test_c2_contact_sheet_prompt_checks_style_drift_and_prop_drop_outside_gufeng(monkeypatch):
    shot = {"main_subject": "角色甲", "frame_layouts": {}}
    chars = [{"id": "角色甲"}]

    monkeypatch.setenv("VIDEO_STYLE", "anime")
    anime_prompt = build_contact_sheet_prompt(shot, chars, has_first_ref=True, has_last_ref=True)
    assert "中后段非真人画风写实化漂移" in anime_prompt
    assert "手持/核心交互道具突兀消失" in anime_prompt
    assert "忽略画风差异" not in anime_prompt

    monkeypatch.setenv("VIDEO_STYLE", "ink_painting")
    ink_prompt = build_contact_sheet_prompt(shot, chars, has_first_ref=True, has_last_ref=True)
    assert "中后段非真人画风写实化漂移" in ink_prompt
    assert "手持/核心交互道具突兀消失" in ink_prompt

    # 验证 4 项严格 JSON 解析仍完全兼容
    parsed = parse_contact_sheet_verdict(json.dumps({
        "first_last_continuity": {"pass": False, "reason": "T=85% 转成写实照片质感"},
        "subject_presence": {"pass": True, "reason": ""},
        "prop_vehicle_morph": {"pass": False, "reason": "手持长器在中段突兀消失"},
        "text_watermark": {"pass": True, "reason": ""},
    }, ensure_ascii=False))
    assert parsed["first_last_continuity"]["pass"] is False
    assert parsed["prop_vehicle_morph"]["pass"] is False

    # gufeng 保持原口径，不注入非真人画风写实漂移维度
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    gufeng_prompt = build_contact_sheet_prompt(shot, chars, has_first_ref=True, has_last_ref=True)
    assert "忽略画风差异" in gufeng_prompt
    assert "中后段非真人画风写实化漂移" not in gufeng_prompt
    assert "手持/核心交互道具突兀消失" not in gufeng_prompt


# ---------------------------------------------------------------------------
# C3：commit 记录 prior_handoff_revision + 前章重跑触发 stale_prior_handoff
# ---------------------------------------------------------------------------
def _make_chapter_script(chapter_idx: int, *, actor: str = "角色乙", prop: str = "旧物", location: str = "岸边") -> dict:
    shot = {
        "index": 1,
        "duration_sec": 5.0,
        "duration": 5.0,
        "prompt": "[中景] %s 在%s站立，随后转身。" % (actor, location),
        "ff_desc": "%s 立于%s" % (actor, location),
        "lf_desc": "%s 在%s转身" % (actor, location),
        "motion_desc": "0-2秒：%s停步；2-5秒：缓缓转身" % actor,
        "narration_segment": "",
        "subtitle": "",
        "main_subject": actor,
        "scene": location,
        "location": location,
        "keyframes": [{"desc": "过程画面", "stage": "mid", "t_sec": 2.5}],
        "frame_layouts": {
            "ff": [{"name": actor, "on_screen": True, "position": "画中",
                    "pose": "站立", "gaze_target": "画前", "props": [prop]}],
            "lf": [{"name": actor, "on_screen": True, "position": "画中",
                    "pose": "站立", "gaze_target": "画左", "props": [prop]}],
            "kfs": [[{"name": actor, "on_screen": True, "position": "画中",
                      "pose": "站立", "gaze_target": "画右", "props": [prop]}]],
        },
    }
    return {
        "title": "匿名第%d章" % chapter_idx,
        "book_index": 1,
        "book_name": "匿名测试卷",
        "chapter_index": chapter_idx,
        "total_duration": 5.0,
        "hook": None,
        "shots": [shot],
        "characters": [{"id": actor, "name": actor}],
        "chapter_outline": {"narration_lines": []},
    }


def _commit_one_chapter(ch_dir: Path, script: dict, *, monkeypatch, chapter_idx: int) -> tuple[dict, dict]:
    import step01_script_gen.audit as audit_mod
    import step01_script_gen.main as m
    from step01_script_gen.quality_issues import RULE_VERSION

    ch_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "匿名测试卷")
    monkeypatch.setenv("NOVEL_CHAPTER", str(chapter_idx))
    monkeypatch.setattr(m, "NOVEL_CHAPTER", chapter_idx)
    monkeypatch.setattr(m, "CHAPTER_DIR", ch_dir)
    monkeypatch.setattr(m, "OUTPUT_FILE", ch_dir / "script_result.json")
    monkeypatch.setattr(m, "SCRIPT_FILE", ch_dir / "script_result.json")
    monkeypatch.setattr(m, "collect_structured_issues", lambda *a, **k: ([], False, RULE_VERSION))
    monkeypatch.setattr(m, "_repair_shot_warnings", lambda s, nt, **kw: s)
    monkeypatch.setattr(m, "_snapshot_run_artifacts", lambda s=None: None)

    def _fake_audit_call(*a, **k):
        res = audit_mod.AuditResult("ok", [], "")
        res.issues = []
        res.raw_text = ""
        return res

    monkeypatch.setattr(audit_mod, "run_same_model_audit_with_status", _fake_audit_call)
    committed, summary = step01_commit._commit_step01_outputs(script, "匿名正文。")
    assert summary["status"] == "COMMITTED", summary
    manifest = json.loads((ch_dir / "step01_commit.json").read_text(encoding="utf-8"))
    return committed, manifest


def test_c3_commit_records_prior_handoff_revision_and_detects_stale(tmp_path, monkeypatch):
    import step01_script_gen.main as m

    part_dir = tmp_path / "out" / "匿名样本作品" / "part_01_匿名测试卷"
    monkeypatch.setenv("OUTPUT_BASE", str(tmp_path / "out"))
    monkeypatch.setenv("NOVEL_NAME", "匿名样本作品")
    ch1_dir = part_dir / "chapter_001"
    ch2_dir = part_dir / "chapter_002"

    # 1) 提交第 1 章（首章无前章交接，不写 prior_handoff_revision）
    s1_v1 = _make_chapter_script(1, actor="角色乙", prop="玉简", location="岸边")
    committed_1_v1, man_1_v1 = _commit_one_chapter(ch1_dir, s1_v1, monkeypatch=monkeypatch, chapter_idx=1)
    assert not man_1_v1.get("prior_handoff_revision")
    rev_1_v1 = committed_1_v1["script_revision"]

    # 2) 提交第 2 章：消费第 1 章 chapter_handoff_state.json，在 step01_commit.json 记录 prior_handoff_revision
    s2 = _make_chapter_script(2, actor="角色乙", prop="玉简", location="岸边")
    committed_2, man_2 = _commit_one_chapter(ch2_dir, s2, monkeypatch=monkeypatch, chapter_idx=2)
    assert man_2.get("prior_handoff_revision") == rev_1_v1

    # 前章未变更时，门禁/陈旧比对/预检均无 stale_prior_handoff 告警
    assert check_stale_prior_handoff(ch2_dir) is None
    gate_clean = step01_scoring._build_step01_quality_gate(committed_2, "匿名正文。")
    assert not any(i.get("code") == "stale_prior_handoff" for i in gate_clean.get("advisory") or [])

    # 3) 第 1 章重跑并更新 chapter_handoff_state.json（script_revision 变为新值）
    s1_v2 = _make_chapter_script(1, actor="角色乙", prop="铁牌", location="岸边")
    committed_1_v2, _ = _commit_one_chapter(ch1_dir, s1_v2, monkeypatch=monkeypatch, chapter_idx=1)
    rev_1_v2 = committed_1_v2["script_revision"]
    assert rev_1_v2 != rev_1_v1

    # 重新把第 2 章指向 CHAPTER_DIR 做门禁/预检比对
    monkeypatch.setattr(m, "CHAPTER_DIR", ch2_dir)
    monkeypatch.setenv("NOVEL_CHAPTER", "2")
    stale = check_stale_prior_handoff(ch2_dir)
    assert stale is not None and stale["code"] == "stale_prior_handoff"
    assert stale["prior_handoff_revision"] == rev_1_v1
    assert stale["latest_prior_handoff_revision"] == rev_1_v2

    # Step01 质量门（_build_step01_quality_gate）显式产出 advisory 级别 stale_prior_handoff
    gate_stale = step01_scoring._build_step01_quality_gate(committed_2, "匿名正文。")
    stale_adv = [i for i in gate_stale.get("advisory") or [] if i.get("code") == "stale_prior_handoff"]
    assert stale_adv
    assert rev_1_v1 in stale_adv[0]["message"] and rev_1_v2 in stale_adv[0]["message"]

    # step02b build_plan 预检显式告警并写入 warnings
    monkeypatch.setenv("VIDEO_PROVIDER", "volcengine")
    monkeypatch.setenv("VIDEO_REFERENCE_MODE", "text")
    monkeypatch.setenv("VOLCENGINE_T2V_MODEL", "doubao-seedance-1-0-pro-250528")
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        plan = step02b_main.build_plan(
            committed_2,
            ch2_dir / "vimax_working" / "shots",
            only_indices={1},
            chapter=2,
            provider="volcengine",
            model_id="doubao-seedance-1-0-pro-250528",
            scope={"chapter": 2, "book_index": 1, "book_name": "匿名测试卷"},
        )
    assert any(w.get("code") == "stale_prior_handoff" for w in plan.get("warnings") or [])
    assert any("stale_prior_handoff" in str(w.message) for w in rec)


def test_phase_c_files_content_agnostic():
    rel = "tests/integration/test_phase_c_handoff_closure.py"
    assert_clean((_PROJECT_ROOT / rel).read_text(encoding="utf-8"), rel)

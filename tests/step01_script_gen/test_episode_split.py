# -*- coding: utf-8 -*-
"""Stage 2 离线单元测试：事件边界动态分集、交接链与入口编排（匿名夹具、零真实请求）."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _text_gen.models import TextGenerationResult
from shared import config as shared_config
from shared import paths as shared_paths
from shared import run_scope
from shared.json_io import atomic_dump_json
from shared.quality_gate import build_step01_commit_manifest, write_step01_commit_manifest
from shared.speech_execution import write_plan_deliveries
from step01_script_gen import chapter_handoff as ch_handoff
from step01_script_gen import episode_split as es
from step01_script_gen import lightweight_plan as lw
from step01_script_gen.outline import plan_acceptance_problems
from step01_script_gen.timecode import _estimate_duration


def _make_outline_from_events(
    events_spec: list[tuple[str, list[tuple[str, str, str, str, str]]]],
    *,
    characters: list[str] | None = None,
    mode: str = "legacy_audio",
) -> tuple[str, dict]:
    """Build `(novel_text, compiled_plan)` deterministically via real `lightweight_plan.build_plan`."""
    novel_parts: list[str] = []
    answer_events: list[dict] = []
    facts: list[dict] = []

    for e_idx, (summary, beat_specs) in enumerate(events_spec, 1):
        beats: list[dict] = []
        for b_idx, (source_txt, beat_txt, v_kind, v_text, speaker) in enumerate(beat_specs, 1):
            if source_txt and source_txt not in novel_parts:
                novel_parts.append(source_txt)
            beats.append({
                "text": beat_txt,
                "purpose": f"推进{summary}",
                "source": source_txt,
                "voice_kind": v_kind,
                "voice_text": v_text,
                "speaker": speaker,
            })
            if b_idx == 1:
                ev_str = v_text if v_kind in ("dialogue", "narration") and v_text else source_txt
                facts.append({
                    "claim": f"{summary}的关键事实{e_idx}",
                    "evidence": ev_str,
                    "event": e_idx,
                    "beat": b_idx,
                    "carrier": "voice" if v_kind in ("dialogue", "narration") else "visual",
                })
        answer_events.append({"summary": summary, "beats": beats})

    novel_text = "\n".join(novel_parts)
    answer = {
        "characters": list(characters or ["甲", "乙"]),
        "emotional_arc": "平静→紧张→落定",
        "climax": events_spec[-1][0] if events_spec else "高潮事件",
        "end_hook": "余波未平",
        "omittable": [],
        "events": answer_events,
        "facts": facts,
    }
    plan, probs = lw.build_plan(answer, novel_text)
    assert plan is not None, f"构建基础轻量计划失败: {probs}"
    return novel_text, plan


def _long_sentence_block(prefix: str, repeat: int = 8) -> str:
    """生成带合法句号切分点的长对白文本."""
    unit = f"{prefix}需要仔细查明前后经过，不可遗漏任何细节。"
    return "".join(unit for _ in range(repeat))


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    snapshot = dict(os.environ)
    monkeypatch.setenv("OUTPUT_BASE", str(tmp_path / "output"))
    monkeypatch.setenv("NOVEL_NAME", "匿名测试作品")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "第一卷")
    monkeypatch.setenv("NOVEL_CHAPTER", "1")
    # 分集配置与路径键一律清空：断言默认/派生语义，不能被开发机 .env / shell 漂移影响。
    for key in ("EPISODE_DIR", "STEP01_EPISODE", "STEP01_PRIOR_EPISODE_DIR",
                "EPISODE_SPLIT_ENABLED", "EPISODE_MIN_SEC",
                "EPISODE_TARGET_COMFORT_SEC", "EPISODE_HARD_MAX_SEC",
                "EPISODE_MAX_COUNT"):
        monkeypatch.delenv(key, raising=False)
    try:
        yield tmp_path
    finally:
        for key in list(os.environ):
            if key not in snapshot:
                os.environ.pop(key, None)
        for key, val in snapshot.items():
            os.environ[key] = val


def test_episode_split_default_off_and_settings(isolated_env, monkeypatch):
    assert shared_config.episode_split_enabled() is False
    cfg = shared_config.episode_split_settings()
    defaults = shared_config.episode_band_defaults(
        shared_config.DURATION_MIN_SEC, shared_config.DURATION_MAX_SEC)
    assert cfg["enabled"] is False
    # WP3-4c 单源：未配置 EPISODE_* 时全部由 DURATION_* 派生，不再写死 150/180/60。
    assert cfg["min_sec"] == defaults["min_sec"] == shared_config.DURATION_MIN_SEC
    assert cfg["hard_max_sec"] == defaults["hard_max_sec"] == shared_config.DURATION_MAX_SEC
    assert cfg["target_comfort_sec"] == defaults["target_comfort_sec"]
    assert cfg["target_comfort_sec"] <= cfg["hard_max_sec"]
    assert cfg["min_sec"] <= cfg["target_comfort_sec"] <= cfg["hard_max_sec"]
    assert cfg["max_count"] == 4

    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    cfg_on = shared_config.episode_split_settings()
    assert cfg_on["enabled"] is True


def test_compute_episode_duration_bounds_reuses_duration_contract(isolated_env):
    """子进程时长带 = 同一份 DURATION_* 合同（不再把 EPISODE_HARD_MAX_SEC 当新上限）."""
    bounds = es.compute_episode_duration_bounds()
    assert bounds["DURATION_MIN_SEC"] == int(shared_config.DURATION_MIN_SEC)
    assert bounds["DURATION_TARGET_MIN_SEC"] == int(shared_config.DURATION_TARGET_MIN_SEC)
    assert bounds["DURATION_TARGET_MAX_SEC"] == int(shared_config.DURATION_TARGET_MAX_SEC)
    assert bounds["DURATION_MAX_SEC"] == int(shared_config.DURATION_MAX_SEC)
    assert bounds["DURATION_MIN_SEC"] <= bounds["DURATION_TARGET_MIN_SEC"]
    assert bounds["DURATION_TARGET_MIN_SEC"] <= bounds["DURATION_TARGET_MAX_SEC"]
    assert bounds["DURATION_TARGET_MAX_SEC"] <= bounds["DURATION_MAX_SEC"]


def test_compute_episode_duration_bounds_caps_at_duration_max(isolated_env, monkeypatch):
    """现场 DURATION_MAX_SEC=170 时动态分集上限收敛到 170（旧实现无脑注入 EPISODE_HARD_MAX_SEC）."""
    monkeypatch.setattr(shared_config, "DURATION_MAX_SEC", 170.0)
    bounds = es.compute_episode_duration_bounds()
    assert bounds["DURATION_MAX_SEC"] <= 170
    assert bounds["DURATION_MAX_SEC"] == 170


def test_compute_episode_duration_bounds_rejects_band_outside_contract(
        isolated_env, monkeypatch):
    """非法组合显式 ValueError（不静默夹取），并点名越界配置键."""
    monkeypatch.setattr(shared_config, "DURATION_MAX_SEC", 170.0)
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "180")
    with pytest.raises(ValueError, match="EPISODE_HARD_MAX_SEC"):
        es.compute_episode_duration_bounds()

    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "170")
    monkeypatch.setenv("EPISODE_MIN_SEC", "30")           # < DURATION_MIN_SEC=60
    with pytest.raises(ValueError, match="EPISODE_MIN_SEC"):
        es.compute_episode_duration_bounds()

    monkeypatch.setenv("EPISODE_MIN_SEC", "60")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "200")  # > 硬上限 170
    with pytest.raises(ValueError, match="EPISODE_TARGET_COMFORT_SEC"):
        es.compute_episode_duration_bounds()


def test_compute_episode_duration_bounds_subprocess_uses_env_duration_contract(tmp_path):
    """真实 import 链：DURATION_MAX_SEC=170 时子进程带收敛 60–170 / 85–110（不漂移）."""
    code = (
        "import dotenv\n"
        "dotenv.load_dotenv = lambda *args, **kwargs: None\n"
        "import json\n"
        "from step01_script_gen.episode_split import compute_episode_duration_bounds\n"
        "print(json.dumps(compute_episode_duration_bounds(), sort_keys=True))\n"
    )
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("EPISODE_", "DURATION_"))}
    env.update({
        "DURATION_MIN_SEC": "60",
        "DURATION_MAX_SEC": "170",
        "DURATION_TARGET_MIN_SEC": "85",
        "DURATION_TARGET_MAX_SEC": "110",
        "VOICE_ADAPTATION_ENABLED": "0",
        "HOOK_ENABLED": "0",
        "OUTPUT_BASE": str(tmp_path / "out"),
        "NOVEL_NAME": "匿名测试作品",
        "BOOK_NAME": "第一卷",
        "BOOK_INDEX": "1",
        "NOVEL_CHAPTER": "1",
        "PYTHONIOENCODING": "utf-8",
    })
    repo = Path(__file__).resolve().parents[2]
    proc = subprocess.run([sys.executable, "-c", code], cwd=str(repo), env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    assert proc.returncode == 0, proc.stderr[-2000:]
    bounds = json.loads(proc.stdout.strip().splitlines()[-1])
    assert bounds == {
        "DURATION_MIN_SEC": 60,
        "DURATION_TARGET_MIN_SEC": 85,
        "DURATION_TARGET_MAX_SEC": 110,
        "DURATION_MAX_SEC": 170,
    }


def test_run_scope_episode_and_compat_paths(isolated_env):
    run_scope.apply_scope(2, 1, "第一卷", episode=3)
    assert shared_paths.base_chapter_dir(2, 1) == (
        isolated_env / "output" / "匿名测试作品" / "part_01_第一卷" / "chapter_002"
    )
    assert shared_paths.chapter_dir(2, 1) == (
        isolated_env / "output" / "匿名测试作品" / "part_01_第一卷" / "chapter_002" / "ep_03"
    )
    assert shared_paths.episode_plan_file(2, 1) == (
        isolated_env / "output" / "匿名测试作品" / "part_01_第一卷" / "chapter_002" / "episode_plan.json"
    )
    assert shared_paths.episode_compat_root(3, chapter=2, book=1) == (
        isolated_env / "output" / "_work" / "episodes" / "匿名测试作品" / "part_01_第一卷" / "chapter_002" / "ep_03"
    )


def test_plan_episodes_short_chapter_returns_n1():
    novel, plan = _make_outline_from_events([
        ("石桥问话", [
            ("清晨甲走到石桥边，看见乙正在收拾货担。", "甲走到石桥边看见乙收拾货担", "none", "", ""),
            ("乙抬头说道：“这些货天黑前必须送出城外。”", "乙抬头说话交代时间要求", "dialogue",
             "这些货天黑前必须送出城外。", "乙"),
        ]),
        ("城门启程", [
            ("甲点头答应，两人推车朝城门口走去。", "甲答应后两人推车去城门", "dialogue",
             "我这就陪你一并去城门。", "甲")
            if False else
            ("甲拿起木牌说：“我带你从北门出去。”", "甲拿起木牌带路", "dialogue",
             "我带你从北门出去。", "甲"),
        ]),
    ])
    ep_plan = es.plan_episodes(novel, plan, comfort_sec=150.0, hard_max_sec=180.0, min_sec=60.0)
    assert ep_plan["schema"] == es.SCHEMA_EPISODE_PLAN
    assert ep_plan["episode_count"] == 1
    assert ep_plan["split_reason"] == "within_comfort_budget"
    assert ep_plan["total_est_sec"] <= 150.0


def test_plan_episodes_event_boundary_packing_preserves_intact_events():
    # 构造 6 个事件：每个事件 ~30s，整章 ~180s > 150s -> 按默认 150/180/60 阈值沿事件边界拆成 2 集。
    events_spec = []
    for idx in range(1, 7):
        s1 = f"第{idx}段第一幕：甲站在门廊前仔细查验名册，轻声说出接下来的具体安排和分工明细。"
        d1 = f"第{idx}步先把前院守住，随后再逐一核对第{idx}卷名册上的全部记录不可马虎。"
        s2 = f"甲嘱咐乙：“{d1}”"
        d2 = f"我已经把第{idx}号箱的通行凭证按顺序收好，随时可以动身前往东门渡口等候。"
        s3 = f"乙点头回应：“{d2}”"
        d3 = f"记住在正午钟声敲响之前不要打开第{idx}号东侧木箱，免得引来门外行人留意。"
        s4 = f"甲压低声音补了一句：“{d3}”"
        events_spec.append((
            f"事件{idx}：核对步骤{idx}",
            [
                (s1, f"甲查验第{idx}段名册", "none", "", ""),
                (s2, f"甲交代第{idx}步分工", "dialogue", d1, "甲"),
                (s3, f"乙回应第{idx}步准备就绪", "dialogue", d2, "乙"),
                (s4, f"甲叮嘱第{idx}步保密事项", "dialogue", d3, "甲"),
            ],
        ))

    novel, plan = _make_outline_from_events(events_spec)
    ep_plan = es.plan_episodes(novel, plan, comfort_sec=150.0, hard_max_sec=180.0, min_sec=60.0, max_count=4)
    assert ep_plan["episode_count"] >= 2
    assert ep_plan["split_reason"] == "event_boundary_bin_pack"

    # 每个事件完整归属单一集（绝不在事件内部撕裂），且确定性幂等
    seen_event_indices: list[int] = []
    for ep in ep_plan["episodes"]:
        assert ep["split_inside_event"] is False
        assert ep["est_sec"] <= 180.0
        seen_event_indices.extend(ep["event_indices"])
    assert seen_event_indices == [0, 1, 2, 3, 4, 5]
    assert es.plan_episodes(novel, plan, comfort_sec=150.0, hard_max_sec=180.0, min_sec=60.0) == ep_plan

    # 每集 sub_plan 均可经 plan_from_view 同源重投影且过轻量验收
    for ep in ep_plan["episodes"]:
        sub = es.build_episode_subplan(plan, ep, novel, episode_count=ep_plan["episode_count"])
        assert plan_acceptance_problems(sub, novel, budget_max=180.0) == []


def test_plan_episodes_merges_short_trailing_tail():
    # 前两事件 ~110s，第三事件很短 ~25s (< min_sec=60s)，合计 ~135s-165s：
    # 设置 comfort=115, min=60, hard_max=180 触发分集后再因尾段 <60s 回并与前集均衡
    d1_long = "甲沿着青石台阶仔细察看第一处暗门锁扣，把每道刻痕的位置和深浅记在袖中名册。"
    d2_long = "乙守在东侧木窗下方认真核对每件器具的数量，确认无误之后再用油纸包严。"
    d3_long = "甲回到前堂吩咐两名护卫把守正门通道，在交接凭证未到之前一律不准放行。"
    d4_long = "乙端起灯台照亮书案角落的旧印记，细细辨认上面残留的日期与署名编号。"
    d_short = "门开了。"
    novel, plan = _make_outline_from_events([
        ("长段一", [
            (f"甲说道：“{d1_long}”", "甲交代查探", "dialogue", d1_long, "甲"),
            (f"乙回答：“{d2_long}”", "乙复述要求", "dialogue", d2_long, "乙"),
        ]),
        ("长段二", [
            (f"甲又道：“{d3_long}”", "甲补充指令", "dialogue", d3_long, "甲"),
            (f"乙点头道：“{d4_long}”", "乙再次确认", "dialogue", d4_long, "乙"),
        ]),
        ("极短尾段", [
            (f"丙低声道：“{d_short}”", "丙短句通报", "dialogue", d_short, "丙"),
        ]),
    ], characters=["甲", "乙", "丙"])

    ep_plan = es.plan_episodes(novel, plan, comfort_sec=30.0, hard_max_sec=80.0, min_sec=20.0)
    assert ep_plan["episode_count"] >= 2
    assert all(ep["est_sec"] >= 20.0 for ep in ep_plan["episodes"])
    assert all(ep["est_sec"] <= 80.0 for ep in ep_plan["episodes"])


def test_plan_episodes_giant_single_event_splits_with_legal_split():
    # 单个巨大事件 > 180s，内部含多条超长合法断句对白，只能在事件内部按节拍与句末拆开
    long_line_a = _long_sentence_block("前庭路线", repeat=7)
    long_line_b = _long_sentence_block("后巷接应", repeat=7)
    novel, plan = _make_outline_from_events([
        ("单事件超长交代", [
            (f"甲详细交代道：“{long_line_a}”", "甲详细交代前庭路线", "dialogue", long_line_a, "甲"),
            (f"乙接着回应道：“{long_line_b}”", "乙详细交代后巷接应", "dialogue", long_line_b, "乙"),
        ]),
    ])
    assert _estimate_duration(long_line_a) + _estimate_duration(long_line_b) > 70.0
    ep_plan = es.plan_episodes(
        novel, plan,
        comfort_sec=50.0, hard_max_sec=65.0, min_sec=20.0, max_count=4,
    )
    assert ep_plan["episode_count"] >= 2
    assert any(ep["split_inside_event"] for ep in ep_plan["episodes"])
    for ep in ep_plan["episodes"]:
        assert ep["est_sec"] <= 65.0
        sub = es.build_episode_subplan(plan, ep, novel, episode_count=ep_plan["episode_count"])
        assert plan_acceptance_problems(sub, novel, budget_max=65.0) == []


def test_build_episode_subplan_preserves_speech_deliveries():
    d1 = "天黑之前必须把城西码头的货船与全部木箱一起推到下游浅滩妥善藏好。"
    d2 = "我已经安排两名熟悉水性的船手在下游芦苇湾里整夜等候接应各位。"
    novel, plan = _make_outline_from_events([
        ("码头调度", [(f"甲说道：“{d1}”", "甲下令", "dialogue", d1, "甲")]),
        ("下游回复", [(f"乙答道：“{d2}”", "乙回复", "dialogue", d2, "乙")]),
    ])
    write_plan_deliveries(plan, {"D1": "inner_monologue", "D2": "spoken"})
    ep_plan = es.plan_episodes(novel, plan, comfort_sec=12.0, hard_max_sec=25.0, min_sec=8.0)
    assert ep_plan["episode_count"] == 2
    sub1 = es.build_episode_subplan(plan, ep_plan["episodes"][0], novel, episode_count=2)
    sub2 = es.build_episode_subplan(plan, ep_plan["episodes"][1], novel, episode_count=2)
    assert sub1["speech"]["voices"]["D1"]["voice_delivery"] == "inner_monologue"
    assert sub2["speech"]["voices"]["D1"]["voice_delivery"] == "spoken"


def test_episode_subplan_preserves_inner_role_and_separate_voice_budget():
    from shared.speech_execution import resolve_speech_execution
    from step01_script_gen.plan_feasibility import evaluate_plan

    spoken = "先把门外的木箱搬到干燥的屋里。"
    thought = "我去库房看看还有多少空位。"
    novel, plan = _make_outline_from_events([
        ("交代搬运", [(f"甲说道：“{spoken}”", "甲交代搬运", "dialogue", spoken, "甲")]),
        ("察看库房", [(f"乙心想：“{thought}”", "乙转向库房", "narration", thought, "")]),
    ])
    plan["narration_lines"][0]["voice_role"] = "乙"
    write_plan_deliveries(plan, {"N1": "inner_monologue"})
    spec = es.plan_episodes(novel, plan)
    assert spec["episode_count"] == 1
    sub = es.build_episode_subplan(plan, spec["episodes"][0], novel, episode_count=1)

    rep = evaluate_plan(sub, novel_text=novel)
    assert rep["dialogue_sec"] == pytest.approx(_estimate_duration(spoken), abs=0.0051)
    assert rep["narration_sec"] == pytest.approx(_estimate_duration(thought), abs=0.0051)
    assert rep["lower_bound_sec"] == pytest.approx(rep["dialogue_sec"] + rep["narration_sec"], abs=0.01)
    assert sub["time_budget"].startswith("台词约%.0f秒，旁白约%.0f秒" %
                                        (rep["dialogue_sec"], rep["narration_sec"]))
    assert sub["voice_units"][1]["speaker"] == "乙"
    assert resolve_speech_execution({"chapter_outline": sub, "shots": []})["voices"]["N1"]["speaker"] == "乙"


def test_lightweight_plan_budget_max_isolation(isolated_env):
    class _Svc:
        def __init__(self):
            self.prompts: list[str] = []

        def generate(self, req):
            self.prompts.append(req.user_prompt)
            return TextGenerationResult(success=False, call_id="c1", error="stub")

    novel = "甲走到桥头说道：“快走。”"
    svc = _Svc()
    lw.generate_lightweight_outline_result(novel, service=svc)
    lw.generate_lightweight_outline_result(novel, service=svc, budget_max=720.0)
    assert len(svc.prompts) == 2
    assert "多集拆分规划补充说明" not in svc.prompts[0]
    assert "多集拆分规划补充说明" in svc.prompts[1]


def test_cross_episode_handoff_resolution_and_failfast(isolated_env, monkeypatch):
    part = isolated_env / "output" / "匿名测试作品" / "part_01_第一卷"
    ch1 = part / "chapter_001"
    ch1_ep1 = ch1 / "ep_01"
    ch1_ep2 = ch1 / "ep_02"
    ch2 = part / "chapter_002"
    ch2_ep1 = ch2 / "ep_01"
    ch2_ep2 = ch2 / "ep_02"
    for d in (ch1_ep1, ch1_ep2, ch2_ep1, ch2_ep2):
        d.mkdir(parents=True, exist_ok=True)

    # 第 1 章拆分：episode_plan 记 episode_count=2
    atomic_dump_json(ch1 / "episode_plan.json", {"episode_count": 2}, ensure_ascii=False, indent=2)

    # ep_01 为第 1 章首集 -> 不需要前章交接
    first = ch_handoff.ensure_prior_handoff_ready(ch1_ep1, novel_chapter=1)
    assert first["status"] == "first_chapter"

    # ep_02 缺 ep_01 交接 -> 第 0 秒 fail-fast
    with pytest.raises(ch_handoff.PriorHandoffMissingError) as exc_info:
        ch_handoff.ensure_prior_handoff_ready(ch1_ep2, novel_chapter=1)
    assert exc_info.value.status == "missing"

    # 写入 ep_01 有效交接（带 episode_index=1）
    handoff_ep1 = {
        "schema": ch_handoff.HANDOFF_SCHEMA,
        "chapter_index": 1,
        "episode_index": 1,
        "script_revision": "rev_ep1",
        "ending_time": "黄昏",
        "ending_location": "北门",
    }
    atomic_dump_json(ch1_ep1 / ch_handoff.HANDOFF_FILENAME, handoff_ep1, ensure_ascii=False, indent=2)
    loaded_ep2 = ch_handoff.ensure_prior_handoff_ready(ch1_ep2, novel_chapter=1)
    assert loaded_ep2["status"] == "loaded"
    assert loaded_ep2["handoff"]["script_revision"] == "rev_ep1"

    # 若交接标注的 episode_index 与前集路径不符 -> mismatch fail-fast
    bad_handoff = dict(handoff_ep1, episode_index=99)
    atomic_dump_json(ch1_ep1 / ch_handoff.HANDOFF_FILENAME, bad_handoff, ensure_ascii=False, indent=2)
    with pytest.raises(ch_handoff.PriorHandoffMissingError) as bad_exc:
        ch_handoff.ensure_prior_handoff_ready(ch1_ep2, novel_chapter=1)
    assert bad_exc.value.status == "mismatch"

    # 第 2 章 ep_01 自动追踪已拆分第 1 章的终集 ep_02
    assert ch_handoff.prior_chapter_dir(ch2_ep1) == ch1_ep2
    handoff_ch1_ep2 = dict(handoff_ep1, episode_index=2, script_revision="rev_ch1_ep2")
    atomic_dump_json(ch1_ep2 / ch_handoff.HANDOFF_FILENAME, handoff_ch1_ep2, ensure_ascii=False, indent=2)
    loaded_ch2_ep1 = ch_handoff.ensure_prior_handoff_ready(ch2_ep1, novel_chapter=2)
    assert loaded_ch2_ep1["status"] == "loaded"
    assert loaded_ch2_ep1["handoff"]["script_revision"] == "rev_ch1_ep2"


def test_dispatch_split_episodes_sequential_and_abort_on_block(isolated_env, monkeypatch):
    d1 = "第一场先把所有名册、封条与通行腰牌放到东窗下面仔细核对一遍，确认数字完全一致。"
    d2 = "第二场听到正午钟声敲响之后立刻带领随从沿着北面石阶有序撤离到桥西码头等候。"
    novel, plan = _make_outline_from_events([
        ("事件一", [(f"甲低声道：“{d1}”", "甲放清单", "dialogue", d1, "甲")]),
        ("事件二", [(f"乙压低声音道：“{d2}”", "乙交代撤离", "dialogue", d2, "乙")]),
    ])
    ep_plan = es.plan_episodes(novel, plan, comfort_sec=12.0, hard_max_sec=20.0, min_sec=8.0)
    assert ep_plan["episode_count"] == 2

    novel_file = isolated_env / "anon.txt"
    novel_file.write_text(novel, encoding="utf-8")
    monkeypatch.setenv("BOOK_NAME", "第一卷")
    monkeypatch.setenv("NOVEL_NAME", "匿名测试作品")

    calls: list[dict] = []

    def _fake_run(argv, *, env=None, check=False, **kwargs):
        ep_dir = Path(env["EPISODE_DIR"])
        ep_idx = int(env["STEP01_EPISODE"])
        calls.append({"argv": list(argv), "env": dict(env), "ep_idx": ep_idx})
        manifest = build_step01_commit_manifest(
            run_id=f"r-ep{ep_idx}",
            created_at="2026-12-08T12:00:00",
            revision=f"rev-{ep_idx}",
            rule_source_fingerprint="fp",
            rule_version="v1",
            audit_scope="final_after_deterministic_fixes",
            chapter_dir=ep_dir,
            status="COMMITTED" if ep_idx == 1 else "BLOCK",
            detail="" if ep_idx == 1 else "模拟第2集阻塞",
        )
        write_step01_commit_manifest(ep_dir, manifest)

        class _R:
            returncode = 0 if ep_idx == 1 else 1
        return _R()

    monkeypatch.setattr("subprocess.run", _fake_run)
    ep_plan_path = shared_paths.episode_plan_file(1, 1)
    es.write_episode_plan(ep_plan_path, ep_plan)

    with pytest.raises(RuntimeError, match="第 2/2 集执行失败"):
        es.dispatch_split_episodes(
            ep_plan,
            plan,
            novel,
            ep_plan_path=ep_plan_path,
            chapter=1,
            book=1,
            novel_file=novel_file,
            python_exe=sys.executable,
            presentation_mode="legacy_audio",
        )

    assert len(calls) == 2
    assert calls[0]["env"]["EPISODE_SPLIT_ENABLED"] == "0"
    assert calls[0]["env"].get("STEP01_PRIOR_EPISODE_DIR") is None
    assert calls[1]["env"]["STEP01_PRIOR_EPISODE_DIR"] == str(shared_paths.episode_dir(1, chapter=1, book=1))
    assert (shared_paths.episode_dir(1, chapter=1, book=1) / "episode_subplan.json").is_file()
    assert (shared_paths.episode_dir(2, chapter=1, book=1) / "episode_subplan.json").is_file()


def _v2_split_input(monkeypatch, directory, count=3):
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "65")
    novel, plan = _make_outline_from_events([
        (f"核对第{i}批物资", [
            (f"甲把第{i}批的第{j}个箱子推到门口。", f"甲移动第{i}批第{j}箱", "none", "", "")
            for j in range(20)
        ] + [(f"甲说：“第{i}批核对完毕。”", "甲报告核对结果", "dialogue", f"第{i}批核对完毕。", "甲")])
        for i in range(1, count + 1)
    ])
    write_plan_deliveries(plan, {f"D{i}": "spoken" for i in range(1, count + 1)})
    source = directory / "input.txt"
    source.write_text(novel, encoding="utf-8")
    monkeypatch.setenv("NOVEL_FILE", str(source))
    return dict(identity={"book_index": 1, "book_name": "第一卷", "chapter_index": 1},
                novel_text=novel, chapter_dir=shared_paths.chapter_dir(), plan=plan)


def test_v2_dispatch_budget_stop_resume_and_subplan_identity(isolated_env, monkeypatch):
    from step01_v2 import production, episodes

    args = _v2_split_input(monkeypatch, isolated_env)
    calls = []
    outlines = []

    def planner(novel_text, **kw):
        outlines.append(kw["budget_max"])
        return {"executable": True, "plan": args["plan"]}

    def child(argv, *, env, check):
        i = int(env["STEP01_EPISODE"])
        calls.append((i, int(env["STEP01_V2_MAX_TOTAL_CALLS"])))
        assert env["STEP01_ENGINE"] == "v2" and env["EPISODE_SPLIT_ENABLED"] == "0"
        assert "--episode" in argv
        directory = Path(env["EPISODE_DIR"])
        sub, _ = es.load_episode_subplan(directory, args["novel_text"])
        assert sub["episode_context"]["episode_index"] == i
        ok = len(calls) != 2
        es.write_episode_plan(directory / "step01_commit.json", {
            "status": "COMMITTED" if ok else "BLOCK",
            "run_id": env["STEP01_RUN_ID"],
            "prior_handoff_revision": str(i - 1) if i > 1 else "",
        })
        es.write_episode_plan(episodes.usage_path(directory), {
            "run_id": env["STEP01_RUN_ID"], "counts": dict(production.CallBudget().counts, author=1),
            "outbound_guard": {"logical_calls": {"other": 1}, "http_attempts": {"other": 2},
                               "responses_received": {"other": 1}},
        })
        return subprocess.CompletedProcess(argv, 0 if ok else 1)

    monkeypatch.setattr(lw, "generate_lightweight_outline_result", planner)
    monkeypatch.setattr(subprocess, "run", child)
    monkeypatch.setattr(episodes, "_verified_revision", lambda d, digest: str(ch_handoff.episode_index_of(d)))
    fresh = dict(args, plan=None)
    with pytest.raises(RuntimeError, match="2/3"):
        production.run_v2_chapter_pipeline(**fresh, max_total_calls=5)
    assert calls == [(1, 4), (2, 3)]
    assert not shared_paths.episode_dir(3).exists()
    result = production.run_v2_chapter_pipeline(**fresh, max_total_calls=5)
    assert result["status"] == "COMMITTED"
    assert [r["reused"] for r in result["episodes"]] == [True, False, False]
    assert calls[2:] == [(2, 5), (3, 3)]
    assert result["call_counters"]["total_model_calls"] == 2
    assert result["outbound_guard"]["http_attempts"] == {"other": 4}
    assert production.run_v2_chapter_pipeline(**fresh, max_total_calls=0)["call_counters"]["total_model_calls"] == 0
    assert outlines == [shared_config.DURATION_MAX_SEC * 4]
    assert not (args["chapter_dir"] / "step01_commit.json").exists()
    sub = shared_paths.episode_dir(2) / shared_paths.EPISODE_SUBPLAN_FILENAME
    es.write_episode_plan(sub, es.load_episode_plan(shared_paths.episode_dir(1) / sub.name))
    with pytest.raises(ValueError, match="Conflicting episode"):
        production.run_v2_chapter_pipeline(**fresh)
    assert len(calls) == 4


def test_v2_split_limit_and_missing_episode_fail_before_author(isolated_env, monkeypatch):
    from step01_v2 import production

    args = _v2_split_input(monkeypatch, isolated_env)
    monkeypatch.setenv("EPISODE_MAX_COUNT", "1")
    with pytest.raises(ValueError, match="maximum"):
        production.run_v2_chapter_pipeline(**args, max_total_calls=0)
    assert not shared_paths.episode_plan_file().exists()
    with pytest.raises(ValueError, match="Missing frozen episode"):
        production.run_v2_chapter_pipeline(**dict(args, plan=None, chapter_dir=shared_paths.episode_dir(1)),
                                           max_total_calls=0)


def test_v2_single_and_disabled_keep_chapter_scope(isolated_env, monkeypatch):
    from step01_v2 import production

    args = _v2_split_input(monkeypatch, isolated_env, count=1)
    for flag in ("1", "0"):
        monkeypatch.setenv("EPISODE_SPLIT_ENABLED", flag)
        with pytest.raises(production.CallBudgetExhausted, match="before author"):
            production.run_v2_chapter_pipeline(**args, max_total_calls=0)
        assert not shared_paths.episode_plan_file().exists()
        assert not shared_paths.episode_dir(1).exists()


def test_v2_handoffs_project_only_to_owner_episode(isolated_env, monkeypatch):
    from step01_v2 import episodes, production
    from copy import deepcopy

    args = _v2_split_input(monkeypatch, isolated_env, count=2)
    plan, novel = args["plan"], args["novel_text"]
    start = len(plan["shot_beats"]) // 2 + 1
    goal = {"id": "transfer", "prop_id": "package", "giver_id": "a", "receiver_id": "b",
            "reach": {"giver": {"space_id": "gate", "region_id": "left"},
                      "receiver": {"space_id": "gate", "region_id": "right"}},
            "beat_ref": start, "allow_followup_placement": {
                "beat_ref": start + 1, "location": {"space_id": "gate", "region_id": "left"}}}
    plan["required_handoffs"] = [goal]
    schedule, plans = episodes.prepare_episodes(plan, novel, args["identity"], "")
    assert "required_handoffs" not in plans[0]
    mapped, = plans[1]["required_handoffs"]
    assert mapped["beat_ref"] == 1 and mapped["allow_followup_placement"]["beat_ref"] == 2
    assert goal["beat_ref"] == start
    bundle = production.admit_production_plan(plans[1], novel)
    prompt = production.build_author_user_prompt(identity=args["identity"], novel_text=novel, plan_bundle=bundle)
    assert '"episode_index": 2' in prompt and '"required_handoffs"' in prompt
    altered = deepcopy(plans)
    altered[1]["voice_units"][0]["speaker"] = "乙"
    with pytest.raises(ValueError, match="speech changed"):
        episodes.verify_partition(plan, schedule, altered)
    goal["beat_ref"] = start - 1
    # The original cut still fails placement. A fresh schedule can now move it.
    with pytest.raises(ValueError, match="cross an episode boundary"):
        episodes._place_handoffs(plan, schedule, deepcopy(plans))
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "120")
    recovered, children = episodes.prepare_episodes(plan, novel, args["identity"], "")
    assert recovered["split_reason"] == "event_internal_beat_repack"
    owners = [i for i, child in enumerate(children) if child.get("required_handoffs")]
    owner, = owners
    uids = recovered["episodes"][owner]["beat_uids"]
    local, = children[owner]["required_handoffs"]
    assert uids[local["beat_ref"] - 1] == f"b{start - 1:02d}"
    assert uids[local["allow_followup_placement"]["beat_ref"] - 1] == f"b{start + 1:02d}"
    goal["beat_ref"] = 1
    goal["allow_followup_placement"]["beat_ref"] = len(plan["shot_beats"])
    with pytest.raises(ValueError, match="cross an episode boundary"):
        episodes.prepare_episodes(plan, novel, args["identity"], "")

@pytest.mark.parametrize(("events", "count"), [(4, 4), (6, 6), (7, 7), (8, 7)])
def test_scoped_extended_capacity_uses_first_feasible_count(isolated_env, monkeypatch, events, count):
    from shared import config
    from step01_v2 import episodes

    monkeypatch.setattr(config, "DURATION_MAX_SEC", 170)
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "170")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "150")
    novel, plan = _make_outline_from_events([
        (f"第{i}组记录", [
            (f"甲记录第{i}组第{j}项读数。", f"记录{i}-{j}", "none", "", "")
            for j in range(50)
        ] + [(f"甲说：“第{i}组核对完成。”", "核对完成", "dialogue",
              f"第{i}组核对完成。", "甲")])
        for i in range(1, events + 1)
    ], characters=["甲"])
    baseline = es.plan_episodes(novel, plan)
    assert baseline["bounds"]["max_count"] == 4
    monkeypatch.setenv("EPISODE_MAX_COUNT", "7")
    expanded = es.plan_episodes(novel, plan)
    assert expanded["bounds"]["max_count"] == count
    assert expanded["over_max_count_cap"] is (events > 7)
    if events == 4:
        assert expanded == baseline
    else:
        assert baseline["over_max_count_cap"]
    if events <= 7:
        assert expanded["episode_count"] == events
        assert all(ep["est_sec"] <= 170 for ep in expanded["episodes"])
        assert expanded == es.plan_episodes(novel, plan, max_count=count)
        assert episodes.frozen_schedule_max_count(expanded) == count
        assert expanded["total_voice_sec"] == baseline["total_voice_sec"]
        assert expanded["total_beats"] == baseline["total_beats"]
    monkeypatch.delenv("EPISODE_MAX_COUNT")
    if count > 4:
        with pytest.raises(ValueError, match="configured chapter scope"):
            episodes.frozen_schedule_max_count(expanded)
    else:
        assert episodes.frozen_schedule_max_count(expanded) == 4
    assert es.plan_episodes(novel, plan) == baseline

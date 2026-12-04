# -*- coding: utf-8 -*-
"""M05：画面计划必须成为**实际生成参数的唯一来源**（复核 P2）.

此前 `gen_all_frames` 只做 `validate_plan_identity`，随后仍从原稿 `script` 取 `shot`
交给 `gen_shot_frames`——计划验收通过、发送内容却没有采用计划，属于假贯通。
本用例锁住两条：

1. 计划里的执行参数（`shots[].execution.unit`）被**桩生成器实际收到**；
2. 计划与执行参数/参考摘要不一致时，发送前拒收。
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from pathlib import Path

import pytest

import shared.vimax_bridge as vb
from step02a_frame_gen import main as m
from step02a_frame_gen.execution_plan import (
    build_visual_plan,
    verify_plan_changes,
    verify_plan_coverage,
    verify_plan_execution,
)

FIXTURES = Path(__file__).resolve().parents[1] / "shared" / "fixtures" / "execution_contract"


def _empty_spatial_context() -> dict:
    # S04：合成计划需带与稿件一致的空间快照（此处稿件无 scene_objects）
    from shared.spatial_contract import build_spatial_context
    return build_spatial_context({})


def _family(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _setup(monkeypatch, tmp_path):
    family = _family("temporal_ellipsis")
    script = copy.deepcopy(family["baseline"]["script"])
    script_path = tmp_path / "script_result.json"
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(m, "chapter_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(m, "ImageGeneratorAiVideoAdapter", lambda *a, **k: object())
    # gen_all_frames 内有局部 import，运行时读取源模块属性：必须桩化源模块，
    # 否则会构造真实 volcengine 适配器，依赖 VOLCENGINE_API_KEY（干净检出会失败）。
    import shared.vimax_adapters as _va
    monkeypatch.setattr(_va, "ImageGeneratorAiVideoAdapter", lambda *a, **k: object())
    # 计划只含 ff/lf：固定素材策略为 first_last，不随部署环境的 VIDEO_MEDIA_POLICY 变化
    monkeypatch.setenv("VIDEO_MEDIA_POLICY", "first_last")

    seen: list[dict] = []

    async def _stub(shot, shots_dir, image_adapter, script_mtime, **kwargs):
        seen.append(copy.deepcopy(shot))
        return {"ff_path": None, "lf_path": None, "keyframes_paths": []}

    monkeypatch.setattr(vb, "gen_shot_frames", _stub)
    return family, script, script_path, seen


def test_generation_consumes_the_planned_execution_unit(monkeypatch, tmp_path):
    family, script, script_path, seen = _setup(monkeypatch, tmp_path)
    planned_prompt = "计划改写：船坞全景，阿岚立于船底旁，锤与木屑清晰可见"
    candidate = {"shots": [{"index": 1, "prompt": planned_prompt}]}

    plan = build_visual_plan(script, scope=family["scope"], only_indices={1},
                             candidate=candidate)
    assert plan["shots"][0]["execution"]["unit"]["prompt"] == planned_prompt
    assert verify_plan_execution(plan, characters=script.get("characters") or []) == []
    assert verify_plan_changes(plan, script) == []

    asyncio.run(m.gen_all_frames(script_path, tmp_path / "work",
                                 only_indices={1}, visual_plan=plan,
                                 scope=family["scope"]))

    assert seen, "桩生成器必须被调用"
    assert seen[0]["prompt"] == planned_prompt, "生成侧必须收到计划里的执行参数"
    # 原稿没被计划改写污染
    assert script["shots"][0]["prompt"] != planned_prompt


def test_protected_field_change_is_refused_even_if_plan_is_self_consistent(
        monkeypatch, tmp_path):
    """单元与提示一起改（自洽）也不能绕过上游保护：`ff_desc` 属 Step01 权限."""
    family, script, script_path, seen = _setup(monkeypatch, tmp_path)
    forged = "伪造：把首帧描述也一起改掉"
    plan = build_visual_plan(script, scope=family["scope"], only_indices={1})
    plan["shots"][0]["execution"]["unit"]["ff_desc"] = forged
    # 让计划内部保持自洽：帧提示按改后的单元重算
    from step02a_frame_gen.execution_plan import _frame_prompt
    for frame in plan["shots"][0]["frames"]:
        prompt, _err = _frame_prompt(plan["shots"][0]["execution"]["unit"],
                                     script.get("characters") or [], frame["kind"])
        frame["prompt"] = prompt

    assert verify_plan_execution(plan, characters=script.get("characters") or []) == []
    issues = verify_plan_changes(plan, script)
    # `ff_desc` 属 Step01 语义权限：要么按受保护字段拒、要么按「语义未验证」拒，
    # 两者都是「计划自洽也不能放行」——这里只锁「必须被拒且指向该路径」。
    assert issues, "单元与提示一起改也必须被拒"
    assert {i["path"] for i in issues} == {"shots[0].ff_desc"}, issues
    assert {i["code"] for i in issues} <= {"protected_field_change",
                                           "semantic_change_unverified"}, issues

    with pytest.raises(SystemExit):
        asyncio.run(m.gen_all_frames(script_path, tmp_path / "work",
                                     only_indices={1}, visual_plan=plan,
                                     scope=family["scope"]))
    assert seen == [], "保护字段被改写时不得发起生成"


def test_requested_shot_outside_the_plan_is_refused(monkeypatch, tmp_path):
    """计划只覆盖镜 1，却请求镜 1+2 → 覆盖检查拒收，且零调用（不回退原稿）."""
    family, script, script_path, seen = _setup(monkeypatch, tmp_path)
    plan = build_visual_plan(script, scope=family["scope"], only_indices={1})

    issues = verify_plan_coverage(plan, only_indices={1, 2}, frames=None)
    assert [i["code"] for i in issues] == ["plan_coverage_missing_shot"], issues

    with pytest.raises(SystemExit):
        asyncio.run(m.gen_all_frames(script_path, tmp_path / "work",
                                     only_indices={1, 2}, visual_plan=plan,
                                     scope=family["scope"]))
    assert seen == []


def test_full_run_with_shot_missing_from_plan_is_refused(monkeypatch, tmp_path):
    """全量运行（`only_indices=None`）必须拿完整稿镜头全集比较计划（F1）.

    计划只覆盖镜 1+2，稿件还有镜 3；此前的覆盖检查在 `only_indices=None` 时只
    遍历计划自己的条目，漏镜不报，主入口又把 `only_indices` 收窄为计划镜头，
    于是镜 3 被静默跳过。现在必须在发送前报 `plan_coverage_missing_shot` 且零调用。
    """
    family, script, script_path, seen = _setup(monkeypatch, tmp_path)
    frames = {"ff", "lf"}
    plan = build_visual_plan(script, scope=family["scope"], only_indices={1, 2},
                             frames=frames)

    issues = verify_plan_coverage(plan, only_indices=None, frames=frames, script=script)
    assert [i["code"] for i in issues] == ["plan_coverage_missing_shot"], issues
    assert "镜头 3" in issues[0]["message"], issues

    with pytest.raises(SystemExit):
        asyncio.run(m.gen_all_frames(script_path, tmp_path / "work",
                                     only_indices=None, frames=frames,
                                     visual_plan=plan, scope=family["scope"]))
    assert seen == [], "计划漏镜的全量运行必须零调用拒收"


def test_plan_prompt_drift_is_refused_before_send(monkeypatch, tmp_path):
    family, script, script_path, seen = _setup(monkeypatch, tmp_path)
    plan = build_visual_plan(script, scope=family["scope"], only_indices={1})
    plan["shots"][0]["frames"][0]["prompt"] = "被改过的提示"

    issues = verify_plan_execution(plan, characters=script.get("characters") or [])
    assert [i["code"] for i in issues] == ["plan_prompt_drift"], issues

    with pytest.raises(SystemExit):
        asyncio.run(m.gen_all_frames(script_path, tmp_path / "work",
                                     only_indices={1}, visual_plan=plan,
                                     scope=family["scope"]))
    assert seen == [], "计划与执行参数不一致时不得发起生成"


def test_missing_reference_file_is_reported(tmp_path):
    """参考文件在计划之后消失/被替换 → 发送前就能看见（不依赖真实素材库）."""
    missing = tmp_path / "nope.png"
    plan = {"spatial_context": _empty_spatial_context(), "shots": [{"shot_index": 1,
                       "execution": {"unit": {"index": 1, "ff_desc": "x"}},
                       "frames": [{"frame": "ff", "kind": "ff", "prompt": "",
                                   "references": [{"path": str(missing),
                                                   "sha256": "0" * 64,
                                                   "role": "scene"}]}]}]}
    issues = verify_plan_execution(plan, check_reference_files=True)
    codes = [i["code"] for i in issues]
    assert "plan_reference_missing" in codes, issues


def test_reference_entry_without_path_is_reported(tmp_path):
    """F4：参考条目缺 path 不得静默跳过，必须报 plan_reference_missing."""
    from step02a_frame_gen.execution_plan import _frame_prompt
    unit = {"index": 1, "ff_desc": "x"}
    prompt, _err = _frame_prompt(unit, [], "ff")
    plan = {"spatial_context": _empty_spatial_context(), "shots": [{"shot_index": 1,
                       "execution": {"unit": unit},
                       "frames": [{"frame": "ff", "kind": "ff", "prompt": prompt,
                                   "references": [{"sha256": "0" * 64,
                                                   "role": "scene"}]}]}]}
    issues = verify_plan_execution(plan, check_reference_files=True)
    assert [i["code"] for i in issues] == ["plan_reference_missing"], issues


def test_reference_entry_without_sha_is_reported(tmp_path):
    """F4：参考条目缺 sha256 同样按参考缺失拒收（文件存在也不能跳过）."""
    from step02a_frame_gen.execution_plan import _frame_prompt
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"ref")
    unit = {"index": 1, "ff_desc": "x"}
    prompt, _err = _frame_prompt(unit, [], "ff")
    plan = {"spatial_context": _empty_spatial_context(), "shots": [{"shot_index": 1,
                       "execution": {"unit": unit},
                       "frames": [{"frame": "ff", "kind": "ff", "prompt": prompt,
                                   "references": [{"path": str(ref),
                                                   "role": "scene"}]}]}]}
    issues = verify_plan_execution(plan, check_reference_files=True)
    assert [i["code"] for i in issues] == ["plan_reference_missing"], issues


def test_plan_without_execution_block_is_refused():
    plan = {"spatial_context": _empty_spatial_context(), "shots": [{"shot_index": 1, "frames": []}]}
    issues = verify_plan_execution(plan)
    assert [i["code"] for i in issues] == ["plan_execution_missing"]


@pytest.mark.parametrize("first_exists", [False, True])
def test_tail_only_plan_requires_an_existing_first_frame(monkeypatch, tmp_path, first_exists):
    """Skip generating ff: a missing anchor must block the plan, not defer it."""
    import shared.vimax_adapters as va
    from shared.paths import FIRST_FRAME_FILENAME

    real_generate = vb.gen_shot_frames
    family, script, script_path, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(vb, "gen_shot_frames", real_generate)
    monkeypatch.setenv("STEP02A_USE_CONTINUITY_FRAME", "1")
    monkeypatch.setattr(vb, "_collect_frame_refs_for_shot",
                        lambda *args, **kwargs: {"buckets": [], "omissions": []})
    monkeypatch.setattr(vb, "_precheck_generated_frames", lambda *args, **kwargs: None)
    work_dir = tmp_path / "work"
    monkeypatch.setattr(vb, "shot_work_dir", lambda idx: work_dir / "shots" / str(idx))
    first = vb.shot_work_dir(2) / FIRST_FRAME_FILENAME
    first.parent.mkdir(parents=True)
    if first_exists:
        first.write_bytes(b"cached first frame")

    sent = []

    async def send_last(*args, reference_paths, **kwargs):
        sent.extend(reference_paths)
        return str(first.with_name("last_frame.png"))

    async def no_first(*args, **kwargs):
        pytest.fail("an explicit tail-only request must not generate a first frame")

    monkeypatch.setattr(vb, "_gen_last_frame_async", send_last)
    monkeypatch.setattr(vb, "_gen_first_frame_async", no_first)
    adapter_calls = []

    def offline_adapter():
        adapter_calls.append(True)
        return object()

    monkeypatch.setattr(va, "ImageGeneratorAiVideoAdapter", offline_adapter)
    frames = {"lf"}
    scope = family["scope"]
    plan = build_visual_plan(script, scope=scope, only_indices={2}, frames=frames)
    tail = plan["shots"][0]["frames"][0]
    def run():
        return asyncio.run(m.gen_all_frames(
            script_path, work_dir, only_indices={2}, frames=frames, scope=scope, visual_plan=plan,
        ))

    if first_exists:
        assert plan["status"] == tail["status"] == "planned"
        run()
        assert adapter_calls
        assert sent == [str(first)] == [ref["path"] for ref in tail["references"]]
    else:
        assert plan["status"] == tail["status"] == "blocked"
        assert any(i["code"] == "last_frame_first_frame_missing"
                   for i in plan["checks"]["preflight"])
        assert not any(ref["role"] == "first_frame" for ref in tail["references"])
        with pytest.raises(SystemExit) as rejected:
            run()
        assert rejected.value.code == 2
        assert not adapter_calls
        assert not sent

        # When ff and lf are both requested, the same missing file is a real planned output.
        two_frame_plan = build_visual_plan(script, scope=scope, only_indices={2},
                                           frames={"ff", "lf"})
        assert two_frame_plan["status"] == "planned"
        planned_tail = next(f for f in two_frame_plan["frames"] if f["kind"] == "lf")
        assert planned_tail["pending_materialization"] == [
            {"code": "reference_materialized_at_execution", "path": str(first)}
        ]

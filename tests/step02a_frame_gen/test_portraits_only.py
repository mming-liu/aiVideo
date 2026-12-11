# -*- coding: utf-8 -*-
"""Step02a `--portraits-only`：只建角色肖像，场景/道具/分镜帧零调用；
画风锚图缺失或未锁定必须 fail-closed；锚图找到时 style_anchor_reason 为 ok（零网络）。"""
from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

NOVEL = "测试小说"
VIEWS = ("base", "side", "back", "face")


def _png(path: Path) -> Path:
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), (40, 60, 80)).save(path)
    return path


def _character(name: str, base_dir: Path, *, stamped: bool) -> dict:
    """stamped=True：当前画风已盖章；False：旧图未盖章（legacy_unstamped）。"""
    portraits = {}
    for view in VIEWS:
        entry = {"path": str(_png(base_dir / name / ("%s.png" % view)))}
        if stamped:
            entry.update({"video_style": "gufeng", "asset_contract_version": 2})
        portraits[view] = entry
    char = {"identifier": name, "asset_id": name, "static_features": "青年",
            "dynamic_features": "沉静", "first_chapter": 1, "last_chapter": 1,
            "portraits": portraits}
    if stamped:
        char.update({"video_style": "gufeng", "asset_contract_version": 2})
    return char


def _write_portrait_bank(out_root: Path, *, stamped=("角色甲",),
                         legacy=("角色乙", "角色丙")) -> None:
    bank_dir = out_root / NOVEL / "global" / "characters_bank"
    base = bank_dir
    chars = {}
    for name in stamped:
        chars[name] = _character(name, base, stamped=True)
    for name in legacy:
        chars[name] = _character(name, base, stamped=False)
    bank_dir.mkdir(parents=True, exist_ok=True)
    (bank_dir / "characters_bank.json").write_text(json.dumps(
        {"characters": chars, "meta": {"last_updated_chapter": 1,
                                       "total_characters": len(chars)}},
        ensure_ascii=False), encoding="utf-8")


def _write_anchor(out_root: Path, *, locked: bool = True) -> Path:
    style_dir = out_root / NOVEL / "global" / "style_bank"
    anchor = _png(style_dir / "style_anchor.png")
    (style_dir / "style_bank.json").write_text(json.dumps({
        "style_anchor_chapter": 1,
        "style_anchor_image": str(anchor),
        "is_locked": locked,
        "anchor_kind": "environment",
        "allow_characters": False,
        "video_style": "gufeng",
        "asset_contract_version": 2,
        "meta": {"style_stamp": {"video_style": "gufeng", "asset_contract_version": 2,
                                 "stamped_at": "2026-11-29T22:31:24"}},
    }, ensure_ascii=False), encoding="utf-8")
    return anchor


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    """所有输出根、画风与章节作用域都指向 tmp，不触碰生产 output/。"""
    monkeypatch.setenv("VOLCENGINE_API_KEY", "test-key")  # 干净检出无 .env.keys
    import _image_gen.volcengine_provider as _vp
    monkeypatch.setattr(_vp, "VOLCENGINE_API_KEY", "test-key")
    out = tmp_path / "out"
    monkeypatch.setenv("OUTPUT_BASE", str(out))
    monkeypatch.setenv("NOVEL_NAME", NOVEL)
    monkeypatch.setenv("VIDEO_STYLE", "gufeng")
    monkeypatch.setenv("ASSET_STYLE_STRICT", "1")
    # apply_scope 会写这些键：先 setenv 以便 monkeypatch 在结束时恢复原值。
    monkeypatch.setenv("NOVEL_CHAPTER", "1")
    monkeypatch.setenv("BOOK_INDEX", "1")
    monkeypatch.setenv("BOOK_NAME", "第一部")
    monkeypatch.setenv("STEP02A_IMAGE_ALLOW_UNBOUNDED", "1")
    # 真实运行路径会写入批次护栏环境变量：登记原值，测试结束后还原。
    for key in ("VOLCENGINE_IMAGE_NO_FALLBACK", "VOLCENGINE_IMAGE_MAX_POSTS",
                "VOLCENGINE_IMAGE_MAX_ATTEMPTS", "STEP02A_FAIL_FAST"):
        monkeypatch.setenv(key, "x")
        monkeypatch.delenv(key)
    return out


def _script() -> dict:
    return {
        "characters": [{"identifier": "角色甲"}, {"identifier": "角色乙"},
                       {"identifier": "角色丙"}],
        "shots": [{"index": 1, "ff_desc": "角色甲立于船头", "lf_desc": "角色乙撑伞",
                   "main_subject": "角色甲", "prompt": "角色甲立于船头"}],
        "hook": None,
    }


def _shot_plan_patches(monkeypatch):
    """计划与参数校验是 Step01/02a 其他模块的职责，本测试只关注肖像边界。"""
    import step02a_frame_gen.execution_plan as ep
    monkeypatch.setattr(ep, "build_visual_plan",
                        lambda *a, **k: {"status": "planned", "frames": []})
    monkeypatch.setattr(ep, "validate_plan_identity", lambda *a, **k: [])
    monkeypatch.setattr(ep, "write_visual_plan",
                        lambda plan, path: Path(path))
    import shared.frame_spec as fs
    monkeypatch.setattr(fs, "scale_plan_issues", lambda *a, **k: [])


# ---------------------------------------------------------------------------
# 1. 锚图报告修复（execution_plan.anchor_reason）
# ---------------------------------------------------------------------------
def test_anchor_reason_is_ok_when_anchor_found(monkeypatch):
    import shared.vimax_bridge as vb
    from step02a_frame_gen.execution_plan import check_pre_shot_asset_gate
    monkeypatch.setattr(vb, "_resolve_style_anchor_path", lambda: "C:/anchor.png")
    monkeypatch.setattr(vb, "_load_portrait_stores_readonly", lambda: ({}, None, None))
    gate = check_pre_shot_asset_gate({"characters": [], "shots": []})
    assert gate["style_anchor"] == "C:/anchor.png"
    assert gate["style_anchor_reason"] == "ok"
    assert not [i for i in gate["issues"] if i["code"].startswith("style_anchor")]


def test_anchor_reason_stays_not_found_when_anchor_missing(monkeypatch):
    import shared.character_bank as cb
    import shared.vimax_bridge as vb
    from step02a_frame_gen.execution_plan import check_pre_shot_asset_gate

    class _NoAnchorBank:
        def load(self, *, read_only=False):
            return {}

        def get_anchor_for_style(self, style=None):
            return {"ok": False, "reason": "not_found", "path": None}

    monkeypatch.setattr(vb, "_resolve_style_anchor_path", lambda: None)
    monkeypatch.setattr(vb, "_load_portrait_stores_readonly", lambda: ({}, None, None))
    monkeypatch.setattr(cb, "StyleBank", _NoAnchorBank)
    gate = check_pre_shot_asset_gate({"characters": [], "shots": []})
    assert gate["style_anchor_reason"] == "not_found"
    assert any(i["code"] == "style_anchor_missing" for i in gate["issues"])


# ---------------------------------------------------------------------------
# 2. 预演报告：只计肖像，场景/道具/帧零计划
# ---------------------------------------------------------------------------
def test_portraits_only_plan_counts_only_missing_or_legacy_portraits(isolated, monkeypatch):
    from step02a_frame_gen.main import _plan_only_report
    _write_portrait_bank(isolated)
    _write_anchor(isolated)
    report = _plan_only_report(_script(), isolated / "work", None, None,
                               scope=None, portraits_only=True)
    assert report["mode"] == "portraits_only"
    assert report["anchor_problem"] in (None, "")
    to_gen = {p["character"]: p["to_generate"] for p in report["portraits"]}
    assert to_gen["角色甲"] == [], "已盖章肖像不得重复生成"
    assert sorted(to_gen["角色乙"]) == sorted(VIEWS)
    assert sorted(to_gen["角色丙"]) == sorted(VIEWS)
    assert report["scene_assets"] == [] and report["prop_assets"] == []
    assert report["shot_frames"] == []
    t = report["totals"]
    assert (t["portraits"], t["scene_assets"], t["prop_assets"]) == (8, 0, 0)
    assert (t["shot_frames"], t["keyframes"], t["images_total"]) == (0, 0, 8)
    assert not [w for w in report["writes"] if "first_frame" in w or "last_frame" in w]
    assert not [w for w in report["writes"] if w.endswith("step02a_quality.json")]


def test_full_plan_still_counts_scenes_props_and_frames(isolated):
    from step02a_frame_gen.main import _plan_only_report
    _write_portrait_bank(isolated)
    report = _plan_only_report(_script(), isolated / "work", None, None, scope=None)
    assert report["mode"] == "full"
    assert report["shot_frames"], "完整预演仍列出分镜帧"


def test_portraits_only_reports_missing_anchor_as_problem(isolated, monkeypatch):
    from step02a_frame_gen.main import _plan_only_report
    _write_portrait_bank(isolated)
    report = _plan_only_report(_script(), isolated / "work", None, None,
                               scope=None, portraits_only=True)
    assert report["anchor_problem"], "无锚图时预演必须给出拒绝原因"


# ---------------------------------------------------------------------------
# 3. 锚图前置判据 fail-closed
# ---------------------------------------------------------------------------
def test_portrait_anchor_problem_empty_when_locked(isolated):
    from step02a_frame_gen.main import _portrait_anchor_problem
    _write_anchor(isolated, locked=True)
    assert _portrait_anchor_problem() == ""


def test_portrait_anchor_problem_refuses_unlocked_anchor(isolated):
    from step02a_frame_gen.main import _portrait_anchor_problem
    _write_anchor(isolated, locked=False)
    assert "未锁定" in _portrait_anchor_problem()


def test_portrait_anchor_problem_refuses_missing_anchor(isolated):
    from step02a_frame_gen.main import _portrait_anchor_problem
    _write_portrait_bank(isolated)
    assert "锚图不可用" in _portrait_anchor_problem()


# ---------------------------------------------------------------------------
# 4. 命令行：组合与真实运行边界
# ---------------------------------------------------------------------------
def _run_main(monkeypatch, argv, script_path: Path, work: Path):
    import shared.paths as paths
    import shared.env_guard as env_guard
    import shared.quality_gate as qg
    import step02a_frame_gen.image_prompt_quality as ipq
    import step02a_frame_gen.main as m
    monkeypatch.setattr(sys, "argv", ["step02a"] + argv)
    monkeypatch.setattr(paths, "script_file", lambda *a, **k: script_path)
    monkeypatch.setattr(paths, "vimax_working_dir", lambda *a, **k: work)
    monkeypatch.setattr(env_guard, "assert_config_consistent", lambda **k: None)
    monkeypatch.setattr(qg, "require_semantic_gate", lambda *a, **k: None)
    monkeypatch.setattr(qg, "verify_step01_commit_manifest", lambda *a, **k: None)
    monkeypatch.setattr(ipq, "collect_image_prompt_quality",
                        lambda *a, **k: {"warning_count": 0})
    _shot_plan_patches(monkeypatch)
    return m


def _script_file(tmp_path: Path) -> Path:
    path = tmp_path / "script_result.json"
    path.write_text(json.dumps(_script(), ensure_ascii=False), encoding="utf-8")
    return path


def test_plan_only_combined_with_portraits_only_prints_portrait_plan(isolated, tmp_path,
                                                                     monkeypatch):
    _write_portrait_bank(isolated)
    _write_anchor(isolated)
    monkeypatch.setenv("STEP02A_IMAGE_BUDGET_TOTAL", "8")
    m = _run_main(monkeypatch, ["--plan-only", "--portraits-only", "--chapter", "1",
                                "--book", "1", "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    buf = io.StringIO()
    with redirect_stdout(buf):
        m.main()
    raw = buf.getvalue()
    report = json.JSONDecoder().raw_decode(raw[raw.index("{\n"):])[0]
    assert report["mode"] == "portraits_only" and report["model_sends"] == 0
    assert report["totals"]["images_total"] == 8
    assert report["totals"]["scene_assets"] == 0
    assert report["totals"]["prop_assets"] == 0
    assert report["totals"]["shot_frames"] == 0
    assert report["pre_shot_asset_gate"]["style_anchor_reason"] == "ok"


def test_portraits_only_rejects_frame_flags(isolated, tmp_path, monkeypatch):
    m = _run_main(monkeypatch, ["--portraits-only", "--frames", "ff"],
                  _script_file(tmp_path), tmp_path / "work")
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2


def _real_run_patches(monkeypatch, m, *, gate_status="ok"):
    import step02a_frame_gen.asset_gen as ag
    import step02a_frame_gen.execution_plan as ep
    calls = {"build": 0, "assets": 0, "frames": 0}

    async def fake_build(*a, **k):
        calls["build"] += 1

    async def fake_assets(*a, **k):
        calls["assets"] += 1
        return {}

    async def fake_frames(*a, **k):
        calls["frames"] += 1
        return {}

    monkeypatch.setattr(m, "build_working_dir", fake_build)
    monkeypatch.setattr(ag, "gen_all_assets", fake_assets)
    monkeypatch.setattr(m, "gen_all_frames", fake_frames)
    monkeypatch.setattr(ep, "check_pre_shot_asset_gate",
                        lambda *a, **k: {"status": gate_status, "style_anchor": "x",
                                         "style_anchor_reason": "ok",
                                         "missing_portraits": [], "issues": []})
    return calls


def test_portraits_only_real_run_stops_after_portraits(isolated, tmp_path, monkeypatch):
    _write_portrait_bank(isolated)
    _write_anchor(isolated)
    m = _run_main(monkeypatch, ["--portraits-only", "--chapter", "1", "--book", "1",
                                "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    calls = _real_run_patches(monkeypatch, m)
    m.main()
    assert calls == {"build": 1, "assets": 0, "frames": 0}


def test_portraits_only_real_run_fails_closed_without_anchor(isolated, tmp_path, monkeypatch):
    _write_portrait_bank(isolated)
    m = _run_main(monkeypatch, ["--portraits-only", "--chapter", "1", "--book", "1",
                                "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    calls = _real_run_patches(monkeypatch, m)
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 1
    assert calls == {"build": 0, "assets": 0, "frames": 0}, "锚图缺失时不得发起任何生成"


def test_assets_only_requires_explicit_asset_ids_negative(isolated, tmp_path, monkeypatch):
    m = _run_main(monkeypatch, ["--assets-only", "--chapter", "1", "--book", "1",
                                "--book-name", "第一部"], _script_file(tmp_path), tmp_path / "work")
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2


def test_assets_only_refuses_unknown_names_without_generating_negative(isolated, tmp_path, monkeypatch):
    m = _run_main(monkeypatch, ["--assets-only", "--asset-ids", "不存在的道具",
                                "--chapter", "1", "--book", "1", "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    monkeypatch.setattr(m, "_scoped_asset_identifiers",
                        lambda script, units: {"scenes": {"场甲"}, "props": {"道甲"}})
    import step02a_frame_gen.asset_gen as ag
    calls = []
    builds = []

    async def fake_build(*a, **k):
        builds.append(1)

    async def fake_assets(**kwargs):
        calls.append(kwargs)
        return {}

    # 建库也会发起肖像请求：这里必须替换，防止测试路径触发真实生图。
    monkeypatch.setattr(m, "build_working_dir", fake_build)
    monkeypatch.setattr(ag, "gen_all_assets", fake_assets)
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2 and calls == []


def test_assets_only_and_plan_only_are_mutually_exclusive_negative(isolated, tmp_path, monkeypatch):
    m = _run_main(monkeypatch, ["--assets-only", "--plan-only", "--asset-ids", "场甲",
                                "--chapter", "1", "--book", "1", "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 2


def test_assets_only_refuses_without_style_anchor_negative(isolated, tmp_path, monkeypatch):
    import shared.vimax_bridge as vb
    import step02a_frame_gen.asset_gen as ag
    m = _run_main(monkeypatch, ["--assets-only", "--asset-ids", "场甲",
                                "--chapter", "1", "--book", "1", "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    monkeypatch.setattr(m, "_scoped_asset_identifiers",
                        lambda script, units: {"scenes": {"场甲"}, "props": set()})
    monkeypatch.setattr(vb, "_resolve_style_anchor_path", lambda: None)
    calls = []

    async def fake_assets(**kwargs):
        calls.append(kwargs)
        return {}

    monkeypatch.setattr(ag, "gen_all_assets", fake_assets)
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 1 and calls == [], "锚图不可用时不得生成资产"


def test_assets_only_fails_when_requested_asset_not_on_disk_negative(isolated, tmp_path, monkeypatch):
    """生成函数即使返回成功计数，请求的资产未真实落盘时必须非零退出（不静默 exit 0）。"""
    import step02a_frame_gen.asset_gen as ag
    m = _run_main(monkeypatch, ["--assets-only", "--asset-ids", "场甲,道甲",
                                "--chapter", "1", "--book", "1", "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    monkeypatch.setattr(m, "_scoped_asset_identifiers",
                        lambda script, units: {"scenes": {"场甲"}, "props": {"道甲"}})
    monkeypatch.setattr(m, "_portrait_anchor_problem", lambda: "")

    async def fake_assets(**kwargs):
        return {"scenes": 1, "props": 1}      # 计数谎报：磁盘上并没有文件

    monkeypatch.setattr(ag, "gen_all_assets", fake_assets)
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 1, "请求的资产缺失时必须非零退出"


def test_assets_only_generates_exactly_the_listed_assets_positive(isolated, tmp_path, monkeypatch):
    m = _run_main(monkeypatch, ["--assets-only", "--asset-ids", "场甲,道甲",
                                "--chapter", "1", "--book", "1", "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    monkeypatch.setattr(m, "_scoped_asset_identifiers",
                        lambda script, units: {"scenes": {"场甲", "场乙"}, "props": {"道甲"}})
    calls = {"build": 0, "frames": 0, "assets": []}

    async def fake_build(*a, **k):
        calls["build"] += 1

    async def fake_frames(*a, **k):
        calls["frames"] += 1
        return {}

    async def fake_assets(**kwargs):
        calls["assets"].append(kwargs["only_identifiers"])
        # 桩也要真实落盘：资产模式以文件为准核对请求的资产。
        from PIL import Image
        from shared.assets_bank import PropAssetsBank, SceneAssetsBank
        # 与生产路径一致：生成后经 set_assets / set_asset(source="generated") 盖当前画风标记。
        scene_bank = SceneAssetsBank()
        scene_bank.load()
        for sid in kwargs["only_identifiers"]["scenes"]:
            # 夹具条目：生产环境由上游资产抽取建立；桩只负责落盘与盖章。
            scene_bank._data.setdefault("scenes", {}).setdefault(sid, {"identifier": sid})
            views = {}
            for view in ("wide", "near", "side"):
                p = scene_bank.get_asset_dir(sid) / ("%s.png" % view)
                p.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (8, 8), (1, 2, 3)).save(p)
                views[view] = {"path": str(p.resolve()), "description": "%s 桩" % view}
            scene_bank.set_assets(sid, views, source="generated")
        scene_bank.save()
        prop_bank = PropAssetsBank()
        prop_bank.load()
        for pid in kwargs["only_identifiers"]["props"]:
            prop_bank._data.setdefault("props", {}).setdefault(pid, {"identifier": pid})
            p = prop_bank.get_asset_dir(pid) / "prop.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (8, 8), (1, 2, 3)).save(p)
            prop_bank.set_asset(pid, {"path": str(p.resolve()), "description": "道具桩"},
                                source="generated")
        prop_bank.save()
        return {"scenes": 1, "props": 1}

    import step02a_frame_gen.asset_gen as ag
    monkeypatch.setattr(m, "build_working_dir", fake_build)
    monkeypatch.setattr(m, "gen_all_frames", fake_frames)
    monkeypatch.setattr(ag, "gen_all_assets", fake_assets)
    # 锚图判据本身由反例与 test_portraits_only 其他用例覆盖；这里只验证范围。
    monkeypatch.setattr(m, "_portrait_anchor_problem", lambda: "")
    m.main()
    assert calls["build"] == 0, "资产模式不建库，不触发肖像请求"
    assert calls["frames"] == 0, "资产模式不生成分镜帧"
    assert calls["assets"] == [{"scenes": {"场甲"}, "props": {"道甲"}}], "只生成列出的资产"


def test_portraits_only_real_run_fails_closed_on_portrait_gap(isolated, tmp_path, monkeypatch):
    _write_portrait_bank(isolated)
    _write_anchor(isolated)
    m = _run_main(monkeypatch, ["--portraits-only", "--chapter", "1", "--book", "1",
                                "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    calls = _real_run_patches(monkeypatch, m, gate_status="blocked")
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 1
    assert calls["assets"] == 0 and calls["frames"] == 0


def test_assets_only_requires_every_requested_view_negative(isolated, tmp_path, monkeypatch):
    """反例：场景只有 wide 合格、near/side 为未盖章旧图时，核对必须逐视图报缺失并非零退出。"""
    m = _run_main(monkeypatch, ["--assets-only", "--asset-ids", "场甲",
                                "--chapter", "1", "--book", "1", "--book-name", "第一部"],
                  _script_file(tmp_path), tmp_path / "work")
    monkeypatch.setattr(m, "_scoped_asset_identifiers",
                        lambda script, units: {"scenes": {"场甲"}, "props": set()})

    async def fake_build(*a, **k):
        return None

    async def fake_frames(*a, **k):
        return {}

    async def fake_assets(**kwargs):
        from PIL import Image
        from shared.assets_bank import SceneAssetsBank
        bank = SceneAssetsBank()
        bank.load()
        bank._data.setdefault("scenes", {}).setdefault("场甲", {"identifier": "场甲"})
        paths = {}
        for view in ("wide", "near", "side"):
            p = bank.get_asset_dir("场甲") / ("%s.png" % view)
            p.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (8, 8), (1, 2, 3)).save(p)
            paths[view] = str(p.resolve())
        # 只为 wide 盖当前画风标记；near/side 文件存在但未盖章（旧图）。
        bank.set_assets("场甲", {"wide": {"path": paths["wide"], "description": "wide 桩"}},
                        source="generated")
        bank.save()
        return {"scenes": 1, "props": 0}

    import step02a_frame_gen.asset_gen as ag
    monkeypatch.setattr(m, "build_working_dir", fake_build)
    monkeypatch.setattr(m, "gen_all_frames", fake_frames)
    monkeypatch.setattr(ag, "gen_all_assets", fake_assets)
    monkeypatch.setattr(m, "_portrait_anchor_problem", lambda: "")
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 1

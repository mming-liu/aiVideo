# -*- coding: utf-8 -*-
"""Wave 1 / Commit 4 守卫：跨章阻断补齐授权面 + K02 按本次范围裁剪 + 两条判死项解绑.

2026-12-05 三项（`rule_registry.py` / `video_media_plan.py` / `chapter_handoff.py`
的注释里有逐条理由）：

1. `handoff_entry_conflict` 此前只搬 `code`/`message`：第 2 章一旦触发就是
   「visual_risk 阻断、零授权、无从修」的死锁。现在证据类 hard 带开篇镜的
   `shot_id` 与成对 `repair_targets`，且在提交点的 `Issue` 组装里**原样透传**。
2. K02 此前按整章解析消费集合：`--shots 3` 单镜重抽，别处缺逐镜策略就启动即拒。
   现在入口把本次范围传给 `resolve_effective_kf_consuming_shots` 并裁交集。
3. `kf_person_missing_in_layout` 由 `non_repairable` 改 `llm_repair`（检测器早就是
   `repairable=True` 且给出精确到帧的成对目标，注册表把它挡在修复优先级之外）；
   `kf_at_shot_start` 改 `auto_fix`（`kf_start_time_normalize` 已能确定性归一到
   时段中点）。`prop_release_missing` **保留**判死（见注册表注：用户 2026-09-25
   裁决「缺释放事件属叙述层事实缺失，禁靠删 props 消矛盾」）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen import chapter_handoff as ch  # noqa: E402
from step01_script_gen import rule_registry  # noqa: E402
from step01_script_gen.repair_fields import validate_repair_targets  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具：匿名合成样本（零模型调用、不依赖任何作品）
# ---------------------------------------------------------------------------
def _e(name, *, on=True, props=None):
    return {"name": name, "on_screen": on, "pose": "站立", "props": list(props or []),
            "states": [], "support": {}, "position": "画中", "gaze_target": "画下"}


def _shot(index, *, location="湾", ff, lf, ff_desc="甲乙对峙", prompt="[中景] 甲乙对峙"):
    return {"index": index, "location": location, "motion_desc": "前2秒：甲乙对峙",
            "ff_desc": ff_desc, "lf_desc": "甲退后", "prompt": prompt,
            "keyframes": [], "frame_layouts": {"ff": ff, "lf": lf, "kfs": []}}


def _prior_script():
    """前章：甲在镜 2 尾帧死去（尸身态），信物在镜 2 被甩落（lost_props）."""
    s1 = _shot(1, ff=[_e("甲", props=["信物"]), _e("乙")],
               lf=[_e("甲", props=["信物"]), _e("乙")])
    s2 = {
        "index": 2, "location": "湾", "motion_desc": "前2秒：信物被甩落水中；2-4秒：甲倒地",
        "ff_desc": "甲乙对峙", "lf_desc": "甲仰卧", "prompt": "[中景] 甲倒地",
        "keyframes": [],
        "frame_layouts": {
            "ff": [_e("甲"), _e("乙", props=["短刃"])],
            "lf": [{"name": "甲", "on_screen": True, "pose": "仰卧",
                    "props": [], "states": ["气息全无"], "support": {},
                    "position": "画中", "gaze_target": "画下"},
                   _e("乙", props=["短刃"])],
            "kfs": [],
        },
    }
    return {"shots": [s1, s2]}


def _write_prior(root: Path) -> Path:
    """`root/chapter_001` 持有合法交接；返回 `root/chapter_002` 作为本章目录."""
    prior = root / "chapter_001"
    prior.mkdir(parents=True)
    handoff = ch.export_handoff(_prior_script(), chapter_index=1, revision="r",
                                rule_fingerprint="f")
    (prior / ch.HANDOFF_FILENAME).write_text(json.dumps(handoff, ensure_ascii=False),
                                             encoding="utf-8")
    cur = root / "chapter_002"
    cur.mkdir()
    return cur


# ---------------------------------------------------------------------------
# 1. 跨章阻断的授权面
# ---------------------------------------------------------------------------
def test_dead_on_screen_carries_shot_id_and_paired_targets(tmp_path):
    cur = _write_prior(tmp_path)
    nxt = {"shots": [_shot(1, ff=[_e("甲"), _e("乙")], lf=[_e("乙")])]}
    detailed = ch.check_entry_detailed(ch.load_prior_handoff(cur)["handoff"], nxt)
    dead = [p for p in detailed if p["code"] == "dead_on_screen"]
    assert dead, "已故角色以活人样子在场必须报 hard"
    assert dead[0]["shot_id"] == 1
    assert dead[0]["frame_id"] == "ff"
    paths = {t["field_path"] for t in dead[0]["repair_targets"]}
    # 2026-12-06 复核 P1：桶 + 文本之外还必须点到**该条目的 on_screen 叶子**——
    # `_pure_entry_edits` 把整桶当「只许增删条目」，不点名叶子时改画外必被拒。
    assert {"frame_layouts.ff", "ff_desc", "prompt"} <= paths
    assert "frame_layouts.ff.0.on_screen" in paths


def test_gate_conflict_passes_targets_through(tmp_path):
    """门禁把 hard 转成 `handoff_entry_conflict` 时，定位与目标必须一起过来."""
    cur = _write_prior(tmp_path)
    nxt = {"shots": [_shot(1, ff=[_e("甲"), _e("乙")], lf=[_e("乙")])]}
    conflicts = [i for i in ch.handoff_gate_problems(nxt, cur)
                 if i["code"] == "handoff_entry_conflict"]
    assert conflicts
    assert conflicts[0]["severity"] == "visual_risk"
    assert conflicts[0]["shot_id"] == 1
    assert conflicts[0]["repair_targets"], "阻断码不能没有修复目标"


def test_lost_prop_reappears_carries_the_same_authorization(tmp_path):
    cur = _write_prior(tmp_path)
    # 前章「信物」被甩落（lost_props），本章开篇又出现在甲手里
    nxt = {"shots": [_shot(1, ff=[_e("甲", props=["信物"]), _e("乙")], lf=[_e("乙")])]}
    conflicts = [i for i in ch.handoff_gate_problems(nxt, cur)
                 if i["code"] == "handoff_entry_conflict"]
    assert conflicts, "已失落道具被持有必须阻断"
    assert conflicts[0]["shot_id"] == 1
    # 同一开篇镜可能同时触发 dead_on_screen 与 lost_prop_reappears，两者都转成
    # `handoff_entry_conflict`（原 code 只留在 message 里）——按文案取道具那一条。
    _prop = [i for i in conflicts if "已失落道具" in i["message"]]
    assert _prop, [i["message"] for i in conflicts]
    _paths = {t["field_path"] for t in _prop[0]["repair_targets"]}
    assert {"frame_layouts.ff", "ff_desc", "prompt"} <= _paths
    # 同上：删掉误写的失落道具要写叶子，桶授权本身不覆盖 `props`。
    assert "frame_layouts.ff.0.props" in _paths


def test_structural_hard_keeps_no_shot_level_target(tmp_path):
    """结构类 hard（schema 坏 / 无镜头）本来就没有镜头级修法 → 目标保持 None."""
    bad = {"schema": "wrong"}
    issues = ch.check_entry_detailed(bad, {"shots": []})
    assert [p["code"] for p in issues] == ["handoff_schema"]
    assert "repair_targets" not in issues[0]
    assert "shot_id" not in issues[0]


def test_conflict_targets_are_accepted_by_the_repair_validator(tmp_path):
    """真实验收器认可：这组目标必须是该镜头的真实字段路径（否则只是看着像授权）."""
    cur = _write_prior(tmp_path)
    shot = _shot(1, ff=[_e("甲"), _e("乙")], lf=[_e("乙")])
    conflicts = [i for i in ch.handoff_gate_problems({"shots": [shot]}, cur)
                 if i["code"] == "handoff_entry_conflict"]
    valid, rejected = validate_repair_targets(conflicts[0]["repair_targets"],
                                              {"shot_1": shot})
    assert valid and not rejected, rejected


# ---------------------------------------------------------------------------
# 2. K02 按本次请求范围裁剪
# ---------------------------------------------------------------------------
def _k02_script():
    return {"shots": [
        _shot(1, ff=[_e("甲")], lf=[_e("甲")]),
        _shot(2, ff=[_e("乙")], lf=[_e("乙")]),
        _shot(3, ff=[_e("甲")], lf=[_e("甲")]),
    ], "hook": None}


def test_consuming_set_is_trimmed_to_the_requested_scope(monkeypatch):
    from shared import video_media_plan as vmp

    monkeypatch.setenv("STEP01_KF_GATE_MODE", "strict")  # auto 消费 kf 的前置合同
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: True)
    full = vmp.resolve_effective_kf_consuming_shots(
        _k02_script(), default_policy="auto",
        keyframe_shot_ids={1, 2, 3})
    assert full["shots"] == [1, 2, 3]

    only = vmp.resolve_effective_kf_consuming_shots(
        _k02_script(), default_policy="auto",
        keyframe_shot_ids={1, 2, 3}, only_shot_ids={1})
    assert only["shots"] == [1], "单镜重抽只该为这一镜承担 K02 风险"
    assert set(only["sources"]) == {1}
    assert set(only["policies"]) == {1}


def test_no_scope_means_whole_chapter(monkeypatch):
    from shared import video_media_plan as vmp

    monkeypatch.setenv("STEP01_KF_GATE_MODE", "strict")  # auto 消费 kf 的前置合同
    monkeypatch.setattr(vmp, "video_consumes_intermediate_frames", lambda: True)
    resolved = vmp.resolve_effective_kf_consuming_shots(
        _k02_script(), default_policy="auto", keyframe_shot_ids={1, 2, 3})
    assert resolved["shots"] == [1, 2, 3]


def test_step02b_entry_passes_the_shot_scope(monkeypatch):
    """Step02b 入口必须把 `--shots` 范围透传（否则上一层的裁剪永远不生效）."""
    from step02b_video_gen import main as s2b

    seen = {}

    def _fake(script, **kw):
        seen.update(kw)
        return {"shots": [], "sources": {}, "policies": {}}

    import shared.video_media_plan as _vmp
    monkeypatch.setattr(_vmp, "resolve_effective_kf_consuming_shots", _fake)
    out = s2b._resolve_kf_consuming_context(
        _k02_script(), reference_mode="image", only_shot_ids={2})
    assert seen.get("only_shot_ids") == {2}
    assert out["shots"] == []


# ---------------------------------------------------------------------------
# 3. 两条判死项解绑 / 一条保留（附理由）
# ---------------------------------------------------------------------------
def test_kf_person_missing_in_layout_is_repairable():
    spec = rule_registry.by_code("kf_person_missing_in_layout")
    assert spec.convergence_mode == "llm_repair"
    assert "kf_person_missing_in_layout" in rule_registry.repair_priority_categories()
    assert "kf_person_missing_in_layout" not in rule_registry.non_repairable_codes()


def test_kf_at_shot_start_is_auto_fix():
    spec = rule_registry.by_code("kf_at_shot_start")
    assert spec.convergence_mode == "auto_fix"
    assert "kf_at_shot_start" in rule_registry.auto_fixed_codes()
    # 承接面：确定性归一约束仍在链上（否则 auto_fix 只是换个标签）
    from step01_script_gen.constraints import ALL_CONSTRAINTS
    assert "kf_start_time_normalize" in {c.name for c in ALL_CONSTRAINTS}


def test_prop_release_missing_stays_non_repairable_with_its_reason():
    spec = rule_registry.by_code("prop_release_missing")
    assert spec.convergence_mode == "non_repairable"
    # 检测器一侧同样是「显式空目标」且不可修——两处口径必须一致
    assert "叙事层" in spec.note or "release event" in spec.note


def test_registry_stays_self_consistent():
    assert rule_registry.validate_registry_consistency() == []

# -*- coding: utf-8 -*-
"""WP3 G4a/G4b（离线集成）：跨集交接持久状态抽取 + revision 绑定在下游门禁/入口的阻断.

覆盖：
- `export_handoff_state` 生成 /2 交接：`source_binding` 与正式落盘字节的 SHA-256 一致；
  `persistent_states` 从结构化 `frame_layouts` 的 states/support/props 抽取
  伤势 / 载具位置与去向 / 道具归属与转移；同一脚本两次导出（仅 exported_at 不同）
  的 persistent_states 逐字节相同；
- 无结构化字段 → 三块显式空 + `missing_source`，且**不**从散文/作品词表臆造；
- 旧 /1 交接兼容读（`load_prior_handoff` / `check_entry_detailed` 正常），但消费时
  `check_stale_prior_handoff` / `prior_handoff_binding_problems` 判 hard blocking；
- 前章离线重签规则指纹但未重导出交接：`ensure_prior_handoff_ready` 第 0 秒 fail-fast、
  `handoff_gate_problems` visual_risk、`quality_gate.require_prior_handoff_binding` 抛错；
  重导出后全部放行；
- 章节内分集 `ep_0N` 链：终集交接绑定本集正式稿，集级消费者通过；重签未重导出即阻断。

全部匿名夹具（人物/道具/地点均为占位），不读 `output/`、不调模型、不写正式产物。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.json_io import atomic_dump_json  # noqa: E402
from shared.publish_txn import (  # noqa: E402
    CHAPTER_HANDOFF_FILENAME,
    check_stale_prior_handoff,
)
from step01_script_gen import chapter_handoff as ch  # noqa: E402


# ---------------------------------------------------------------------------
# 匿名夹具
# ---------------------------------------------------------------------------
def _entry(name, *, on=True, pose="站立", props=None, states=None, support=None):
    entry = {"name": name, "on_screen": on, "position": "画中", "pose": pose,
             "gaze_target": "画前", "props": list(props or []),
             "states": list(states or [])}
    if support is not None:
        entry["support"] = support
    return entry


def _structured_script(*, revision="rev-1"):
    """两镜脚本：含伤势状态、载具承载面、道具转移、载具去向（全部结构化字段）."""
    shot1 = {
        "index": 1, "location": "岸边", "scene": "河岸",
        "prompt": "角色甲与角色乙在岸边交接物件，角色丙乘舟",
        "ff_desc": "角色甲持短刃", "lf_desc": "角色乙接过短刃，角色丙立于船头",
        "motion_desc": "前2秒：递交短刃",
        "keyframes": [],
        "frame_layouts": {
            "ff": [_entry("角色甲", props=["短刃"]), _entry("角色乙"),
                   _entry("角色丙", support={"kind": "舟", "surface": "船头"})],
            "lf": [_entry("角色甲", states=["左臂伤口"]), _entry("角色乙", props=["短刃"]),
                   _entry("角色丙", support={"kind": "舟", "surface": "船头"})],
            "kfs": [],
        },
        "spatial_transitions": [
            {"name": "角色丙", "event": "乘舟离岸", "from": "岸边", "to": "河心",
             "start": "ff", "end": "lf"},
        ],
    }
    shot2 = {
        "index": 2, "location": "河心", "scene": "河面",
        "prompt": "角色丙在河心", "ff_desc": "角色丙乘舟", "lf_desc": "角色丙远去",
        "motion_desc": "2-4秒：舟行", "keyframes": [],
        "frame_layouts": {
            "ff": [_entry("角色丙", support={"kind": "舟", "surface": "船头"})],
            "lf": [_entry("角色丙", support={"kind": "舟", "surface": "船头"})],
            "kfs": [],
        },
    }
    return {
        "script_revision": revision,
        "chapter_index": 2,
        "shots": [shot1, shot2],
        "characters": [{"identifier": "角色甲"}, {"identifier": "角色乙"},
                       {"identifier": "角色丙"}],
        "props": ["短刃"],
        "scene_objects": {
            "匿名小舟": {"category": "船", "subtype": "平底小舟"},
            "匿名马车": {"category": "车", "subtype": "两轮马车"},
            "匿名厅堂": {"category": "厅堂", "subtype": "单层厅堂"},
        },
    }


def _prose_only_script():
    """只有散文/描述字段、没有结构化出镜表：不得从作品词表猜持久状态."""
    return {
        "script_revision": "rev-prose",
        "shots": [{
            "index": 1, "location": "岸边", "scene": "河岸",
            "prompt": "角色甲心口中刃倒地，角色乙牵着马车远去",
            "ff_desc": "角色甲心口中刃", "lf_desc": "角色乙驾车离去",
            "motion_desc": "2-4秒：马车驶离",
            "keyframes": [],
        }],
        "characters": [{"identifier": "角色甲"}],
    }


def _write(path: Path, payload) -> str:
    import hashlib
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_dump_json(path, payload, ensure_ascii=False, indent=2)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _export(script, *, chapter=1, revision="rev-1", fingerprint="fp-1",
            episode=None, exported_at="2026-12-10T17:00:00+08:00"):
    return ch.export_handoff_state(
        script, chapter_index=chapter, revision=revision,
        rule_fingerprint=fingerprint, episode_index=episode,
        exported_at=exported_at)


def _install_formal_chapter(base: Path, *, chapter=1, episode=None,
                            revision="rev-1", fingerprint="fp-1",
                            script=None):
    """正式章：落盘 script + /2 交接 + COMMITTED commit + 采纳凭据（摘要一致）."""
    part = base / "part_01_anon"
    target = part / ("chapter_%03d" % chapter)
    if episode is not None:
        target = target / ("ep_%02d" % episode)
    target.mkdir(parents=True, exist_ok=True)
    script = script if script is not None else _structured_script(revision=revision)
    sha = _write(target / "script_result.json", script)
    handoff = _export(script, chapter=chapter, revision=revision,
                      fingerprint=fingerprint, episode=episode)
    _write(target / CHAPTER_HANDOFF_FILENAME, handoff)
    _write(target / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": revision,
        "rule_source_fingerprint": fingerprint})
    _write(target / "step01_adoption.json", {
        "script_revision": revision,
        "formal_sha256": {"script_result.json": sha},
        "gate_refresh": {"to_fingerprint": fingerprint}})
    return part, target, script, sha, handoff


def _write_consumer_commit(chapter_dir: Path, prior_revision: str) -> None:
    chapter_dir.mkdir(parents=True, exist_ok=True)
    _write(chapter_dir / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "consumer-rev",
        "prior_handoff_revision": prior_revision})


def _consumer_script(shot_location="岸边"):
    return {"shots": [{
        "index": 1, "location": shot_location, "prompt": "角色乙独行",
        "ff_desc": "角色乙行走", "lf_desc": "角色乙停步", "motion_desc": "",
        "keyframes": [],
        "frame_layouts": {"ff": [_entry("角色乙")], "lf": [_entry("角色乙")],
                          "kfs": []},
    }]}


# ---------------------------------------------------------------------------
# 1) 持久状态抽取（正例）
# ---------------------------------------------------------------------------
def test_export_handoff_state_extracts_structured_persistent_states_positive(tmp_path):
    part, prior, script, sha, handoff = _install_formal_chapter(
        tmp_path, chapter=2, revision="rev-2")

    assert handoff["schema"] == "step01.chapter_handoff/2"
    binding = handoff["source_binding"]
    assert binding["script_revision"] == "rev-2"
    assert binding["script_sha256"] == sha
    assert binding["rule_source_fingerprint"] == "fp-1"
    assert binding["chapter"] == 2
    assert binding["exported_at"] == "2026-12-10T17:00:00+08:00"

    states = handoff["persistent_states"]
    assert states["schema"] == ch.PERSISTENT_STATES_SCHEMA
    # 伤势：来自 frame_layouts.lf[*].states，按通用伤势语义挑选（不含普通衣着状态）
    injuries = states["injuries"]
    assert [item["character"] for item in injuries] == ["角色甲"]
    assert injuries[0]["states"] == ["左臂伤口"]
    assert injuries[0]["source"].startswith("frame_layouts.lf[")
    assert injuries[0]["source"].endswith(".states")
    # 载具：承载面 = 位置；spatial_transitions = 去向；类别来自结构化 support.kind
    vehicles = states["vehicles"]
    assert len(vehicles) == 1, vehicles
    vehicle = vehicles[0]
    assert vehicle["holder"] == "角色丙"
    assert vehicle["kind"] == "舟"
    assert vehicle["surface"] == "船头"
    assert vehicle["destination"] == "河心"
    assert vehicle["transition"]["event"] == "乘舟离岸"
    assert vehicle["scene_location"] == "河心"
    # 载具登记只取结构化 category，不把「厅堂」当载具
    registered = {item["name"]: item["kind"] for item in states["registered_vehicles"]}
    assert registered == {"匿名小舟": "船", "匿名马车": "车"}
    # 道具归属/转移：末次持有者 + 甲→乙 的转移（同一镜内结构顺序确定）
    owners = states["prop_owners"]
    assert [item["owner"] for item in owners["owners"]] == ["角色乙"]
    assert owners["transfers"] == [{
        "prop": "短刃", "from": "角色甲", "to": "角色乙",
        "shot": 1, "frame": "lf", "source": "frame_layouts.lf[1].props",
    }]
    assert states["missing_source"] == []

    # 旧字段保留（payload 向后兼容）
    assert handoff["characters"] and handoff["scene_tail"]
    assert "lost_props" in handoff

    # 兼容入口 export_handoff 与 export_handoff_state 等价（同字段、同 schema）
    compat = ch.export_handoff(script, chapter_index=2, revision="rev-2",
                               rule_fingerprint="fp-1",
                               exported_at="2026-12-10T17:00:00+08:00")
    assert compat["schema"] == handoff["schema"]
    assert compat["persistent_states"] == handoff["persistent_states"]
    assert compat["source_binding"] == handoff["source_binding"]


def test_persistent_states_deterministic_across_export_time_positive(tmp_path):
    script = _structured_script()
    first = _export(script, exported_at="2026-12-10T17:00:00+08:00")
    second = _export(script, exported_at="2026-12-10T18:30:00+08:00")
    assert first["source_binding"]["exported_at"] != second["source_binding"]["exported_at"]
    assert json.dumps(first["persistent_states"], ensure_ascii=False, sort_keys=True) == \
        json.dumps(second["persistent_states"], ensure_ascii=False, sort_keys=True)


def test_persistent_states_without_structured_fields_is_empty_with_missing_source_negative(
        tmp_path):
    script = _prose_only_script()
    handoff = _export(script, revision="rev-prose")
    states = handoff["persistent_states"]

    assert states["injuries"] == []
    assert states["vehicles"] == []
    assert states["registered_vehicles"] == []
    assert states["prop_owners"] == {"owners": [], "transfers": []}
    missing = states["missing_source"]
    assert missing, "无结构化字段必须显式写 missing_source"
    joined = "；".join(missing)
    assert "states" in joined and "support" in joined and "props" in joined
    # 散文里写着「心口中刃」，但来源不是结构化字段 ⇒ 不猜、不抽取
    assert not states["injuries"]
    assert states["source"]["structured_fields"]["frame_layouts"] is False


# ---------------------------------------------------------------------------
# 2) 旧格式兼容读 + 消费侧阻断
# ---------------------------------------------------------------------------
def test_legacy_handoff_is_readable_but_consumption_is_blocking(tmp_path):
    part, prior, _script, _sha, _handoff = _install_formal_chapter(
        tmp_path, chapter=1, revision="rev-1")
    legacy = {"schema": "step01.chapter_handoff/1", "chapter_index": 1,
              "script_revision": "rev-1", "rule_source_fingerprint": "fp-1",
              "characters": {"角色甲": {"alive": True, "carried_props": []}},
              "lost_props": [], "scene_tail": {"location": "岸边"}}
    _write(prior / CHAPTER_HANDOFF_FILENAME, legacy)

    consumer = part / "chapter_002"
    _write(consumer / "script_result.json", _consumer_script())
    _write_consumer_commit(consumer, "rev-1")

    # 兼容读：旧 /1 交接仍可被入口读取并做入场校验（不会因 schema bump 直接不可读）
    info = ch.load_prior_handoff(consumer)
    assert info["status"] == "loaded", info
    assert ch.check_entry_detailed(info["handoff"], _consumer_script()) == []

    # 消费侧：旧格式缺 source_binding ⇒ hard blocking（不再 advisory / 静默放行）
    problems = ch.prior_handoff_binding_problems(info["handoff"], info["prior_dir"])
    assert problems and problems[0]["code"] == "handoff_source_binding_missing"
    assert problems[0]["severity"] == "visual_risk"
    blocked = check_stale_prior_handoff(consumer)
    assert blocked is not None and blocked["code"] == "handoff_source_binding_missing"
    assert blocked["severity"] == "hard" and blocked["blocking"] is True
    # Step01 下一个消费入口：第 0 秒前置终止（不是等到写稿/发送才发现）
    with pytest.raises(ch.PriorHandoffMissingError) as excinfo:
        ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert excinfo.value.status == "mismatch"
    assert "source_binding" in str(excinfo.value.reason)


def test_legacy_handoff_isolated_package_keeps_read_compatibility(tmp_path):
    """只有交接文件的隔离包（离线审计/测试夹具）保持旧口径：不因缺收据误拦."""
    isolated = tmp_path / "isolated" / "part_01_anon"
    ch1 = isolated / "chapter_001"
    ch2 = isolated / "chapter_002"
    legacy = {"schema": "step01.chapter_handoff/1", "chapter_index": 1,
              "script_revision": "rev-1", "rule_source_fingerprint": "fp-1",
              "characters": {"角色甲": {"alive": True, "carried_props": []}},
              "lost_props": [], "scene_tail": {"location": "岸边"}}
    _write(ch1 / CHAPTER_HANDOFF_FILENAME, legacy)
    ch2.mkdir(parents=True)
    info = ch.load_prior_handoff(ch2)
    assert info["status"] == "loaded"
    assert ch.prior_handoff_binding_problems(info["handoff"], info["prior_dir"]) == []
    assert ch.ensure_prior_handoff_ready(ch2, novel_chapter=2)["status"] == "loaded"


# ---------------------------------------------------------------------------
# 3) 离线重签未重导出：入口/门禁/下游准入三级阻断，重导出后放行
# ---------------------------------------------------------------------------
def test_rule_resign_without_reexport_blocks_entry_gate_and_upstream(tmp_path):
    from shared.publish_txn import verify_handoff_binding
    from shared.quality_gate import QualityGateError, require_prior_handoff_binding
    from shared.quality_gate import require_step01_upstream

    part, prior, script, sha, handoff = _install_formal_chapter(
        tmp_path, chapter=1, revision="rev-1", fingerprint="fp-1")
    consumer = part / "chapter_002"
    consumer_script = _consumer_script("河心")
    _write(consumer / "script_result.json", consumer_script)
    _write_consumer_commit(consumer, "rev-1")

    # 重签前：入口 / 门禁 / downstream 准入均放行
    assert ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)["status"] == "loaded"
    assert ch.handoff_gate_problems(consumer_script, consumer) == []
    assert require_prior_handoff_binding(consumer) is None
    assert verify_handoff_binding(
        handoff, json.loads((prior / "step01_adoption.json").read_text(encoding="utf-8")),
        json.loads((prior / "step01_commit.json").read_text(encoding="utf-8")),
        expected_chapter=1, actual_script_sha256=sha)["ok"] is True

    # 离线重签：规则指纹变化、脚本字节不变；交接没有重导出
    _write(prior / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "rev-1",
        "rule_source_fingerprint": "fp-2"})
    _write(prior / "step01_adoption.json", {
        "script_revision": "rev-1",
        "formal_sha256": {"script_result.json": sha},
        "gate_refresh": {"to_fingerprint": "fp-2"}})

    with pytest.raises(ch.PriorHandoffMissingError) as excinfo:
        ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert excinfo.value.status == "mismatch"
    assert "handoff_binding_rule_fingerprint_mismatch" in str(excinfo.value.reason)

    gate = ch.handoff_gate_problems(consumer_script, consumer)
    assert gate and gate[0]["code"] == "handoff_binding_rule_fingerprint_mismatch"
    assert gate[0]["severity"] == "visual_risk"

    with pytest.raises(QualityGateError) as qexc:
        require_prior_handoff_binding(consumer)
    assert "handoff_binding_rule_fingerprint_mismatch" in str(qexc.value)

    # 重导出（同一正式稿、新规则指纹）后三级恢复放行
    repaired = _export(script, chapter=1, revision="rev-1", fingerprint="fp-2",
                       exported_at="2026-12-10T17:20:00+08:00")
    _write(prior / CHAPTER_HANDOFF_FILENAME, repaired)
    assert ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)["status"] == "loaded"
    assert ch.handoff_gate_problems(consumer_script, consumer) == []
    assert require_prior_handoff_binding(consumer) is None

    # require_step01_upstream 走的也是同一入口（此处只验其交接段：用真实语义门会另需
    # 完整 quality/audit；下游工具若消费本章，前章交接绑定不合格时同样 fail-closed）
    assert callable(require_step01_upstream)


# ---------------------------------------------------------------------------
# 4) 章节内分集 ep_0N：终集交接绑定本集正式稿
# ---------------------------------------------------------------------------
def _install_split_episodes(base: Path):
    part = base / "part_01_anon"
    chapter = part / "chapter_001"
    chapter.mkdir(parents=True, exist_ok=True)
    _write(chapter / "episode_plan.json", {"episode_count": 2})
    _install_formal_chapter(base, chapter=1, episode=1, revision="rev-ep1")
    _part, ep2, _script, _sha, _handoff = _install_formal_chapter(
        base, chapter=1, episode=2, revision="rev-ep2")
    return part, ep2


def test_episode_level_handoff_chain_binds_current_episode_positive(tmp_path):
    part, ep2 = _install_split_episodes(tmp_path)
    consumer = part / "chapter_002" / "ep_01"
    _write(consumer / "script_result.json", _consumer_script("河心"))
    _write_consumer_commit(consumer, "rev-ep2")

    assert ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)["status"] == "loaded"
    assert ch.handoff_gate_problems(_consumer_script("河心"), consumer) == []
    assert check_stale_prior_handoff(consumer) is None

    # 终集重签但交接未重导出：集级消费者同样在入口/门禁被判过期
    _write(ep2 / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "rev-ep2",
        "rule_source_fingerprint": "fp-2"})
    with pytest.raises(ch.PriorHandoffMissingError) as excinfo:
        ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert "handoff_binding_rule_fingerprint_mismatch" in str(excinfo.value.reason)
    blocked = check_stale_prior_handoff(consumer)
    assert blocked is not None
    assert blocked["code"] == "handoff_binding_rule_fingerprint_mismatch"
    assert blocked["severity"] == "hard" and blocked["blocking"] is True


def _write_episode_commit(ep_dir: Path, revision: str, *, prior_revision: str = "",
                          created_at: str = "") -> None:
    """覆写集目录提交清单：可带 prior_handoff_revision / created_at 供链式混版检测用."""
    payload = {"status": "COMMITTED", "script_revision": revision,
               "rule_source_fingerprint": "fp-1"}
    if prior_revision:
        payload["prior_handoff_revision"] = prior_revision
    if created_at:
        payload["created_at"] = created_at
    _write(ep_dir / "step01_commit.json", payload)


def _rerun_episode(base: Path, *, episode: int, revision: str) -> Path:
    """整集重跑：脚本/交接/收据/提交一起换到新 revision（夹具级原子重装）."""
    _part, ep_dir, _script_obj, _sha, _handoff = _install_formal_chapter(
        base, chapter=1, episode=episode, revision=revision)
    return ep_dir


def test_stale_terminal_chain_rejected_after_prior_episode_rerun(tmp_path):
    """P1 分集混版：只重跑 ep_01（revision 变更）后，旧终集 ep_02 不得通过交接。

    ep_02 提交清单记录消费 prior_handoff_revision=rev-ep1；ep_01 重跑到 rev-ep1b 后
    链式绑定断裂 —— 入口第 0 秒 mismatch fail-fast，门禁给 visual_risk。
    """
    part, ep2 = _install_split_episodes(tmp_path)
    _write_episode_commit(ep2, "rev-ep2", prior_revision="rev-ep1")
    consumer = part / "chapter_002" / "ep_01"
    _write_consumer_commit(consumer, "rev-ep2")

    _rerun_episode(tmp_path, episode=1, revision="rev-ep1b")

    with pytest.raises(ch.PriorHandoffMissingError) as excinfo:
        ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert excinfo.value.status == "mismatch"
    assert "ep_02" in str(excinfo.value.reason)
    assert "rev-ep1" in str(excinfo.value.reason)
    problems = ch.handoff_gate_problems(_consumer_script("河心"), consumer)
    assert problems and problems[0]["code"] == "handoff_prior_mismatch"
    assert problems[0]["severity"] == "visual_risk"


def test_terminal_chain_rejected_when_intermediate_handoff_not_reexported(tmp_path):
    """P1 自洽检查：前集重签提交了新 revision，但交接仍是旧版（未重导出）→ 拒收。"""
    part, ep2 = _install_split_episodes(tmp_path)
    ep1 = ep2.parent / "ep_01"
    _write_episode_commit(ep2, "rev-ep2", prior_revision="rev-ep1")
    consumer = part / "chapter_002" / "ep_01"
    _write_consumer_commit(consumer, "rev-ep2")

    _write_episode_commit(ep1, "rev-ep1b")  # 只重签提交，交接/脚本仍是 rev-ep1

    with pytest.raises(ch.PriorHandoffMissingError) as excinfo:
        ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert excinfo.value.status == "mismatch"
    assert "未重导出" in str(excinfo.value.reason)


def test_stale_terminal_chain_rejected_by_timestamp_backstop(tmp_path):
    """P1 时间戳兜底：旧格式清单（缺 prior_handoff_revision）且前集提交晚于终集 → fail-closed。"""
    part, ep2 = _install_split_episodes(tmp_path)
    _write_episode_commit(ep2, "rev-ep2", created_at="2026-12-11T08:00:00+08:00")
    consumer = part / "chapter_002" / "ep_01"
    _write_consumer_commit(consumer, "rev-ep2")

    _rerun_episode(tmp_path, episode=1, revision="rev-ep1b")
    _write_episode_commit(ep2.parent / "ep_01", "rev-ep1b",
                          created_at="2026-12-11T09:00:00+08:00")

    with pytest.raises(ch.PriorHandoffMissingError) as excinfo:
        ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert excinfo.value.status == "mismatch"
    assert "旧格式" in str(excinfo.value.reason)


def test_identical_revision_episode_rerun_keeps_terminal_chain_loaded(tmp_path):
    """P1 防误伤：同 revision 重提交前集（内容不变、时间更晚），链按修订一致放行。"""
    part, ep2 = _install_split_episodes(tmp_path)
    ep1 = ep2.parent / "ep_01"
    _write_episode_commit(ep2, "rev-ep2", prior_revision="rev-ep1")
    consumer = part / "chapter_002" / "ep_01"
    _write_consumer_commit(consumer, "rev-ep2")

    _rerun_episode(tmp_path, episode=1, revision="rev-ep1")  # 同 revision 重跑
    _write_episode_commit(ep1, "rev-ep1", created_at="2026-12-11T23:00:00+08:00")

    loaded = ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert loaded["status"] == "loaded"
    assert check_stale_prior_handoff(consumer) is None


def test_split_compat_path_checks_actual_predecessor(tmp_path, monkeypatch):
    from tools.episode_run import _create_dir_link, _remove_dir_link

    part, ep2 = _install_split_episodes(tmp_path)
    ep1 = ep2.parent / "ep_01"
    ep3 = ep2.parent / "ep_03"
    _write_consumer_commit(ep3, "rev-ep1")
    compat = tmp_path / "compat" / "chapter_001"
    # teardown 必须拆掉 junction：pytest GC 在 Windows 上无法删除目录联接，
    # 残留联接会被隔离成 garbage 目录（含不可读 reparse 点），此后每个 pytest
    # 会话的临时目录清理都会触发 safe-delete bulk guard 报错（2026-12-10 实测）。
    try:
        _create_dir_link(compat, ep3)
        assert check_stale_prior_handoff(compat)["code"] == "stale_prior_handoff"
        monkeypatch.setenv(ch.PRIOR_EPISODE_DIR_ENV, str(ep1))
        assert check_stale_prior_handoff(compat)["code"] == "handoff_prior_identity_mismatch"
        with pytest.raises(ch.PriorHandoffMissingError, match="不是当前章/集的直接前驱"):
            ch.ensure_prior_handoff_ready(ep3, novel_chapter=1)
        monkeypatch.setenv(ch.PRIOR_EPISODE_DIR_ENV, str(ep2))
        _write_consumer_commit(ep3, "rev-ep2")
        assert check_stale_prior_handoff(compat) is None

        monkeypatch.delenv(ch.PRIOR_EPISODE_DIR_ENV)
        _install_formal_chapter(tmp_path, chapter=1, revision="old-unsplit")
        consumer = part / "chapter_002" / "ep_01"
        assert ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)["prior_dir"] == str(ep2)
        _write(ep2.parent / "episode_plan.json", {"episode_count": False})
        with pytest.raises(ch.PriorHandoffMissingError, match="分集计划不可读或集数非法"):
            ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    finally:
        if compat.exists() or compat.is_symlink():
            _remove_dir_link(compat)


def test_partial_split_falls_back_to_committed_whole_chapter_and_recommit_beats_stale_plan(tmp_path):
    """分集交接选择改认正式采纳记录：
    1. 前章已有正式整章，新拆分仅完成 ep_01（无 ep_02 正式提交）→ 仍走整章交接；
    2. 曾有正式终集 ep_02，随后重新正式提交整章（旧 episode_plan.json 残留）→ 改走新整章。
    """
    part, ch1, _script, _sha, _handoff = _install_formal_chapter(
        tmp_path, chapter=1, revision="rev-whole-1")
    _write(ch1 / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "rev-whole-1",
        "rule_source_fingerprint": "fp-1", "created_at": "2026-12-10T10:00:00+08:00"})
    _write(ch1 / "episode_plan.json", {"episode_count": 2})
    _install_formal_chapter(tmp_path, chapter=1, episode=1, revision="rev-ep1")
    consumer = part / "chapter_002"
    _write(consumer / "script_result.json", _consumer_script("河心"))
    _write_consumer_commit(consumer, "rev-whole-1")

    res1 = ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert res1["prior_dir"] == str(ch1)
    assert check_stale_prior_handoff(consumer) is None

    # 完成 ep_02 正式提交后切到终集 ep_02；随后整章重新正式提交（时间更晚），即使残留旧 episode_plan 也切回整章
    _part, ep2, _s2, _sha2, _h2 = _install_formal_chapter(
        tmp_path, chapter=1, episode=2, revision="rev-ep2")
    _write(ep2 / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "rev-ep2",
        "rule_source_fingerprint": "fp-1", "created_at": "2026-12-10T12:00:00+08:00"})
    assert ch.prior_chapter_dir(consumer) == ep2

    _part, ch1, _s_new, _sha_new, _h_new = _install_formal_chapter(
        tmp_path, chapter=1, revision="rev-whole-2")
    _write(ch1 / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "rev-whole-2",
        "rule_source_fingerprint": "fp-1", "created_at": "2026-12-10T14:00:00+08:00"})
    _write_consumer_commit(consumer, "rev-whole-2")
    res2 = ch.ensure_prior_handoff_ready(consumer, novel_chapter=2)
    assert res2["prior_dir"] == str(ch1)
    assert check_stale_prior_handoff(consumer) is None


def test_entry_checks_same_limb_but_does_not_infer_healing_from_omission():
    handoff = _export(_structured_script())
    assert "左臂伤口" in ch.handoff_prompt_block(handoff)
    assert "载具最后观测" in ch.handoff_prompt_block(handoff)
    assert "道具最后观测" in ch.handoff_prompt_block(handoff)
    script = _consumer_script("河心")
    first = script["shots"][0]
    first["frame_layouts"]["ff"] = [_entry("角色甲", states=["右臂完好无伤"])]
    assert ch.check_entry_detailed(handoff, script) == []
    first["frame_layouts"]["ff"][0]["states"] = ["左臂完好无伤"]
    first["lf_desc"] = "数日后，左臂伤口已愈合"
    issues = ch.check_entry_detailed(handoff, script)
    issue, = issues
    assert issue["code"] == "persistent_injury_reset"
    assert issue["frame_id"] == "ff" and issue["severity"] == "hard"
    assert {"shot_id": 1, "field_path": "frame_layouts.ff.0.states"} in issue["repair_targets"]
    first["frame_layouts"]["ff"][0]["states"] = ["双臂无伤"]
    assert ch.check_entry_detailed(handoff, script)[0]["code"] == "persistent_injury_reset"
    first["context_bridge"] = "数日后"
    assert ch.check_entry_detailed(handoff, script) == []
    first["context_bridge"] = "与此同时"
    script_prior = _structured_script()
    script_prior["shots"][0]["frame_layouts"]["lf"][0]["states"] = ["左臂没有伤口"]
    assert ch.check_entry_detailed(_export(script_prior), script) == []

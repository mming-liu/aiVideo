# -*- coding: utf-8 -*-
"""WP3 G4a/G4b（shared 层纯函数）：跨集交接 revision 绑定校验与过期判定.

覆盖：
- `verify_handoff_binding`：binding 与正式收据/提交清单/实际脚本摘要一致 → pass；
  script_sha256 / script_revision / 规则指纹 / 章号 / 集号不一致、缺 binding（旧格式）、
  binding 不完整、提交清单非 COMMITTED、集号无法解析 → 全部 hard blocking；
- `check_stale_prior_handoff`：`chapter_NNN`、`chapter_NNN/ep_0N`、`ep_N` 全形态解析；
  前章重跑（revision 变化）→ `stale_prior_handoff` hard；规则重签未重导出 → binding
  mismatch hard；前章交接缺失/目录名不可解析 → blocking；同集自洽 → None；
- `script_content_sha256` 与 `atomic_dump_json` 落盘字节的 SHA-256 一致（平台换行口径）。

全部离线、匿名夹具；不读 `output/`、不调模型、不写正式产物。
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
    build_source_binding,
    check_stale_prior_handoff,
    script_content_sha256,
    verify_handoff_binding,
)


# ---------------------------------------------------------------------------
# 匿名夹具（人物/道具/地名为占位，不含任何作品词表）
# ---------------------------------------------------------------------------
def _entry(name, *, on=True, props=None, states=None):
    return {"name": name, "on_screen": on, "position": "画中", "pose": "站立",
            "gaze_target": "画前", "props": list(props or []),
            "states": list(states or [])}


def _script(*, revision="rev-1"):
    shot = {
        "index": 1, "location": "甲地", "prompt": "角色甲与角色乙",
        "ff_desc": "角色甲持物站立", "lf_desc": "角色乙接过物件",
        "motion_desc": "前2秒：递交",
        "keyframes": [],
        "frame_layouts": {
            "ff": [_entry("角色甲", props=["物件"]), _entry("角色乙")],
            "lf": [_entry("角色甲"), _entry("角色乙", props=["物件"])],
            "kfs": [],
        },
    }
    return {"script_revision": revision, "shots": [shot],
            "characters": [{"identifier": "角色甲"}, {"identifier": "角色乙"}]}


def _write(path: Path, payload) -> str:
    """按正式写盘口径落 JSON，返回磁盘字节的 SHA-256."""
    import hashlib
    atomic_dump_json(path, payload, ensure_ascii=False, indent=2)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _export_handoff(script, *, chapter=1, revision="rev-1",
                    fingerprint="fp-1", episode=None, exported_at="2026-12-10T17:00:00+08:00"):
    from step01_script_gen.chapter_handoff import export_handoff_state
    return export_handoff_state(
        script, chapter_index=chapter, revision=revision,
        rule_fingerprint=fingerprint, episode_index=episode,
        exported_at=exported_at)


def _install_prior(root: Path, *, chapter=1, episode=None, revision="rev-1",
                   fingerprint="fp-1", handoff=None):
    """构造「上一集正式章」目录：script + handoff + commit + adoption（摘要一致）."""
    part = root / "part_01_anon"
    chapter_dir = part / ("chapter_%03d" % chapter)
    if episode is not None:
        chapter_dir = chapter_dir / ("ep_%02d" % episode)
    chapter_dir.mkdir(parents=True, exist_ok=True)
    script = _script(revision=revision)
    sha = _write(chapter_dir / "script_result.json", script)
    exported = handoff if handoff is not None else _export_handoff(
        script, chapter=chapter, revision=revision,
        fingerprint=fingerprint, episode=episode)
    _write(chapter_dir / CHAPTER_HANDOFF_FILENAME, exported)
    _write(chapter_dir / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": revision,
        "rule_source_fingerprint": fingerprint})
    _write(chapter_dir / "step01_adoption.json", {
        "script_revision": revision,
        "formal_sha256": {"script_result.json": sha},
        "gate_refresh": {"to_fingerprint": fingerprint}})
    return part, chapter_dir, script, exported, sha


def _write_consumer_commit(chapter_dir: Path, prior_revision: str) -> dict:
    chapter_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"status": "COMMITTED", "script_revision": "consumer-rev",
                "prior_handoff_revision": prior_revision}
    _write(chapter_dir / "step01_commit.json", manifest)
    return manifest


# ---------------------------------------------------------------------------
# verify_handoff_binding：正例
# ---------------------------------------------------------------------------
def test_verify_handoff_binding_consistent_positive(tmp_path):
    part, prior, script, handoff, sha = _install_prior(tmp_path)
    receipt = json.loads((prior / "step01_adoption.json").read_text(encoding="utf-8"))
    commit = json.loads((prior / "step01_commit.json").read_text(encoding="utf-8"))

    report = verify_handoff_binding(
        handoff, receipt, commit, expected_chapter=1,
        actual_script_sha256=sha, consumed_revision="rev-1")

    assert report["ok"] is True, report
    assert report["status"] == "consistent"
    assert report["severity"] == ""
    assert report["code"] == ""
    assert report["checks"]["script_revision"]["binding"] == "rev-1"
    assert report["checks"]["script_sha256"]["binding"] == sha
    assert report["checks"]["rule_source_fingerprint"]["binding"] == "fp-1"
    assert report["prior_handoff_revision"] == "rev-1"
    assert report["latest_prior_handoff_revision"] == "rev-1"


def test_verify_handoff_binding_without_receipt_marks_unverified_positive(tmp_path):
    """隔离包只有交接 + 提交清单（无收据/无脚本文件）时不误拦，只记未核."""
    _part, prior, _script_obj, handoff, _sha = _install_prior(tmp_path)
    commit = json.loads((prior / "step01_commit.json").read_text(encoding="utf-8"))

    report = verify_handoff_binding(handoff, None, commit, expected_chapter=1)

    assert report["ok"] is True, report
    assert any("script_sha256" in item for item in report["unverified"])


# ---------------------------------------------------------------------------
# verify_handoff_binding：反例（全部 hard blocking）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("mutate,expected_code,needle", [
    (lambda b: b["source_binding"].update(script_sha256="0" * 64),
     "handoff_binding_script_sha256_mismatch", "script_sha256"),
    (lambda b: b["source_binding"].update(script_revision="rev-old"),
     "handoff_binding_script_revision_mismatch", "script_revision"),
    (lambda b: b["source_binding"].update(rule_source_fingerprint="fp-old"),
     "handoff_binding_rule_fingerprint_mismatch", "rule_source_fingerprint"),
    (lambda b: b["source_binding"].update(chapter=99),
     "handoff_binding_chapter_mismatch", "chapter"),
    (lambda b: b["source_binding"].update(episode="ep_two"),
     "handoff_episode_unparseable", "episode"),
    (lambda b: b["source_binding"].pop("script_sha256"),
     "handoff_source_binding_incomplete", "script_sha256"),
])
def test_verify_handoff_binding_tampered_is_blocking_negative(
        tmp_path, mutate, expected_code, needle):
    part, prior, _script_obj, handoff, sha = _install_prior(tmp_path)
    receipt = json.loads((prior / "step01_adoption.json").read_text(encoding="utf-8"))
    commit = json.loads((prior / "step01_commit.json").read_text(encoding="utf-8"))
    tampered = json.loads(json.dumps(handoff))
    mutate(tampered)

    report = verify_handoff_binding(
        tampered, receipt, commit, expected_chapter=1,
        actual_script_sha256=sha, consumed_revision="rev-1")

    assert report["ok"] is False, report
    assert report["severity"] == "hard" and report["status"] == "blocking"
    assert report["code"] == expected_code, report
    assert needle in report["reason"], report


def test_verify_handoff_binding_legacy_missing_binding_is_blocking_negative(tmp_path):
    part, prior, _script_obj, handoff, sha = _install_prior(tmp_path)
    legacy = {
        "schema": "step01.chapter_handoff/1", "chapter_index": 1,
        "script_revision": "rev-1", "rule_source_fingerprint": "fp-1",
        "characters": {}, "lost_props": [], "scene_tail": {"location": ""},
    }
    receipt = json.loads((prior / "step01_adoption.json").read_text(encoding="utf-8"))
    commit = json.loads((prior / "step01_commit.json").read_text(encoding="utf-8"))

    report = verify_handoff_binding(legacy, receipt, commit, expected_chapter=1,
                                    actual_script_sha256=sha)

    assert report["ok"] is False and report["severity"] == "hard"
    assert report["code"] == "handoff_source_binding_missing", report
    assert "source_binding" in report["reason"]


def test_verify_handoff_binding_previous_commit_not_committed_is_blocking_negative(tmp_path):
    part, prior, _script_obj, handoff, sha = _install_prior(tmp_path)
    receipt = json.loads((prior / "step01_adoption.json").read_text(encoding="utf-8"))
    commit = json.loads((prior / "step01_commit.json").read_text(encoding="utf-8"))
    commit["status"] = "BLOCK"

    report = verify_handoff_binding(handoff, receipt, commit, expected_chapter=1,
                                    actual_script_sha256=sha)

    assert report["ok"] is False
    assert report["code"] == "handoff_prior_commit_not_committed", report


def test_verify_handoff_binding_episode_mismatch_is_blocking_negative(tmp_path):
    part, chapter_dir, script, handoff, sha = _install_prior(
        tmp_path, chapter=1, episode=2, revision="rev-ep2")
    receipt = json.loads((chapter_dir / "step01_adoption.json").read_text(encoding="utf-8"))
    commit = json.loads((chapter_dir / "step01_commit.json").read_text(encoding="utf-8"))

    report = verify_handoff_binding(handoff, receipt, commit, expected_chapter=1,
                                    expected_episode="ep_01",
                                    actual_script_sha256=sha)

    assert report["ok"] is False
    assert report["code"] == "handoff_binding_episode_mismatch", report


# ---------------------------------------------------------------------------
# 落盘字节口径
# ---------------------------------------------------------------------------
def test_script_content_sha256_matches_dumped_file_positive(tmp_path):
    script = _script()
    path = tmp_path / "script_result.json"
    sha = _write(path, script)
    assert script_content_sha256(script) == sha
    # 内容变化后摘要必须变化（不是常数/空实现）
    script["shots"][0]["location"] = "乙地"
    assert script_content_sha256(script) != sha


def test_build_source_binding_episode_normalization_positive():
    script = _script()
    for raw, expected in ((1, "ep_01"), ("ep_1", "ep_01"), ("ep_10", "ep_10"),
                          (None, None)):
        binding = build_source_binding(
            script, revision="r", rule_fingerprint="fp-1", chapter=2,
            exported_at="2026-12-10T17:00:00+08:00", episode=raw)
        assert binding["episode"] == expected
        assert binding["chapter"] == 2
    with pytest.raises(ValueError):
        build_source_binding(script, revision="r", rule_fingerprint="fp",
                             chapter=2, episode="第二集")


# ---------------------------------------------------------------------------
# check_stale_prior_handoff：章级全形态
# ---------------------------------------------------------------------------
def test_check_stale_prior_handoff_first_chapter_none_positive(tmp_path):
    ch1 = tmp_path / "part_01_anon" / "chapter_001"
    ch1.mkdir(parents=True)
    assert check_stale_prior_handoff(ch1) is None


def test_check_stale_prior_handoff_consistent_is_none_positive(tmp_path):
    part, prior, _script_obj, handoff, _sha = _install_prior(tmp_path)
    consumer = part / "chapter_002"
    _write_consumer_commit(consumer, "rev-1")

    assert check_stale_prior_handoff(consumer) is None


def test_check_stale_prior_handoff_unconsumed_prior_is_none_positive(tmp_path):
    part, _prior, _script_obj, _handoff, _sha = _install_prior(tmp_path)
    consumer = part / "chapter_002"
    _write_consumer_commit(consumer, "")

    assert check_stale_prior_handoff(consumer) is None


def test_check_stale_prior_handoff_rerun_is_hard_blocking_negative(tmp_path):
    part, prior, _script_obj, _handoff, _sha = _install_prior(tmp_path)
    consumer = part / "chapter_002"
    manifest = _write_consumer_commit(consumer, "rev-1")

    # 前章重跑成 rev-2（脚本/收据/提交/交接一起更新）
    script2 = _script(revision="rev-2")
    sha2 = _write(prior / "script_result.json", script2)
    handoff2 = _export_handoff(script2, revision="rev-2")
    _write(prior / CHAPTER_HANDOFF_FILENAME, handoff2)
    _write(prior / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "rev-2",
        "rule_source_fingerprint": "fp-1"})
    _write(prior / "step01_adoption.json", {
        "script_revision": "rev-2",
        "formal_sha256": {"script_result.json": sha2},
        "gate_refresh": {"to_fingerprint": "fp-1"}})

    stale = check_stale_prior_handoff(consumer, manifest)

    assert stale is not None, "前章重跑后必须检出 stale_prior_handoff"
    assert stale["code"] == "stale_prior_handoff"
    assert stale["severity"] == "hard" and stale["blocking"] is True
    assert stale["prior_handoff_revision"] == "rev-1"
    assert stale["latest_prior_handoff_revision"] == "rev-2"
    assert "stale_prior_handoff" in stale["message"]


def test_check_stale_prior_handoff_rule_resign_without_reexport_is_blocking_negative(tmp_path):
    """前章只离线重签规则指纹（脚本字节不变），交接未重导出 ⇒ binding mismatch hard."""
    part, prior, _script_obj, _handoff, sha = _install_prior(
        tmp_path, revision="rev-1", fingerprint="fp-1")
    consumer = part / "chapter_002"
    _write_consumer_commit(consumer, "rev-1")

    _write(prior / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "rev-1",
        "rule_source_fingerprint": "fp-2"})
    _write(prior / "step01_adoption.json", {
        "script_revision": "rev-1",
        "formal_sha256": {"script_result.json": sha},
        "gate_refresh": {"to_fingerprint": "fp-2"}})

    blocked = check_stale_prior_handoff(consumer)
    assert blocked is not None
    assert blocked["code"] == "handoff_binding_rule_fingerprint_mismatch", blocked
    assert blocked["severity"] == "hard" and blocked["blocking"] is True

    # 离线重导出后恢复自洽
    handoff2 = _export_handoff(_script(revision="rev-1"), revision="rev-1",
                               fingerprint="fp-2",
                               exported_at="2026-12-10T17:30:00+08:00")
    _write(prior / CHAPTER_HANDOFF_FILENAME, handoff2)
    assert check_stale_prior_handoff(consumer) is None


def test_check_stale_prior_handoff_script_tamper_is_blocking_negative(tmp_path):
    """正式脚本字节被改写但交接/收据没跟上 ⇒ script_sha256 mismatch hard（防手工改稿）."""
    part, prior, _script_obj, _handoff, _sha = _install_prior(tmp_path)
    consumer = part / "chapter_002"
    _write_consumer_commit(consumer, "rev-1")

    tampered = _script()
    tampered["shots"][0]["location"] = "丙地"
    _write(prior / "script_result.json", tampered)

    blocked = check_stale_prior_handoff(consumer)
    assert blocked is not None
    assert blocked["code"] == "handoff_binding_script_sha256_mismatch", blocked


def test_check_stale_prior_handoff_legacy_handoff_is_blocking_negative(tmp_path):
    part, prior, _script_obj, _handoff, _sha = _install_prior(tmp_path)
    consumer = part / "chapter_002"
    _write_consumer_commit(consumer, "rev-1")
    legacy = {"schema": "step01.chapter_handoff/1", "chapter_index": 1,
              "script_revision": "rev-1", "rule_source_fingerprint": "fp-1",
              "characters": {}, "lost_props": [], "scene_tail": {"location": ""}}
    _write(prior / CHAPTER_HANDOFF_FILENAME, legacy)

    blocked = check_stale_prior_handoff(consumer)
    assert blocked is not None
    assert blocked["code"] == "handoff_source_binding_missing", blocked
    assert blocked["prior_handoff_revision"] == "rev-1"


def test_check_stale_prior_handoff_missing_prior_after_consumption_is_blocking_negative(tmp_path):
    part, prior, _script_obj, _handoff, _sha = _install_prior(tmp_path)
    consumer = part / "chapter_002"
    _write_consumer_commit(consumer, "rev-1")
    (prior / CHAPTER_HANDOFF_FILENAME).unlink()

    blocked = check_stale_prior_handoff(consumer)
    assert blocked is not None
    assert blocked["code"] == "handoff_prior_missing", blocked


def test_check_stale_prior_handoff_unparseable_scope_is_blocking_negative(tmp_path):
    part = tmp_path / "part_01_anon"
    for name in ("chapter_2", "ep_two", "ep_0"):
        scope = part / name
        scope.mkdir(parents=True, exist_ok=True)
        blocked = check_stale_prior_handoff(scope)
        assert blocked is not None, name
        assert blocked["code"] in ("handoff_chapter_unparseable",
                                   "handoff_episode_unparseable"), (name, blocked)
        assert blocked["severity"] == "hard" and blocked["blocking"] is True


# ---------------------------------------------------------------------------
# check_stale_prior_handoff：章节内分集 / 集级全形态
# ---------------------------------------------------------------------------
def _install_split_prior(root: Path, *, episode_count=2, revision="rev-ep2"):
    """chapter_001 拆成 ep_01/ep_02（带 episode_plan），终集 ep_02 为章末交接."""
    part = root / "part_01_anon"
    chapter = part / "chapter_001"
    chapter.mkdir(parents=True)
    _write(chapter / "episode_plan.json", {"episode_count": episode_count})
    for ep in range(1, episode_count + 1):
        ep_dir = chapter / ("ep_%02d" % ep)
        ep_revision = revision if ep == episode_count else "rev-ep1"
        _install_prior(root, chapter=1, episode=ep, revision=ep_revision)
    return part, chapter / ("ep_%02d" % episode_count)


def test_check_stale_prior_handoff_chapter_tracks_final_episode_positive(tmp_path):
    part, prior_ep2 = _install_split_prior(tmp_path)
    consumer = part / "chapter_002"
    _write_consumer_commit(consumer, "rev-ep2")

    assert check_stale_prior_handoff(consumer) is None


def test_check_stale_prior_handoff_episode_level_chain_positive(tmp_path):
    part, prior_ep2 = _install_split_prior(tmp_path)
    consumer = part / "chapter_002" / "ep_01"
    _write_consumer_commit(consumer, "rev-ep2")

    assert check_stale_prior_handoff(consumer) is None


def test_check_stale_prior_handoff_episode_rerun_is_blocking_negative(tmp_path):
    part, _prior_ep2 = _install_split_prior(tmp_path)
    consumer = part / "chapter_002" / "ep_01"
    _write_consumer_commit(consumer, "rev-ep2")

    # 终集 ep_02 重跑：脚本/交接/收据/提交一起到 rev-ep3
    ep2 = part / "chapter_001" / "ep_02"
    script2 = _script(revision="rev-ep3")
    sha2 = _write(ep2 / "script_result.json", script2)
    _write(ep2 / CHAPTER_HANDOFF_FILENAME,
           _export_handoff(script2, chapter=1, revision="rev-ep3", episode=2))
    _write(ep2 / "step01_commit.json", {
        "status": "COMMITTED", "script_revision": "rev-ep3",
        "rule_source_fingerprint": "fp-1"})
    _write(ep2 / "step01_adoption.json", {
        "script_revision": "rev-ep3",
        "formal_sha256": {"script_result.json": sha2},
        "gate_refresh": {"to_fingerprint": "fp-1"}})

    stale = check_stale_prior_handoff(consumer)
    assert stale is not None
    assert stale["code"] in ("stale_prior_handoff",), stale
    assert stale["severity"] == "hard"
    assert stale["prior_handoff_revision"] == "rev-ep2"
    assert stale["latest_prior_handoff_revision"] == "rev-ep3"


def test_check_stale_prior_handoff_episode_binding_mismatch_is_blocking_negative(tmp_path):
    part = tmp_path / "part_01_anon"
    chapter = part / "chapter_001"
    chapter.mkdir(parents=True)
    _write(chapter / "episode_plan.json", {"episode_count": 2})
    _install_prior(tmp_path, chapter=1, episode=1, revision="rev-ep1")
    # ep_02 目录里的交接却绑定 episode=ep_01（层级/身份不一致）
    _install_prior(tmp_path, chapter=1, episode=2, revision="rev-ep2")
    ep2 = chapter / "ep_02"
    wrong = _export_handoff(_script(revision="rev-ep2"), chapter=1,
                            revision="rev-ep2", episode=1)
    _write(ep2 / CHAPTER_HANDOFF_FILENAME, wrong)
    consumer = part / "chapter_002" / "ep_01"
    _write_consumer_commit(consumer, "rev-ep2")

    blocked = check_stale_prior_handoff(consumer)
    assert blocked is not None
    assert blocked["code"] == "handoff_binding_episode_mismatch", blocked

# -*- coding: utf-8 -*-
"""tools/output_index/：只读索引的分区、Top N 窗口、原图/派生标注与零副作用（G3）。

夹具全部由本文件在 tmp_path 内构造，使用匿名样本名，不依赖现场 output/。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools import output_index as oi  # noqa: E402

NOW = datetime(2026, 11, 29, 23, 0, 0)
NOW_TS = NOW.timestamp()
NOVEL = "样本小说"


def _png(path: Path, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + path.name.encode("utf-8"))
    os.utime(path, (mtime, mtime))
    return path


def _json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _build(base: Path) -> Path:
    root = base / NOVEL
    portrait = _png(root / "global" / "characters_bank" / "甲" / "base.png", NOW_TS - 86400 * 3)
    _json(root / "global" / "characters_bank" / "characters_bank.json", {
        "characters": {"甲": {"asset_id": "C01", "video_style": "gufeng", "portraits": {
            "base": {"path": str(portrait)},
            "side": {"path": str(root / "global" / "characters_bank" / "甲" / "side.png")},
        }}},
    })
    chapter = root / "part_01_样本部" / "chapter_001"
    _json(chapter / "script_result.json", {"shots": [{"index": 1}, {"index": 2}, {"index": 3}]})
    _json(chapter / "step01_adoption.json", {"status": "adopted_and_verified"})
    shot1 = chapter / "vimax_working" / "shots" / "1"
    _png(shot1 / "first_frame.png", NOW_TS - 7200)
    (shot1 / ".lock_frame_first_frame").write_text("", encoding="utf-8")
    _png(chapter / "images" / "shot_2_ff.png", NOW_TS - 7300)
    # 17 张近 24 小时内的新图（Top 15 应截断），1 张 3 天前的旧图（应排除）
    for i in range(17):
        _png(chapter / "images" / f"recent_{i:02d}.png", NOW_TS - 60 * (i + 1))
    _png(chapter / "images" / "old_stale.png", NOW_TS - 86400 * 3)
    return root


def _snapshot(base: Path) -> dict:
    snap = {}
    for dirpath, _d, files in os.walk(base):
        for name in files:
            p = Path(dirpath) / name
            st = p.stat()
            snap[str(p)] = (st.st_size, st.st_mtime_ns)
    return snap


def _top_section(text: str) -> str:
    start = text.index("## 最近 24 小时")
    return text[start:text.index("## 全局肖像库")]


def test_index_sections_top_window_and_labels(tmp_path):
    base = tmp_path / "out"
    _build(base)
    before = _snapshot(base)

    rc = oi.main(["--output-base", str(base), "--novel", NOVEL, "--now", NOW.isoformat()])

    assert rc == 0
    index = base / "INDEX.md"
    assert index.is_file()
    text = index.read_text(encoding="utf-8")
    # 分区顺序：置顶最近产物，其后肖像库与分镜
    assert text.index("## 最近 24 小时") < text.index("## 全局肖像库") < text.index("## 当前章节分镜")

    top = _top_section(text)
    top_rows = [ln for ln in top.splitlines() if ln.startswith("| ") and not ln.startswith("| #") and not ln.startswith("| ---")]
    assert len(top_rows) == 15
    assert "recent_00.png" in top and "recent_14.png" in top
    assert "recent_15.png" not in top and "recent_16.png" not in top
    assert "old_stale.png" not in top
    # 时间倒序：最新的 recent_00 在 recent_14 之前出现
    assert top.index("recent_00.png") < top.index("recent_14.png")
    assert "派生副本" in top

    portraits = text[text.index("## 全局肖像库"):text.index("## 当前章节分镜")]
    assert "| 甲 | C01 | gufeng | base |" in portraits
    assert "| 甲 | C01 | gufeng | side |" in portraits and "缺失" in portraits

    chapter_part = text[text.index("## 当前章节分镜"):]
    shot1_line = [ln for ln in chapter_part.splitlines() if ln.startswith("| 1 |")][0]
    # 首帧有锁标记；无尾帧时尾帧 QC/锁帧显示 "—"（不得误报为未锁）
    assert "原图·分镜" in shot1_line and "| 已锁 | — |" in shot1_line
    assert "qc_not_run(no_sidecar)" in shot1_line
    shot2_line = [ln for ln in chapter_part.splitlines() if ln.startswith("| 2 |")][0]
    assert "派生副本" in shot2_line
    assert "另有 1 镜尚无首帧、尾帧或视频" in chapter_part
    assert "adopted_and_verified" in chapter_part

    # 只新增 INDEX.md，其余文件大小与 mtime 完全不变（纯只读扫描）
    after = _snapshot(base)
    assert set(after) - set(before) == {str(index)}
    assert all(after[k] == before[k] for k in before)


def test_dry_run_writes_nothing(tmp_path, capsys):
    base = tmp_path / "out"
    _build(base)
    before = _snapshot(base)

    rc = oi.main(["--output-base", str(base), "--novel", NOVEL, "--now", NOW.isoformat(), "--dry-run"])

    assert rc == 0
    assert "最近 24 小时" in capsys.readouterr().out
    assert not (base / "INDEX.md").exists()
    assert _snapshot(base) == before


def test_missing_novel_exits_2(tmp_path):
    base = tmp_path / "out"
    base.mkdir()
    assert oi.main(["--output-base", str(base), "--novel", "不存在"]) == 2
    assert not (base / "INDEX.md").exists()


def test_root_compliance_flags_stray_entries_and_lists_exceptions(tmp_path):
    base = tmp_path / "out"
    _build(base)
    (base / "随手截图.png").write_bytes(b"x")
    (base / "scratch_test_dir").mkdir()
    (base / "step01_ab").mkdir()

    violations, exceptions = oi.root_compliance(base)

    assert violations == ["scratch_test_dir", "随手截图.png"]
    assert [name for name, _why in exceptions] == ["step01_ab"]
    rc = oi.main(["--output-base", str(base), "--novel", NOVEL, "--now", NOW.isoformat()])
    assert rc == 0
    text = (base / "INDEX.md").read_text(encoding="utf-8")
    assert "随手截图.png" in text[text.index("## output/ 根目录合规"):]


def test_root_compliance_accepts_every_novel_directory(tmp_path):
    """同根下两部合法小说都不得报违规，不以当前选择的小说为唯一合法作品。"""
    base = tmp_path / "out"
    _build(base)
    other = base / "样本小说B" / "part_01_样本部"
    other.mkdir(parents=True)
    (base / "样本小说C").mkdir()  # 无 global/ 与 part_* 子目录：不是小说目录
    violations, _ = oi.root_compliance(base)
    assert violations == ["样本小说C"]


def test_unreadable_directory_is_reported_not_crashing(tmp_path, monkeypatch):
    """复核 P2：ACL 拒绝目录不能让合规检查整体崩溃，应记为违规条目。"""
    base = tmp_path / "out"
    _build(base)
    locked = base / "受限目录"
    locked.mkdir()
    real_iterdir = Path.iterdir

    def guarded(self):
        if self == locked:
            raise PermissionError("denied (test)")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", guarded)
    violations, _ = oi.root_compliance(base)
    assert "受限目录" in violations
    assert oi.is_novel_dir(locked) is False


def test_experiment_shot_frame_is_not_labelled_original(tmp_path):
    """实验区内的 vimax_working/shots 帧必须归为候选/实验，不能冒充正式原图。"""
    root = tmp_path / NOVEL
    frame = root / "part_01" / "chapter_001" / "_enhancement" / "test" / "vimax_working" / "shots" / "1" / "first_frame.png"
    assert oi.classify(frame, root) == "候选/实验"
    frame2 = root / "part_01" / "chapter_001" / "_production" / "x" / "vimax_working" / "shots" / "2" / "last_frame.png"
    assert oi.classify(frame2, root) == "候选/实验"


def test_classify_separates_original_derived_and_candidate(tmp_path):
    root = tmp_path / NOVEL
    cases = {
        "global/characters_bank/甲/base.png": "原图·全局库",
        "part_01/chapter_001/vimax_working/shots/2/first_frame.png": "原图·分镜",
        "part_01/chapter_001/images/shot_2_ff.png": "派生副本",
        "part_01/chapter_001/vimax_working/portrait_crops/甲_side.png": "派生副本",
        "part_01/chapter_001/_production/x/y.png": "候选/实验",
        "part_01/chapter_001/notes/z.png": "其他",
    }
    for rel, expected in cases.items():
        assert oi.classify(root / rel, root) == expected, rel

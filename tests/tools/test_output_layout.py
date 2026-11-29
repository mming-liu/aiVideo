# -*- coding: utf-8 -*-
"""输出根防回退（G4，2026-11-29）.

- 未设置 OUTPUT_BASE 时，默认输出根必须是 `<项目根>/output`（与 .env.content 生效值一致），
  不得再回到已退役的 `output/video`；正式产物锚点 `default_output_base()` 同理。
- 代码（非注释、非 docstring）里不得再出现 `"output" / "video"` 拼接或 `output/video` 字符串常量。
  历史说明只允许出现在注释与 docstring 中。
夹具与扫描全部内存完成，不写任何文件。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared import paths  # noqa: E402

SCAN_DIRS = ("tools", "shared", "step01_script_gen", "step02a_frame_gen", "step02_video_gen",
             "step02b_video_gen", "step03_tts_audio", "step04_merge", "tts", "_text_gen",
             "_image_gen", "_video_gen", "vimax", "tests")
SCAN_FILES = ("conftest.py",)
SELF = Path(__file__).resolve()


def _code_files():
    for d in SCAN_DIRS:
        base = _ROOT / d
        if base.is_dir():
            yield from base.rglob("*.py")
    for f in SCAN_FILES:
        yield _ROOT / f


def _docstring_nodes(tree: ast.AST) -> set[int]:
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                skip.add(id(body[0].value))
    return skip


def _legacy_hits(path: Path) -> list[int]:
    # utf-8-sig：项目中部分文件带 BOM，ast 不接受 BOM 字符
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    doc = _docstring_nodes(tree)
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc:
            if "output/video" in node.value:
                lines.append(node.lineno)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            # 拼接链 ... / "output" / "video" / ... 中相邻两段
            for left, right in ((node.left, node.right),):
                if isinstance(left, ast.Constant) and left.value == "output" \
                        and isinstance(right, ast.Constant) and right.value == "video":
                    lines.append(node.lineno)
    # 链式 `a / "output" / "video"` 以左结合树出现，上面的检查覆盖 left=Constant 的情形；
    # 这里再兜底检查 BinOp.left 为 `… / "output"` 且 right 为 "video" 的情形。
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) \
                and isinstance(node.right, ast.Constant) and node.right.value == "video" \
                and isinstance(node.left, ast.BinOp) and isinstance(node.left.op, ast.Div) \
                and isinstance(node.left.right, ast.Constant) and node.left.right.value == "output":
            lines.append(node.lineno)
    return sorted(set(lines))


def test_default_output_base_is_output_not_video(monkeypatch):
    monkeypatch.delenv("OUTPUT_BASE", raising=False)
    assert paths.DEFAULT_OUTPUT_BASE_REL == "./output"
    assert paths._output_base() == _ROOT / "output"
    assert paths.default_output_base() == _ROOT / "output"
    assert paths.default_output_base().name == "output"


def test_env_content_output_base_matches_default():
    text = (_ROOT / ".env.content").read_text(encoding="utf-8")
    values = [ln.split("=", 1)[1].strip() for ln in text.splitlines()
              if ln.strip().startswith("OUTPUT_BASE=")]
    assert values, "OUTPUT_BASE 应在 .env.content 中显式声明"
    assert values[-1] == paths.DEFAULT_OUTPUT_BASE_REL


def test_no_code_references_retired_output_video():
    offenders = {}
    for path in _code_files():
        if not path.is_file() or path.resolve() == SELF:
            continue
        hits = _legacy_hits(path)
        if hits:
            offenders[path.relative_to(_ROOT).as_posix()] = hits
    assert not offenders, f"仍有代码引用已退役的 output/video：{offenders}"


@pytest.mark.parametrize("snippet", [
    'ROOT / "output" / "video" / "x"',
    '(ROOT / "output" / "video")',
    'os.getenv("OUTPUT_BASE", "./output/video")',
])
def test_guard_detects_legacy_patterns(tmp_path, snippet):
    """判别力自检：扫描器必须能识别被禁的写法（不依赖仓库现状）。"""
    probe = tmp_path / "probe.py"
    probe.write_text(f"import os\nROOT = None\nx = {snippet}\n", encoding="utf-8")
    assert _legacy_hits(probe), snippet


def test_guard_ignores_comments_and_docstrings(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text('"""历史：output/video 已退役。"""\n'
                     '# 旧写法 ROOT / "output" / "video"\n'
                     'def f():\n    """也别写 output/video。"""\n    return 1\n', encoding="utf-8")
    assert _legacy_hits(probe) == []

# -*- coding: utf-8 -*-
"""WP5-3：Step01 帧率硬编码 24.0 → shared.media_contract.MERGE_FPS（单一事实源）.

背景（2026-12-10 WP5 去硬编码）：`timecode.py` / `constraints/runtime_extend.py` /
`quality_issues.py` 在函数默认参数、fallback 与局部赋值里各写一份 24.0；改
`RENDER_FPS`（合并/动效真实帧率）后 Step01 时间轴不会跟随。现在统一取
``shared.media_contract.MERGE_FPS``（由 ``shared.config.RENDER_FPS`` 决定，默认 24）。

本文件锁定：
1. AST 扫描：WP5 范围内的三个文件不再出现裸 24/24.0 帧率字面量；
2. 范围外仍存在的历史裸值只允许出现在**显式白名单**里（阈值写清，只降不增）；
3. 默认值与「显式 fps=24.0」举动的数值结果逐位等价；
4. RENDER_FPS 环境变量能真实贯通到 Step01 默认值（不再是第二份 24）。

白名单口径：`orchestrator/scoring.py` 与 `orchestrator/regen.py` 的 fps 兜底
原按**文件:次数上限**挂账（WP5 收尾工单 2026-12-10 已清零：两处
`script.get("fps", 24)` / `fps or 24` 均改读 ``MERGE_FPS``），白名单随之下调为空——
新增任何文件/任何裸值都判失败。
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.media_contract import MERGE_FPS  # noqa: E402

_FPS_VALUE = (24, 24.0)

#: WP5 范围内必须归零的文件。
_IN_SCOPE_FILES = (
    "step01_script_gen/timecode.py",
    "step01_script_gen/constraints/runtime_extend.py",
    "step01_script_gen/quality_issues.py",
    "shared/style_prefix.py",
)

#: 范围外历史裸 24 帧率 —— 文件相对路径 → 允许出现次数（只降不增）。
#: WP5 收尾（2026-12-10）已把 scoring.py(1)/regen.py(2) 清零，白名单降为空。
_OUT_OF_SCOPE_ALLOWLIST: dict = {}


def _is_fps_numeric(node) -> bool:
    return (isinstance(node, ast.Constant)
            and not isinstance(node.value, bool)
            and node.value in _FPS_VALUE)


def _fps_literals(source: str) -> list[tuple[int, str]]:
    """源码里所有「fps 语义」的裸 24/24.0 字面量 → [(行号, 类别)].

    只认以下几类**帧率语义**位置（注释/无关数值自然不在 AST 里）：
      * 形参名为 fps 的默认值；
      * ``xxx.get("fps", 24)`` 的默认值；
      * ``fps = 24`` / ``_fps = 24.0`` 赋值；
      * ``fps or 24`` / ``_fps or 24.0`` 的 fallback。
    """
    tree = ast.parse(source)
    hits: list[tuple[int, str]] = []
    fps_names = {"fps", "_fps"}

    def _or_left_has_fps(node) -> bool:
        return any(isinstance(sub, ast.Name) and sub.id in fps_names
                   for sub in ast.walk(node))

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            positional = list(args.posonlyargs) + list(args.args)
            for arg, default in zip(positional[len(positional) - len(args.defaults):],
                                    args.defaults):
                if arg.arg in fps_names and _is_fps_numeric(default):
                    hits.append((getattr(default, "lineno", node.lineno),
                                 f"default:{arg.arg}"))
        elif isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == "get"
                    and len(node.args) >= 2
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "fps"
                    and _is_fps_numeric(node.args[1])):
                hits.append((node.args[1].lineno, "dict-get:fps"))
        elif isinstance(node, ast.Assign) and _is_fps_numeric(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in fps_names:
                    hits.append((node.lineno, f"assign:{target.id}"))
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            if node.values and _is_fps_numeric(node.values[-1]):
                left = node.values[:-1]
                if any(_or_left_has_fps(part) for part in left):
                    hits.append((node.values[-1].lineno, "fallback:or"))
    return sorted(set(hits))


def _py_files_under_step01() -> list[Path]:
    return sorted((_ROOT / "step01_script_gen").rglob("*.py"))


# ---------------------------------------------------------------------------
# 1) WP5 范围：裸帧率字面量归零
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rel", _IN_SCOPE_FILES)
def test_no_bare_fps_literals_in_wp5_files(rel):
    source = (_ROOT / rel).read_text(encoding="utf-8")
    hits = _fps_literals(source)
    assert hits == [], f"{rel} 仍有裸帧率字面量: {hits}"


# ---------------------------------------------------------------------------
# 2) 全 Step01 扫描：只允许白名单内的历史裸值（阈值写清，只降不增）
# ---------------------------------------------------------------------------

def test_step01_bare_fps_literals_are_within_declared_allowlist():
    offenders: dict[str, int] = {}
    for path in _py_files_under_step01():
        rel = path.relative_to(_ROOT).as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            hits = _fps_literals(source)
        except (OSError, SyntaxError):
            continue
        if hits:
            offenders[rel] = len(hits)
    assert offenders == _OUT_OF_SCOPE_ALLOWLIST, (
        "Step01 裸帧率字面量超出白名单——新增文件/次数必须改为 MERGE_FPS，"
        f"当前={offenders}，白名单={_OUT_OF_SCOPE_ALLOWLIST}")


# ---------------------------------------------------------------------------
# 3) 单一事实源：三个模块的默认值来自 MERGE_FPS，且数值行为等价
# ---------------------------------------------------------------------------

def test_step01_fps_defaults_come_from_media_contract():
    from step01_script_gen import timecode
    from step01_script_gen.constraints import runtime_extend

    assert timecode._MERGE_FPS is MERGE_FPS
    assert runtime_extend._MERGE_FPS is MERGE_FPS
    from step01_script_gen import quality_issues
    assert quality_issues._MERGE_FPS is MERGE_FPS

    hook_default = timecode.derive_hook_duration.__defaults__
    assert hook_default == (float(MERGE_FPS),), hook_default
    align_default = runtime_extend._align_frame_duration.__defaults__
    assert align_default == (float(MERGE_FPS),), align_default


@pytest.mark.parametrize("seconds", [3.0, 4.8, 5.0, 7.2, 8.0])
def test_frame_alignment_behavior_equivalent_to_explicit_24fps(seconds):
    """默认帧率与旧写死 24.0 的行为逐位一致（默认配置下行为不变）."""
    from step01_script_gen import timecode
    from step01_script_gen.constraints import runtime_extend

    legacy = timecode._align_frame_duration(seconds, 24.0)
    assert timecode._align_frame_duration(seconds, MERGE_FPS) == legacy
    assert runtime_extend._align_frame_duration(seconds, MERGE_FPS) == legacy


def test_hook_duration_behavior_equivalent_to_explicit_24fps():
    from step01_script_gen import timecode

    hook = {"motion_desc": "前2秒抬手，2-4秒挥下", "duration_sec": 3.2,
            "narration_segment": "走！"}
    legacy = timecode.derive_hook_duration(hook, 24.0)
    assert timecode.derive_hook_duration(hook, MERGE_FPS) == legacy
    assert timecode.derive_hook_duration(dict(hook)) == legacy


# ---------------------------------------------------------------------------
# 4) RENDER_FPS 真实贯通（不再是第二份 24）
# ---------------------------------------------------------------------------

def test_render_fps_env_flows_into_step01_defaults():
    code = (
        "from shared.media_contract import MERGE_FPS;"
        "from shared.style_prefix import _GLOBAL_RENDER_DEFAULTS, get_global_render_config;"
        "from step01_script_gen import timecode, quality_issues;"
        "from step01_script_gen.constraints import runtime_extend;"
        "print(MERGE_FPS, quality_issues._MERGE_FPS,"
        " timecode.derive_hook_duration.__defaults__[0],"
        " runtime_extend._align_frame_duration.__defaults__[0],"
        " _GLOBAL_RENDER_DEFAULTS['fps'],"
        " get_global_render_config()['fps'])"
    )
    env = {**os.environ, "RENDER_FPS": "30", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run([sys.executable, "-c", code], cwd=str(_ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)
    assert proc.returncode == 0, proc.stderr[-800:]
    values = proc.stdout.split()
    assert values == ["30", "30", "30.0", "30.0", "30", "30"], values

# -*- coding: utf-8 -*-
"""红果平台专属判据退役（2026-12-05）.

退役范围（`chore/step01-retire-redguo` 第一批）：
  · 约束 `redguo_scene_char_limit`（场景 ≤3 / 人物 ≤4）——只 record_violation、
    无确定性修复能力，留在链上等于每轮重报同一个 HARD；
  · `validation._check_redguo_standard` 里的 ③场景数 / ④人物数 / ⑤末镜禁闭环词 /
    ⑦「开篇 0-10s 禁空镜」——平台投放口径，不是作品语义；
  · `system.md` D 行的「≤ 3 个（红果硬约束）」。

保留（本文件同时守住，防「退役」顺手砍掉通用判据）：
  · 总时长 60-90s 上下限、单镜生效上限、末镜 ≥4s（`test_redguo_duration_guard.py` 覆盖数值侧）；
  · `scene 字段 = 物理地点`、禁止按情节切分的语义要求；
  · 空镜「时长偏长」的中性建议；
  · `shared/alias_map.py` 的「无名路人→群演」通用归类（与平台上限无关）。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from step01_script_gen.validation import _check_redguo_standard  # noqa: E402


def _shot(index, *, duration=5.0, scene="河岸", main_subject="人物甲",
          lf_desc="", timecode_start=None, **extra):
    shot = {"index": index, "duration": duration, "scene": scene,
            "location": scene, "main_subject": main_subject,
            "prompt": "", "ff_desc": "", "lf_desc": lf_desc,
            "motion_desc": "", "char_layout": [{"name": main_subject}]}
    if timecode_start is not None:
        shot["timecode"] = {"start": timecode_start}
    shot.update(extra)
    return shot


def _warns(shots, characters=None):
    return " ".join(_check_redguo_standard(shots, characters)["warnings"])


# ---------------------------------------------------------------------------
# 1) 约束注销：不再进注册表，但旧 import 仍可用
# ---------------------------------------------------------------------------

def test_redguo_constraint_is_unregistered():
    from step01_script_gen.constraints import ALL_CONSTRAINTS

    names = {c.name for c in ALL_CONSTRAINTS}
    assert "redguo_scene_char_limit" not in names


def test_redguo_constraint_module_still_importable_for_legacy_callers():
    """文件保留：旧 `import` 不炸，直接实例化仍按原逻辑报 violation."""
    from step01_script_gen.constraints import RedguoSceneCharLimitConstraint
    from step01_script_gen.constraints.context import ConstraintContext

    script = {"shots": [
        {"index": i, "scene": sc, "main_subject": "",
         "char_layout": [{"name": f"人物{i}"}]}
        for i, sc in enumerate(["河岸", "厅堂", "庭院", "街市"], 1)
    ]}
    ctx = ConstraintContext.from_script(script)
    RedguoSceneCharLimitConstraint().apply(ctx)
    msgs = " ".join(v.message for v in ctx.drain_violations())
    assert "红果上限 3" in msgs


# ---------------------------------------------------------------------------
# 2) 退役的四条告警不再发射
# ---------------------------------------------------------------------------

def _wide_script():
    """4 个互不相通场所 + 5 个登记人物 + 末镜闭环词：退役前会连报 3 条."""
    shots = [
        _shot(1, scene="河岸", main_subject="人物甲"),
        _shot(2, scene="厅堂", main_subject="人物乙"),
        _shot(3, scene="庭院", main_subject="人物丙"),
        _shot(4, scene="街市", main_subject="人物丁"),
        _shot(5, scene="河岸", main_subject="人物戊"),
        _shot(6, scene="河岸", main_subject="人物甲", lf_desc="危机解除，两人拥抱"),
    ]
    chars = [{"identifier": n} for n in ("人物甲", "人物乙", "人物丙", "人物丁", "人物戊")]
    return shots, chars


def test_scene_and_char_caps_are_retired():
    shots, chars = _wide_script()
    warns = _warns(shots, chars)
    assert "场景数" not in warns
    assert "人物数" not in warns
    # 对照：退役的是平台上限，不是「总时长」这类通用判据
    assert "红果总时长" in warns


def test_last_shot_closing_words_are_retired():
    shots = [
        _shot(1, duration=40.0),
        _shot(2, duration=20.0, lf_desc="危机解除，从此圆满收官"),
    ]
    warns = _warns(shots)
    assert "闭环词" not in warns
    assert "红果总时长" not in warns  # 60s 恰好达标，说明不是被退化保护吞掉


def test_opening_empty_shot_is_no_longer_flagged_by_position():
    """开篇 0-10s 的空镜不再按「位置」判；只保留中性的时长建议."""
    shots = [
        _shot(1, duration=3.0, scene="河岸", main_subject="空镜",
              timecode_start=0.0, char_layout=[]),
        _shot(2, duration=57.0),
    ]
    warns = _warns(shots)
    assert "开篇" not in warns
    assert "空镜开篇禁" not in warns
    # 3s 空镜未超建议时长 → 一条空镜告警都不该有
    assert "空镜" not in warns


def test_long_empty_shot_still_gets_a_neutral_duration_hint():
    shots = [
        _shot(1, duration=6.0, scene="河岸", main_subject="空镜",
              timecode_start=0.0, char_layout=[]),
        _shot(2, duration=54.0),
    ]
    warns = _warns(shots)
    assert "空镜时长偏长" in warns
    assert "红果" not in warns          # 措辞不再是平台口径


# ---------------------------------------------------------------------------
# 3) Prompt 侧：上限字样摘掉，字段语义保留
# ---------------------------------------------------------------------------

def test_system_prompt_drops_redguo_cap_but_keeps_physical_place_rule():
    text = (_PROJECT_ROOT / "step01_script_gen" / "prompts" / "system.md").read_text(
        encoding="utf-8")
    assert "≤ 3 个（红果硬约束）" not in text
    assert "**scene 字段 = 物理地点**" in text
    assert "禁止按情节切分" in text


# ---------------------------------------------------------------------------
# 4) 候选分数行不再拼 `plan 0/25（valid 0, grounded 0）`
# ---------------------------------------------------------------------------

def test_candidate_score_detail_no_longer_prints_temporal_plan_zeros():
    src = (_PROJECT_ROOT / "step01_script_gen" / "orchestrator" / "generation.py").read_text(
        encoding="utf-8")
    assert "plan {_tps.get('present', 0)}" not in src
    assert "grounded {_tps.get('grounded', 0)}" not in src
    # 统计本身保留（进 metrics），只是不进分数行
    assert "_metrics_update(\"candidate.temporal_plan\"" in src

"""Step01 validation 拆分件：红果时长标准（预算区间唯一事实源）/ 静态停留 / 动作负荷。

R4-2.1（2026-12-06）：自 `step01_script_gen/validation.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `validation.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations

from shared.config import DURATION_MIN_SEC, DURATION_MAX_SEC

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))




from .state import (
    warn_validation_once,
)

_REDGUO_TARGET_SEC = 65.0  # 红果标准下限（+5s 安全裕度）
_LAST_SHOT_MIN_SEC = 4.0   # 末镜最小值
_LAST_SHOT_TARGET_SEC = 5.0 # 末镜目标值
# 静态/停留场景判定词（对白、特写、静景、氛围空镜；与空镜/特写检查词互补）
_DWELL_STATIC_HINTS = ("静坐", "凝视", "对视", "定住", "僵住", "沉默", "伫立", "停驻",
                       "特写", "静景", "空镜", "氛围", "独坐", "背影", "面朝")
# 静态停留下限（规则44：静态/对白镜头 ≥2 秒）
_DWELL_MIN_SEC = 2.0
# 对白镜头推荐下限（规则44 建议 3-5 秒，此处对明确有对白的镜头放宽到 ≥2 秒即可，
# 严格下限按 _DWELL_MIN_SEC；低于 3s 只提示为建议，避免与动作短镜误伤）
_DWELL_DIALOG_RECOMMEND = 3.0
def _check_dwell_time(shots: list[dict], hook: dict = None) -> dict:
    """v6.26 新增：静态镜头停留时长检查（absorption-log·shotcraft·关键画面停留时长）.

    对白/特写/静景/氛围空镜等静态镜头（prompt/ff_desc 含静态判定词，或 narration 非空
    且画面无明显动作），duration_sec 低于 _DWELL_MIN_SEC → 提示停留不足；
    对白镜头低于 3s → 提示建议放宽（动作短镜快切不受限，规则7既定节奏）。
    """
    issues, warnings = [], []
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        idx = s.get("index", "?")
        if idx == 0 and hook and s is hook:
            continue  # 钩子镜为「前一刻」定格，时长规则按钩子 prompt 独立约束，不套静态下限
        d = s.get("duration_sec") or s.get("duration")
        try:
            duration = float(d) if d else 0.0
        except (TypeError, ValueError):
            duration = 0.0
        if duration <= 0:
            continue

        prompt = (s.get("prompt") or "") + (s.get("ff_desc") or "")
        narration = (s.get("narration_segment") or "").strip()
        has_dialog = bool(narration)
        # 静态判定：对白镜 或 画面含静态/特写/空镜词 且无动作动词
        is_static = has_dialog or any(h in prompt for h in _DWELL_STATIC_HINTS)
        if not is_static:
            continue

        if duration < _DWELL_MIN_SEC:
            warnings.append(
                f"镜头{idx}: 静态/对白镜头停留 {duration:.1f}s < {_DWELL_MIN_SEC:.0f}s——"
                f"画面主体刚出现就切走，观众看不清；静态/对白镜头应 ≥{_DWELL_MIN_SEC:.0f}s"
                f"（absorption-log·shotcraft·关键画面停留时长）。"
            )
        elif has_dialog and duration < _DWELL_DIALOG_RECOMMEND:
            warnings.append(
                f"镜头{idx}: 对白镜头 {duration:.1f}s（建议 3-5s）——台词口型与画面时间不足，"
                f"可适当放宽到 {_DWELL_DIALOG_RECOMMEND:.0f}s 以上（规则7节奏分配）。"
            )
    for w in warnings:
        warn_validation_once("_check_dwell_time", f"静态停留: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
# v6.43 红果标准（08-23 用户规则）：镜头数不限 + 单镜 ≤ 8s + 正片总时长 60-90s（不含钩子，下限 60s 保留）
_REDGUO_DURATION_MIN = DURATION_MIN_SEC  # 保留 60s 下限（08-23 用户规则）
_REDGUO_DURATION_MAX = DURATION_MAX_SEC
_REDGUO_SHOT_MIN = 0         # 取消镜数下限
_REDGUO_SHOT_MAX = 0         # 取消镜数上限
# 2026-12-05 退役：`_REDGUO_SCENE_MAX`（≤3 场景）/ `_REDGUO_CHAR_MAX`（≤4 人物）/
# `_REDGUO_CLOSING_WORDS`（末镜禁闭环词）三项平台专属判据已摘除——它们把「红果投放口径」
# 当作品语义，逼模型合并原文里不同的场所、或用改名把人物压到 4 个，属于改写事实。
# 本函数此后只保留**通用时长上下限**（总时长、单镜上限、末镜下限）。
_REDGUO_LAST_SHOT_DURATION_MIN = 4.0
# 08-23 用户规则：单镜时长不长于 8s（与 timecode.MAX_SHOT_DURATION 同值）
def _redguo_shot_duration_max() -> float:
    """生效单镜上限（v6.97：委托唯一源；此前写死 8.0，日志会写「超 8s 上限」而实际是 12s）."""
    # v6.98（2026-09-22 审核 P1-1）：**删掉异常回退 8.0**——拿不到唯一源时让异常
    # 冒到校验器外层（`collect_structured_issues` 会把它记成 `checker_failed`），
    # 按审核建议「明确失败或报告 checker failure」，不再静默恢复旧规则。
    from step01_script_gen.timecode import active_shot_cap
    return float(active_shot_cap())
def _check_action_load(shots: list[dict] = None, hook: dict = None) -> dict:
    """Advisory: detect shots whose key actions likely exceed one-model focus.

    This is intentionally not a verb-count rule.  It fires on combinations:
    multiple dramatic event groups, multiple characters initiating changes,
    prop ownership transfer, or entry/movement/contact/fall/exit chains.
    """
    warnings: list[str] = []
    targets = list(shots or []) + ([hook] if isinstance(hook, dict) else [])
    event_groups = {
        "attack": ("刺", "砍", "劈", "挥刀", "攻击", "刺入", "劈砍"),
        "movement": ("跃", "冲", "扑", "翻", "跳", "起身", "站起", "冲上", "掠上"),
        "contact": ("抓住", "按住", "抱住", "相撞", "贴身", "接触", "夺"),
        "fall": ("倒下", "倒地", "仰卧", "跪倒", "跌落", "瘫倒"),
        "exit": ("没入", "入水", "退场", "逃走", "沉入", "离场"),
    }
    prop_change = ("脱手", "掉", "夺过", "接过", "交出", "递出", "递给", "抛", "掷")
    for shot in targets:
        if not isinstance(shot, dict):
            continue
        idx = shot.get("index", "?")
        text = " ".join(filter(None, [
            str(shot.get("motion_desc") or ""),
            str(shot.get("prompt") or ""),
        ]))
        if not text:
            continue
        groups = [name for name, words in event_groups.items() if any(w in text for w in words)]
        names: set[str] = set()
        for item in (shot.get("char_layout") or []):
            if isinstance(item, dict) and item.get("name"):
                names.add(str(item["name"]))
        layout = shot.get("frame_layouts")
        if isinstance(layout, dict):
            for bucket in ("ff", "lf"):
                for item in (layout.get(bucket) or []):
                    if isinstance(item, dict) and item.get("name"):
                        names.add(str(item["name"]))
        multi_actor = len(names) >= 2
        has_prop_change = any(w in text for w in prop_change)
        high_load = (
            len(groups) >= 3
            or (multi_actor and len(groups) >= 2)
            or (has_prop_change and len(groups) >= 2)
        )
        if not high_load:
            continue
        warnings.append(
            f"镜头{idx}: 动作负荷偏高（关键事件组={groups}, 多人={multi_actor}, "
            f"道具易手={has_prop_change}）。视频模型可能只呈现前 1-2 个动作；"
            "建议明确唯一关键动作，把准备态放首帧，把独立剧情事件移到下一镜；"
            "不要靠增加关键帧或延长时长掩盖。"
        )
    for w in warnings:
        warn_validation_once("_check_action_load", f"动作负荷: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_redguo_standard(shots, characters=None):
    """短剧 60-90s 标准的**通用时长判据**（08-22 起；2026-12-05 摘除平台专属项）.

    保留（全部 warning-only，violations 进 regen 反馈）：
    ① 单集总时长 60-90s（超/低都报；只算正片分镜，钩子时长另算）
    ⑥ 末镜 duration ≥ 4s
    ⑦ 单镜 duration ≤ 单镜生效上限

    已退役（2026-12-05）：③ 场景数 ≤ 3、④ 出镜人物 ≤ 4、⑤ 末镜禁闭环词，
    以及 ⑦ 里「开篇 0-10s 禁空镜」那个分支。这些是**红果投放口径**而非作品语义，
    留在判据里会逼模型把原文互不相通的地点并成一个场景、或靠改名把人物压到 4 个
    （第 1 章实测：与 static_subject_frame_gap / offscreen_character_name_leak
    互斥，整轮回滚、零改善）。空镜仍保留「时长过长」的中性建议，不再按开篇位置判。

    `characters` 参数保留仅为兼容既有调用方（`collect_structured_issues` 仍传
    `script["characters"]`）；人物数判据退役后本函数不再使用它。
    """
    warnings = []
    if not shots:
        return {"pass": True, "issues": [], "warnings": warnings}

    # ① 总时长（只算正片分镜；钩子另算，不进 60s 下限统计）
    total_dur = sum(float(s.get("duration", 0) or 0) for s in shots)
    # v6.47（08-27）：LLM 常漏写 duration（_fill_missing_new_fields 兜底 1s → 均镜 1s×N
    # 报「总时长 16s」是误导性 WARN——_compute_timecodes 会按 motion_desc/对白/4s 旁白
    # 重算，W6 兜底 60s 下限）。总时长明显退化（均镜 < 2.5s）时跳过全部时长类子检查。
    degenerate_durations = len(shots) >= 6 and total_dur < len(shots) * 2.5
    if not degenerate_durations:
        if total_dur > _REDGUO_DURATION_MAX:
            over = total_dur - _REDGUO_DURATION_MAX
            warnings.append(
                f"红果总时长 {total_dur:.1f}s > {DURATION_MAX_SEC:g}s（超 {over:.1f}s，不含钩子）。"
                f"合法区间 {DURATION_MIN_SEC:g}-{DURATION_MAX_SEC:g}s——重新安排表达与镜头，"
                f"不按比例压缩、不截断声音或动作。"
            )
        elif total_dur < _REDGUO_DURATION_MIN:
            under = _REDGUO_DURATION_MIN - total_dur
            warnings.append(
                f"红果总时长 {total_dur:.1f}s < {DURATION_MIN_SEC:g}s（差 {under:.1f}s，不含钩子）。"
                f"合法区间 {DURATION_MIN_SEC:g}-{DURATION_MAX_SEC:g}s——补有内容的动作/反应镜头，"
                f"不用短镜堆叠或机械加秒"
                f"（单镜 ≤ {_redguo_shot_duration_max():.0f}s）。"
            )

    # ⑦ 单镜时长上限（08-23 用户规则：单镜不长于 8s；钩子另算不检查）
    over_shots = []
    for s in shots:
        try:
            d = float(s.get("duration", 0) or 0)
        except (TypeError, ValueError):
            continue
        if d > _redguo_shot_duration_max():
            over_shots.append((s.get("index"), d))
    if over_shots:
        detail = ", ".join(f"shot{idx}={d:.1f}s" for idx, d in over_shots[:5])
        warnings.append(
            f"单镜时长超 {_redguo_shot_duration_max():.0f}s 上限：{detail}"
            f"（{len(over_shots)} 镜）。拆分动作链为多镜（单镜 ≤ "
            f"{_redguo_shot_duration_max():.0f}s），禁止长镜头拖延。"
        )

    # ② 镜头数（v6.43：取消镜数上下限检查，按动作密度自然拆分）
    # n_shots 仅作 log 记录，不再触发 warn。

    # ③ 场景数 / ④ 人物数：2026-12-05 退役（红果平台上限，不是作品语义）
    # ⑤ 末镜禁闭环词：2026-12-05 退役（同属平台叙事口径；末镜下限仍在 ⑥ 保留）

    # ⑥ 末镜时长保护（退化时长同样跳过——timecode/W6 会兜底到 ≥4s）
    if not degenerate_durations:
        last_shot = shots[-1]
        last_idx = last_shot.get("index", "?")
        last_dur = float(last_shot.get("duration", 0) or 0)
        if 0 < last_dur < _REDGUO_LAST_SHOT_DURATION_MIN:
            warnings.append(
                f"红果末镜（镜头{last_idx}）duration {last_dur:.1f}s < 4s ——"
                f"末镜必须够长以渲染悬念情绪。建议拉长到 4-6s。"
            )

    # ⑦ 空镜时长硬约束（v6.38.4 规则 60.4）：纯空镜 > 4s 必报
    # 红果空镜 2-4s，> 5s 绝对禁；开篇 0-10s 禁空镜
    # 08-23 v6.41 修复误报：原 `any(h in ms for h in _EMPTY_SHOT_HINTS)` substring
    # 匹配会误判"角色A与角色B在荷塘小舟上"为空镜（"荷塘" substring 命中）。改为：
    # 1) char_layout 有 ≥1 个角色 → 必不是空镜（哪怕 main_subject 含场景词）
    # 2) main_subject 短句（≤6 字）且整个 main_subject 就在 _EMPTY_SHOT_HINTS
    #    → 才是纯空镜
    # 3) main_subject 长度 > 6 字 + 含场景词但同时含人物动词（在/与/和/于…）
    #    → 视为人物镜头不是空镜
    _EMPTY_SHOT_HINTS = (
        "空镜", "场景", "环境", "远景", "全景", "荷塘", "湖面", "山峦", "日落",
        "田野", "村庄", "庭院", "夜景", "空无人", "无人物", "城池", "山川", "水面",
    )
    # 人物连接词（main_subject 含此 → 是人物 + 场景的复合描述）
    _PERSON_CONNECTORS = ("在", "与", "和", "与", "同", "随", "立于", "立于", "立于", "坐于", "立于")
    for s in shots:
        idx = s.get("index", "?")
        ms = (s.get("main_subject") or "").strip()
        dur = float(s.get("duration", 0) or 0)
        if not ms or dur <= 0:
            continue
        # 1) char_layout 有角色 → 不是空镜
        layout = s.get("char_layout") or []
        if isinstance(layout, list) and any(
            isinstance(it, dict) and it.get("name") for it in layout
        ):
            continue
        # 2) main_subject 短句 + 整个 main_subject 是空镜词 → 真空镜
        if len(ms) <= 6 and ms in _EMPTY_SHOT_HINTS:
            is_empty = True
        # 3) main_subject 短句 + 含人物连接词 → 不是空镜
        elif any(c in ms for c in _PERSON_CONNECTORS):
            continue
        # 4) main_subject 长句 + substring 命中场景词 → 也按人物镜头处理
        #    （"角色A与角色B在荷塘小舟上" 长 13 字，明显是人物 + 场景描述，
        #     不是纯空镜）
        elif len(ms) > 6:
            continue
        else:
            is_empty = any(h in ms for h in _EMPTY_SHOT_HINTS)
        if not is_empty:
            continue
        # 2026-12-05 退役：「开篇 0-10s 禁空镜」按投放位置判叙事结构，属平台口径，
        # 已摘除（同一份稿换平台/换开场策略就会翻脸）。空镜只保留中性的**时长**建议。
        if dur > 5:
            warnings.append(
                f"空镜时长偏长（规则60.4）：镜头{idx} main_subject={ms[:30]!r} "
                f"空镜 duration {dur:.1f}s > 5s——压到 2-4s 或改成人物镜头。"
            )
        elif dur > 4:
            warnings.append(
                f"空镜超建议时长（规则60.4）：镜头{idx} 空镜 duration {dur:.1f}s > 4s "
                f"建议压到 2-4s。"
            )

    for w in warnings:
        warn_validation_once("_check_redguo_standard", f"红果标准: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}

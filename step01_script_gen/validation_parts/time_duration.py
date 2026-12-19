"""Step01 validation 拆分件：时间 / KF 时间线 / 首帧时序 / 动作时序。

R4-2.1（2026-12-06）：自 `step01_script_gen/validation.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `validation.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations


import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

import re

from step01_script_gen.kf_coverage import (
    analyze as _analyze_kf_coverage,   # v6.143：kf↔时段覆盖的唯一判据
)
from shared import motion_segments as _ms
from shared.motion_segments import (
    parse_segments,
)
from shared.kf_time import (
    get_kf_t_sec, get_kf_stage, KF_STAGE_TYPICAL_WORDS, KF_STAGE_FORBIDDEN_WORDS,
)


from .state import (
    warn_validation_once,
)
from .common import (
    _extract_state_markers,
    _source_window_span,
    normalize_for_grounding
)
from .quality_semantics import (
    _FF_COMPLETED_VERBS
)
from . import state as _state

def _check_motion_consistency(shots: list[dict]) -> None:
    """camera_movement 与 motion_desc 矛盾、首尾帧缺位移时告警（不阻断）."""
    from shared.shot_motion_checks import motion_warnings
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        for w in motion_warnings(shot):
            warn_validation_once("_check_motion_consistency",
                "镜头%s: [%s] %s" % (shot.get("index"), w["code"], w["message"]))
def _is_over_shoulder_run(run_shots: list[dict]) -> bool:
    """过肩对白组判定（P2-2）：连续同景别豁免.

    双人对话正反打（规则22.8）锁定中近景连续是要求，非单调。判定：
    run 内所有镜头都有对白（narration_segment 非空），且每镜都是双人
    左右对峙（char_layout 或 ff_desc/prompt 同时含 画左 与 画右）。
    """
    if not run_shots:
        return False
    for s in run_shots:
        if not (s.get("narration_segment") or "").strip():
            return False
        layout = s.get("char_layout") or []
        sides = set()
        if isinstance(layout, list):
            for item in layout:
                if isinstance(item, dict):
                    p = str(item.get("position", "")).strip()
                    if "画左" in p:
                        sides.add("画左")
                    if "画右" in p:
                        sides.add("画右")
        if len(sides) >= 2:
            continue
        ff = s.get("ff_desc", "") + s.get("prompt", "")
        if not ("画左" in ff and "画右" in ff):
            return False
    return True
def _check_ff_motion_timeline(shots: list[dict], hook: dict = None) -> dict:
    """检查 ff_desc 与 motion_desc 的时间线一致性（防视频模型脑补假动作）.

    背景（code-audit 08-05 钩子视频）：hook ff_desc 写成「刀尖已刺中角色A心口，
    角色A仰面后倒」（动作结果时刻），而 motion_desc 写「前2秒：刺客破水而出、
    寒光刺中」（动作进行时）。t=0 已经刺中，0-2秒又要"破水而出、刺中"——
    动作刺了两遍，视频模型无法调和起点与动作，只能脑补一套假动作
    （站在水里→假跳→下刺→落回水里）。

    检查规则：ff_desc 出现「完成态动词」（已刺中/倒地/已跃上等）时，视为首帧
    定格选在动作结果时刻。若同时满足以下任一，判定为时序矛盾：
      a) motion_desc 包含同一动作的「进行态」动词（刺/跃/冲/扑/砍/劈/挥/落水等）
      b) motion_desc 含时间分段（"前N秒/2-4秒"），即动作确实在视频中推进

    纯静态镜头（无动作词）不受影响。此检查为 warning 级（不阻断），提示 LLM
    把 ff_desc 定格前移到「动作开始前/进行中」时刻。
    """
    issues = []
    warnings = []

    # 进行态动词：动作推进中（与完成态对应）
    _MOTION_PROGRESSIVE = (
        "刺", "跃", "冲", "扑", "砍", "劈", "挥", "斩", "落", "没入", "潜入",
        "反身", "出水", "入水", "破水", "倒纵", "拔", "抽", "抓", "夺",
        "撞", "击", "挥出", "跃起", "跃上",
    )

    def _check_one(shot: dict, label: str):
        ff = shot.get("ff_desc", "").strip() or ""
        motion = shot.get("motion_desc", "").strip() or shot.get("prompt", "") or ""
        if not ff:
            return
        # v6.34（08-15 误报审计）：hook 豁免结果状态污染检查——hook 是
        # 「案发后回放/高潮定格」结构，ff 含「暗红洇痕」等先在状态合法
        # （动作发生在 hook 之前）。完成态动词检查（已刺中/倒地）仍对 hook 生效。
        _is_hook = "index=0" in label or "hook" in label.lower()
        # 结果状态污染检查（v6.16）：ff_desc 是动作开始前的定格，若把动作
        # 进行/结束后的结果状态（血溅到脸上、尖叫、瘫坐、倒地）写进 t=0，
        # 就是"图片提示词是一串动作"的根因——图片模型画不出"炸开→冲出→
        # 溅血→尖叫"的递进，只能靠参考图兜底导致两帧雷同。
        # 触发条件：motion 有时间分段（动作确实在推进）且 ff 与 motion 都含
        # 同一结果状态词 → 该状态属于动作结果，不属于首帧定格。
        # 例：ff「角色B仰头张嘴尖叫，脸上溅着暗红红珠」+ motion「2-4秒角色B脸上
        # 溅红；4-6秒角色B发出凄厉尖叫」→ 尖叫与溅血都是动作结果，被提前到 t=0。
        _RESULT_STATE_WORDS = (
            "尖叫", "溅血", "溅红", "血珠", "血迹", "溅着", "暗红",
            "瘫坐", "倒地", "倒下", "晕厥", "昏迷", "捂住脸", "捂脸",
            "泪水滑落", "痛哭", "大哭", "抽搐",
        )
        # v6.77：改用统一解析器（原先本地正则不认小数、分隔符只有 [-–]）
        _seg_hits = list(_ms.TIME_SEG_RE.finditer(motion))
        if _seg_hits and not _is_hook:
            # v6.34：状态词在 motion 首个时间段已存在 → 是 t=0 已成立的
            # 先在状态而非动作结果，放行；只有后续时间段才出现的才属「结果被提前」
            _first_text = motion[_seg_hits[0].start():(
                _seg_hits[1].start() if len(_seg_hits) > 1 else len(motion))]
            polluted = [
                w for w in _RESULT_STATE_WORDS
                if w in ff and w in motion and w not in _first_text
            ]
            if polluted:
                warnings.append(
                    f"{label}: ff_desc 把动作结果状态「{'、'.join(polluted)}」写进首帧定格，"
                    f"但 motion_desc 该状态发生在动作推进中（{motion[:50]}...）。"
                    f"首帧只能画动作开始前（前一刻）的状态（如刺客潜伏水下、角色B张嘴欲呼、脸上无血），"
                    f"禁止把血溅到脸上/尖叫/倒地等动作结果提前到 t=0——否则图片模型画不出一串动作，"
                    f"只能照首帧参考图兜底导致首尾帧雷同。"
                )
        # 武器 t=0 不可见检查（08-09 钩子坑2）：motion 含刺入/挥砍动作，
        # 但 ff_desc 没有武器可见状态（藏刀：匕首未出水/未出鞘/未露寒光）——
        # 视频模型没有刀的起始位置，只能「凭空变」出武器，导致刀从胸口冒出/
        # 刺入方向错乱。应让武器 t=0 就握在攻击者手中并可见（如高举过顶/抵住）。
        # 词表统一来源：shared/content_safety.py（与 prompts 规则48 共用，改一漏一）
        from shared.content_safety import (
            WEAPON_WORDS as _W_WORDS,
            WEAPON_HIDDEN_WORDS as _W_HIDDEN,
            WEAPON_VISIBLE_WORDS as _W_VISIBLE,
            WEAPON_STAB_VERBS as _W_STAB,
        )
        if motion and any(w in ff for w in _W_WORDS):
            # 仅当 motion 确实有攻击动作才检查（纯静态镜头无关）
            if any(v in motion for v in _W_STAB):
                # 排除藏刀状态（潜伏水下是合法动作前一刻，但必须紧接着出刀）
                if any(w in ff for w in _W_HIDDEN):
                    if not any(w in ff for w in _W_VISIBLE):
                        # v6.32（08-12）：motion 首段若已建立武器可见起点（破水而出+
                        # 高举匕首/举刀出水面），视频模型有武器运动轨迹，不构成「凭空变」，
                        # 豁免（规则48 核心：要么 ff 可见，要么 motion 首段建立可见起点）。
                        # 此前漏掉此分支，钩子「破水而出，右手高举匕首…垂直直刺」这类
                        # 合规写法被误报（hook 实测，08-12）。
                        _first_seg = motion.split("；")[0]
                        _motion_establishes = (
                            any(k in _first_seg for k in ("出水", "破水", "举刀", "挥出"))
                            or any(v in _first_seg for v in _W_VISIBLE)
                        )
                        if not _motion_establishes:
                            warnings.append(
                                f"{label}: ff_desc 武器处于隐藏态（{'、'.join([w for w in _W_HIDDEN if w in ff])}），"
                                f"而 motion_desc 有刺入/挥砍动作（{motion[:40]}...）。"
                                f"t=0 画面没有武器起点，视频模型只能「凭空变」出武器，"
                                f"导致刀从胸口冒出/刺入方向错乱。"
                                f"建议 ff 让武器可见（如'持械者现身、右手握兵器高举过顶'），"
                                f"或 motion 首段先写'举刀出水面'建立武器可见起点再下刺。"
                            )
        # 完成态动词检测
        completed = [v for v in _FF_COMPLETED_VERBS if v in ff]
        # v6.19：进行中动作定格检查（用户决策：ff_desc 应收敛到动作「前一刻」）。
        # 若 ff 含进行态动作动词（破水/冲出/刺向/倒纵/跃起等，非完成态）——
        # 首帧定格在动作进行中，与 motion_desc 首段动作重叠，视频模型会把
        # 动作做两遍。提示改前一刻（自动修复见 style_prefix.normalize_ff_desc）。
        if not completed:
            from shared.style_prefix import detect_ff_multi_action
            prog = detect_ff_multi_action(ff, None)
            pre = [p for p in prog if p.get("type") == "pre_action"]
            if pre:
                warnings.append(
                    f"{label}: ff_desc 定格在动作进行中（{pre[0].get('clause', '')[:30]}），"
                    f"而 motion_desc 首段动作相同（{motion[:40]}...）——视频起点与中段动作重叠，"
                    f"模型会把动作做两遍。建议改定格在动作「前一刻」"
                    f"（如'刺客潜伏水下、水面微澜'/'刀尖抵近角色A心口、即将触及'/'角色B张嘴欲呼'）。"
                )
            return
        # 进行中定格豁免：「半身已冲出水面 + 武器高举未落下」是动作进行中的
        # 定格（还有后续劈落/追击），不是动作结果时刻。这是规则建议的正确写法
        # （如'刺客半身破水、刀高举未落下'），不应误报为完成态。
        # 误报示例（code-audit 08-06 钩子）：ff「半身已冲出水面、右手高举匕首过顶」
        # 是进行中，motion 前2秒才劈落——时序一致，却因「已冲出」被判完成态。
        # v6.19 注：normalize_ff_desc 会把「半身破水而出」改写成「潜伏水下」，
        # 此豁免仅防旧缓存/未归一化文本误报为完成态（安全网）。
        in_progress_exempt = (
            ("半身" in ff and "已冲出" in ff and any(k in ff for k in ("高举", "未落", "过顶", "扬起")))
            or ("破水" in ff and "高举" in ff)
            or ("即将" in ff or "欲" in ff or "尚未" in ff)
        )
        if in_progress_exempt:
            return
        # motion 是否有进行态动作
        has_progressive = any(v in motion for v in _MOTION_PROGRESSIVE)
        # v6.77：统一解析器（含 共N秒/时长N秒 声明；原先本地正则不认小数）
        has_time_seg = _ms.mentions_duration(motion)
        if not (has_progressive or has_time_seg):
            return
        # 更严格：完成态动作与 motion 里同一动作词族冲突才告警（减少误报）。
        # 例：ff"已刺中" + motion"刺中/刺入" → 冲突；ff"已没入" + motion"落水" → 冲突。
        verb_families = {
            "刺": ("刺", "扎", "捅"),
            "跃": ("跃", "纵", "跳"),
            "冲": ("冲", "窜", "破水"),
            "没入": ("没入", "潜入", "入水", "落水"),
            "倒": ("倒", "仰", "后倒"),
            "挥": ("挥", "劈", "砍", "斩"),
        }
        conflict = False
        for comp in completed:
            fam = None
            for verb, members in verb_families.items():
                if comp.endswith(verb) or verb in comp:
                    fam = members
                    break
            if fam and any(m in motion for m in fam):
                conflict = True
                break
        if not conflict:
            return

        warnings.append(
            f"{label}: ff_desc 含完成态动词「{'、'.join(completed)}」（首帧定格在动作结果时刻），"
            f"而 motion_desc 又描述同一动作推进（{motion[:40]}...）。"
            f"t=0 已发生，motion 却又在发生 → 视频模型无法调和，会脑补假动作。"
            f"建议 ff_desc 定格在动作「前一刻」（如'刺客潜伏水下、水面微澜'/'刀尖抵近角色A心口、即将触及'）。"
        )

    for shot in shots:
        _check_one(shot, f"镜头{shot.get('index', '?')}")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")

    if warnings:
        for warn in warnings:
            warn_validation_once("_check_ff_motion_timeline", f"首帧时序: {warn}")

    return {"pass": True, "issues": issues, "warnings": warnings}
def _check_ff_multi_action(shots: list[dict], hook: dict = None,
                           characters: list | None = None) -> dict:
    """检查 ff_desc 是否把多个动作/时间推进/过渡态堆叠进一个静态首帧（v6.18）.

    背景（code-audit 08-07 钩子首帧）：LLM 常把「破水而出 + 惊觉欲起 + 尖叫」
    三个进行态动作塞进 ff_desc——图片模型画不出"三个同时态动作"，只能糊成
    一团或只画部分。v6.19：收敛目标升级为动作「前一刻」（破水→潜伏水下、
    水面微澜；刺向→刀尖抵近、即将触及；尖叫→欲呼）。此检查为 warning 级
    （不阻断），提示把 ff_desc 定格在 motion 第一个动作的前一刻
    （自动修复见 style_prefix.normalize_ff_desc，生成源头与消费兜底共用）。

    复用 style_prefix.detect_ff_multi_action 作为判定闸门（词库单一来源）。
    注意过滤 pre_action 类型——它是"应被 normalize 自动改写"的信号（post_fix
    已先归一化，正常不会出现），不是"多动作堆叠"问题。
    """
    from shared.style_prefix import detect_ff_multi_action
    warnings = []
    issues = []

    def _check_one(shot: dict, label: str):
        ff = shot.get("ff_desc", "").strip() or ""
        if not ff:
            return
        problems = detect_ff_multi_action(ff, characters)
        if not problems:
            return
        parts = []
        for p in problems:
            if p["type"] == "pre_action":
                continue  # normalize 自动改写信号，非质量问题
            if p["type"] == "time_advance":
                parts.append(f"时间推进连接词「{'、'.join(p['words'])}」")
            elif p["type"] == "multi_action":
                parts.append(f"{p['count']} 个动作时刻同框（{'；'.join(p['clauses'][:2])}{'…' if p['count']>2 else ''}）")
            elif p["type"] == "transition":
                parts.append(f"过渡态「{p['clause']}」")
            elif p["type"] == "sustained":
                parts.append(f"持续动作「{p['clause']}」")
        if not parts:
            return  # 只剩 pre_action，无实际问题
        warnings.append(
            f"{label}: ff_desc 含 {('、'.join(parts))}——静态首帧不应定格在动作进行中。"
            f"应改写为 motion 第一个动作的「前一刻」："
            f"破水而出→潜伏水下、水面微澜；刺向→刀尖抵近、即将触及；尖叫→张嘴欲呼"
            f"（如「刺客潜伏水下、水面微澜；角色A静坐未察；角色B仰头张嘴欲呼」）。"
        )

    for shot in shots:
        _check_one(shot, f"镜头{shot.get('index', '?')}")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")

    if warnings:
        for warn in warnings:
            warn_validation_once("_check_ff_multi_action", f"首帧多动作: {warn}")

    return {"pass": True, "issues": issues, "warnings": warnings}
# 关键帧简略检查：姿态词（角色画成什么样）/ 位置词（角色在哪）
_KF_VALIDATION_POSE_WORDS = (
    "仰卧", "仰面", "躺", "卧", "跪坐", "跪", "坐", "蹲", "趴", "俯卧",
    "直立", "站立", "站", "立", "半身探出", "半身出水", "潜伏",
)
_KF_VALIDATION_POS_WORDS = (
    "船头", "船尾", "船中", "中舱", "船梢", "船舷", "船板",
    "画左", "画右", "画中", "水中", "水下", "水面", "岸上",
)
# 威胁源词（含合规替换后"神秘人"——LLM 可能直接产出）
_KF_VALIDATION_THREAT_WORDS = (
    "刺客", "杀手", "黑衣人", "黑影", "神秘人", "蒙面人", "潜伏", "埋伏", "伏击",
)
# 威胁源朝向表达（Plan A 2026-08-14：补「正对/对准/刀尖朝/刺向」——武器指向目标
# 也是朝向锚，如「刀尖朝下正对角色A心口」，此前漏检误报）
_KF_VALIDATION_ORIENT_WORDS = (
    "面向", "朝向", "侧身", "紧盯", "盯向", "望向", "朝画", "逼近",
    "正对", "对准", "刀尖朝", "刺向", "直刺", "劈落",
)
def _check_keyframes_quality(shots: list[dict], hook: dict = None,
                             characters: list | None = None) -> dict:
    """检查 keyframes 中间帧 desc 是否缺角色姿态/位置/朝向锚定（warning-only）.

    P1-6 修复（08-12）：26 镜 + hook 逐镜报同样一句话刷屏、淹没真实缺陷。
    改为**聚合提示**——每个问题类型最多一条，注明命中镜头数 + 首例示例
    （代码层 _extract_char_layout 是最终兜底，warning 只作一次指引）。

    PR-2（08-15）：空镜（无出镜角色，如纯马车疾驰转场）不要求角色姿态/位置
    锚定——没有角色可锚，报「缺角色姿态」是误报；且 post_fix 已确定性注入
    骨架，非空镜不会再缺。
    """
    issues, warnings = [], []
    targets = list(shots) + ([hook] if hook else [])
    # PR-2：空镜跳过（_extract_char_layout 对空镜返回空、注入不了，检查也当放过）
    if characters:
        try:
            from shared.vimax_bridge import is_empty_scene as _is_empty
        except Exception:
            _is_empty = None
        if _is_empty:
            targets = [s for s in targets if not _is_empty(s, characters)]
    # 聚合统计（问题类型 → 命中列表）
    empty_kf = []          # desc 为空的中间帧
    missing_anchor = []    # 缺姿态/位置锚定（(label, tr, desc[:36])）
    missing_orient = []    # 威胁源未写朝向（(label, tr)）
    for s in targets:
        label = "hook" if (hook and s is hook) else s.get("index", "?")
        kfs = s.get("keyframes") or []
        for kf in kfs:
            if not isinstance(kf, dict):
                continue
            # v6.34 字段迁移：走 helper（t_sec 优先，time_ratio fallback）
            t = get_kf_t_sec(kf, s)
            if t is None or t <= 0:
                continue
            try:
                dur = float(s.get("duration_sec") or s.get("duration") or 0)
            except (TypeError, ValueError):
                dur = 0
            if dur > 0 and t >= dur:
                continue
            tr = (t / dur) if dur > 0 else 0  # 物理比例（仅日志用）
            desc = (kf.get("desc") or "").strip()
            if not desc:
                empty_kf.append(label)
                continue
            # 1. 姿态/位置锚定：desc 是否含角色姿态词 + 位置词
            has_pose = any(w in desc for w in _KF_VALIDATION_POSE_WORDS)
            has_pos = any(w in desc for w in _KF_VALIDATION_POS_WORDS)
            # 2. 威胁源朝向：desc 含威胁词而缺朝向表达 → 提示
            has_threat = any(w in desc for w in _KF_VALIDATION_THREAT_WORDS)
            has_orient = any(w in desc for w in _KF_VALIDATION_ORIENT_WORDS)
            # Plan A（2026-08-14）：威胁已没入/消失/不见踪影时免朝向——没入水下的
            # 刺客无需朝向目标（如后果帧「刺客已没入画左水下、水面浪花翻涌」），
            # 免误报（规则41 只要求可画的潜伏威胁朝向目标）。
            threat_gone = any(g in desc for g in ("已没入", "没入水中", "没入水下", "消失", "不见踪影"))
            if not has_pose or not has_pos:
                missing_anchor.append((label, tr, desc[:36]))
            if has_threat and not has_orient and not threat_gone:
                missing_orient.append((label, tr))
    if empty_kf:
        warnings.append(
            # P1-2 修复（08-13）：label 混合 int 镜头号 + str "hook"，sorted 须 key=str 防 TypeError
            f"{len(empty_kf)} 个中间关键帧 desc 为空（镜头 {sorted(set(empty_kf), key=str)}），"
            f"应写清该瞬间每个角色的姿态/位置/朝向"
        )
    if missing_anchor:
        _first = missing_anchor[0]
        warnings.append(
            f"{len(missing_anchor)} 个中间关键帧 desc 缺角色姿态/位置锚定"
            f"（首例：镜头{_first[0]} t={_first[1]:.1f}「{_first[2]}…」）——"
            f"应写清该瞬间每个角色的姿态（仰卧/跪坐/站）与位置（船头/船尾/画左/画右），"
            f"如「角色A仰卧船头，角色B跪坐船尾，刺客半身探出画右水面」（08-10 关键帧质量）。"
        )
    if missing_orient:
        # P1-2 修复（08-13）：label 混合 int/int 与 str "hook"，sorted 须 key=str 防 TypeError
        _labs = sorted({l for l, _ in missing_orient}, key=str)
        warnings.append(
            f"{len(missing_orient)} 个中间关键帧的威胁源未写朝向目标（镜头 {_labs}）——"
            f"应写明「面向/朝向目标」，否则图片模型把刺客画成背对目标或正对镜头。"
        )
    for w in warnings:
        warn_validation_once("_check_keyframes_quality", f"keyframes质量: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
# 通用化（v6.62）：从原"角色A/角色B"硬编码改为按姿态类别聚合——任何角色名只要
# 出现在 _extract_state_markers 的 poses dict 中即可被下列规则命中。键名只是语义标签。
_RECLINING_POSES = ("盘坐", "盘膝", "端坐", "坐", "跪坐", "半躺", "倚靠", "仰卧", "躺", "仰倒", "倒下", "倒地", "倒卧", "已躺下")
_DOWN_POSES = ("仰卧", "躺", "仰倒", "倒下", "倒地", "倒卧", "已躺下")
_SITTING_POSES = ("盘坐", "盘膝", "端坐", "坐", "跪坐", "撑伞")
_UPRIGHT_POSES = ("撑伞", "立", "站", "捂嘴", "惊叫", "尖叫", "披头散发")
def _find_char_with_pose(poses: dict, pose_set: tuple) -> str:
    """通用化（v6.62）：从 poses dict 找出第一个姿势在 pose_set 集合内的角色名.
    原实现用 m["poses"].get("角色A") 硬编码查询——换小说直接 None 静默失败。
    """
    if not poses:
        return ""
    for _name, _p in poses.items():
        if _p in pose_set:
            return _name
    return ""
def _any_char_with_pose(poses: dict, pose_set: tuple) -> str:
    """_find_char_with_pose 的别名（语义上"任意首个命中"），与下游可读性保持一致."""
    return _find_char_with_pose(poses, pose_set)
# 保留旧键名 `_SUBJECT_POSE_WORDS` 以避免破坏 import（向后兼容 6.62 之前）
# 新代码请用 _RECLINING_POSES / _SITTING_POSES / _UPRIGHT_POSES。
_SUBJECT_POSE_WORDS = {
    "reclining": _RECLINING_POSES,
    "sitting": _SITTING_POSES,
    "upright": _UPRIGHT_POSES,
}
def _extract_named_poses(text: str, shot: dict) -> dict[str, str]:
    """Extract pose words only when they occur in the same clause as a known role.

    The legacy generic ``poses["sitting"]/["reclining"]`` markers merge all
    characters in a shot.  A perfectly valid frame such as "角色A仰卧，角色B跪坐"
    was therefore reported as the same character falling back to sitting.
    """
    if not text or not isinstance(shot, dict):
        return {}
    names: list[str] = []
    for layout_key in ("frame_layouts", "char_layout"):
        layout = shot.get(layout_key)
        if isinstance(layout, dict):
            buckets = []
            for key in ("ff", "lf"):
                buckets.extend(layout.get(key) or [])
            layout = buckets
        if isinstance(layout, list):
            for item in layout:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if name and name not in names:
                    names.append(name)
    if not names:
        return {}
    out: dict[str, str] = {}
    clauses = re.split(r"[，。；、]", text)
    for name in names:
        for clause in clauses:
            if name not in clause:
                continue
            for pose in (*_DOWN_POSES, *_SITTING_POSES, *_UPRIGHT_POSES):
                if pose in clause:
                    out[name] = pose
                    break
            if name in out:
                break
    return out
def _presence_insufficient_line(item: dict) -> str:
    """把一条结构性「证据不足」渲染成可评阅的一行（角色 + 帧 + 区间 + 代码）."""
    actor = item.get("actor") or "（未定主体）"
    window = item.get("window")
    span = ("%g–%gs" % tuple(window)) if window else "时间未知"
    frames = item.get("frames")
    frame_text = "帧" + "-".join(str(f) for f in frames) if frames else ""
    state = item.get("state") or "帧时间/过渡位置"
    return (f"镜头{item.get('shot')} {actor} {span} {frame_text} {item.get('code')}"
            f"（{state}未确定，不作离场/入场结论）")
def _check_kf_temporal_consistency(shots: list[dict], hook: dict = None) -> dict:
    """v6.31 关键帧时序一致性检查（warning-only）.

    1. 单 frame pre/post 冲突（"刺客刚出水面" + "角色A仰卧血痕"）
    2. kf[0..N] 状态单调性（血不能回退、出水不能回退）
    3. FF→kf[0] 状态连续性（不能跳变太大）
    """
    issues, warnings, insufficient = [], [], []
    targets = list(shots) + ([hook] if hook else [])

    for s in targets:
        label = "hook" if (hook and s is hook) else s.get("index", "?")
        ff_text = (s.get("ff_desc") or "").strip()
        lf_text = (s.get("lf_desc") or "").strip()
        kfs = s.get("keyframes") or []

        # 在场判据**先跑**：它与状态词分析相互独立，且 kf 时间不可用正是「证据不足」
        # 的主要来源——原实现把它放在 `if not mid_kfs: continue` 之后，导致「帧时间
        # 缺失」的镜头恰好被整镜跳过，诊断永远到不了报告（2026-10-28 复核实测）。
        from step01_script_gen.frame_presence import presence_assessment
        _assessment = presence_assessment(s)
        warnings.extend(f"镜头{label} {message}" for message in _assessment["warnings"])
        for _item in _assessment["insufficient"]:
            insufficient.append({"shot": label, **_item})

        # 取中间帧（v6.34 字段迁移：t_sec 走 helper，time_ratio fallback）
        try:
            dur = float(s.get("duration_sec") or s.get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0
        mid_kfs = []
        for kf in kfs:
            if not isinstance(kf, dict):
                continue
            t = get_kf_t_sec(kf, s)
            if t is None or t <= 0:
                continue
            if dur > 0 and t >= dur:
                continue
            # 转换为比例（仅用于 log + 单调性比较）
            tr = (t / dur) if dur > 0 else 0
            mid_kfs.append((tr, (kf.get("desc") or "").strip()))

        # 按 t_sec 物理时刻排序
        mid_kfs.sort(key=lambda x: x[0])
        if not mid_kfs:
            continue

        ff_m = _extract_state_markers(ff_text)
        kf_markers = [_extract_state_markers(d) for _, d in mid_kfs]
        lf_m = _extract_state_markers(lf_text)

        # 1. 单 frame pre/post 冲突
        # 真矛盾 = 刺客 pre-state（刚出/刚探出）+ 角色A post-state（仰卧+血/洇痕）
        # 允许的 stab 瞬间 = 刺客 pre-state + 角色A 仍坐 + 血初现
        for tr, desc in mid_kfs:
            m = _extract_state_markers(desc)
            threat_just_out = m["threat_water_state"] in (
                "刚出水面", "半身探出", "破水而出", "窜出", "浮出", "半身破水"
            )
            # 通用化（v6.62）：从 poses dict 找"被打者"——任何角色躺下都算
            # ⚠️ `m["poses"]` 是**类别键**映射（reclining / sitting / upright，见
            # `_SUBJECT_POSE_WORDS`）：它能回答「这一帧有没有人躺下」，**答不出是谁**
            # ——拿它的键当角色名会打出「reclining已「倒地」」，拿角色名来索引它会
            # KeyError（N1，2026-09-28 run 10 打死整次运行）。
            # 触发条件照旧用类别映射（行为不变），面向人的文案一律取**角色名键**映射
            # `_extract_named_poses`（同子句限定）；名册里取不到名字时用通用称谓 + 类别
            # 映射里的姿态词（那是真姿态词，不是类别键）。
            victim_pose_word = next(
                (w for w in m["poses"].values() if w in _DOWN_POSES), "")
            victim_laying_down = bool(victim_pose_word)
            _victim_named = _extract_named_poses(desc, s)
            victim_name = _find_char_with_pose(_victim_named, _DOWN_POSES)
            victim_posture = (_victim_named.get(victim_name, "") if victim_name
                              else victim_pose_word)
            # 真矛盾条件：刺客刚出 + 受害者已躺下/仰倒 + 有血
            if threat_just_out and victim_laying_down and m["has_blood"]:
                _victim = victim_name or "被打者"
                warnings.append(
                    f"镜头{label} t={tr:.1f} 时序冲突：刺客「{m['threat_water_state']}」"
                    f"（pre-state）+ {_victim}已「{victim_posture}」+ 心口有血（post-state）"
                    f"——刺客刚出水面，{_victim}不可能已躺下有血（刺杀瞬间还没完成）。"
                    f"建议 pre-stab kf 写「刺客刚出/{_victim}仍坐/无血」；"
                    f"stab kf 写「刺客刺入/{_victim}坐或刚仰/初现血」；"
                    f"post-stab kf 写「刺客踞蹲/{_victim}已躺/洇痕扩大」。"
                )

        # 2. kf[0..N] 状态单调性
        for i in range(1, len(kf_markers)):
            prev, cur = kf_markers[i - 1], kf_markers[i]
            # 血单调：上一镜有血、下一镜无血 → 回退
            if prev["has_blood"] is True and cur["has_blood"] is False:
                tr_p = mid_kfs[i - 1][0]
                tr_c = mid_kfs[i][0]
                warnings.append(
                    f"镜头{label} 血状态回退：t={tr_p:.1f} 有血 → t={tr_c:.1f} 无血，"
                    f"违反时间线单调性（出血只能扩大或不变，不能消失）。"
                )
            # 刺客出水单调：上一镜「没入」、下一镜「刚出」 → 时序倒退
            prev_gone = prev["threat_water_state"] in ("没入水中", "已没入", "已彻底没入", "跃入水中", "潜回水中")
            cur_just_out = cur["threat_water_state"] in (
                "刚出水面", "半身探出", "破水而出", "窜出", "浮出", "半身破水"
            )
            if prev_gone and cur_just_out:
                tr_p = mid_kfs[i - 1][0]
                tr_c = mid_kfs[i][0]
                warnings.append(
                    f"镜头{label} 刺客状态回退：t={tr_p:.1f} 已没入 → t={tr_c:.1f} 刚出水面，"
                    f"违反时间线单调性（刺客已没入不应再出水）。"
                )

        # 3. FF→kf[0] 状态连续性：FF 受害者盘坐 + kf[0] 受害者直接仰卧 = 跳变
        # 通用化（v6.62）：从**角色名键**映射 `_extract_named_poses` 找"被打者"——
        # 任意角色坐姿→躺姿跳变都触发。姿态文本也只能取自该映射：`kf_markers` 是
        # `_extract_state_markers` 的结果，它的 `poses` 是类别键（N1：拿角色名索引
        # 它 = KeyError，2026-09-28 run 10 打死整次运行）。
        ff_named = _extract_named_poses(ff_text, s)
        ff_victim = _find_char_with_pose(ff_named, _SITTING_POSES)
        if ff_victim:
            kf0_m = kf_markers[0]
            kf0_named = _extract_named_poses(mid_kfs[0][1], s)
            kf0_victim = _find_char_with_pose(kf0_named, _DOWN_POSES)
            if kf0_victim and kf0_victim == ff_victim:
                tr0 = mid_kfs[0][0]
                warnings.append(
                    f"镜头{label} FF→kf[0] {ff_victim}状态跳变：FF「{ff_named[ff_victim]}」"
                    f"→ kf[0] t={tr0:.1f}「{kf0_named[kf0_victim]}」缺过渡（盘坐→仰卧应至少 1 镜过渡："
                    f"「仍坐/察觉」或「被刺瞬间往后倒」）。"
                )
            # FF 无血 + kf[0] 有血 = 跳变（除非 kf[0] 写「刚被刺」明示时序）
            if ff_m["has_blood"] is False and kf0_m["has_blood"] is True:
                tr0 = mid_kfs[0][0]
                kf0_text = mid_kfs[0][1]
                # 允许 kf[0] 写「刚被刺/刺入瞬间」明示时序
                if not any(w in kf0_text for w in ("刚被刺", "刺入瞬间", "此刻", "正对", "刺入")):
                    warnings.append(
                        f"镜头{label} FF 无血 → kf[0] t={tr0:.1f} 突然有血，缺过渡。"
                        f"建议 kf[0] 写「刺客刚破水（无血）」，kf[1] 写「刺入瞬间（初现血）」。"
                    )

        # 4. v6.32 镜内时序链：kf[last] → LF 倒退
        #    血从有回到无 / 刺客从有回到潜伏 / 角色A从躺回坐 = 时序倒退
        if mid_kfs:
            last_tr, last_text = mid_kfs[-1]
            last_m = kf_markers[-1]
            # 血倒退：kf 末尾有血 + LF 无血
            if last_m["has_blood"] is True and lf_m["has_blood"] is False:
                warnings.append(
                    f"镜头{label} 血状态回退：kf 末尾 t={last_tr:.1f} 有血 → LF 无血，"
                    f"违反致命伤持续规则（一旦出血 LF 必须保持）。"
                    f"请核对同一角色的伤痕与终态；擦拭、遮挡或时间跳跃须有明确依据。"
                )
            # 刺客从有回到潜伏：kf 末尾刺客已出水/刺入 + LF 刺客「潜伏」「水下」无具体动作
            kf_threat_visible = last_m["threat_water_state"] in (
                "刚出水面", "半身探出", "破水而出", "窜出", "浮出", "半身破水"
            )
            lf_threat_gone = lf_m["threat_water_state"] in (
                "没入水中", "已没入", "已彻底没入", "跃入水中", "潜回水中"
            )
            lf_threat_latent = lf_m["threat_water_state"] is None and any(
                w in lf_text for w in ("潜伏", "黑影", "潜伏水下", "暗影")
            )
            # kf 刺客已出水 → LF 刺客完全消失/潜伏（既不出水也不入水=凭空消失）
            if kf_threat_visible and lf_threat_latent:
                warnings.append(
                    f"镜头{label} 刺客状态跳变：kf 末尾 t={last_tr:.1f} 刺客已出水/破水 → LF 刺客「潜伏/黑影」凭空消失（中间缺「没入/离场」过渡）。"
                    f"建议 LF 明写消失方式（如已没入水中、已离场）。"
                )
            # 通用化（v6.62）：任意角色"躺下→坐/站"都视为致命伤持续违反。
            # v6.73: compare per-character clauses; a multi-person shot where
            # victim A lies down and extra B sits is not a rollback.
            kf_named = _extract_named_poses(mid_kfs[-1][1], s)
            lf_named = _extract_named_poses(lf_text, s)
            for _name, _kf_pose in kf_named.items():
                _lf_pose = lf_named.get(_name, "")
                if _kf_pose in _DOWN_POSES and _lf_pose in _SITTING_POSES:
                    warnings.append(
                        f"镜头{label} {_name}姿态回退：kf 末尾 t={last_tr:.1f} {_name}「{_kf_pose}」"
                        f"→ LF {_name}「{_lf_pose}」，违反致命伤持续规则（一旦倒下 LF 必须保持）。"
                        f"建议 LF 写「{_name}仰倒/躺于地」明示终态。"
                    )
                    break

        # 在场判据已在循环开头执行（见上）：这里不再重复调用。

    for w in warnings:
        warn_validation_once("_check_kf_temporal_consistency", f"kf时序一致性: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings,
            "presence_insufficient": insufficient}
def _parse_motion_time_segments(motion_desc: str, total_sec: float) -> list[tuple[float, float]]:
    """从 motion_desc 解析时段列表（v6.76 起委托统一解析器）.

    实现迁至 `shared.motion_segments.parse_segments`。本调用点特有的语义
    （其它调用点不需要）：
      - `implicit_tail=True`：显式时段未覆盖到 duration 末尾时自动补
        `(last_end, total_sec)` 段（间距 > 0.5s）
      - `clamp=True`：end 夹到 total_sec
    统一后分隔符集扩为并集（新增 `至`/`到`/全角 `－`/`～`），与
    timecode 侧口径一致。
    """

    return parse_segments(motion_desc, total_sec, implicit_tail=True, clamp=True)
def _check_kf_time_window_alignment(shots: list[dict], hook: dict = None) -> dict:
    """v6.33 关键帧物理时刻 = motion_desc 时段铁律检查（本类别只报**越窗/顺序**）.

    本类别保留的检测（任一命中即 WARN → visual_risk）：
      2. 时段归属：某 kf 物理时刻 t×duration_sec 不在任一时段内
      3. 时段单调性：kfs 的物理时刻不按时段顺序排列（如 kf0 落在 4-6 秒、kf1 落在 0-2 秒）

    **检测 1（时段覆盖率 / 缺段）已移出本类别**（2026-09-27 用户裁决）：

    旧检测 1「motion_desc 分 N 段而 kfs 数 < N → 缺帧」与新接入质量门的
    `kf_segment_missing`（`quality_issues._kf_segment_missing_issues`，判据同为
    `kf_coverage.analyze`）报的是**同一条缺陷**；两者都在
    `_QUALITY_BLOCKING_CATEGORIES` 里 → **一条缺陷计两次风险**（实测新稿 11 镜里
    8 镜 2 帧/3 段：24 条风险中 8 条是这个重复），且修复 prompt 的 per-shot 告警
    来自 `is_blocking` 过滤 → 同一缺段被写进 prompt 两遍。
    现在缺段**只由 `kf_segment_missing` 一条阻塞**上报；本函数把那段文本收进
    `coverage_warnings`，由调用方登记到**非阻塞**类别 `kf_segment_coverage_diag`
    （保留逐镜日志与报告可追溯性，不再进风险数与 per-shot 告警）。

    仅对 motion_desc 显式分时段的镜头生效；未分段时返回全 pass（不影响非动作镜）。
    """
    from .entry import _split_motion_to_seg_texts  # R4-2.1 懒加载（循环引用消解，调用期解析）
    issues, warnings = [], []
    # 检测 1 的文本（缺段 / 无帧）：**不**进 `warnings`——那条通道在本类别里等于
    # visual_risk，会与 `kf_segment_missing` 重复计量。见 docstring。
    coverage_warnings: list = []
    targets = list(shots) + ([hook] if hook else [])

    for s in targets:
        label = "hook" if (hook and s is hook) else s.get("index", "?")
        motion = (s.get("motion_desc") or "").strip()
        if not motion:
            continue
        # 取 duration_sec
        dur = s.get("duration_sec")
        if not dur or dur <= 0:
            tc = s.get("timecode") or {}
            try:
                start = float(tc.get("start", 0) or 0)
                end = float(tc.get("end", 0) or 0)
                if end > start:
                    dur = end - start
            except (TypeError, ValueError):
                pass
        if not dur or dur <= 0:
            continue
        segs = _parse_motion_time_segments(motion, float(dur))
        if len(segs) < 2:
            # motion_desc 未显式分时段，不强制对齐
            continue
        kfs = s.get("keyframes") or []
        if not isinstance(kfs, list):
            continue
        # 取有效 kf（v6.34 字段迁移：t_sec 走 helper）
        # 08-18 修复：原 `0 < tr < 1` 把 t=0.0/t=1.0 排除了，导致 LLM 把 kf 时刻设为段边界
        # (0.0/0.5/1.0) 时只数到中间 1 帧，误报「缺段」。实际 3 帧 kf 已覆盖 2 段。
        mid_kfs = []
        for kf in kfs:
            if not isinstance(kf, dict):
                continue
            t = get_kf_t_sec(kf, s)
            if t is None or t < 0:
                continue
            if dur > 0 and t > dur + 0.01:
                continue
            # 转换为比例（用于 log + 单调性比较）
            tr = (t / float(dur)) if dur > 0 else 0
            mid_kfs.append((tr, (kf.get("desc") or "").strip(), t))
        mid_kfs.sort(key=lambda x: x[0])
        if not mid_kfs:
            coverage_warnings.append(
                f"镜头{label} motion_desc 显式分 {len(segs)} 段但无任何 kf（缺帧，"
                f"会渲染出'动作凭空出现/消失'）。建议每段至少 1 帧定格关键瞬间。"
            )
            continue

        # 检测 1：时段覆盖率——**一帧只归属一个明确事件**（2026-09-27 用户裁决）。
        #
        # 旧实现让「段边界帧同时覆盖相邻两段」（见下），于是同一个边界帧能把相邻
        # 两段都算成已覆盖；而约束侧 `kf_event_order` 按一帧一段归属 → 同一稿
        # 「一个说缺段、一个说已覆盖」（冻结稿 shot 6/7 的 2-4s 段就是这一例）。
        # 现在两边共用 `kf_coverage.analyze`，口径只有一份：归属取窗口内离段中点
        # 最近的段，边界帧不重复计入。
        _cov = _analyze_kf_coverage(s)
        covered_segments = set(_cov.assigned)
        # implicit 空尾段不需要生成“无事件关键帧”（`required` 已按剥标签正文判过）
        _required_segments = set(_cov.required) or set(range(len(segs)))
        missing_seg_indices = list(_cov.missing)
        if missing_seg_indices:
            seg_summary = "、".join(f"{a:g}-{b:g}秒" for a, b in segs)
            # v6.104.1（2026-09-24 第二十四次重跑实测）：原标题只写「建议：每段生成
            # 1 帧」，模型收到后的实际动作是**改写/合并 motion_desc**（把 3 段写成 2 段），
            # 而 motion 未授权 → 被 `merge_authorized` 回填 → 一条也没解决（resolved=0）。
            # 缺段是**只能靠新增帧**修的缺陷，所以告警直接把「新增几帧、t_sec 取多少」
            # 写成必须动作，并显式禁止用改写 motion 消警——把可确定的都算好交给模型，
            # 不留给它自己选策略。
            #
            # 措辞避免出现 ASCII 整词 `frame_layouts`：文案回退路径
            # （`repair_fields._fields_from_text`）会把该词解析成「授权整个
            # frame_layouts」，而本条需要的授权面由结构化 code 精确给出。
            _mids = "、".join(
                f"{(segs[i][0] + segs[i][1]) / 2:g}" for i in missing_seg_indices)
            # 缺段内容一并给出：新增帧的 desc 必须描写**该段的动作**，否则新帧会
            # 立刻触发 `kf_event_window_mismatch`（实测：模型补了帧但 desc 写的是
            # 别的时段的内容 → 补帧换来一条新阻塞）。
            _seg_txts = []
            # 2026-11-19 第 1 包 M05：此前 `_seg_texts` 从未定义（8afed79 起），NameError
            # 被下方 try 吞掉，缺段内容提示一直为空。
            _seg_texts = _split_motion_to_seg_texts(motion, segs, float(dur))
            for _i in missing_seg_indices:
                _t = ""
                try:
                    _t = str(_seg_texts[_i] or "").strip()
                except Exception:
                    _t = ""
                if _t:
                    _seg_txts.append(f"[{_i}] {_t[:30]}")
            _seg_txt_hint = ("（缺段内容：" + "；".join(_seg_txts) +
                             "——新增帧的 desc 必须描写**该段动作**）") if _seg_txts else ""
            coverage_warnings.append(
                f"镜头{label} motion_desc 分 {len(segs)} 段（{seg_summary}）"
                f"但缺段索引 {missing_seg_indices}，只有 {len(mid_kfs)} 个 kf。"
                f"**必须动作**：在 keyframes 列表**新增 {len(missing_seg_indices)} 帧**"
                f"（t_sec 依次取 {_mids}，即各缺段中点；time_ratio = 段中点 / duration_sec）"
                f"{_seg_txt_hint}，"
                f"并在帧布局的 kfs 列表**按同序号追加等长条目**"
                f"（两表长度必须始终相等）。"
                f"**禁止**改写、删除或合并 motion_desc 来消除本条——"
                f"那只会让诊断消失，动作证据并没有增加。"
            )

        # 检测 2：每个 kf 物理时刻是否落在任一时段内
        orphan_kfs = []
        for tr, desc, t_sec in mid_kfs:
            in_any = any(start - 0.01 <= t_sec <= end + 0.01 for start, end in segs)
            if not in_any:
                orphan_kfs.append((tr, t_sec, desc))
        if orphan_kfs:
            detail = "、".join(
                f"t={tr:.2f}→{ts:.2f}s「{d[:25]}…」" for tr, ts, d in orphan_kfs[:3]
            )
            seg_summary = "、".join(f"{a:g}-{b:g}秒" for a, b in segs)
            warnings.append(
                f"镜头{label} {len(orphan_kfs)} 个 kf 物理时刻不在 motion_desc 时段内"
                f"（{seg_summary}）：{detail}。"
                f"建议：把 kf 的 t_sec 调到对应时段中点（t=段中点，v6.34 直写秒数）。"
            )

        # 检测 3：时段单调性——kfs 应按 t_sec 升序落在各段（首段 → 次段 → …）
        # 简化判定：如果存在"晚段 kf 的 content 含 pre-state 词、早段 kf 含 post-state 词" → 倒装
        seg_index_for_kf = []
        for tr, _, t_sec in mid_kfs:
            idx = -1
            for i, (a, b) in enumerate(segs):
                if a - 0.01 <= t_sec <= b + 0.01:
                    idx = i
                    break
            seg_index_for_kf.append(idx)
        if len(seg_index_for_kf) >= 2 and all(x >= 0 for x in seg_index_for_kf):
            for i in range(1, len(seg_index_for_kf)):
                if seg_index_for_kf[i] < seg_index_for_kf[i - 1]:
                    warnings.append(
                        f"镜头{label} kf 时段顺序倒装：第 {i} 个 kf 物理时刻落到"
                        f"时段 {seg_index_for_kf[i] + 1}，但前一个 kf 落到时段"
                        f" {seg_index_for_kf[i - 1] + 1}（应按时间单调：早段→晚段）。"
                        f"建议按 motion_desc 段顺序生成 kf，不要把晚段画面写到前面。"
                    )
                    break

    for w in warnings:
        warn_validation_once("_check_kf_time_window_alignment", f"kf时间窗对齐: {w}")
    # 检测 1（缺段）走**非阻塞诊断**通道：判据与 `kf_segment_missing` 同源，
    # 这里只留逐镜可读的日志行——不进风险数，也不进 per-shot 修复告警。
    for w in coverage_warnings:
        warn_validation_once("_check_kf_time_window_alignment", f"kf缺段(诊断；阻塞由 kf_segment_missing 单独上报): {w}")
    return {"pass": True, "issues": issues, "warnings": warnings,
            "coverage_warnings": coverage_warnings}
def _check_temporal_plan(shots: list[dict], hook: dict = None) -> dict:
    """v6.77 结构化事件不变式（warning-only）——第二阶段「唯一时间事实源」的校验面.

    把 `motion_desc` 经 `derive_temporal_plan` 派生成**带事件身份**的事件表
    （`event_id` / `start_sec` / `end_sec` / `description`），再用事件身份而非
    「时间窗关键词」检查 KF，四类缺陷各自独立成条：

      1. `kf_outside_events`  错窗帧——KF 的 t_sec 不落在任何事件窗口内
      2. `event_resampled`    **重复采样**——同一事件窗口内出现**近似重合**的多个
         KF（时间跨度 < `_RESAMPLE_EPS` × 帧数）
      3. `event_uncovered`    缺帧——某事件窗口无任何 KF 覆盖
      4. `event_order_reversed` 时序倒装——KF 按 t 升序后其事件序号回退

    **「一个事件允许多少个 KF」的契约（v6.79，发现 5 定案）**：允许多个。v6.33 的
    「kf 物理时刻 = motion_desc 时段铁律」只要求 `kf 个数 >= 时段数`，没要求逐个
    时段恰好一帧；同一时段内的**不同**采样点（如 0-4 秒段内的 t=1.0 与 t=2.0）
    是合法的一镜内渐变，不是缺陷。因此本检查**不把「同事件」本身叫重复**——
    只有两帧几乎落在同一时刻（跨度 < `_RESAMPLE_EPS` × 帧数）才算重复采样。
    原先 docstring 写「≥2 个 KF 即重复」、告警文案写「同段应有且仅有一个定格」，
    与实现和 `test_distinct_samples_in_one_event_are_not_resampled` 互相矛盾
    （审核发现 5 指出的三处不一致），现统一到上面这条契约。

    与既有检查的关系（**有意重叠**，不替换）：
      - 1/3/4 与 `_check_kf_time_window_alignment`、`kf_monotonic` 同源
      - **2 是独有贡献**：`kf_frame_redundancy` 只看相邻帧的文本相似度、
        `kf_timeline_normalize` 只看"完全同刻堆叠"，两者都漏掉「同一事件内
        近似重合但不完全相等」的一对帧（如 0-2 秒段内的 t=1.0 与 t=1.02）——
        它们描述的是同一瞬间，却因为不字面相等而都留在时间线上。

    只做 warning，不改写任何字段。
    """
    from shared.kf_time import get_kf_t_sec
    from shared.motion_segments import (
        bare_range_atoms, derive_temporal_plan, event_of, out_of_window_atoms,
        validate_events,
    )

    warnings: list[str] = []
    # blocking 项：证据**可证伪**的缺陷（引文越出本镜原文窗口）。发现 5：
    # 描述与 motion 段正文「无任何共同内容」只作为 plan 拒绝理由 + 告警——
    # 它是字符级的**必要判据**，场景名词无法穷举（「镜头固定，水面平静」这类
    # 纯环境段的残余词会被误判），把它升级成 blocking 会假封正常镜头。
    # 该表本来就不驱动结构（决定 1：只读），拒绝消费已经足够安全。
    issues: list[str] = []
    # 同事件内两帧「近似重合」的判据：**跨度** < 0.05s × 帧数。
    # 用跨度而非相邻间隔，是为了让夹在中间的一对重复帧也能被判出
    # （t=[1.0, 1.02, 3.0] 相邻间隔 0.02/1.98，只有跨度能一次抓住）。
    _RESAMPLE_EPS = 0.05

    _norm_text = normalize_for_grounding

    def _shot_source_window(shot: dict) -> tuple | None:
        """本镜台词在归一后原文里的窗口（薄封装，实现见 `_source_window_span`）."""
        novel = _state._novel_text_for_validation or ""
        if not novel:
            return None
        return _source_window_span(shot, _norm_text(novel))

    def _quote_grounded(quote: str, shot: dict) -> tuple:
        """`source_quote` 是否能在**本镜原文窗口**内定位 → `(ok, scoped)`.

        - `ok=True`：引文可定位（或无原文可用 → 不判负，避免离线误报）；
        - `scoped=False`：本镜没有可定位的台词，退化为「整章可定位」——
          这种情况只能告警，不能判 blocking（没有窗口就无法证明越界）。
        """
        novel = _state._novel_text_for_validation or ""
        if not novel or not quote:
            return (True, True)
        q = _norm_text(quote)
        if not q:
            return (True, True)
        win = _shot_source_window(shot)
        if win is None:
            return (q in _norm_text(novel), False)
        return (q in _norm_text(novel)[win[0]:win[1]], True)

    def _one(shot: dict, label: str) -> None:
        # v6.77：LLM 直出的 temporal_plan 若不合格，必须**上报**。严格迁移口径是
        # 「格式严格、无歧义的才迁移；解析失败报 regen，不能猜」——所以这里既不
        # 修补也不静默丢弃，而是把原因暴露出来，同时回退到派生继续做结构校验。
        # v6.79：校验带上 motion_desc——「事件表与 motion 分段一一对应」是 schema
        # 自己声明的契约，不传等于没查（发现 10）。
        _motion = str(shot.get("motion_desc") or "")
        try:
            _dur = float(shot.get("duration_sec") or shot.get("duration") or 0)
        except (TypeError, ValueError):
            _dur = 0.0
        _llm = shot.get("temporal_plan")
        if isinstance(_llm, dict):
            _reason = validate_events(_llm.get("events"), _dur, motion_desc=_motion or None)
            if _reason:
                warnings.append(
                    f"{label}: LLM 直出 temporal_plan 不合格（{_reason}）"
                    "——已回退到 motion_desc 派生，未做任何修补"
                )
            else:
                # 结构合格 → 再查证据（发现 10 #2 / 发现 5：引文必须落在**本镜**
                # 的原文窗口内，而不是「整章任意位置」——后者会让「引用同章另一
                # 场景的真实句子」给本镜的虚构事件盖上 grounded 章）。
                _bad_quote, _bad_unscoped = [], []
                for ev in (_llm.get("events") or []):
                    if not isinstance(ev, dict):
                        continue
                    _q = str(ev.get("source_quote") or "")
                    _ok, _scoped = _quote_grounded(_q, shot)
                    if _ok:
                        continue
                    (_bad_quote if _scoped else _bad_unscoped).append(_q)
                if _bad_quote:
                    issues.append(
                        f"{label}: temporal_plan 有 {len(_bad_quote)} 条 source_quote "
                        f"不在**本镜**原文窗口内（{_bad_quote[:2]}）——引文越界，"
                        "该表不得驱动结构写入，需整镜 regen"
                    )
                if _bad_unscoped:
                    warnings.append(
                        f"{label}: temporal_plan 有 {len(_bad_unscoped)} 条 source_quote "
                        f"在整章内也找不到（{_bad_unscoped[:2]}）——本镜无可定位台词，"
                        "范围无法收窄，仅告警"
                    )
        # v6.79：完全落在镜头时长之外的原子段会被 `parse_segments` 丢弃（丢弃是
        # 对的——它们不是本镜的事件），但丢弃必须**可观测**：原实现直接
        # `b = min(b, total_sec)` 会把它变成 `(9.0, 4.0)` 这种反向区间写进事件表，
        # 之后任何 KF 都不可能落进去，事件覆盖/排序判断随之失真（发现 4）。
        # 发现 4：裸范围（没有「秒/s」单位）是被接受的**歧义写法**——它靠
        # 「段首 + 尾部不接量词」才没被误判成人数/步数。审核要求「只报告迁移，
        # 不参与确定性写入」；这里是那半个「报告」：段仍参与事件表（拒绝会丢真实
        # 时段），但每次都会出现在 warnings 里，便于把 LLM 输出推向规范写法。
        if _motion:
            _bare = bare_range_atoms(_motion)
            if _bare:
                warnings.append(
                    f"{label}: motion_desc 有 {len(_bare)} 段使用了**无单位**的时间写法"
                    f"（{_bare[:2]}）——已按裸范围解析，请改写为「N-M秒」"
                )
        if _dur > 0:
            _oow = out_of_window_atoms(_motion, _dur)
            if _oow:
                warnings.append(
                    f"{label}: motion_desc 有 {len(_oow)} 个时段完全越出镜头时长 "
                    f"{_dur:g}s（{[a for a, _s, _e in _oow]}），已从事件表剔除；"
                    "请拆镜或改写动作时段"
                )
        plan = derive_temporal_plan(shot)
        if not plan:
            return
        events = plan.get("events") or []
        kfs = [k for k in (shot.get("keyframes") or []) if isinstance(k, dict)]
        if not kfs:
            return
        tr = []
        for k in kfs:
            t = get_kf_t_sec(k, shot)
            if t is None:
                continue
            ev = event_of(plan, t)
            tr.append((t, ev["event_id"] if ev else None))

        outside = [(t, eid) for t, eid in tr if eid is None]
        if outside:
            warnings.append(
                f"{label}: {len(outside)} 个 kf 物理时刻不落在任何事件窗口内"
                f"（{[round(t,3) for t,_ in outside]}），事件表 {[ev['event_id'] for ev in events]}"
            )

        by_ev: dict[str, list[float]] = {}
        for t, eid in tr:
            if eid is not None:
                by_ev.setdefault(eid, []).append(t)
        for eid, ts in by_ev.items():
            ts_sorted = sorted(ts)
            if len(ts_sorted) >= 2 and (ts_sorted[-1] - ts_sorted[0]) < _RESAMPLE_EPS * len(ts_sorted):
                warnings.append(
                    f"{label}: 事件 {eid} 被 {len(ts_sorted)} 个 kf 重复采样"
                    f"（t={[round(x,3) for x in ts_sorted]}）——同段内两帧几乎同刻，"
                    "属重复采样（同一事件内的不同采样点是合法的）"
                )
        uncovered = [ev["event_id"] for ev in events if ev["event_id"] not in by_ev]
        if uncovered:
            warnings.append(f"{label}: 事件 {uncovered} 无任何 kf 覆盖（缺帧）")

        ranks = []
        for t, eid in sorted(tr, key=lambda x: x[0]):
            if eid is None:
                continue
            ranks.append(next(i for i, ev in enumerate(events) if ev["event_id"] == eid))
        if any(ranks[i] > ranks[i + 1] for i in range(len(ranks) - 1)):
            warnings.append(f"{label}: kf 按 t 升序后其事件序号倒装（{ranks}）")

    for i, shot in enumerate(shots or []):
        if isinstance(shot, dict):
            _one(shot, f"shot{shot.get('index', i)}")
    if isinstance(hook, dict):
        _one(hook, "hook")
    return {"pass": not issues, "issues": issues, "warnings": warnings}
def _check_kf_stage_consistency(shots: list[dict], hook: dict = None) -> dict:
    """v6.40（08-22）新增：kf stage 标签一致性检查（warning-only）.

    v6.34 stage+t_sec 字段迁移后，校验层需补：
      1. stage 必须是 6 值 enum 之一（非法值/缺失 → 报）
      2. stage 与 desc 词表一致性（stage=pre 但 desc 含"已刺入" → 报矛盾）
      3. t_sec 越界（≤0 或 > dur）→ 报

    word tables 来自 `shared.kf_time.KF_STAGE_TYPICAL_WORDS` /
    `KF_STAGE_FORBIDDEN_WORDS`（与 helper 同源，避免硬编码分散）。
    """
    warnings = []
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        label = "hook" if (hook and s is hook) else s.get("index", "?")
        try:
            dur = float(s.get("duration_sec") or s.get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0
        kfs = s.get("keyframes") or []
        if not isinstance(kfs, list):
            continue
        for kf in kfs:
            if not isinstance(kf, dict):
                continue
            stage = get_kf_stage(kf)
            desc = (kf.get("desc") or "").strip()
            t = get_kf_t_sec(kf, s)
            # 1. stage enum 校验（非 None 才检查词表）
            if stage and desc:
                # stage 与 desc 词表匹配
                typical = KF_STAGE_TYPICAL_WORDS.get(stage, ())
                forbidden = KF_STAGE_FORBIDDEN_WORDS.get(stage, ())
                has_typical = any(w in desc for w in typical)
                has_forbidden = any(w in desc for w in forbidden)
                if has_forbidden and not has_typical:
                    # 命中禁用词 + 无典型词 → 矛盾
                    fb_word = next((w for w in forbidden if w in desc), "")
                    warnings.append(
                        f"镜头{label} kf stage={stage!r} 与 desc 矛盾："
                        f"desc 含 stage 禁用词「{fb_word}」（v6.34 stage+t_sec 铁律）"
                    )
            # 2. t_sec 越界
            if t is not None and dur > 0:
                if t <= 0:
                    warnings.append(
                        f"镜头{label} kf t_sec={t:.2f} ≤ 0（必须 0 < t_sec < duration_sec）"
                    )
                elif t > dur + 0.01:
                    warnings.append(
                        f"镜头{label} kf t_sec={t:.2f} > duration_sec={dur:.2f}（越界）"
                    )
    for w in warnings:
        warn_validation_once("_check_kf_stage_consistency", f"kf stage 一致性: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
# ============================================================================
# v6.27 新增：角色状态锁定校验（角色状态锁定表吸收——根治「坐站跳变」）
# ============================================================================
# 短剧 skill 三件套的「角色状态锁定表」核心主张：同一角色在连续镜头中的
# 身体姿势状态（坐/站/蹲/跪/躺/立）不能无动机跳变——上一镜坐着、下一镜
# 忽然站起而镜头/旁白没交代「起身」，视频模型会脑补一个不存在的过渡，
# 导致动作生硬或穿模。aiVideo 没有逐镜状态锁字段，改由跨镜校验兜底：
# 同一角色相邻镜头姿势状态冲突且无「状态转换动作」衔接 → WARN。
_POSE_STATES = ("坐", "站", "蹲", "跪", "躺", "卧", "趴", "立")
# 状态转换动作：任一出现在当前镜 prompt/motion/lf 或下镜 prompt/ff，
# 说明姿势变化有动机交代（起身/坐下/站起/落座/蹲下/跪倒/爬起…），不算跳变
_POSE_TRANSITION_ACTIONS = (
    "起身", "站起", "站了起", "站起身来", "坐起", "坐下", "落座", "入座", "就座",
    "蹲下", "蹲了", "跪倒", "跪下", "跪坐", "卧倒", "躺下", "倒下", "倒地",
    "爬起", "翻身", "起来", "上船", "下船", "上岸", "下岸", "出舱", "进舱",
    "迈步", "踏步", "行走", "走进", "走出", "站到", "走向", "走到", "站定",
    "扶着", "撑地", "撑身", "欠身", "起身离",
)
def _check_pose_continuity(shots: list[dict]) -> dict:
    """跨镜姿势状态连续性检查（角色状态锁定表吸收，根治「坐站跳变」）.

    检测：同一角色出现在相邻镜头时，两镜的姿势状态词（坐/站/蹲/跪/躺）冲突，
    但当前镜结尾 / 下镜开头没有任何「状态转换动作」（起身/坐下/站起等）衔接，
    则提示姿势跳变——视频模型会在两镜之间脑补一个不存在的起身/落座过渡。

    只 WARN 不阻断（姿势状态由 LLM 按原文决定，此处仅提示补动机镜头或衔接动作）。
    """
    warnings = []
    for i in range(len(shots) - 1):
        curr, nxt = shots[i], shots[i + 1]
        ci, ni = curr.get("index", "?"), nxt.get("index", "?")
        if ci == 0 or ni == 0:
            continue  # hook 独立，不参与相邻姿态链
        # 同一角色：取两镜共有的 main_subject 或 prompt 中共同出现的角色名
        # 简化：用「角色锚点 [名: 特征]」提取，兼容 main_subject 直接是角色名
        common_chars = _common_present_characters(curr, nxt)
        if not common_chars:
            continue

        curr_text = ((curr.get("prompt") or "") + " " +
                     (curr.get("motion_desc") or "") + " " +
                     (curr.get("lf_desc") or ""))
        nxt_text = ((nxt.get("prompt") or "") + " " +
                    (nxt.get("ff_desc") or "") + " " +
                    (nxt.get("motion_desc") or ""))
        for char_id in common_chars:
            pose_curr = _extract_pose_for_char(curr_text, char_id)
            pose_nxt = _extract_pose_for_char(nxt_text, char_id)
            if not pose_curr or not pose_nxt or pose_curr == pose_nxt:
                continue  # 未检出姿势或姿势一致 → 无跳变
            # 姿势变了：检查是否有转换动作衔接（当前镜结尾或下镜开头）
            transition_mentioned = any(a in curr_text or a in nxt_text
                                       for a in _POSE_TRANSITION_ACTIONS)
            if transition_mentioned:
                continue  # 有动机交代（起身/坐下…），不算跳变
            warnings.append(
                f"镜头{ci}→{ni}: 角色「{char_id}」姿势状态跳变（{pose_curr}→{pose_nxt}）"
                f"但无「起身/坐下/站起」等转换动作衔接——视频模型会脑补一个不存在的过渡，"
                f"建议补状态转换动作或过渡镜头（角色状态锁定表）。"
            )
    for w in warnings:
        warn_validation_once("_check_pose_continuity", f"角色状态锁定: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_over_shoulder_lock(shots: list[dict], hook: dict = None) -> dict:
    """v6.28 新增：双人对话过肩锁定检查（视频1「对话视角一致性」吸收，规则22.8）.

    同一对话场景组的相邻镜头，一旦某镜用「过肩」机位（通过某角色肩膀拍另一人），
    要求后续镜头延续过肩/正反打逻辑、被拍者视线落向对话对方——禁止一人过肩、
    下镜突然变「看向镜头/看向观众」的单人正打机位，导致对话关系断裂。

    warning-only。越轴翻转（画左/画右）已由 _check_axis_crossing 覆盖，此处不重复。
    """
    issues, warnings = [], []
    targets = list(shots) + ([hook] if hook else [])
    for i in range(len(targets) - 1):
        s1, s2 = targets[i], targets[i + 1]
        # 对话镜头组：相邻两镜都有对白
        if not (s1.get("narration_segment") or "").strip():
            continue
        if not (s2.get("narration_segment") or "").strip():
            continue
        # 同场景（对话组要求座位/朝向连续）
        loc1 = s1.get("location", "") or s1.get("scene", "")
        loc2 = s2.get("location", "") or s2.get("scene", "")
        if not loc1 or loc1 != loc2:
            continue
        # 取 prompt 头部（景别/机位）+ 视线词
        t1 = " ".join([s1.get("prompt", ""), s1.get("ff_desc", "")])
        t2 = " ".join([s2.get("prompt", ""), s2.get("ff_desc", "")])
        # 过肩词：过肩/正反打；被拍者视线看对方 vs 看镜头
        os1 = any(w in t1 for w in ("过肩", "正反打"))
        os2 = any(w in t2 for w in ("过肩", "正反打"))
        look_cam = any(w in t2 for w in ("看向镜头", "看向观众", "看镜头", "直视镜头", "注视观众"))
        if os1 and not os2 and look_cam:
            i2 = s2.get("index", "?")
            warnings.append(
                f"镜头{s1.get('index','?')}→{i2}: 对话组内上镜用「过肩」机位，"
                f"下镜{look_cam and '却写成「看向镜头/观众」' or '却未延续过肩/正反打逻辑'}"
                f"——双人对话被拍者视线应落向对方而非镜头（规则22.8）。"
            )
    for w in warnings:
        warn_validation_once("_check_over_shoulder_lock", f"对话过肩: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _common_present_characters(curr: dict, nxt: dict) -> list[str]:
    """提取相邻两镜共同出现的角色（角色锚点 [名:特征] 或 main_subject）."""
    def extract(shot: dict) -> set:
        found = set()
        text = (shot.get("prompt") or "") + (shot.get("ff_desc") or "") + (shot.get("lf_desc") or "")
        for m in re.finditer(r"\[([^\]：:]{1,8})[:：]", text):
            found.add(m.group(1).strip())
        ms = (shot.get("main_subject") or "").strip()
        if ms and len(ms) <= 6:  # main_subject 是角色名（短、非句子）
            found.add(ms)
        return found

    return sorted(extract(curr) & extract(nxt))
def _extract_pose_for_char(text: str, char_id: str) -> str | None:
    """从文本中提取指定角色的姿势状态词.

    命中顺序：姿势词出现在该角色名附近（前后 6 字内）优先；
    若全句只含一个姿势词且该角色是唯一主体，也接受（简化启发式）。
    """
    char_re = re.escape(char_id)
    # 姿势词在角色名附近（同句片段）
    for pose in _POSE_STATES:
        # 「坐」会误配「坐在」「坐着」——这些其实也是坐姿，接受；
        # 但「立」在「立刻/独立」里不算姿势，需词边界（用后续字排除常见非姿势词）
        if pose == "立":
            if re.search(rf"{char_re}[^。！？；\n]{{0,6}}立(?!刻|即|场|功|足)", text):
                return "立"
        else:
            # 角色名后 6 字内出现姿势词，或姿势词紧邻角色名
            if re.search(rf"{char_re}[^。！？；\n]{{0,6}}{pose}", text):
                return pose
    # 兜底：句子以「角色 姿势」形式出现（如「角色A站」「角色B坐」）
    for pose in _POSE_STATES:
        if pose == "立":
            if re.search(rf"{char_re}\s*立(?!刻|即|场|功|足)", text):
                return "立"
        elif re.search(rf"{char_re}\s*{pose}", text):
            return pose
    return None

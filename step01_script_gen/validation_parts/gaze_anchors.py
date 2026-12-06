"""Step01 validation 拆分件：视线方向 / 视线收敛 / 威胁源-视线耦合 / 服装锚点注入 / 描述锚定。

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



from .state import (
    _get_logger
)
from .common import (
    _shot_tag
)

# ===========================================================================
# ===========================================================================
# 约束共享常量（2026-09-12 随旧 _hard_fix_* 家族删除，从原家族区间迁出：
# constraints/ 下 14 个约束文件 import 这些名字，_EMOTION_ACTION_MAP /
# _LIGHT_POSITION_DESC 被 post_fix 存活代码使用。定义按原文件顺序保留）
# ===========================================================================
_THREAT_GAZE_FIX_RE = re.compile(
    r"(惊恐|望|盯|凝神|凝视|注视|紧盯|目光|望见)[一-龥]{0,12}?(画左|画右|船头|船尾|船梢)"
)
# v6.5: 视线方向检查
def _check_gaze_direction(shots, hook: dict = None, characters: list | None = None) -> dict:
    """检查人物视线方向（镜内词域原则），并覆盖钩子镜头.

    v6.9: 传入 hook，对钩子镜头做同样的视线方向检查
    （此前 hook 视线零校验——钩子若只写「仰头尖叫」「双眼惊愕」
    这类无视线归属的表情，多人惊恐就没了来由）.
    v6.9: 误报过滤——「向」后紧跟纯方位词（向上/向后/向一侧）是运动/动作
    用法而非视线，不再提示；正则终止于分号/括号，避免跨句截断.
    v6.7: 触发词聚焦真正的视线动词。「向/朝」多为运动/站位/说话对象介词
    （朝角色A站立、向船梢、向角色B张嘴质问），被当成视线造成大量误报，
    移出触发集，只保留 看/盯/望/视/瞧/瞄 等视线动词.
    P1-7 修复（08-12）：泛化「视线建议用画左/画右」只对**视线锚定有构图价值的
    镜头**报——同镜 ≥2 角色、或含威胁源（视线汇聚焦点）。单人叙事视角
    （望一眼满天星斗/看他/视而笑）是原文动作，降为静默，不再逐镜刷屏。
    具体检查（尾帧看消失对象、潜伏威胁视线）不受影响，始终保留。
    """
    issues, warnings = [], []
    # 终止于中文标点，避免跨句捕获；触发词只含真正的视线动词
    # v6.10: 「视」会被前缀「影视剧」/机位术语「平视 微仰视 俯视 仰视」误触发
    # （28 镜逐镜报 2 条、刷屏 56 行）——匹配前先剔除这些非视线词，真实视线(看/盯/望)不受影响。
    wrong_pattern = re.compile(r'[看盯望瞧瞄注视][^，。,\.；;：:（()）【】]{0,10}')
    correct_dirs = {'画左', '画右', '画上方', '画下方', '画前', '画后'}
    # 「向」+ 纯方位/动作词 = 运动用法，不是视线（如向上冲出/抓向船舷/偏向一侧）
    motion_after = re.compile(r'^向[上下左右前后内外旁中一侧过身]')
    # P1-7：已知角色名 + 威胁源词，判定「视线锚定有构图价值」的镜头
    defined_ids = frozenset(
        c.get("identifier", "") for c in (characters or []) if c.get("identifier")
    )
    _threat_words = ("刺客", "杀手", "黑衣人", "黑影", "神秘人", "蒙面人", "潜伏", "伏击")

    def _gaze_critical(text: str) -> bool:
        """该镜视线是否值得锚定：同框 ≥2 角色，或含威胁源（视线汇聚焦点）."""
        present = [c for c in defined_ids if c and c in text]
        return len(present) >= 2 or any(t in text for t in _threat_words)

    def _check_one(shot: dict, label: str):
        nonlocal issues, warnings
        idx = shot.get('index', '?')
        tag = _shot_tag(label, idx)
        prompt = shot.get('prompt', '')
        ff_desc = shot.get('ff_desc', '')
        lf_desc = shot.get('lf_desc', '')
        # v1.1：拼入 lf_desc——尾帧角色视线此前零校验（"角色B目光盯着画右水面刺客
        # 消失之处"被画右锚点放行且错别字无检测）
        text = f"{prompt} {ff_desc} {lf_desc}"

        # v1.1：尾帧角色看向"消失对象"检测——场景含受伤结果对象（角色A倒下）时，
        # 角色应看向被刺倒的同伴，而非已消失的刺客/水面
        _victim_hints = ("倒下", "仰面倒", "仰面躺", "中刀", "被刺", "心口", "洇开", "倒地")
        _lost_objects = ("消失之处", "消失处", "水面刺客", "刺客消失", "没入之处", "水中刺客")
        if lf_desc and any(h in lf_desc for h in _victim_hints):
            _gaze_lost = re.search(
                r'[目光双眼眼神视线][^，。；！？]{0,3}[盯看望][^，。；！？]{0,12}',
                lf_desc,
            )
            if _gaze_lost:
                _seg = _gaze_lost.group()
                if any(l in _seg for l in _lost_objects):
                    warnings.append(
                        f"{_shot_tag(label, idx)}: 尾帧角色目光看向「{_seg[:20]}」——已消失的刺客/水面，"
                        f"不是动作结果对象。场景含受伤结果（角色A倒下），角色应看向被刺倒的"
                        f"同伴角色A（自动修复见 vimax_bridge.fix_lf_desc_gaze）。"
                    )

        # 先剔除机位/前缀术语/视类词，避免其内部「视」被误当视线
        # （影视剧/平视/微仰视/俯视/仰视；v6.33 补 视频/影视/视图——「视频」会被
        # wrong_pattern 捕获成「视频」，镜头3/4 的独立「视」也是此类词根碎片）
        clean_text = re.sub(r'影视剧|平视|微仰视|俯视|仰视|视角|镜头视角|视频|影视|视图', '', text)

        # v6.27：潜伏威胁（只露眼睛/头肩/半身藏水中）视线朝向校验——只露眼睛的潜伏
        # 姿态最易被画成正对镜头，必须显式写「自水面下斜望画X」+「禁止正对镜头」，
        # 否则模型会把潜伏威胁画成看向观众（threat-gaze-coupling 规则41.3 的补充校验）。
        # 具体检查不随 P1-7 泛化门控，始终保留（含威胁源，本就满足构图价值）。
        _lurking_hints = ("只露一双", "只露出一双", "仅露一双", "只露头肩", "半身藏于", "潜伏水下", "潜于水下", "藏身水中")
        if any(h in text for h in _lurking_hints):
            _lurking = re.search(r'[目光双眼眼神][^，。；！？]{0,3}[盯看望斜望][^，。；！？]{0,16}', text)
            if _lurking:
                _seg = _lurking.group()
                if not any(d in _seg for d in correct_dirs):
                    warnings.append(
                        f'{tag}: 潜伏威胁（只露眼睛/头肩）视线 {_seg} 缺方位锚定，'
                        f'应写「目光自水面下斜望画X的[目标]，侧向朝向目标，禁止正对镜头」'
                        f'——否则水面露眼最易画成正对镜头（规则41）。'
                    )

        # P1-7（08-12）：泛化视线建议只对「构图价值镜头」报（同框≥2角色/含威胁源）；
        # 单人叙事视角（望一眼满天星斗/看他/视而笑）是原文动作，静默不刷屏。
        if _gaze_critical(text):
            wrong = []
            for m in wrong_pattern.finditer(clean_text):
                w = m.group()
                # 过滤运动用法（「向」后接方位词）+ 已含画左/画右的画内锚点
                if motion_after.match(w) or any(d in w for d in correct_dirs):
                    continue
                # v6.33：跳过单字「视」——凝视/巡视/审视 等词根碎片，非独立视线动作
                # （镜头3/4 误报「视线描述 ['视']」，08-12 日志）
                if len(w) == 1 and w == '视':
                    continue
                wrong.append(w)
            if wrong:
                warnings.append(f'{tag}: 视线描述 {wrong} 建议用画左/画右等')

            has_correct = any(d in text for d in correct_dirs)
            if not has_correct and ('看向' in text or '盯着' in text):
                warnings.append(f'{tag}: 建议用空间方向词(画左/画右/画上方)')

    for shot in shots:
        _check_one(shot, '镜头')

    # 钩子镜头（index=0）同样纳入视线方向检查
    if hook and isinstance(hook, dict):
        _check_one(hook, '钩子镜头(index=0)')

    for w in warnings:
        _get_logger().info(f'视线方向: {w}')
    return {'pass': True, 'issues': issues, 'warnings': warnings}
# 视线锚定正则：角色名 + 视线词 + 视线动词 + 画左/画右/画上方/画下方。
# 注意：不跨逗号（逗号分隔的多个角色各自成锚点，跨逗号会误把"角色A"当
# 「角色B目光盯向…」的宾语）；名字非贪婪且不含视线词（防止"角色B目光"被
# 当名字捕获）。
_GAZE_ANCHOR_RE = re.compile(
    r'([一-鿿]{2,4}?)(?:目光|双眼|眼睛|眼神|视线)[^，。；！？\n]{0,6}?'
    r'(?:盯|看|望|视|瞄)[^，。；！？\n]{0,4}?(画左|画右|画上方|画下方)'
)
def _check_gaze_convergence(shots: list[dict], hook: dict = None) -> dict:
    """检查多人同框镜头视线是否汇聚到同一焦点（规则22.7/13.5/41，warning-only）.

    同一镜头 ≥2 个角色各自有视线锚定（画左/画右）时，若落点方向明显分歧
    （画左 与 画右 并存），且无台词/动作依据说明是多人分散环视 → 提示让
    视线汇聚到同一威胁焦点（视线三角）。
    """
    warnings = []

    def _check_one(shot: dict, label: str):
        idx = shot.get("index", "?")
        text = " ".join([
            shot.get("prompt", "") or "", shot.get("ff_desc", "") or "",
            shot.get("lf_desc", "") or "", shot.get("motion_desc", "") or "",
        ])
        # 收集所有「角色 + 视线动词 + 画X」锚点
        anchors = _GAZE_ANCHOR_RE.findall(text)
        if len(anchors) < 2:
            return  # 少于 2 个角色视线锚定，无需收敛判定
        # 统计各落点方向（findall 返回 (角色, 画X) 二元组）
        dirs = set(a[1] for a in anchors)
        # 画左 与 画右 并存 = 明显分歧（画上方/画下方并存可算对立，但画左/右
        # 是最常见的视线对撞）
        has_left = "画左" in dirs
        has_right = "画右" in dirs
        if not (has_left and has_right):
            return  # 视线同向或单向，无分歧
        # 排除「多人分散环视」的合法依据：台词/动作写明各方看不同目标
        # （如「三人围坐，各怀心事」）——简化为：有明确「各自/分别/环视/扫视」
        # 词则不提示
        if any(k in text for k in ("各自", "分别", "环视", "扫视", "四顾", "左顾右盼")):
            return
        # 多人视线分歧：画左 与 画右 并存
        left_subs = sorted({a[0] for a in anchors if a[1] == "画左"})
        right_subs = sorted({a[0] for a in anchors if a[1] == "画右"})
        warnings.append(
            f"{_shot_tag(label, idx)}: 多人同框视线散焦——{left_subs} 看画左、{right_subs} 看画右，"
            f"各看各的方向。规则22.7/13.5 要求所有视线汇聚到同一威胁焦点形成视线三角"
            f"（威胁→目标、发现者→威胁），多人各看一方会让观众读不出冲突焦点。"
            f"应让非威胁侧角色的视线落向威胁源（如'角色B看向画右水中的刺客'）。"
        )

    for shot in shots:
        _check_one(shot, "镜头")
    if hook and isinstance(hook, dict):
        _check_one(hook, "钩子镜头(index=0)")

    for w in warnings:
        _get_logger().warn(f"视线收敛: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}
def _check_gaze_state_conflict(shots: list[dict], hook: dict | None = None,
                               characters: list | None = None) -> dict:
    """gaze_target 与「无视线状态」互斥检查（09-13 hook ff 视线矛盾根因）.

    schema 强制 spec 每角色必填 gaze_target，LLM 对「双目紧闭/昏迷」角色也
    只能编一个视线目标——QC 拿编出来的锚点问 VLM 必判 no，删帧重抽 3 次
    耗尽（hook ff 角色A双目紧闭 vs「视线看向画右刺客」实测，kf spec 复制把
    矛盾灌进每个 kf）。

    逐帧（ff/lf/kf spec 条目）：gaze_target 为真实目标（≠无/无视线）且该角色
    处于无视线状态（shared.frame_spec.gaze_blocked_for：pose/position 含状态
    词，或帧 desc 中状态词 ±12 字内有角色名）→ WARN（正确写法：gaze_target
    填「无」）。warning-only：观察一轮误报率再定是否升级 issue 触发修复轮。
    """
    from shared.frame_spec import gaze_blocked_for, is_on_screen
    issues, warnings = [], []
    checks = [(s, f"镜头{s.get('index')}") for s in shots]
    if hook:
        checks.insert(0, (hook, "钩子"))
    for shot, label in checks:
        fl = shot.get("frame_layouts") or {}
        kfs_data = shot.get("keyframes") or []
        frames = [("ff", fl.get("ff") or [], shot.get("ff_desc", "") or ""),
                  ("lf", fl.get("lf") or [], shot.get("lf_desc", "") or "")]
        kfs_spec = fl.get("kfs") or []
        for ki in range(len(kfs_data)):
            spec = kfs_spec[ki] if ki < len(kfs_spec) else []
            desc = (kfs_data[ki] or {}).get("desc", "") if isinstance(kfs_data[ki], dict) else ""
            frames.append((f"kf{ki}", spec if isinstance(spec, list) else [], desc or ""))
        for flabel, spec_entries, frame_text in frames:
            _frame_names = [str(e.get("name", "")).strip()
                            for e in spec_entries
                            if isinstance(e, dict) and is_on_screen(e)]
            for e in spec_entries:
                if not is_on_screen(e):
                    continue
                name = str(e.get("name", "")).strip()
                gaze = str(e.get("gaze_target", "")).strip()
                if not name or not gaze or gaze in ("无", "无视线"):
                    continue
                if gaze_blocked_for(name, e, frame_text, _frame_names):
                    warnings.append(
                        f"{label} {flabel}: {name} 处于无视线状态（双目紧闭/昏迷类）但 "
                        f"gaze_target=「{gaze}」——闭眼角色画不出视线，QC 必败烧重试；"
                        f"gaze_target 应填「无」")
    return {"pass": True, "issues": issues, "warnings": warnings}
# v6.25: 威胁源-视线耦合检查（规则41）
# v6.43 重构：统一从 prompt_semantic.registry 引入
from step01_script_gen.prompt_semantic import (  # noqa: F401
    THREAT_WORDS_ENLARGED as _THREAT_WORDS,
)
# 潜伏态威胁免朝向（规则48：潜伏水下/藏匿中无需朝向目标；与 B2 注入共用）
_RULE48_LURKING = ("潜伏水下", "微露水面", "藏于水下", "水下轮廓", "藏身水下")
# 「发现者视线指向某威胁」的表达（视线锁定/紧盯/看向 + 威胁词）
_THREAT_GAZE_RE = re.compile(
    r'[视线目光双眼眼神]?[^。；！？]{0,8}[盯看望锁][^。；！？]{0,10}(刺客|杀手|黑衣人|黑影|水中|水下)'
)
def _check_threat_gaze_coupling(shots: list[dict], hook: dict = None) -> dict:
    """v6.25 新增：威胁源-视线耦合检查（规则41）.

    从 hook 调试学到的教训：威胁源（刺客）的站位必须与「发现者」的视线方向
    逻辑自洽。v6 构图里把刺客移到画左（船尾侧），结果中舱的角色B朝画右看
    根本看不到——反而是画右船头的角色A先发现，逻辑崩坏。

    本检查聚焦两类问题（warning-only）：
    1. **威胁源朝向不明/背对目标**：威胁源（刺客）描述里没写它朝向目标方向
       （画左/画右），或写了朝向但没对齐「盯目标」。
    2. **视线所指与威胁方位矛盾**：角色「视线锁定画X的威胁」，但威胁源
       描述里方位（画X）与视线方向不一致——发现者看的不是威胁所在处。
    """
    issues, warnings = [], []
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        text = " ".join([s.get("prompt", ""), s.get("ff_desc", ""),
                         s.get("lf_desc", ""), s.get("motion_desc", "")])
        label = "hook" if (hook and s is hook) else s.get("index", "?")

        # 1. 有威胁源但无朝向目标：威胁源该「紧盯/朝向某方向的目标」，若只写
        #    「潜伏水下」而无朝向目标，容易画成背对或正对镜头（hook 实测）
        has_threat = any(w in text for w in _THREAT_WORDS)
        # v6.35（P1-1）结构化威胁源朝向（站位台吸收）：char_layout.facing 直读，
        # 比文本正则更准——「背对镜头/正对镜头」是规则41 死穴，文本写法多变易漏。
        layout = s.get("char_layout") or []
        layout_threat = ""  # 威胁源在 char_layout 中的名字
        layout_facing = ""  # 对应 facing
        if isinstance(layout, list):
            for item in layout:
                if isinstance(item, dict):
                    nm = str(item.get("name", "")).strip()
                    if any(w in nm for w in _THREAT_WORDS):
                        layout_threat = nm
                        layout_facing = str(item.get("facing", "")).strip()
                        break
        layout_bad_facing = bool(layout_facing) and (
            "背对" in layout_facing or "正对镜头" in layout_facing)

        if has_threat or layout_threat:
            # 威胁源是否有「面向目标」的朝向表达：朝画X/紧盯画X/侧身/望向X
            # （char_layout 的 facing 指向目标也算——如「面向画左的角色A」）
            threat_has_target = any(
                k in text for k in (
                    "朝画", "紧盯画", "盯向画", "望画", "侧身", "朝向", "面向",
                    "逼近", "逼近画",
                    # v6.34：与 _check_ff_desc_anchors 朝向句式表对齐（08-15 审计）
                    "刺向", "劈向", "扑向", "扎向", "斩向", "砍向", "挥向",
                    "冲向", "探向", "逼向", "刀尖朝", "剑尖朝", "匕首朝",
                    "举过头顶", "高举", "抵住", "对准", "正对",
                    "即将刺", "即将劈", "即将扑", "即将跃", "即将砸",
                )
            )
            if layout_facing and any(k in layout_facing for k in ("面向", "朝向", "盯向", "望向")):
                threat_has_target = True
            if layout_bad_facing:
                # 结构化命中背对/正对镜头——精确告警，替代笼统的「未写朝向目标」
                warnings.append(
                    f"镜头{label}: char_layout 威胁源「{layout_threat}」朝向「{layout_facing}」"
                    f"——规则41要求威胁源侧身朝向目标，禁止背对目标或正对镜头，"
                    f"否则发现者看不到它、模型也画不对攻击方向"
                )
            elif not threat_has_target:
                warnings.append(
                    f"镜头{label}: 威胁源（刺客/黑衣人等）未写朝向目标——应写明它"
                    f"「侧身朝画X/紧盯画X/朝向目标」，否则模型易画成背对目标或正对镜头"
                    f"（威胁源-视线耦合规则41）。"
                )

        # 2. 发现者视线方向 vs 威胁方位矛盾：
        #    「视线锁定画右的刺客」→ 威胁源（刺客）应摆在画右；若威胁源的
        #    方位描述（画左/画右）与视线方向相反，发现者看的不是威胁
        #    （hook 实测：角色B「视线锁定画右水下刺客」，但刺客被排到画左，
        #     逻辑崩坏——中舱角色B朝画右看，画右是船头角色A，画左才是刺客）。
        gaze_match = _THREAT_GAZE_RE.search(text)
        if gaze_match:
            seg = gaze_match.group()
            gaze_dir = next((d for d in ("画左", "画右") if d in seg), None)
            if gaze_dir:
                # 威胁源（刺客）自身的方位：找「刺客/黑衣人/潜伏 附近」的方位词
                threat_spot = next(
                    (d for d in ("画左", "画右")
                     if any(t in text for t in _THREAT_WORDS)
                     and d in text and d != gaze_dir),
                    None,
                )
                if threat_spot:
                    warnings.append(
                        f"镜头{label}: 视线-威胁方位矛盾——发现者「{seg[:26]}」，"
                        f"视线指{gaze_dir}，但威胁源（刺客）方位写的是{threat_spot}"
                        f"（画{gaze_dir}反侧）。威胁源必须与发现者视线同向摆放，"
                        f"否则发现者看到的不是威胁（威胁源-视线耦合规则41）。"
                    )
    for w in warnings:
        _get_logger().warn(f"威胁源-视线耦合: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
_FF_DESC_COLOR_WORDS = (
    "素白", "月白", "雪白", "霜白", "玄色", "墨色", "鸦青", "青灰", "炭黑",
    "鹅黄", "藕荷", "绯红", "绛红", "黛青", "藏青", "宝蓝", "靛蓝",
    "杏黄", "杏红", "桃红", "柳绿", "竹青", "素青", "玄", "绯", "绛", "黛", "翠", "朱",
)
_FF_DESC_GARMENT_WORDS = (
    "劲装", "道袍", "长衫", "纱衣", "缁衣", "斗篷", "小帽", "轻袍", "白袍",
    "青袍", "玄袍", "黑袍", "红袍", "袍", "衫", "裳", "袄", "氅", "裙", "甲",
)
_FF_DESC_SIZE_RE = re.compile(r"\d+(?:\.\d+)?\s*米")
def _extract_dress_tokens(dynamic_features: str) -> tuple[list[str], list[str]]:
    """从角色衣着描述提取「服装色词 / 衣词」，供 ff_desc 重述检查（规则13.7）.

    例：角色A「素白色轻袍…」→ (["素白"], ["轻袍", "袍"])；
        角色B「一袭春衫…」→ ([], ["衫"])；刺客「浑身湿透…」→ ([], []) 跳过。
    """
    dyn = dynamic_features or ""
    colors = [c for c in _FF_DESC_COLOR_WORDS if c in dyn]
    garments = [g for g in _FF_DESC_GARMENT_WORDS if g in dyn]
    return colors, garments
# ============================================================================
# 08-15 B1/B2：ff/lf 确定性锚注入（规则13.7 服装色防漂色 / 规则41 威胁朝向防背对）
#
# B1 服装色锚：出镜角色缺服装色词时，在角色名后插「（色+衣）」短锚——比让 LLM
#   「记得重述」稳一个数量级（check 判定：_extract_dress_tokens 提取的 token 任一
#   在帧中即过，注入的锚必含其一，必然清除告警）。
# B2 威胁朝向：威胁源缺朝向时注入「侧身朝画X/面向目标」——check 判定：_THREAT_WORDS
#   命中 + 非潜伏 + 无朝向词（_THREAT_FACING_WORDS）→ 报。注入与判定用同一词表。
# ============================================================================
# 威胁源朝向表达（_check_frame_desc_anchors A 判定同源——共享单一词表防漂移）
# v6.43 重构：基础词从 prompt_semantic.registry 引入，validation 扩展
from step01_script_gen.prompt_semantic import (  # noqa: F401
    THREAT_FACING_WORDS as _PS_THREAT_FACING,
    THREAT_GONE_WORDS as _PS_THREAT_GONE,
)
_THREAT_FACING_WORDS = (
    *_PS_THREAT_FACING,
    # validation 扩展（更具体的朝向/动作短语）
    "朝画", "面向", "面朝", "朝向", "侧身", "紧盯画", "盯向画",
    "望画", "望向", "逼近", "逼近画", "刀尖对准", "正对目标",
    "对准画", "指向画", "刺向", "劈向", "扑向", "扎向", "斩向", "砍向", "挥向",
    "冲向", "探向", "逼向", "刀尖朝", "剑尖朝", "匕首朝",
    "举过头顶", "高举", "抵住", "对准", "正对",
    "即将刺", "即将劈", "即将扑", "即将跃", "即将砸",
)
# 威胁已没入/消失 → 免朝向（与 keyframes 检查 threat_gone 同口径：没入水下的
# 刺客无需朝向目标——「刺客已没入水中、水面只剩涟漪」不该被要求朝向）
_THREAT_GONE_WORDS = _PS_THREAT_GONE
def _inject_dress_anchor(frame: str, characters) -> str:
    """08-15 B1：ff/lf 出镜角色缺服装色锚时，在角色名首现后插「（色+衣）」短锚.

    判定与 _check_frame_desc_anchors D 对称：角色名在帧中 + dynamic_features 有
    服装色/衣词 + 帧中无任何已提取 token → 注入。锚 = 色+衣（素白轻袍）或单衣词
    （衫）——都是 _extract_dress_tokens 会提取的词，注入后必然清除告警。
    step02a 帧生成还会注入完整 static+dynamic，此处只做脚本层短锚（防 ff/lf 漂色）。
    """
    if not frame or not characters:
        return frame
    for c in characters:
        ident = c.get("identifier") or ""
        if not ident or ident not in frame:
            continue
        dyn = c.get("dynamic_features") or ""
        colors, garments = _extract_dress_tokens(dyn)
        if not colors and not garments:
            continue  # 无衣着描述（如刺客「浑身湿透」），无法锚定，跳过
        if any(x in frame for x in colors) or any(x in frame for x in garments):
            continue  # 帧中已有服装锚
        if colors and garments:
            anchor = colors[0] + garments[0]          # 素白轻袍
        elif colors:
            anchor = colors[0] + "衣"
        else:
            # 单衣词（衫/袍）→ 从 dynamic 里取含该衣词的完整词（春衫/长衫），
            # 避免注入「角色B（衫）」这种单字锚
            import re as _re
            _m = _re.search(r"[一-鿿]{0,2}" + garments[0], dyn)
            anchor = _m.group() if _m else garments[0]
        frame = frame.replace(ident, f"{ident}（{anchor}）", 1)
    return frame
def _inject_threat_facing(frame: str, shot: dict) -> str:
    """08-15 B2：威胁源在 ff/lf 缺朝向锚时注入朝向（规则41 防背对目标）.

    优先级：① char_layout 威胁的 facing（真实站位意图，如「面向画右的角色A」）
    ② 画面方向反推（威胁在画右 → 侧身朝画左）③ 默认侧身朝画左。
    潜伏（_RULE48_LURKING）与已没入/消失（_THREAT_GONE_WORDS）不注入——前者
    无需朝向、后者给「已没入」硬加朝向是语义错误。
    """
    if not frame or not any(w in frame for w in _THREAT_WORDS):
        return frame
    if any(k in frame for k in _RULE48_LURKING) or any(g in frame for g in _THREAT_GONE_WORDS):
        return frame
    if any(k in frame for k in _THREAT_FACING_WORDS):
        return frame
    # ① char_layout 威胁 facing（站位意图权威）
    for x in (shot.get("char_layout") or []):
        nm = x.get("name") or ""
        if any(t in nm for t in _THREAT_WORDS) and x.get("facing"):
            return f"{frame}，{x['facing']}"
    # ② 画面方向反推：威胁所在侧 → 面向对侧
    if "画右" in frame:
        return f"{frame}，侧身朝画左"
    if "画左" in frame:
        return f"{frame}，侧身朝画右"
    # ③ 默认
    return f"{frame}，侧身朝画左"
# 场景物体类别词（识别 ff_desc 中的空间物体，用于「bank 未覆盖才要求尺寸锚」）。
# 只用复合词：单字「船/舟/车」会命中「船头/船尾/船舷」等已知船的方位词（误报），
# 复合词（小舟/马车/厅堂…）才是「独立物体」的信号。
_SCENE_OBJ_HINT_WORDS = (
    "舴艋舟", "小舟", "扁舟", "画舫", "乌篷船", "马车", "牛车", "轿子",
    "厅堂", "院落", "宝塔", "拱桥", "楼阁", "山寨", "府邸",
)
def _check_size_anchor_warnings(shots: list[dict], hook: dict | None) -> list[str]:
    """规则25：ff_desc 尺寸锚检查（Plan B 2026-08-14）——bank 未覆盖才要求.

    职责分工：场景物体尺寸的**渲染权威来源是 objects_bank 注入**
    （vimax_bridge._inject_object_size_anchor 在帧/视频 prompt 拼入「长X米宽Y米」）。
    因此 ff_desc 只在「物体不在 bank」时才有自足义务——此时注入帮不上，
    ff_desc 若缺尺寸锚，首帧比例就可能漂。

    判定：ff_desc 含场景物体复合词（小舟/马车/厅堂…）但：
    - 无「N米」尺寸锚 且
    - 整镜文本（location/scene/ff/lf/motion/prompt/main_subject）不含任何 bank 物体
      术语（identifier/consistent_terms/subtype——命中即 bank 覆盖、注入会兜底）
    → WARN（bank 外新物体缺尺寸锚）。
    """
    out = []
    try:
        from shared.scene_objects_bank import SceneObjectsBank
        bank = SceneObjectsBank()
        bank.load()
    except Exception:
        return out
    bank_terms = set()
    for ident in bank.get_all_identifiers():
        obj = bank.get_object(ident) or {}
        bank_terms.add(ident)
        bank_terms.update(obj.get("consistent_terms") or [])
        if obj.get("subtype"):
            bank_terms.add(obj["subtype"])
    bank_terms = {t for t in bank_terms if t}

    targets = (([hook] if hook and isinstance(hook, dict) else [])
               + list(shots))
    for s in targets:
        label = "钩子镜头(index=0)" if (hook and s is hook) else f"镜头{s.get('index', '?')}"
        ff = (s.get("ff_desc") or "").strip()
        if not ff:
            continue
        if _FF_DESC_SIZE_RE.search(ff):
            continue  # 已有尺寸锚
        # bank 覆盖判定：与 _inject_object_size_anchor 同口径，整镜文本匹配
        probe = " ".join(filter(None, [
            s.get("location", ""), s.get("scene", ""), ff,
            s.get("lf_desc", ""), s.get("motion_desc", ""),
            s.get("prompt", ""), s.get("main_subject", ""),
        ]))
        if any(t in probe for t in bank_terms):
            continue  # bank 覆盖，注入兜底，ff_desc 免写
        hits = [w for w in _SCENE_OBJ_HINT_WORDS if w in ff]
        if hits:
            out.append(
                f"{label}: ff_desc 出现场景物体「{hits[0]}」但缺尺寸锚且不在物体库"
                f"（规则25）——该物体无法靠 bank 注入补尺寸，ff_desc 必须写出锚定尺寸"
                f"（如「舴艋舟长约7米」），否则首帧比例漂移。"
            )
    return out
def _check_frame_desc_anchors(text: str, label: str,
                              known_chars, char_dress) -> list[str]:
    """对单段画面描述（ff_desc/lf_desc）做 A/B/D 三类锚点检查（v6.35）.

    与 ff_desc 相同口径套到 lf_desc——尾帧同样喂图片模型，缺锚 → 尾帧漂色/
    比例漂/威胁背对，首尾帧风格断裂（08-15 审计 P17 遗留：锚点只查 ff 一半）。
    A. 威胁源朝向锚（规则41）  B. 视线-威胁方位矛盾  D. 出镜角色服装色重述
    """
    out: list[str] = []
    if not text:
        return out

    # --- A. 威胁源朝向锚 ---
    if (any(w in text for w in _THREAT_WORDS)
            and not any(k in text for k in _RULE48_LURKING)
            # 08-15 B2：威胁已没入/消失 → 免朝向（「刺客已没入水中、水面只剩涟漪」
            # 不该被要求朝向，与 keyframes threat_gone 同口径）
            and not any(g in text for g in _THREAT_GONE_WORDS)):
        # 08-15 共享 _THREAT_FACING_WORDS 单一词表（含 v6.34 补的武器指向/攻击预备）
        has_facing = any(k in text for k in _THREAT_FACING_WORDS)
        if not has_facing:
            out.append(
                f"{label}: 出现威胁源（刺客/黑影等）但无朝向/目标锚定"
                f"（规则41）——画面描述是图片输入，威胁源必须写明「侧身朝画X/刀尖"
                f"对准[目标]/目光望向画X的[角色]」，否则模型画成背对目标或正对镜头。"
            )

    # --- B. 视线-威胁方位矛盾 ---
    gm = _THREAT_GAZE_RE.search(text)
    if gm:
        seg = gm.group()
        gaze_dir = next((d for d in ("画左", "画右") if d in seg), None)
        if gaze_dir:
            threat_dir = next(
                (d for d in ("画左", "画右")
                 if d in text and d != gaze_dir and any(t in text for t in _THREAT_WORDS)),
                None,
            )
            if threat_dir:
                out.append(
                    f"{label}: 视线-威胁方位矛盾——「{seg[:26]}」视线指"
                    f"{gaze_dir}，但威胁源方位写{threat_dir}（规则41）。威胁源必须与"
                    f"发现者视线同向摆放，否则发现者看到的不是威胁。"
                )

    # --- D. 出镜角色服装色重述（规则13.7） ---
    # `known_chars` 是集合（见下方 `_check_ff_desc_anchors` 的构造），**必须排序后
    # 再拼消息**：集合迭代顺序随 PYTHONHASHSEED 变化，未排序时同一份脚本在不同
    # 进程里会产出字面不同的 advisory，`quality_sha256` 于是每次重建都不一样
    # （2026-11-14 实测：同一候选两次重建得到两个不同的摘要，冻结身份不可复现）。
    onstage = [c for c in sorted(known_chars) if c and c in text]
    missing_dress = []
    for c in onstage:
        dyn = char_dress.get(c, "") or ""
        colors, garments = _extract_dress_tokens(dyn)
        if not colors and not garments:
            continue  # 角色无衣着描述（如刺客「浑身湿透」），无法锚定，跳过
        if not (any(x in text for x in colors) or any(x in text for x in garments)):
            hint = (colors or garments)[0]
            missing_dress.append(f"{c}({hint})")
    if missing_dress:
        out.append(
            f"{label}: 未重述出镜角色关键服装色 {missing_dress}"
            f"（规则13.7 防漂色）——不重述时衣服色只靠肖像软锚，重渲必漂。"
        )
    return out
def _check_ff_desc_anchors(shots: list[dict], hook: dict = None,
                           characters: list | None = None) -> dict:
    """Plan A（2026-08-14 → v6.35 补 lf 对称）：ff_desc/lf_desc 全锚点检查.

    v6.35（08-15 审计 P17 遗留）：锚点此前只查 ff_desc，尾帧同样喂图片模型，
    缺锚 → 尾帧漂色/比例漂/威胁背对，首尾帧风格断裂。A/B/D 三类锚点现对称
    套到 lf_desc。
    """
    issues, warnings = [], []
    labels = [(s, f"镜头{s.get('index', '?')}") for s in shots]
    if hook and isinstance(hook, dict):
        labels.append((hook, "钩子镜头(index=0)"))

    known_chars = {c.get("identifier") for c in (characters or []) if c.get("identifier")}
    char_dress = {c.get("identifier"): c.get("dynamic_features", "")
                  for c in (characters or []) if c.get("identifier")}

    for shot, label in labels:
        ff = (shot.get("ff_desc") or "").strip()
        lf = (shot.get("lf_desc") or "").strip()
        # 尾帧画面描述：ff/lf 内容相同时不重复检查（lf 继承 ff 锚点）
        if ff and lf and ff == lf:
            lf = ""
        for frame_text, frame_tag in ((ff, "ff_desc"), (lf, "lf_desc")):
            if not frame_text:
                continue
            for w in _check_frame_desc_anchors(
                frame_text, f"{label}: {frame_tag}", known_chars, char_dress,
            ):
                warnings.append(w)

    # --- C. 场景物体首现镜尺寸锚（规则25，需 objects_bank；ff 专属——
    # bank 注入同时兜底 lf，lf 免写） ---
    warnings.extend(_check_size_anchor_warnings(shots, hook))

    for w in warnings:
        _get_logger().warn(f"ff描述锚点: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}

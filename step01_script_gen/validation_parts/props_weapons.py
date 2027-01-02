"""Step01 validation 拆分件：道具 / 武器 / 持握合法性 / 空间锚定 / 致命伤连续性。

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
    warn_validation_once,
)
from .common import (
    EMPTY_SCENE_SUBJECTS,
    _is_combat_shot
)

# --- 5. 提示词污染检测：无效关键词列表 ---
_INVALID_PROMPT_KEYWORDS = {
    "8K清晰度", "8k清晰度", "8K画质", "8k画质", "超高清", "HD画质",
    "无AI感", "无AI痕迹", "无AI味道", "不像AI", "AI感",
    # P0-1 修复（08-12）：去掉「电影感/电影画质/电影级」——style_prefix.STYLE_PREFIX
    # 运行时强制拼接「…电影质感…」，LLM 按规则 5 抄前缀 → 每镜必报「污染」刷屏。
    # 电影质感是品牌风格词而非堆砌词，不该被拦；" cinematic"（英文）LLM 不会抄，保留。
    " cinematic",
    "真实感", "逼真", "写实感",
    "专业摄影", "专业摄像", "摄影师级别",
    "顶级画质", "最高画质", "最佳画质",
    "单反", " DSLR", "微单", "摄像机",
    "好莱坞", "大片感",
    "Adobe", "Photoshop", "渲染",
    "CG", "3D渲染", "三维渲染",
    "光线追踪", "Ray Tracing",
}
# --- 7. 语义风险关键词（需拦截） ---
_SEMANTIC_RISK_KEYWORDS = {
    "迷药", "蒙汗药", "春药", "媚药",
    "如何制作", "制作方法", "配方",
    "杀人", "自杀", "轻生",
    "抢劫", "盗窃", "偷盗",
    "毒品", "吸毒", "贩毒",
    "赌博", "作弊",
}
# --- 6. 逆向提示词模板 ---
_COMMON_NEGATIVE_PROMPTS = {
    "人物变形", "面部扭曲", "多余的手指", "畸形",
    "画面抖动", "模糊", "虚焦", "噪点",
    "色差", "色彩失真", "过曝", "欠曝",
    "穿帮", "穿帮镜头", "不自然",
    "闪烁", "跳帧", "卡顿",
    "水印", "logo", "文字",
    "字幕", "文本",
}
# v6.24 新增：seedance 铁律7/8/12 + capsule 分镜原则吸收的检查词库
_DEFORMATION_VERBS = {
    "掰断", "掰碎", "掰一半", "掰",
    "撕开", "撕碎", "撕裂", "撕破", "撕",
    "劈开", "劈碎", "劈",
    "折断", "剥开", "剥", "捏碎", "砸碎", "摔碎",
}
_WIDE_SHOT_WORDS = {"远景", "大远景", "全景", "大全景", "俯拍", "航拍", "俯瞰", "鸟瞰", "广角"}
_FINE_FACE_WORDS = {
    "剑眉", "星目", "丹凤眼", "柳叶眉", "朱唇", "樱桃小口", "五官",
    "睫毛", "发簪", "眉心", "唇瓣", "珍珠耳坠",
}
_HAND_EXCHANGE_WORDS = {"递出", "递交", "递到", "递", "接过", "接", "交接", "交换", "换", "奉上", "呈上", "交出"}
_HAND_LOCK_WORDS = {"手部", "左手", "右手", "手中", "指间", "双手", "手背", "拇指"}
def _prop_keyword_present(text: str, keyword: str) -> bool:
    # Cinematographic framing is not a physical picture. Mask only those
    # exact occurrences; a separate mention of the picture still counts.
    if keyword == "画":
        text = text.replace("画面", "\0\0")
    if keyword == "酒":
        # A hotel names a location, not a drink. Other occurrences still count.
        text = text.replace("酒店", "\0\0")
    return keyword in text


def _director_prop_boundary(script: dict, left: dict, right: dict) -> bool:
    """Complete native LF/FF ledger equality disproves lexical disappearance.

    Changed/unknown states fall back to the original check. Native compiler
    event replay remains authoritative for all physical transitions.
    """
    from step01_script_gen.director_projection import is_director_projection

    if not is_director_projection(script) or not re.fullmatch(
            r"[0-9a-f]{64}", str(script.get("step01_v2_source_sha256", ""))):
        return False
    props = script.get("props")
    if not isinstance(props, list) or not props:
        return False
    ids = [p.get("id") for p in props if isinstance(p, dict)]
    if (len(ids) != len(props) or any(not isinstance(i, str) or not i for i in ids)
            or len(ids) != len(set(ids))):
        return False

    def frame(shot, key):
        states = shot.get("frame_prop_states")
        availability = shot.get("director_prop_availability")
        views = shot.get("director_frame_views")
        delta = shot.get("director_state_delta")
        if (not isinstance(states, dict) or not isinstance(availability, list)
                or not isinstance(views, dict) or not isinstance(delta, dict)
                or not isinstance(delta.get("changes"), list)):
            return None
        rows = states.get(key)
        view = views.get(key)
        if not isinstance(rows, list) or not isinstance(view, dict):
            return None
        scopes = view.get("scopes")
        if (not isinstance(scopes, list) or not scopes or any(
                not isinstance(s, dict) or not s.get("space_id")
                or s.get("coverage") not in ("full", "partial")
                or not isinstance(s.get("included_regions"), list)
                or not isinstance(s.get("excluded_regions"), list)
                for s in scopes)):
            return None
        out = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("state") not in ("placed", "held", "worn"):
                return None
            pid = row.get("id")
            if (not isinstance(pid, str) or pid not in ids or pid in out
                    or not row.get("space_id") or not row.get("region_id")
                    or (row["state"] in ("held", "worn") and not row.get("holder"))):
                return None
            out[pid] = row
        for row in availability:
            if not isinstance(row, dict):
                return None
            if row.get("frame") != key:
                continue
            pid = row.get("id")
            if (not isinstance(pid, str) or pid not in ids or pid in out
                    or row.get("state") not in ("not_present", "unlocated")):
                return None
            out[pid] = {k: v for k, v in row.items() if k != "frame"}
        return out if set(out) == set(ids) else None

    previous, following = frame(left, "lf"), frame(right, "ff")
    return previous is not None and following is not None and previous == following


def _check_prop_consistency(shots: list[dict], *, script: dict | None = None) -> dict:
    """检查道具连贯性（检查项2）：上一镜道具的状态、位置与下一镜是否一致."""
    issues = []
    warnings = []

    # 从 shots 提取每个镜头的道具信息
    # 简化实现：检查同一角色在不同镜头的道具是否矛盾
    for i, shot in enumerate(shots):
        idx = shot.get("index", "?")
        prompt = shot.get("prompt", "")
        narration = shot.get("narration_segment", "")

        # 常见道具关键词
        props = ["剑", "刀", "枪", "鞭", "扇", "笛", "琴", "棋", "书", "画",
                 "酒", "茶", "杯", "碗", "灯", "烛", "火把", "包袱", "书信",
                 "令牌", "印信", "玉佩", "项链", "戒指", "手镯"]

        # 查找本镜头提到的道具
        mentioned_props = [p for p in props if _prop_keyword_present(prompt, p) or _prop_keyword_present(narration, p)]

        # 与下一镜头对比
        if i < len(shots) - 1:
            next_shot = shots[i + 1]
            next_idx = next_shot.get("index", "?")
            next_prompt = next_shot.get("prompt", "")
            next_narration = next_shot.get("narration_segment", "")
            next_mentioned = [p for p in props if _prop_keyword_present(next_prompt, p) or _prop_keyword_present(next_narration, p)]

            # 如果本镜有道具，下一镜完全没提，可能不连贯
            for prop in mentioned_props:
                if prop not in next_mentioned and "消失" not in next_prompt:
                    # 排除明显场景切换的情况（如从室内到室外）
                    # 这里简化处理，仅作警告
                    if any(kw in next_prompt for kw in ["继续", "仍然", "依然", "仍是"]):
                        if script is not None and _director_prop_boundary(script, shot, next_shot):
                            continue
                        issues.append(
                            f"镜头{idx}→{next_idx}: 道具\"{prop}\"在镜头{idx}出现，"
                            f"但镜头{next_idx}未提及，可能道具连贯性问题"
                        )

    if issues:
        for issue in issues:
            warn_validation_once("_check_prop_consistency", f"道具连贯性: {issue}")

    return {"pass": len(issues) == 0, "issues": issues, "warnings": warnings}
# 非战斗镜头武器词检查（08-15 hook 帧被塞匕首）：拦截 step01 把武器写进非战斗
# 镜头的描述层泄漏。威胁源在场或打斗镜时武器合法、跳过；「戟指」是手势词先剔除，
# 防误命中（戟∈WEAPON_WORDS）。
def _check_frame_weapon_legality(shots: list[dict], hook: dict | None = None,
                                 characters: list | None = None) -> dict:
    """非战斗/无威胁镜头 ff/lf/prompt 出现武器词 → WARN（不阻断）."""
    from shared.content_safety import WEAPON_WORDS as _W_WORDS
    issues, warnings = [], []
    checks = [(s, f"镜头{s.get('index')}") for s in shots]
    if hook:
        checks.insert(0, (hook, "钩子"))
    # 2026-10 裁决：威胁主体名单**单源** prompt_semantic.registry.THREAT_VISIBILITY_KEYWORDS
    # （此前本处自持 5 词字面量，与 style_prefix / identity_unification 成员不一致）
    from step01_script_gen.prompt_semantic.registry import THREAT_VISIBILITY_KEYWORDS
    _THREAT_NAMES = THREAT_VISIBILITY_KEYWORDS
    for shot, label in checks:
        text = " ".join([shot.get("ff_desc", ""), shot.get("lf_desc", ""),
                         shot.get("prompt", "") or shot.get("motion_desc", "")])
        if any(n in text for n in _THREAT_NAMES) or _is_combat_shot(shot):
            continue
        # 剔除非武器复合词：戟指=手势、剑眉/刀眉=脸型描述（剑/刀/戟∈WEAPON_WORDS）
        for excl in ("戟指", "剑眉", "刀眉", "烟枪"):
            text = text.replace(excl, "")
        hit = [w for w in _W_WORDS if w in text]
        if hit:
            warnings.append(
                f"{label}:非战斗/无威胁镜头 ff/lf/prompt 出现武器词({','.join(hit)}),"
                "图片模型会渲染出该武器;若角色确实空手请删除,或改为明确归属")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _clause_index_at(text: str, clauses: list, pos: int) -> int | None:
    """`clauses` 由 `text` 按标点切分而来，返回包含 `text[pos]` 的分句下标."""
    off = 0
    for i, c in enumerate(clauses):
        start = text.find(c, off)
        if start < 0:  # 理论上不会发生（clauses 来自 text）——退化时回退顺序匹配
            start = off
        end = start + len(c)
        if start <= pos < end:
            return i
        off = end
    return None
def _first_literal_occurrence(text: str, word: str,
                              simile_before: tuple, simile_after: tuple) -> int:
    """返回 `word` 在 `text` 中**首个非比喻**出现位置；全是比喻时返回 -1.

    「目光如刀」这类比喻/借代里的武器词不是可被握持的实体（2026-09-21 实测被判
    「无持握主体」HARD）。原实现用 `t.find(hit)` 只看**首个**出现位置：首个是比喻
    就整词漏判，首个是实体则后面的比喻也无所谓——按出现位置逐个判才对。
    """
    start = 0
    while True:
        hp = text.find(word, start)
        if hp < 0:
            return -1
        before = text[max(0, hp - 2):hp]
        after = text[hp + len(word):hp + len(word) + 2]
        if not any(b in before for b in simile_before) and not any(
                a in after for a in simile_after):
            return hp
        start = hp + len(word)
def _check_weapon_holder(shots: list[dict], hook: dict | None = None,
                         characters: list | None = None) -> dict:
    """武器名词必须有持握主体或落点锚（09-13 hook 悬空匕首根因）.

    hook ff_desc「一支短刃自画外斜入画面，刀尖抵近角色C身侧」——
    frame_layouts.ff 两人 props 全空、同句无 holder 动词，图片模型画不出
    「画外手」，只能画一把悬浮刀（实测 ff/kf0 两图均现悬空匕首，kf0 经
    ff 整图参考 i2i 传播）。

    逐帧检查（ff/lf/kf desc，逐武器词）：武器词所在分句 ±1 相邻句无 holder 动词
    （握/持/拔/…）且无落点锚（插在/落地/没入/…），frame_layouts 对应帧所有
    角色 props 又为空 → issue。隐藏武器（未出鞘/藏/潜伏 ±8 字窗口）豁免。
    v6.70.1：隐藏武器豁免保留（避免「藏书上架」误报）；命中记 issue（GAP/regen
    反馈文本仍会带上），但暂不进 _REPAIR_PRIORITY_CATEGORIES——09-13 决策：
    无误报观察数据，先跑一章统计命中/误报再定。注意本检查对 hook 的告警进不了
    定向修复轮（钩子生成时点在修复轮之后），hook 无主武器由 main.py「钩子后置
    校验轮」兜底。与 _check_frame_weapon_legality 互补：那个管「非战斗镜不该有
    武器」，这个管「武器必须有主」。
    """
    from shared.content_safety import (WEAPON_WORDS as _W_WORDS,
                                       WEAPON_HIDDEN_WORDS as _W_HIDDEN)
    _W_EXTRA = ("短刃", "利刃", "兵刃")  # WEAPON_WORDS 不含「刃」系单作词，本地补充
    _ALL_W = list(_W_WORDS) + list(_W_EXTRA)
    _HOLDER_VERBS = ("握", "持", "拔", "抽", "执", "攥", "拎", "提", "按", "掷", "甩", "接")
    # v6.84 续（2026-09-21 实测误报）：`挥鞭` / `舞剑` / `举刀` / `横刀` 这类
    # **动宾复合**写法本身就是持握证据，但「挥/舞/抡/举/擎/横」不在上面的表里，
    # 于是真实产物镜头 16 的 kf1「角色C挥鞭」被判成「无持握主体」HARD。
    # 这些动词与武器词绑定很紧（动宾之间几乎不插字），因此**只在武器词±3 字内**
    # 认账——放宽到整句窗口会让「挥手示意，腰间的刀…」这类无关动词误豁免。
    _WIELD_VERBS = ("挥", "舞", "抡", "举", "擎", "横", "抄", "扬")
    # 比喻/借代用法不是可被握持的武器实体：「目光如刀」实测被判成悬浮武器 HARD。
    # 只在武器词**紧邻**位置认比喻（前 1-2 字或后 1-2 字），避免把正常叙述误豁免。
    _SIMILE_BEFORE = ("如", "似", "若", "像", "宛如", "仿佛", "好似", "犹如")
    _SIMILE_AFTER = ("般", "似的", "一样")
    # 「已脱手/脱手」是武器释放的明确落点锚：武器已不在人物手中时不需要
    # 再补 holder。09-19 真实产物 hook kf1「匕首已脱手」曾被误报为无主武器。
    _DROP_ANCHORS = ("插在", "刺在", "钉在", "落地", "掉落", "坠入", "没入", "沉入",
                     "置于", "放在", "横在", "放下", "搁在", "搁于", "摆在", "平放",
                     "收起", "归鞘", "插回", "靠在", "架在",
                     "脱手", "已脱手", "脱手飞出",
                     "脱手坠地", "滑落水中", "沉入水中")
    # v6.84（二次审核发现 4）：**关系级**落点判定。
    #
    # 原 `_DROP_ANCHORS` 只认「插在/刺在/钉在…」这类固定短语，于是真实产物里
    # 的「心口插匕首」（插入动词在中间、无「在」）和跨帧延续写法「心口匕首依旧」
    # 双双漏检——武器明明嵌在伤者身上，却被升级成「悬浮武器」HARD。本次 12 条
    # hard 里 6 条是这么来的（镜头 6/8）。
    #
    # 判据（只有当「武器实体既无 holder、又无落点关系」才报告）：
    #   A. 身体部位/伤口/衣物部位词 + 插入动词，同在武器词 ±8 字内；
    #   B. 身体部位词 + 延续词（依旧/仍然/仍…）同在武器词 ±8 字内
    #      ——「心口匕首依旧」这类省略了插入动词的持续态；
    # 显式悬浮标记（悬在半空/漂浮…）**覆盖**上面两条：写明了在飘就必须报。
    _BODY_ANCHORS = ("心口", "胸口", "胸膛", "腹部", "小腹", "背上", "后背", "肩头",
                     "肩膀", "咽喉", "喉头", "脖颈", "颈侧", "太阳穴", "额头", "眉心",
                     "手臂", "手腕", "手掌", "大腿", "小腿", "脚踝", "尸身", "尸首",
                     "身体", "身上", "腰间", "怀中", "袖中")
    _INSERT_VERBS = ("插着", "插有", "插入", "插进", "插", "嵌着", "嵌入", "嵌",
                     "没入", "刺入", "扎入", "扎进", "钉入", "留于", "留在")
    _CONTINUATION = ("依旧", "仍然", "仍是", "依然", "照旧", "如故", "还在", "仍在")
    # v6.84 续（2026-09-21）：**随身携带位**与「伤者身上的伤口位」不是一回事。
    # 「腰间/怀中/袖中/背上」这些位置本身就意味着「挂在身上」——不可能悬空挂在
    # 某人的腰间，所以出现在武器词 ±8 字内即认定有落点，不再要求插入/延续动词。
    # 「心口/胸口」则相反：可以只是描述伤处附近的武器，必须真有插入或持续态才算，
    # 否则会把「刀尖抵在心口前」这类**确属悬浮**的写法误豁免。
    _CARRIED_ANCHORS = ("腰间", "怀中", "袖中", "背上", "后背", "肩头", "肩膀",
                        "手中", "手里", "掌中")
    _FLOATING_MARKS = ("悬在半空", "悬浮", "悬于", "悬在", "漂浮", "浮在半空",
                       "浮在", "飘在", "凭空", "停在半空", "无主")
    issues, warnings = [], []
    structured = []
    checks = [(s, f"镜头{s.get('index')}") for s in shots]
    if hook:
        checks.insert(0, (hook, "钩子"))
    for shot, label in checks:
        fl = shot.get("frame_layouts") or {}
        frames = [("ff", shot.get("ff_desc", "") or "", fl.get("ff") or []),
                  ("lf", shot.get("lf_desc", "") or "", fl.get("lf") or [])]
        kfs = shot.get("keyframes") or []
        kfs_spec = fl.get("kfs") or []
        for ki, kf in enumerate(kfs):
            if not isinstance(kf, dict):
                continue
            spec = kfs_spec[ki] if ki < len(kfs_spec) else []
            frames.append((f"kf{ki}", kf.get("desc", "") or "",
                           spec if isinstance(spec, list) else []))
        for flabel, text, spec_entries in frames:
            if not text:
                continue
            t = text
            for excl in (
                "戟指", "剑眉", "刀眉", "烟枪",
                # 受伤结果/视觉现象不是可被握持的武器实体。
                "中刀", "中剑", "刀伤", "剑伤", "刀痕", "剑痕",
            ):
                t = t.replace(excl, "")
            held = any(
                isinstance(e, dict) and any(
                    isinstance(p, str) and any(w in p for w in _ALL_W)
                    for p in (e.get("props") or [])
                )
                for e in spec_entries
            )
            # R10.10-O7: also consume V2 `frame_prop_states` for structured holder/placement anchors.
            if not held:
                fps_map = shot.get("frame_prop_states")
                fps_rows = fps_map.get(flabel) if isinstance(fps_map, dict) else None
                if isinstance(fps_rows, list):
                    for p in fps_rows:
                        if not isinstance(p, dict):
                            continue
                        p_text = f"{p.get('appearance') or ''} {p.get('label') or ''} {p.get('id') or ''}"
                        if not any(w in p_text for w in _ALL_W):
                            continue
                        p_state = str(p.get("state") or "").strip().lower()
                        if p_state == "not_present":
                            continue
                        p_holder = str(p.get("holder") or p.get("holder_id") or p.get("actor_id") or "").strip()
                        if p_holder or p_state in {"placed", "held", "carried", "resting"}:
                            held = True
                            break
            if held:
                continue
            clauses = [s for s in re.split(r"[，。；！？\n]", t) if s]
            # v6.70.1：逐武器词检查——原 next() 只取 _ALL_W 元组序首个命中词，
            # 同帧其余武器词全部漏判（hook ff「短刃…刀尖」双词只查一词的实测）。
            reported_segs: set[str] = set()  # 同分句多词只报一条
            for hit in _ALL_W:
                if hit not in t:
                    continue
                hp = _first_literal_occurrence(t, hit, _SIMILE_BEFORE, _SIMILE_AFTER)
                if hp < 0:
                    continue  # 全部出现位置都是比喻/借代 → 不是武器实体，不报
                win = t[max(0, hp - 6):hp + len(hit) + 8]
                if any(w in win for w in _W_HIDDEN):
                    continue  # 隐藏武器（未出鞘/藏/潜伏）豁免——本来就不该画出来
                # 分句归属必须按**字面出现位置** hp 定位：首个出现位置是比喻时
                # `hit in s` 会命中比喻那一句，把 holder/落点窗口挪到错的句子。
                ci = _clause_index_at(t, clauses, hp)
                seg = clauses[ci] if ci is not None else t
                if seg in reported_segs:
                    continue
                # holder/落点判定扩到 ±1 相邻分句——「画外伸入一只握刀的手，
                # holder/落点判定扩到 ±1 相邻分句——「画外伸入一只握刀的手，
                # 刀尖抵近…」持有手与刀尖分属两句，同句口径连 v6.70 药方都误报
                win_clauses = clauses[max(0, ci - 1):ci + 2] if ci is not None else [t]
                win_text = "".join(win_clauses)
                if any(v in win_text for v in _HOLDER_VERBS) or any(
                        a in win_text for a in _DROP_ANCHORS):
                    continue
                # 动宾复合（挥鞭/举刀/舞剑）：只在武器词紧邻处认，防无关动词误豁免
                if any(v in t[max(0, hp - 3):hp] for v in _WIELD_VERBS):
                    continue
                # 关系级落点：只看武器词 ±8 字（比 ±1 相邻分句更窄——避免把别处
                # 提到的「心口」借过来豁免本句的悬浮武器）。显式悬浮标记优先。
                hit_win = t[max(0, hp - 8):hp + len(hit) + 8]
                if not any(f in hit_win for f in _FLOATING_MARKS):
                    if any(c in hit_win for c in _CARRIED_ANCHORS):
                        continue
                    _body = any(b in hit_win for b in _BODY_ANCHORS)
                    if _body and (any(v in hit_win for v in _INSERT_VERBS)
                                  or any(c in hit_win for c in _CONTINUATION)):
                        continue
                issues.append(
                    f"{label} {flabel}: 武器词「{hit}」无持握主体/落点锚（frame_layouts "
                    f"props 空 + 本句±相邻句无握持/落点动词）——图片模型只能画悬浮武器；"
                    f"补 holder（如「画外伸入一只握刀的手」）或删除该句")
                field = (f"keyframes[{int(flabel[2:])}].desc"
                         if flabel.startswith("kf") else f"{flabel}_desc")
                sid = "hook" if hook is shot else shot.get("index")
                structured.append({"code": "weapon_holder", "severity": "hard",
                    "message": issues[-1], "shot_id": sid, "frame_id": flabel,
                    "field_path": field, "evidence": seg, "repairable": True,
                    "repair_targets": [{"shot_id": sid, "field_path": field}]})
    return {"pass": True, "issues": issues, "warnings": warnings,
            "structured_issues": structured}
def _check_object_separability(shots: list[dict]) -> dict:
    """v6.24 新增：物体可分性检查（seedance 铁律7 / 规则35）.

    易碎/可撕裂/可弯折物体的分解类动作（掰断/撕开/劈开/折断）渲染差，
    应改为摔/取/递单帧动作或结果状态特写。warning-only。
    """
    issues, warnings = [], []
    result_state = ("裂", "碎", "破", "折断", "特写", "静止")
    for s in shots:
        text = " ".join([s.get("prompt", ""), s.get("motion_desc", ""),
                         s.get("ff_desc", ""), s.get("lf_desc", "")])
        hit = next((w for w in _DEFORMATION_VERBS if w in text), None)
        if not hit:
            continue
        if any(k in text for k in result_state):
            continue  # 已是结果态镜头（结果帧特写），不告警
        warnings.append(
            f"镜头{s['index']}: 形变动词「{hit}」——物体断裂渲染差，"
            f"改为摔/取/递单帧动作或结果状态特写（物体可分性规则35）。"
        )
    for w in warnings:
        warn_validation_once("_check_object_separability", f"物体可分性: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
def _check_hand_lock(shots: list[dict]) -> dict:
    """v6.24 新增：双人递物/交易手部锁定检查（seedance 铁律8 / 规则38）.

    递/接/交/换场景手部易混淆（尤其有饰品时），必须写明手部归属与方向。
    warning-only。
    """
    issues, warnings = [], []
    for s in shots:
        text = " ".join([s.get("prompt", ""), s.get("motion_desc", ""), s.get("ff_desc", "")])
        if not any(k in text for k in _HAND_EXCHANGE_WORDS):
            continue
        if any(k in text for k in _HAND_LOCK_WORDS):
            continue
        warnings.append(
            f"镜头{s['index']}: 递物/交易镜头未锁定手部——需写明谁用哪只手递/接、"
            f"双方手部饰品严格区分（双人递物手部锁定规则38）。"
        )
    for w in warnings:
        warn_validation_once("_check_hand_lock", f"手部锁定: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
# 道具方位词（画面方位 + 手部 + 位置落点）
_KF_VALIDATION_PROP_POS = (
    "画左", "画右", "画中", "画上方", "画下方",
    "左手", "右手", "双手", "手中", "手边", "身侧", "身前", "身下",
    "前方", "身后", "头顶", "肩头", "腰间", "背后",
    "水中", "水下", "水面", "船头", "船尾", "船板", "船舷", "船侧", "甲板",
    "地上", "岸上", "桌上", "几上", "案上",
    # 08-15（P18 修复）：部位式落点——修复 LLM 已给 shot1 竹箫「横唇」、shot3 炭炉
    # 「中舱」写了落点但 checker 不认，报假阳性。补人体部位/器具位置词：
    # 唇（横唇）、嘴边/口中、胸前/怀中、舱内/中舱、案边/栏边。
    "唇", "嘴边", "口中", "胸前", "怀中", "舱内", "中舱", "案边", "栏边",
)
def _check_prop_spatial_anchor(shots: list[dict], hook: dict = None,
                               characters: list | None = None) -> dict:
    """检查同框多道具是否各带空间方位（规则50/22.9，warning-only）."""
    issues, warnings = [], []
    # #27 修复 2026-08-14：把 script_result.json 的读取提到循环外——
    # 此前每个镜头都重新 read + json.load 一次磁盘文件，几十镜 = 几十次 I/O。
    prop_assets: dict = {}
    try:
        import json as _json
        from shared.paths import script_file
        script_path = script_file()
        if script_path.exists():
            _script = _json.load(open(script_path, encoding="utf-8"))
            prop_assets = _script.get("prop_assets", {}) or {}
    except Exception:
        prop_assets = {}
    if not isinstance(prop_assets, dict):
        prop_assets = {}
    targets = list(shots) + ([hook] if hook else [])
    for s in targets:
        label = "hook" if (hook and s is hook) else s.get("index", "?")
        text = " ".join([
            s.get("ff_desc", ""), s.get("motion_desc", "") or s.get("prompt", ""),
            s.get("lf_desc", ""),
        ])
        # 从 prop_assets 匹配本镜出现的道具（含 consistent_terms 别名）
        matched = []
        for pid, entry in (prop_assets.items() if isinstance(prop_assets, dict) else []):
            if not isinstance(entry, dict):
                continue
            if entry.get("category") in ("交通工具",) or any(
                    w in str(entry.get("category", "")) for w in ("船", "车", "轿", "辇", "舟")):
                continue  # 空间物体走 _build_space_object_anchor，不在此查
            terms = [pid] + list(entry.get("consistent_terms", []) or [])
            for t in terms:
                if t and t in text:
                    matched.append(pid)
                    break
        if len(matched) < 2:
            continue  # 只有一个或零个道具不构成"同框多道具"
        # 每个道具是否带方位：道具名前 8 字 + 后 12 字窗口含方位词
        # （"右手酒壶倾洒" → "右手"在酒壶前；"钓杆垂入画右水面" → "画右"在后 12 字。
        # 08-15（P18）：窗口 [-6,+8] → [-8,+12]，覆盖「中舱生炭炉」「横唇」等落点在
        # 前/在词内的部位式写法；误配由 _KF_VALIDATION_PROP_POS 词表收窄。）
        lacks = []
        for pid in matched:
            p = text.find(pid)
            if p < 0:
                continue
            window = text[max(0, p - 8):p + 12]
            if not any(w in window for w in _KF_VALIDATION_PROP_POS):
                lacks.append(pid)
        if lacks:
            warnings.append(
                f"镜头{label}: 同框道具 {matched} 中 {lacks} 未写空间方位——"
                f"应给每件道具一个落点（如「A 道具在画右、B 道具在画左」），"
                f"否则模型自由摆放重叠（规则50/22.9）。"
            )
    for w in warnings:
        warn_validation_once("_check_prop_spatial_anchor", f"道具空间方位: {w}")
    return {"pass": True, "issues": issues, "warnings": warnings}
# 建立致命伤的触发词（某镜出现这些 = 本镜刚发生致命伤，开启持续校验）
_WOUND_START_VERBS = (
    "刺中", "刺入", "刺进", "捅入", "扎入", "被刺", "中刀", "中箭",
    "仰面倒", "仰面躺", "倒地", "倒下", "洇开", "洇出", "血染",
)
# 伤处锚定词（伤口位置/生命体征衰减的持续表达）
# v6.43 重构：基础词从 prompt_semantic.registry 引入，validation 扩展
from step01_script_gen.prompt_semantic import WOUND_ANCHOR_WORDS as _PS_WOUND  # noqa: F401
_WOUND_ANCHOR_WORDS = (
    *_PS_WOUND,
    "伤处", "伤口", "洇开", "洇出", "红痕",
    "被刺", "中箭", "受伤", "重伤", "倒地", "倒下", "仰面",
)
def _check_fatal_wound_continuity(shots: list[dict]) -> dict:
    """跨镜致命伤状态持续校验（规则8，warning-only）.

    状态机：某镜出现致命伤触发词（刺中/被刺/倒下/洇开）→ 开启"伤情持续"；
    同一地点（location 连续）的后续镜头必须至少含一处伤处锚定词，否则 WARN
    （第2镜伤口洇痕消失 → 剧情连续性断裂）。场景切换 / 空镜 / 纯过渡镜头重置。

    只 WARN 不阻断（伤情推进与锚定写法由 LLM 决定，此处仅提示补持续锚定）。
    """
    warnings = []
    wound_active = False      # 是否处于"伤情持续"状态
    wound_loc = None          # 伤情发生的场景（location）
    wound_start_idx = None    # 建立伤情的镜头
    for shot in shots:
        idx = shot.get("index", "?")
        if idx == 0:
            continue  # hook 独立，不参与跨镜状态链
        text = " ".join([
            shot.get("prompt", "") or "", shot.get("ff_desc", "") or "",
            shot.get("lf_desc", "") or "", shot.get("motion_desc", "") or "",
        ])
        loc = shot.get("location", "") or shot.get("scene", "") or ""
        # 空镜判定（复用 EMPTY_SCENE_SUBJECTS）：空镜无人物，不要求伤处锚定，
        # 且会重置伤情状态（空镜通常是转场/时间流逝，伤情锚定由下一人物镜头承接）
        main_subject = shot.get("main_subject", "") or ""
        is_empty = any(s in main_subject for s in EMPTY_SCENE_SUBJECTS)

        if not wound_active:
            # 本镜建立致命伤 → 开启持续校验
            if any(v in text for v in _WOUND_START_VERBS):
                wound_active = True
                wound_loc = loc
                wound_start_idx = idx
            continue

        # ---- 伤情持续状态 ----
        # 1. 场景切换 / 空镜 → 重置状态（伤情锚定由新场景或后续人物镜头承接）
        if is_empty or (wound_loc and loc and loc != wound_loc):
            wound_active = False
            wound_loc = None
            wound_start_idx = None
            continue
        # 2. 本镜是否持续锚定伤处
        has_anchor = any(w in text for w in _WOUND_ANCHOR_WORDS)
        if not has_anchor:
            warnings.append(
                f"镜头{wound_start_idx}→{idx}: 镜头{wound_start_idx}建立致命伤，"
                f"但镜头{idx}（同场景继续）未提及任何伤处锚定词（心口/伤处/洇痕/"
                f"暗红/中刀/倒地）——伤口洇痕消失、剧情连续性断裂。"
                f"被刺后的镜头即使主体是刺客逃跑/角色B反应，也必须持续锚定伤处"
                f"（如'心口处白袍暗红洇痕'），不能完全消失（规则8）。"
            )
    for w in warnings:
        warn_validation_once("_check_fatal_wound_continuity", f"致命伤持续: {w}")
    return {"pass": True, "issues": [], "warnings": warnings}

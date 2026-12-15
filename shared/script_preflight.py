# -*- coding: utf-8 -*-
"""分级脚本预检的**判据实现**（零调用、只读；CLI 在 `tools/script_preflight.py`）.

背景（2026-11-14 U6 S03）：R4 的 6 条问题里，只有「跨字段 24 字重复注入」有确定性
判据（`shared/prompt_contradiction`），其余 5 类全靠审计模型读出来——

  · 峰值帧 layout 漏掉在镜角色（shot10 BLOCKING-1）
  · 关键帧 stage 与动作进度不符（shot13 BLOCKING-2、shot7）
  · 同一镜内硬切到另一地点（shot13）
  · 台词/音效里的乐器与 motion_desc 不一致（shot1 笛 vs 箫）
  · 人物状态链断裂、道具跨镜断链（shot11、shot5/shot7）

只靠「逐镜人工修补」是不通用的：下一个候选、下一章还会再犯。这里把这些类别
固化成判据，对**任意** `script_result.json` 都能跑。

2026-11-14 Step C：判据从 `tools/` 迁到 `shared/`，成为 Step 01 确定性质量门的
**同一个实现**（`quality_issues.collect_structured_issues` 直接调用 `run()`）；
`tools/script_preflight.py` 只保留 CLI。这样「预检看到的」与「主门拦下的」
不会再是两份规则。

判据（全部只读字段，不调模型、不写盘）：

  C1 `layout_presence_gap`   关键帧序列内部，某在镜角色在前后两帧都在、中间帧缺席，
                             且该帧描述无「离场/没入/出画」证据 → hard
  C2 `prop_chain_break`      道具在同一角色身上从有到无，且目标帧描述无释放证据、
                             也没有别的角色接走 → advisory（镜内 + 跨镜两种）
  C3 `entity_class_conflict` 同一实体类（乐器/载具）在同一镜的不同字段取到不同值
                             （音效写「箫」、动作写「笛」）→ advisory
  C4 `location_drift`        镜内关键帧描述出现「硬切/转至/来到…」+ 与 `location`
                             不一致的地点词 → advisory
  C5 `stage_progress_mismatch` stage=`pre` 但该帧描述已是完成态（已/完成/结束）→ advisory
  C6 `duplicate_injection`   字段内 24 字重复注入 / 非首尾帧字段的跨字段整块搬运
                             （step02a 真实入口的硬阻断判据）→ hard；
                             ff↔lf 同块复用（同人同貌）属合法复用，豁免
  C7 `image_prompt_leak`     图片提示词里的运镜词泄漏等 → advisory
"""
from __future__ import annotations

import copy
import re

EXIT_CLEAN = 0
EXIT_FINDINGS = 4

# ── 证据词表（判据的「免报」白名单，宁可漏报也不要把正常叙事判成缺陷）──────────
_EXIT_EVIDENCE = ("离场", "离船", "出画", "没入", "不见", "消失", "退去", "转身走",
                  "退开", "走开", "离开", "腾空而去", "遁走", "隐入", "倒地不省")
_RELEASE_EVIDENCE = ("放下", "收起", "收回", "递给", "交给", "抛", "扔", "丢", "脱手",
                     "松手", "酒水洒落", "洒落", "打落", "落地", "插回", "挂回", "收起",
                     "弃", "掉落", "脱手", "交给", "递与", "搁在", "搁下", "搁", "摆在",
                     "放置", "放在", "置于", "搭在", "停在", "垂落船舷", "插在")
_TRANSFER_HINT = ("接过", "接住", "握住", "拿起", "接过", "夺", "抢")

#: 实体类词表：同类只能取一个值（同一镜不同字段互相矛盾时才有意义）
_ENTITY_CLASSES = {
    "乐器": {
        "笛": ("笛声", "竹笛", "横笛", "长笛", "笛"),
        "箫": ("箫声", "洞箫", "竹箫", "排箫", "箫"),
        "琴": ("古琴", "琴声", "琴音", "抚琴", "琴"),
        "筝": ("古筝", "筝声", "筝"),
        "琵琶": ("琵琶",),
        "二胡": ("二胡",),
        "鼓": ("鼓声", "战鼓", "擂鼓", "鼓"),
    },
}

#: 地点后缀：用来从「硬切至别庄大门」里认出「别庄大门」是个地点
_PLACE_SUFFIX = ("门", "院", "楼", "堂", "桥", "岸", "巷", "庄", "街", "城", "宅",
                 "房", "屋", "渡", "亭", "阁", "廊", "厅", "殿", "寺", "观", "铺", "店")
_CUT_VERB = ("硬切至", "硬切到", "切至", "切到", "转至", "转到", "来到", "进入",
             "走出", "冲出", "驶入", "驶出", "直奔", "抵达")

_COMPLETED_HINT = ("已", "完成", "结束", "之后", "过后")


def _norm(text) -> str:
    return str(text or "")


def _entries(group) -> list[dict]:
    return [e for e in (group or []) if isinstance(e, dict)]


def _frames(shot: dict) -> list[tuple[str, list[dict], str]]:
    """按时间顺序返回 [(标签, layout 条目, 该帧叙事文本)].

    只取**关键帧序列**（kfs），ff/lf 另行处理——ff/lf 的描述与 kf 描述粒度不同，
    混在一起比对会制造大量假阳性（例如尸体在 ff 未被点名属正常叙事取舍）。
    """
    layouts = shot.get("frame_layouts") or {}
    kfs = layouts.get("kfs") or []
    keyframes = [k for k in (shot.get("keyframes") or []) if isinstance(k, dict)]
    out: list[tuple[str, list[dict], str]] = []
    for i, group in enumerate(kfs):
        desc = ""
        if i < len(keyframes):
            desc = _norm(keyframes[i].get("desc"))
        out.append(("kf%d" % i, _entries(group), desc))
    return out


def _props_of(entries: list[dict]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for e in entries:
        name = _norm(e.get("name"))
        if not name:
            continue
        out.setdefault(name, set()).update(_norm(p) for p in (e.get("props") or []) if _norm(p))
    return out


def _same_prop(a: str, b: str) -> bool:
    """道具同名判定：允许「青瓷酒壶 / 酒壶 / 酒壶（青瓷）」这类修饰差异."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 2 and short in long


def _has_any(text: str, words) -> bool:
    return any(w and w in text for w in words)


def find_layout_presence_gaps(shot: dict, verified: bool = False) -> list[dict]:
    """C1 原始结构化缺口列表（只读，供 `check_layout_presence` 与 Layer 1 闭合共用）."""
    frames = _frames(shot)
    if len(frames) < 3:
        return []
    from shared.spatial_contract import entry_in_scene
    # 在场（非出镜）才算「在」：画外在场的人不应被报成漏画（仅空间契约已验证时）
    present = [{_norm(e.get("name")) for e in ents if entry_in_scene(e, verified)}
               for _label, ents, _d in frames]
    gaps = []
    names = set().union(*present) if present else set()
    for name in sorted(names):
        if not name:
            continue
        for i in range(1, len(frames) - 1):
            if name in present[i]:
                continue
            before = any(name in present[j] for j in range(0, i))
            after = any(name in present[j] for j in range(i + 1, len(present)))
            if not (before and after):
                continue
            desc = frames[i][2]
            if _has_any(desc, _EXIT_EVIDENCE):
                continue
            gaps.append({
                "frame_index": i,
                "frame": frames[i][0],
                "prev_frame": frames[i - 1][0],
                "next_frame": frames[i + 1][0],
                "name": name,
            })
    return gaps


def check_layout_presence(shot: dict, verified: bool = False) -> list[dict]:
    """C1：关键帧序列里「在-不在-在」的角色 = 漏画（无离场证据时）."""
    idx = int(shot.get("index") or 0)
    return [
        {
            "code": "layout_presence_gap",
            "severity": "hard",
            "shot": idx,
            "frame": g["frame"],
            "message": ("%s 是 %s 与 %s 的中间帧，但该帧 frame_layouts 里没有 %s，"
                        "描述也无离场证据 ⇒ 出图会漏掉这个在镜角色"
                        % (g["frame"], g["prev_frame"], g["next_frame"], g["name"])),
        }
        for g in find_layout_presence_gaps(shot, verified=verified)
    ]


def check_prop_chain(shot: dict, prev_shot: dict | None,
                     next_shot: dict | None = None) -> list[dict]:
    """C2：道具从「有」到「无」且无释放证据（镜内 = advisory；跨镜 = 断链又回来才算）.

    跨镜口径刻意收窄：只有「上一镜有 → 本镜没有 → 下一镜又有」这种**断了又回来**
    的形态才报 advisory（U6 S03 的 shot5 钓杆/酒壶正是这个形态）。只是「这一镜没再用」
    属于正常叙事取舍，记为 info 而不计入告警——否则每章都会刷一片噪声，
    真正的断链反而被淹没。
    """
    idx = int(shot.get("index") or 0)
    frames = _frames(shot)
    issues = []

    def _emit(frame_label: str, name: str, prop: str, gained_by_other: bool,
              scope: str, severity: str):
        if gained_by_other:
            return
        issues.append({
            "code": "prop_chain_break",
            "severity": severity,
            "shot": idx,
            "frame": frame_label,
            "message": "%s 的「%s」在%s消失，描述里没有释放/被打落证据，也没有别人接走" %
                       (name, prop, scope),
        })

    # 镜内：kf_i → kf_{i+1}
    for i in range(len(frames) - 1):
        cur, nxt = _props_of(frames[i][1]), _props_of(frames[i + 1][1])
        desc_next = frames[i + 1][2]
        on_screen_next = {_norm(e.get("name")) for e in frames[i + 1][1]
                          if e.get("on_screen", True)}
        if _has_any(desc_next, _RELEASE_EVIDENCE) or _has_any(desc_next, _TRANSFER_HINT):
            continue
        for name, props in cur.items():
            if name not in on_screen_next:
                # 角色本身已出画/不在该帧：道具记账无意义（不是断链）
                continue
            for prop in props:
                if any(_same_prop(prop, p) for p in nxt.get(name, ())):
                    continue
                if _norm(prop) in desc_next:
                    # 描述里仍提到该道具 ⇒ 只是 layout 少写，不是真断链
                    continue
                gained = any(_same_prop(prop, p) for other, ps in nxt.items()
                             if other != name for p in ps)
                _emit(frames[i + 1][0], name, prop, gained, "下一关键帧", "advisory")

    # 跨镜：上一镜 lf → 本镜 ff（只有 sandwich 才升级为 advisory）
    if isinstance(prev_shot, dict):
        prev_lf = _props_of(_entries((prev_shot.get("frame_layouts") or {}).get("lf")))
        cur_ff = _props_of(_entries((shot.get("frame_layouts") or {}).get("ff")))
        next_ff = _props_of(_entries((next_shot.get("frame_layouts") or {}).get("ff"))) \
            if isinstance(next_shot, dict) else {}
        cur_text = _norm(shot.get("ff_desc")) + _norm(shot.get("motion_desc"))
        ff_on_screen = {_norm(e.get("name")) for e in
                        _entries((shot.get("frame_layouts") or {}).get("ff"))
                        if e.get("on_screen", True)}
        if not (_has_any(cur_text, _RELEASE_EVIDENCE) or _has_any(cur_text, _TRANSFER_HINT)):
            for name, props in prev_lf.items():
                if name not in ff_on_screen:
                    # 本镜首帧里根本没有这个角色（先按「在场连续性」处理，别记成道具断链）
                    continue
                for prop in props:
                    if any(_same_prop(prop, p) for p in cur_ff.get(name, ())):
                        continue
                    gained = any(_same_prop(prop, p) for other, ps in cur_ff.items()
                                 if other != name for p in ps)
                    if gained:
                        continue
                    if _has_any(cur_text, (_norm(prop),)):
                        # 本镜文本仍提到该道具 → 只是 layout 没写，不是真断链
                        continue
                    back = any(_same_prop(prop, p) for p in next_ff.get(name, ()))
                    _emit("ff", name, prop, gained, "上一镜 lf→本镜 ff",
                          "advisory" if back else "info")
    return issues


def check_entity_class_conflict(shot: dict) -> list[dict]:
    """C3：同类实体（乐器/载具）在不同字段取不同值."""
    idx = int(shot.get("index") or 0)
    issues = []
    audio = _norm(shot.get("audio_cue"))
    visual = " ".join(_norm(shot.get(k)) for k in ("motion_desc", "prompt", "ff_desc", "lf_desc"))
    for cls, table in _ENTITY_CLASSES.items():
        def found(text):
            return {key for key, words in table.items() if _has_any(text, words)}
        a, v = found(audio), found(visual)
        if a and v and not (a & v):
            issues.append({
                "code": "entity_class_conflict",
                "severity": "advisory",
                "shot": idx,
                "frame": "audio/visual",
                "message": "%s 类取值不一致：音效写 %s，画面写 %s" %
                           (cls, "/".join(sorted(a)), "/".join(sorted(v))),
            })
    return issues


def check_location_drift(shot: dict) -> list[dict]:
    """C4：镜内硬切到另一个地点（`location` 之外的场景词）."""
    idx = int(shot.get("index") or 0)
    home = _norm(shot.get("location")) or _norm(shot.get("scene"))
    if not home:
        return []
    issues = []
    for label, _ents, desc in _frames(shot):
        for verb in _CUT_VERB:
            pos = desc.find(verb)
            if pos < 0:
                continue
            tail = desc[pos + len(verb): pos + len(verb) + 14]
            tail = re.split(r"[，。；、,;]", tail)[0]
            if not tail:
                continue
            if any(ch in tail for ch in home):
                continue
            if not any(tail.endswith(sfx) or sfx in tail for sfx in _PLACE_SUFFIX):
                continue
            issues.append({
                "code": "location_drift",
                "severity": "advisory",
                "shot": idx,
                "frame": label,
                "message": "本镜 location=%s，但 %s 写「%s%s」⇒ 镜内硬切到别的地点" %
                           (home, label, verb, tail),
            })
            break
    return issues


def check_stage_progress(shot: dict) -> list[dict]:
    """C5：stage=pre 但该帧描述已是完成态（已/完成/结束/之后）."""
    idx = int(shot.get("index") or 0)
    keyframes = [k for k in (shot.get("keyframes") or []) if isinstance(k, dict)]
    issues = []
    for i, kf in enumerate(keyframes):
        stage = _norm(kf.get("stage")).strip().lower()
        desc = _norm(kf.get("desc"))
        if stage != "pre" or not desc:
            continue
        hit = [w for w in _COMPLETED_HINT if w in desc]
        if not hit:
            continue
        issues.append({
            "code": "stage_progress_mismatch",
            "severity": "advisory",
            "shot": idx,
            "frame": "kf%d" % i,
            "message": "stage=pre（动作之前）但描述含完成态 %s ⇒ 动作已在进行/结束" % hit,
        })
    return issues


#: C6 逐字段自检的字段与 frame 标签（每个字段在真实入口都是独立成段的 prompt 素材）
_C6_FIELDS = (("prompt", "prompt"), ("ff_desc", "ff"), ("lf_desc", "lf"),
              ("motion_desc", "motion"))
_C6_JOIN_LABEL = "prompt/ff/lf/motion"

#: C6 跨字段重复注入的**豁免字段对**（真实入口从不把两者并拼成一份提交文本）：
#:
#: - `ff_desc ↔ lf_desc`：首尾帧复用同一角色外观是硬要求（同人同貌），不是事故；
#: - `prompt ↔ ff_desc` / `prompt ↔ lf_desc`：`prompt` 是「画面总构图」聚合稿，
#:   与首/尾帧描述天然讲同一批人同一批位置；图片侧两帧各自独立成稿，从不并拼。
#:
#: `prompt ↔ motion_desc` **不豁免**：两者在视频入口是 `motion_desc or prompt`
#: 的二选一产物，整块搬运说明其中一侧是复制的。
_CROSS_FIELD_EXEMPT_PAIRS = frozenset({
    frozenset(("ff_desc", "lf_desc")),
    frozenset(("prompt", "ff_desc")),
    frozenset(("prompt", "lf_desc")),
    frozenset(("ff_desc", "motion_desc")),
    frozenset(("lf_desc", "motion_desc")),
})


def _duplicate_cross_field(texts: dict) -> list[tuple[str, str]]:
    """跨字段 ≥24 字整块搬运（**真实入口从不会拼在一起的字段对**豁免）.

    2026-11-15 修订：首尾帧**合法复用**同一角色外观描述（同人同貌是硬要求）
    不得判缺陷——豁免 ff_desc↔lf_desc 这一对；其余字段对的整块逐字搬运
    （如把 prompt 里的描述段原样搬进 motion_desc）是模板拼接事故，保留 hard。

    2026-12-06 修订（复核）：**再豁免 prompt↔ff_desc / prompt↔lf_desc**。真实入口
    从不把 `prompt` 与首/尾帧描述并拼成一份提交文本——图片侧 ff/lf 各自独立成稿
    （`_build_final_frame_prompt` 单字段），视频侧是 `motion_desc or prompt` 二选一
    （见 `check_duplicate_injection` 的同类说明）。`prompt` 本就是「画面总构图」，
    与首帧描述讲同一批人物同一批位置，逐字复用一段是**正常写法**，不是拼接事故；
    判 hard 只会让模型为了消警而删掉一帧的布局信息。`prompt↔motion_desc` 仍是
    hard（两者在真实入口是「二选一」的两个不同产物，整块搬运说明有一侧是复制的），
    单字段内部的 `find_contradictions` 也不受影响。

    Returns:
        `[(字段对标签, 问题文案)]`；字段对标签形如 ``"prompt↔motion_desc"``，
        用于拒收反馈直接回喂「重复的是哪两个字段」。
    """
    fields = [k for k, _lbl in _C6_FIELDS if _norm(texts.get(k))]
    issues: list[tuple[str, str]] = []
    for i, a in enumerate(fields):
        for b in fields[i + 1:]:
            if frozenset((a, b)) in _CROSS_FIELD_EXEMPT_PAIRS:
                continue  # 合法复用 / 真实入口从不并拼：不是重复注入
            ta, tb = texts.get(a) or "", texts.get(b) or ""
            for p in range(0, max(0, len(ta) - 24 + 1)):
                win = ta[p:p + 24]
                if win and win in tb:
                    pair_label = f"{a}↔{b}"
                    if pair_label == "prompt↔motion_desc":
                        guidance = (
                            "；严禁将两侧字段同步改写成同一句新话，"
                            "请保留 prompt 静态总构图不动，仅用时间段与镜头运动语言改写 motion_desc，"
                            "确保与 prompt 无 ≥24 字连续相同文本"
                        )
                    else:
                        guidance = (
                            "；严禁将两侧字段同步改写成同一句新话，"
                            "请仅改写其中一侧，确保无 ≥24 字连续相同文本"
                        )
                    issues.append((
                        pair_label,
                        "描述块跨字段重复注入（%s ↔ %s）：「%s…」整块搬运%s"
                        % (a, b, win[:24], guidance)))
                    break
    return issues


def check_duplicate_injection(shot: dict) -> list[dict]:
    """C6：字段内确定性矛盾/重复注入 + 跨字段整块搬运（step02a 真实入口的硬阻断判据）.

    2026-11-15 修订（Step E 收口用户复核意见）：原先把 prompt/ff_desc/lf_desc/
    motion_desc 四字段拼成**一份**文本再跑 find_contradictions——

      · 首尾帧合法复用同一角色外观描述（同人同貌）被 24 字重复块判成 hard；
      · ff 持械、lf 弃械这类**合法时序推进**会被「持有/否认」判据误伤；
      · ff 前态 + lf 伤情结束态会被 ff_lf_stage_conflict 误伤。

    根因：真实入口从不把两个字段拼成同一份提交 prompt——图片侧 ff/lf 各自
    独立提交（`_build_final_frame_prompt` 单字段成稿）；视频侧 motion_desc 与
    prompt 处处是二选一（`motion_desc or prompt`），从不并拼。跨字段拼接
    只会制造假阳性。

    新口径：**逐字段**自检（与 step02a 真实入口逐帧 prompt 检查同一语义，
    字段内部矛盾/重复注入 → hard，frame 标签为字段名）；跨字段整块搬运
    另走 `_duplicate_cross_field`（`ff↔lf`、`prompt↔ff/lf` 豁免，`prompt↔motion_desc`
    等仍保留 hard，frame 标签沿用字段对以保持台账口径兼容）。
    """
    from shared.prompt_contradiction import find_contradictions
    idx = int(shot.get("index") or 0)
    texts = {k: _norm(shot.get(k)) for k, _lbl in _C6_FIELDS}
    issues: list[dict] = []
    for key, label in _C6_FIELDS:
        text = texts.get(key)
        if not text:
            continue
        for p in (find_contradictions(text) or []):
            issues.append({
                "code": "duplicate_injection",
                "severity": "hard",
                "shot": idx,
                "frame": label,
                "message": str(p),
            })
    for pair_label, p in _duplicate_cross_field(texts):
        issues.append({
            "code": "duplicate_injection",
            "severity": "hard",
            "shot": idx,
            # F2（2026-12-05）：frame 直接带字段对（旧值 `prompt/ff/lf/motion` 看不出
            # 重复的是谁与谁）。该标签同时进 blocking key 与拒收反馈 → 模型拿到的是
            # 「prompt↔motion_desc」而不是一句笼统的「跨字段重复」。
            "frame": pair_label,
            "fields": [part for part in pair_label.split("↔") if part],
            "message": p,
        })
    return issues


def check_image_prompt(script: dict) -> list[dict]:
    """C7：图片提示词质量（运镜词泄漏等）.

    `collect_image_prompt_quality` 会经 `shared.quality_gate.attach_gate_metadata`
    → `ensure_script_revision` 给传入的 script **补写** `script_revision`——那是生产
    质量门的既有约定，本工具不去改它；但预检是**只读**入口，调用方传进来的对象不能
    被悄悄改写（否则同一份 script 在预检前后 digest/revision 会漂移）。故传副本。
    """
    from step02a_frame_gen.image_prompt_quality import collect_image_prompt_quality
    report = collect_image_prompt_quality(copy.deepcopy(script), write=False)
    out = []
    for w in report.get("warnings") or []:
        if not isinstance(w, dict):
            continue
        out.append({
            "code": "image_prompt_leak",
            "severity": "advisory",
            "shot": w.get("shot"),
            "frame": str(w.get("field") or ""),
            "detail": w.get("code") or "",
            "message": str(w.get("message") or w.get("detail") or ""),
        })
    return out


def check_rules(shot: dict) -> list[dict]:
    """可选：把质量门的 9 个单镜规则族一起跑（不改变它们的口径，只是汇总）."""
    from step01_script_gen import quality_issues as qi
    idx = int(shot.get("index") or 0)
    families = ("_action_time_issues", "_state_order_issues", "_pose_conflicts",
                "_surface_conflicts", "_onscreen_prop_issues", "_prop_release_owner_issues",
                "_kf_segment_missing_issues", "_keyframe_timeline_issues",
                "_kf_person_visibility_issues")
    out = []
    for name in families:
        try:
            found = getattr(qi, name)(shot, idx) or []
        except Exception as exc:                                  # noqa: BLE001
            out.append({"code": "checker_error", "severity": "advisory", "shot": idx,
                        "frame": name, "message": str(exc)})
            continue
        for item in found:
            out.append({
                "code": "rule:" + _norm(item.code or name),
                "severity": _norm(item.severity or "advisory"),
                "shot": idx,
                "frame": _norm(item.frame_id),
                "message": _norm(item.message),
            })
    return out


def check_missing_audible_speech(script: dict, units=None, *,
                                 audio_mode: str | None = None) -> list[dict]:
    """共享声音承载判据（R7）：voice_unit_report 与预检消费同一实现."""
    from shared.audible_speech import missing_audible_speech_units
    return missing_audible_speech_units(script, units, audio_mode=audio_mode)


def check_speech_contract(script: dict) -> list[dict]:
    """S03：发声/口型契约（`speech_execution.v1`）的 **reject** 项 → 预检 finding.

    判据**单源**在 `shared.speech_execution.gate_problems`（与 Step01 终稿门同一
    入口），这里只把记录映射成预检形状，不重算窗口/重叠/覆盖。旧稿
    （`legacy_unclassified`）不产生 reject ⇒ 预检保持原读数。

    `severity` 用预检既有的 `"hard"`：CLI 的 `--fail-on hard` 因此返回
    `EXIT_FINDINGS`（4），与 C1/C6 同级，不新增退出码语义。
    """
    from shared.speech_execution import gate_problems, rejects
    _execution, problems = gate_problems(script, plan=script.get("chapter_outline"))
    out: list[dict] = []
    for problem in rejects(problems):
        out.append({
            "code": str(problem.get("code") or ""),
            "severity": "hard",
            "shot": problem.get("shot_index"),
            "frame": "speech",
            "path": str(problem.get("path") or ""),
            "message": str(problem.get("reason") or ""),
        })
    return out


def run(script: dict, include_rules: bool = False, *,
        include_audible_speech: bool = False, speech_units=None,
        audio_mode: str | None = None) -> list[dict]:
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    issues: list[dict] = []
    from shared.spatial_contract import spatial_contract_verified as _scv
    verified = _scv(script)
    for pos, shot in enumerate(shots):
        prev = shots[pos - 1] if pos > 0 else None
        nxt = shots[pos + 1] if pos + 1 < len(shots) else None
        issues.extend(check_layout_presence(shot, verified=verified))
        issues.extend(check_prop_chain(shot, prev, nxt))
        issues.extend(check_entity_class_conflict(shot))
        issues.extend(check_location_drift(shot))
        issues.extend(check_stage_progress(shot))
        issues.extend(check_duplicate_injection(shot))
        if include_rules:
            issues.extend(check_rules(shot))
    issues.extend(check_image_prompt(script))
    # S03：发声契约的 reject 项（旧稿无契约 ⇒ 空表）
    issues.extend(check_speech_contract(script))
    if include_audible_speech:
        issues.extend(check_missing_audible_speech(
            script, speech_units, audio_mode=audio_mode))
    return issues


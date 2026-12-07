# -*- coding: utf-8 -*-
"""定向修复轮·提示词拼装辅助（R4-2.5 自 orchestrator/repair_round.py 拆出）。

承载 `_repair_shot_warnings` 函数体内的提示词构造段：C6/帧耦合红线常量、
单镜修复块渲染、全片错误分布块、INPUT 回合（当前分镜+角色锚点+skills+原文切片）、
结构化 REPAIR FEEDBACK/TASK 回合与单行回退 prompt。
纯文本拼装，不发起任何 LLM 调用；业务语义与拆分前逐字一致（2026-12-06）。
"""
from __future__ import annotations

from step01_script_gen.orchestrator import repair_apply as _mra
from step01_script_gen.orchestrator import repair_targets as _mtg
from step01_script_gen.orchestrator import runtime as _mrt

#: F2（2026-12-05）C6 跨字段禁复制红线：`duplicate_injection` 是硬拒绝且不走自动修复
#: （`commit_gate.NO_AUTO_HEAL_CODES`），而旧修复 Prompt 从未写明禁止跨字段整块搬运。
#: 模型在拿到 `frame_layouts` 授权前只能改写文本，一复制就触发 C6 → 整轮回滚 → 零改善。
_C6_CROSS_FIELD_REDLINE = (
    "**跨字段禁复制红线（C6，仅限 `prompt↔motion_desc`）**：只禁两类——"
    "① **单字段内部**的重复注入 / 自相矛盾（同一字段把同一段描写写两遍）；"
    "② `prompt ↔ motion_desc` 的**整块搬运**（真实入口是 `motion_desc or prompt` "
    "二选一，整块搬运说明有一侧是复制的）。`ff_desc ↔ lf_desc`（同人同貌）、"
    "`prompt ↔ ff_desc/lf_desc`（总构图与分帧描述天然同源）都是**合法复用**，"
    "不算重复，**不要为了消重复去删减帧布局信息**。触发 `duplicate_injection` "
    "会硬拒绝并**整轮回滚**（拒收反馈会明确回喂是哪一对/哪个字段）。\n"
)

#: 2026-12-05 第 1 章重跑实测（run 20261205T114537）：修复轮在两条已启用规则之间来回
#: 抵消——① 身份合并（佃仆→张十三）时把新名字写进「尚未现身」的空镜帧描述 →
#: `offscreen_character_name_leak`；② 为消除离场者名字而删掉 lf 布局条目/改名 →
#: `static_subject_frame_gap`（缺离场依据）。两条都是**可避免的修复写法**，在 Prompt 里
#: 显式写清，避免每轮"修 A 造 B"整轮回滚。
_FRAME_COUPLING_REDLINE = (
    "**改名与离场联动红线（防新阻塞）**：\n"
    "1. 把某角色改为另一已注册角色（改名/身份合并）时：只有在**该帧布局条目同步改名"
    "并置 `on_screen=true`** 的帧描述里才可写新名字；空镜/尚未入场的帧描述**不得写"
    "该角色名**——写「尚未现身」「画外」同样算写入（生图模型会把名字画出来），"
    "会立刻触发 `offscreen_character_name_leak` 并整轮回滚。\n"
    "2. 角色在本镜**中途离场**时：目标帧（通常是 `lf`）布局**保留该角色条目并置"
    " `on_screen=false`**（保留 pose/states 作为离场依据），**不要整条删除或改名**"
    "——删除会让 `static_subject_frame_gap` 判该角色在尾帧蒸发并整轮回滚（离场是"
    "「保留记录 + false」，不是「从布局里删掉」）；"
    "`lf_desc` 用泛称（如「画外水下人影已没」「身后无人」），**不要写角色名**。\n"
    "3. `frame_layouts.ff` 只列本镜**出镜**的角色；`position` 必须是**合法空间词**"
    "（画左/画右/画中/前景/中景/后景，或本场景的空间锚点如船头/船尾/桌前）。"
    "本镜全程不出现的角色不要写进 `ff` 条目（在场状态用"
    "`frame_layouts.<帧>.on_screen` 表达）；起始帧尚未入画、本镜内会出场的角色，"
    "`position` 写它**首次入画的位置**（如「画中水面」）——把「画外水下」"
    "「画外屋内」这类叙事状态写进 `position` 会被判 `multi_person_staging` "
    "缺空间词并整轮回滚。\n"
    "4. **补入缺失的静止主体/尸身**（如 `MISSING_DEAD_BODY`）时：这条主体必须在"
    "**同一镜的每一帧**都落位——`frame_layouts.ff`、**全部已存在的** "
    "`frame_layouts.kfs[i]`、`frame_layouts.lf` 都要有它的条目（pose/position 写"
    "静止状态），`prompt` 与各帧描述同步写明；**只补首尾帧、漏掉 kf 帧**会被"
    "`kf_person_missing_in_layout` 判 hard 并整轮回滚（实测：尸体只进 ff/lf，"
    "kf 帧缺条目 → 补了 3 处仍零改善）。新增条目时 `on_screen` 一律写 `true`"
    "（尸身是在场的静止主体，画外状态会让布局与描述互相矛盾）。\n"
)


def build_shot_block(tid: str, warns: list, shots_by_id: dict, label_total) -> str | None:
    """渲染单镜修复块（原 `_repair_shot_warnings` 循环体，逐字迁入）。

    返回 None 表示该目标不进 prompt（非镜头目标 / 目标不在当前稿上）。
    """
    s = shots_by_id.get(tid)
    if not s:
        return None
    # 08-15 邻镜上下文（用户要求）：镜头衔接/动作重叠是**跨镜**类告警，
    # 第1轮 top-6 时邻镜不在 prompt 里，LLM 看不到邻镜结尾/开头就修不了
    # 成对的衔接问题——把「前镜 lf_desc + 后镜 ff_desc」一并给 LLM。
    # 第2轮全量时邻镜字段已在各自块里，此处冗余无害。
    prev_s = shots_by_id.get(f"shot_{s.get('index', 0) - 1}")
    next_s = shots_by_id.get(
        f"shot_1" if tid == "hook" else f"shot_{s.get('index', 0) + 1}")
    ctx_lines = []
    if prev_s:
        ctx_lines.append(f"前镜({prev_s.get('index')}) lf_desc: {prev_s.get('lf_desc', '')}")
    if next_s:
        ctx_lines.append(f"后镜({next_s.get('index')}) ff_desc: {next_s.get('ff_desc', '')}")
    ctx = ("\n" + "\n".join(ctx_lines) + "\n") if ctx_lines else ""
    # 08-18：每条 WARN 末尾追加"（同类全片共 N 处）"
    # 08-21 mode 合并：总是追加（让 LLM 知道同类问题全片共 N 处）
    _warn_lines = []
    for w in warns:
        if w.startswith("[") and w.find("]") > 0:
            _lbl = w[1:w.find("]")]
            _total = label_total.get(_lbl, 1)
            _warn_lines.append(f"  - {w}（同类全片共 {_total} 处）")
        else:
            _warn_lines.append(f"  - {w}")
    if not _warn_lines:
        # v6.122：联动组成员可能**自身没有任何告警**（问题定位在锚点镜）——
        # 那时它的改动依据只在 REPAIR FEEDBACK 的 `audit_issues` 里，
        # 明确指路，避免模型面对空「问题:」无从下手。
        _warn_lines.append(
            "  - （本镜自身无告警：它是联动目标，改动依据见 REPAIR FEEDBACK "
            "里本镜的 audit_issues；只改 allowed_fields 列出的字段）")
    _warns_str = "\n".join(_warn_lines)
    return (f"### 待修镜头 {tid}\n"
            f"当前 ff_desc: {s.get('ff_desc', '')}\n"
            f"当前 lf_desc: {s.get('lf_desc', '')}\n"
            f"当前 prompt: {s.get('prompt', '')}\n"
            f"当前 color_tone: {s.get('color_tone', '')}\n"
            f"{ctx}"
            f"问题:\n{_warns_str}")


def build_global_block(label_total) -> str:
    """全片错误分布段（原 `_repair_shot_warnings` 的 `_global_block`，逐字迁入）。"""
    return (
        "\n**全片错误分布（同类问题总数，按类别聚合）**：\n"
        + "\n".join(f"  - [{l}] 全片共 {n} 处"
                    for l, n in label_total.most_common())
        + "\n"
    )


def build_input_turn(picked: dict, shots_by_id: dict, bank, novel_text: str,
                     audit_issues) -> str:
    """INPUT 回合：当前分镜 + 角色锚点 + skills + 原文切片（原函数体逐字迁入）。"""
    import json as _json
    _repair_context = {
        "hook": shots_by_id.get("hook") if "hook" in picked else None,
        "shots": {tid: shots_by_id[tid] for tid in picked if tid in shots_by_id},
    }
    _current_script_json = _json.dumps(
        _repair_context, ensure_ascii=False, indent=1, default=str
    )

    # 角色锚点（仅含服装色等查询字段，不含规则）——修 服装色 必备
    _char_anchors_str = ""
    if bank:
        try:
            _ca = _mrt._build_character_anchors(bank)
            if _ca and _ca != "无已知角色":
                _char_anchors_str = (
                    "## INPUT 2：角色锚点（仅供字段查询，不重生成）\n"
                    "以下角色名+服装色等锁定字段，修复时服装色必查本表：\n"
                    f"{_ca}"
                )
        except Exception:
            _char_anchors_str = ""

    # skills（S03）：**按本轮问题的依赖选段**，不再无条件塞 1.3 万字全集。
    # 未登记的题型仍回退完整上下文并显式告警——减少体积不能以静默丢信息为代价。
    try:
        _skill_sections, _skill_unclassified = _mtg._repair_skill_sections(
            picked,
            {"_audit": [{"code": getattr(_ai, "code", ""),
                         "message": getattr(_ai, "message", "")}
                        for _ai in (audit_issues or [])]})
        if _skill_unclassified:
            _mrt._logger.warn(
                "[REPAIR] 本轮问题类型尚未登记技能依赖——保留**完整**技能上下文"
                "（体积换安全；登记依赖后再裁剪）")
            _skills_str = _mrt._load_knowledge_skills()
        else:
            _skills_str = _mrt._load_knowledge_skills_for(_skill_sections)
        _mrt._logger.info("[REPAIR] 技能段=%s（未分类=%s，%d 字）"
                     % (sorted(_skill_sections) or "无", _skill_unclassified,
                        len(_skills_str)))
    except Exception as _skill_err:
        _mrt._logger.warn("[REPAIR] 技能段选择失败，回退完整上下文: %s" % _skill_err)
        try:
            _skills_str = _mrt._load_knowledge_skills()
        except Exception:
            _skills_str = ""

    # Turn 0：INPUT（当前分镜 + 角色锚点 + skills，不含 novel）
    _input_turn = (
        "## INPUT 1：当前分镜（待修复）\n"
        "```json\n"
        f"{_current_script_json}\n"
        "```\n\n"
        f"{_char_anchors_str}"
    )
    if _skills_str:
        _input_turn += (
            "\n\n## INPUT 3：写作风格参考（skills 词库）\n"
            "运镜/光线/招式/打斗等词汇从这里取（不要重新发挥）：\n"
            f"{_skills_str}"
        )

    # 08-21 mode 合并：总是注入原文切片（原 mode B 特性，对 grounding 类问题很有用，
    # 合并后无副作用：_input_turn 的 narration_segment 锚定校验本来就该有原文对照）
    # - 按 narration_segment 在 novel_text 里做最长公共子串定位，前后各扩 200 字
    # - 多个 picked 镜共享同一段原文时自动合并去重
    # - 仅供「ground 修复」用，禁止触发 LLM 重新拆镜（依然保留手术刀原则）
    if novel_text:
        try:
            _novel_slice = _mra._build_novel_slice_for_picked(picked, shots_by_id, novel_text, ctx=200)
            if _novel_slice:
                _input_turn += (
                    "\n\n## INPUT 4：原文切片（仅供 ground 待修问题，禁改动 narration_segment）\n"
                    "以下是从原文中按 picked 镜的 narration_segment 定位切出的片段，"
                    "用于 ground「动作时刻」「致命伤 anchor」「kf 时段」等问题：\n"
                    "**只用来查时间/动作/伤情对应关系，禁止用于重新拆镜、合并镜头、"
                    "改动 narration_segment 文本。**\n"
                    f"{_novel_slice}"
                )
        except Exception as _e:
            _mrt._logger.warn(f"[WARN] 原文切片构建失败，回退到无原文切片: {_e}")
    return _input_turn


def build_repair_turn(feedback_json: dict, top3_hint: str, retry_feedback: str,
                      effect_conflict_block: str, shots_by_id: dict, picked: dict,
                      allowed_by_target: dict, auth_guidance: str) -> str:
    """REPAIR FEEDBACK + TASK 回合（原 `_repair_turn` 构造，逐字迁入）。

    08-21 mode 合并：单一 unified prompt 替代原 A/B/C 三套
    含：全片错误分布（_input_turn）+ top-3 hint + 4 类约束 + 决策树 + 3 组正反例
    + 同角色跨镜一致性 + 5 条修复要点 + 同镜内 anchor 保留
    """
    import json as _json
    _repair_turn = (
        "## REPAIR FEEDBACK（结构化 JSON，按 shot 分组）\n"
        "```json\n"
        f"{_json.dumps(feedback_json, ensure_ascii=False, indent=1)}\n"
        "```\n\n"
        + top3_hint + retry_feedback + effect_conflict_block +
        "## TASK（精简修复）\n"
        # v6.120（用户决定）：原文案要求「一条 warn 只动一处」，与成对授权
        # 直接冲突：一条 kf 时序矛盾的正解往往是 `kf.desc + kf.stage +
        # 布局条目` 三处一起改，只改一处的「半条修复」自相矛盾、引入新阻塞、
        # 整组被回退（2026-09-25 实测 shot 5 正是这个形态）。
        "请**逐条**修复下方列出的问题；每条问题只改**解决它所需的已授权字段**——"
        "**需要联动时一次改全**（例如 kf 时序矛盾牵涉 kf 的 desc / stage /"
        "对应布局条目，就一起改；审计已把这些字段都列为授权目标）。\n"
        "优先只返回被点名镜头的窄字段补丁 `updates`（路径和值），无需重抄未改字段。格式："
        f"{_mra._repair_answer_example(shots_by_id, picked, allowed_by_target, compact=True)}\n"
        "上面是本次授权字段与当前值的 JSON 示例；只提交需要修改的授权路径。`updates` 可为路径到值的字典，或 field_path/value 列表；未提交的字段由代码保留。完整 shot 替换必须单独使用；`updates` 与 `keyframe_additions` **可以在同一目标上并用**（先落字段补丁，再装配新帧）。\n"
        f"{auth_guidance}"
        "**hook 必须放在 `hook_replacement` 里**（它与普通镜头字段不同，无 scene/location），"
        "普通镜头放 `shot_replacements`；两个键都可为空数组/省略。\n"
        # 2026-09-27（用户决定）：缺帧这类**联动**修复改「成对数据」形状——
        # 模型给帧 + 对应布局，**代码**按时间顺序装配两半。实测返回完整镜头时
        # 模型会把 keyframes 加到 4 而 frame_layouts.kfs 留在 3，长度校验整条拒收。
        "**联动修复（问题里出现「缺帧 / 没有按时间归属它的关键帧」时）用成对形状**："
        "{\"shot_replacements\":[{\"shot_id\":\"3\",\"keyframe_additions\":"
        "[{\"frame\":{\"desc\":\"…描写该时段动作…\",\"t_sec\":0.5,"
        "\"stage\":\"pre\"},\"layout\":[{\"name\":\"…\",\"pose\":\"…\","
        "\"on_screen\":true}]}]}]}——`frame` 与 `layout` **必须成对给出**，"
        "代码按 `frame.t_sec` 的时间顺序把两半装进**同一声序号**"
        "（两表长度由装配保证一致），缺任一半整条拒收。"
        "**代码不会替你猜姿态/持物**：`layout` 里的角色姿态、持物、on_screen "
        "必须由你写全。\n"
        "**同一个镜头只能用一种表达补同一帧**：若 `updates`／整镜替换里已经包含该帧，"
        "禁止再用 `keyframe_additions` 追加它——时刻重复会被判重复事件，整轮回滚。\n"
        "shot 必须与首次生成**同构**——index/narration_segment/subtitle/prompt/motion_desc/"
        "ff_desc/lf_desc/duration/keyframes/frame_layouts 等**成套出现**，缺一即被拒。\n"
        "**未点名的镜头绝不允许出现在 shot_replacements 里**；每个被点名镜头**恰好出现一次**"
        "（重复、遗漏、多出都会让整批回滚）。\n"
        "`shot_id` 用**裸镜号**（例如 \"10\"，**不是** \"shot_10\"；"
        "REPAIR FEEDBACK 里的 `shot_10` 只是分组键）。\n"
        "**字段授权（硬约束）**：REPAIR FEEDBACK 里每个镜头的 `allowed_fields` 是"
        "**本轮授权面**。视觉面根路径（`prompt` / `ff_desc` / `lf_desc` / "
        "`motion_desc` / `keyframes` / `frame_layouts`）表示这棵子树**整体放行**——"
        "可以按语义把描述、关键帧与人物布局**一次改顺**，不必逐叶子最小化；"
        "但授权面之外的字段必须**逐字照抄原镜**（台词/时长/plan_refs/其他镜"
        "默认不在授权内，除非问题明确点名），改一个字节都会让整批回滚。\n"
        + _C6_CROSS_FIELD_REDLINE
        + _FRAME_COUPLING_REDLINE +
        "结构字段必须彼此自洽：keyframes 与 frame_layouts.kfs 等长；"
        "kf.t_sec 落在 (0, duration] 内；stage 取 pre/approach/climax/react/exit/after。\n"
        "**若本轮确实需要增删帧**（`keyframes` 已在授权面内，仅当问题要求补/删帧时"
        "才动它）：允许**增删帧**，但必须同时满足——"
        "① `frame_layouts.kfs` 同步增删，两者**等长且序号对应**；"
        "② 每帧 t_sec 落在 (0, duration] 且**按时间升序**排列；"
        "③ 新增帧的 desc/stage 对应 `motion_desc` 的**未覆盖时段**"
        "（time_ratio = 段中点 / duration_sec）；"
        "④ **`motion_desc` 的原有事件文本逐字保留、顺序不变**——"
        "只允许追加过程描述，禁止删事件、改顺序、合并时段"
        "（那是让告警消失而不是修好，会被确定性闸门整轮回退）；"
        "⑤ **默认不动已有帧**（只在列表里**追加**新帧）：把已有帧挪到别的"
        "时刻却**不改它的文案**，会让内容落进另一个时段，立刻触发新的"
        "`kf_event_window_mismatch`（实测：补 1 帧换来 1 条新阻塞，整轮被回退）。"
        "**例外（问题文案明确要求时）**：当问题写「已有帧与相邻段**时间/内容"
        "错位**」时，允许**一并调整**该帧的 `t_sec` / `desc` 与**对应序号**的"
        "`frame_layouts.kfs` 条目——但改 `t_sec` 必须与改文案**成对**做；"
        "只搬时刻不改文案等于把缺陷挪到相邻段（实测：1-2s 的「反手一掌」"
        "被画在 2.5s、文案写「掌风扫向」）。**验收口径：每个需帧时段都有一帧、"
        "且该帧文案描写的是它自己那段。**\n\n"
        "**改顺原则（最高优先级）**：\n"
        "1. 一条 warn 要按语义**改到自洽**：视觉面内的相关字段（描述 / 关键帧 / "
        "人物布局）可**协同改写**；授权面之外的字段**逐字保留**——"
        "优先输出 updates 窄补丁；兼容完整镜头时也不得重写未授权字段。"
        # v6.116（审核）：**例外**——同镜多个关联问题必须一次改到自洽，
        # 否则「一条 warn 只改一处」会让 motion/KF/尾帧三处互相矛盾。
        # v6.120（用户决定）：例外**不再局限于「同镜多个问题」**——一条问题
        # 本身就可能需要多字段联动（kf.desc + kf.stage + 布局条目）。
        "**例外（联动必须一次改全）**：一条问题需要多个字段才能改到自洽时"
        "（例如 kf 时序矛盾要同时改该帧的 desc / stage / 所属布局条目），"
        "**必须一次改全**——漏改的部分会被回填，留下自相矛盾的半条修复；"
        "同镜多个关联问题同理（补了过程动作就同步补对应 KF 与尾帧承接），"
        "不得机械地一处一处改而互相矛盾；\n"
        "2. 禁止**无关**新增（动作/情绪/运镜/光位/转场/视角/装饰性方位）；"
        # v6.116（审核）：原句「禁止新增任何短语」与正解**自相矛盾**——被点名的问题
        # 常常正是「motion_desc 缺少跃船动作」，正解就是**补动作**。改为只禁无关新增。
        "**为修复被点名的问题，可以在授权字段补必要动作**——"
        "「motion_desc 缺少跃船过程」的正解就是补上该动作，不得因为「禁止新增」而回避；"
        "**视线方位（画左/画右/画上方/目光/凝望/仰望/俯视）** 是规则 22.5a 硬性要求——"
        "禁止砍/省略，但**禁止写成「望着她」「看角色甲」这类无空间方位词**\n"
        "3. 禁止未经授权改景别/时长；台词/剧情/narration_segment 文本保持原样\n"
        "4. 禁止增删镜头、改 shot.index\n"
        "5. 只输出 shot_replacements，不输出整本脚本；未列问题的镜头绝不进入；"
        "替换镜头内**授权面之外的字段逐字保留**（可照抄原镜文本）\n"
        "patch 未覆盖的字段**逐字保留**\n"
        "6. **lf_desc 至少 40 字，含本镜所有出镜角色的完整静态布局**（姿态/位置/服装色/视线）"
        "——过短（如「已没入水下，角色甲仰卧船头」单句）会丢角色状态、产生内部矛盾\n\n"
        "**关键字段保留白名单（最高优先级，违反 = 致命伤/漂色/连续性破缺）**：\n"
        "即使该字段不在 warn 列表中，下述字段也**禁止删/改/移位**——\n"
        "C 模式实验教训：改服装色 warn 连带删掉致命伤 anchor（shot14/24/25）。\n"
        "  - **致命伤 anchor**：心口/洇痕/暗红/中刀/中剑/伤口/血痕/腹部/胸口/心窝 等\n"
        "  - **服装色**（每个出镜角色）：素白轻袍/一袭春衫/青衣小帽/玄色劲装 等（取自角色库）\n"
        "  - **角色当前状态**（坐/站/仰卧/跪坐/持物 等已建立姿态）\n"
        "  - **锚点连贯子句**（前镜 lf_desc 已锚定的姿态/位置/朝向，跨镜承接必须保留）\n"
        "  - **color_tone**（场景色调基底词，如「冷蓝星光」/「暖金烛光」——跨镜共享）\n\n"
        "**Mask 字段清单（本轮禁止修改）**：\n"
        "  - narration_segment（台词，原文锚定，改则 grounding 校验必挂）\n"
        "  - index（结构性字段，动了会改镜头排序）\n"
        "  - duration_sec（由时间轴序列化函数从 duration 统一派生；**需要改时长时改 duration**，且仅限本轮 warn 明确授权的镜头）\n"
        "  - subtitle（与 narration_segment 逐字相同，规则 1 锁定）\n"
        "  - variation_type（small/large 变体类型，动了会改 keyframe 数量）\n"
        "  - scene / location（场景字段，规则 7.5 锁定）\n\n"
        "**同镜内 warn 改字段时必须保留同字段 anchor（最高优先级）**：\n"
        "若一条 warn 改 X 字段（ff_desc/lf_desc/prompt），该字段内已存在的\n"
        "  致命伤 anchor / 服装色 / 角色状态 / 锚点连贯子句 必须**逐字保留**。\n"
        "例：ff_desc 报「缺服装色」→ 仅追加缺色角色的服装色，**禁止**顺手删\n"
        "  已有的「肩头暗红洇痕」；lf_desc 报「缺服装色」→ 同样只补服装色，\n"
        "  已有的「仰卧/血痕/配角捂嘴」等不删。\n\n"
        "**修复决策树（最高优先级，不知道改哪里时按表走）**：\n"
        "- ff_desc/lf_desc 报「缺服装色」→ 仅在对应字段末尾追加缺色角色服装色，\n"
        "  已有 anchor 全保留（见上「同镜内 anchor」原则）\n"
        "- ff_desc/lf_desc/prompt 报「视线无空间方位」→ 把「看/盯/望+人名」\n"
        "  改写为「目光紧盯人名（画X）」；无空间方位词 = 必挂\n"
        "- 报「致命伤/洇痕缺失」→ 在 prompt + lf_desc 补「心口处白袍暗红洇痕持续可见」\n"
        "- 报「kf 时序矛盾」→ 改 kf.desc（不要改 prompt），按 pre-stab/stab/post-stab 递进写；"
        "若该帧的 `stage` / 所属布局条目（`frame_layouts.kfs[i][n].props` 等）与该矛盾"
        "直接相关（如道具在丢后又出现），**一并改**——这些字段审计已列为授权目标，"
        "只改 desc 会留下半条修复\n"
        "- 报「景别跳跃」→ 后一镜景别词改为中间级，同步改 prompt 开头 + ff_desc 构图\n"
        "- 报「光位模糊」→ 「柔和光线」改为「45°侧光/顶光/逆光」等具体光位\n"
        "- 报「kf 时段缺段」→ 按 motion_desc 时段表补 1 帧定格（time_ratio = 段中点/duration_sec）\n\n"
        "**3 组正反例（最高优先级）**——C 模式实验的具体教训：\n"
        "1. **致命伤保护**：\n"
        "   - ❌ 反例：报「缺服装色」→ 整段重写 ff_desc（顺手删肩头暗红洇痕）\n"
        "   - ✅ 正例：报「缺服装色」→ 仅追加「袭击者玄色劲装」5 字到 ff_desc 末尾，\n"
        "     已有的「肩头暗红洇痕/仰卧/配角跪坐」一字不动\n"
        "2. **视线方位**：\n"
        "   - ❌ 反例：报「视线无方位」→ 删整句「角色甲望一眼星空」\n"
        "   - ✅ 正例：报「视线无方位」→ 改写为「角色甲仰望画上方星空」\n"
        "     （加方位词 + 保留原意，**这是规则 22.5a 硬性要求，禁砍**）\n"
        "3. **lf_desc 完整性（v6.37 实测坑）**：\n"
        "   - ❌ 反例：报「服装色遗漏」→ 整句改写「角色甲仰卧」为「角色甲仰卧船头」\n"
        "     （丢原 anchor 短语 + lf_desc 砍到 21 字 / 产生内部矛盾\n"
        "     「已没入水下」+「举刀正对」单句并存）\n"
        "   - ✅ 正例：报「服装色遗漏」→ 仅追加「素色轻袍」到 lf_desc 末尾，\n"
        "     原 lf_desc 完整保留 + ≥40 字下限（防 lf_desc 整体被砍短）\n\n"
        "**同角色跨镜一致性（最高优先级）**：\n"
        "同一角色在多镜出现时，**服装色 / 当前状态（坐/站/仰卧）/ kf 顺序** 必须跨镜一致：\n"
        "- 服装色：shot_1 角色甲素色轻袍 → shot_5 角色甲也必须素色轻袍，禁中途换色\n"
        "- 当前状态：shot_3 角色甲盘坐 → shot_4 角色甲仍盘坐，禁无动机跳变（站起/躺下需承接）\n"
        "- 致命伤持续：被刺后所有镜头都需带「肩头暗红洇痕」（不只是伤镜）\n\n"
        "修复要点：\n"
        "1. ff/lf_desc 锚点：威胁源写朝向/目标、出镜角色重述服装色\n"
        "2. keyframes desc：补角色姿态/位置锚定\n"
        "3. 保持原文锚定（narration_segment 逐字来自原文）、服装色、致命伤连续性不变\n"
        "4. 镜头衔接/动作重叠（跨镜）：看 INPUT 1 中该镜的 ff_desc / lf_desc"
        "——相邻镜头同地点时在结尾补衔接词（自然过渡/淡入淡出等），后一镜"
        "开头承接前一镜结尾的动作，禁止无承接硬切\n"
        "5. 景别跳跃（无夹心的真跳跃）：把后一镜的景别改为中间级（如全景→中景），"
        "同步改该镜 prompt 开头的景别词与 ff_desc 构图——禁止只改景别词不改"
        "构图（图视不一致），也禁止增删镜头\n"
        # 2026-12-07（第 2 章 `20261207T081801-14576` 第 1 轮实测）：`agent_plan`
        # 通道把 `REPAIR_SHOT_REPLACEMENTS` 的 json_schema 降级成 json_object，
        # 形状完全靠提示自述 ⇒ 模型只给了 `updates`、没给 `keyframe_additions`，
        # 4 个镜全判 `pair_shape_invalid`、整轮白费（`resolved=0`）。
        # 在提示**末尾**给一份可直接照抄的顶层骨架，把键名与嵌套层级写死。
        "\n**返回 JSON 顶层骨架（键名必须逐字一致，照此形状输出）**：\n"
        "{\"shot_replacements\":[{\"shot_id\":\"14\","
        "\"updates\":[{\"field_path\":\"ff_desc\",\"value\":\"…修改后的值…\"}],"
        "\"keyframe_additions\":[{\"frame\":{\"desc\":\"…该时段动作…\","
        "\"t_sec\":1.0,\"stage\":\"pre\"},"
        "\"layout\":[{\"name\":\"…\",\"pose\":\"…\",\"on_screen\":true}]}]}],"
        "\"hook_replacement\":null}\n"
        "骨架规则：\n"
        "① 顶层**只有** `shot_replacements` 与 `hook_replacement` 两个键，"
        "不要发明别的顶层键；两者都可为空数组/`null`。\n"
        "② 每个 shot 对象里 `shot_id` 必填（裸镜号），其余按键**按需给**："
        "`updates`（窄字段补丁）/ `keyframe_additions`（成对补帧）/ 同构整镜字段。\n"
        "③ **本条问题要求补帧时，`keyframe_additions` 必须给出至少一项**"
        "（只给 `updates` 修不掉缺帧）；不需要补帧时按 ⑤ 处理。\n"
        "④ `keyframe_additions` 每一项都要**同时**有 `frame` 与 `layout` 两半，"
        "缺任一半整条拒收。\n"
        "⑤ **本轮不需要补帧时，省略 `keyframe_additions` 或给空数组都行**，"
        "两者等价（代码按「没有帧要加」处理）；只有给**内容**时才校验成对形状。\n"
    )
    return _repair_turn


def build_fallback_prompt(base_prompt: str, parts: list, global_block: str,
                          top3_hint: str, retry_feedback: str, auth_guidance: str,
                          shots_by_id: dict, picked: dict,
                          allowed_by_target: dict) -> str:
    """单行回退 prompt（原 `prompt = prompt + (...)` 构造，逐字迁入）。

    08-21 mode 合并：单一 unified fallback（与 `build_repair_turn` 同源，
    压缩为单行 + 决策树/正反例/跨镜一致性）。
    """
    return base_prompt + (
        "\n\n# 定向修复\n"
        "以下是分镜问题清单。请**逐条**修复；每条问题只改**解决它所需的已授权字段**——"
        "**需要联动时一次改全**（如 kf 时序矛盾牵涉 kf 的 desc / stage / 布局条目）。"
        "优先返回被点名镜头的窄字段补丁 `updates`（路径和值）。格式："
        f"{_mra._repair_answer_example(shots_by_id, picked, allowed_by_target, compact=True)}\n"
        "上面是本次授权字段与当前值的 JSON 示例；只提交需要修改的授权路径。`updates` 可为路径到值的字典，或 field_path/value 列表；未提交的字段由代码保留。完整 shot 替换必须单独使用；`updates` 与 `keyframe_additions` **可以在同一目标上并用**（先落字段补丁，再装配新帧）。\n"
        f"{auth_guidance}"
        "hook 放 hook_replacement，普通镜头放 shot_replacements，两者都可为空；"
        "shot_id 用裸镜号（\"10\"，不是 \"shot_10\"）；"
        "每个被点名镜头恰好出现一次（重复/遗漏/多出则整批回滚）。"
        "未点名镜头绝不出现；镜头内**未被 warn 授权的字段逐字保留**"
        "（见 REPAIR FEEDBACK 的 allowed_fields）。"
        + _C6_CROSS_FIELD_REDLINE
        + _FRAME_COUPLING_REDLINE +
        f"{global_block}"
        + top3_hint +
        "**改顺原则（最高优先级）**：一条 warn 要按语义改到自洽——授权面内的相关字段"
        "（描述 / 关键帧 / 人物布局）可**协同改写**，不要机械地只改一处而留下矛盾；"
        "但**不得越出授权面**（未授权的台词/时长/plan_refs/其他镜一律不动）；"
        "禁止**无关**新增（动作/情绪/运镜/光位/转场/视角/装饰性方位）——"
        "但为修复被点名的问题**可以补必要动作**（如「motion_desc 缺跃船过程」就补该动作）；"
        "同镜多个关联问题要一次性让 motion_desc/KF/尾帧自洽，"
        "**视线方位（画左/画右/画上方/目光/凝望/仰望/俯视）** 是规则 22.5a 硬性要求——"
        "禁止砍/省略，但禁止写成无空间方位词；"
        "禁止未经授权改景别/时长；台词/剧情/narration_segment 文本保持原样；禁止增删镜头、改 shot.index；"
        "**lf_desc 至少 40 字**，含本镜所有出镜角色完整静态布局——过短会产生内部矛盾。\n"
        "**关键字段保留白名单（最高优先级）**：致命伤 anchor（心口/洇痕/暗红/中刀/中剑/伤口/血痕 等）"
        "+ 服装色（每个出镜角色，取自角色库）+ 角色当前状态（坐/站/仰卧/跪坐/持物 等）"
        "+ 锚点连贯子句（前镜 lf_desc 已锚定的姿态/位置/朝向，跨镜承接必须保留）"
        "+ color_tone（场景色调基底词）——即使不在 warn 列表中也**禁止删/改/移位**"
        "（C 模式实验教训：改服装色 warn 连带删掉致命伤 anchor）。\n"
        "**Mask 字段清单（本轮禁止修改）**：narration_segment / index / duration_sec /"
        " subtitle / variation_type / scene / location——结构性字段，改则破坏排序/时长/原文锚定。\n"
        "**若本轮确实要增删帧**（`keyframes` 在授权面内，只在问题要求补/删帧时才动它）："
        "允许增删帧，但 `frame_layouts.kfs` 必须同步增删（等长、序号对应）、"
        "t_sec 落在 (0, duration] 且按时间升序、新帧对应 motion_desc 未覆盖时段；"
        "**motion_desc 原有事件文本逐字保留、顺序不变**（只可追加，禁删改合并）；"
        "**已有帧默认逐字保留**，只在列表追加新帧（只挪时刻不改文案会让它落进"
        "别的时段 → 立刻多出一条窗口错配）；**仅当问题文案说「时间/内容错位」时**，"
        "才可同时改该帧的 t_sec + desc + 对应布局条目（改时刻必须与改文案成对）；"
        "缺帧优先用 `keyframe_additions` 成对形状（frame + layout 一起给，代码装配）。"
        "**新帧 desc 必须逐字嵌入该时段的动作短语**、且不要复述别的时段——"
        "新帧文案若更像相邻段，会被判窗口错配、整条回退。\n"
        "**同镜内 warn 改字段时必须保留同字段 anchor（最高优先级）**：改 ff_desc/lf_desc/prompt"
        " 的某条 warn 时，**禁止**顺手删该字段已有的 anchor 子句（致命伤/服装色/角色状态）。\n"
        "**修复决策树**（精简版）：缺服装色→追加；视线无方位→加画X/目光；致命伤缺→补洇痕；"
        "kf矛盾→改kf.desc（连带 stage/布局条目一起改）；景别跳→改中间级；光位模糊→具体光位。\n"
        "**3 组正反例（按例做）**：致命伤保护=追加5字不删anchor；视线方位=加方位词不砍原意；"
        "lf_desc完整性=追加不砍到<40字（防「已没入水下」+「举刀正对」矛盾）。\n"
        "**同角色跨镜一致性**：服装色/状态/kf顺序跨镜一致（角色甲素色轻袍不中途换色，致命伤持续到所有伤后镜）。"
        + retry_feedback
        + "\n".join(parts)
    )

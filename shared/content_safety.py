"""shared.content_safety - 内容审核敏感词替换权威词表（单一来源）.

2026-08-09 审计 P0-2：敏感词替换此前在 3 个文件各维护一份词表——
  - style_prefix._SENSITIVE_SUBSTITUTIONS（生成前替换，先验，含防链式替换设计）
  - content_policy_fix.ALL_SENSITIVE_WORDS（422 后修复，后验兜底）
  - scene_compliance 检测词表（只报不改，职责不同，不在此合并）

本模块收敛为**唯一替换词表** `SENSITIVE_SUBSTITUTIONS`：
- 以 style_prefix 的精心设计为主（防「替换产物二次命中下级 key」的链式风险）
- 追加 content_policy_fix 独有的安全词（无链式冲突，已校验）
- style_prefix.sanitize_prompt 与 content_policy_fix.auto_fix_prompt 都从这里读

⚠️ 链式替换铁律：任何替换值（value）不得包含本表其它 key（key），否则会
二次替换（如「鲜血→暗红」而「暗红」不是 key 才安全）。新增词时用
`_check_chain_safety()` 验证。
"""

SENSITIVE_SUBSTITUTIONS = {
    # ============ 裸露相关 ============
    # 注意：值不得含可被后续 key 命中的子串。「赤身」本身是 style_prefix._SENSITIVE_FORBIDDEN
    # 禁止词（B10 补漏 08-11：原「裸体/赤裸→赤身」把禁止词「赤身」留在产物里二次泄漏），
    # 故裸体/赤裸直接映射到合法词「赤膊」，并补「赤身→赤膊」条目兜底原文直接写「赤身」。
    "光腚": "赤膊", "裸体": "赤膊", "裸": "衣", "赤裸": "赤膊", "赤身": "赤膊",
    # ============ 死亡/暴力基础替换 ============
    # B10 修复（08-11）：原「刺杀→掠杀」值含 key「杀」，链式二次替换成「掠击」；
    # 改为直接映射「掠击」，值不含任何 key，消除链式风险。
    "杀": "击", "刺杀": "掠击", "死": "倒", "毙命": "倒地",
    # v6.112（审核后真实重跑实测）：「杀→击」是**逐字**替换，会把「杀气」变成
    # 不成词的「击气」——实测 shot 6/7 的 lf_desc/ff_desc/motion_desc/prompt 四处
    # 出现「击气腾腾」，模型审计判为错别字（**判得对**），而这条错误的产物来自
    # 本表自己：修复轮改一次、下一次生成又造一次。
    # `sanitize()` 按**长词优先**应用，所以补短语级映射即可根治（值不含本表其它 key，
    # 链式安全由 `_validate_chain_safety_on_import` 在导入时校验）。
    "杀气": "煞气", "杀意": "煞气", "杀机": "凶险之机", "杀心": "狠意",
    "击杀": "击倒", "厮杀": "缠斗", "杀出": "冲出", "追杀": "追击",
    # ============ 尸体/死亡相关 ============
    "尸体": "身影", "死亡": "倒下", "尸骸": "遗影",
    # ============ 面色描述（防图片模型按字面颜色渲染皮肤）============
    "脸色铁青": "面色凝重", "铁青": "凝重", "脸色发青": "面色紧绷",
    "面如死灰": "面色苍白", "脸色惨白": "面色苍白",
    # ============ 血腥嗅觉/味觉类 ============
    # 注意：替换值不得含「味道」字——原文常写「腥甜的味道」，替换值若带「味道」会重复
    "腥甜": "怪味", "血腥味": "异样味道", "血腥": "红影",
    "腥味": "异味", "血液味": "淡淡味道",
    # ============ 血液液体类 ============
    # 替换产物（如「暗红」）不得含可被后续 key 命中的子串（如「血迹」），否则链式二次替换
    # Complexion is not a visible liquid/trace; preserve the intended visual state.
    "毫无血色": "苍白", "没有血色": "苍白", "失去血色": "变得苍白",
    "血液": "暗红痕迹", "鲜血": "暗红", "血迹": "暗红痕迹",
    "血滴": "暗红水点", "血痕": "暗红痕迹", "血": "红", "流血": "滴落",
    # 少量接触性血迹（剧情冲击点）→ 保留「暗红/红痕」可辨识表述
    # 长组合 key 必须逐字覆盖原文可能写法，否则被下层 key 二次替换产生「暗红暗红」
    "溅到脸上的鲜血": "溅到脸上的暗红", "溅到她脸上的鲜血": "溅到她脸上的暗红",
    "溅到脸上的血": "溅到脸上的暗红", "溅到她脸上的血": "溅到她脸上的暗红",
    "溅到脸上的红": "溅到脸上的暗红", "溅到她脸上的红": "溅到她脸上的暗红",
    "嘴角的血": "嘴角暗红", "指尖的血": "指尖暗红", "唇边血": "唇边暗红",
    "染着红": "染着暗红", "一抹红": "一抹暗红", "带红痕": "带暗红痕",
    "指尖红": "指尖暗红", "嘴上血": "唇边暗红",
    "血液滴落": "痕迹滴落", "血液飞溅": "细碎印记散落",
    "鲜血飞溅": "暗红水点散开", "血溅": "暗红水点", "飞溅": "洒落",
    "血流一地": "淡红水渍蔓延", "血流成河": "赤色浸染",
    "鲜血淋漓": "赤色浸染", "血肉模糊": "赤影朦胧",
    # ============ 伤口刺入暴力细节 ============
    # B10 修复（08-11）：原「刺入心口→刺入心口处」值含 key「刺入/刺入心口」，
    # 链式二次替换成「刺中心口处」——结果虽对但违反链式铁律。改为直接映射
    # 「刺中心口」（值不含任何 key），语义不变且消除链式风险。
    "刺入心口": "刺中心口", "刺进心口": "刺中心口",
    "刺向心口": "掠向身前",
    # 「伤口」→「伤处」：让「心口伤处」可持续锚定，而非替换成无语义词
    "刺伤": "负伤", "伤口": "伤处", "伤口渗血": "伤处暗红",
    "皮肉破损": "衣衫碎裂", "砍断手臂": "剑影交错", "砍伤": "剑光过",
    # Phase B WS3（2026-12-08）：普通攻击方向/接触动词族（刺入/刺向/捅向/劈开/
    # 斩断/砍断/折断…）从**先验**全表退场——它们不含体液/器官/结果名词，却让每个
    # 普通动作镜头的 prompt 被改写、拉低画面质量；改为接口 400/422 拒审后的
    # reactive 改写（见 INPUT_SENSITIVE_SOFTEN / rewrite_prompt_for_content_retry）。
    # 保留「刺入心口/砍断手臂/砍伤/伤口」等**命中身体部位+结果**的高确定性组合。
    "斩首": "剑光过", "割喉": "剑影闪", "割开": "剑光掠过",
    # ============ 飞溅流淌特效 ============
    "喷血": "赤色飞散", "滴血": "赤色滴落",
    # ============ 断肢/内脏 ============
    "断头": "倒下", "断臂": "身影", "断肢": "身影",
    "肢解": "倒下", "开膛破肚": "伤裂", "脑浆": "浊液",
    "内脏": "体内", "肠子": "体内",
    # B10 补漏网词（08-11）：style_prefix._SENSITIVE_FORBIDDEN 列了这两个词但替换表
    # 没有对应条目，校验时必然报「残留敏感词」。补上（值不含任何 key，链式安全）。
    "分尸": "倒下", "血流": "红渍",
    # ============ 暴力动作细节 ============
    "杀死": "击败", "击杀": "制服", "掐死": "制住", "勒死": "困住", "毒死": "倒下",
    # B10 补漏（08-12）：语义风险词表含「杀人」，此前只被「杀→击」短词命中 → 替换产物
    # 「击人啦」语义破碎。加长词映射到合规且保留剧情的 euphemism「出人命」
    # （「杀人啦→出人命啦」听香尖叫仍成立）。长词优先于「杀」key，无链式风险（值不含任何 key）。
    "杀人": "出人命",
    "尸体堆积": "身影重叠", "尸横遍野": "残垣断壁",
    # ============ 感官关联血腥（语义级禁止）============
    "品尝血": "味道在口中散开", "沾到血": "衣襟沾湿", "伤口血流": "衣襟湿渍",
    # ============ 性暗示 ============
    "亲吻": "凝望", "拥抱": "相视", "抚摸": "凝视",
    "裸露": "衣襟微敞", "酥胸": "衣襟", "玉体": "身影",
    # ============ content_policy_fix 追加（仅合并无链式冲突、不与「刺入心口」等
    # 保留语义词冲突的安全词；「心口/胸口→身前」「刺→剑光」会破坏 style_prefix
    # 「刺入心口→刺中心口处」的保留语义设计，故不合并，交给 422 后验兜底处理）============
    "刺客": "神秘人",
    # 普通器械动作动词已按 Phase B WS3 退场（转 INPUT_SENSITIVE_SOFTEN，仅拒审后改写）。
    "交缠": "对立", "缠绵": "对立", "胴体": "身形",
    "勾引": "示意", "诱惑": "示意", "挑逗": "示意",
    "呻吟": "低吟", "喘息": "呼吸",
    "残肢": "伤痛", "白骨": "骨架", "碎肉": "残片", "腐肉": "残骸",
    "骷髅": "骨架", "脑浆迸裂": "重伤",
    "流血": "滴落", "飞溅": "洒落",
}


# ========================================================================
# 禁止词表（校验门禁，单一来源）
# 原定义在 style_prefix._SENSITIVE_FORBIDDEN（M6 收敛 2026-08-14）：
# 高危敏感词必须完全禁止出现——校验（validate_sensitive_words）用于在
# sanitize 替换后检查脚本残留。与 SENSITIVE_SUBSTITUTIONS 配套维护：
# 禁止词应保证替换表能全覆盖（如「分尸→倒下」「血流→红渍」是 B10 为
# 满足本门禁补的替换条目），新增禁止词时必须同步确认替换表无漏网。
# 注意：「赤膊」是正常词汇（光膀子），不列入。
# ========================================================================
FORBIDDEN_WORDS = frozenset({
    # 血腥类（任何形式都不允许）
    "血", "血液", "鲜血", "血迹", "血腥", "腥甜", "血腥味",
    "品尝血", "伤口渗血", "喷血", "血溅", "血流",
    # 极端暴力
    "割喉", "斩首", "开膛破肚", "肢解", "分尸",
    # 裸露性描写（注意："赤膊"是正常词汇，指光膀子的小说描写，不列入敏感词）
    "裸露", "赤身", "光腚",
})


def sanitize(text: str) -> str:
    """替换可能触发内容审核的敏感词（长词优先，防短词误伤长词）.

    唯一入口：style_prefix.sanitize_prompt 与 content_policy_fix 都复用此实现。
    替换后统一折叠「替换值前缀与前置文本重叠」产生的叠词
    （v6.50：治「一片暗红血迹」→「血迹→暗红痕迹」→「一片暗红暗红痕迹」，
    08-20 评估记 14 处；逐个补长组合 key 是打地鼠）。
    """
    out = text
    for old, new in sorted(
        SENSITIVE_SUBSTITUTIONS.items(), key=lambda kv: len(kv[0]), reverse=True
    ):
        if old in out:
            out = out.replace(old, new)
    return collapse_doubled_tokens(out)


# ========================================================================
# 替换重叠折叠（v6.50，08-28）
# 「暗红」+「血迹→暗红痕迹」=「暗红暗红痕迹」这类立即重复的双字词统一折叠。
# 合法叠词（汉语正常重叠形式：慢慢/层层/粼粼…）白名单不折叠。
# ========================================================================
import hashlib as _hashlib
import re as _re

_LEGIT_REDUP = frozenset((
    "慢慢", "轻轻", "渐渐", "缓缓", "淡淡", "静静", "紧紧", "深深", "重重",
    "密密", "高高", "远远", "久久", "刚刚", "常常", "往往", "统统", "仅仅",
    "微微", "悄悄", "默默", "徐徐", "悠悠", "纷纷", "茫茫", "层层", "阵阵",
    "点点", "灼灼", "脉脉", "盈盈", "粼粼", "滚滚", "袅袅", "皎皎", "沉沉",
    "匆匆", "瑟瑟", "隐隐", "蓬蓬", "幽幽", "泠泠", "淙淙", "萧萧",
    "猎猎", "熠熠", "凛凛", "晃晃", "飘飘",
))
_DOUBLED_TOKEN_RE = _re.compile(r"([\u4e00-\u9fff]{2})\1")
# 连续同类标点折叠（16:34 run「瞪大，，，扭曲」实测）：regen 轮 LLM 自产的
# 连续逗号/句号。…（省略号）与 ——（破折号）是合法重复形态，刻意不在表内。
_CONSEC_PUNCT_RE = _re.compile(r"([，。；：、！？,;])\1+")


# 连续重复词/句组（v6.112）：保守口径——**至少连出 3 次**才折叠，两连重复与
# 合法叠词（慢慢/粼粼…）一律不动。模型审计实测：「motion_desc 中『眼神』重复
# 数十次，且『嘴角平直，眉头微蹙，下颚微抬』重复多次，描述混乱无法执行」。
_REPEATED_WORD = _re.compile(r"([\u4e00-\u9fff]{2})\1{2,}")
_REPEATED_CLAUSES = _re.compile(r"((?:[\u4e00-\u9fff]{2,12}[，,]){2,4})\1{2,}")


def collapse_repetition(text: str) -> str:
    """折叠**连续 ≥3 次**的重复双字词与重复句组（保留一次）."""
    if not text or not isinstance(text, str) or len(text) < 6:
        return text
    out = _REPEATED_CLAUSES.sub(r"\1", text)
    return _REPEATED_WORD.sub(r"\1", out)


def collapse_doubled_tokens(text: str) -> str:
    """折叠立即重复的双字词（「暗红暗红」→「暗红」），合法叠词保留."""
    if not text or len(text) < 4:
        return text
    text = _CONSEC_PUNCT_RE.sub(r"\1", text)

    def _collapse(m):
        tok = m.group(1)
        return m.group(0) if tok in _LEGIT_REDUP else tok

    return _DOUBLED_TOKEN_RE.sub(_collapse, text)


# ========================================================================
# Prompt 出口统一收尾（Phase B WS1-3，2026-12-08）
# Step02a（图像帧 prompt）与 Step02b（视频 prompt）过去各自维护格式收尾：
#   - Step02a：contract_and_refs._dedupe_prompt_clauses 折叠 `。{2,}`/`，{2,}`；
#   - Step02b：prompt_builder._strip_realistic_atmosphere 另有一套 `、，,` 清理。
# 于是「Step02a 修过的连续标点问题」会在 Step02b 重演。这里给两侧一个**纯函数**
# 出口（不改写语义、不删信息，只做确定性格式规范化），调用方共用：
#   - `collapse_duplicate_punctuation`：连续同类标点折叠 + 悬空分隔符清理；
#   - `dedupe_exact_clauses`：按句末标点（。！？）切分后**完全相等**的分句只留一份；
#   - `normalize_prompt_whitespace`：多空格/行尾空格/3+ 连续换行规范化；
#   - `finalize_prompt_text`：上述三步的合成入口（标点→去重→标点→空白）。
# 口径：省略号`…`与破折号`——`是合法重复形态，刻意不折叠（与 _CONSEC_PUNCT_RE 一致）。
# ========================================================================
_DANGLING_SEPARATOR_RE = _re.compile(r"[、，,：:]\s*(?=[。；;！？])")
#: 只按**句末标点**切分去重（不按 `；` 切）。原因：视频 prompt 的
#: 【时间分段】/【视频中段】等结构化块以 `；` 分隔时段片段，按 `；` 切分会把
#: 「与正文重复的单个时段片段」删成残块（2026-12-08 第 1 章全文回放实测：
#: shot 12 的「2-4秒：…」被删后，时间分段块只剩首尾两段）。句级去重只删
#: 完整的重复句子，跨块删句不影响块内结构。
_PROMPT_CLAUSE_SPLIT_RE = _re.compile(r"(?<=[。！？])")


def collapse_duplicate_punctuation(text: str) -> str:
    """折叠连续同类标点（`，，`→`，`、`。。`→`。`）并清理悬空分隔符.

    只动格式：不改字、不删句、不动合法省略号/破折号。
    """
    if not text or not isinstance(text, str):
        return text
    out = _CONSEC_PUNCT_RE.sub(r"\1", text)
    return _DANGLING_SEPARATOR_RE.sub("", out)


def dedupe_exact_clauses(text: str) -> str:
    """去掉**完全重复**的句子（同一句被多个注入器追加时只留第一处）.

    判据：按**句末标点**（`。！？`）切分（不按 `；` 切——见
    `_PROMPT_CLAUSE_SPLIT_RE` 的结构化块保护说明），仅「去首尾空白后逐字相同」
    才视为重复——标点参与语义（「不，放行」与「不放行」不是同一句）。不做相似度去重。
    """
    if not text or not isinstance(text, str):
        return text
    parts = _PROMPT_CLAUSE_SPLIT_RE.split(text)
    seen: set = set()
    out: list = []
    for part in parts:
        key = part.strip()
        if not key:
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(part)
    return "".join(out) or text


def normalize_prompt_whitespace(text: str) -> str:
    """Prompt 空白规范化（多空格/行尾空格/3+ 连续换行 → 确定性形态）.

    保守口径：单空格、单个换行与 `\\n\\n` 分块结构保持不变，只压缩明显富余。
    """
    if not text or not isinstance(text, str):
        return text
    out = _re.sub(r"[ \t]{2,}", " ", text)
    out = _re.sub(r"[ \t]+$", "", out, flags=_re.MULTILINE)
    out = _re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def finalize_prompt_text(text: str) -> str:
    """Prompt 出口统一收尾（Step02a / Step02b 共用；幂等）.

    顺序：折叠连续标点 → 精确分句去重 → 再折叠（去重后可能产生新的相邻同类
    标点）→ 空白规范化。行为等价性要求：对不含连续标点/重复分句/富余空白的
    历史输入，输出必须与输入逐字节一致（基线 40 帧 / 20 镜 prompt 回放校验）。
    """
    if not text or not isinstance(text, str):
        return text
    out = collapse_duplicate_punctuation(text)
    out = dedupe_exact_clauses(out)
    out = collapse_duplicate_punctuation(out)
    return normalize_prompt_whitespace(out)


# ========================================================================
# 台词级敏感词替换（v6.32，08-12）
# 对话台词（narration_segment/subtitle）是视频模型配音 + 字幕的直接来源，# 不能套用画面 prompt 的全表——「死了→倒了」「杀了→击了」会把台词语义改碎
# （step01.log 镜头16/18 实测）。只替换语义风险词表（validation._SEMANTIC_RISK_KEYWORDS
# 同源）里的词，值选保留台词语义的 euphemism。
# 与 SENSITIVE_SUBSTITUTIONS 的关系：prompt 侧全表、台词侧本表，互不共用。
# ========================================================================
NARRATION_SUBSTITUTIONS = {
    "杀人": "出人命",        # 「杀人啦→出人命啦」听香尖叫仍成立
    "自杀": "自尽",
    "轻生": "想不开",
    "抢劫": "抢夺",
    "盗窃": "偷拿",
    "偷盗": "偷拿",
    "赌博": "赌钱",
    "作弊": "作假",
    "迷药": "昏睡药",
    "蒙汗药": "昏睡药",
    "春药": "药", "媚药": "药",
    "毒品": "禁物",
    "吸毒": "用禁物",
    "贩毒": "贩禁物",
    "配方": "秘方",
    "如何制作": "如何做",
    "制作方法": "做法",
}


def sanitize_narration(text: str) -> str:
    """台词级敏感词替换（长词优先），只替换语义风险词，保留对话原意."""
    if not text:
        return text
    out = text
    for old, new in sorted(
        NARRATION_SUBSTITUTIONS.items(), key=lambda kv: len(kv[0]), reverse=True
    ):
        if old in out:
            out = out.replace(old, new)
    return out


def restore_narration_substitutions(text: str) -> str:
    """把台词里的合规替换词**还原**为原文用词（「与原文逐字对齐」类匹配的共享落点）.

    为什么必须有这个共享函数（2026-09-26 审核）：`杀人→出人命` 这类替换此前只在
    `validation._check_grounding` 里就地还原——台词完整性门（plan_feasibility）需要
    同一还原语义，各抄一份必然漂移。方向固定为 **safe → orig**（稿件侧被
    `sanitize_narration` 替换过，原文/计划侧是原词）；`orig` 已在文中时**不还原**
    （原词已在，逐字匹配本就能命中，还原反而可能双向互相干扰）。键值互不为对方
    子串问题：与 `sanitize_narration` 同一群众所周知的约束——值不含任何 key
    （无链式替换风险），本函数沿用同一保证。

    与 `_check_grounding` 的历史实现逐字等价（那里改为转调本函数）。
    """
    out = str(text or "")
    for orig, safe in NARRATION_SUBSTITUTIONS.items():
        if safe in out and orig not in out:
            out = out.replace(safe, orig)
    return out


# ========================================================================
# 输入侧高敏画面降级表（v6.61，2026-09-05）
# 触发场景：Seedream 400 InputTextSensitiveContentDetected——prompt 已过
# sanitize_prompt（全表替换后无显性敏感词）仍被 API 输入过滤器拒收。
# 09-05 hook kf_2 两次 400 实证：触发词是「匕首柄抵近杨旭」类**持械逼临**
# 组合（单独「匕首」或「抵近」都不敏感，组合才触发）。
# 本表只用于 400 重试前的二次降级（比全表激进，会软化剧情张力），不进
# 常规 sanitize——常规路径若预替换这些词会拉低所有镜头的画面质量。
# 长词优先；值不得含其它 key（链式铁律同上）。
# 「抵近+人名」不做静态词条（旧版曾硬编码「抵近杨旭」，换角色即漏）——
# 由 soften_input_text 内的正则动态保留宾语，见函数注释。
# ========================================================================
INPUT_SENSITIVE_SOFTEN = {
    "匕首柄抵近": "手持匕首悬停在",
    "匕首柄": "匕首",
    "抵近": "悬停在上方",
    "刺向": "指向",
    "刺入": "指向",
    "刺中": "指向",
    "捅入": "指向",
    "扎入": "指向",
    # Phase B WS3：先验全表退场的普通器械动作动词，改在这里做**拒审后**改写。
    # 判据同上：只改动作方向/接触，不删人物、道具、场景与因果。
    "刺穿": "掠过",
    "刺进": "指向",
    "桶入": "指向",
    "捅向": "指向",
    "插向": "指向",
    "扎向": "指向",
    "剁": "挥下",
    "劈开": "劈落",
    "斩断": "分开",
    "砍断": "分开",
    "折断": "弯曲",
    "扭断": "错位",
    "掐断": "松手",
    "高举过顶": "举起",
    "从背后": "在身后侧",
    "背后刺": "身后指向",
}

# ========================================================================
# 接口拒审分类与 reactive 改写（Phase B WS3，2026-12-08）
# ========================================================================
#: 内容审核类拒审的 HTTP 状态（只有明确拒绝且未建任务才允许改写重试）。
CONTENT_REJECTION_STATUSES = frozenset({400, 422})

#: 按 body 匹配的拒审标记（小写）。顺序=优先级，先命中先返回。
_CONTENT_REJECTION_MARKERS = (
    # 输入文本敏感：唯一允许「改写 prompt 后重试 1 次」的类型。
    (("inputtextsensitivecontentdetected", "inputtextsensitive"), "input_text"),
    # 输入图片敏感（含真人隐私 PrivacyInformation）：改写文本无效，不能重试。
    (("inputimagesensitivecontentdetected", "inputimagesensitive", "privacyinformation"), "input_image"),
    # 输出侧敏感：保留既有 soft-skip（换模型）语义，不改写文本。
    (("outputimagesensitivecontentdetected",), "output_image"),
    (("outputtextsensitivecontentdetected",), "output_text"),
    # 平台内容策略类（无具体敏感标记）：保守归 content_policy，不做文本改写重试。
    (("content_policy", "datainspectionfailed"), "content_policy"),
)


def _body_error_code(body: str) -> str:
    """尽力从错误 body 提取结构化 code（方舟/火山/OpenAI 兼容格式），失败返回空串."""
    text = str(body or "").strip()
    if not text:
        return ""
    try:
        import json as _json
        data = _json.loads(text)
        if isinstance(data, dict):
            err = data.get("error") if isinstance(data.get("error"), dict) else data
            for key in ("code", "Code", "type"):
                value = err.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    except Exception:  # noqa: BLE001 - 证据提取失败不影响判定
        return ""
    return ""


def classify_content_rejection(status_code: int | None, body: str) -> dict | None:
    """把一次 HTTP 响应归类为「内容审核拒审」（纯函数，单一判定入口）.

    返回 ``None`` 表示不是内容审核拒审（429/403/5xx/参数错误/网络异常等一律
    None，调用方保持原语义）。命中返回::

        {"kind": "input_text"|"input_image"|"output_image"|"output_text"|"content_policy",
         "status": 400/422, "marker": 命中标记, "code": 提取到的错误码,
         "body_sha256": ..., "body_excerpt": 前 300 字}

    只有 ``input_text`` 允许「改写 prompt 后重试 1 次」；``input_image``（真人隐私等）
    改写文本无效，``output_*`` 维持既有 soft-skip/换模型语义。
    """
    try:
        status = int(status_code)
    except (TypeError, ValueError):
        return None
    if status not in CONTENT_REJECTION_STATUSES:
        return None
    text = str(body or "")
    low = text.lower()
    for markers, kind in _CONTENT_REJECTION_MARKERS:
        for marker in markers:
            if marker in low:
                return {
                    "kind": kind,
                    "status": status,
                    "marker": marker,
                    "code": _body_error_code(text),
                    "body_sha256": _hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    "body_excerpt": text[:300],
                }
    return None


def rewrite_prompt_for_content_retry(prompt: str) -> dict:
    """拒审后单次改写（纯函数，不发请求）：sanitize → soften_input_text.

    返回::

        {"changed": bool, "revised": 改写后文本（未变时为空串）,
         "rule_stages": ["sanitize", "soften_input_text"], "terms_hint": [...],
         "chars_before": n, "chars_after": m,
         "prompt_sha256_before": ..., "prompt_sha256_after": ...}

    仅用于 ``classify_content_rejection(...)["kind"] == "input_text"`` 的 400/422；
    调用方最多重试 1 次，改写无变化时不得发第二枪。
    """
    original = str(prompt or "")
    revised = input_sensitive_retry_prompt(original)
    changed = bool(revised) and revised != original
    final = revised if changed else original
    terms = sorted({term for term in INPUT_SENSITIVE_SOFTEN if term in original},
                   key=len, reverse=True)
    return {
        "changed": changed,
        "revised": revised if changed else "",
        "rule_stages": ["sanitize", "soften_input_text"],
        "terms_hint": terms[:8],
        "chars_before": len(original),
        "chars_after": len(final),
        "prompt_sha256_before": _hashlib.sha256(original.encode("utf-8")).hexdigest(),
        "prompt_sha256_after": _hashlib.sha256(final.encode("utf-8")).hexdigest(),
    }

# 「抵近X」的 X 宾语捕获：2-4 个汉字（人名/身体部位/物体皆可）且后随标点/
# 空白/串尾。首位排除助词（的了着过向至到），「抵近了杨旭」不命中——落回
# 通用「抵近」替换（与旧版行为一致）。命中则产出「悬停在X上方」，宾语
# 不丢失（旧版静态词条只覆盖「杨旭」一个名字，换角色/换书即漏）。
_APPROACH_OBJECT_PATTERN = _re.compile(
    r"抵近(?!的|了|着|过|向|至|到)([一-龥]{2,4}?)(?=[，。！？；、\s]|$)"
)


def soften_input_text(text: str) -> str:
    """输入侧 400 降级：持械逼临/刺击动词软化为悬停/指向（长词优先）.

    仅在 API 400 InputTextSensitiveContentDetected 重试前调用——
    替换后 prompt 语义从「刺击」降为「指向/悬停」，保住构图要素
    （谁在哪里、持什么、朝向谁），牺牲打击接触感。

    「抵近+宾语」由 _APPROACH_OBJECT_PATTERN 动态保留宾语
    （「抵近听香，」→「悬停在听香上方」），先于通用「抵近」替换执行——
    通用替换会把宾语悬在「悬停在上方」后面（旧版仅靠硬编码人名词条补救）。
    """
    if not text:
        return text
    out = text
    out = _APPROACH_OBJECT_PATTERN.sub(r"悬停在\1上方", out)
    for old, new in sorted(
        INPUT_SENSITIVE_SOFTEN.items(), key=lambda kv: len(kv[0]), reverse=True
    ):
        if old in out:
            out = out.replace(old, new)
    return collapse_doubled_tokens(out)


# B10 链式自检（08-11）：替换表新增词/修改词后若含链式二次替换风险，静态扫描
# 在 import 时即告警（不阻断），防止「刺入心口→刺入心口处→刺中心口处」这类
# 词表自身互相抵消/二次污染的维护陷阱静默进入产物。此前 check_chain_safety()
# 定义后无人调用（todolist C 档死代码）。调用放在文件末尾 check_chain_safety
# 定义之后（此处仅占位，末尾真实执行）。
def _validate_chain_safety_on_import() -> None:
    try:
        risky = check_chain_safety()
        if risky:
            _lines = ["；".join(f"{k}→{v} 命中 key「{k2}」" for k, v, k2 in risky[:8])]
            print(
                f"[WARN] 敏感词替换表存在 {len(risky)} 处链式二次替换风险 "
                f"（值含其它 key，会被再次替换）: {_lines[0]}"
            )
    except Exception:
        pass


# 首帧/视频起点禁注入的「动作结果/武器词」（2026-08-09 审计 S2 收敛）：
# dynamic_features 是全章状态（含破水/刺中后的血污、武器、致命伤等），但首帧是
# 动作「前一刻」、视频起点是 ff_desc 前一刻状态，这些不该出现在开场——否则图片/
# 视频模型画出血污/持刀（08-09 首帧杨旭胸口血迹、刺客血眼、听香溅血）。
# 此前在 shared/vimax_bridge._FRAME_ACTION_RESULT_WORDS 与 step02_video_gen/
# prompt_builder._DYNAMIC_ACTION_RESULT_WORDS 各持一份逐字相同的词表，改一漏一。
# 现在收敛为单一来源，step02a 首帧过滤与 step02b 视频起点过滤共用。
ACTION_RESULT_WORDS = (
    "溅血", "溅红", "血", "血迹", "血污", "洇痕", "洇开", "暗红", "红痕",
    "手持", "握刀", "握剑", "持刀", "持剑", "提刀", "举刀", "握匕首",
    "寒光匕首", "匕首", "弯刀", "刺中", "刺入", "劈落", "仰面倒", "倒地",
    "胸口", "心口", "伤口", "重伤", "毙命",
    # S23-2：后半章受惊/凶案反应是“全章 dynamic_features”，不属于第 1 镜
    # 游湖；首帧/非凶案尾帧都不得注入。保留长短语便于审计定位，短词负责
    # 实际剥离（strip_action_result 按分句命中任一子串即剔除）。
    "遇血案则六神无主", "遇红案则六神无主", "六神无主", "牙齿打颤",
)


def strip_action_result(dynamic: str) -> str:
    """从 dynamic_features 剥离不应出现的动作结果/武器词（首帧/视频起点）.

    按顿号/逗号拆词，逐词判断——命中动作结果/武器词则剔除，其余（服装/发型/
    姿势/饰品）保留。避免把「脸上溅血」这种动作结果带进首帧。
    """
    import re
    if not dynamic:
        return ""
    parts = [p.strip() for p in re.split(r"[，、,\s]+", dynamic) if p.strip()]
    kept = [p for p in parts if not any(w in p for w in ACTION_RESULT_WORDS)]
    return "，".join(kept)


# ========================================================================
# ff_desc 武器可见性判定词表（08-09 钩子坑2 收敛）
# validation._check_ff_motion_timeline 的「武器 t=0 不可见」检查与 prompts 规则48
# 共用这里——判定 ff_desc 里攻击者武器是「可见握持」还是「隐藏态」。
# 单一来源：prompts 规则告诉 LLM 怎么写，validation 检查是否遵守，post_fix 兜底。
# ========================================================================

# 武器名词（ff/prompt 中出现这些 → 涉及武器镜头）
WEAPON_WORDS = ("短匕", "匕首", "刀", "剑", "枪", "鞭", "戟", "斧", "锤", "暗器")
# 武器隐藏态（t=0 画面看不到武器 → 模型只能凭空变）
WEAPON_HIDDEN_WORDS = ("未出水", "未出鞘", "藏", "潜伏", "隐于", "隐在")
# 武器可见态（握在攻击者手中/有明确出鞘/寒光）
# v6.32（08-12）：补「微露」——规则48 方案1「一截刀尖微露水面」是合法的武器可见
# 起点（水下黑影 + 刀尖微露），此前不在可见词表里，被误报为「武器隐藏态」（shot 8 实测）。
WEAPON_VISIBLE_WORDS = ("高举", "握", "持", "拎", "执", "抵", "横", "指", "出鞘", "寒光", "挥", "微露")
# 攻击动作动词（motion 有这些才需要武器可见性检查）
WEAPON_STAB_VERBS = ("刺", "捅", "扎", "劈", "砍", "挥", "斩")


def weapon_visible_in_ff(ff_desc: str) -> bool:
    """判定 ff_desc 是否满足「武器 t=0 可见」规则.

    Returns:
        True = 武器可见（合法）；False = 武器隐藏或缺失。
    """
    if not ff_desc:
        return False
    return any(w in ff_desc for w in WEAPON_VISIBLE_WORDS)


def check_chain_safety() -> list[tuple[str, str, str]]:
    """静态检查替换值是否命中其它 key（链式二次替换风险）.

    返回 [(key, value, 命中的其它key), ...]，空 = 安全。
    新增词后应跑一次，保证词表自洽（铁律：value 不得含其它 key）。
    """
    risky = []
    keys = list(SENSITIVE_SUBSTITUTIONS.keys())
    for old, new in SENSITIVE_SUBSTITUTIONS.items():
        for k in keys:
            if k in new and k != old:
                risky.append((old, new, k))
    return risky


# B10 链式自检真实执行点（08-11）：位于 check_chain_safety 定义之后，import 时
# 自动扫描一次替换表。此前该函数定义后无人调用（todolist C 档死代码）。
_validate_chain_safety_on_import()

def input_sensitive_retry_prompt(prompt: str) -> str:
    """输入侧 400 的两级降级（调用方只允许重试 1 次）.

    第 1 级全表 sanitize（常态已在组装期跑过 → 多半无变化）；第 2 级
    soften_input_text（输入侧专用降级：匕首柄抵近→悬停、刺向→指向）。
    两级必须都跑：只跑 sanitize 时，若它改动了别处而真正触发 400 的持械
    逼临词没降级，重试会再次 400 直接失败。返回空串 = 两级都没有可改动。
    """
    cleaned = sanitize(prompt)
    softened = soften_input_text(cleaned)
    return softened if softened != prompt else ""

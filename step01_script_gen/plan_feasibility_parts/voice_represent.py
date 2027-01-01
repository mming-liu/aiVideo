"""Step01 plan_feasibility 拆分件：台词可代表性：原文核验/合法切分/跨引号替换/台词完整性门。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations

import re

from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)
from shared.dialogue import (  # 说话人前缀判据的**唯一实现**（2026-12-07 下沉）
    _SPEAKER_PREFIX_FORBIDDEN_PUNCT as _dialogue_speaker_punct,
    is_speaker_prefix_head as _dialogue_is_speaker_head,
    split_speaker_prefix as _dialogue_split_speaker,
)


from .voice_carrier import (
    VOICE_KIND_DIALOGUE,
    VOICE_KIND_NARRATION,
    _ELLIPSIS_RE,
    plan_dialogue_lines,
    plan_voice_entries,
    voice_units
)

# ---------------------------------------------------------------------------
# 原文核验：选用的台词是不是**逐字**来自原文
# ---------------------------------------------------------------------------
def _source_norm(text) -> str:
    """原文核验归一化：省略号折叠 → 删标点 → 删空白.

    **顺序不可换**——先把 `…/……/..` 折叠成占位符 `§`（普通字符，不会被标点归一化删掉），
    再删标点，最后把 `§` 还原成单字符省略号。反过来的话 `…` 会在删标点阶段就没了
    （与 `validation._check_grounding` 08-17 修掉的那个 bug 同源，这里按同一顺序）。
    """
    from .pf_common import _PUNCT_CHARS  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    s = _ELLIPSIS_RE.sub("§", str(text or ""))
    for p in _PUNCT_CHARS:
        s = s.replace(p, "")
    # 2026-10-28（M07）：换行也必须归一。原文按字节读进来是 CRLF，而计划里的
    # adaptation.source 是 LF（或反之）——只删 `\n` 会把 `\r` 留下，同一句原文
    # 于是"逐字可查"变成"查不到"，改编块被判不可消费（实测：同一份 novel 用
    # `read_text()` 与 `decode("utf-8-sig")` 读入，两个 finalize 结果差 245 字）。
    return (s.replace("§", "…").replace(" ", "").replace("　", "")
            .replace("\r", "").replace("\n", ""))
def source_contains(novel_text: str, line: str) -> bool:
    """归一化后，这一句能否在原文里**整句**找到."""
    n = _source_norm(line)
    return bool(n) and n in _source_norm(novel_text)
def source_norm_note() -> str:
    """**原文核验归一化**的一句话说明——**从判据本身渲染**，不手写第二份口径.

    2026-10-11 复核 r12 的教训：修订请求里手写的那句写成"省略号不计"，而 `_source_norm`
    把省略号**折叠成一个 `…` 之后保留**下来、**照样参与比对**——提示承诺了判据不做的事。
    反方向同样危险（说"不计"而实际会拒，模型就去踩一个它以为不存在的坑）。

    这类"提示里再抄一份判据口径"与复核之十二那条"抄一份等价表达式"同源，改法也同一个：
    **口径由判据渲染**。标点集从 `_PUNCT_CHARS` 现取，省略号的处理照 `_source_norm`
    的实际顺序说——判据改了，这句话自己跟着变。
    """
    from .pf_common import _PUNCT_CHARS  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    return ("按本地 `source_contains` 归一化比对：省略号先折叠成一个 `…`"
            "（`…` / `……` / `..` 都算同一个，**折叠后仍参与比对，不可自行增删**），"
            "再删去这些标点：`%s`，最后删去空格、全角空格与换行；其余字符逐字比对。"
            % "".join(_PUNCT_CHARS))
def verify_dialogue_lines_indexed(lines, novel_text: str) -> tuple:
    """逐句核验选用台词并**保留原序号**；返回 `(kept, rejected)`.

    工作包 §2.2：D/N 身份由**生产者在遍历时**给出——`kept` 每项 `{"index": k,
    "line": s}`，`k` 是传入序列里 1 起的**原序号**（重复句子各占各的序号，
    不用 set / 首次文本匹配决定保留哪条）。`rejected` 与旧接口同形。
    以下为原判据说明：

    与 `validation._check_grounding` 的差别是**判据强度**：那边是"5 字滑窗命中"（旁白是
    改写过的叙述，不能要求整句逐字），这边是"整句包含"——选用台词按契约就是**逐字摘录**，
    整句找不到即视为幻觉台词。归一化规则同族（见 `_source_norm`），因此省略号/标点变体
    不会误伤。归一化后极短的台词命中会偏松，但代价极低（几个字），不做特殊分支。

    唯一一处宽容（与 `_check_grounding` 同源的理由）：**说话人前缀**（`张十三道：`）是
    生成层按规则0补的，不一定逐字来自原文——整句匹配不上时，再拿冒号后的台词体匹配一次。
    实测（2026-09-25，第 1 章）若不容忍前缀，真实稿件里带前缀的台词会**整批**被判"没有
    原文依据"，门会系统性误停。
    """
    novel_norm = _source_norm(novel_text)
    kept, rejected = [], []
    for _i, s in enumerate(lines, 1):
        _forms = [s]
        # v6.138（九审 P1-3）：只有**真正的说话人前缀**（短且无子句标点）才容忍
        # 非逐字——"且慢，我告诉你：你先走。"的冒号前段是台词正文，不得丢掉再核
        _pfx, _body = _split_speaker_prefix(s)
        if _body.strip() and _body != s:
            _forms.append(_body)
        if any(_source_norm(f) and _source_norm(f) in novel_norm for f in _forms):
            kept.append({"index": _i, "line": s})
        else:
            # 复核第 40 轮：**拒收条目也要有身份**——此前只有通过条目带原序号，
            # 下游只能靠文本回找位置（重复句子必然指错）。
            rejected.append({"index": _i, "line": s,
                             "reason": "原文中未逐字找到"
                             if _source_norm(s) else "归一化后为空（只有标点/空白）"})
    return kept, rejected
def verify_dialogue_lines(lines, novel_text: str) -> tuple:
    """兼容转发：`(kept, rejected)`，`kept` 是字符串清单（由带序号的版本渲染）."""
    _kept, rejected = verify_dialogue_lines_indexed(lines, novel_text)
    return [x["line"] for x in _kept], rejected
# ---------------------------------------------------------------------------
# 台词完整性硬门（2026-09-26，工作包 sunny-kindling-wilkinson）
#
# 为什么在候选层：`narration_segment` 是必保留内容（选材契约的锚），提交前修复
# 按设计禁止触碰（v6.94 绑定闸门）。选材台词一旦在生成/拆分层被拆镜截断，审计报
# `truncated_text` 后唯一正确修复就是改旁白 → 死锁（09-26 02:30 实损：
# `locked_changed` → 零改善 BLOCK）。所以完整性必须在候选层把关，而不是靠提交门
# 的审计"发现"。
# ---------------------------------------------------------------------------
# 句末标点：跨镜拼接的拆点必须落在句末——句中碎片正是审计 `truncated_text` 的
# 触发形态（09-26 实损：shot12 "…有些生意上的事情急需" 戛然而止）。
_SENT_END_CHARS = "。！？…；!?~"
_SENT_CLOSERS = "”’」』》〉）)]\"' 　"
#: 说话人前缀头部**不得**包含的标点（v6.138，九审 P1-3）：子句/句末标点出现在
#: 头部 ⇒ 冒号前是台词正文（"且慢，我告诉你"），不是说话人——说话人名不含这些标点。
#: 破折号/引号/括号不在此列（"张十三（低声）道："合法）。
#: 2026-12-07：判据本体下沉到 `shared.dialogue`（`timecode._estimate_duration` 要在
#: 下层剥离同一前缀，反向 import 会成环）；此处保留私有别名，`plan_feasibility`
#: 门面与既有调用方读取的仍是同一份规则，不是第二份实现。
_SPEAKER_PREFIX_FORBIDDEN_PUNCT = _dialogue_speaker_punct
_is_speaker_prefix_head = _dialogue_is_speaker_head
_split_speaker_prefix = _dialogue_split_speaker
def find_legal_split(text: str, cap: float | None = None, *,
                     prefix_allowance_chars: int = 0,
                     max_parts: int = 4, require_split: bool = False,
                     source_spans: bool = False) -> list | None:
    """**统一判据求解**（A+B 单源，2026-09-26 用户决策）：按**句末边界**把 text 切成
    ≤`max_parts` 段、每段估时 ≤ `cap`.

    合法切点的唯一定义（规划层可表示性检查、定向拆分器、台词完整性门三方共用）：
    **句末边界** = `_SENT_END_CHARS`（。！？…；）标点串**之后**——连续标点串
    （如 `……`）只在串尾切，不在串中间切（六审 P2）。逗号/顿号切点与等字长兜底
    **一律非法**——句中碎片正是终稿台词门 `cross_shot_split` 判破损、审计报
    "同一句被截成两半"的形态（09-26 三次实跑复现"拆分成功、终稿失败"的直接机制）。

    求解 = **完整动态规划**（六审 P1-3）：本判据直接驱动规划重选与显式停止，
    误报"不可表示"的代价是错误的内容取舍——切点多时不截窗，精确求「最少段数、
    同段数内最长段最短」的解（六审 P2：两段已合法时不选三段）。

    Args:
        text: 台词/旁白原文，可带头部说话人前缀（前缀保留在每段开头）。
        cap: 单镜上限秒数；None 取 `active_shot_cap()`（模型能力注册表）。
        prefix_allowance_chars: 规划层台词还没有说话人前缀，按「每段将补这么长
            前缀」保守估时（生成层规则0前缀 "张十三道：" ≈5 字）。拆分器传 0
            （text 自带真实前缀）。
        source_spans: 返回原文左闭右开区间，仅首段含原始前缀，不重复插入说话人。
        max_parts: 段数上限（拆分器与 SPLIT_SHOT_SCHEMA 同为 4）。
        require_split: 显式拆拍时，即使整条装得下也求至少两段的合法解。

    Returns:
        切段列表（各段含前缀），或 None——**text 整体已 ≤ cap（无需切）或不存在
        合法切法**。调用方（拆分器）拿到 None 必须在**调用拆分模型之前**停下，
        不得退回非法切点。
    """
    if cap is None:
        cap = active_shot_cap()
    cap = float(cap)
    text = str(text or "")
    if not text.strip():
        return None
    prefix, body = _split_speaker_prefix(text)
    _pad = "张" * max(0, int(prefix_allowance_chars))

    def _est(part: str) -> float:
        return _estimate_duration(prefix + _pad + part)

    if not require_split and _est(body) <= cap + 0.01:
        return None  # 整条装得下：无切分需求
    import math
    need = _est(body)
    min_parts = max(2, int(math.ceil(need / cap - 1e-9)))
    if min_parts > max_parts:
        return None
    # 合法切点：句末标点**串**之后（串内位置不切；末尾位置不算切点）。
    # v6.138（九审边界项）：句末串后紧随的**收尾符**（闭引号/括号/空白）一并由
    # 前段消费——否则切点落在 `！` 与 `”` 之间，下一镜以孤立的闭引号开头。
    bounds = []
    _L = len(body)
    for i, ch in enumerate(body):
        if ch not in _SENT_END_CHARS or i + 1 >= _L \
                or body[i + 1] in _SENT_END_CHARS:
            continue
        _p = i + 1
        while _p < _L and body[_p] in _SENT_CLOSERS:
            _p += 1
        if _p < _L:
            bounds.append(_p)
    bounds = sorted(set(bounds))
    if not bounds:
        return None
    # 完整 DP：pts = [0] + bounds + [L]；D[k][j] = body[0:pts[j]] 切成 k 段
    # （段界都在切点上）的最小「最长段」估时。L 必须在 pts 里——末段是
    # body[最后切点:L]，漏掉 L 会把尾巴丢出估时（六审后自测抓到的真 bug）。
    pts = [0] + bounds + [len(body)]
    m = len(pts)
    L = len(body)
    INF = float("inf")
    _est_cache: dict = {}

    def _est_ij(i: int, j: int) -> float:
        key = (i, j)
        if key not in _est_cache:
            _est_cache[key] = _est(body[pts[i]:pts[j]])
        return _est_cache[key]

    rows = []          # rows[k-1] = k 段的 dp 行（下标 j）
    dp_prev = [0.0] + [INF] * (m - 1)   # k=0：仅位置 0 可达，值 0
    choice: dict = {}
    for k in range(1, max_parts + 1):
        dp_cur = [INF] * m
        for j in range(1, m):
            bv, bi = INF, -1
            for i in range(j):
                if dp_prev[i] == INF:
                    continue
                v = _est_ij(i, j)
                if dp_prev[i] > v:
                    v = dp_prev[i]
                if v < bv:
                    bv, bi = v, i
            dp_cur[j] = bv
            if bi >= 0:
                choice[(k, j)] = bi
        rows.append(dp_cur)
        dp_prev = dp_cur
    # 最少段数优先（k ≥ min_parts——更少段数必有一段超 cap），同段数内 DP 已取
    # 最小「最长段」；该 k 无可行解才进入 k+1。
    # 行语义：rows[r-1][j] = D(r, j) = 前 r 段覆盖 body[0:pts[j]]；总段数 k 的解
    # = D(k-1, j) + 末段 body[pts[j]:L] ⇒ 用 rows[k-2]，回溯重建 k-1 个内部切点。
    for k in range(min_parts, max_parts + 1):
        row = rows[k - 2]
        bv, bj = INF, -1
        for j in range(m - 1):              # 最后切点必须是真句末界（末段非空）
            if row[j] == INF:
                continue
            e_last = _est_ij(j, m - 1)      # 末段 body[pts[j]:L]
            v = e_last if e_last > row[j] else row[j]
            if v <= cap + 0.01 and v < bv:
                bv, bj = v, j
        if bj < 0:
            continue
        cuts: list = []
        cur = bj
        for r in range(k - 1, 1, -1):
            cuts.append(pts[cur])
            cur = choice[(r, cur)]
        cuts.append(pts[cur])               # 第一段的段尾
        cuts.reverse()
        if source_spans:
            # DP uses body coordinates. Preserve the original colon and whitespace.
            offset = len(text) - len(body)
            edges = [0, *(offset + c for c in cuts), len(text)]
            return [[start, end] for start, end in zip(edges, edges[1:])]
        parts = []
        prev = 0
        for c in cuts:
            parts.append(body[prev:c])
            prev = c
        parts.append(body[prev:])
        return [prefix + p for p in parts]
    return None


def is_unrepresentable_voice_text(
        text: str, cap: float | None = None) -> tuple[bool, float]:
    """Whether one voice text exceeds the cap *and* has no legal sentence split.

    Shared single source for diagnostics: callers must use the same duration
    estimator and sentence-end splitter as the representability gate.
    """
    s = str(text or "")
    if not s.strip():
        return False, 0.0
    eff_cap = float(active_shot_cap() if cap is None else cap)
    sec = float(_estimate_duration(s))
    if sec <= eff_cap + 0.01:
        return False, sec
    return find_legal_split(s, cap=eff_cap) is None, sec


def pure_visual_fallback_allowed(claims) -> bool:
    """Compatibility query; no keyword list decides visual feasibility.

    Visual semantic sufficiency is owned by independent semantic review, so
    the carrier-only fallback is always allowed here.
    """
    return True


def independent_clause_guidance() -> str:
    """首稿与整稿重选共用。局部修订不能改写事实或证据。"""
    return (
        f"长句超限且无合法句末切点时，可重选 ≤{active_shot_cap():g} 秒、语义自足的连续原文独立分句，"
        "不得以逗号、顿号、分号、冒号结尾。将该分句逐字同步写入 `voice_text` 与 `evidence`，"
        "`claim` 只写该分句能证明的原子事实。保留原说话人、言语意图和条件，其他必达信息另选原文承载。"
    )


def check_dialogue_representable(line: str, cap: float | None = None, *,
                                 prefix_allowance_chars: int = 0) -> dict:
    """单句台词**可表示性**（A 判据；与拆分器 B 同源，见 `find_legal_split`）.

    判据：整条（含说话人前缀余量）装进单镜，**或**存在句末合法切分（≤4 段、
    每段含前缀余量 ≤ cap）。**不是**"整条 ≤12s"——多句长台词按句末切分可以保留
    （2026-09-26 用户决策：听香 64 字台词按省略号切两段 ≈5.9s/8.9s，保留）。

    P1（2026-12-07）：默认余量 **0**（原为 5）。TTS 只念引号内的台词，"某某道："
    不播出，也不再计入发声时长（`_estimate_duration` 会剥掉它）——再额外加 5 字
    等于把同一段前缀算了两遍，实测把 15s 内说得完的句子判成不可表示（第 2 章 D2：
    16.99s → 15.88s）。调用方确有「将来会补前缀」的顾虑时仍可显式传非零值。

    Returns:
        `{"representable": bool, "est_sec": float, "split": list|None, "reason": str}`；
        `split` 是合法切段预览（重选反馈里给规划阶段看"怎么切能装下"）。
    """
    if cap is None:
        cap = active_shot_cap()
    cap = float(cap)
    line = str(line or "")
    # 前缀余量只在台词**还没有**说话人前缀时加（自带前缀的台词不再双算）
    _has_prefix, _ = _split_speaker_prefix(line)
    _allow = 0 if _has_prefix else max(0, int(prefix_allowance_chars))
    est = _estimate_duration("张" * _allow + line)
    if est <= cap + 0.01:
        return {"representable": True, "est_sec": round(est, 2), "split": None,
                "reason": ""}
    split = find_legal_split(line, cap, prefix_allowance_chars=_allow)
    if split:
        return {"representable": True, "est_sec": round(est, 2), "split": split,
                "reason": ""}
    n_end = len([i for i, ch in enumerate(line)
                 if ch in _SENT_END_CHARS and 0 < i + 1 < len(line)])
    if n_end == 0:
        reason = ("估时 %.1fs 超单镜上限 %.0fs，句内**无句末边界**（只有逗号/顿号）"
                  "——无法合法切分，须从原文**重选一句**：要有句末标点、一镜说得完" % (est, cap))
    else:
        reason = ("估时 %.1fs 超单镜上限 %.0fs，有 %d 个句末边界但切不出"
                  "每段 ≤ 上限的合法解" % (est, cap, n_end))
    return {"representable": False, "est_sec": round(est, 2), "split": None,
            "reason": reason}
_CLAUSE_BOUNDARY = "，、；："
def voice_entry_representability(kind, text, cap: float | None = None) -> dict:
    """一条声音的**单镜可表示性**——判据与读数只有这一个入口.

    P1（2026-12-07）：说话人前缀余量归零（对白与旁白同一口径）——TTS 不念
    "某某道："，`_estimate_duration` 也已剥离它，再加余量就是双算。旁白仍按
    正文估时（2026-10-22 复核：旁白 11.40s 曾被加余量算成 12.65s，与预算下界
    两个读数）。
    返回值即 `check_dialogue_representable` 的四字段；旁白原因加「旁白：」前缀。
    """
    _cap = float(active_shot_cap() if cap is None else cap)
    if str(kind) == VOICE_KIND_NARRATION:
        _chk = check_dialogue_representable(text, _cap, prefix_allowance_chars=0)
        if _chk.get("reason"):
            _chk["reason"] = "旁白：" + str(_chk["reason"])
        return _chk
    return check_dialogue_representable(text, _cap, prefix_allowance_chars=0)
def voice_entry_costs(plan, *, novel_text: str = "", cap: float | None = None) -> list:
    """逐条声音的**估时 + 单镜判据**（与 `evaluate_plan` 的 `_unrep` **同一入口**）.

    返回 `[{kind,index,id,text,est_sec,body_sec,representable,split,reason,beats}]`，
    顺序与 `plan_voice_entries` 一致（对白在前、各按编号）。两个读数各有用途：

    - `est_sec`：单镜判据读数（对白含说话人前缀余量）——**超单镜反馈与拒收记录**
      都用它，同一句不会出现「反馈 14.4s / 拒收 15.49s」；
    - `body_sec`：播出正文估时——预算合计用这一口径（`voice_seconds` 同源）。

    轻量模式的重抽反馈与验收链都从这里取数，不再各算各的。
    """
    _rows = []
    for _e in plan_voice_entries(plan, novel_text=novel_text):
        _kind = str(_e.get("kind") or "")
        _text = str(_e.get("text") or "")
        _chk = voice_entry_representability(_kind, _text, cap)
        _rows.append({"kind": _kind, "index": _e.get("index"), "id": str(_e.get("id") or ""),
                      "text": _text,
                      "est_sec": round(float(_chk.get("est_sec") or 0.0), 2),
                      "body_sec": round(float(_estimate_duration(_text)), 2),
                      "representable": bool(_chk.get("representable")),
                      "split": _chk.get("split"),
                      "reason": str(_chk.get("reason") or ""),
                      "beats": list(_e.get("beats") or [])})
    return _rows
def representable_replacements(line: str, novel_text: str, *, limit: int = 6) -> list:
    """从该台词的**原文出处**里列出「句末收尾且可表示」的逐字替代（2026-09-26 用户决定）.

    用途：规划重选的反馈里给出**已验算过**的替代集合，让规划层从这个集合里选，
    而不是自由重抽（实测自由重选会把不可表示的句子原样留下）。

    只收**句末标点（。！？…；）收尾**的片段——逗号截断的片段虽然单镜装得下，
    成片里听起来是没说完的半句，用户明确不采用。因此当出处通篇没有句末标点时
    （章 2 冯检校那句正是），返回空列表；反馈块据此改为要求**按原文顺序重排载体**
    （画面动作 + 由别人在原文里的完整短句承载同一事实），而不是硬拆。

    排序：按长度降序（尽量少丢信息）。
    """
    src = str(novel_text or "")
    anchor = _source_norm(line)
    if not src or not anchor:
        return []
    for m in re.finditer(r"[“「]([^”」]{2,})[”」]", src):
        quote = m.group(1)
        if anchor not in _source_norm(quote):
            continue
        return _quote_span_candidates(quote, anchor, limit=limit)
    return []
def _quote_span_candidates(quote: str, exclude_norm: str, *, limit: int,
                           one_shot: bool = False):
    """一条引语里**句末收尾且可表示**的逐字片段（按保留信息量降序）.

    `one_shot=True` 只留**单镜装得下**（无需切分）的片段——跨出处候选要的是
    「替代某一句」的短句，50-110 字那种虽然可表示（能切段），但换过去只是把
    长度问题搬了个家，当候选只会淹没提示。
    """
    out = []
    for k, ch in enumerate(quote):
        if ch not in _SENT_END_CHARS:
            continue
        cand = quote[:k + 1].strip()
        if len(cand) < 6 or _source_norm(cand) == exclude_norm or cand in out:
            continue
        r = check_dialogue_representable(cand)
        if not r["representable"]:
            continue
        if one_shot and r.get("split"):
            continue
        out.append(cand)
    return sorted(out, key=len, reverse=True)[:limit]
def cross_quote_replacements(line: str, novel_text: str, *, window: int = 3,
                             limit: int = 4) -> list:
    """**跨出处**的可表示替代：同一场景里**相邻引语**中句末收尾的逐字短句.

    为什么需要（2026-09-26 实测）：章 2 冯检校那句的出处通篇只有逗号，本函数之外的
    `representable_replacements` 只能返回空表；反馈因此只说「没有候选，请用 beat_ops
    重排载体」，模型于是去**截断本句**（给出逗号半句），被应用器按「不可单镜表示」拒收。
    用户决定的修法是把**相邻引语**里的合法短句也摆到它面前——例如同场景里安员外那句
    「杨旭死了，咱们的差事算是办砸了，现在该怎么办？」，本来就是承载同一事实的合法载体。

    **不引入语义启发式**：只按**原文位置**取被点名台词所在引语前后各 `window` 条引语，
    枚举其中句末收尾且可表示的片段——「同场景相邻发言」是位置事实，不需要判断相关性。
    排序：先按与出处的距离（近者优先），同距离内长者优先（尽量少丢信息）。

    Returns: `[{"text": …, "from": "相邻第N条引语"}, …]`（空表 = 附近也没有可用短句）。
    """
    src = str(novel_text or "")
    anchor_norm = _source_norm(line)
    if not src or not anchor_norm:
        return []
    quotes = list(re.finditer(r"[\u201c「]([^\u201d」]{2,})[\u201d」]", src))
    _hit = [i for i, m in enumerate(quotes) if anchor_norm in _source_norm(m.group(1))]
    if not _hit:
        return []
    _at = _hit[0]
    out: list = []
    seen: set = set()
    for _d in range(1, window + 1):
        for _j in (_at - _d, _at + _d):
            if not 0 <= _j < len(quotes):
                continue
            q = quotes[_j].group(1)
            for cand in _quote_span_candidates(q, anchor_norm, limit=limit,
                                                one_shot=True):
                if cand in seen:
                    continue
                seen.add(cand)
                out.append({"text": cand, "from": "相邻第%d条引语" % _d})
                if len(out) >= limit:
                    return out
    return out
#: **明确非法**的切点字符（句中停顿）：成片里接下去还有话，切在这里就是半句.
#: 重选提示里那句「以「，」「、」收尾的半句一律非法」由本常量**渲染**，
#: 守卫用例再钉住「提示文本 ↔ 判据函数」一致——2026-09-27 复核：此前提示是手写的
#: 字符表，与应用器只是**当时**一致，不算长期保证。
CUT_ILLEGAL_CHARS = "，,、"
def is_sentence_end_terminated(text: str) -> bool:
    """台词是否以**句末标点**收尾（不是逗号/顿号截断的半句）.

    实测模型两次都把长句换成它自己出处的**逗号截断前缀**。这里是**唯一判据函数**：
    应用器 `apply_replan_ops` 直接调用它；重选提示里的非法字符表由
    `CUT_ILLEGAL_CHARS` 渲染。两者一致**不靠人肉同步**——由
    `test_cut_point_rule_in_prompt_matches_the_criterion` 的守卫用例钉住
    （2026-09-27 复核：提示文本仍是手写规则，不宜把「目前一致」当长期保证）。
    """
    _t = str(text or "").strip()
    while _t and _t[-1] in _CLOSERS_TAIL:
        _t = _t[:-1].rstrip()
    return bool(_t) and _t[-1] in _SENT_END_CHARS
_CLOSERS_TAIL = "”’」』》〉）)]" + chr(34) + chr(39) + " 　"
def _speaker_body(text: str) -> str:
    """去说话人前缀（`张十三道：…` → `…`）——生成层规则0补的，不逐字来自计划.

    v6.138（九审 P1-3）：与 `_split_speaker_prefix` 同一判据——头部含子句/句末
    标点的冒号（"且慢，我告诉你：你先走。"）不是前缀，正文原样保留。
    """
    return _split_speaker_prefix(text)[1]
def _ends_sentence(raw: str) -> bool:
    """镜头旁白是否以句末收尾（剥尾随引号/括号/空白后看末字符）."""
    s = str(raw or "").strip()
    while s and s[-1] in _SENT_CLOSERS:
        s = s[:-1].rstrip()
    return bool(s) and s[-1] in _SENT_END_CHARS
def _match_forms(text: str) -> list:
    """台词/旁白匹配形态：**合规净化后 + 原样**两种归一化（2026-09-26 三审 P1-2 重定）.

    为什么匹配方向是 **sanitize（orig→safe）而不是还原（safe→orig）**：还原对
    "原词与安全词同句"本质歧义——计划"拿春药，再去抓药。"整段还原成
    "拿春药，再去抓春药。"，与稿件"拿药，再去抓药。"两个形态都对不上（三审实锤）。
    而 sanitize 正是产出稿件文本的那个确定性函数（`sanitize_narration`，
    长词优先、幂等）：计划句与稿件**都过同一遍 sanitize** 再比对，替换永远不会错位。
    原样形态保留给"两侧都未被净化"的路径；未命中安全词时 sanitize 是 no-op，
    两形态退化为同一形态。

    （`restore_narration_substitutions` 仍归 `_check_grounding` 使用——5 字滑窗容忍
    其"春药+抓药同句"歧义与单字 safe 误还原，修它属另一工作包。）

    **净化异常必须向外传播**（2026-09-26 四审 P1）：这里**禁止** try/except 退回
    "原样匹配"——回退会让"两侧原样恰好相同"的稿子在净化器故障时照样过门，提交层的
    fail-closed 分支收不到任何异常（硬门在自身故障时静默降级 = 门失效）。调用方
    （候选层 `_CandidateGateError`／终稿层／提交层／BEST-GUARD 快照过滤）各自
    fail-closed 接住。

    **判据边界（四审记录，有意取舍）**：本门契约 =「**净化后文本一致**」。净化后
    同形为同一安全词的原词（如 春药/媚药 → 药）**有意不可区分**——正式产物只含
    净化后文本，两个原词在成片里无差别；门保证的是"成片将呈现的台词与计划一致"，
    不是原词逐字一致。
    """
    t = str(text or "")
    from shared.content_safety import sanitize_narration as _sanitize
    variants = (_sanitize(t), t)
    out: list = []
    for v in variants:
        nf = _source_norm(v)
        if nf and nf not in out:
            out.append(nf)
    return out
#: 计划台词里「归属语 + 整句引语」的**完整对白**形态（2026-11-07）.
#:
#: 计划可能把「某某沉住了气，漫声说道：“…”」整句抄进 dialogue_lines；归属语含逗号，
#: 按 `_split_speaker_prefix` 的判据**不算**说话人前缀（那是对「且慢，我告诉你：…」
#: 的防误切），于是整句成了 needle，剧本只写说的话就判 `not_found`（run15 实测）。
#:
#: **必须限定为「整条就是 归属语：“一句话”」**：归属语里不能再有引号、引号后不能再
#: 接别的内容。旧版把**任意一段**引号内文本都当可接受形态，于是
#: 「甲说：“先关门。”随后又说：“不要点灯。”」只要剧本写出第一句就算通过，
#: 「门上写着“禁止通行”，但这块牌子已经作废。」只念“禁止通行”也能过——把部分内容
#: 当成了完整台词/旁白（2026-11-07 复核实测）。
_ATTRIBUTED_QUOTE_RE = re.compile(
    r"^[^\u201c\u201d\"\u300c\u300d\u300e\u300f]{1,24}[:：]\s*"
    r"[\u201c\"\u300c\u300e]([^\u201d\"\u300d\u300f]{2,})[\u201d\"\u300d\u300f]"
    r"\s*[。！？…!?]?\s*$")
def _line_forms(line: str) -> list:
    """一条计划台词的全部归一化形态（原文 / 去说话人前缀 × 净化后 / 原样）."""
    out: list = []
    for f in (line, _speaker_body(line)):
        for nf in _match_forms(f):
            if nf and nf not in out:
                out.append(nf)
    # 只有「整条 = 归属语 + 一句引语」时，才把引号内正文当成同一句台词的另一形态；
    # 引号内片段绝不单独作为 needle（那会把部分内容当成完整台词）。
    _m = _ATTRIBUTED_QUOTE_RE.match(str(line or "").strip())
    if _m:
        for nf in _match_forms(_m.group(1)):
            if nf and nf not in out:
                out.append(nf)
    return out
def _frozen_lock_units(plan) -> list:
    """Frozen voice-contract lock units from a Route A v2 plan (never guessed)."""
    if not isinstance(plan, dict):
        return []
    contract = plan.get("voice_contract")
    lock = contract.get("lock") if isinstance(contract, dict) else None
    units = lock.get("units") if isinstance(lock, dict) else None
    return [unit for unit in units if isinstance(unit, dict)] if isinstance(units, list) else []


def _voice_unit_chain(plan, voice_id) -> list:
    """Resolve a plan voice reference (D1/N1) to its locked unit UIDs."""
    if not isinstance(plan, dict) or not isinstance(voice_id, str) or not voice_id:
        return []
    speech = plan.get("speech")
    voices = speech.get("voices") if isinstance(speech, dict) else None
    declared = voices.get(voice_id) if isinstance(voices, dict) else None
    if not isinstance(declared, dict):
        return []
    uid = declared.get("unit_uid")
    if not isinstance(uid, str) or not uid:
        return []
    locked = []
    for row in plan.get("voice_units") or []:
        if not isinstance(row, dict) or row.get("unit_uid") != uid:
            continue
        locked_uid = row.get("locked_unit_uid")
        if isinstance(locked_uid, str) and locked_uid:
            locked.append(locked_uid)
    return list(dict.fromkeys([*locked, uid]))


def plan_voice_cross_shot_spans(plan, *, voice_id=None, text=None, cap=None):
    """Return validated frozen ``cross_shot_spans`` for one voice, else ``None``.

    Only the compiler-frozen ``voice_contract.lock.units`` authorization is
    accepted while the Plan B compatibility switch is enabled; with the switch
    off every consumer ignores frozen cross-shot authorization (default-off
    zero drift).  Identity is resolved through ``speech.voices`` →
    ``voice_units.locked_unit_uid`` first (exact text is a strict fallback),
    and every span must pass the compiler's own structural validator under the
    current single-shot cap.  Invalid or missing authorization returns ``None``
    so every consumer stays fail-closed and never guesses a comma cut.
    """
    from step01_script_gen.plan_voice_compiler import planb_cross_shot_enabled, cross_shot_authorization_kind
    if not planb_cross_shot_enabled():
        return None
    units = _frozen_lock_units(plan)
    if not units:
        return None
    target = None
    if isinstance(voice_id, str) and voice_id:
        chain = _voice_unit_chain(plan, voice_id)
        for uid in chain:
            matches = [unit for unit in units if unit.get("unit_uid") == uid]
            if len(matches) == 1:
                target = matches[0]
                break
    if target is None and isinstance(text, str):
        matches = [unit for unit in units if unit.get("text") == text]
        if len(matches) == 1:
            target = matches[0]
    if target is None:
        return None
    unit_text = target.get("text")
    raw_spans = target.get("cross_shot_spans")
    if not cross_shot_authorization_kind(target.get("delivery"), target.get("cross_shot_kind")):
        return None
    if not isinstance(unit_text, str) or not raw_spans:
        return None
    if isinstance(text, str) and text != unit_text:
        return None
    if cap is None:
        cap = float(active_shot_cap())
    try:
        from step01_script_gen.plan_voice_compiler import validate_cross_shot_spans
        return validate_cross_shot_spans(unit_text, raw_spans, cap=float(cap))
    except (TypeError, ValueError):
        return None


_AUTHORIZED_QUOTE_PAIRS = {"“": "”", "‘": "’", "「": "」", "『": "』",
                          '"': '"', "'": "'"}


def _authorized_shot_piece_forms(raw) -> set:
    """Raw shot narration text without speaker prefix / outer quote wrapper."""
    _prefix, body = _split_speaker_prefix(str(raw or ""))
    forms = {body}
    stripped = body.strip()
    forms.add(stripped)
    if len(stripped) >= 2 and _AUTHORIZED_QUOTE_PAIRS.get(stripped[0]) == stripped[-1]:
        forms.add(stripped[1:-1])
        forms.add(stripped[1:-1].strip())
    return forms


def _validated_authorized_spans(line: str, authorized_spans):
    if not authorized_spans:
        return None
    try:
        spans = list(authorized_spans)
    except TypeError:
        return None
    if not spans:
        return None
    out = []
    cursor = 0
    for item in spans:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        start, end = item
        if type(start) is not int or type(end) is not int:
            return None
        if start != cursor or not (0 <= start < end <= len(line)):
            return None
        out.append((start, end))
        cursor = end
    if cursor != len(line):
        return None
    return tuple(out)


def _authorized_cross_shot_match(line: str, units_raw: list, starts: list,
                                 authorized_spans):
    """Match frozen authorized pieces to strictly ordered adjacent shot texts."""
    spans = _validated_authorized_spans(line, authorized_spans)
    if not spans:
        return None
    pieces = [line[start:end] for start, end in spans]
    n = len(units_raw)
    try:
        from shared.content_safety import sanitize_narration
    except Exception:  # noqa: BLE001 - missing sanitizer only narrows matching
        sanitize_narration = None
    for i in starts:
        if not (0 <= i < n) or i + len(pieces) > n:
            continue
        matched = True
        for offset, expected in enumerate(pieces):
            actual_forms = _authorized_shot_piece_forms(units_raw[i + offset])
            if expected in actual_forms:
                continue
            if sanitize_narration is not None:
                expected_safe = sanitize_narration(expected)
                if any(sanitize_narration(form) == expected_safe
                       for form in actual_forms if form is not None):
                    continue
            matched = False
            break
        if matched:
            return list(range(i, i + len(pieces)))
    return None


def _shot_indexes_consecutive(shot_indexes) -> bool:
    """Whether shot indexes are ASCII integers that strictly advance by one."""
    nums = []
    for raw in shot_indexes or ():
        text = str(raw).strip()
        if not text or not text.isascii() or not text.isdigit():
            return False
        nums.append(int(text))
    return all(right == left + 1 for left, right in zip(nums, nums[1:]))


def _line_span_in_units(line: str, units_raw: list, start: int | None = None,
                        *, authorized_spans=None, unit_shots=None) -> tuple:
    """台词/旁白在镜头旁白序列上的**落点** → `(hit, joinable, span)`.

    **单一实现**：整稿台词门（`start=None`，任一起点）、事件履约契约的按镜核验
    （`start=k`，只许从声明那一镜起算）、以及「声音条目 → 镜头或连续片段」的落点计算
    （`voice_units`，音轨排版与时长核算用它）共用本函数。抽出来是因为 2026-09-27 复核
    指出的假绿——「shot 1 声明 D1、shot 2 才说 D1」两门都能过：整稿门只证明 D1 **在
    某处**，而契约门当时只核编号范围/顺序。修它必须让两门**同一个判据**，复制一份
    必然漂移；2026-09-30 复核第 7 轮又因为「旁白落点」各写一份，出现「计划判可行、
    终检要求整条在一个镜头里」。

    判据（与 v6.135 硬门逐字一致，未放宽也未收紧）：
    - `hit①`：某形态**整句包含**在某个镜头的旁白形态里 → `span` 只有那一镜；
    - `hit②`：跨镜**连续**分解——起点镜旁白从头对齐且句末完整 → 中间镜整镜消费且句末
      完整 → 末镜可只消费前缀 → `span` 是这一段**连续**镜头下标。
    `joinable` 只用于失败分类（`cross_shot_split` vs `not_found`），不参与命中判定；
    未命中时 `span` 为空表。
    """
    unit_forms_full = [_match_forms(u) for u in units_raw]
    unit_forms_body = [_match_forms(_speaker_body(u)) for u in units_raw]
    # 防空：只有标点/空白的镜头旁白归一化后为空 → `_match_forms` 返回空表。
    # 调用方（`voice_units` / 台词门）本来就不该把空镜头塞进来，但门自身不能炸
    # （准则 7：显式失败可以，静默崩不行）。
    body_plain = [(p[-1] if p else "") for p in unit_forms_body]
    body_sanitized = [(p[0] if p else "") for p in unit_forms_body]
    n = len(units_raw)
    _s0 = None if start is None else int(start)
    _starts = list(range(n)) if _s0 is None else [_s0]
    hit = False
    joinable = False
    span: list = []
    # `start` 给定时，命中必须**锚在该镜**：hit① 只看该镜的旁白形态（不能扫全稿——
    # 那正是「shot 1 声明 D1、shot 2 才说 D1」能溜过的路径），hit② 的起点也钉在该镜。
    _hit1_units = (list(range(n)) if _s0 is None
                   else ([_s0] if 0 <= _s0 < n else []))
    for nf in _line_forms(line):
        if hit:
            break
        # ① 单镜包含
        for _u in _hit1_units:
            _forms = unit_forms_full[_u] + unit_forms_body[_u]
            if any(_f and nf in _f for _f in _forms):
                return True, False, [_u]
        # ② 跨镜整段拼接（`start` 限定起点镜）；净化/原样两套连贯形态都试
        for bodies in (body_sanitized, body_plain):
            if hit:
                break
            if nf and nf in "".join(bodies):
                joinable = True
            for i in _starts:
                if not 0 <= i < n:
                    continue
                u0 = bodies[i]
                if not u0 or not nf.startswith(u0):
                    continue
                if not _ends_sentence(_speaker_body(units_raw[i])):
                    continue  # 首镜句中截断 ⇒ 拼接救不回（09-26 实损形态）
                acc = u0
                j = i + 1
                while j < n:
                    cand = acc + bodies[j]
                    if cand == nf:
                        hit = True
                        span = list(range(i, j + 1))
                        break
                    if nf.startswith(cand):
                        if not _ends_sentence(_speaker_body(units_raw[j])):
                            break  # 中间镜句中截断
                        acc = cand
                        j += 1
                        continue
                    if cand.startswith(nf):
                        hit = True  # 台词在末镜前缀内结束（末镜句首对齐）
                        span = list(range(i, j + 1))
                        break
                    break
                if hit:
                    break
            if hit:
                break
    if not hit and authorized_spans:
        _authorized_span = _authorized_cross_shot_match(
            line, units_raw, _starts, authorized_spans,
        )
        if _authorized_span is not None:
            _adjacent = True
            if unit_shots is not None:
                _span_shots = [
                    unit_shots[_u] if 0 <= _u < len(unit_shots) else ""
                    for _u in _authorized_span
                ]
                _adjacent = _shot_indexes_consecutive(_span_shots)
            if _adjacent:
                return True, True, _authorized_span
    return hit, joinable, span
def _line_hit_in_units(line: str, units_raw: list, start: int | None = None,
                       *, authorized_spans=None, unit_shots=None) -> tuple:
    """`_line_span_in_units` 的命中读数（薄包装：既有调用点不改口径）."""
    _hit, _joinable, _span = _line_span_in_units(
        line, units_raw, start, authorized_spans=authorized_spans,
        unit_shots=unit_shots,
    )
    return _hit, _joinable
def _line_offset_in_units(line: str, units_raw: list, start: int,
                          *, authorized_spans=None, unit_shots=None) -> tuple:
    """台词**落点读数** → `(hit, 该镜内的起点偏移)`；存在性与顺序**共用同一次匹配**.

    为什么必须共用（第 17 轮复核 P1-①）：存在性走 `_line_hit_in_units`（容忍标点、
    说话人前缀、合规净化对齐），顺序却用生 `str.find` ——**换标点或换说话前缀**，一个门
    说"在"、另一个说"找不到"，于是正文里 D2 先说、D1 后说的**逆序被静默放过**
    （复核实测：原样文字能拦，换标点/前缀则两个门全过）。

    偏移只用于**同一镜内**的相对先后比较（多形态取最小，各形态间的整体位移是同一常数，
    不改相对序）。
    """
    _hit, _ = _line_hit_in_units(
        line, units_raw, start=start, authorized_spans=authorized_spans,
        unit_shots=unit_shots,
    )
    if not _hit:
        return False, -1
    _i0 = int(start)
    if not 0 <= _i0 < len(units_raw):
        return True, -1
    _seg = str(units_raw[_i0])
    _forms = list(_match_forms(_speaker_body(_seg))) + list(_match_forms(_seg))
    _best = -1
    for _lf in _line_forms(line):
        for _u in _forms:
            _p = _u.find(_lf)
            if _p >= 0 and (_best < 0 or _p < _best):
                _best = _p
    if _best < 0 and authorized_spans:
        _spans = _validated_authorized_spans(line, authorized_spans)
        if _spans:
            _first_piece = line[_spans[0][0]:_spans[0][1]]
            for _lf in _line_forms(_first_piece):
                for _u in _forms:
                    _p = _u.find(_lf)
                    if _p >= 0 and (_best < 0 or _p < _best):
                        _best = _p
    return True, _best
def shadowed_dialogue_map(plan: dict) -> dict:
    """同句子串遮蔽：`{k: j}` = 台词 Dk 被 Dj 遮蔽（判据归并，**不改计划文本**）.

    2026-11-07（run18 实测）：计划把同一句写成两条——D1 只有说的话，D2 是带
    「某某沉住了气，漫声说道：…」归属语的整句（D1 是 D2 的子串），而 `shot_beats`
    里只有 `载体：台词2`。于是任何镜头只要在 `plan_refs.lines` 里填了 1，就必然
    `plan_refs_pairing_broken` + 同镜顺序回退：模型按契约填 1 反而必错。

    这里只把「**没有任何节拍承载**、且文本被另一条承载中的台词包含」的编号归并到
    宿主编号。它不增删台词、不改正文，只让判据按「同一句话」处理；D1 被说出来时
    仍然由文本包含关系满足（台词完整性门不受影响）。
    """
    from .beat_carrier import BeatRecord  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    try:
        lines = plan_dialogue_lines(plan)
        beats = [str(b) for b in ((plan or {}).get("shot_beats") or [])]
    except Exception:
        return {}
    if len(lines) < 2:
        return {}
    _carried: set = set()
    for _b in beats:
        try:
            _kind, _k = BeatRecord.parse(_b).carrier()
        except Exception:
            continue
        if _kind == VOICE_KIND_DIALOGUE and _k:
            try:
                _carried.add(int(_k))
            except (TypeError, ValueError):
                continue
    out: dict = {}
    for _k in range(1, len(lines) + 1):
        # 2026-11-07 复核 P1：**恢复歧义保护**——两条各自都有承载节拍的台词不能
        # 仅凭正文相等就互相归并（匿名反例：D1「现在出发。」甲先下令、D2 同文乙稍后
        # 转达 → 双向映射 {1:2, 2:1} → 凭空制造顺序回退）。同源归并只用于
        # 「没有承载节拍的重复条目」；两条都有节拍时保留独立身份。
        if _k in _carried:
            continue
        _forms_k = _match_forms(lines[_k - 1])
        if not _forms_k:
            continue
        for _j in sorted(_carried):
            if not (1 <= _j <= len(lines)) or _j == _k:
                continue
            _forms_j = set(_match_forms(lines[_j - 1]))
            # 2026-11-07（S03）：宿主句可能是「归属语 + 整句引语」，它的**台词本体**
            # 才是与 Dk 对比的对象。判据必须是**整段相等**——任意子串包含会把
            # 「先关门」误映射给「我说先关门，但你不要照做」。
            _m_body = _ATTRIBUTED_QUOTE_RE.match(str(lines[_j - 1] or "").strip())
            if _m_body:
                _forms_j |= set(_match_forms(_m_body.group(1)))
            if any(_a and _b and _a == _b for _a in _forms_k for _b in _forms_j):
                out[_k] = _j
                break
    return out
def check_script_dialogue_integrity(script: dict, plan: dict | None) -> tuple:
    """**台词完整性硬门**（纯函数、确定性、零模型调用）：计划选用的台词是否逐字保住.

    判据（唯一事实源，候选层/终稿层/提交层共用）：
    - **命中①（单镜包含）**：`norm(台词)` 出现在**单个**镜头的 `narration_segment`
      里（台词侧与镜头侧都做说话人前缀宽容 + **合规净化对齐**——两侧同过
      `sanitize_narration`，替换永不错位；见 `_match_forms`）。
    - **命中②（跨镜整段拼接，审核约束④收口）**：台词跨多镜时，必须是
      「起点对齐（首镜旁白从头开始且句末完整）→ 中间镜整镜消费且句末完整 →
      末镜可只消费前缀（台词在该镜结束）」的**连续**分解——每个参审镜头的旁白
      都以句末收尾。句中碎片（09-26 实损形态）与偶然跨界拼接都不满足 ⇒ 破损。
      **逗号/顿号结尾的分句跨镜同样判破损**（2026-09-26 二审 M2 固化）：句中碎片
      正是审计 `truncated_text` 的触发形态——宁可显式失败，不做"逗号也算句末"的
      宽容。
    - **破损**：任一句未命中 ⇒ 整份候选不合格（宁显式失败，不做部分接受/阈值放行）。
    - `dialogue_lines` 为空 → 不可评估 → fail-closed 判不合格（同 `evaluate_plan`
      口径）。**调用方例外**：提交层对「无台词计划」（历史模式/旧缓存）不启用门——
      无契约可核 ≠ 有契约被破坏（见 `main._commit_step01_outputs`）。

    为什么不需要 `novel_text`：台词对原文的逐字依据已由
    `check_plan_before_generation` 收口（`_drop_unverified` 就地收窄）；本门核对的是
    「稿件是否保住计划选定的台词」——另一个维度。

    Returns:
        `(ok, broken)`；`broken` 每项 `{"line": 前60字, "reason": "cross_shot_split"|
        "not_found"|"extra_dialogue"}`。`reason=cross_shot_split` 表示整稿拼接能拼回但存在句中碎片
        （审计必然报 truncated_text → 提交门死锁的形态）。`extra_dialogue`（v6.138，
        九审 P2-4）= 带说话人前缀的旁白不含任何计划句（稿件另编了计划外对白）。
    """
    try:
        dialogue_entries = [e for e in plan_voice_entries(plan)
                            if e["kind"] == VOICE_KIND_DIALOGUE]
        lines = [e["text"] for e in dialogue_entries]
    except Exception as exc:
        # 改编块不可消费时不得退回基底：完整性门直接 fail-closed。
        return False, [{"line": "", "reason": "adaptation_gate_error: %s" % exc}]
    if not lines:
        return False, [{"line": "", "reason": "dialogue_lines 为空（不可评估，fail-closed）"}]
    units_raw: list = []
    unit_shots: list = []
    for s in (script or {}).get("shots") or []:
        if isinstance(s, dict):
            _n = str(s.get("narration_segment") or "").strip()
            if _n:
                units_raw.append(_n)
                unit_shots.append(str(s.get("index")))
    # 镜头侧形态：全文/去说话人前缀 × 未还原/已还原（`_match_forms` 每文本给两形态）
    # 排他性检查（下方 extra_dialogue）要按镜取形态；命中判定本身在 `_line_hit_in_units`
    # 内部自算（判据单一实现，避免两处形态口径分叉）
    unit_forms_full = [_match_forms(u) for u in units_raw]
    unit_forms_body = [_match_forms(_speaker_body(u)) for u in units_raw]
    # A declared, fully realized narration span is a separate planned voice,
    # even when the renderer adds a short label before its text. Reuse the
    # same span resolution as event validation and downstream audio consumption.
    narration_forms_by_shot: dict = {}
    for entry in voice_units(plan, (script or {}).get("shots") or []):
        if entry["kind"] != VOICE_KIND_NARRATION:
            continue
        for sid in entry["shot_indexes"]:
            narration_forms_by_shot.setdefault(str(sid), []).extend(_line_forms(entry["text"]))

    broken: list = []
    all_line_forms: list = []
    for _entry in dialogue_entries:
        line = _entry["text"]
        authorized = plan_voice_cross_shot_spans(
            plan, voice_id=_entry.get("id"), text=line,
        )
        all_line_forms.extend(_line_forms(line))
        # 整稿门：**任一起点**均可；判据本体与事件门的按镜核验同源
        hit, _joinable = _line_hit_in_units(
            line, units_raw, authorized_spans=authorized,
        )
        if not hit:
            broken.append({"line": str(line)[:60],
                           "reason": "cross_shot_split" if _joinable else "not_found"})
            continue
        # 2026-11-07（复核 P1）：跨镜拼回的台词必须落在**连续**镜头上。旧实现的
        # 单元序列只收「有旁白的镜头」，中间夹一个空镜时拼接仍成立 → 声音被空镜
        # 切断却照样过门（台词门与事件门都放行，voice_units 的 shot_indexes 为空）。
        _hit2, _join2, _span2 = _line_span_in_units(
            line, units_raw, authorized_spans=authorized,
        )
        if _hit2 and len(_span2) > 1:
            _span_shots = [
                unit_shots[_u] if 0 <= _u < len(unit_shots) else ""
                for _u in _span2
            ]
            if not _shot_indexes_consecutive(_span_shots):
                broken.append({"line": str(line)[:60], "reason": "cross_shot_gap"})
    # v6.138（九审 P2-4）：**排他性**——计划句逐字保住还不够，稿件不得**另编**计划外
    # 对白（"5/5 命中 + 1 句自选"此前照样过门，含 BEST-GUARD 历史快照；自选台词 =
    # 生成层重新选材，违反计划权威）。判据收窄到**带说话人前缀**的旁白：其正文与
    # 全部计划句既无包含关系（整句在镜内）、也无被包含关系（跨镜碎片）⇒ 自选对白。
    # 无前缀的旁白（描述/画外音）不按对白拦截（审查明确要求）。
    for _ui, _u in enumerate(units_raw):
        if not _split_speaker_prefix(_u)[0]:
            continue
        _u_forms = [f for f in (unit_forms_full[_ui] + unit_forms_body[_ui]) if f]
        if not _u_forms:
            continue
        _narration_forms = narration_forms_by_shot.get(unit_shots[_ui], [])
        if any(_body and _body in _narration
               for _body in unit_forms_body[_ui] for _narration in _narration_forms):
            continue
        _consumed = False
        for _uf in _u_forms:
            for _lf in all_line_forms:
                if _lf and (_lf in _uf or _uf in _lf):
                    _consumed = True
                    break
            if _consumed:
                break
        if not _consumed:
            broken.append({"line": str(_u)[:60], "reason": "extra_dialogue"})
    return (not broken), broken

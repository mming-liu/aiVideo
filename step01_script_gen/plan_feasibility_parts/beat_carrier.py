"""Step01 plan_feasibility 拆分件：节拍承载：BeatRecord/载体解析/载体关系/声部顺序投影。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations

import copy
import re

from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)


from .voice_carrier import (
    plan_dialogue_lines
)

#: `shot_beats` 条目的**段标签**（`｜` 分隔；顺序即渲染顺序）
BEAT_SEG_BODY = "节拍："
BEAT_SEG_PURPOSE = "本镜信息目的："
BEAT_SEG_EVIDENCE = "原文依据："
BEAT_SEG_CARRIER = "载体："
BEAT_SEG_FACTS = "事实："
#: 已认识的段标签。**未识别**的段（如旧文书的「信息目的：」、未来的新标签）不判错，
#: 按原样保留在记录里、原样渲染回去——解析器不认识 ≠ 可以丢内容。
BEAT_SEG_TAGS = (BEAT_SEG_BODY, BEAT_SEG_PURPOSE, BEAT_SEG_EVIDENCE,
                 BEAT_SEG_CARRIER, BEAT_SEG_FACTS)
#: 节拍载体标注段前缀（`shot_beats` 条目的「｜载体：…」段，v6.138）——历史别名
_BEAT_CARRIER_TAG = BEAT_SEG_CARRIER
_BEAT_CARRIER_DIALOGUE_PREFIX = "台词"
#: 编号里允许的数字：**ASCII `0-9`**。模型写全角/上标数字都不是编号——那属于"写法非法"，
#: 要在**解析边界**返回结构化结果，而不是让 `int()` 的异常一路送出计划层。
_DIGITS = "0123456789"
def safe_decl_int(text):
    """ASCII 数字串 → `int`；空串 / 含非 ASCII 数字 / 超长 ⇒ `None`（**绝不抛异常**）.

    单源（2026-10-01 复核第 30 轮）：承载声明、节拍载体、区间上下界、`plan_refs` 引用编号、
    操作编号**共用它**。旧实现各写各的——`str.isdigit()` 对 `²` 也为真（随后 `int()` 抛
    `ValueError`），4300 位以上的数字串又超出 CPython 的 int 转换上限：两种都会把异常
    送到调用方，连契约诊断都留不下。
    """
    _s = "" if text is None else str(text)
    if not _s or any(_c not in _DIGITS for _c in _s):
        return None
    try:
        return int(_s)
    except ValueError:                         # 超长数字串（CPython 的转换上限）
        return None
def parse_beat_carrier(value) -> tuple:
    """**节拍载体值** → `("visual", None)` / `("dialogue", k)` / `("narration", k)` /
    `("invalid", None)`；**绝不抛异常**.

    单源（2026-10-01 复核第 30 轮）：`BeatRecord.carrier()` 与操作应用器
    （`outline._norm_beat_carrier`）共用它。两处各写一份必然漂移——实测操作侧按"数字前缀"
    截取，模型写的 `new_carrier="台词1-2"` 被**静默**改成 `台词1`，载体关系还被判通过。

    文法（**完整匹配**）：去掉全部空白后恰好是 `画面` / `台词<十进制k>` / `旁白<十进制k>`；
    其余（`台词1-2`、`台词1、台词2`、`歌词1`、`台词²`、超长数字）一律 `invalid`——载体是
    **唯一记录**，含糊值等于没声明。`k` 原样返回（是否越界由各调用方按自己的轴判）。
    """
    _v = "".join(str(value or "").split())
    if _v == "画面":
        return "visual", None
    for _kind, _tag in (("dialogue", "台词"), ("narration", "旁白")):
        if _v.startswith(_tag):
            _k = safe_decl_int(_v[len(_tag):])
            return (_kind, _k) if _k is not None else ("invalid", None)
    return "invalid", None
class BeatRecord:
    """`shot_beats` 单条节拍的**结构化内部记录**（`parse` ⇄ `render` **逐字往返**）.

    2026-09-27 用户决定（合并方案第 2 步）：此前节拍是「一整串靠 `｜` 拼起来的文本」，
    载体/原文依据/事实编号全靠**子串扫描**判断（`_beat_carrier` 找「载体：」、
    `_strip_beat_carrier` 删所有载体段）。这种表示下：

    - **判据依赖拼接形态**：多一个载体段、少一个，只有事后数字符串才发现；
    - **改不了**：想给一条节拍补一段事实编号，只能重新拼整串；
    - **加不了节拍**：操作只能**替换**已有条目，不能插入/拆分——而评审指出章 2 不
      收敛的根因之一正是「节拍操作表达能力不足」（改不了节拍**数量**，可承载关系缺陷
      恰恰需要「把一条节拍拆成画面 + 台词两条」或「补一条承载 D1 的节拍」）。

    故先把条目解析成记录，判据一律读记录字段（`body` / `evidence` / `carrier()` /
    `facts()`），需要落盘时再 `render()` 回现文本格式。

    **往返是逐字等价的**：`segments` 保存每个 `｜` 段的**原始文本**，`render()` 只是
    重新 `｜` 拼接——对**任意**输入 `parse(x).render() == x`（含前导空白、未识别段、
    重复段）。这一点是硬要求：`_plan_core_preserved` 用**去载体后的原字符串**比较节拍，
    解析若顺手做了规范化，就会凭空制造「核心字段被改动」而误拒合法重选。
    """

    __slots__ = ("segments",)

    def __init__(self, segments=None):
        #: `[(tag, raw)]`；`tag` = 识别到的段标签（`None` = 无标签/未识别段），
        #: `raw` = 该段的**完整原文**（含标签本身与任何前导空白）
        self.segments = [(t, r) for t, r in (segments or [])]

    # ---- 解析 / 渲染 ------------------------------------------------------
    @classmethod
    def parse(cls, text) -> "BeatRecord":
        segs = []
        for seg in str(text or "").split("｜"):
            _stripped = seg.lstrip()
            for tag in BEAT_SEG_TAGS:
                if _stripped.startswith(tag):
                    segs.append((tag, seg))
                    break
            else:
                segs.append((None, seg))
        return cls(segs)

    def render(self) -> str:
        return "｜".join(raw for _, raw in self.segments)

    @staticmethod
    def _off(raw: str, tag: str) -> int:
        """标签在段原文里的起始下标（段可能有前导空白，如 `｜ 载体：台词2`）."""
        return len(raw) - len(raw.lstrip())

    # ---- 段级访问器 ------------------------------------------------------
    def has(self, tag: str) -> bool:
        return any(t == tag for t, _ in self.segments)

    def count(self, tag: str) -> int:
        return sum(1 for t, _ in self.segments if t == tag)

    def get(self, tag: str, default: str = "") -> str:
        for t, raw in self.segments:
            if t == tag:
                return raw[self._off(raw, tag) + len(tag):]
        return default

    def set(self, tag: str, value: str) -> None:
        """改写**第一个**该标签段；不存在则追加到末尾（段序可预测）."""
        for i, (t, raw) in enumerate(self.segments):
            if t == tag:
                off = self._off(raw, tag)
                self.segments[i] = (tag, raw[:off + len(tag)] + value)
                return
        self.segments.append((tag, tag + value))

    def drop(self, tag: str) -> None:
        """删掉**所有**该标签段（`_strip_beat_carrier` 的语义：重复标注一并清掉）."""
        self.segments = [(t, raw) for t, raw in self.segments if t != tag]

    # ---- 字段访问器（判据一律读这里，不再扫字符串）------------------------
    @property
    def body(self) -> str:
        """节拍正文（`节拍：` 段，去首尾空白）."""
        return self.get(BEAT_SEG_BODY).strip()

    @property
    def purpose(self) -> str:
        """本镜信息目的（旧文书写「信息目的：」→ 未识别段，这里为空，不误判）."""
        return self.get(BEAT_SEG_PURPOSE).strip()

    @property
    def evidence(self) -> str:
        """原文依据（含引号，原样）."""
        return self.get(BEAT_SEG_EVIDENCE).strip()

    def carrier(self) -> tuple:
        """载体 → `("dialogue", k)` / `("visual", None)` / `(None, None)`（未声明）.

        **只读第一段**（与 v6.138 的原口径一致）；「写了多段」这件事由
        `count(BEAT_SEG_CARRIER) > 1` 单独判（承载关系必须是**唯一记录**）。
        未声明 = `(None, None)`：**没有契约可核 ≠ 契约被破坏**（与台词门对
        「无台词计划」的口径一致）。`载体：台词k` 的 k 取随后的整数；其余取值按画面。
        """
        if not self.has(BEAT_SEG_CARRIER):
            return None, None
        # 2026-09-30 复核 P2-1：「取前导数字、其余一律按画面」会**静默改意**——`台词1、台词2`
        # 被读成只有台词1、`台词X` 被读成画面。现在只认完整匹配的三种写法，其余
        # `("invalid", None)` 由调用方**显式报错**；「没有登记」仍是 `(None, None)`
        # （无可核 ≠ 被破坏，口径不变）。
        # 2026-10-01 复核第 30 轮：文法与数字转换**单源**在 `parse_beat_carrier`
        # ——它与操作应用器共用（两处各写一份时，操作侧的"数字前缀"截取把
        # `台词1-2` 静默改成了 `台词1`）。
        return parse_beat_carrier(self.get(BEAT_SEG_CARRIER))

    def set_carrier(self, kind, index=None) -> None:
        """按 `carrier()` 的取值口径写回载体段（`dialogue`/`narration` 需给 `index`）."""
        if kind == "dialogue" and index:
            _txt = "台词%d" % int(index)
        elif kind == "narration" and index:
            _txt = "旁白%d" % int(index)
        else:
            _txt = "画面"
        self.set(BEAT_SEG_CARRIER, _txt)

    def facts(self) -> list:
        """「事实：F1、F3」→ `[1, 3]`（无该段 → `[]`，旧计划即此形态）.

        第 3 步（事实拆到可承载粒度）会用这张表建立「事实—节拍」关系；本步只把
        字段**接进记录**（解析/渲染/往返），不新增判据。
        """
        return [int(x) for x in re.findall(r"\d+", self.get(BEAT_SEG_FACTS))]

    def set_facts(self, ids) -> None:
        _ids = [int(i) for i in (ids or [])]
        if _ids:
            self.set(BEAT_SEG_FACTS, "、".join("F%d" % i for i in _ids))
        else:
            self.drop(BEAT_SEG_FACTS)
def _beat_carrier(beat_text: str) -> tuple:
    """（历史入口，语义不变）节拍载体标注 → `("dialogue", k)` / `("visual", None)`.

    实现已迁到 `BeatRecord.carrier`——判据读记录字段，不再扫字符串。
    """
    return BeatRecord.parse(beat_text).carrier()
#: 载体声明**像什么**：可选分隔符 + `载体` + 冒号 + 合法取值。
#: 只用来判**分隔符/冒号**，取值合法性仍由 `parse_beat_carrier` 判（单一事实源）。
_BEAT_CARRIER_LIKE_RE = re.compile(
    r"(?P<delim>[｜；;|])?\s*载体\s*(?P<colon>[：:])\s*"
    r"(?P<value>画面|台词\s*\d+|旁白\s*\d+)")
def beat_carrier_format_problem(beat_text, index=None) -> dict | None:
    """节拍载体段的**格式合规**检查（只判分隔符/冒号，**不判内容或取值**）.

    为什么需要它（2026-11-10 P05 实测）：模型把 6/6 条节拍写成
    `……；载体：画面`（中文分号），而 `BeatRecord.parse()` 只按全角竖线 `｜`
    切段、只认段首 `载体：`（全角冒号）。于是解析器把整条载体声明当成正文，
    `carrier()` 返回 `(None, None)`，后面的承载检查全部报「该节拍没有标载体」——
    看到的是一连串事实承载失败，真正的原因只是分隔符写错。这里在契约层先把
    **格式**原因单独报出来，并给出可执行的改法。

    判据（与解析器**同一文法**，不另造一套）：
    - `｜` 后允许空白，再写 `载体：`（全角冒号）→ 合法；
    - `；载体：`、`;载体：`、`|载体：`、`｜载体:`、`载体：`（前面没有 `｜`）→ 非法；
    - 正文/引文里只提到「载体」但没有形如 `载体：画面|台词k|旁白k` 的声明 → 不判。

    返回 `_problem_record`（`carrier_format_invalid`）或 `None`。这是**规划期格式问题**，
    不是内容判定，也不改变 `RULE_SOURCE_FINGERPRINT`（`plan_feasibility.py` 不在
    判定指纹的源码清单里，见 `quality_issues._compute_rule_source_fingerprint`）。
    """
    from .contract_checks import _problem_record  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    _txt = str(beat_text or "")
    if "载体" not in _txt:
        return None
    for _m in _BEAT_CARRIER_LIKE_RE.finditer(_txt):
        _delim = _m.group("delim")
        _colon = _m.group("colon")
        if _delim == "｜" and _colon == "：":
            continue
        _snippet = _txt[max(0, _m.start() - 12):_m.end() + 12]
        _n = int(index) if index else None
        _path = ("shot_beats[%d].载体" % (_n - 1)) if _n else "shot_beats"
        _where = ("B%d " % _n) if _n else ""
        return _problem_record(
            "carrier_format_invalid", "beat", _n, _path,
            "%s的载体段分隔符不符合逐字格式（看到「%s」）——解析器只认 `｜载体：`："
            "`｜` 必须是全角竖线（U+FF5C），`：` 必须是全角冒号（U+FF1A）。"
            "`；载体：`、`;载体：`、`|载体：`、`｜载体:` 以及前面没有 `｜` 的 "
            "`载体：` 都不算登记；分隔符不对时整条节拍会被解析成「没有标载体」，"
            "后面所有承载检查都会失败。修法：把这条节拍末尾的载体段改成 "
            "`｜载体：画面`、`｜载体：台词k` 或 `｜载体：旁白k`"
            "（每条节拍恰好一个，放在末尾）" % (_where, _snippet),
            "规划期格式：节拍载体段必须用全角竖线 `｜` + 全角冒号 `载体：` 逐字登记；"
            "这是格式合规检查，不判内容、不判载体取值是否越界",
            fix="把载体段改写为 `｜载体：画面|台词k|旁白k`（全角竖线+全角冒号）")
    return None
def _strip_beat_carrier(beat_text: str) -> str:
    """去掉节拍条目的**所有**「｜载体：…」段——规划重选核心字段比较用（只许改载体标注）."""
    _rec = BeatRecord.parse(beat_text)
    _rec.drop(BEAT_SEG_CARRIER)
    return _rec.render()
def carrier_relation_records(beats, n_lines: int, n_narration: int = 0) -> list:
    """承载关系验收（**双向闭合**）：返回**结构化记录**（工作包 §2.2）.

    `kind` / `index` / `path` 在遍历节拍与声音条目时**当场给出**——报告层不再从
    `"B3"` / `"D2"` 这类标签串里认编号（旧写法按标签取序号，标签与轴要另判一次）。
    以下为原判据说明：

    2026-09-27 复核：规划层原先只有**单向**检查——「节拍指向已不存在的台词」
    （`beat_carrier_dangling`）。缺的两面是：

      ① **重复载体**：同一个节拍写了多个「｜载体：…」段。`_beat_carrier` 只读第一段，
         后面的被静默忽略——承载关系不是**唯一记录**，实跑出现过
         「｜载体：画面｜载体：画面」（应用器把模型自带的旧标注又追加了一遍）。
      ② **选中台词无人承载**：台词被选中却没有节拍声明承载它。后果不在计划层显形：
         生成契约里没有哪条节拍告诉模型这句放哪儿 → 成片大概率不出这句 →
         **候选层台词门**（每句必须逐字出现）整稿拒收，问题被从计划层挪到候选层。
         实跑形态：重选把 D1 换掉、又把原指向 D1 的节拍改成「载体：画面」。

    调用方：`evaluate_plan`（计划验收）、`apply_replan_ops`（重选应用后**重新验算
    整张承载关系**，不能只验算字数）。`beats` 里**一条载体标注都没有**时不判孤儿
    （旧缓存计划无可核 ≠ 被破坏，与 `beat_carrier_dangling` 同口径）。
    """
    _beats = [str(b).strip() for b in (beats or []) if str(b).strip()]
    _recs = [BeatRecord.parse(b) for b in _beats]
    # 重复载体：同一节拍写了**多个**「｜载体：…」段（承载关系不是唯一记录，
    # `carrier()` 只读第一段、后面的被静默忽略）。按**段**判定——不再数字符串里
    # 出现了几次标签（引文里提到「载体：」不算标注）。
    duplicate = [i for i, r in enumerate(_recs, 1)
                 if r.count(BEAT_SEG_CARRIER) > 1]
    orphan: list = []
    unlabeled: list = []
    if any(r.has(BEAT_SEG_CARRIER) for r in _recs):
        # 计划**带了**标注 ⇒ 承载关系是**唯一且完整**的记录：每条节拍**恰有一个**
        # 载体（2026-09-27 复核：只查「所有台词被别人覆盖」不够——允许部分节拍没有
        # 标注，等于同一份计划里两种口径混用，承载关系不再可判定）。
        # 「非法载体」（`台词1、台词2` / `台词X` / 未知值）与「没标」一样不可核：
        # 两者都必须显式失败，而不是被解析器悄悄改意后放行。
        # 旁白（`载体：旁白k`）是**合法**载体（复核第 6 轮）——它的内容核验在
        # `plan_contract_problems` / `evaluate_plan`（原文逐字 + 条目存在 + 与事实配对）。
        unlabeled = [i for i, r in enumerate(_recs, 1)
                     if r.carrier()[0] not in ("dialogue", "visual", "narration")]
        carried = set()
        carried_n = set()
        for r in _recs:
            kind, k = r.carrier()
            if kind == "dialogue" and k:
                carried.add(k)
            elif kind == "narration" and k:
                carried_n.add(k)
        orphan = [("dialogue", i) for i in range(1, int(n_lines or 0) + 1)
                  if i not in carried]
        # 2026-09-30 复核第 6 轮：旁白是**第二个**可被选中的内容序列，同样必须双向
        # 闭合——选中了旁白却没任何节拍承载它，成片里没人念，而计划层此前全绿。
        orphan += [("narration", i) for i in range(1, int(n_narration or 0) + 1)
                   if i not in carried_n]
    return _carrier_relation_records(duplicate, unlabeled, orphan)
def _carrier_relation_records(duplicate, unlabeled, orphan) -> list:
    """把承载关系判据的**原始序号**收成六字段记录（判据本身在上一函数里）."""
    from .contract_checks import _problem_record  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    _b = "承载关系：节拍 ↔ 声音条目**双向闭合**（重复载体/孤儿/未标注）"
    _out = []
    for _i in duplicate:
        _out.append(_problem_record(
            "carrier_duplicate", "beat", _i, "shot_beats[%d].载体" % (_i - 1),
            "B%d 写了多个「载体：」段——承载关系必须是唯一记录" % _i, _b))
    for _i in unlabeled:
        _out.append(_problem_record(
            "carrier_unlabeled", "beat", _i, "shot_beats[%d].载体" % (_i - 1),
            "B%d 的载体标注非法或缺席（计划带了承载契约，就必须每条都有）" % _i, _b))
    for _kind, _i in orphan:
        _axis = "narration_lines" if _kind == "narration" else "dialogue_lines"
        _lab = ("N%d" if _kind == "narration" else "D%d") % _i
        _out.append(_problem_record(
            "orphan_uncarried", _kind, _i, "%s[%d]" % (_axis, _i - 1),
            "%s 被选中却没有任何节拍承载它（成片里没人念）。保留它时须分散到不同的节拍上，各自分配承载节拍；"
            "预算不足或不再选用时可删除该声音条目，并同步撤销/重绑所有引用与钩子，"
            "仍须完整保留冻结事实与事件。一条节拍只能标**一个**声音载体；"
            "保留 k 条声音条目时须有 k 条承载节拍，不要求保留全部候选台词。"
            % _lab, _b))
    return _out
def carrier_relation_problems(beats, n_lines: int, n_narration: int = 0) -> tuple:
    """兼容转发：旧的 `(duplicate, orphan, unlabeled)` 标签清单，由记录渲染."""
    _recs = carrier_relation_records(beats, n_lines, n_narration)

    def _labels(code):
        return [("N%d" if r["kind"] == "narration"
                 else ("D%d" if r["kind"] == "dialogue" else "B%d")) % r["index"]
                for r in _recs if r["code"] == code]
    return _labels("carrier_duplicate"), _labels("orphan_uncarried"), \
        _labels("carrier_unlabeled")
VOICE_ORDER_CODE = "voice_order_conflict"
_VOICE_ORDER_BASIS = (
    "计划顺序：`dialogue_lines` 的数组次序就是 D 编号次序；生成侧按 D 号判"
    "「后位台词不得先出现」，两份顺序必须一致")
def _dialogue_carrier_order(plan) -> tuple:
    """每条台词的**唯一**承载节拍号 → `({D号: B号}, "")`；不可判时 `(None, 原因)`.

    不可判的原因**不在这里报错**：孤儿 / 重复载体 / 悬空各有既有判据
    （`carrier_relation_records` / `evaluate_plan`），这里只决定"能不能据此排序"。
    """
    if not isinstance(plan, dict):
        return None, "not_a_plan"
    _raw = plan.get("dialogue_lines")
    _lines = plan_dialogue_lines(plan)
    if not _lines:
        return None, "no_dialogue"
    # 原始数组与规范化读数条数不一致（空项/非字符串）⇒ 结构判据负责，这里不猜序号
    if not isinstance(_raw, list) or len(_raw) != len(_lines):
        return None, "dialogue_lines_shape"
    _beats = [str(b).strip() for b in (plan.get("shot_beats") or []) if str(b).strip()]
    if not _beats:
        return None, "no_beats"
    _recs = [BeatRecord.parse(b) for b in _beats]
    if not any(r.has(BEAT_SEG_CARRIER) for r in _recs):
        return None, "no_carrier_contract"      # 旧计划无可核 ≠ 被破坏
    _by_line = {i: [] for i in range(1, len(_lines) + 1)}
    for _i, _r in enumerate(_recs, 1):
        _kind, _k = _r.carrier()
        if _kind == "invalid":
            return None, "carrier_invalid"      # 既有判据报
        if _kind != "dialogue":
            continue
        if _k is None or not 1 <= _k <= len(_lines):
            return None, "carrier_dangling"     # 既有判据报
        _by_line[_k].append(_i)
    for _k, _bs in _by_line.items():
        if not _bs:
            return None, "carrier_missing"      # 孤儿：既有判据报
        if len(_bs) > 1:
            return None, "carrier_ambiguous"    # 多重承载：合法输入，不据此拒收
    return {k: v[0] for k, v in _by_line.items()}, ""
def voice_order_records(plan) -> list:
    """**数组序 vs 承载序**一致性判据：只报关系矛盾（承载次序唯一时）."""
    from .contract_checks import _problem_record  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    _order, _why = _dialogue_carrier_order(plan)
    if _order is None:
        return []
    _n = len(_order)
    _seq = [_order[i] for i in range(1, _n + 1)]
    if _seq == sorted(_seq):
        return []
    _out, _max_b, _max_i = [], 0, None
    for _i in range(1, _n + 1):
        _b = _order[_i]
        if _b < _max_b:
            _out.append(_problem_record(
                VOICE_ORDER_CODE, "dialogue", _i,
                "dialogue_lines[%d]" % (_i - 1),
                "D%d 的承载节拍是 B%d，但按数组次序它排在承载 B%d 的 D%d 之后"
                "——数组序与节拍承载序冲突" % (_i, _b, _max_b, _max_i),
                _VOICE_ORDER_BASIS))
        else:
            _max_b, _max_i = _b, _i
    return _out
def _remap_voice_index_refs(text, old_to_new) -> str:
    """声明文本里的 `台词k` 序号 → 新编号；**只换序号数字**，其余字符原样."""
    from .decl_ops import iter_decl_refs  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    _out, _pos = [], 0
    for _s, _e, _ns, _ne, _beat, _kind, _idx in iter_decl_refs(text):
        if _kind != "台词" or _idx is None or _idx not in old_to_new:
            continue
        _seg = text[_s:_e]
        _digits = list(re.finditer(r"\d+", _seg))
        if not _digits:
            continue
        _last = _digits[-1]
        _a, _b = _s + _last.start(), _s + _last.end()
        if _a < _pos:
            continue
        _out.append(text[_pos:_a])
        _out.append(str(old_to_new[_idx]))
        _pos = _b
    if not _out:
        return text
    _out.append(text[_pos:])
    return "".join(_out)
def _remap_fact_voice_refs(fact, old_to_new) -> str:
    """事实条目的「承载：」段里的 `台词k` → 新编号（正文与原文证据逐字保留）."""
    from .evidence_diag import FACT_CARRIER_SEG  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    _segs = str(fact).split("｜")
    _hit = False
    for _i, _seg in enumerate(_segs):
        if _seg.strip().startswith(FACT_CARRIER_SEG):
            _new = _remap_voice_index_refs(_seg, old_to_new)
            if _new != _seg:
                _segs[_i] = _new
                _hit = True
    return "｜".join(_segs) if _hit else str(fact)
def apply_voice_order_projection(plan) -> tuple:
    """确定性重排（唯一可确定时）：`dialogue_lines` 与全部 D 引用改到同一顺序.

    Returns `(plan, info)`；`info = {"changed", "reason", "mapping"}`。只改编号与引用，
    不改台词文本、说话人、事实正文、节拍正文/证据；不唯一或不可安全重映射时**原样返回**。
    幂等：重排后再次调用 `changed=False`。
    """
    _order, _why = _dialogue_carrier_order(plan)
    if _order is None:
        return plan, {"changed": False, "reason": _why, "mapping": {}}
    _n = len(_order)
    _seq = [_order[i] for i in range(1, _n + 1)]
    if _seq == sorted(_seq):
        return plan, {"changed": False, "reason": "already_ordered", "mapping": {}}
    _new_order = sorted(range(1, _n + 1), key=lambda i: _order[i])
    _old_to_new = {old: new for new, old in enumerate(_new_order, 1)}
    _pres = plan.get("presentation")
    if isinstance(_pres, dict) and _pres:
        _uids = _pres.get("dialogue_uids")
        if _uids is not None and (not isinstance(_uids, list) or len(_uids) != _n):
            return plan, {"changed": False, "reason": "presentation_dialogue_uids_shape",
                          "mapping": {}}
    _va = plan.get("voice_adaptations")
    if isinstance(_va, dict):
        for _e in (_va.get("entries") or []):
            if (isinstance(_e, dict) and str(_e.get("kind") or "") == "dialogue"
                    and isinstance(_e.get("index"), int)
                    and _e["index"] not in _old_to_new):
                return plan, {"changed": False, "reason": "voice_adaptation_index_unknown",
                              "mapping": {}}
    _new = copy.deepcopy(plan)
    _new["dialogue_lines"] = [plan_dialogue_lines(plan)[old - 1] for old in _new_order]
    _beats = []
    for _b in (plan.get("shot_beats") or []):
        _r = BeatRecord.parse(str(_b))
        _kind, _k = _r.carrier()
        if _kind == "dialogue" and _k in _old_to_new:
            _r.set_carrier("dialogue", _old_to_new[_k])
        _beats.append(_r.render())
    _new["shot_beats"] = _beats
    if isinstance(_new.get("required_facts"), list):
        _new["required_facts"] = [_remap_fact_voice_refs(f, _old_to_new)
                                  for f in _new["required_facts"]]
    if str(_new.get("hook_carrier") or ""):
        _new["hook_carrier"] = _remap_voice_index_refs(str(_new["hook_carrier"]),
                                                       _old_to_new)
    _va2 = _new.get("voice_adaptations")
    if isinstance(_va2, dict):
        for _e in (_va2.get("entries") or []):
            if (isinstance(_e, dict) and str(_e.get("kind") or "") == "dialogue"
                    and isinstance(_e.get("index"), int)):
                _e["index"] = _old_to_new[_e["index"]]
    _pres2 = _new.get("presentation")
    if isinstance(_pres2, dict) and isinstance(_pres2.get("dialogue_uids"), list):
        _uids = _pres2["dialogue_uids"]
        _pres2["dialogue_uids"] = [_uids[old - 1] for old in _new_order]
    # S02：台词重排后**发声语义跟着改编号**（编号是派生字段，语义是实体属性）。
    from shared.speech_execution import remap_plan_deliveries as _remap_deliveries
    _remap_deliveries(_new, {"D%d" % old: "D%d" % new for old, new in _old_to_new.items()})
    return _new, {"changed": True, "reason": "projected",
                  "mapping": {str(o): _old_to_new[o] for o in _new_order}}


_NON_VISUAL_FACT_MARKERS = (
    "期满", "考中", "未婚", "已婚", "多年", "自幼", "实则", "暗中",
    "假装", "谎称", "心想", "心中", "暗自", "以为", "得知", "听说",
    "暴富", "接掌家业", "真实身份", "隐瞒身份",
    # General habitual / past-history / negation / exception markers that
    # cannot be conveyed solely by a single silent shot's visual/motion text.
    "从不", "从未", "从来", "向来", "一向", "素来", "以往", "此前",
    "曾经", "破例", "头一回", "第一次", "唯一一次", "并非", "其实", "原来",
)


def is_pure_visual_fact_infeasible(claim: str) -> bool:
    """Single source of truth: whether a claim cannot be conveyed by pure visual carrier alone."""
    text = str(claim or "")
    return any(m in text for m in _NON_VISUAL_FACT_MARKERS)

"""Step01 plan_feasibility 拆分件：事实证据与诊断落盘：证据子句/覆盖判据/诊断选择与 JSON 投影。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations

import re

from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)


from .voice_carrier import (
    plan_dialogue_lines
)
from .voice_represent import (
    _source_norm
)

#: 事实条目里的承载段（`｜承载：B2/台词1`）。**写进计划本体**而不是只留在 ops 里，
#: 否则 `render_execution_contract` 传不给生成器（2026-09-30 复核必要条件 2）。
FACT_CARRIER_SEG = "承载："
#: 钩子「必须说出口」的**显式契约字段**（2026-09-30 复核第 4 轮 P2）.
#: 值为**逐字台词**数组，必须是 `dialogue_lines` 的子集；没有必须说出口的台词
#: （纯画面钩子 / 引文只是被提到）→ 空数组。代码不再从 `end_hook` 的自由文本里猜。
HOOK_SPOKEN_FIELD = "hook_spoken"
#: 诊断产物的**停止层**——写进产物本体，读取方按它归层，**不按文件名猜**
#: （2026-10-01 复核 P2：按文件名归层会把候选层的台词失败记成计划层失败）。
STOP_LAYER_PLAN = "plan"
STOP_LAYER_CANDIDATE = "candidate"
#: 终稿层（候选层之后的 finalize 阶段）——同一条硬门在两个层各跑一次，
#: 停止层要跟着**实际那一层**走（复核 2026-10-01：「候选／终稿诊断……被误归层」）
STOP_LAYER_FINAL = "final"
#: 旧产物（无 `stop_layer` 字段）按文件名的回退映射——**只服务于历史留档**，
#: 新产物一律以产物体内的 `stop_layer` 为准
_LEGACY_LAYER_BY_FILE = {
    "step01_plan_contract_invalid.json": STOP_LAYER_PLAN,
    "step01_plan_infeasible.json": STOP_LAYER_PLAN,
    "step01_dialogue_incomplete.json": STOP_LAYER_CANDIDATE,
    "step01_plan_transform_rejected.json": STOP_LAYER_PLAN,
}
def diagnostic_stop_layer(diag, filename: str = "") -> str:
    """诊断产物 → **真实停止层**（读取方单源）.

    优先取产物体内的 `stop_layer`（新产物都写）；旧产物没有该字段时按**文件名**回退，
    回退表只覆盖已知的三份诊断。两者都判不出 ⇒ 返回 ""（**显式未知**，不猜成某一层
    ——2026-10-01 复核：按文件名猜会把候选层的台词失败记成计划层失败）。
    """
    if isinstance(diag, dict):
        _s = str(diag.get("stop_layer") or "").strip()
        if _s:
            return _s
    return _LEGACY_LAYER_BY_FILE.get(str(filename or "").rsplit("/", 1)[-1], "")
#: 三份诊断的文件名——**统一登记**（跑批工具按它清场，见 `select_diagnostic`）.
#: 2026-10-01 复核第 11 轮：清场只删了前两份，台词诊断的旧文件仍能被当成"本轮结果"，
#: 于是把上一轮的终稿层失败报成本轮结论。
DIAGNOSTIC_FILES = (
    "step01_plan_contract_invalid.json",
    "step01_plan_infeasible.json",
    "step01_dialogue_incomplete.json",
)
#: **附属取证**（工作包 §3：拒收候选的取证包）——它不是"本轮的结论"，是**证据**。
#: 角色分工（复核第 43 轮 P3）：主诊断说结论（问题清单／预算读数），取证包给候选与基线
#: 两份计划、各自指纹与实际跑到的验收输入；但两者走**同一套**认领／归档／清场流程
#: （跑批工具消费 `DIAGNOSTIC_ARTIFACT_FILES`）——否则它不被归档、清场清不掉，
#: 后来的同名写入还会把它覆盖（实测：清场后仍留在章节目录）。
DIAGNOSTIC_EVIDENCE_FILES = (
    "step01_plan_transform_rejected.json",
)
#: 诊断类产物的**全集**（结论 + 取证）：认领／归档／清场用它；
#: 「本轮停在哪个文件」只从 `DIAGNOSTIC_FILES` 里选（主诊断才有结论角色）
DIAGNOSTIC_ARTIFACT_FILES = DIAGNOSTIC_FILES + DIAGNOSTIC_EVIDENCE_FILES
#: `written_at` 的两种已知写法（`_step01_now()` 是 `%Y-%m-%dT%H:%M:%S`，本地时区、秒级）
_DIAG_TIME_FMTS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S")
def _now_epoch(written_at):
    """诊断自报的 `written_at` → epoch 秒（判不出 → `None`，**不猜**）.

    秒级精度意味着"恰好落在运行起始同一秒之前"的旧产物仍可能通过时间判据，所以
    调用方**必须**先清场——跑批工具在启动前归档并删除 `DIAGNOSTIC_FILES`。
    """
    import time as _time
    _s = str(written_at or "").strip()
    if not _s:
        return None
    for _fmt in _DIAG_TIME_FMTS:
        try:
            return _time.mktime(_time.strptime(_s, _fmt))
        except ValueError:
            continue
    return None
def select_diagnostic(diags, *, since: float = 0.0, expect_run_id: str = "") -> dict:
    """从候选诊断里挑出**本轮**那一份，并把它的身份与停止层一起给出（读取方单源）.

    `diags` 是 `{文件名: 已读到的 dict}` 或 `((文件名, dict), …)`，按**给出顺序**取优先；
    `since` 是本轮运行的起始时刻（epoch 秒；`0` = 不知道运行边界，只按"存在"取）；
    `expect_run_id` 是本轮**请求身份**（跑批驱动先固定，见 `main._step01_run_id`）。

    返回 `{"file", "diag", "stop_layer", "run_id", "written_at", "plan_contract_version",
            "stale_files", "foreign_files", "time_conflicts", "mixed_run_ids", "reason"}`。

    **归属判据**（2026-10-01 复核第 12 轮）：
    - 给了 `expect_run_id` ⇒ **身份优先**：`run_id` 对不上的进 `foreign_files`（不采用）；
      时间**不参与取舍**，只把"身份对得上但时间看着不对"的列进 `time_conflicts` 作辅助检查；
    - 没给身份 ⇒ 退回时间判据（旧行为），判不出的进 `stale_files`。

    2026-10-01 复核第 11 轮的两处修正：
    ① **身份与停止层取自同一份**——旧实现停止层取自台词诊断、身份取自计划层诊断，
       只有台词诊断时汇总就写出"停止层=final、run_id 空、契约版本=None"；
    ② **本轮判据用产物自报的 `written_at`**，不是文件 mtime 的秒级余量——旧实现留
       2 秒余量，启动前 0.5 秒写下的上一轮诊断照样被当成本轮结果。
    `written_at` 取不到/判不出的产物**不算本轮**（身份 fail-closed，显式未知不猜）。
    """
    _items = list(diags.items()) if isinstance(diags, dict) else list(diags or ())
    _present = [(_n, _d) for _n, _d in _items if isinstance(_d, dict) and _d]
    _fresh, _stale, _foreign, _conflict = [], [], [], []
    _floor = float(int(since)) if since else 0.0
    _want = str(expect_run_id or "").strip()
    for _n, _d in _present:
        _ep = _now_epoch(_d.get("written_at"))
        if _want:
            # 身份优先：对不上就是别的轮写的（批内跨轮复用也走这条）
            if str(_d.get("run_id") or "") != _want:
                _foreign.append(_n)
                continue
            # 时间只做辅助检查：身份说"是本轮"，时间却早于本轮起点，值得显式指出
            if since and _ep is not None and _ep < _floor:
                _conflict.append(_n)
            _fresh.append((_n, _d))
            continue
        if since and (_ep is None or _ep < _floor):
            _stale.append(_n)
            continue
        _fresh.append((_n, _d))
    if not _fresh:
        _why = []
        if _foreign:
            _why.append("身份不是本轮：%s" % "、".join(sorted(_foreign)))
        if _stale:
            _why.append("陈旧：%s" % "、".join(sorted(_stale)))
        return {"file": "", "diag": {}, "stop_layer": "", "run_id": "",
                "written_at": "", "plan_contract_version": None,
                "stale_files": sorted(_stale), "foreign_files": sorted(_foreign),
                "time_conflicts": [], "mixed_run_ids": [],
                "reason": ("没有本轮诊断（%s）" % "；".join(_why) if _why
                           else "没有任何诊断产物")}
    _file, _diag = _fresh[0]
    _run_id = str(_diag.get("run_id") or "")
    _mixed = sorted(_n for _n, _d in _fresh
                    if str(_d.get("run_id") or "") and str(_d.get("run_id")) != _run_id)
    _pcv = _diag.get("plan_contract_version")
    if _pcv is None and isinstance(_diag.get("plan"), dict):
        _pcv = _diag["plan"].get("plan_contract_version")
    return {"file": _file, "diag": _diag,
            "stop_layer": diagnostic_stop_layer(_diag, _file),
            "run_id": _run_id, "written_at": str(_diag.get("written_at") or ""),
            "plan_contract_version": _pcv,
            "stale_files": sorted(_stale), "foreign_files": sorted(_foreign),
            "time_conflicts": sorted(_conflict), "mixed_run_ids": _mixed,
            "reason": ("本轮停在 %s" % _file if not _mixed
                       else "同一轮混有不同 run_id 的诊断：%s" % "、".join(_mixed))}
def _dump_diagnostic_json(path, payload, *, what: str) -> bool:
    """诊断落盘的**唯一出口**（准则 7：失败必须看得见）.

    三份诊断共用：写盘异常一律**告警**，不让任何一处再退回静默的 `except: pass`
    （2026-10-01 复核第 11 轮：台词诊断的写盘失败仍是静默的；契约诊断一度因此
    "一个字都没写出来"而没人发现）。返回是否写入成功。
    """
    from .pf_common import _log  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    try:
        from pathlib import Path
        from shared.json_io import atomic_dump_json
        atomic_dump_json(Path(path), payload, ensure_ascii=False, indent=2)
        return True
    except Exception as exc:                      # noqa: BLE001
        try:
            _log().warn("[PLAN] %s 落盘失败（%s: %s）——本次判定没有留档"
                        % (what, type(exc).__name__, exc))
        except Exception:
            pass
        return False
def _diag_identity(stop_layer: str, plan=None) -> dict:
    """诊断产物的公共身份四件套：跑批身份 + 契约版本 + **真实停止层**.

    `run_id` 取不到时留空串（显式空值，不伪造）；读取方可据此判断「这份诊断属于本轮哪一层」。
    """
    from .contract_checks import _plan_contract_version  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    from .pf_common import _log  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    _run_id, _now = "", ""
    try:
        from step01_script_gen.main import _step01_now, _step01_run_id
        _run_id = str(_step01_run_id() or "")
        _now = str(_step01_now() or "")
    except Exception as exc:                      # noqa: BLE001
        # 取不到就显式说出来：读取方把"没有 written_at"当作**不属于本轮**，静默留空
        # 会让本轮诊断被悄悄丢弃（准则 7）。
        try:
            _log().warn("[PLAN] 诊断身份取不到（%s: %s）——该诊断没有 run_id/written_at，"
                        "读取方会判它不属于本轮" % (type(exc).__name__, exc))
        except Exception:
            pass
    return {"run_id": _run_id, "written_at": _now, "stop_layer": stop_layer,
            "plan_contract_version": _plan_contract_version(plan)}
def strip_fact_carrier(fact) -> str:
    """去掉事实条目里的承载段（不变量比对用：加承载 ≠ 改了事实本体）."""
    parts = str(fact or "").split("｜")
    return "｜".join(p for p in parts if not p.strip().startswith(FACT_CARRIER_SEG))
def fact_carrier(fact) -> str:
    """取事实条目的承载声明正文（无 → ""）."""
    for p in str(fact or "").split("｜"):
        if p.strip().startswith(FACT_CARRIER_SEG):
            return p.strip()[len(FACT_CARRIER_SEG):].strip()
    return ""
def parse_carrier_decl(decl):
    """`B2/台词1` → `(2, "台词", 1)`；`B3/画面` → `(3, "画面", 0)`；
    `B2/旁白1` → `(2, "旁白", 1)`；非法 → None.

    **与重映射器同一文法**（第 28 轮复核）：整条声明去掉空白后必须**恰好是一个**引用，
    且首尾没有别的内容。判据来自 `iter_decl_refs`——这里不再有第二套正则，两边不可能
    再各说各话（旧实现自带的 `^B(数字)/(...)$` 与重映射器的空白名单漂移：`B 2/画面`
    验收接受、重映射漏认，一份合法计划被改坏）。
    """
    from .decl_ops import iter_decl_refs  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    _txt = str(decl or "")
    _refs = iter_decl_refs(_txt)
    if len(_refs) != 1:
        return None
    _a, _b_, _ns, _ne, _beat, _kind, _idx = _refs[0]
    if _txt[:_a].strip() or _txt[_b_:].strip():
        return None
    return _beat, _kind, (0 if _kind == "画面" else _idx)
def norm_carrier_text(s) -> str:
    """承载比对用归一：只留字（去空白与常见中英标点）."""
    _drop = " " + chr(9) + chr(13) + chr(10) + "，。！？、；：“”‘’「」…,.!?;:"
    return "".join(ch for ch in str(s or "") if ch not in _drop)
#: 承载「表达」判定的两个**既有**窗口——与 `shares_run` / `shares_terms` 的调用处同值，
#: 抽成具名常量只为在「逐分句覆盖」里复用同一个数：**不是新阈值**。
CARRIER_RUN = 6
CARRIER_TERMS = 2
#: 事实「原文证据」按**原文自己的标点**切分（判据的最小单位是分句）。
_FACT_CLAUSE_SPLIT = re.compile("[，。；：、！？,.;:!?]+")
def fact_evidence_text(fact) -> str:
    """事实的「原文证据」引文正文（无 → ""）——这条事实的**原文出处**."""
    from shared.fact_metadata import split_claim_evidence
    return split_claim_evidence(fact)[1]
def fact_evidence_clauses(fact) -> list:
    """「原文证据」切成**分句**（归一后保序去重）——判据逐分句过，不看整条的"有没有重合"."""
    _out: list = []
    for _c in _FACT_CLAUSE_SPLIT.split(fact_evidence_text(fact)):
        _n = norm_carrier_text(_c)
        if _n and _n not in _out:
            _out.append(_n)
    return _out
def uncovered_fact_clauses(fact, carrier_text, *, verbatim: bool) -> tuple:
    """载体**没有表达**的「原文证据」分句 → `(缺失分句, 被判分句数)`.

    「表达」用**各载体既有那条关系**，不新造阈值：
      - 逐字类（台词 / 旁白：正文按契约逐字来自原文）⇒ `shares_run`（≥`CARRIER_RUN` 字连续）；
      - 转述类（画面节拍正文）⇒ `shares_terms`（≥`CARRIER_TERMS` 个不同二字要素）。

    比该关系**自身窗口**还短的分句**不判**（逐字类 < `CARRIER_RUN` 字、转述类 < 3 字）：
    它们本来就无法被这条关系判定——跳过是"判不了"，不是"判为没表达"；跳过量由调用方可见。
    """
    _ct = norm_carrier_text(carrier_text)
    _missing: list = []
    _judged = 0
    _floor = CARRIER_RUN if verbatim else 3
    for _c in fact_evidence_clauses(fact):
        if len(_c) < _floor:
            continue
        _judged += 1
        _hit = (shares_run(_c, _ct, CARRIER_RUN) if verbatim
                else shares_terms(_c, _ct, CARRIER_TERMS))
        if not _hit:
            _missing.append(_c)
    return _missing, _judged
_ELISION_RE = re.compile(r"……|…|\.{3,}")
def fact_evidence_noncontiguous(fact, novel_text: str) -> str:
    """「原文证据」是否用省略号跨过原文中间内容（返回说明；空串 = 连续/判不了）.

    为什么需要这条：模型会把两句相隔很远的原文用省略号拼成一条证据
    （「…十六岁接手家业……如今已跻身十大豪门…」）。逐字承载（台词/旁白）只能
    取一段连续原文，这种事实无论改哪条旁白都只能覆盖一半；而修订协议又冻结
    事实正文——不在这里拦，就会白烧修订单并把整章停在计划层（2026-11-10 实测）。

    判定：归一后整段证据能在原文里连续找到 = 连续（原文自带的省略号也算连续）；
    否则按省略号拆开，各段按顺序都能在原文找到且中间隔着原文 = 非连续。
    任一段找不到 = 判不了，交既有的逐字/来源检查（不在这里重复报）。
    """
    _ev = fact_evidence_text(fact)
    if not _ev:
        return ""
    # 没有省略号就没有「跨段拼接」这回事（逐字/来源由既有检查负责）；先做这一条
    # 既准确又避免为每条事实扫一遍 12MB 原文。
    if not _ELISION_RE.search(_ev):
        return ""
    # 快路径：证据本来就该逐字来自原文，先在**原文**上直接找（12MB 原文归一化
    # 一次要几十毫秒，每个事实都做会把整轮验收拖慢一个量级）。
    _novel = str(novel_text or "")
    _ev_raw = _ev.strip()
    if not _novel or not _ev_raw:
        return ""
    # 整段证据（含原文自带的省略号）本身就是连续原文 ⇒ 连续。
    if _ev_raw in _novel:
        return ""
    _parts_raw = [p.strip() for p in _ELISION_RE.split(_ev) if p.strip()]
    if not _parts_raw:
        return ""
    if len(_parts_raw) == 1:
        return "" if _parts_raw[0] in _novel else ""
    _pos = []
    _cur = 0
    _ok_raw = True
    for _p in _parts_raw:
        _i = _novel.find(_p, _cur)
        if _i < 0:
            _ok_raw = False
            break
        _pos.append((_i, _i + len(_p)))
        _cur = _i + len(_p)
    if _ok_raw:
        _gap = _pos[-1][0] - _pos[0][1]
        if _gap <= 0:
            return ""
        return "用省略号跨过了原文中间约 %d 字（证据不是一段连续原文）" % _gap
    # 慢路径：原文/证据有标点或空白差异时才归一化重判（判不了就不在这里报）。
    _n = _source_norm(_novel)
    _e = _source_norm(_ev)
    if not _n or not _e:
        return ""
    if _e in _n:
        return ""
    _parts = [p for p in (_source_norm(x) for x in _ELISION_RE.split(_ev)) if p]
    if len(_parts) < 2:
        return ""
    _pos = []
    _cur = 0
    for _p in _parts:
        _i = _n.find(_p, _cur)
        if _i < 0:
            return ""
        _pos.append((_i, _i + len(_p)))
        _cur = _i + len(_p)
    _gap = _pos[-1][0] - _pos[0][1]
    if _gap <= 0:
        return ""
    return "用省略号跨过了原文中间约 %d 字（证据不是一段连续原文）" % _gap
def _incomplete_reason(i, what, carrier_text, missing):
    """部分缺失的**统一文案**（三种载体共用，只有「什么载体」不同）.

    ⚠️ **建议的修法必须与接口能力一致**（R3）：原型文案写的是「表达不了就把它**拆成两条
    事实**」，而**没有任何一轮接口能改事实正文**——`ops` 没有事实正文编辑能力，
    `plan_revision.v2` 把 `frozen_facts[].claim` 显式冻结。给出做不到的建议，模型照做就
    必然被拒收（实测：模型按建议拆了事实，下一轮被「核心字段被改动」打回，白费一轮）。
    正确的建议是**拆载体、保留同一 fact_uid**：让另一个载体（另一条台词、旁白，或新模式
    下的画面/卡片）去承接剩下的主张。
    """
    return ("F%d 声明的承载%s只表达了这条事实的**一部分**——它的「原文证据」里这几处"
            "没有任何正文表达：%s（该载体正文：「%s」）——修法是**换/加一个载体去承接"
            "剩下的主张**（另一个台词/旁白，或新模式下的画面/文字卡），"
            "并把 F%d 的承载改指向它；**不要拆事实**（正文主张是冻结的，"
            "本轮接口没有任何一条能改它）" % (i, what, "；".join(missing),
                                              str(carrier_text)[:24], i))
def shares_run(a, b, n: int = 6) -> bool:
    """两段文本是否有 **≥n 字的连续公共子串**——**两侧都是原文原句**时用（事实↔台词）.

    用于「这条事实与**选中的那句台词**是不是同一件事」：台词是逐字摘的原文，事实的
    「原文证据」也是逐字引文，故连续命中是有意义的判据。

    ⚠️ 2026-09-30 复核：**不许有「包含即通过」的捷径**。旧实现先判 `a in b or b in a`
    就返回 True，于是两字台词「杨旭」——它当然是事实文本的子串——能绕过 6 字要求。
    现在统一按「存在长度 ≥ n 的连续公共子串」判，短于 n 的一侧必然不通过。
    """
    _a, _b = norm_carrier_text(a), norm_carrier_text(b)
    if len(_a) < n or len(_b) < n:
        return False
    return any(_a[i:i + n] in _b for i in range(len(_a) - n + 1))
def carrier_terms(text, n: int = 2) -> set:
    """承载比对用的「要素」：**字序列上的 n 字片段**（默认 2 字）."""
    _t = norm_carrier_text(text)
    return {_t[i:i + n] for i in range(len(_t) - n + 1)}
def shares_terms(a, b, need: int = 2) -> bool:
    """两段文本是否共享 **≥need 个不同的二字要素**——**转述 vs 引文**时用（事实↔画面节拍）.

    为什么不用「连续公共子串」：节拍正文是**转述**（"黄昏水湾，杨旭吹箫、听香撑伞立于
    船头"），与原文引文的连续交集实测只有 2-3 字（2026-09-30 归档计划实测：ch1
    3/6 条事实的最长交集 ≤3 字），拿 ≥6 字判会把**合法承载**一起拒收。二字要素
    则稳定：上例共享「杨旭／听香／水湾」三个要素。

    复核反例（必须拒收）仍被拦住：F2「四年前四人奉命离开应天府潜入青州」↔ 只写
    「四人围桌喝茶」的画面节拍，只共享「四人」**一个**要素。
    """
    _a, _b = carrier_terms(a), carrier_terms(b)
    if not _a or not _b:
        return False
    return len(_a & _b) >= int(need)
#: 「原文依据/原文证据/end_hook」里的引文。**提示词**固定要求全角 “ ”，但**模型实际会**
#: 用 ‘ ’、" "、「 」甚至只给一个开引号（2026-09-29 章 2 实测：引文 12 字在原文里
#: 逐字存在（idx 2551），却因为写成 ‘吃的灯草灰，放的轻巧屁！ 被 `findall` 一个都
#: 没抓到 → 判「逐字核不过」→ **整批重选操作丢弃**（含能修好超时的台词替换）→
#: 计划永远不可行）。这里把常见引号风格都认下来，并允许**未闭合**的开引号（截到
#: 「｜」/「|」或行尾）。**证据标准不变**：仍是 ≥8 字连续逐字命中。
_EVIDENCE_QUOTE = re.compile(
    '[“"‘「『]'
    '([^”"’」』]{4,})'
    '[”"’」』]'
    '|'
    '[“"‘「『]'
    '([^”"’」』｜|]{4,})'
)
#: 一个引号都没有时的回退：取「原文依据/原文证据」标签后的整段（截到 ｜ / 行尾）。
#: 2026-11-06 实跑：r6 把整条节拍串粘进依据且**没打引号**，`findall` 一个都没抓到 ⇒
#: 判「原文依据逐字核不过」⇒ 整轮重选被丢弃，额度耗尽。这里**只放宽"有没有引号"**；
#: 取出的文本仍要过调用方 `_hit` 的 ≥8 字连续逐字闸，"证据是否逐字"不放宽。
_UNTAGGED_EVIDENCE = re.compile(r"(?:原文依据|原文证据)[：:]\s*([^｜|\n]{4,})")
_QUOTE_PAIRS = {
    "“": "”",
    "‘": "’",
    "「": "」",
    "『": "』",
    '"': '"',
}
_QUOTE_CLOSERS = frozenset(_QUOTE_PAIRS.values())


def _peel_outer_wrapper_quote(text: str) -> tuple[str, bool]:
    """Peel a single outer wrapper quote pair only if it encloses the whole string."""
    s = str(text or "").strip()
    if len(s) < 2:
        return s, False
    opener = s[0]
    closer = _QUOTE_PAIRS.get(opener)
    if not closer or s[-1] != closer:
        return s, False
    if opener == closer:
        inner = s[1:-1]
        if opener not in inner and any(ch in _QUOTE_PAIRS for ch in inner):
            return inner.strip(), True
        return s, False
    depth = 0
    for idx, ch in enumerate(s):
        if ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                if idx == len(s) - 1:
                    inner = s[1:-1].strip()
                    if any(qch in _QUOTE_PAIRS for qch in inner):
                        return inner, True
                return s, False
    return s, False


def parse_evidence_quotes(text, *, min_norm_len: int = 2) -> list[dict]:
    """R10.10-W3 P1: single authoritative quote-span parser (pure char scan, zero regex).

    Returns list of dicts: ``{"text", "norm", "closed", "start", "end"}``.
    - Properly pairs ``“”`` / ``‘’`` / ``「」`` / ``『』`` / ``""``.
    - Supports short complete utterances (``min_norm_len=2``, e.g. ``“住嘴！”``).
    - Marks unclosed opening quotes with ``closed=False`` so callers never grant
      dialogue boundary exemptions to malformed/unclosed quotes.
    """
    src, _peeled = _peel_outer_wrapper_quote(str(text or ""))
    spans: list[dict] = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        closer = _QUOTE_PAIRS.get(ch)
        if not closer:
            i += 1
            continue
        start = i
        j = i + 1
        depth = 1
        found_end = -1
        while j < n:
            cur = src[j]
            if cur == closer:
                depth -= 1
                if depth == 0:
                    found_end = j
                    break
            elif opener_match := (closer != ch and cur == ch):
                if opener_match:
                    depth += 1
            j += 1
        if found_end >= 0:
            inner = src[start + 1:found_end].strip()
            norm = norm_carrier_text(inner)
            if len(norm) >= min_norm_len:
                spans.append({
                    "text": inner,
                    "norm": norm,
                    "closed": True,
                    "start": start,
                    "end": found_end + 1,
                })
            i = found_end + 1
        else:
            tail_end = n
            for sep in ("｜", "|", "\n"):
                pos = src.find(sep, start + 1)
                if pos >= 0 and pos < tail_end:
                    tail_end = pos
            inner = src[start + 1:tail_end].strip()
            norm = norm_carrier_text(inner)
            if len(norm) >= min_norm_len:
                spans.append({
                    "text": inner,
                    "norm": norm,
                    "closed": False,
                    "start": start,
                    "end": tail_end,
                })
            i = tail_end + 1
    return spans


def is_complete_short_dialogue_quote(voice_text: str, evidence: str) -> bool:
    """True iff `voice_text` exactly matches a properly closed quote span in `evidence`."""
    v_norm = norm_carrier_text(voice_text)
    if len(v_norm) < 2 or not str(evidence or "").strip():
        return False
    return any(
        sp["closed"] and sp["norm"] == v_norm
        for sp in parse_evidence_quotes(evidence, min_norm_len=2)
    )


def evidence_quotes(text) -> list:
    """取出「原文依据/原文证据/end_hook」里的引文正文（成对引号或未闭合开引号）.

    没有任何引号时回退到**标签后的整段**（截到 `｜` / 行尾）。
    """
    _src = str(text or "")
    out = [sp["text"] for sp in parse_evidence_quotes(_src, min_norm_len=2) if sp["text"]]
    if out:
        return out
    _fb = _UNTAGGED_EVIDENCE.search(_src)
    if _fb:
        _q = _fb.group(1).strip().strip("“”\"'‘’「」『』")
        if _q:
            out.append(_q)
    return out
def hook_spoken_lines(plan) -> list:
    """`hook_spoken` 字段的规范化读数（非法/空条目一律丢弃，保序去重）.

    字段缺失 → `[]`（钩子没有必须说出口的台词）。字段**存在但形态非法**由
    `plan_contract_problems` 显式报错，这里只做读数（读数不许抛异常）。
    """
    _v = (plan or {}).get(HOOK_SPOKEN_FIELD) if isinstance(plan, dict) else None
    if isinstance(_v, str):          # 单句写成裸字符串：按一句读（schema 要求数组）
        _v = [_v] if _v.strip() else []
    if not isinstance(_v, list):
        return []
    out: list = []
    for _x in _v:
        if isinstance(_x, str) and _x.strip() and _x.strip() not in out:
            out.append(_x.strip())
    return out
def hook_spoken_quotes(plan) -> list:
    """钩子**要求说出口**的台词 = 计划契约字段 `hook_spoken`（2026-09-30 复核第 4 轮）.

    旧实现靠「说话标记关键词 + 引文前 8 字窗口」从 `end_hook` 的自由文本里**猜**哪句
    必须说出口。复核给了三个当场可复现的反例（引导语落在窗口外 / 引文里自带「问」字 /
    两句共用一句引导语），结论是这类判据换多少启发式都还是猜。通用做法是把这件事
    **写成契约字段**：规划层显式声明，代码只核验——
      · 原文：`hook_spoken` 必须是 `dialogue_lines` 的子集，而后者已过逐字核验；
      · 选用台词：整句在 `dialogue_lines` 里（`hook_carried_line`）；
      · 承载关系：`hook_carrier` 必须为它声明承载节拍，且与该节拍自己的载体标注一致。
    """
    return hook_spoken_lines(plan)
def hook_carried_line(plan, quote=None) -> int:
    """`hook_spoken` 里这一句在 `dialogue_lines` 里的编号（**整句相等**）；不在 → 0.

    2026-09-30 复核第 5 轮 P2-3：旧实现用**子串包含**（`_q in _l`），于是声明
    「拿主意」能匹配完整台词「拿主意？拿什么主意？」——与「逐字台词、必须是
    `dialogue_lines` 的子集」这条契约不一致（等于又给了「只说开头几个字」一条生路）。
    现在按**完整台词**比对（只做空白/标点归一）。

    不给 `quote` 时按第一条要求说出口的台词（历史调用点的语义）。
    """
    _q = norm_carrier_text(quote if quote is not None else
                           (hook_spoken_quotes(plan) or [""])[0])
    if not _q:
        return 0
    for _i, _line in enumerate(plan_dialogue_lines(plan), 1):
        if norm_carrier_text(_line) == _q:
            return _i
    return 0
def hook_spoken_quote(plan) -> str:
    """（历史入口）`end_hook` 要求说出口的**第一条**引文；未要求 → ""."""
    _qs = hook_spoken_quotes(plan)
    return _qs[0] if _qs else ""


_VOICE_EVIDENCE_CLAUSE_SPLIT = re.compile(r"[，。；：、！？,.;:!?]+")
_VOICE_EVIDENCE_SENTENCE_ENDS = frozenset("。！？!?…")
_VOICE_EVIDENCE_WRAPPERS = " \t\r\n“”‘’「」『』\"'()（）"
_VOICE_EVIDENCE_MIN_PREFIX = 3
_VOICE_EVIDENCE_MIN_MID_CLAUSE_PREFIX = 2
_VOICE_EVIDENCE_MAX_FRAGMENT_CLAUSE = 4
_VOICE_LOGICAL_MARKERS = (
    "不是", "没有", "并未", "并非", "未曾", "不能", "不可", "不得",
    "如果", "若是", "假如", "倘若", "除非", "虽然", "尽管", "但是",
    "可是", "然而", "否则", "不", "没", "未", "非", "无", "别", "莫", "勿", "却",
)


def _norm_projection(text: str) -> tuple[str, list[int]]:
    kept: list[str] = []
    offsets: list[int] = []
    for pos, ch in enumerate(text):
        if norm_carrier_text(ch):
            kept.append(ch)
            offsets.append(pos)
    return "".join(kept), offsets


def _discarded_drops_logical_marker(discarded: str, claim: str,
                                    retained_joined: str,
                                    *, boundary_neighbor: str = "",
                                    is_prefix: bool = True) -> bool:
    """有事实依据的否定/条件等逻辑标记丢失（不受一般前缀长度门槛限制）.

    除整句缺失外，专门拦截「截断边界直接切开否定谓词」的情形（如 `不|准许…不合格`），
    不因保留正文其他位置出现同一否定字而误放行。
    """
    if not claim:
        return False
    if is_prefix and discarded and boundary_neighbor:
        stripped = discarded.rstrip(_VOICE_EVIDENCE_WRAPPERS)
        if stripped == discarded.rstrip():
            for marker in _VOICE_LOGICAL_MARKERS:
                if stripped.endswith(marker) and marker in claim:
                    return True
    for marker in _VOICE_LOGICAL_MARKERS:
        if marker not in claim or marker not in discarded:
            continue
        if marker not in retained_joined:
            return True
        pos = 0
        while True:
            idx = discarded.find(marker, pos)
            if idx < 0:
                break
            tail = norm_carrier_text(discarded[idx + len(marker):])
            if tail:
                phrase = marker + tail[:1]
                if phrase in claim and phrase not in retained_joined:
                    return True
            pos = idx + len(marker)
    return False


def _discarded_drops_claim(discarded: str, claim: str, missing_claim_terms: set,
                           retained_joined: str,
                           *, boundary_neighbor: str = "",
                           is_prefix: bool = True) -> bool:
    """被截掉的前/后文是否带走了支撑 claim 却未被保留载体覆盖的要素或逻辑标记."""
    if not claim:
        return False
    if _discarded_drops_logical_marker(
        discarded, claim, retained_joined,
        boundary_neighbor=boundary_neighbor, is_prefix=is_prefix,
    ):
        return True
    if missing_claim_terms:
        hit_terms = carrier_terms(discarded) & missing_claim_terms
        if len(hit_terms) >= CARRIER_TERMS:
            return True
    return False


def evaluate_quote_truncation(carriers: list[tuple[str, int, str, str]],
                              claim: str, quote: str) -> list[dict]:
    """对称检查声载体相对原文证据 quote 的前段/后段截断（候选与验收共用唯一判据）.

    carriers: `[(kind, idx, text, normalized), ...]`。
    返回命中截断的载体条目列表：`[{"kind", "idx", "text", "side", "discarded"}]`。
    """
    q_norm, offsets = _norm_projection(quote)
    if not q_norm:
        return []
    hits = [
        (q_norm.find(normalized), len(normalized), kind, idx, text)
        for kind, idx, text, normalized in carriers
        if normalized in q_norm
    ]
    if not hits:
        return []

    retained_joined = "\n".join(text for _k, _i, text, _n in carriers)
    expected_claim_terms = (
        (carrier_terms(claim) & carrier_terms(quote)) if claim else set()
    )
    missing_claim_terms = expected_claim_terms - carrier_terms(retained_joined)

    out: list[dict] = []
    seen_hits: set[tuple[str, int, str]] = set()

    first_start = min(start for start, _ln, _k, _i, _t in hits)
    if first_start > 0:
        raw_prefix = quote[:offsets[first_start]]
        first_hits = [h for h in hits if h[0] == first_start]
        retained_head = norm_carrier_text(quote[offsets[first_start]:])
        marker_lost = _discarded_drops_logical_marker(
            raw_prefix, claim, retained_joined,
            boundary_neighbor=retained_head, is_prefix=True,
        )
        clauses = _VOICE_EVIDENCE_CLAUSE_SPLIT.split(raw_prefix)
        clause_norms = [norm_carrier_text(c) for c in clauses]
        substantive = (
            any(len(cn) >= _VOICE_EVIDENCE_MIN_PREFIX for cn in clause_norms)
            if len(clauses) > 1
            else len(norm_carrier_text(raw_prefix)) >= _VOICE_EVIDENCE_MIN_MID_CLAUSE_PREFIX
        )
        if marker_lost or substantive:
            tail = raw_prefix.rstrip(_VOICE_EVIDENCE_WRAPPERS)
            mid_sentence = (
                bool(tail)
                and tail[-1] not in _VOICE_EVIDENCE_SENTENCE_ENDS
                and tail[-1] not in "：:"
            )
            claim_missing = marker_lost or _discarded_drops_claim(
                raw_prefix, claim, missing_claim_terms, retained_joined,
                boundary_neighbor=retained_head, is_prefix=True,
            )
            fragment_start = any(
                len(norm_carrier_text(_VOICE_EVIDENCE_CLAUSE_SPLIT.split(str(t))[0]))
                <= _VOICE_EVIDENCE_MAX_FRAGMENT_CLAUSE
                for _s, _ln, _k, _i, t in first_hits
            )
            if claim_missing or (
                mid_sentence and fragment_start
                and any(len(cn) >= CARRIER_RUN for cn in clause_norms)
            ):
                for _s, _ln, kind, idx, carrier_text in first_hits:
                    if (kind, idx, "prefix") not in seen_hits:
                        seen_hits.add((kind, idx, "prefix"))
                        out.append({
                            "kind": kind, "idx": idx, "text": carrier_text,
                            "side": "prefix", "discarded": raw_prefix,
                        })

    last_end = max(start + length for start, length, _k, _i, _t in hits)
    if last_end < len(q_norm):
        raw_suffix = quote[offsets[last_end - 1] + 1:]
        last_hits = [h for h in hits if h[0] + h[1] == last_end]
        marker_lost = _discarded_drops_logical_marker(raw_suffix, claim, retained_joined)
        clauses = _VOICE_EVIDENCE_CLAUSE_SPLIT.split(raw_suffix)
        clause_norms = [norm_carrier_text(c) for c in clauses]
        substantive = (
            any(len(cn) >= _VOICE_EVIDENCE_MIN_PREFIX for cn in clause_norms)
            if len(clauses) > 1
            else len(norm_carrier_text(raw_suffix)) >= _VOICE_EVIDENCE_MIN_MID_CLAUSE_PREFIX
        )
        if marker_lost or substantive:
            head = raw_suffix.lstrip(_VOICE_EVIDENCE_WRAPPERS)
            mid_sentence = bool(head) and head[0] not in _VOICE_EVIDENCE_SENTENCE_ENDS
            claim_missing = marker_lost or _discarded_drops_claim(
                raw_suffix, claim, missing_claim_terms, retained_joined,
            )
            fragment_end = False
            for _s, _ln, _k, _i, t in last_hits:
                t_clauses = [
                    norm_carrier_text(c)
                    for c in _VOICE_EVIDENCE_CLAUSE_SPLIT.split(str(t))
                ]
                t_clauses = [c for c in t_clauses if c]
                if t_clauses and len(t_clauses[-1]) <= _VOICE_EVIDENCE_MAX_FRAGMENT_CLAUSE:
                    fragment_end = True
                    break
            if claim_missing or (
                mid_sentence and fragment_end
                and any(len(cn) >= CARRIER_RUN for cn in clause_norms)
            ):
                for _s, _ln, kind, idx, carrier_text in last_hits:
                    if (kind, idx, "suffix") not in seen_hits:
                        seen_hits.add((kind, idx, "suffix"))
                        out.append({
                            "kind": kind, "idx": idx, "text": carrier_text,
                            "side": "suffix", "discarded": raw_suffix,
                        })
    return out


def voice_carrier_truncation_reason(text: str, claim: str, evidence: str) -> str:
    """单条声音候选与一条绑定事实 `(claim, evidence)` 的完整性校验（与验收同源）."""
    normalized = norm_carrier_text(text)
    if not normalized or not str(evidence or "").strip():
        return ""
    carriers = [("candidate", 1, str(text or ""), normalized)]
    quotes = [str(q).strip() for q in evidence_quotes(evidence) if str(q).strip()]
    if not quotes:
        quotes = [str(evidence).strip()]
    for quote in quotes:
        hits = evaluate_quote_truncation(carriers, str(claim or ""), quote)
        if hits:
            return hits[0]["side"]
    return ""


def _locate_evidence_paragraphs(
    novel_text: str,
    evidence_anchors: list[str] | None,
    *,
    paragraph_radius: int = 2,
) -> str:
    """Locate local paragraph window around each evidence anchor (pure string ops).

    Includes ``±paragraph_radius`` non-empty paragraphs around each hit so a
    multi-paragraph backstory/dialogue block stays in scope (preventing shortened
    evidence from dropping an adjacent paragraph) while filtering distant
    cross-chapter 2-gram noise. Falls back to ``novel_text`` if no anchor hits.
    """
    anchors = [norm_carrier_text(a) for a in (evidence_anchors or ()) if str(a or "").strip()]
    anchors = [a for a in anchors if a]
    if not anchors:
        return novel_text
    non_empty = [ln for ln in novel_text.splitlines() if ln.strip()]
    if not non_empty:
        return novel_text
    norm_lines = [norm_carrier_text(ln) for ln in non_empty]
    matched_idx: set[int] = set()
    joined_parts: list[str] = []
    spans: list[tuple[int, int, int]] = []
    cursor = 0
    for idx, nln in enumerate(norm_lines):
        if nln:
            spans.append((cursor, cursor + len(nln), idx))
            joined_parts.append(nln)
            cursor += len(nln)
    joined_text = "".join(joined_parts)
    for anchor in anchors:
        line_hits = [idx for idx, nln in enumerate(norm_lines) if nln and anchor in nln]
        if line_hits:
            matched_idx.update(line_hits)
            continue
        start = 0
        while joined_text:
            pos = joined_text.find(anchor, start)
            if pos < 0:
                break
            end = pos + len(anchor)
            for sp_start, sp_end, idx in spans:
                if sp_end > pos and sp_start < end:
                    matched_idx.add(idx)
            start = pos + 1
    if not matched_idx:
        return novel_text
    radius = max(0, int(paragraph_radius))
    window_idx: set[int] = set()
    for idx in matched_idx:
        for j in range(max(0, idx - radius), min(len(non_empty), idx + radius + 1)):
            window_idx.add(j)
    return "\n".join(non_empty[idx] for idx in sorted(window_idx))


def evaluate_claim_voice_coverage(
    claim: str,
    carrier_texts: list[str],
    novel_text: str = "",
    *,
    excluded_terms: set[str] | None = None,
    evidence_anchors: list[str] | None = None,
) -> list[str]:
    """R10.10-V-B2 (V2) / R10.10-W2: detect novel-grounded substantive claim terms missing from bound voices.

    Guards against the shortened-evidence false-pass loophole where `evidence` is
    contracted to match a truncated quote while `claim` still requires dropped content.
    When `evidence_anchors` are supplied, narrows the reference text to the paragraph(s)
    containing those anchors so unrelated cross-paragraph 2-gram collisions do not create
    unsolvable false positives.
    """
    claim_terms = carrier_terms(claim or "")
    if not claim_terms:
        return []
    excl = set(excluded_terms or ())
    ref_text = (
        _locate_evidence_paragraphs(novel_text, evidence_anchors)
        if (novel_text or "").strip() and evidence_anchors
        else novel_text
    )
    expected = (claim_terms & carrier_terms(ref_text)) if (ref_text or "").strip() else set()
    if excl:
        # Exclude speaker/character names (which normally appear as "我"/"你" in dialogue).
        expected = {t for t in expected if t not in excl and not any(t in ex for ex in excl)}
    if len(expected) < 3:
        return []
    covered = carrier_terms("\n".join(str(t or "") for t in (carrier_texts or ())))
    missing = sorted(expected - covered)
    # Require >= 2 missing novel-grounded terms and < 60% coverage to avoid false positives.
    if len(missing) >= 2 and (len(expected) - len(missing)) / len(expected) < 0.6:
        return missing
    return []

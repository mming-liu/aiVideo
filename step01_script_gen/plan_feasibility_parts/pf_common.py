"""Step01 plan_feasibility 拆分件：跨 part 共享的基础（预算带/异常/计划引用归一/logger 辅助）。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations


from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)


from .voice_carrier import (
    VOICE_KIND_DIALOGUE,
    plan_dialogue_lines
)
from .voice_represent import (
    _line_forms,
    _match_forms,
    shadowed_dialogue_map
)
from .beat_carrier import (
    BeatRecord
)
from .contract_checks import (
    check_event_contract,
    coerce_ref_index
)

# 计划里"可核算"所必需的字段（缺任意一个 → 不可评估 → fail-closed）
_REQUIRED_PLAN_FIELDS = ("dialogue_lines", "shot_beats")
# 原文核验的标点归一化集合（与 `validation._check_grounding` 同族，另含直角引号/书名号）
# ⚠️ **成对收录**（2026-10-10 真实闭环实测）：原先只收 `“”` 与 ASCII `'`，**漏了中文单引号
# `‘’`** ⇒ 模型把原文的 `"噗"` 回成 `'噗'` 时，来源轴逐字门判"非逐字"（其余 51 字逐字相同），
# 真实修订闭环因此卡在来源轴。归一化集是**共用判据**（来源轴 span 门 + 展示侧落点定位），
# 引号风格差异不应改变"逐字"结论。
_PUNCT_CHARS = '，。！？；：、—,!?:;“”"\'‘’（）()「」『』《》〈〉'
def budget_band() -> tuple:
    """本集时长预算区间 `(min, max)` —— 唯一事实源在 `validation_parts.duration_standard` 的红果标准."""
    from step01_script_gen.validation_parts.duration_standard import (
        _REDGUO_DURATION_MAX, _REDGUO_DURATION_MIN)
    return float(_REDGUO_DURATION_MIN), float(_REDGUO_DURATION_MAX)
class PlanInfeasibleError(Exception):
    """计划在生成前即判定不可行／无法验算（装不进预算 / 缺计划 / 台词无原文依据）.

    **刻意不继承 `RuntimeError`**（用户 2026-09-25 收口）：候选生成的重试循环用
    `except RuntimeError` 表示"生成失败→换个候选/再试一次"，而计划不可行**不是**生成
    失败——它必须直接终止、零次候选生成。继承 `RuntimeError` 会让它被那条分支按
    "重试"语义处理（收口前实测：不可行计划被重试 `SCRIPT_PARSE_RETRIES` 次）。
    """

    #: 供调用方/测试识别"这是规划层结论，不是生成失败"
    is_plan_verdict = True
class DialogueIncompleteError(Exception):
    """候选层**台词完整性硬门**：计划选用的台词在稿件里破损（截断／跨镜句中拆散）.

    2026-09-26（工作包 sunny-kindling-wilkinson）：09-26 02:30 实跑 BLOCK 的根因是
    「选材台词被拆镜截断 → 审计报 `truncated_text` → 唯一正确修复字段是
    `narration_segment`（锁定字段）→ 绑定闸门 `locked_changed` 拒收 → 零改善即
    BLOCK」——缺陷的 curing 点放错了层。本门把台词完整性提前到候选层：破损稿
    **在被送进 BEST-GUARD／提交门之前**就被判不合格。

    **刻意不继承 `RuntimeError`**（与 `PlanInfeasibleError` 同一哲学）：这不是
    "生成失败→按重试语义吞掉"的故障——它带**内容结论**（哪些台词破损），调用方
    必须把它与 LLM 调用失败区分报告。
    """

    #: 供调用方/测试识别"这是台词完整性结论"
    is_dialogue_verdict = True

    def __init__(self, message: str, broken_batches=None):
        super().__init__(message)
        #: 每个破损候选的 broken 明细（list[list[dict]]），供诊断与日志
        self.broken_batches = list(broken_batches or [])
class DialogueGateError(DialogueIncompleteError):
    """台词完整性门**自身异常**（检查故障），不是「稿件台词破损」的内容结论.

    v6.135 五审（2026-09-26）：纯门故障（如净化器 `sanitize_narration` 抛错）不得
    顶着 `DialogueIncompleteError` 的类名把检查故障归为稿件不完整——顶层结论必须
    随实际失败类型区分（诊断 conclusion=dialogue_gate_error，见
    `dump_dialogue_incomplete`）。继承父类：既有 `except DialogueIncompleteError`
    与 `is_dialogue_verdict` 识别不受影响；混合失败（破损+门异常）仍抛父类，
    各类计数留在 attempt_stats。
    """
import logging as _logging  # noqa: F401
_LOG = _logging.getLogger(__name__)
def normalize_plan_refs(script: dict, plan) -> int:
    """按**实际旁白落点**校正 `plan_refs`（B↔D 确定性归一，2026-11-07）.

    判据（P1-5）：台词 Dk 在哪一镜被**说出来**，那一镜就必须声明 `lines` 含 k、
    `beats` 含承载它的 `载体：台词k` 那条节拍；没说出 Dk 的镜头则不许声明 k。

    模型经常漏填/错填这两个数字（run18/run19 的 `plan_refs_pairing_broken` 全部
    来自此），而「文本里到底说了哪句」是可确定性定位的——声明必须跟着文本走，
    不能让一次填表失误作废整份候选。只改声明，不改任何正文。

    Returns: 改动计数（0 = 无需校正）。
    """
    try:
        shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
        lines = plan_dialogue_lines(plan)
        beats = [str(b) for b in ((plan or {}).get("shot_beats") or [])]
    except Exception:
        return 0
    if not shots or not lines:
        return 0
    _carrier: dict = {}
    for _i, _b in enumerate(beats, 1):
        try:
            _kind, _k = BeatRecord.parse(_b).carrier()
        except Exception:
            continue
        if _kind == VOICE_KIND_DIALOGUE and _k:
            try:
                _carrier.setdefault(int(_k), _i)
            except (TypeError, ValueError):
                continue
    if not _carrier:
        return 0
    _spoken: dict = {}
    for _s in shots:
        _spoken[str(_s.get("index"))] = _match_forms(str(_s.get("narration_segment") or ""))
    # 每条台词在每个镜头里的**命中区间**（归一化坐标）：只有「整段命中」才算说出来。
    # 2026-11-07 复核 P1：子串命中不能等于承载——「我说先关门，但你不要照做」包含
    # 「先关门」，但那是另一句话。若本镜同时命中了一条**更长且覆盖本段**的台词，
    # 就保留身份歧义、不自动补引用（真实 run21 的第二份候选正是被这样改坏的）。
    _spans: dict = {}
    for _s in shots:
        _sid = str(_s.get("index"))
        _uf = _spoken.get(_sid) or []
        for _k, _text in enumerate(lines, 1):
            _cands = []
            # 2026-11-07（复核）：用 _line_forms —— 带归属语的 D2 要能按「台词本体」
            # 命中旁白（剧本通常只写 说话人：“本体”），否则归一化永不生效。
            for _f in _line_forms(_text):
                if not _f:
                    continue
                for _u in _uf:
                    _p = _u.find(_f)
                    if _p >= 0:
                        _cands.append((_p, len(_f)))
            if _cands:
                _spans[(_sid, _k)] = max(_cands, key=lambda x: x[1])

    def _covered_by_other(_sid: str, _k: int) -> bool:
        _mine = _spans.get((_sid, _k))
        if not _mine:
            return False
        for (_sid2, _j), _sp in _spans.items():
            if _sid2 != _sid or _j == _k:
                continue
            if _sp[1] > _mine[1] and _sp[0] <= _mine[0] and _sp[0] + _sp[1] >= _mine[0] + _mine[1]:
                return True
        return False

    # 2026-11-07 复核 P1：自动补引用**不得让候选变差**。补完先复核一遍，
    # 违例数上升就整体还原（真实 run21 出现了「修好 2 条 pairing、换来 1 条
    # beats_order_violation」的放大路径）。
    import copy as _copy
    _snapshot = [(s, _copy.deepcopy(s.get("plan_refs"))) for s in shots]

    def _viol_codes():
        try:
            return {str(v.get("code")) for v in (check_event_contract(script, plan)[1] or [])}
        except Exception:
            return None

    _codes_before = _viol_codes()
    _shadow = shadowed_dialogue_map(plan)
    # 2026-11-07 复核：有「疑似同源」关系的编号（正文被另一条包含、但两条都有承载）
    # **不自动补引用**——那会把 D1 补进正在说 D2 的镜头，凭空造出镜内顺序回退。
    _疑似: set = set()
    _all_forms = [(i, set(_line_forms(t))) for i, t in enumerate(lines, 1)]
    for _i, _fi in _all_forms:
        for _j, _fj in _all_forms:
            if _i == _j:
                continue
            if any(_a and _b and _a in _b for _a in _fi for _b in _fj):
                _疑似.add(_i)
                break
    _changed = 0
    for _k, _text in enumerate(lines, 1):
        if _k not in _carrier:
            continue
        _hits = {sid for sid, _j in _spans if _j == _k}
        if not _hits:
            continue
        for _s in shots:
            _sid = str(_s.get("index"))
            _refs = _s.get("plan_refs")
            if not isinstance(_refs, dict):
                # 没有 plan_refs 的镜头不做补造——「整稿缺声明」由既有判据单独报。
                continue
            _lines_now = list(_refs.get("lines") or [])
            _beats_now = list(_refs.get("beats") or [])
            _has_k = any(coerce_ref_index(x, "D") == _k for x in _lines_now)
            _has_b = any(coerce_ref_index(x, "B") == _carrier[_k] for x in _beats_now)
            _in_shot = (_sid, _k) in _spans
            _ambiguous = _in_shot and (_covered_by_other(_sid, _k) or _k in _疑似)
            if _in_shot and not _ambiguous:
                # 2026-11-07（run20 实测）：必须按编号插到有序位置——直接 append
                # 会把 B9 排到 B10 后面，同镜内立刻判 beats_order_violation。
                if not _has_k:
                    _refs["lines"] = sorted({int(x) for x in _lines_now
                                             if str(x).strip().isdigit()} | {_k})
                    _changed += 1
                    _LOG.info("[REFS] shot %s: lines += D%d（%s）",
                              _sid, _k, "旁白完整包含该台词")
                if not _has_b:
                    _refs["beats"] = sorted({int(x) for x in _beats_now
                                             if str(x).strip().isdigit()} | {_carrier[_k]})
                    _changed += 1
                    _LOG.info("[REFS] shot %s: beats += B%d（承载 D%d）",
                              _sid, _carrier[_k], _k)
            elif _has_k and not _in_shot:
                # 只有「本镜确实没有这句话」才撤销声明；被更长台词覆盖的歧义情形保持原样
                _refs["lines"] = [x for x in _lines_now
                                  if coerce_ref_index(x, "D") != _k]
                _changed += 1
                _LOG.info("[REFS] shot %s: lines -= D%d（本镜旁白没有这句）", _sid, _k)
    # 2026-11-07 复核 P2：**不得删除**非发声镜头的节拍声明——一个节拍可以由建立镜、
    # 动作镜与发声镜共同承载（镜头 1 起身无台词但确实在演 B9）。合法修法是给真正说
    # 这句的镜头**补上**承载节拍：保留原声明，只补缺失的那条。
    for _s in shots:
        _sid = str(_s.get("index"))
        _refs = _s.get("plan_refs")
        if not isinstance(_refs, dict):
            continue
        _lines_now = [int(x) for x in (_refs.get("lines") or []) if str(x).strip().isdigit()]
        if not _lines_now:
            continue
        _beats_now = [int(x) for x in (_refs.get("beats") or []) if str(x).strip().isdigit()]
        _new_beats = set(_beats_now)
        for _k2 in _lines_now:
            _b2 = _carrier.get(_k2) or _carrier.get(_shadow.get(_k2, _k2))
            if _b2 and _b2 not in _new_beats:
                _new_beats.add(_b2)
                _changed += 1
                _LOG.info("[REFS] shot %s: beats += B%d（说了 D%d，补齐承载节拍）",
                          _sid, _b2, _k2)
        if sorted(_new_beats) != _beats_now:
            _refs["beats"] = sorted(_new_beats)
    if _changed and _shadow:
        # 声明里的被遮蔽编号统一归并到宿主（同一次发言只留一个编号）
        for _s in shots:
            _refs = _s.get("plan_refs")
            if not isinstance(_refs, dict):
                continue
            _cur = [int(x) for x in (_refs.get("lines") or []) if str(x).strip().isdigit()]
            _mapped = sorted({_shadow.get(_x, _x) for _x in _cur})
            if _mapped != _cur:
                _refs["lines"] = _mapped
    if _changed and _codes_before is not None:
        _codes_after = _viol_codes()
        # 出现**新的违例类别**就整体还原：修好配对却换来一条顺序回退，是净损失。
        if _codes_after is not None and (_codes_after - _codes_before):
            for _s, _old_refs in _snapshot:
                _s["plan_refs"] = _old_refs
            return 0
    return _changed
class EventContractBrokenError(DialogueIncompleteError):
    """候选层**事件履约契约**：镜头的 plan_refs 声明违反节拍覆盖/顺序/越界.

    v6.138（九审根因 1，2026-09-26）：计划的事件链（`shot_beats` 节拍）此前只作
    参考信息注入 prompt，没有任何可校验的承载声明——节拍「恐吓听香」在规划重选
    删掉承载台词后成片无承载（审计 MISSING_PLOT）、修复补丁把被删的「赶车命令」
    改成视觉手势且无承接（MISSING_ACTION），都只能在提交点靠语义审计发现，而修复
    轮又不许改台词（逐字锁）⇒ 结构性死锁。契约把「哪个镜头承载哪些节拍/台词」
    变成**显式、可确定性核验**的声明（`plan_refs`），在候选入池前核验。

    与 `DialogueIncompleteError` 同性质（内容结论、非检查故障）：fail-closed、
    独立分账（attempt_stats.contract_broken），**不得**混入 dialogue_broken——
    把「节拍无承载」统计成「台词截断」= 五审同型误归因。继承它只为让调用方的
    「显式失败、不重试」分支照常接住。
    """
def replan_criteria_version() -> str:
    """重选**验收判据**的版本指纹（这两个文件承载全部重选规则）.

    2026-09-27 复核：`plan_replan` 记着 `result=infeasible/no_change` 时，后续运行会
    直接沿用（「同一计划版本只重选一次」）。但**判据本身变了**（例如新增承载关系验收、
    收紧半句判据）之后，那条旧结论就不再代表「本判据下也不可行」——沿用等于用旧尺子
    的量数否定新尺子的重试。故把判据版本一并记进 `plan_replan`，不匹配就当作没试过。

    ⚠️ 为什么不复用 `RULE_SOURCE_FINGERPRINT`：那个指纹的构成里**不含**
    `plan_feasibility.py` / `outline.py`，改这两处的规则它不会变。

    ⚠️ **失效宽度是「整个文件」**（改注释、改日志也会换版本）——这是**有意**的保守
    取舍：宁可多跑一轮重选，也不因为「只改了函数体」的乐观假设而沿用旧结论。
    可接受的代价：Step 2 动过这两个文件 ⇒ 章 2 那份旧缓存下次运行会**重跑一轮
    重选**（预期结果，不是故障）。

    R4-2.2（2026-12-06）：plan_feasibility.py 拆为 plan_feasibility_parts/ 后，
    判据面 = 门面 + 全部 parts + outline.py（同为整文件字节哈希，保守宽度不变）。
    """
    import hashlib
    from pathlib import Path
    _d = Path(__file__).resolve().parent.parent
    _parts = _d / "plan_feasibility_parts"
    _h = hashlib.sha256()
    for _name in ["plan_feasibility.py", "outline.py"]:
        try:
            _h.update((_d / _name).read_bytes())
        except OSError:
            return ""
    if _parts.is_dir():
        for _p in sorted(_parts.glob("*.py")):
            try:
                _h.update(_p.read_bytes())
            except OSError:
                return ""
    return _h.hexdigest()[:12]
def _log():
    """复用主流程 logger；独立调用（如单测）时退回标准 logging（不制造 import 环）."""
    try:
        from step01_script_gen.main import _logger as lg
        return lg
    except Exception:
        import logging
        return logging.getLogger("step01.plan")

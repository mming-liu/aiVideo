"""Step01 outline 拆分件：生成入口：generate_outline_result/generate_outline、缓存备份与骨架落盘。

R4-2.3（2026-12-06）：自 `step01_script_gen/outline.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `outline.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.outline as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations

from shared.config import (DURATION_TARGET_MIN_SEC, DURATION_TARGET_MAX_SEC,
                           duration_band, voice_allocation_limits)

from shared.fact_metadata import (FACT_METADATA_VERSION, LEGACY_ACCEPTANCE_FIELD,
                                  LEGACY_ACCEPTANCE_VERSION)

import json
import hashlib
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from _text_gen import TextGenerationRequest
#: 呈现协议的常量与 codec（**单一事实源**在 `shared/presentation_contract.py`）——
#: 这里只 import 名字，不复制取值。
from shared.presentation_contract import (MODE_HYBRID, MODE_LEGACY, PLAN_CONTRACT_VERSION_BY_MODE,
                                          plan_mode)
from step01_script_gen.plan_feasibility import (PLAN_CONTRACT_VERSION,
                                                normalize_plan_ranges)
from step01_script_gen.plan_revision import (failure_detail, residual_class)





from .outline_prompts import (
    _BEAT_EDIT_RULE,
    _OUTLINE_SYSTEM_PROMPT
)
from .outline_protocol import (
    DEFAULT_REVISION_DEADLINE_SEC,
    DEFAULT_REVISION_MAX_CALLS,
    PLAN_VIEW_RULE_VERSION,
    VERIFY_RULE_VERSION
)
from .outline_replan import (
    _outline_max_tokens,
    _parse_outline_json,
    _split_acceptance_records,
    _structure_feedback_block,
    normalize_hybrid_plan,
    outline_prompt_for_mode,
    outline_schema_for_mode,
    presentation_mode
)

def default_revision_transport(mode: str) -> str:
    """当前**生产默认**的修订传输协议（进缓存身份）.

    **直接问路由器**（`_replan_route`），不抄一份等价表达式——抄出来的那份会在下一次
    改路由时忘了跟着改，缓存身份就与实际发出的协议脱钩（复核之十二的同一教训：
    「盘点表判得对，不等于请求消费了它」）。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    return _o._replan_route(None, mode=mode)
class CacheBackupFailed(OSError):
    """旧缓存**留档失败** ⇒ 调用方**不许**覆盖缓存（旧稿是唯一副本）.

    复核 2026-10-02 之三 P2：旧实现把留档失败 `except OSError: pass` 掉，照样打印
    "旧缓存已留档 X"、照样覆盖——备份文件不存在而旧缓存已经没了。
    """
def _cache_backup(cache_path, suffix: str) -> str:
    """把旧缓存**按字节原样**留档到 `<cache><suffix>` → 返回**实际写成的文件名**.

    - **旧文件不存在** ⇒ 返回 `""`（首版写入，没有旧稿可留）；
    - **读不出 / 写不成** ⇒ 抛 `OSError` —— 调用方据此**不覆盖**（旧稿是唯一副本）。

    留档与覆盖**共用这一处**（版本失效、验收拒收、常规轮转三条路都走它）：写不成就
    不许覆盖——失败如实上报，不假装留过档。

    复核 2026-10-02 之四 D-2：旧实现是**调用方先读、再把解析好的内容传进来**，于是
    "旧文件读不出"这条入口绕开了上面那条规则——轮转函数把读失败当"没有旧稿"直接
    `return`，随后照旧覆盖（离线实测：`written=True`、无备份、旧文件被换掉）。现在
    留档**自己读盘**：读不出就是留档失败，与写不成同一条出口。按**字节**留档还有一个
    好处——解析不了的内容（坏 JSON / 非本版契约）同样留得住，不会因为"读得懂才留"丢掉证据。
    """
    _bak = Path(str(cache_path) + suffix)
    try:
        _blob = Path(str(cache_path)).read_bytes()
    except FileNotFoundError:
        return ""                       # 没有旧稿 ⇒ 无需留档（首版写入）
    _bak.write_bytes(_blob)             # 写不成 ⇒ OSError ⇒ 调用方不覆盖
    return _bak.name
def _backup_rejected_cache(cache_path, why: str) -> tuple:
    """缓存里的计划**没过统一验收** ⇒ 留档 + 明确报「需重新规划」（工作包 §4 C）.

    与"契约版本不符"分开报：这里是**内容/承载没闭合**（可能是历史失败版本被写进了缓存，
    或规则收紧后旧版本不再合格）。不复用、不静默沿用——重新规划。

    Returns `(文件名, 错误)`：留档成功时 `(名字, "")`；失败时 `(None, 原因)`——**不许**
    再声称已留档，调用方据此**不覆盖**旧缓存（复核 2026-10-02 之三 P2）。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    _why = str(why)[:80]
    try:
        _name = _o._cache_backup(cache_path, ".bak-rejected")
    except OSError as exc:
        print("[PLAN] 缓存里的计划未通过统一验收（%s）⇒ **不复用**；但**旧缓存留档失败**"
              "（%s）⇒ 本次**不覆盖**缓存（旧稿是唯一副本，先保住它）" % (_why, exc))
        return None, str(exc)
    print("[PLAN] 缓存里的计划未通过统一验收（%s）⇒ **不复用**（可执行缓存不包含失败"
          "版本）：按首版计划重跑并覆盖缓存；旧缓存已留档 %s" % (_why, _name))
    return _name, ""
def _backup_stale_contract_cache(cache_path, got) -> tuple:
    """计划契约版本不符的旧缓存：**备份** + 明确报「需重新规划」（不是「故事不可行」）.

    2026-09-30 复核裁决：「旧缓存缺新字段应标为**需重新规划**，不能误报『故事不可行』；
    保留旧缓存备份，并通过计划契约版本使第二章重新产出首版计划。」
    `(文件名, 错误)` 同 `_backup_rejected_cache`：留档失败 ⇒ 不覆盖、如实报。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    _ver = "缓存版本 %s ≠ %d" % (got if got is not None else "无", PLAN_CONTRACT_VERSION)
    try:
        _name = _o._cache_backup(cache_path, ".bak-contract%d" % PLAN_CONTRACT_VERSION)
    except OSError as exc:
        print("[PLAN] 大纲缓存缺少本版计划契约（%s）⇒ **需重新规划**；但**旧缓存留档失败**"
              "（%s）⇒ 本次**不覆盖**缓存（旧稿是唯一副本，先保住它）" % (_ver, exc))
        return None, str(exc)
    print("[PLAN] 大纲缓存缺少本版计划契约（承载字段；%s）"
          "⇒ **需重新规划**（不是「故事不可行」）：按**首版计划**重跑并覆盖缓存；"
          "旧缓存已留档 %s" % (_ver, _name))
    return _name, ""
def _outline_result_skeleton(source: str = "initial") -> dict:
    """结构化大纲结果的**空骨架**（工作包 §7.2）：每个键**永远都在**，缺省即"没成".

    下游只按这些键读（`executable` / `source` / `plan` / `acceptance` / `revision` /
    `failure` / `cache`），不猜内部结构，也不靠 `plan is not None` 判断能不能下发。
    """
    return {
        "executable": False,
        "source": source,
        "plan": None,
        "acceptance": {"problems": [], "codes": [], "residual_class": "none",
                       "verdict": "blocked"},
        "revision": {"stop_reason": "", "problems": [], "residual_class": "none",
                     "calls": 0, "rounds": 0, "history": [],
                     "deadline_exhausted": False, "plan_level_conclusion": False,
                     "rejections": [], "quota_exhausted": False},
        "failure": {"code": "", "detail": "", "source": source},
        "cache": {"hit": False, "written": False, "write_error": None,
                  "backup": None, "backup_error": None, "key": None},
    }
def _fail(res: dict, code: str, detail: str, problems=None, attempts=None,
          budget=None) -> dict:
    """结构化失败：`failure` 与 `revision.stop_reason` **同一键位**给同一个码（§7.2）.

    早停在调用/解析/结构这一层时控制器根本没跑——这里**仍然**把码写进
    `revision.stop_reason`：下游读"为什么停"只有一处口径，细节与来源由 `failure` 给。

    `problems` / `attempts`（复核 2026-10-02 之五）：首版被拒时的**具体记录**（字段、
    实际值、期望）与**每次尝试**的原因。此前这里只写一句"首版结构校验未通过（关键字段
    缺失/类型错误）"——违反的是**哪条规则**、**哪个字段**都丢了，既指不准也回灌不了。

    `budget`（复核 2026-10-02 之五）：**首版重问与修订共用同一张表**，所以早停时
    `revision.calls` 也要报这张表**实际花掉的规划机会**——否则"首版重问了 3 次"的
    运行会显示 `calls=0`，结构化读数与实际调用（台账）对不上（计量口径必须一致）。
    """
    _f = {"code": str(code), "detail": str(detail), "source": res["source"]}
    if problems:
        _f["problems"] = [x for x in problems]
    if attempts:
        _f["attempts"] = list(attempts)
    res["failure"] = _f
    # 失败结果必须显式不可执行：缓存/内层入口可能已经把 executable 置 True，
    # 只写 failure 会让消费方按 executable 继续下发（S29 实测）。
    res["executable"] = False
    res["revision"]["stop_reason"] = str(code)
    # 时间门早停时 `deadline_exhausted` 也要置位（复核之六 P1）：否则结构化结果自相矛盾
    # ——`stop_reason="deadline_exhausted"` 而 `deadline_exhausted=False`，消费方按后者
    # 判断就会把"没时间了"读成"内容不合格"。
    if str(code) == "deadline_exhausted":
        res["revision"]["deadline_exhausted"] = True
    if budget is not None:
        res["revision"]["calls"] = int(getattr(budget, "calls_used", 0) or 0)
        res["revision"]["quota_exhausted"] = bool(getattr(budget, "calls_left", 1) <= 0)
    return res
def _structure_detail(problems, limit: int = 3) -> str:
    """结构问题记录 → **具体到字段**的一句话（终局诊断用；截断必须显式）."""
    _recs = [x for x in (problems or []) if isinstance(x, dict)]
    if not _recs:
        return "首版结构校验未通过"
    _lines = ["%s｜%s" % (str(x.get("path") or x.get("kind") or "（未定位）"),
                          str(x.get("reason") or x.get("detail") or "")[:200])
              for x in _recs[:limit]]
    _more = ("" if len(_recs) <= limit
             else "（另有 %d 条，见 `failure.problems`）" % (len(_recs) - limit))
    return "首版结构校验未通过——" + "；".join(_lines) + _more
def generate_outline_result(novel_text: str, model: str | None = None,
                            cache_path: Path | None = None, *,
                            deadline_monotonic: float | None = None,
                            run_deadline_at: float | None = None,
                            max_revision_calls: int = DEFAULT_REVISION_MAX_CALLS,
                            revision_deadline_sec: float = DEFAULT_REVISION_DEADLINE_SEC,
                            max_verifications: int | None = None,
                            verify=None) -> dict:
    """**结构化大纲结果**（工作包 §4 D / §7.2）：生产链路的唯一结果声明.

    链路：缓存判据 → 首版（必要时）→ **完整验收** → 必要时进 `run_plan_revision`
    （同一份验收链、同一份额度与截止）→ 只有 `executable=True` 才写可执行缓存并把计划
    交给生成器。`source` 只有**真正复用磁盘缓存**时才记 `cache`。

    同一份请求上下文：`deadline_monotonic`（首版模型调用）与 `run_deadline_at`（控制器
    只开一次的那张表）必须来自**同一个**绝对时刻——不一致时取**更早者**并告警，不静默
    各开一张表（§7.2）。`None` = 不设截止（旧行为）。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    _dls = [float(x) for x in (deadline_monotonic, run_deadline_at) if x is not None]
    _dl = min(_dls) if _dls else None
    if len(_dls) == 2 and abs(_dls[0] - _dls[1]) > 1e-9:
        print("[WARN] deadline_monotonic(%r) 与 run_deadline_at(%r) 不一致——取更早者 %r"
              % (deadline_monotonic, run_deadline_at, _dl))
    deadline_monotonic = run_deadline_at = _dl

    res = _outline_result_skeleton()
    if not novel_text:
        return _fail(res, "outline_invalid", "原文为空（无法规划）")

    from step01_script_gen.plan_coherence import FIELD as COHERENCE_FIELD, VERSION as COHERENCE_VERSION
    from shared.config import PROMPT_MAX_CHARS
    # **按模式给提示与 schema**（主专题 §6.3）：旧模式**逐字不变**（同一个
    # `OUTLINE_PROMPT` / `OUTLINE_SCHEMA`），新模式多一段规则块与 `screen_cards`/
    # `beat_events` 两个字段。模式由 `presentation_mode()` 早读（Step01 早期 CLI 或
    # `STEP01_PRESENTATION_MODE`），进缓存键 ⇒ 换模式必然重新规划。
    _mode = presentation_mode()
    _expect_contract = PLAN_CONTRACT_VERSION_BY_MODE[_mode]
    prompt = outline_prompt_for_mode(
        _mode, novel_text=novel_text[:PROMPT_MAX_CHARS],
        beat_edit_rule=_BEAT_EDIT_RULE["first_version"])
    system_prompt = _OUTLINE_SYSTEM_PROMPT
    # v6.125.2（用户 2026-09-25 决定）：道具状态**候选锚点**随大纲一起携带。
    # 它由**确定性扫描**从原文得出（不经 LLM），只取 `motion_away` / `marker_after`
    # 两种形状，带原文位置与 `status="待核实"`；生成/GAP 重生用**独立短提示**注入
    # （不能并进 `outline_anchor`——doubao/agent_plan 剖面会把大纲锚点压到约 200 字，
    # v6.132 起必保【高潮事件】与【选用台词】，其余行只保留装得下的）。
    from step01_script_gen.prop_state_anchor import outline_prop_anchors
    _prop_anchors = outline_prop_anchors(novel_text)
    # **规划层只开一张表**（复核 2026-10-02 之五）：首版被拒后的重请求与后续修订
    # **共用**同一份额度与截止——首版重问不是"另开一轮"，它花的就是这次规划的机会。
    # 表在**第一次模型调用之前**开（首版本身不占额，但重请求要从它扣）。
    from step01_script_gen.plan_revision import RevisionBudget, STOP_DEADLINE
    _budget = RevisionBudget(max_calls=max_revision_calls, deadline_sec=revision_deadline_sec,
                             run_deadline_at=run_deadline_at)
    # **唯一的规划截止时刻**（复核 2026-10-02 之六 P1）：`budget.deadline_at` 就是
    # `min(整次截止, 现在 + 本阶段上限)`——首版、重问、修订、最终下发与写缓存**全部**
    # 消费它。旧写法只有首版之外的路径看这张表：本阶段上限（如 0.02s）早于整次截止时，
    # 控制器已判 `deadline_exhausted`，外层却按整次截止算资格 ⇒ `executable=True` 并
    # **真的写出了缓存**（离线实测复现）。时间门只有一份，不允许两处各算一次。
    _plan_deadline = _budget.deadline_at
    cache_key = None
    outline = None
    _from_cache = False
    #: 旧缓存**留档失败**（盘点过后才知道）⇒ 本轮**不许覆盖**缓存：旧稿是唯一副本
    _backup_failed = False
    if cache_path is not None:
        from _text_gen.config import TextGenCfg
        cache_path = Path(cache_path)
        cache_source = {
            "novel_text": novel_text,
            "prompt": prompt,
            "system_prompt": system_prompt,
            "schema": outline_schema_for_mode(_mode),
            "presentation_mode": _mode,
            # 修订规则版本进缓存键（工作包 1 第 6 条）：规则变了，**同一份原文**下
            # 缓存里的修订结果不再可用。此前键里没有它，于是改完规则后仍命中旧缓存，
            # 表现为"代码改了、跑出来还是老样子"。
            "revision_rule_version": (PLAN_VIEW_RULE_VERSION if _mode == MODE_HYBRID
                                      else "legacy_ops.v1"),
            # **传输协议也进身份**（复核 2026-10-06 第十轮 P2 的同一类根因）：同一份原文、
            # 同一套规则，走增量与走完整视图替换**问模型的是两件事**，产出的候选可以不同。
            # 键里没有它 = 换协议后仍命中旧缓存，表现为「协议换了、跑出来还是老样子」；
            # 这与上面 `revision_rule_version` 记的那条是同一个道理，只是维度不同。
            "revision_transport": default_revision_transport(_mode),
            # 新模式还要锁**核验身份**：核验规则或原文身份变了，旧核验记录不可复用。
            "verify_rule_version": VERIFY_RULE_VERSION,
            "fact_metadata_version": FACT_METADATA_VERSION,
            LEGACY_ACCEPTANCE_FIELD: LEGACY_ACCEPTANCE_VERSION if _mode == MODE_LEGACY else "",
            COHERENCE_FIELD: COHERENCE_VERSION,
            "provider": TextGenCfg.PROVIDER,
            "model": model or TextGenCfg.default_text_model(),
            "temperature": 0.3,
            "max_tokens": _outline_max_tokens(),
            # v6.125.2：候选锚点进缓存键——**提取规则变化**（同一段原文得出不同
            # 候选）必须让缓存失效，否则旧锚点会被当成新规则的结果复用。
            "prop_anchors": _prop_anchors,
            # S34：时长带与声音策略是产出该计划的**配置身份**。60-90/70-80 与
            # 60-120/85-110、10/280 与 12/360 不能互相命中缓存。
            "duration_band": duration_band(),
            "voice_limits": voice_allocation_limits(),
        }
        cache_key = hashlib.sha256(json.dumps(
            cache_source, ensure_ascii=False, sort_keys=True
        ).encode("utf-8")).hexdigest()
        res["cache"]["key"] = cache_key
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            # 计划契约版本（2026-09-30 复核裁决）：旧缓存的计划**没有承载字段**，
            # 缺的是**登记信息**、不是内容 ⇒ 标「需重新规划」，不能误报「故事不可行」。
            # 处置：备份旧缓存 + 按**首版计划**重新产出（不套用 `STEP01_FORCE_REPLAN`
            # 那轮预算重选——它对一份已判时长可行的缓存本就不适用）。
            _cv_got = cached.get("plan_contract_version") if isinstance(cached, dict) else None
            _cached_plan = cached.get("outline") if isinstance(cached, dict) else None
            # ---- **核验记录**：命中时按身份复用，不匹配则拒用（工作包 1 缓存生命周期）----
            #
            # 读数（复核 2026-10-05）：只修版本后 `cache_hit=True` 但**核验仍调了一次**——
            # 缓存里的核验记录没有被认出来。原因：缓存里存了 `plan_verification`，读回时
            # 没有与**本次**的候选/原文/模式/规则四项身份核一遍，于是要么被丢弃（重核）
            # 要么被照单全收（拿旧记录当新的）。这里做**逐项身份核对**：
            # 候选摘要 + 原文摘要 + 规则版本 + 记录状态，四项全对才复用。
            _cached_ver_rec = (cached.get("verification") if isinstance(cached, dict)
                               else None)
            if not isinstance(_cached_ver_rec, dict):
                _cached_ver_rec = (_cached_plan.get("plan_verification")
                                   if isinstance(_cached_plan, dict) else None)
            _ver_reusable = False
            if (isinstance(_cached_ver_rec, dict) and _mode in (MODE_HYBRID, MODE_LEGACY)
                    and isinstance(_cached_plan, dict)):
                from shared.content_verification import (plan_digest_of,
                                                        record_basis_matches, record_shape_problems)
                from step01_script_gen.content_verify import novel_identity
                _want = plan_digest_of(_cached_plan)
                _nv = novel_identity(novel_text)
                # **形状判据与解析 / 控制器装载 / 统一验收同源**（复核 2026-10-07
                # 三轮 ②）：旧写法在这里手写三条 `isinstance(..., list)`，与别处各写
                # 一份——"被缓存拒了、又被别处收下"正是这么来的。
                _ver_shape = record_shape_problems(_cached_ver_rec,
                                                   where="缓存中的核验记录")
                _ver_reusable = (
                    not _ver_shape
                    and str(_cached_ver_rec.get("status") or "") == "ok"
                    and str(_cached_ver_rec.get("plan_digest") or "") == _want
                    and str(_cached_ver_rec.get("novel_digest") or "") == _nv["digest"]
                    and str(_cached_ver_rec.get("rule_version") or "") == VERIFY_RULE_VERSION
                    # **义务支座**（复核 2026-10-09 P1）：待核集合是从**冻结主张**派生的，
                    # 支座变了（主张改过 / 换了派生口径）旧记录就不许复用。这里与统一验收共用
                    # 同一份判据函数（`record_basis_matches`）；读不出视图 ⇒ False（fail-closed）。
                    and record_basis_matches(_cached_ver_rec, _cached_plan)
                    # 缓存装载同样消费拆分状态：pending/invalid 不得因缓存命中被采纳。
                    and not _split_acceptance_records(_cached_plan))
                if not _ver_reusable:
                    res["cache"]["verification_rejected"] = {
                        "status": _cached_ver_rec.get("status"),
                        "plan_digest": str(_cached_ver_rec.get("plan_digest") or "")[:12],
                        "want_digest": _want[:12],
                        "novel_digest": str(_cached_ver_rec.get("novel_digest") or "")[:12],
                        "want_novel": _nv["digest"][:12],
                        "rule_version": _cached_ver_rec.get("rule_version"),
                        "codes": [str(x.get("code")) for x in _ver_shape]}
            elif _cached_ver_rec is not None:
                res["cache"]["verification_rejected"] = {"reason": "非新模式不需要核验记录"}
            # ⚠️ **被拒/不适用 的记录不许随计划继续流通**（复核 2026-10-07 三轮 ②）：
            # 它还挂在计划本体里，统一验收若只看"有没有记录"，就会拿一份**明确被拒**的
            # 记录当作"已核验"，于是 `verification_rejected` 与 `executable=True`
            # 同时出现（实测形态）。摘掉之后，这一份候选的验收会如实报"缺核验记录"。
            # T2：失败核验记录只作诊断，**不随缓存计划流通**（它不是合法记录）。
            if isinstance(_cached_plan, dict):
                _cached_plan = dict(_cached_plan)
                _cached_plan.pop("verification_rejected", None)
            if isinstance(_cached_plan, dict) and not _ver_reusable:
                _cached_plan = dict(_cached_plan)
                _cached_plan.pop("plan_verification", None)
            if _ver_reusable and isinstance(_cached_plan, dict):
                # **复原**到内容上：候选身份一致（同一份计划），记录可以安全沿用
                _cached_plan = dict(_cached_plan)
                _cached_plan["plan_verification"] = _cached_ver_rec
            # 2026-10 裁决 P1-1：**先规范化，再统一验收**。
            # `normalize_plan_ranges` 原本要到下面（`_plan0, _norm = normalize_plan_ranges(outline)`）
            # 才执行，于是这里的 `plan_acceptance_problems` 判的是**未规范化的编号**：
            # 一份「规范化之后才合法」的缓存计划会被误判为不合格（缓存命中不了、白跑一次
            # 规划），反之靠旧编号侥幸通过的会被错收。验收对象必须与实际要下发的对象同形态。
            # 传副本：避免就地规范化的实现顺带改写 `cached["outline"]` 原始对象。
            if isinstance(_cached_plan, dict):
                _cached_plan = normalize_plan_ranges(dict(_cached_plan))[0]
                # **顺序投影**（2026-11-15）：缓存计划同样先按承载次序校正编号。
                # 投影改变了计划 ⇒ 旧核验记录绑的是旧摘要，摘掉后由统一流程按新摘要
                # 重新核验；缓存本身仍可复用为**待核验候选**（`verification_reused=False`）。
                from step01_script_gen.plan_feasibility import apply_voice_order_projection
                _cached_plan, _voice_order_cache = apply_voice_order_projection(_cached_plan)
                if _voice_order_cache.get("changed"):
                    _cached_plan = dict(_cached_plan)
                    _cached_plan.pop("plan_verification", None)
                    _cached_plan.pop("verification_rejected", None)
                    _ver_reusable = False
                    res["cache"]["voice_order_projected"] = _voice_order_cache
            # 工作包 §4 C：可执行缓存**只放通过统一验收的版本**——历史失败元数据
            # （`plan_replan` 里的 result/detail）不能当成本轮验收的替代品。
            _cached_problems = ([]
                                if not isinstance(_cached_plan, dict)
                                else (_o.plan_acceptance_problems(_cached_plan, novel_text) or []))
            _cached_ok = (isinstance(_cached_plan, dict) and not _cached_problems)
            # 投影过的缓存计划**本轮还没有核验记录**（旧记录已作废）：只要剩下的问题
            # 全是 `verify_record_missing`，就把它当**待核验候选**复用，交统一流程重新
            # 核验；其它问题仍按原口径拒收并留档（不因投影放过内容问题）。
            _cached_reusable = bool(_cached_ok) or (
                bool(res["cache"].get("voice_order_projected"))
                and isinstance(_cached_plan, dict)
                and all(str(x.get("code") or "") == "verify_record_missing"
                        for x in _cached_problems))
            # **内容与外层必须一致**（工作包 1 第 5 条）：外层键说 hybrid、内容却是
            # legacy（或反过来）时命中缓存，等于拿一份**没经过新协议**的计划当新模式的
            # 计划下发——而且验收链已经按新规则判过"通过"了，问题更隐蔽。
            _content_mode = plan_mode(_cached_plan) if isinstance(_cached_plan, dict) else ""
            _mode_consistent = (_content_mode == _mode and isinstance(_cached_plan, dict)
                                and _cached_plan.get(COHERENCE_FIELD) == COHERENCE_VERSION)
            if _mode == MODE_LEGACY:
                _mode_consistent = (_mode_consistent and isinstance(_cached_plan, dict)
                                    and _cached_plan.get(LEGACY_ACCEPTANCE_FIELD) == LEGACY_ACCEPTANCE_VERSION)
            if isinstance(_cached_plan, dict) and not _mode_consistent:
                res["cache"]["mode_mismatch"] = {
                    "expected": _mode, "got": _content_mode,
                    "plan_contract_version": _cv_got}
            if (isinstance(cached, dict) and cached.get("source_hash") == cache_key
                    and _cv_got == _expect_contract and _cached_reusable
                    and _mode_consistent
                    and _o._validate_outline(cached.get("outline"), novel_text)):
                print(f"[CACHE] 复用章节大纲: {cache_path}")
                # ⚠️ 用**复原过核验记录的那一份**，不是 `cached["outline"]` 原始对象
                # （复核 2026-10-05 P2：复原写在 `_cached_plan` 上，这里却读原始对象，
                # 于是记录没进 `outline`，控制器自然又核了一遍）。
                outline = _cached_plan if isinstance(_cached_plan, dict) \
                    else cached["outline"]
                _from_cache = True
                res["cache"]["hit"] = True
                res["source"] = "cache"
                res["cache"]["verification_reused"] = bool(_ver_reusable)
                # 缓存里若缺该字段（旧缓存但键相同——理论上不会，键已含锚点），
                # 用本次算出的补上，避免调用方拿到 None 而丢掉独立短提示
                if isinstance(outline, dict):
                    outline.setdefault("prop_state_candidates", _prop_anchors)
            elif (isinstance(cached, dict) and cached.get("source_hash") == cache_key
                    and _cv_got != _expect_contract):
                # `cache.backup` 记**盘上真实文件名**（helper 返回值）——两处各拼一次
                # 文件名必然漂移（`.bak-contractN` 的 N 是**新版**契约号，不是旧缓存那版）。
                # 留档失败 ⇒ `(None, 原因)`：**不许**覆盖旧缓存（复核 2026-10-02 之三 P2）
                _bak, _berr = _backup_stale_contract_cache(cache_path, _cv_got)
                res["cache"]["backup"] = _bak
                if _berr:
                    res["cache"]["backup_error"] = _berr
                    _backup_failed = True
            elif (isinstance(cached, dict) and cached.get("source_hash") == cache_key
                    and not _cached_ok):
                _bak, _berr = _backup_rejected_cache(
                    cache_path,
                    "；".join(str(x.get("reason") or x.get("code"))
                              for x in _cached_problems[:2]) or "计划不是对象")
                res["cache"]["backup"] = _bak
                if _berr:
                    res["cache"]["backup_error"] = _berr
                    _backup_failed = True
        except (OSError, ValueError, TypeError) as exc:
            # 读/解析失败 ⇒ 走首版（工作包 §7.5）；失败原因另记，不当成"故事不可行"
            print("[WARN] 章节大纲缓存读取失败（按首版重新规划）: %s" % exc)

    if outline is None:
        service = _o.create_service()
        #: 每次被拒的首版：`{"code", "detail", "problems"}`——终局诊断与**下一轮请求**都从
        #: 这里取（复核 2026-10-02 之五：旧写法把"违反哪条规则、哪个字段"丢在 stdout，
        #: 诊断只剩一句"关键字段缺失/类型错误"，既指不准也回灌不了）。
        _attempts = []

        def _archive_first(round_no: int, kind: str, detail: str, problems,
                           call_id: str, plan_out=None) -> None:
            """首版**每一次尝试**都留档（复核 2026-10-02 之八 P2）：成功、非法、调用失败.

            旧写法只在"不合格"的路径上写轮次档：**成功的首版在台账里有一次调用、
            却没有对应的尝试记录**（两章实跑都是这个形态），事后对不上"这一版计划是
            哪次调用回来的"。留档失败只告警，**不改裁决**（与修订轮同一口径）。
            """
            _w = _o.round_archive_writer()
            if _w is None:
                return
            try:
                _w({"phase": "first_version", "round": round_no, "kind": kind,
                    "call_id": str(call_id or ""),
                    "detail": str(detail or "")[:400],
                    "plan_in": None, "plan_out": plan_out,
                    "problems_out": list(problems or [])})
            except Exception as _exc:                               # noqa: BLE001
                print("[WARN] 首版尝试留档失败（**证据缺失**，裁决不受影响）：%s" % _exc)

        while True:
            # **首版本身不占额**（既有契约）；每次**重请求**花掉一次规划机会——与修订
            # 共用控制器那一张表（`_budget`），所以"首版被拒后重问"不是另开一轮。
            # 截止时刻用**同一份** `_plan_deadline`（复核之六 P1：首版过去只拿整次截止，
            # 本阶段上限更早时会被绕过）。
            req = TextGenerationRequest(
                system_prompt=system_prompt,
                user_prompt=(prompt if not _attempts
                             else prompt + _structure_feedback_block(_attempts[-1]["problems"])),
                max_tokens=_outline_max_tokens(),
                temperature=0.3,
                json_schema=outline_schema_for_mode(_mode),
                model=model,
                deadline_monotonic=_plan_deadline,
            )
            result = service.generate(req)
            # **时间门优先于归因**（与控制器"修订返回后先核截止"同一条口径）：过点后
            # 不再发 POST、不再重问；但**合格**的响应仍走完整验收链——验收报告的结论
            # 由最终时间门给（§7.2：`deadline` 优先于 ok/blocked，计划自身的问题照旧
            # 逐条留在 `problems` 里），否则"过点"会连带把"计划其实合格"这条信息也吞掉。
            _expired = (_plan_deadline is not None
                        and time.monotonic() >= float(_plan_deadline))
            # 首版这一次调用也要留档（复核之七）：它有 `call_id`（完整正文已落盘）与
            # 具体记录；重放不需要应用器（首版走的是解析 + 结构校验）。
            _first_cid = str(getattr(result, "call_id", "") or "")
            if not result.success:
                # **调用失败也要关联尝试记录**（复核之八 P2）：这一轮确实发过一次调用
                _archive_first(len(_attempts) + 1, "call_failed", str(result.error),
                               [], _first_cid)
                # **传输/通道失败维持独立归因**（复核 2026-10-02 之五）：它不是"响应违约"，
                # 重发也修不好（只会把一次通道故障变成三次扣费）——它就是这一轮的终局。
                # 但过点时终局是**时间门**（复核之六 P1：任一时间门耗尽都统一到它）。
                if _expired:
                    return _fail(res, "deadline_exhausted",
                                 "规划截止时刻已到 ⇒ 候选不许下发、不许写缓存"
                                 "（首版第 %d 次调用未完成：%s）"
                                 % (len(_attempts) + 1, str(result.error)[:120]),
                                 attempts=_attempts, budget=_budget)
                return _fail(res, "call_failed", str(result.error), attempts=_attempts,
                             budget=_budget)
            data = _parse_outline_json(result.text)
            if data is None:
                _attempts.append({
                    "code": "illegal_response",
                    "detail": "首版返回不是可解析的 JSON 对象",
                    "problems": [{"code": "response_not_json", "path": "",
                                  "reason": "模型回的正文不是可解析的 JSON 对象"
                                            "（要整份 JSON，不要说明文字/代码块外的散文）",
                                  "basis": "首版响应必须是 schema 要求的 JSON 对象"}]})
            else:
                # C2 修复（08-11）：大纲零校验——此前 main_events/climax 非空零校验，
                # 空大纲静默注入分镜 prompt（大纲锚点是一堆空标签，LLM 拿不到任何约束）。
                # 结构判据只有一份（`outline_structure_problems`，纯诊断），具体到
                # 字段与项号；净化与版本戳留在 `_validate_outline` 里作为独立事务。
                if _mode == MODE_LEGACY:
                    data[LEGACY_ACCEPTANCE_FIELD] = LEGACY_ACCEPTANCE_VERSION
                _bad = _o.outline_structure_problems(data)
                if not _bad:
                    outline = _o._validate_outline(data, novel_text)
                    # **按模式规范化**（新模式：内容 + 卡片 → 版本 6 的结构化关系）。
                    # 规范化是**生产者侧**的动作，不改变正文/证据/条数/事件；它失败与结构
                    # 不合格同级——不进验收链。
                    if _mode == MODE_HYBRID and isinstance(outline, dict):
                        outline, _bad = normalize_hybrid_plan(outline)
                if not _bad and not outline:
                    # 结构诊断说没问题、净化事务却拒收：两处判据不一致 ⇒ fail-closed 拒收，
                    # 并把"不一致"本身记成问题（不静默当成"首版结构校验未通过"）
                    _bad = [{"code": "structure_inconsistent", "kind": "plan", "path": "",
                             "reason": "结构诊断与净化事务结论不一致（净化入口拒收）",
                             "basis": "两处判据必须同源；不一致时按 fail-closed 拒收"}]
                if not _bad:
                    # 候选锚点是**确定性**产物（不经 LLM），挂在大纲 dict 上随稿流动；
                    # `_validate_outline` 只做字段净化、不重建 dict，所以不会把它丢掉。
                    outline["prop_state_candidates"] = _prop_anchors
                    # **成功也要有尝试记录**（复核之八 P2）：`plan_out` 是这一版
                    # 通过结构与净化后的计划本体（重放/对上"哪次调用回的"都要它）
                    _archive_first(len(_attempts) + 1, "ok",
                                   "首版通过结构与净化判据（进入统一验收）",
                                   [], _first_cid, plan_out=outline)
                    break
                _attempts.append({"code": "outline_invalid",
                                  "detail": _structure_detail(_bad), "problems": _bad})
                print("[WARN] 首版结构校验未通过（第 %d 次）：%s"
                      % (len(_attempts), _attempts[-1]["detail"][:200]))
            _archive_first(len(_attempts), _attempts[-1]["code"],
                           _attempts[-1]["detail"], _attempts[-1]["problems"],
                           _first_cid)
            # 走到这里 = 响应**不合法**（解析或结构）。过点 ⇒ 终局是**时间门**，
            # 不拿"首版不合格"顶替（两条轴：内容 vs 时间）。
            if _expired:
                return _fail(res, "deadline_exhausted",
                             "规划截止时刻已到 ⇒ 候选不许下发、不许写缓存"
                             "（首版第 %d 次响应也不合格）" % len(_attempts),
                             attempts=_attempts, budget=_budget)
            # **同一既定额度与截止内**重请求（复核 2026-10-02 之五）：额度/截止用尽就
            # 按最后一次的**响应违约**收口（`_fail` 的 `attempts` 留着每一次的原因）。
            # 不把不安全的首版对象送进操作应用器——重请求的是**完整首版计划**。
            _stop = _budget.stop_reason()
            if _stop:
                if _stop == STOP_DEADLINE:
                    # **时间门耗尽 ⇒ 终局统一为 `deadline_exhausted`**（复核之六 P1）：
                    # 不能再报"首版结构不合格"——那是响应内容问题，与"没时间了"是两条轴。
                    print("[PLAN] 规划截止时刻已到（首版已尝试 %d 次）⇒ 停在计划层"
                          % len(_attempts))
                    return _fail(res, "deadline_exhausted",
                                 "规划截止时刻已到 ⇒ 候选不许下发、不许写缓存"
                                 "（首版已尝试 %d 次）" % len(_attempts),
                                 attempts=_attempts, budget=_budget)
                print("[PLAN] 首版连续 %d 次不合格（%s）⇒ 停在计划层：%s"
                      % (len(_attempts), _stop, _attempts[-1]["detail"][:200]))
                return _fail(res, _attempts[-1]["code"], _attempts[-1]["detail"],
                             problems=_attempts[-1]["problems"], attempts=_attempts,
                             budget=_budget)
            _budget.spend()
            print("[PLAN] 首版不合格 ⇒ 把**具体字段与原因**反馈给规划器后重问"
                  "（已用 %d/%d 次规划机会）" % (_budget.calls_used, _budget.max_calls))

    # v6.156（2026-10-01 工作包）：**保守规范化在验收之前**——只做表达转换（载体区间展开
    # + 全部节拍引用重映射），语义错配（声明了承载、节拍其实不承载）仍交规划器。
    # 首版、缓存版**都从这里过**，是同一条链；没有区间写法时一个字节都不改。
    if _mode == MODE_LEGACY and isinstance(outline, dict):
        outline = dict(outline, **{LEGACY_ACCEPTANCE_FIELD: LEGACY_ACCEPTANCE_VERSION})
    from step01_script_gen.plan_coherence import mark_plan
    outline = mark_plan(outline)
    _plan0, _norm = normalize_plan_ranges(outline)
    if _norm:
        print("[PLAN] 规范化：展开载体区间 %d 处（%s）——语义错配仍交规划器"
              % (len(_norm), "、".join("B%d %s" % (c["beat"], c["range"]) for c in _norm)))
    # **统一验收 + 有界修订**（工作包 §4 D / §7.5）：首版不占三次额度；契约/承载未闭合
    # 与预算不可行**共用**同一条验收链、同一份额度与截止（控制器只开一次表）。
    # **不传** `base_prompt` / `system_prompt`：操作式请求的基底是**只读上下文**
    # （`_REVISION_NOVEL_PROMPT`），不能把"输出整份大纲"的 `OUTLINE_PROMPT` 当基底
    # （2026-10-02 复核 P1 的形态：请求协议自相矛盾会把 schema 必填键填成破坏性缺省值）。
    # 这两个参数只留给测试/调用方**覆盖**，默认值即正确契约。
    _verify_ctl = None
    if _mode in (MODE_HYBRID, MODE_LEGACY):
        # **内容核验控制器**（R4 / 工作包 2）：新模式的完整支持关系由独立核验给出，
        # 确定性判据只核形状/引用/出处/时长。按候选摘要复用有效结果；新候选核验与
        # 记录协议纠正共用最多 4 次发送，与修订调用分账、共用同一张截止表。
        from shared.content_verification import VerificationController
        from step01_script_gen.content_verify import (novel_identity,
                                                      verify_view_with_service)
        _novel_id = novel_identity(novel_text)

        def _verify(view, digest):
            # 2026-10：`verify` 是**测试/调用方覆盖**（默认 None ⇒ 走生产核验）。
            # 与上面的 `base_prompt`/`system_prompt` 同类：只提供覆盖缝，默认值即正确契约。
            # 存在的理由：核验协议（记录形状、义务支座）演化后，老用例若只能靠
            # `create_service` 的顺序回放来"回答"核验，就会把规划用的响应预算耗光
            # （实测 31 条用例因此误红）；有了这个缝，用例可注入自己的固定核验。
            if verify is not None:
                return verify(view, digest)
            # 核验请求**带原文上下文与原文身份**（工作包 2 第 1 条）：没有原文就无从
            # 判断"原文是否支持主张"，只能靠引文——而引文正是可能写错的那一份。
            return verify_view_with_service(
                view, digest, model=model, deadline_monotonic=_plan_deadline,
                novel_text=novel_text, novel_digest=_novel_id["digest"],
                novel_version=_novel_id["version"],source_references=True)

        def _protocol_problems(record, view, digest):
            from shared.content_verification import record_protocol_problems
            return record_protocol_problems(record, view, plan_digest=digest,
                                            novel_text=novel_text,
                                            novel_digest=_novel_id["digest"])

        def _repair_verification(view, digest, failure, previous):
            # 同上：覆盖缝对"核验记录纠正"这条路同样生效（固定核验不需要按纠正重发）。
            if verify is not None:
                return verify(view, digest)
            return verify_view_with_service(
                view, digest, model=model, deadline_monotonic=_plan_deadline,
                novel_text=novel_text, novel_digest=_novel_id["digest"],
                novel_version=_novel_id["version"],
                source_references=True,
                correction={"problems": failure.get("problems", []),
                            "error": failure.get("error", ""), "previous_response": previous})

        # 核验次数按**显式参数**注入（默认 None = 沿用 MAX_VERIFICATIONS_PER_RUN）：
        # 只给实验/调用方一个可复核的入口，不做环境变量隐式覆盖，避免实验额度
        # 混进生产默认。
        _vc_kw = ({"max_verifications": int(max_verifications)}
                  if max_verifications is not None else {})
        _verify_ctl = VerificationController(verify=_verify,
                                             require_coherence=True,
                                             validate_record=_protocol_problems,
                                             repair=_repair_verification,
                                             deadline_at=_plan_deadline,
                                             rule_version=VERIFY_RULE_VERSION,
                                             log=print,
                                             # S10（2026-11-21 用户裁决·方案1）：生产入口启用
                                             # 稳定性兜底（单次语义负面复核一次，一致负面才阻断；
                                             # coherence 轴降为 advisory）。库默认关闭，观察工具不受影响。
                                             stability_confirmation=True,
                                             # 原文身份由控制器盖章（复核 2026-10-07
                                             # 三轮 ②）：记录必须绑**本次**原文。
                                             novel_digest=_novel_id["digest"],
                                             **_vc_kw)
        # ---- **把已验证的缓存记录交给控制器复用**（复核 2026-10-05 P2）----
        #
        # 读数：命中缓存后 `cache_hit=True`、生成 0 次、**核验仍 1 次**。原因就在这里：
        # 控制器是**新建**的，`records` 是空的，于是 `record_for()` 看不到任何已核验的
        # 候选，又调了一次模型。缓存里那份记录的身份在**读缓存时**已经核过（候选摘要 /
        # 原文摘要 / 规则版本 / 状态 + 三组结果），这里只需要把它**装进控制器**，
        # 后面的验收就会走"同摘要复用"那条路 ⇒ **生成 0 次、核验 0 次**。
        #
        # 只装**当前这份候选**对应的记录：别的候选的记录装进来也会被摘要挡住，
        # 但没必要——装一个就够，且装错的风险（拿别份候选的记录）由摘要判据兜住。
        if _from_cache and isinstance(outline, dict):
            _rec = outline.get("plan_verification")
            if isinstance(_rec, dict):
                from shared.content_verification import plan_digest_of
                _dig = plan_digest_of(outline)
                # **装载只有 `seed` 这一个入口**（复核 2026-10-07 三轮 ②）：它跑的是
                # 与解析/缓存读回/统一验收**同一份**记录契约——"缓存那边拒了、这边
                # 直接塞进 `records`"这条路关掉。
                # **把当前候选计划一起交进去**（复核 2026-10-09-r2 P2）：装载入口要能
                # 独立核对**义务支座**——只信记录自报的摘要，等于把「待核集合对不对」
                # 交给被检查的一方。给了计划就走共用判据，读不出视图 ⇒ 不装载。
                if _verify_ctl.seed(_dig, _rec, plan=outline):
                    print("[PLAN] 复用缓存中已验证的核验记录（候选 %s…）——本次不再核验"
                          % _dig[:12])
                else:
                    print("[PLAN] 缓存里的核验记录不合格（摘要不符 / 形状非法 / 规则版本"
                          " / 义务支座不符）⇒ 不复用，按没有记录处理")
        print("[PLAN] 内容核验已开启（候选核验和记录纠正共用最多 %d 次调用；"
              "原文 %s…）" % (_verify_ctl.max_verifications, _novel_id["digest"][:12]))
    _rev = _o.run_plan_revision(_plan0, novel_text, model=model,
                             max_calls=max_revision_calls,
                             deadline_sec=revision_deadline_sec,
                             run_deadline_at=run_deadline_at, budget=_budget,
                             verification=_verify_ctl)
    _plan = _rev.get("plan")
    _final, _ = normalize_plan_ranges(_plan) if isinstance(_plan, dict) else (_plan, [])
    _probs = (_o.plan_acceptance_problems(_final, novel_text)
              if isinstance(_final, dict) else [])
    # **资格只看这一份截止**（复核之六 P1）：`_plan_deadline` = min(整次截止, 本阶段上限)，
    # 与首版/重问/修订/写缓存用的是同一个值。旧写法只看整次截止，本阶段上限更早时
    # 控制器已判 `deadline_exhausted`，这里却放行并写出缓存。
    _past = _plan_deadline is not None and time.monotonic() >= float(_plan_deadline)

    res["plan"] = _final
    res["revision"] = {_k: _rev.get(_k) for _k in
                       ("stop_reason", "problems", "residual_class", "calls", "rounds",
                        "history", "deadline_exhausted", "plan_level_conclusion",
                        "rejections", "quota_exhausted")}
    res["acceptance"] = {
        "problems": list(_probs or []),
        "codes": [str(x.get("code") or "") for x in (_probs or [])],
        "residual_class": residual_class(_probs),
        # `deadline` 优先于 `ok`/`blocked`：过点的计划无论内容如何都**不许下发**，
        # 验收报告的结论就是"时间门"（计划自身的问题仍逐条留在 `problems` 里）。
        "verdict": ("deadline" if _past else ("ok" if not _probs else "blocked")),
    }
    # `executable` 的判据只有这一条（§7.2）：**完整验收为空**且**未过截止**。
    res["executable"] = bool(not _probs and not _past)
    if _verify_ctl is not None:
        # **核验台账单列**（§3.3「单列调用台账，不构成运行授权」）
        res["verification"] = dict(_verify_ctl.as_dict(),
                                   corrections=list(_verify_ctl.corrections),
                                   records=len(_verify_ctl.records))
    if not res["executable"]:
        if _past:
            _code = "deadline_exhausted"
            _detail = "规划截止时刻已到 ⇒ 候选不许下发、不许写缓存"
        else:
            _stop = str(_rev.get("stop_reason") or "")
            # 停止原因就是失败码（`illegal_response`/`no_change`/`loop`/`calls_exhausted`/
            # `deadline_exhausted`/`contract_unclosed`/`budget_infeasible`…）；异常地
            # 出现"ok 但仍有问题"时记 `contract_unclosed`（计划层结论候选）。
            _code = _stop if _stop and _stop != "ok" else "contract_unclosed"
            # **主原因**取控制器那一轮的**真实详情**（复核 2026-10-02 之四 D-1：旧写法
            # 直接拿基线自己的内容问题当 detail，`call_failed: transport reset at gateway`
            # 被 F1 承载问题顶掉——归因反了。基线问题是 main 写诊断时**另列**的附栏，
            # 由 `acceptance.problems` 给，不在这里冒充失败原因）。
            _detail = failure_detail(_rev, problems=_probs)
        return _fail(res, _code, _detail)
    res["failure"] = None

    # 可执行缓存：**只有 executable=True 才写**（§7.5）。缓存命中的版本没被改动过就不重写
    # （保持既有"命中且无需重选 ⇒ 不重写"的行为）；写盘失败**只降级缓存可用性**，
    # 不降级计划可用性，旧文件保留。
    # **留档失败 ⇒ 不覆盖**（复核 2026-10-02 之三 P2）：旧缓存没能留档时，覆盖就等于
    # 把旧稿抹掉且无处恢复——宁可这次不更新缓存，也不丢唯一副本。
    # **发布前再核一次时间门**（复核 2026-10-02 之七）：缓存留档（`_cache_backup`）、
    # 轮转、临时文件准备都算"准备期间"——旧写法只在这之前算过一次，准备期间的耗时会
    # 漏出去（本阶段上限更早时尤其明显）。过点 ⇒ **不发布、保留旧缓存**、终局为时间门。
    def _deadline_hit() -> bool:
        return (_plan_deadline is not None
                and time.monotonic() >= float(_plan_deadline))

    def _downgrade_to_deadline(why: str) -> dict:
        """把已判可执行的计划按**时间门**收口：不下发、不写缓存，报告结论记 `deadline`."""
        print("[PLAN] " + why)
        res["acceptance"]["verdict"] = "deadline"
        res["executable"] = False
        res["failure"] = {"code": "deadline_exhausted", "detail": why,
                          "source": res["source"]}
        res["revision"]["stop_reason"] = "deadline_exhausted"
        res["revision"]["deadline_exhausted"] = True
        return res

    if _deadline_hit():
        return _downgrade_to_deadline(
            "规划截止时刻已到（**缓存发布准备期间**）⇒ 不覆盖缓存、不下发")

    _need_write = (not (_from_cache and not int(_rev.get("calls") or 0))) and not _backup_failed
    if cache_path is not None and cache_key is not None and _need_write:
        try:
            # **发布动作之前**再核一次（复核之七）：留档/轮转本身也要时间，过点就**不许**
            # 动旧缓存——这里返回时盘上那份还是旧的（`.bak` 是新增的副本，不是覆盖）。
            if _deadline_hit():
                return _downgrade_to_deadline(
                    "规划截止时刻已到（**缓存留档/轮转之前**）⇒ 保留旧缓存、不下发")
            # v6.138.1：键变化 = 规则演进导致的重生成——覆盖前旧计划留 .bak 并在
            # 选材退化时告警（2026-09-26 实证：6 句→2 句的坏抽样会连锁打穿下游）
            _o._rotate_outline_cache_on_regen(cache_path, cache_key, _final)
            if _deadline_hit():
                return _downgrade_to_deadline(
                    "规划截止时刻已到（**缓存临时文件准备期间**）⇒ 保留旧缓存、不下发")
            from shared.json_io import (commit_json_swap, discard_json_swap,
                                        prepare_json_swap)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            # **准备与替换必须分开**（复核 2026-10-02 之八 P1）：`atomic_dump_json` 把
            # "写临时文件"与"替换旧文件"合成一步，调用方**没有地方**在两者之间再核一次
            # 截止——注入写入延迟后实测：这一轮按 `deadline_exhausted` 收口，
            # 旧缓存却已经被换掉了（**既发布了、又没下发**：终局检查只挡住下发）。
            _tmp_json = prepare_json_swap(
                cache_path,
                # ⚠️ 外层版本取**模式对应值**（复核 2026-10-05 P1：此前无条件写
                # `PLAN_CONTRACT_VERSION`＝5，而内容是 hybrid 的版本 6 ⇒ 第二次读取
                # 按 `_expect_contract`＝6 比对不上，**缓存永远命中不了**，表现为
                # "每次都重新规划+重新核验"。外层与内容必须一致。
                {"source_hash": cache_key,
                 "plan_contract_version": _expect_contract,
                 "presentation_mode": _mode,
                 # 核验身份随缓存走：命中时据此**复用**已合法确认的核验记录，
                 # 不必为同一份候选再调一次模型（工作包 1「缓存生命周期」）。
                 "verification": (dict(_final.get("plan_verification"))
                                  if isinstance(_final.get("plan_verification"), dict)
                                  else None),
                 "outline": _final},
                ensure_ascii=False, indent=2)
            if _deadline_hit():
                discard_json_swap(_tmp_json)
                return _downgrade_to_deadline(
                    "规划截止时刻已到（**缓存临时文件写入期间**）⇒ **删除临时文件**、"
                    "保留旧缓存、不下发")
            commit_json_swap(cache_path, _tmp_json)
            res["cache"]["written"] = True
        except CacheBackupFailed as exc:
            res["cache"]["backup_error"] = str(exc)
            print(f"[WARN] 大纲缓存**未覆盖**：旧缓存留档失败（{exc}）——旧稿原样保留，"
                  "本次继续使用已验收计划")
        except (OSError, ValueError, TypeError) as exc:
            # 与"读缓存"同一套口径（那里也是这第三种）：**序列化/写入失败只降级缓存
            # 可用性**，不许把一轮合格的规划炸掉（复核之八：临时写入本身就是一个
            # 故障切点，`prepare_json_swap` 已清理残留，这里负责如实记录）
            res["cache"]["write_error"] = str(exc)
            print(f"[WARN] 章节大纲缓存写入失败（本次继续使用已验收计划）: {exc}")

    # 写入期间过点 ⇒ 终局仍是**时间门**（缓存里那份是已验收计划，留着无妨；关键是
    # **这一轮不下发**——否则"过点还能拿到 executable=True"又是一条绕过路径）。
    if _deadline_hit():
        return _downgrade_to_deadline("规划截止时刻已到（**缓存写入期间**）⇒ 不下发")
    return res
def generate_outline(novel_text: str, model: str | None = None,
                     cache_path: Path | None = None,
                     deadline_monotonic: float | None = None) -> dict | None:
    """兼容转发（工作包 §7.3）：**只把通过统一验收的计划**交给旧调用方.

    生产链路（main → `concurrent_extract`）消费 `generate_outline_result`；本函数留给
    旧调用方与兼容测试，**不绕过验收、不自建第二条缓存写路径**：`executable=False`
    ⇒ 返回 None（旧调用方的"大纲生成失败"分支）。
    """
    import step01_script_gen.outline as _o  # R4-2.3 门面中介（还原 monolith patch 语义）
    _res = _o.generate_outline_result(novel_text, model=model, cache_path=cache_path,
                                   deadline_monotonic=deadline_monotonic,
                                   run_deadline_at=deadline_monotonic)
    if not _res.get("executable"):
        _f = _res.get("failure") or {}
        print("[PLAN] 未产出可执行计划（%s：%s）——不下发"
              % (_f.get("code") or "unknown", str(_f.get("detail") or "")[:120]))
        return None
    return _res["plan"]
# 「原文依据/原文证据/end_hook」里的引文提取：**实现迁到 `plan_feasibility.evidence_quotes`**
# （2026-09-30：计划契约门也要读钩子引文，两处各留一份会把同一套引号规则分裂成两个
# 版本）。这里保留旧名 `_evidence_quotes` 作转发，调用点与本文件其余规则不动。
# 兼容范围见那边的注释：成对引号 / 未闭合开引号都认，证据标准不变（≥8 字连续命中）。
def _evidence_quotes(text) -> list:
    """取出「原文依据/原文证据/end_hook」里的引文正文（成对引号或未闭合开引号）."""
    from step01_script_gen.plan_feasibility import evidence_quotes
    return evidence_quotes(text)
#: 身份清单的渲染上限：超过就**显式给出总数**（复核之六 P2 同一条口径——反馈与拒收
#: 记录里不许 `[:N]` 静默省略）。这里渲染出的字符串会**进下一轮的请求**：只点名前几条
#: 会让模型以为剩下的不存在。
_ID_BRIEF_CAP = 12
#: 必保留事实条目里的**承载段**（`｜承载：B2/画面`）——承载关系必须**落进计划**，
#: 否则只在 ops 里存在，`render_execution_contract` 传不给生成器（2026-09-30 复核）。
#: **实现与判据都在 `plan_feasibility`**：那道门是首版/重选版/缓存版**共用**的
#: （复核：「前移到所有计划的生成前验收……不接受『只有重选受约束』」），本文件只保留
#: 旧名转发，不维护第二份实现。
_FACT_CARRIER_SEG = "承载："
#: 元素位置**被其他字段按序号引用**的列表：`shot_beats` 的序号就是 `B{n}`（节拍
#: 载体「台词k」、事实载体 `承载：Bn/台词k`、`hook_carrier` 都按它编号），
#: `dialogue_lines` 的序号就是 `D{n}`（同一批声明的台词侧编号），
#: `required_facts` 的序号就是 `F{n}`（旁白条目的 `fact_refs` 按它引用，
#: 2026-09-30 复核第 7 轮 P1 补入——旧注释写的「没有别的字段按它们的序号引用」
#: 在新增 N 引用之后不再成立）。
_POSITIONAL_FIELDS = (("shot_beats", "B"), ("dialogue_lines", "D"),
                      ("required_facts", "F"))
#: 上面这些字段的名字集合（后面「只 strip、不压缩」的判断用它）
_POSITIONAL_NAMES = tuple(_f for _f, _ in _POSITIONAL_FIELDS)
# 与 prompts.py「总时长合同」同源：合法区间是硬门，目标带只是优先（S34）。
_TARGET_MIN_SEC = DURATION_TARGET_MIN_SEC
_TARGET_MAX_SEC = DURATION_TARGET_MAX_SEC
# 匹配「30s」「30秒」「30 s」
_BUDGET_NUM_RE = __import__("re").compile(r"(\d+(?:\.\d+)?)(\s*[sS秒])")
# ---------------------------------------------------------------------------
# 呈现模式：旧模式（图外旁白） / 新模式（画面文字卡）
# ---------------------------------------------------------------------------
PRESENTATION_MODE_ENV = "STEP01_PRESENTATION_MODE"

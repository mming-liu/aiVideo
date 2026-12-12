"""Step01 plan_feasibility 拆分件：事件契约检查：hook 口播/旁白来源/契约记录/check_event_contract。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations

import re

from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)
from shared import voice_adaptation as _va


from .voice_carrier import (
    NARRATION_LINES_FIELD,
    VOICE_KIND_DIALOGUE,
    VOICE_KIND_NARRATION,
    plan_dialogue_lines,
    plan_narration_entries,
    plan_voice_entries,
    voice_units
)
from .voice_represent import (
    _line_hit_in_units,
    _line_offset_in_units,
    _source_norm,
    shadowed_dialogue_map
)
from .beat_carrier import (
    BEAT_SEG_CARRIER,
    BeatRecord,
    beat_carrier_format_problem,
    safe_decl_int,
    voice_order_records
)
from .evidence_diag import (
    HOOK_SPOKEN_FIELD,
    STOP_LAYER_CANDIDATE,
    STOP_LAYER_FINAL,
    STOP_LAYER_PLAN,
    _diag_identity,
    _dump_diagnostic_json,
    _incomplete_reason,
    fact_carrier,
    fact_evidence_noncontiguous,
    hook_carried_line,
    hook_spoken_lines,
    hook_spoken_quotes,
    parse_carrier_decl,
    shares_terms,
    shares_run,
    strip_fact_carrier,
    uncovered_fact_clauses
)

#: 从这一版起，`hook_spoken` 必须**存在且为字符串数组**（兼容只依据明确版本）
HOOK_SPOKEN_MIN_VERSION = 3
def _plan_contract_version(plan) -> int:
    """计划自带的契约版本（缺失/非法 → 0 = 早于该字段的旧计划）."""
    try:
        return int((plan or {}).get("plan_contract_version") or 0)
    except (TypeError, ValueError):
        return 0
def _hook_spoken_field_records(plan) -> list:
    """`hook_spoken` 字段**自身**的形态核验——**按明确版本**决定口径.

    2026-09-30 复核第 5 轮 P2-3：消费入口不能因为「字段缺失」就退回旧口径。v3 及
    之后的计划必须显式给出该字段（没有必须说出口的台词就给空数组）；裸字符串只对
    **标注了旧版本**的计划兼容。规则演进期的老计划带版本标注（缓存按版本迁移），
    所以「缺字段」在新稿上就是**计划不合格**，而不是「等价于没有钩子要求」。
    """
    _B = "钩子：`hook_spoken` / `hook_carrier` 的声明自身先无条件核验，再核验覆盖"
    if not isinstance(plan, dict):
        return []
    _ver = _plan_contract_version(plan)
    _strict = _ver >= HOOK_SPOKEN_MIN_VERSION
    if HOOK_SPOKEN_FIELD not in plan:
        if _strict:
            return [_problem_record("carrier_hook_spoken_missing", "hook", None, "hook_spoken", "`hook_spoken` 缺失：v%d 计划必须显式声明钩子要求**说出口**的台词"
                        "（没有就填空数组 `[]`），不能靠「没写」表示没有要求" % _ver, _B)]
        return []
    _v = plan.get(HOOK_SPOKEN_FIELD)
    if isinstance(_v, str):
        if _strict:
            return [_problem_record("carrier_hook_spoken_type", "hook", None, "hook_spoken", "`hook_spoken` 必须是字符串数组（v%d 计划不接受裸字符串）：%s"
                        % (_ver, _v[:20]), _B)]
        return []                      # 旧版本标注的计划：兼容读法
    if not isinstance(_v, list):
        return [_problem_record("carrier_hook_spoken_type", "hook", None, "hook_spoken",
                                "`hook_spoken` 必须是字符串数组（现在是 %s）——逐条给钩子要求"
                                "**说出口**的台词原文" % type(_v).__name__, _B)]
    _bad = [x for x in _v if not isinstance(x, str) or not x.strip()]
    if _bad:
        return [_problem_record("carrier_hook_spoken_item", "hook", None, "hook_spoken", "`hook_spoken` 里有空/非法条目（%r）——必须是原文逐字台词"
                        % (str(_bad[0])[:20],), _B)]
    return []
def _problem_record(code, kind, index, path, reason, basis="", fix="",
                    fact_uid="") -> dict:
    """**问题记录**：`code / kind / index / path / reason / basis` + **修法能力** `fix`.

    身份（`kind` 与 `index`）与路径由**生产者**在遍历当前计划时给出——报告层只组合，
    不再从文案里认编号（复核第 33/34 轮：那是"从正文猜编号"）。`detail` 作为兼容别名
    与 `reason` 同值。

    `fix`（复核 2026-10-02 之九 P1）：**这条问题需要哪种修法**——`""` = 操作协议
    （只改已有条目的内容/编号/承载声明）就能表达；`"reselect_dialogue"` = 必须**新增
    或删除台词条目**，操作协议**表达不了**（`dialogue_ops` 只能替换已有编号）。修订
    分流按它决定走操作式还是**受约束的完整计划修订**。没有这个字段，分流只能按 code
    前缀猜（旧写法按"是不是预算问题"分，于是"空台词表"这种内容缺失被送进只能替换的接口）。
    """
    _rec = {"code": code, "kind": kind, "index": index, "path": path,
            "reason": reason, "detail": reason, "basis": basis, "fix": fix}
    # **被修改实体 vs 受影响事实**（复核 2026-10-08 P1）：`kind`/`uid` 说的是**该改谁**
    # （卡片就是卡片、声音单位就是单位），`fact_uid` 另记"这条事实受影响"。
    # 旧写法把空卡片告警写成 `kind=fact, uid=f01`——消费者按 `uid` 找卡片就找错实体
    # （实测：槽位 `slot:card:f01` → 合法回答被判 `repair_slot_target_missing`）。
    if fact_uid:
        _rec["fact_uid"] = str(fact_uid)
    return _rec
def _legacy_problems(records) -> list:
    """兼容转发（工作包 §2.2）：旧接口仍返回**字符串清单**，由结构化记录**渲染**得到；
    反向（把旧字符串解析回记录）不做。
    """
    return [str(r.get("reason") or "") for r in (records or [])]
def _narration_field_records(plan) -> list:
    """`narration_lines` **字段形态**核验（无条件）.

    2026-09-30 复核第 6 轮：旁白可选（空数组 = 本集无旁白），但**形态非法**必须显式
    报错——schema 降级通道（json_schema → json_object）下，模型可能把它写成字符串/
    标量，而读数函数会当"没有旁白"静默放过，等于旁白链在计划层凭空消失。
    """
    if not isinstance(plan, dict) or NARRATION_LINES_FIELD not in plan:
        return []
    _v = plan.get(NARRATION_LINES_FIELD)
    if not isinstance(_v, list):
        return [_problem_record("carrier_narration_field", "plan", None, "narration_lines", "`%s` 必须是对象数组（每项 {text, source, fact_refs}），现在是 %s"
                % (NARRATION_LINES_FIELD, type(_v).__name__), "旁白：`narration_lines` 必须显式给出、形态合规（画外音链不许在计划层凭空消失）")]
    problems: list = []
    _basis = "旁白：`narration_lines` 必须显式给出、形态合规（画外音链不许在计划层凭空消失）"
    def _add(code, kind, index, path, reason):
        problems.append(_problem_record(code, kind, index, path,
                                        reason, _basis))
    for _i, _e in enumerate(_v, 1):
        if not isinstance(_e, dict):
            _add("carrier_narration_item", "narration", _i, "narration_lines[%d]" % (_i - 1), "`%s` 第 %d 项不是对象（%r）——旁白必须写清正文与出处"
                            % (NARRATION_LINES_FIELD, _i, str(_e)[:20]))
            continue
        if not str(_e.get("text") or "").strip():
            _add("carrier_narration_item", "narration", _i, "narration_lines[%d]" % (_i - 1), "`%s` 第 %d 项缺 `text`（旁白正文）" % (NARRATION_LINES_FIELD, _i))
        if not str(_e.get("source") or "").strip():
            _add("carrier_narration_item", "narration", _i, "narration_lines[%d]" % (_i - 1), "`%s` 第 %d 项缺 `source`（出处原文）" % (NARRATION_LINES_FIELD, _i))
        # 2026-09-30 复核第 7 轮 P2：「`fact_refs=[]`、`null`、非法字符串元素都通过；
        # 浮点数和布尔值还会被转成整数引用」。字段形态是契约的一部分——**无条件**核：
        # 必须是数组，元素必须是**真正的整数**（`True`/`2.0`/`"2"` 一律不算）。
        if "fact_refs" not in _e:
            _add("carrier_narration_fact_refs", "narration", _i, "narration_lines[%d].fact_refs" % (_i - 1), "`%s` 第 %d 项缺 `fact_refs`（这条旁白讲出的必保留事实"
                            "序号；没有就写空数组 `[]`）" % (NARRATION_LINES_FIELD, _i))
            continue
        _refs = _e.get("fact_refs")
        if not isinstance(_refs, list):
            _add("carrier_narration_fact_refs", "narration", _i, "narration_lines[%d].fact_refs" % (_i - 1), "`%s` 第 %d 项的 `fact_refs` 必须是**整数数组**（现在是 %s）"
                            "——写 `[]` 表示这条旁白不承载任何事实"
                            % (NARRATION_LINES_FIELD, _i, type(_refs).__name__))
            continue
        _bad = [x for x in _refs if isinstance(x, bool) or not isinstance(x, int)]
        if _bad:
            _add("carrier_narration_fact_refs", "narration", _i, "narration_lines[%d].fact_refs" % (_i - 1), "`%s` 第 %d 项的 `fact_refs` 里有非整数项（%r）——必须写"
                            "整数序号（`2`，不是 `\"2\"`/`2.0`/`true`）"
                            % (NARRATION_LINES_FIELD, _i, str(_bad[0])[:12]))
    return problems
def narration_source_records(entries, novel_text: str) -> list:
    """旁白**出处**核验——`source` 不是「必填文字」（复核第 7 轮 P2）.

    复核的反例：把 `source` 改成"不存在的出处"，契约门仍通过，正文仍被列为已核验旁白。
    两条确定性判据（零模型调用）：

      ① `source` 必须能在原文里**逐字**找到（与台词/旁白正文同一个 `_source_norm` 口径）；
      ② 正文必须**出自该出处**（归一化后 `text ⊆ source`）——只抄另一句原文当出处，
         证明不了这条旁白有依据。

    ⚠️ 判据边界（有意）：这里核的是「出处真实且覆盖正文」，**不是**「出处选得恰当」
    ——同一句原文里哪一段最该当旁白，仍归内容核验（准则 7：不把"没检出"当"没问题"，
    但也不把可判定的部分推给语义层）。
    """
    problems: list = []
    _basis = "旁白条目：`source` 必须逐字来自原文且覆盖正文"
    def _add(code, kind, index, path, reason):
        problems.append(_problem_record(code, kind, index, path,
                                        reason, _basis))
    novel_norm = _source_norm(novel_text)
    if not novel_norm:
        return problems
    for _i, _e in enumerate(entries or [], 1):
        _src = str(_e.get("source") or "").strip()
        if not _src:
            continue                      # 缺出处由形状门报，这里不重复计
        _sn = _source_norm(_src)
        _tn = _source_norm(str(_e.get("text") or ""))
        # 正文本身就不在原文里 ⇒ 归 `evaluate_plan` 的**逐字核验**（`narration_rejected`
        # → `_drop_unverified` 剔除并重映射引用）。契约门在剔除**之前**跑，若在这里
        # 也报一条，就会把「可剔除项」升级成「计划契约未完成」而整章停下——判据越界。
        if _tn and _tn not in novel_norm:
            continue
        if not _sn or _sn not in novel_norm:
            _add("source_narration_not_in_novel", "narration", _i, "narration_lines[%d]" % (_i - 1), "旁白 N%d 的 `source`（出处）在原文里**找不到**——出处必须"
                            "逐字来自原文，不能是任意文字：「%s」" % (_i, _src[:24]))
            continue
        if _tn and _tn not in _sn:
            _add("source_narration_not_in_source", "narration", _i, "narration_lines[%d]" % (_i - 1), "旁白 N%d 的正文**不在这条出处里**（出处另抄了别的原文）："
                            "正文「%s…」/ 出处「%s…」"
                            % (_i, str(_e.get("text"))[:16], _src[:16]))
    return problems
def _hook_carrier_decls(plan, beats, lines) -> tuple:
    """`hook_carrier` 解析 + **无条件**核验（格式/范围/重复/与节拍载体配对）.

    返回 `(decls, problems)`；`decls` 是合法声明 `(节拍号, 方式, 台词号)` 列表，
    供覆盖核验复用（解析与核验同一处，避免两套口径）。
    """
    _raw = [x.strip() for x in
            re.split("[;；,、]", str((plan or {}).get("hook_carrier") or "")) if x.strip()]
    problems: list = []
    _basis = "钩子：`hook_spoken` / `hook_carrier` 的声明自身先无条件核验，再核验覆盖"
    def _add(code, kind, index, path, reason):
        problems.append(_problem_record(code, kind, index, path,
                                        reason, _basis))
    decls: list = []
    seen: set = set()
    for _x in _raw:
        _d = parse_carrier_decl(_x)
        if _d is None:
            _add("carrier_hook_decl_invalid", "hook", None, "hook_carrier", "`hook_carrier` 里的「%s」不是合法声明（只能写 "
                            "`B{n}/台词k` 或 `B{n}/画面`）" % _x[:24])
            continue
        _b, _kind, _k = _d
        if (_b, _kind, _k) in seen:
            _add("carrier_hook_decl_duplicate", "hook", None, "hook_carrier", "`hook_carrier` 里「%s」重复声明" % _x[:24])
            continue
        seen.add((_b, _kind, _k))
        if not 1 <= _b <= len(beats):
            _add("carrier_hook_beat_missing", "beat", _b, "shot_beats[%d].载体" % (_b - 1), "`hook_carrier` 指向不存在的节拍 B%d（共 %d 条）"
                            % (_b, len(beats)))
            continue
        if _kind == "旁白":
            # 复核第 7 轮补口：旁白是**画外音**，承载不了「角色说出口」——
            # 旧实现把它归到「非台词 ⇒ 画面」那一支，报出的消息与实际声明不符。
            _add("carrier_hook_narration_not_spoken", "hook", None, "hook_carrier", 
                "`hook_carrier` 不能声明由**旁白**承载（「%s」）——`hook_spoken` 是"
                "「钩子里必须由**角色说出口**的台词」（必须是 `dialogue_lines` 的子集），"
                "旁白是画外音，不算说出口；请改成承载它的那条 `B{n}/台词k`，或把该句"
                "从 `hook_spoken` 里去掉" % _x[:24])
            continue
        if _kind == "台词" and not 1 <= _k <= len(lines):
            _add("carrier_hook_line_missing", "dialogue", _k, "dialogue_lines[%d]" % (_k - 1), "`hook_carrier` 指向不存在的台词 D%d（选用台词共 %d 句）"
                            % (_k, len(lines)))
            continue
        # 配对：声明必须与**该节拍自己标的载体**一致（声明与标注打架 = 计划自相矛盾）。
        # **2026-10-18（A 窄版）**：`hook_carrier = B{n}/画面` 允许落在**承声节拍**上——
        # 画面承载与声音归属可以同镜；`台词k` 仍必须由标着「台词k」的那条节拍承载。
        _own = BeatRecord.parse(beats[_b - 1]).carrier()
        _want = ("dialogue", _k) if _kind == "台词" else ("visual", None)
        _visual_ok = (_kind == "画面" and _own[0] in ("visual", "dialogue", "narration"))
        if _own != _want and not _visual_ok:
            _own_txt = ("没标载体" if _own[0] is None
                        else ("标注非法" if _own[0] == "invalid"
                              else ("台词%d" % _own[1] if _own[0] == "dialogue"
                                    else ("旁白%d" % _own[1] if _own[0] == "narration"
                                          else "画面"))))
            _want_txt = "画面" if _kind == "画面" else "台词%d" % _k
            _add("carrier_hook_carrier_mismatch", "beat", _b, "shot_beats[%d].载体" % (_b - 1), 
                "`hook_carrier` 声明由 B%d 的「%s」承载，而该节拍自己标的是「%s」"
                "——两处必须一致" % (_b, _want_txt, _own_txt))
            continue
        decls.append(_d)
    return decls, problems
def narration_source_problems(entries, novel_text: str) -> list:
    """兼容转发：旧接口的字符串清单（由 `narration_source_records` 渲染）."""
    return _legacy_problems(narration_source_records(entries, novel_text))
def _narration_field_problems(plan) -> list:
    """兼容转发（旧名）：字符串清单."""
    return _legacy_problems(_narration_field_records(plan))
def _hook_spoken_field_problems(plan) -> list:
    """兼容转发（旧名）：字符串清单."""
    return _legacy_problems(_hook_spoken_field_records(plan))
def plan_contract_problems(plan, *, novel_text: str = "") -> list:
    """兼容转发：旧接口的**问题文案清单**（由 `plan_contract_records` 渲染）.

    新链（`outline.plan_acceptance_problems`）直接消费 `plan_contract_records`
    的结构化记录；这里保留旧形态给既有调用方与日志。
    """
    return _legacy_problems(plan_contract_records(plan, novel_text=novel_text))
def _lightweight_multi_carrier_records(facts, beats, lines, narration_count: int) -> list:
    """S13 轻量多承载：逐条结构校验（节拍存在、编号存在、节拍载体互指）.

    多承载的**内容完整性**不在轻量计划门里判（与单承载同理，轻量模式不做内容核验）；
    它只保证投影/回读不丢、引用闭合，语义由 S13 的分配事务与后续核验负责。
    """
    out: list = []
    for i, fact in enumerate(facts, 1):
        decl = fact_carrier(fact)
        parts = [p.strip() for p in re.split("[、]", decl) if p.strip()]
        if not parts:
            out.append(_problem_record("carrier_fact_missing", "fact", i,
                                       "required_facts[%d].承载" % (i - 1),
                                       "必保留事实 F%d 未声明承载" % i, "计划契约：事实必须有承载"))
            continue
        for part in parts:
            parsed = parse_carrier_decl(part)
            if parsed is None:
                out.append(_problem_record("carrier_fact_decl_invalid", "fact", i,
                                           "required_facts[%d].承载" % (i - 1),
                                           "F%d 的承载声明格式非法：%s" % (i, part[:24]),
                                           "计划契约：承载须 B{n}/台词k、B{n}/画面、B{n}/旁白k"))
                continue
            b, mode, k = parsed
            if not 1 <= b <= len(beats):
                out.append(_problem_record("carrier_fact_beat_missing", "fact", i,
                                           "required_facts[%d].承载" % (i - 1),
                                           "F%d 声明的承载节拍 B%d 不存在（共 %d 条）"
                                           % (i, b, len(beats)), "计划契约：承载节拍必须存在"))
                continue
            kind, tag_k = BeatRecord.parse(beats[b - 1]).carrier()
            if mode == "台词":
                if not 1 <= k <= len(lines):
                    out.append(_problem_record("carrier_fact_line_missing", "fact", i,
                                               "required_facts[%d].承载" % (i - 1),
                                               "F%d 声明的承载台词 D%d 不存在" % (i, k),
                                               "计划契约：承载台词必须存在"))
                elif kind != "dialogue" or tag_k != k:
                    out.append(_problem_record("carrier_fact_label_mismatch", "fact", i,
                                               "required_facts[%d].承载" % (i - 1),
                                               "F%d 指向 B%d/台词%d，但该节拍的载体是 %r"
                                               % (i, b, k, beats[b - 1]),
                                               "计划契约：事实承载与节拍载体必须互指"))
            elif mode == "旁白":
                if not 1 <= k <= narration_count:
                    out.append(_problem_record("carrier_fact_narration_missing", "fact", i,
                                               "required_facts[%d].承载" % (i - 1),
                                               "F%d 声明的承载旁白 N%d 不存在" % (i, k),
                                               "计划契约：承载旁白必须存在"))
                elif kind != "narration" or tag_k != k:
                    out.append(_problem_record("carrier_fact_label_mismatch", "fact", i,
                                               "required_facts[%d].承载" % (i - 1),
                                               "F%d 指向 B%d/旁白%d，但该节拍的载体是 %r"
                                               % (i, b, k, beats[b - 1]),
                                               "计划契约：事实承载与节拍载体必须互指"))
    return out
# Narrow speech-act contradictions only. Similar words or being in the same
# scene cannot make an interrogative an answer. Leave other semantic judgments
# to the final audit; a plausible visual/mixed carrier is not rejected here.
_ASK = re.compile(r"是否|是不是|谁|哪|何(?:人|时|处|故)|怎么|如何|[吗么]\s*$")
_ASK_ACTION = re.compile(r"追问|询问|逼问|质问|问起|问道|问他|问她|问其|问.+(?:谁|哪|何|吗)")
_ANSWER_ACTION = re.compile(r"回答|答道|答称|答说|回应|回话|解释|供述|只说|坦言|否认|承认")
_ANSWER_CONTENT = re.compile(r"(?:未能|没能|没有|没)看清|(?:无法|不能)提供|不知道|不清楚")
_QUESTION_FOLLOWUP = re.compile(r"(?:快|请|如实|老实|赶紧)?(?:说|回答|告诉我)(?:吧|啊)?")
_ORDER_CLAIM = re.compile(r"^(?:并(?:让|叫|命|吩咐)|[^，。；]{0,10}打发).{1,36}$")
_REPORT_CLAIM = re.compile(r"谎称|声称|宣称|解释|报告|告知|说(?:道|是)|告诉")
_ORDER_VOICE = re.compile(r"奉命|命令|吩咐|下令|务必|快去|赶紧|立刻|马上|(?:让|叫|命|令|请).{1,10}去")


def _question_without_answer(line: str) -> bool:
    sentences = [c.strip() for c in re.split(r"[。；;！!？?]", line) if c.strip()]
    return bool(sentences and any(_ASK.search(c) for c in sentences)
                and all((_ASK.search(c) and not _ANSWER_CONTENT.search(c))
                        or _QUESTION_FOLLOWUP.fullmatch(c) for c in sentences))


def lightweight_voice_fact_records(plan: dict) -> list[dict]:
    """Verify narrowly provable mismatches using the actual referenced audio."""
    from shared.fact_metadata import split_claim_evidence

    if not plan.get("lightweight_plan") or plan.get("presentation"):
        return []
    lines = plan_dialogue_lines(plan)
    narrations = [str(e.get("text") or "") for e in plan_narration_entries(plan)]
    out = []
    for i, fact in enumerate(plan.get("required_facts") or [], 1):
        refs = [parse_carrier_decl(p) for p in fact_carrier(fact).split("、")]
        choices = {"台词": lines, "旁白": narrations}
        if not refs or any(not r or r[1] not in choices or not 1 <= r[2] <= len(choices[r[1]])
                           for r in refs):
            continue
        voices = [str(choices[r[1]][r[2] - 1]) for r in refs]
        claim, _ = split_claim_evidence(fact)
        clauses = [c.strip() for c in re.split(r"[，。；,;]", claim) if c.strip()]
        answer = any(not _ASK_ACTION.search(c) and
                     (_ANSWER_ACTION.search(c) or _ANSWER_CONTENT.search(c)) for c in clauses)
        reason = ""
        if answer and all(_question_without_answer(v) for v in voices):
            reason = "事实声明回答或获知结果，但已绑定的声音只有提问；不能用提问代替回答。"
        elif len(clauses) > 1 and _REPORT_CLAIM.search(clauses[0]):
            order = next((c for c in clauses[1:] if _ORDER_CLAIM.fullmatch(c)), "")
            if order and not any(_ORDER_VOICE.search(v) or shares_run(order, v, 2) for v in voices):
                reason = "事实同时声明了通报和另一个指令，已绑定的声音未给出该指令。"
        if reason:
            out.append(_problem_record(
                "carrier_fact_speech_act_mismatch", "fact", i,
                f"required_facts[{i - 1}].承载",
                f"F{i}：{reason} 实际声音：「{' / '.join(voices)[:120]}」",
                "声音承载对照被引用的实际台词/旁白，不对照剧情摘要。",
                fix="重新规划：拆开问与答、通报与指令，选实际原文声音或具体可观察画面。"))
    return out


def plan_contract_records(plan, *, novel_text: str = "") -> list:
    """**计划契约**验收：必保留事实与钩子是否有**有效承载**；返回问题清单（空=通过）.

    2026-09-30 复核裁决：承载关系必须是**计划的一部分**，在生成前的统一入口核对——
    首版、重选版、缓存版走**同一道门**（不接受"只有重选受约束"）。

    核对什么（复核原话：核对实际节拍正文／信息目的及选用台词）：

    - **台词承载**：事实与**选中的那句台词**必须有实质交集，且承载节拍标的载体就是它；
    - **画面承载**：事实与承载节拍的**正文或信息目的**必须有实质交集，且该节拍标
      「载体：画面」（一条节拍同时要承载画面与台词时先 `split`）；
    - **不比对节拍的「原文依据」**——把事实引文抄进一个拍别的东西的节拍，正是复核
      给的反例：引文相同只证明"引的是同一句原文"，证明不了观众能从画面得知这条事实。
      「信息目的」是**声明**，单独成立不算画面演出，故与正文**同权**参与比对
      （审计仍是第二道防线）。
    - **钩子**：`end_hook` 明确要求说出口时，那句必须**整句**在 `dialogue_lines` 里，
      并有节拍承载（`hook_carrier`）。
    """
    from .decl_ops import PRESENTATION_MIN_VERSION  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    from .presentation import presentation_records  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    if not isinstance(plan, dict) or not plan:
        return []            # 计划缺失/字段缺失由 `evaluate_plan` 的 fail-closed 判
    # **顺序契约先于模式分派**（2026-11-15 run k）：两种模式共用 `dialogue_lines`
    # 的数组编号与节拍「载体：台词k」；承载次序唯一且与数组序不一致时必须显式报出，
    # 不能等生成侧按 D 号判首次出现序才失败。
    _voice_order = voice_order_records(plan)
    # **按模式分派**（主专题 §2）：v6 的 `screen_hybrid` 读**结构化关系**
    # （`presentation.fact_bindings`），不再解析 `｜承载：…` 文案——旧文案在新模式里
    # 只是显示，不另作权威判据。v5 走下面的旧路径，一个字都不改。
    if _plan_contract_version(plan) >= PRESENTATION_MIN_VERSION:
        # Phase 2（2026-12-07）：规划层独立 LLM 内容核验已退役——v6 呈现协议只跑
        # 确定性关系/形状验收，语义覆盖核查统一留给终审。
        return _voice_order + presentation_records(plan, novel_text=novel_text)
    from shared.fact_metadata import (LEGACY_ACCEPTANCE_FIELD,
                                      LIGHTWEIGHT_ACCEPTANCE_VERSION,
                                      SEMANTIC_ACCEPTANCE_VERSIONS)
    _semantic = LEGACY_ACCEPTANCE_FIELD in plan
    if _semantic and plan[LEGACY_ACCEPTANCE_FIELD] not in SEMANTIC_ACCEPTANCE_VERSIONS:
        return _voice_order + [_problem_record("planning_acceptance_version_invalid", "plan", None,
                                LEGACY_ACCEPTANCE_FIELD, "未知的计划验收版本")]
    #: 轻量计划身份块不成立（缺失 / 原文摘要不符）时不行——身份是下游消费的前提。
    if _semantic and plan[LEGACY_ACCEPTANCE_FIELD] == LIGHTWEIGHT_ACCEPTANCE_VERSION:
        from step01_script_gen.lightweight_plan import identity_problems
        _lw_bad = identity_problems(plan, novel_text)
        if _lw_bad:
            return _voice_order + [_problem_record(
                "lightweight_plan_identity_invalid", "plan", None, "lightweight_plan",
                "轻量计划身份不成立（%s）" % _lw_bad)]
    facts = [str(f) for f in (plan.get("required_facts") or [])]
    if not facts:
        return _voice_order   # 必保留事实清单本身为空 = 计划不合格，归 `_validate_outline`
    beats = [str(b) for b in (plan.get("shot_beats") or [])]
    lines = plan_dialogue_lines(plan)
    # S13（2026-11-24）：轻量计划的多承载事实走**结构**校验；单承载事实仍走下面的完整
    # 旧路径（语义交集判据不变）。多承载只在隔离实验里出现，v1 缓存不会被它命中。
    if any("、" in fact_carrier(f) for f in facts):
        # 多承载不能绕过已有身份/反向引用；在**完整载体集合**上核对双向引用，
        # 不能把多承载事实逐个伪装成单承载计划（会人为拆散 narration refs）。
        _multi = _lightweight_multi_carrier_records(
            facts, beats, lines, len(plan_narration_entries(plan)))
        _narrs = plan_narration_entries(plan)
        _first_narr = {}
        _all_narr = {}
        _reduced = []
        for _i, _f in enumerate(facts, 1):
            _parts = [x for x in fact_carrier(_f).split("、") if x.strip()]
            for _p in _parts:
                _parsed = parse_carrier_decl(_p)
                if _parsed and _parsed[1] == "旁白" and 1 <= _parsed[2] <= len(_narrs):
                    _all_narr.setdefault(_i, set()).add(_parsed[2])
            _first = _parts[0] if _parts else ""
            _parsed = parse_carrier_decl(_first)
            if _parsed and _parsed[1] == "旁白":
                _first_narr[_i] = _parsed[2]
            if "、" in fact_carrier(_f):
                _f = _f.replace("｜承载：" + fact_carrier(_f), "｜承载：" + _first)
            _reduced.append(_f)
        # 缩成首承载时，narration refs 也要同步缩成首承载，否则合法多承载会被误报。
        _patched_narr = []
        for _k, _line in enumerate([dict(x) for x in _narrs], 1):
            _line["fact_refs"] = [_i for _i, _k2 in _first_narr.items() if _k2 == _k]
            _patched_narr.append(_line)
        # 递归只做**单载体结构**校验：这里传的是收缩后的计划副本，直接在副本上重跑
        # 同一份确定性契约判据（Phase 2 已无核验记录参与验收）。
        _legacy = plan_contract_records(
            dict(plan, required_facts=_reduced, narration_lines=_patched_narr),
            novel_text=novel_text)
        # 完整集合上的双向引用：每个旁白承载都要登记该事实；每条 refs 都要有承载。
        for _i, _ks in _all_narr.items():
            for _k in sorted(_ks):
                _refs = _narrs[_k - 1].get("fact_refs") or []
                if _i not in _refs:
                    _multi.append(_problem_record(
                        "carrier_narration_fact_ref_missing", "fact", _i,
                        "required_facts[%d].承载" % (_i - 1),
                        "多承载事实 F%d 的旁白承载 N%d 未在 fact_refs 反向登记"
                        % (_i, _k), "计划契约：旁白承载必须反向登记事实编号"))
        for _k, _line in enumerate(_narrs, 1):
            for _ref in (_line.get("fact_refs") or []):
                if _k not in _all_narr.get(int(_ref), set()):
                    _multi.append(_problem_record(
                        "carrier_narration_fact_mismatch", "fact", int(_ref),
                        "required_facts[%d].承载" % (int(_ref) - 1),
                        "旁白 N%d 的 fact_refs 登记了没有该旁白承载的事实 F%s"
                        % (_k, _ref), "计划契约：旁白前后向引用必须互指"))
        _seen, _out = set(), []
        for _r in _multi + _legacy:
            _key = (_r.get("code"), _r.get("kind"), _r.get("index"), _r.get("path"))
            if _key in _seen:
                continue
            _seen.add(_key)
            _out.append(_r)
        return _out
    problems: list = list(_voice_order)
    # **格式先于承载语义**：分隔符写错（`；载体：` / `|载体：` / `｜载体:`）时
    # `BeatRecord.carrier()` 读不到载体段，后面每条事实都会误报「该节拍没有标载体」。
    # 先把可执行的格式修法放在最前面，报告层不必让模型从一串语义失败里反推分隔符。
    for _i, _b in enumerate(beats, 1):
        _fmt = beat_carrier_format_problem(_b, _i)
        if _fmt:
            problems.append(_fmt)
    _basis = "计划契约：每条必保留事实与钩子都必须有**有效承载**（事实的「承载：Bn/…」与节拍上的「载体：…」必须互指）"
    def _add(code, kind, index, path, reason, fix=""):
        problems.append(_problem_record(code, kind, index, path,
                                        reason, _basis, fix=fix))
    for i, fact in enumerate(facts, 1):
        _decl = fact_carrier(fact)
        if not _decl:
            _add("carrier_fact_missing", "fact", i, "required_facts[%d].承载" % (i - 1), 
                "必保留事实 F%d 未声明承载（每条事实都要给「｜承载：B{n}/台词k」"
                "「｜承载：B{n}/画面」或「｜承载：B{n}/旁白k」——哪条节拍真的把它"
                "演出来／说出来／讲出来）" % i)
            continue
        _p = parse_carrier_decl(_decl)
        if _p is None:
            _add("carrier_fact_decl_invalid", "fact", i, "required_facts[%d].承载" % (i - 1), "F%d 的承载声明格式非法（须 `B{n}/台词k`、`B{n}/画面` "
                            "或 `B{n}/旁白k`）：%s" % (i, _decl[:24]))
            continue
        _b, _mode, _k = _p
        if not 1 <= _b <= len(beats):
            _add("carrier_fact_beat_missing", "fact", i, "required_facts[%d].承载" % (i - 1), "F%d 声明的承载节拍 B%d 不存在（共 %d 条节拍）"
                            % (i, _b, len(beats)))
            continue
        _rec = BeatRecord.parse(beats[_b - 1])
        _kind, _tag_k = _rec.carrier()
        _claim = strip_fact_carrier(fact)
        if _mode == "台词":
            if not 1 <= _k <= len(lines):
                _add("carrier_fact_line_missing", "fact", i, "required_facts[%d].承载" % (i - 1), "F%d 声明的承载台词 D%d 不存在（共 %d 句）"
                                % (i, _k, len(lines)),
                     # **改动"必须有台词"这一条**：表为空时改承载指向也救不了（计划不能
                     # 一句台词都不选），只能补选内容 ⇒ 操作协议表达不了。表非空时改指到
                     # 已有台词/画面就能闭合 ⇒ 操作式可表达。
                     fix=("reselect_dialogue" if not lines else ""))
                continue
            if (_kind, _tag_k) != ("dialogue", _k):
                if _kind == "invalid":
                    _add("carrier_beat_label_invalid", "beat", _b, "shot_beats[%d].载体" % (_b - 1), 
                        "F%d 声明的承载节拍 B%d 的载体标注**非法**（%s）——只能写 `画面`、"
                        "`台词k` 或 `旁白k`"
                        % (i, _b, _rec.get(BEAT_SEG_CARRIER).strip()[:20]))
                else:
                    _add("carrier_fact_line_mismatch", "fact", i, "required_facts[%d].承载" % (i - 1),
                        "F%d 声明由 B%d 承载「台词%d」，但该节拍的载体标注不是它"
                        "——一条节拍只能标**一个**载体：k 句台词要各配一条标着"
                        "「载体：台词k」的节拍，把它们**分散开**"
                        % (i, _b, _k))
                continue
            _noncontig = fact_evidence_noncontiguous(fact, novel_text)
            if _noncontig:
                _add("fact_evidence_noncontiguous", "fact", i,
                     "required_facts[%d].原文证据" % (i - 1),
                     "F%d 由台词 D%d 逐字承载，但它的「原文证据」%s——逐字承载只能"
                     "取一段连续原文，本条事实在修订轮无论改哪条台词/旁白都只能"
                     "覆盖一半（事实正文冻结，修订协议改不了）。修法：在规划层把它"
                     "拆成两条事实，每条只引用一段连续原文并各自选承载；"
                     "或改由画面承载（画面可以转述）" % (i, _k, _noncontig),
                     fix="规划层拆分事实，或改由画面承载")
                continue
            _missing, _judged = uncovered_fact_clauses(
                fact, str(lines[_k - 1]), verbatim=True)
            if not _semantic and _missing:
                if len(_missing) == _judged:
                    _add("carrier_fact_line_unrelated", "fact", i,
                         "required_facts[%d].承载" % (i - 1),
                         "F%d 声明的承载台词 D%d 与这条事实**没有交集**（讲的是另一件事）："
                         "「%s」" % (i, _k, str(lines[_k - 1])[:24]))
                else:
                    _add("carrier_fact_line_incomplete", "fact", i,
                         "required_facts[%d].承载" % (i - 1),
                         _incomplete_reason(i, "台词 D%d" % _k, lines[_k - 1], _missing))
        elif _mode == "旁白":
            # 2026-09-30 复核第 6 轮：事实可以由图外旁白讲出来（`｜承载：Bn/旁白k`），
            # 但**旁白必须是计划里编号的条目**（`narration_lines` 第 k 条），且与该节拍
            # 自己的载体标注一致——「编号有效」不等于「事实被表达」，后者交内容核验。
            _narr = plan_narration_entries(plan)
            if not 1 <= _k <= len(_narr):
                _add("carrier_fact_narration_missing", "fact", i, "required_facts[%d].承载" % (i - 1), "F%d 声明的承载旁白 N%d 不存在（计划共 %d 条旁白）——"
                                "旁白必须先写进 `narration_lines` 才能被承载"
                                % (i, _k, len(_narr)))
                continue
            if (_kind, _tag_k) != ("narration", _k):
                if _kind == "invalid":
                    _add("carrier_beat_label_invalid", "beat", _b, "shot_beats[%d].载体" % (_b - 1), 
                        "F%d 声明的承载节拍 B%d 的载体标注**非法**（%s）——只能写 `画面`、"
                        "`台词k` 或 `旁白k`"
                        % (i, _b, _rec.get(BEAT_SEG_CARRIER).strip()[:20]))
                else:
                    _add("carrier_fact_narration_mismatch", "fact", i, "required_facts[%d].承载" % (i - 1),
                        "F%d 声明由 B%d 承载「旁白%d」，但该节拍的载体标注不是它"
                        "——一条节拍只能标**一个**载体：k 条旁白要各配一条标着"
                        "「载体：旁白k」的节拍，把它们**分散开**，不要都挂在同一条上"
                        % (i, _b, _k))
                continue
            # 2026-09-30 复核第 7 轮 P2：「互相登记」此前**单向可绕**——事实侧声明
            # `承载：B1/旁白1`，而 N1 的 `fact_refs` 写成 `[]`／`null`／非法项就整条
            # 免检（旧实现在这里带 `if _refs and`）。两处登记必须**无条件**互指
            # （与 `hook_spoken` ↔ `hook_carrier` 同口径）。
            _refs = _narr[_k - 1].get("fact_refs") or []
            if i not in _refs:
                _add("carrier_narration_fact_unregistered", "narration", _k, "narration_lines[%d].fact_refs" % (_k - 1), 
                    "F%d 声明由旁白 N%d 承载，但该旁白条目的 `fact_refs` 里没有 F%d"
                    "——事实侧与旁白侧必须互相登记（这条旁白要把 F%d 写进自己的 "
                    "`fact_refs`）" % (i, _k, i, i))
            # 复核 2026-10-04 第四轮 P1：**旁白正文也必须真的表达这条事实**。
            # 台词（`shares_run`）与画面（`shares_terms`）都有内容核验，旁白此前只有
            # 「编号有效 + 两处互指」——实测漏口：第三轮真实响应把四条旁白缩成一条
            # 「杨家的主人姓杨名旭，字文轩，今年刚及弱冠。」并登记 `fact_refs=[1,2,3,4]`，
            # 两处引用改对之后**统一验收返回零问题**，而「四年前丧父、十六岁接手家业」
            # 「三年孝期刚过便考中诸生」「听香是前几日买来的青楼女子」三条事实**没有
            # 任何正文表达**（下游要求旁白逐字保留，生成侧补不回来）。
            #
            # 判据沿用**台词那条**关系（`shares_run`）：旁白正文按契约必须逐字来自原文
            # （`text ⊆ source ⊆ 原文`，见 `narration_source_records`），与「选中的台词」
            # 同类；画面节拍是**转述**，才用更松的 `shares_terms`。不新造阈值、不看人物名
            # 重合、不做关键词匹配——与既有两条同一套口径。
            _noncontig = fact_evidence_noncontiguous(fact, novel_text)
            if _noncontig:
                _add("fact_evidence_noncontiguous", "fact", i,
                     "required_facts[%d].原文证据" % (i - 1),
                     "F%d 由旁白 N%d 逐字承载，但它的「原文证据」%s——逐字承载只能"
                     "取一段连续原文，本条事实在修订轮无论改哪条台词/旁白都只能"
                     "覆盖一半（事实正文冻结，修订协议改不了）。修法：在规划层把它"
                     "拆成两条事实，每条只引用一段连续原文并各自选承载；"
                     "或改由画面承载（画面可以转述）" % (i, _k, _noncontig),
                     fix="规划层拆分事实，或改由画面承载")
                continue
            _ntext = str(_narr[_k - 1].get("text") or "")
            # **同一条判据边界**（`narration_source_records` 已有裁决）：正文本身
            # 不在原文 ⇒ 它本来就该由 `evaluate_plan` 的逐字核验剔除并重映射引用；
            # 这里再报一条，可剔除项会被升级成「契约未完成」而在剔除**之前**停下整章。
            _nn = _source_norm(_ntext)
            _novel_norm = _source_norm(novel_text)
            _droppable = bool(_nn) and bool(_novel_norm) and _nn not in _novel_norm
            _missing, _judged = uncovered_fact_clauses(fact, _ntext, verbatim=True)
            if not _semantic and not _droppable and _missing:
                # 身份按**事实侧**给（与同族 `carrier_fact_narration_mismatch` 同形）：
                # 要改的是「F_i 声明由谁承载」，路径落在该事实的承载字段上。
                if len(_missing) == _judged:
                    _add("carrier_fact_narration_unrelated", "fact", i,
                         "required_facts[%d].承载" % (i - 1),
                         "F%d 声明的承载旁白 N%d 的正文与这条事实**没有交集**"
                         "（讲的是另一件事）：「%s」" % (i, _k, _ntext[:24]))
                else:
                    _add("carrier_fact_narration_incomplete", "fact", i,
                         "required_facts[%d].承载" % (i - 1),
                         _incomplete_reason(i, "旁白 N%d" % _k, _ntext, _missing))
        else:
            # **声画共镜（A 窄版，2026-10-18 用户裁决"允许"）**：
            # 事实按 `B<uid>/画面` 声明画面承载，而该节拍自身的标签是 `旁白k`/`台词k` 时，
            # **不再拒绝**——声音归属记在节拍的载体标签上，事实承载记在事实的 `承载` 字段上，
            # 两者是不同字段、往返不丢（已离线验证）。仍拒绝：无标签、非法标签、
            # 标了旁白/台词但编号对不上（那属于声音契约问题，由后面的语音检查处理）。
            if _kind not in ("visual", "narration", "dialogue"):
                _tag = ("该节拍没有标载体" if _kind is None
                        else ("该节拍的载体标注**非法**（%s）——只能写 `画面`、`台词k` "
                              "或 `旁白k`"
                              % _rec.get(BEAT_SEG_CARRIER).strip()[:20]
                              if _kind == "invalid"
                              else "该节拍标的是「载体：%s%s」"
                                   % ("台词" if _kind == "dialogue" else "旁白", _tag_k)))
                # 复核之十二 P2：**生产者只说“要求”，不说“用哪个操作”**——
                # 历史文案曾写「请把它**拆成两条**」，而完整计划轮的核心守卫**禁止**改
                # `shot_beats`（条数与正文逐项比对）⇒ 实测：模型照建议拆了节拍（先后 3 轮）、
                # 每轮都被 `core_field_changed: shot_beats` 拒收。能做什么操作由**接口层**说。
                # **2026-10-18（A 窄版）**：不再需要拆分——画面承载与声音归属可落在同一节拍，
                # 本条只报"该节拍缺少合法载体登记"。
                _add("carrier_fact_visual_mismatch", "fact", i, "required_facts[%d].承载" % (i - 1),
                    "F%d 声明由 B%d 的**画面**承载，但%s——该节拍需要一个**合法载体登记**"
                    "（`画面`、`台词k` 或 `旁白k`）；无登记或登记非法时，无法确认这条节拍"
                    "到底演/说了什么。画面承载与声音归属**可以落在同一节拍**。"
                    % (i, _b, _tag))
                continue
            # 画面承载只认**正文**（镜头真的拍什么）：2026-09-30 复核给的漏口是
            # 「只在『本镜信息目的』里抄一遍事实」——那是**声明**，不是演出。
            _body = _rec.body
            # ⚠️ 画面是**转述**载体：合法形态是"用画面演出"，不是"逐字复述证据"
            # （实测 `F5 …「那个昨夜死掉」/载体「后院马车中躺着杨旭发臭的尸体」` 就是
            # 合法演出）。所以这里保持既有的"筛错指"关系，**不做**逐分句覆盖——
            # 完整承载交内容核验（审计），与 `test_agent_patient_swap_...` 同一条边界。
            if (not _body.strip() if _semantic else not shares_terms(_claim, _body, 2)):
                _add("carrier_fact_visual_unrelated", "fact", i, "required_facts[%d].承载" % (i - 1),
                    "F%d 声明的承载节拍 B%d 的正文／信息目的与这条事实**没有交集**"
                    "（共享要素不足：该节拍讲的是另一件事）：「%s」"
                    % (i, _b, _rec.body[:28]))
    # ---- 旁白条目的镜像自洽：`fact_refs` 指向的事实必须回头声明由它承载 ----
    # 两处登记必须一致（与 `hook_spoken`↔`hook_carrier` 同一口径）：只有一侧写，
    # 另一侧就会在变换/重选后各说各话。
    _narr_all = plan_narration_entries(plan)
    problems.extend(narration_source_records(_narr_all, novel_text))
    for _ni, _ne in enumerate(_narr_all, 1):
        if not _ne.get("source"):
            _add("carrier_narration_source_missing", "narration", _ni, "narration_lines[%d]" % (_ni - 1), "旁白 N%d 缺少 `source`（出处原文）——旁白必须注明它出自"
                            "原文哪一句，不能只写正文" % _ni)
        for _fi in (_ne.get("fact_refs") or []):
            if not 1 <= _fi <= len(facts):
                _add("carrier_narration_fact_missing", "narration", _ni, "narration_lines[%d].fact_refs" % (_ni - 1), "旁白 N%d 的 `fact_refs` 指向不存在的必保留事实 F%d"
                                "（共 %d 条）" % (_ni, _fi, len(facts)))
                continue
            _p2 = parse_carrier_decl(fact_carrier(facts[_fi - 1]))
            if not (_p2 and _p2[1] == "旁白" and _p2[2] == _ni):
                _add("carrier_narration_fact_mismatch", "narration", _ni, "narration_lines[%d]" % (_ni - 1), "旁白 N%d 声明它承载 F%d，但 F%d 的承载声明不是 "
                                "`B…/旁白%d`——事实侧与旁白侧必须互相登记"
                                % (_ni, _fi, _fi, _ni))
    # ---- 钩子：**无条件**核验声明自身，再核验它覆盖了全部要求 ----
    # 2026-09-30 复核第 4 轮 P2：旧实现只在「检出说出口要求」时才看这个字段，且只看
    # 覆盖——`B2/台词2；B3/台词99`（台词越界）、多余但对不上的声明、以及**没有说出口
    # 要求时**的非法写法全都照过。声明自身的格式/范围/重复/配对先无条件核验。
    _hqs = hook_spoken_quotes(plan)
    problems.extend(_hook_spoken_field_records(plan))
    problems.extend(_narration_field_records(plan))
    _decls, _hc_problems = _hook_carrier_decls(plan, beats, lines)
    problems.extend(_hc_problems)
    if _hqs:
        _named = {d[2] for d in _decls if d[1] == "台词"}
        for _q in _hqs:
            _hk = hook_carried_line(plan, _q)
            if not _hk:
                _add("carrier_hook_line_missing", "hook", None, "hook_spoken", 
                    "钩子要求说出口的「%s」不在选用台词里——必须先**整句**进入 "
                    "dialogue_lines（只说开头不算）" % str(_q)[:24],
                    # 修法就是"把那句整句选进台词表" = **新增条目** ⇒ 操作协议表达不了
                    fix="reselect_dialogue")
                continue
            if _hk not in _named:
                _add("carrier_hook_unlabeled", "dialogue", _hk, "dialogue_lines[%d]" % (_hk - 1), "钩子那句（D%d）没有承载节拍——`hook_carrier` 里没有"
                                "它的声明（形如 `B{n}/台词%d`）" % (_hk, _hk))
                continue
            _d = [x for x in _decls if x[1] == "台词" and x[2] == _hk][0]
            if not 1 <= _d[0] <= len(beats):
                _add("carrier_hook_beat_missing", "hook", None, "hook_carrier", "钩子声明的承载节拍 B%d 不存在（共 %d 条节拍）"
                                % (_d[0], len(beats)))
            elif BeatRecord.parse(beats[_d[0] - 1]).carrier() != ("dialogue", _hk):
                _add("carrier_hook_carrier_mismatch", "beat", _d[0], "shot_beats[%d].载体" % (_d[0] - 1), "钩子声明由 B%d 承载 D%d，但该节拍的载体标注不是它"
                                % (_d[0], _hk))
    # 多声明（**无条件**）：`hook_carrier` 里出现的每一句台词都必须在 `hook_spoken` 里。
    # 复核第 4 轮点名：没有说出口要求时，声明 `B1/台词1` 这种「多余但对得上」的条目
    # 此前完全不核（`_hqs` 为空就整段跳过）——声明与要求必须一一对应。
    _required = {hook_carried_line(plan, _q) for _q in _hqs}
    _extra = sorted(d[2] for d in _decls if d[1] == "台词" and d[2] not in _required)
    if _extra:
        _add("carrier_hook_extra_decl", "hook", None, "hook_carrier", 
            "`hook_carrier` 多声明了 D%s——`hook_spoken` 只要求说出口 %s；"
            "钩子没要求说出口的那句不要写进承载声明（纯画面钩子请给空串）"
            % (_extra, sorted(_required) or "（无）"))
    # Phase 2（2026-12-07）：规划层不再做独立的 LLM 内容核验——`plan_verification`
    # 记录退役，语义覆盖核查统一留给终审。这里只保留确定性判据。
    return problems

def _copy_or_raw(value):
    """逐字段副本的**类型安全**取法：列表复制一份；非列表**原样返回**（如实写出来）.

    非列表时 `list(value)` 会抛 `TypeError`（实测 `required_facts=7`）——留档出口不许
    成为异常源，否则"结构不合格"这件事在落盘这一步就丢了（复核第 43 轮 P1）。
    """
    return list(value) if isinstance(value, list) else value
def dump_plan_contract_invalid(chapter_dir, plan, problems, *, stop_reasons=None,
                               problem_records=None) -> None:
    """把契约问题落成**诊断产物** `step01_plan_contract_invalid.json`（准则 7：失败看得见）.

    `problems` 必须是**唯一完整验收报告**（`outline.plan_acceptance_problems`）的清单——
    落盘的 `plan` 重喂它必得同一批（回放契约；复核第 44 轮 P2：首次契约门一度只落
    `plan_contract_problems` 的**局部**清单，落盘 1 条而回放 2~11 条）。
    `stop_reasons` 记**触发本次停在计划层**的那几条（契约族的真子集）——
    "为什么停"与"完整清单"分成两个字段，读者不必从完整清单里猜。

    与 `step01_plan_infeasible.json` **分开写**：那份是「装不下」的读数，这份是
    「取舍没做完」的清单——混在一起会把登记问题读成内容结论。

    2026-09-30 复核第 5 轮 P2-4：诊断必须能**逐字回放**——旧实现只挑了几个字段落盘
    （漏了 `hook_spoken`），把冻结产物交回同一个函数会得到**不一样的问题清单**
    （实测第二章冻结产物记 5 项、回放得 6 项：多的正是钩子声明那条）。现在落盘
    **整份计划**（`plan`）+ 契约版本 + 运行身份，回放与现场判定必然一致；上面的
    逐字段副本保留，供人工速读与既有消费者。
    """
    from .decl_ops import PLAN_CONTRACT_VERSION  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    if chapter_dir is None:
        return
    import copy
    from pathlib import Path
    from shared.config import duration_band
    # 身份四件套（run_id / written_at / stop_layer / 计划本体的契约版本）由
    # `_diag_identity` 统一提供；落盘走公共出口（准则 7：写盘失败必告警）。
    _dump_diagnostic_json(
        Path(chapter_dir) / "step01_plan_contract_invalid.json",
        dict(_diag_identity(STOP_LAYER_PLAN, plan), **{
            "verdict": "plan_contract_invalid",
            "duration_band": duration_band(),
            "problem_records": copy.deepcopy(problem_records),
            "conclusion": "plan_incomplete",
            "contract_version": PLAN_CONTRACT_VERSION,
            #: **完整验收**的问题清单（回放契约：`plan` 重喂 `plan_acceptance_problems` 必得同一批）
            "problems": list(problems),
            #: 触发"停在计划层"的原因（契约族）——`problems` 的**真子集**
            "stopped_by": (list(stop_reasons) if stop_reasons is not None
                           else list(problems)),
            #: **完整验收输入**（离线回放用；判据函数直接吃它）
            "plan": copy.deepcopy(plan) if isinstance(plan, dict) else plan,
            # 逐字段副本仅供人工速读：**列表原样复制，非列表原样留**——结构不合格时
            # 旧写法 `list(7)` 会在这里抛 `TypeError`，留档出口自己成了异常源
            # （复核第 43 轮 P1 同类：入口/守卫/留档的前置操作都要在统一协议内）
            "required_facts": _copy_or_raw((plan or {}).get("required_facts")),
            "shot_beats": _copy_or_raw((plan or {}).get("shot_beats")),
            "dialogue_lines": list(plan_dialogue_lines(plan)),
            "hook_spoken": list(hook_spoken_lines(plan)),
            "hook_carrier": (plan or {}).get("hook_carrier"),
            "end_hook": (plan or {}).get("end_hook")}),
        what="契约诊断")
def plan_identity(plan) -> str:
    """**计划版本身份**：节拍序列 + 选用台词序列（逐字）的指纹（12 位十六进制）.

    2026-09-27 复核点名的「同号误认」：`plan_refs` 是**对着某一份计划**作的声明
    （`B1..Bn` 按 `shot_beats` 的**位置**编号）。重选一旦改动节拍——尤其
    `insert_after` / `split` 会**重排编号**——旧声明可能**编号仍在范围内**却指向
    完全不同的节拍；只查「在不在范围内」会把它当成本轮计划的声明静默放行。

    身份**只由编号的所指决定**：节拍文本序列 + 台词文本序列。合同无关字段
    （时间预算、人物动机、`plan_replan` 留档等）不进指纹——它们变了不改编号含义。
    """
    import hashlib
    _h = hashlib.sha256()
    for _key in ("shot_beats", "dialogue_lines"):
        _h.update(("\x00" + _key + "\x00").encode("utf-8"))
        for _x in ((plan or {}).get(_key) or []):
            _h.update((str(_x or "") + "\n").encode("utf-8"))
    # 2026-09-30 复核第 6 轮：旁白条目也按**序号**被引用（`旁白k`），它的增删/改写
    # 同样改变编号含义 ⇒ 必须进计划身份（否则旧稿的 `旁白k` 声明会被当成本轮有效）。
    _h.update("\x00narration_lines\x00".encode("utf-8"))
    for _e in plan_narration_entries(plan):
        _h.update((str(_e.get("text") or "") + "\n").encode("utf-8"))
        if "voice_role" in _e:
            _h.update(("\x00voice_role\x00" + _e["voice_role"] + "\x00").encode("utf-8"))
    # 改编块也是编号含义的一部分：同一基底换一套播出文本，旧 plan_refs 不得复用。
    _block = (plan or {}).get("voice_adaptations")
    if _block:
        _entries = _block.get("entries") if isinstance(_block, dict) else _block
        _h.update(("\x00voice_adaptations\x00" + _va.entries_digest(_entries)).encode("utf-8"))
    # S02：发声语义同属编号含义——同一条 Dk 从「说出口」改成「心声」会改变观众/在场者
    # 听到的东西，旧稿的 plan_refs 不能再当成本轮声明。旧计划没有契约块 ⇒ 指纹不变。
    _speech = (plan or {}).get("speech")
    if isinstance(_speech, dict) and _speech:
        _voices = _speech.get("voices") if isinstance(_speech.get("voices"), dict) else {}
        _h.update(b"\x00speech\x00")
        _h.update(str(int(_speech.get("version") or 0)).encode("utf-8"))
        for _ref in sorted(_voices, key=lambda r: (str(r)[:1],
                                                   int(str(r)[1:]) if str(r)[1:].isdigit() else 0)):
            _item = _voices.get(_ref)
            _h.update(("\x00%s\x00%s" % (_ref, (_item or {}).get("voice_delivery")
                                         if isinstance(_item, dict) else "")).encode("utf-8"))
    return _h.hexdigest()[:12]
def plan_identity_mismatch(script, plan) -> str:
    """脚本携带的计划身份与本轮计划**不符**时返回原因；相符 / 无身份 → `""`。

    「不符」是**可证**的过期声明（`plan_refs` 的编号指的不是同一条节拍）；
    「无身份」是**不可核**（早于本字段的历史稿）——两者必须分开处置：前者拒收/排除，
    后者按兼容政策放行但**不得**称其「通过了本轮事件契约」。
    """
    _decl = str((script or {}).get("plan_id") or "").strip()
    if not _decl:
        return ""
    _cur = plan_identity(plan)
    if not _cur or _decl == _cur:
        return ""
    return ("plan_refs 是对**另一版计划**（%s）作的声明，当前计划是 %s——编号即使仍在"
            "范围内也不指向同一条节拍，必须按当前计划重新声明" % (_decl, _cur))
def bind_plan_identity(script: dict, plan) -> str:
    """给**新稿**绑定本轮计划身份；**已有身份一律不覆盖**（返回最终身份）。

    安全关键点就在「不覆盖」：候选稿的 `plan_refs` 是模型**对着本轮计划**写的，
    所以调用方可以替它声明来源；但一份**历史快照**自带旧身份时，覆盖它等于把
    「这份声明是对另一版计划作的」洗成「对当前计划作的」——同号误认正是这么发生的。
    故绑定用 `setdefault` 语义，随后 `check_event_contract(..., require_declaration=True)`
    必须返回 `declared=True` 且通过（绑定 ≠ 免检）。
    """
    _cur = plan_identity(plan)
    _decl = str((script or {}).get("plan_id") or "").strip()
    if _decl:
        return _decl
    if isinstance(script, dict) and _cur:
        script["plan_id"] = _cur
    return _cur
#: `plan_refs` 编号的标签前缀（`"B1"` / `"D2"`——模型常按契约块的 `B序号` 字面填）
_REF_TAGS = {"beats": "B", "lines": "D"}
def coerce_ref_index(value, tag: str):
    """`plan_refs` 的一个编号 → `int`；无法识别 → `None`.

    接受三种形态（**语义完全一致**，差别只在写法）：
    - 整数 `1`（schema 期望的形态）；
    - 纯数字串 `"1"`（`json_object` 降级后被 JSON 当字符串传回来的情形）；
    - 带标签串 `"B1"` / `"b1"` / `"B 1"` / `"B-1"`——契约块写的是
      `{"beats": [B序号…]}`，字面就支持这种读法。

    为什么**归一化**而不是判越界：前缀只是标签，指代无歧义；判越界会烧掉候选预算
    （2026-09-27 02:10 实测 1/3）、最坏整池拒收终止整章——那是**误拒**，不是严谨。
    真正越界（`"B9"` 超出节拍数）照旧由范围判据拒收，判据强度不减。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    _t = str(value or "").strip()
    if not _t:
        return None
    if _t[:1].upper() == str(tag or "").upper():
        _t = _t[1:].strip(" -_:#")
    # 2026-10-01 复核第 30 轮：`str.isdigit()` 对 `²` 也为真 ⇒ `int("²")` 抛 `ValueError`
    # 穿过计划层。数字判据与转换**单源**在 `safe_decl_int`（只认 ASCII `0-9`、超长返回 None）。
    return safe_decl_int(_t)
def plan_has_carrier_contract(plan) -> bool:
    """计划是否带**承载契约**（节拍标了「载体：…」或事实声明了「｜承载：…」）.

    2026-09-30 复核：`require_declaration` 的强制力**挂在契约上**。带承载契约的计划
    （v2：首版提示必产、缓存版本强制）必须逐镜声明 `plan_refs`，否则「先绑 plan_id、
    再整稿不填 refs」就能绕过覆盖/顺序核验还被当成已核验；而没有承载契约的历史计划
    （旧缓存/夹具）沿用「无可核 ≠ 被破坏」的容忍口径——两处同源，不新造第三套语义。
    """
    if not isinstance(plan, dict):
        return False
    for b in (plan.get("shot_beats") or []):
        if BeatRecord.parse(str(b)).has(BEAT_SEG_CARRIER):
            return True
    for f in (plan.get("required_facts") or []):
        if fact_carrier(f):
            return True
    return bool(str(plan.get("hook_carrier") or "").strip())
def check_event_contract(script: dict, plan: dict | None, *,
                         require_declaration: bool = False) -> tuple:
    """**事件履约契约**（纯函数、确定性、零模型调用）：`plan_refs` 声明的覆盖与顺序.

    计划侧单位（编号在 `prompts.render_execution_contract` 的契约块里给出）：
    **B1..Bn** = `shot_beats` 顺序（节拍），**D1..Dm** = `dialogue_lines` 顺序（选用
    台词）。每个镜头声明 `plan_refs = {"beats": [B…], "lines": [D…]}`，判据：

    - **覆盖**：每个节拍至少被一镜声明——缺 = 该节拍在成片没有承载（2026-09-26
      实跑：B5「恐吓隐瞒」无承载 → 审计 MISSING_PLOT；赶车命令被改成视觉手势且
      无承接 → MISSING_ACTION）；
    - **顺序**：按镜头序展开（镜内按声明序）后，B 与 D 序列都必须**非降**——
      后位事件不得在前位事件完成前呈现；
    - **越界**：引用不存在的 B/D → 声明与计划脱节。

    台词**逐字**是否保住不在此核（`check_script_dialogue_integrity` 收口）——
    这里核「声明与计划一致」这另一维度。声明缺失的容忍口径：**整稿**所有镜都
    没有 `plan_refs` → 「契约未声明」，返回 `(True, [], False)` 不判违规（历史
    快照没有声明，没有契约可核 ≠ 契约被破坏，否则跨 run 快照线全灭）；部分缺失
    → 逐镜记 `plan_refs_missing`（新生成稿不该出现混合形态）。

    Returns:
        `(ok, violations, declared)`；violations 每项 `{"code", "shot", "detail"}`，
        `declared=False` 表示整稿未声明（调用方不得据此阻断）。
    """
    beats = [str(x).strip() for x in ((plan or {}).get("shot_beats") or [])
             if str(x).strip()]
    try:
        _voice_entries = plan_voice_entries(plan)
    except Exception as exc:
        return False, [{"code": "adaptation_gate_error", "shot": "",
                        "detail": "改编块不可消费：%s" % exc}], True
    n_lines = len([e for e in _voice_entries if e["kind"] == VOICE_KIND_DIALOGUE])
    shots = [s for s in (script or {}).get("shots") or [] if isinstance(s, dict)]
    # ① 身份（2026-09-27 复核 P0/P0-2）：声明是**对着哪一版计划**作的？
    #    - 可证过期（带身份且不符）→ 拒收；
    #    - 不可核（无身份）→ 不据「不可核」判违规，但调用方要求时必须**显式失败**，
    #      否则新稿会绕过覆盖/顺序核验、还被盖上「已核验」的身份。
    _stale = plan_identity_mismatch(script, plan)
    if _stale:
        return False, [{"code": "plan_refs_stale_plan", "shot": "",
                        "detail": _stale}], True
    _contract_plan = plan_has_carrier_contract(plan)
    if not str((script or {}).get("plan_id") or "").strip():
        if require_declaration and shots and _contract_plan:
            return False, [{"code": "plan_refs_missing", "shot": "", "detail":
                            "整稿没有任何 plan_refs 声明（新生成稿必须逐镜声明"
                            "事件履约契约）"}], False
        return True, [], False
    refs_list: list = []
    missing: list = []
    for s in shots:
        r = s.get("plan_refs")
        if (not isinstance(r, dict)
                or not isinstance(r.get("beats"), list)
                or not isinstance(r.get("lines"), list)):
            missing.append(str(s.get("index")))
            refs_list.append(None)
        else:
            refs_list.append(r)
    if not shots:
        return True, [], False
    if len(missing) == len(shots):
        # 整稿**一条** plan_refs 都没有。历史快照（跨 run 复用）无声明 = 无契约可核；
        # 但**新生成稿**必须逐镜声明——否则「先绑 plan_id、再整稿不填 refs」就能绕过
        # 覆盖/顺序核验，还会被当成已核验（2026-09-30 复核复现的漏放）。
        if require_declaration and _contract_plan:
            return False, [{"code": "plan_refs_missing", "shot": "",
                            "detail": "整稿没有任何镜头声明 plan_refs（新生成稿必须逐镜"
                                      "声明事件履约契约）"}], False
        return True, [], False
    violations: list = []
    for sid in missing:
        violations.append({"code": "plan_refs_missing", "shot": sid,
                           "detail": "镜头缺少 plan_refs 声明（事件履约契约）"})
    if missing:
        # 有镜头缺声明时，覆盖/顺序无法公平评估（缺声明的那镜可能正承载着某节拍）——
        # 先报缺失，让下一轮候选带着完整声明进来再核其余判据。
        return False, violations, True

    covered: set = set()
    beat_seq: list = []
    line_seq: list = []
    # 2026-11-07（run18 实测）：同句子串遮蔽（D1 ⊂ D2 且只有 D2 有承载节拍）时，
    # 模型填 1 必然 pairing/顺序双违例。声明解析处统一归并到宿主编号。
    _shadow = shadowed_dialogue_map(plan or {})
    for s, r in zip(shots, refs_list):
        sid = str(s.get("index"))
        for _raw in r["beats"]:
            b = coerce_ref_index(_raw, "B")
            if b is None:
                violations.append({
                    "code": "plan_refs_not_a_number", "shot": sid,
                    "detail": "plan_refs.beats 里有非编号项 %r（只填数字，如 1；"
                              "不要带 B 前缀）" % (_raw,)})
                continue
            if b < 1 or b > len(beats):
                violations.append({
                    "code": "plan_refs_out_of_range", "shot": sid,
                    "detail": "B%d 不存在（节拍共 %d 个）" % (b, len(beats))})
                continue
            covered.add(b)
            beat_seq.append((sid, b))
        for _raw in r["lines"]:
            d = coerce_ref_index(_raw, "D")
            if d is None:
                violations.append({
                    "code": "plan_refs_not_a_number", "shot": sid,
                    "detail": "plan_refs.lines 里有非编号项 %r（只填数字，如 1；"
                              "不要带 D 前缀）" % (_raw,)})
                continue
            if d < 1 or d > n_lines:
                violations.append({
                    "code": "plan_refs_out_of_range", "shot": sid,
                    "detail": "D%d 不存在（选用台词共 %d 句）" % (d, n_lines)})
                continue
            line_seq.append((sid, _shadow.get(d, d)))
    # 事件/台词顺序 —— **同时承载 vs 串行**在这里定死（第 15 轮复核；与预算侧
    # `beats_floor_basis` 同一份时间语义）：
    #   · **同时承载**：同一镜内声明多条；或同一条（声音）节拍被**连续多镜共同承载**
    #     （`[1,2] → [1,2]`：B1、B2 都由这两个镜头组成的片段承载）——它们是**同时
    #     发生**的，任何顺序都不构成回退；
    #   · **串行**：某条只在**更晚**的镜里首次出现，说明它被排到了前面 ⇒ 才是回退。
    # 旧实现把"每镜的声明"展开成一长串逐对比较，于是 `[1,2] → [1,2]` 被读成
    # 「B2 之后又出现 B1」→ 误报回退（实测：连续两镜共同承载 = 必然误报）。
    # 台词**实际落点**（第 16 轮复核）：声明数组是**有序集合**，光看它看不出"先说了谁"——
    # 正文里先说 D2、再说 D1，只要声明写成 `[1,2]`，旧口径与台词完整性门都会放行。
    # 所以镜内顺序按**台词在旁白文本里的位置**判，不看声明顺序。
    _line_text = [str(e["text"]) for e in _voice_entries
                  if e["kind"] == VOICE_KIND_DIALOGUE]
    _seg_by_sid = {str(s.get("index")): str(s.get("narration_segment") or "") for s in shots}
    # 旁白序列与镜位映射：**存在性判据（②）与顺序判据（①③）共用这一份**——
    # 各建一份就会出现"一个门用宽容匹配、另一个用生字符串"的口径分叉（第 17 轮复核）。
    _units_raw: list = []
    _unit_pos: dict = {}          # 镜头序号 → 在 `_units_raw` 里的位置（无旁白则不登记）
    for _sh in shots:
        _n = str(_sh.get("narration_segment") or "").strip()
        if _n:
            _unit_pos[str(_sh.get("index"))] = len(_units_raw)
            _units_raw.append(_n)
    # 镜位（`shots` 里的序）：承载区间是否连续**按镜位判**，不能按"声明展开后的下标"——
    # `[1,2] → [1,2]` 在下标上会看成 B1 断在 0 与 2 之间，其实它被**连续两镜**承载。
    _shot_ord = {str(s.get("index")): i for i, s in enumerate(shots)}

    def _actual_seq(seq):
        """D 的**实际序列**：按镜序、镜内按台词落点（与存在性**同一次匹配**）.

        两条纪律（第 17 轮复核 P1-①）：
          · 落点用 `_line_offset_in_units`（容忍标点/说话前缀/合规净化），**不是**生
            `str.find`——否则"换标点就两个门全过"；
          · **逐句**定位：某一句定位不到（存在性另有 `plan_refs_line_not_in_shot` 报它）
            不牵连同镜其它已确认的位置——旧实现一句失败就整镜退回声明序，
            连已经看出来的 D2→D1 逆序都被丢掉。
        """
        _by_shot: dict = {}
        for _sid, _v in seq:
            _by_shot.setdefault(_sid, []).append(_v)
        out = []
        for _sid, _vs in _by_shot.items():
            _pos = _unit_pos.get(_sid)
            _at, _miss = [], []
            for _v in _vs:
                _txt = _line_text[_v - 1] if 1 <= _v <= len(_line_text) else ""
                _hit, _off = (False, -1) if (_pos is None or not _txt) else \
                    _line_offset_in_units(_txt, _units_raw, _pos)
                (_at if _hit else _miss).append((_off, _v))
            out.extend((_sid, _v) for _off, _v in sorted(_at, key=lambda x: x[0]))
            out.extend((_sid, _v) for _off, _v in _miss)     # 定位不到的按声明序排在后面
        return out

    for seq, code, tag in ((beat_seq, "beats_order_violation", "B"),
                           (_actual_seq(line_seq), "lines_order_violation", "D")):
        _reported = False
        # ① 同一镜内：B 按声明顺序；D 的序列本身已是**实际落点序**（见 `_actual_seq`）
        for (sid0, v0), (sid1, v1) in zip(seq, seq[1:]):
            if sid0 != sid1 or v1 >= v0:
                continue
            if tag == "D":
                violations.append({
                    "code": code, "shot": str(sid1),
                    "detail": "镜头 %s 的旁白里 %s%d 出现在 %s%d 之前（台词呈现顺序"
                              "不得回退；判据看**正文实际落点**，不看 plan_refs 的声明顺序）"
                              % (sid1, tag, v1, tag, v0)})
            else:
                violations.append({
                    "code": code, "shot": str(sid1),
                    "detail": "同一镜内 %s%d 声明在 %s%d 之后（事件/台词顺序不得回退）"
                              % (tag, v1, tag, v0)})
            _reported = True
            break
        if _reported:
            continue
        # ② 跨镜：只按**首次声明**取序——共同承载造成的复现不参与排序
        _first: dict = {}
        for _i, (_sd, _v) in enumerate(seq):
            _first.setdefault(_v, (_i, _sd))
        _ordered = [(v[1], k) for k, v in sorted(_first.items(), key=lambda kv: kv[1][0])]
        for (sid0, v0), (sid1, v1) in zip(_ordered, _ordered[1:]):
            if v1 < v0:
                violations.append({
                    "code": code, "shot": str(sid1),
                    "detail": "%s%d 在 %s%d 之后首次出现（事件/台词顺序不得回退；"
                              "同一镜内或连续多镜**共同承载**不算回退）"
                              % (tag, v1, tag, v0)})
                _reported = True
                break  # 每类报第一处即够定位
        if _reported:
            continue
        # ③ **承载区间必须连续**（第 16 轮复核）：首次声明序只看"第一次"，`[1]→[2]→[1]→[3]`
        #    的首次序是 0,1,3（非降）会被放行——而 B1 在 B2 之后**再次进入**，叙事回到了
        #    已经结束的节拍。共同承载 = 一段**连续**的镜；隔镜复现 = 回退。
        _where: dict = {}
        for _sd, _v in seq:
            _where.setdefault(_v, []).append(_shot_ord.get(_sd, -1))
        for _v in sorted(_where):
            _ps = sorted(set(_where[_v]))
            if _ps and _ps[-1] - _ps[0] + 1 != len(_ps):
                violations.append({
                    "code": code, "shot": "",
                    "detail": "%s%d 在镜头 %d 与镜头 %d 之间**断开后再次出现**"
                              "（承载片段必须连续：隔镜复现 = 回到已经结束的节拍）"
                              % (tag, _v, _ps[0] + 1, _ps[-1] + 1)})
                _reported = True
                break
    for i, beat in enumerate(beats, 1):
        if i not in covered:
            violations.append({
                "code": "beats_not_carried", "shot": "",
                "detail": "B%d（%s…）没有被任何镜头声明承载" % (i, beat[:36])})
    # ③ **B↔D 配对**（2026-09-30 复核）：同一镜里「声明的节拍承载哪句台词」与
    #    「这一镜声明说哪句台词」必须是同一句。两门各自都能过、合起来仍是假绿：
    #    shot1 声明 B1（承载 D1）却不说话，shot2 声明 B2 却说了 D1 —— 覆盖门与
    #    台词锚定门都不报。
    # 容忍口径与 `carrier_relation_problems` 同源：**计划根本没标载体**时没有 B→D
    # 契约可核（旧计划/历史快照）⇒ 不判配对，避免把「无契约」当成「契约被破坏」。
    _has_carrier_contract = any(
        BeatRecord.parse(b).has(BEAT_SEG_CARRIER) for b in beats)
    _beat_decl_shot: dict = {}      # B 编号 → 按镜序**最早**声明它的镜头序号
    for _sh, _r in (zip(shots, refs_list) if _has_carrier_contract else ()):
        for _raw in _r["beats"]:
            _b = coerce_ref_index(_raw, "B")
            if _b is None or not 1 <= _b <= len(beats):
                continue            # 非编号/越界已在上方报过
            _beat_decl_shot.setdefault(_b, str(_sh.get("index")))
    _shot_beats: dict = {}
    _shot_lines: dict = {}
    for s, r in (zip(shots, refs_list) if _has_carrier_contract else ()):
        sid = str(s.get("index"))
        _shot_beats[sid] = {b for b in (coerce_ref_index(x, "B") for x in r["beats"])
                            if b and 1 <= b <= len(beats)}
        _shot_lines[sid] = {_shadow.get(d, d)
                            for d in (coerce_ref_index(x, "D") for x in r["lines"])
                            if d and 1 <= d <= n_lines}
    if _has_carrier_contract:
        # (i) 这一镜**说** Dk ⇒ 本镜声明的节拍里必须有一条承载 Dk（否则说的是别人节拍的台词）
        for sid, _ds in _shot_lines.items():
            _carried = set()
            for b in sorted(_shot_beats.get(sid) or ()):
                _kind, _k = BeatRecord.parse(beats[b - 1]).carrier()
                if _kind == "dialogue" and _k:
                    _carried.add(_shadow.get(_k, _k))
            for d in sorted(_ds):
                if d not in _carried:
                    violations.append({
                        "code": "plan_refs_pairing_broken", "shot": sid,
                        "detail": "这一镜声明说 D%d，但本镜声明的节拍里没有一条承载它"
                                  "（承载它的节拍被声明在别的镜头）" % d})
        # (ii) B 承载 Dk ⇒ 声明 B 的**那些镜头里至少有一镜**声明说 Dk。
        #      2026-09-30 复核 P1-2：**一个节拍可以展开 2-4 镜**（建立镜 + 对白镜 +
        #      反应镜），旧实现只认「最早声明 B 的那一镜」，把「第一镜建立场景、
        #      第二镜仍属 B1 并说 D1」判成错配——这是把合法展开误拒。
        _carrier_of: dict = {}
        for b in range(1, len(beats) + 1):
            _kind, _k = BeatRecord.parse(beats[b - 1]).carrier()
            if _kind == "dialogue" and _k:
                # 同源遮蔽（D1 是 D2 的台词本体）时，承载 D1 的节拍按宿主 D2 记账
                _carrier_of[b] = _shadow.get(_k, _k)
        for b, k in sorted(_carrier_of.items()):
            _holders = [sid for sid, _bs in _shot_beats.items() if b in _bs]
            if not _holders:
                continue          # 未被任何镜头声明：由覆盖门单独报
            if not any(k in (_shot_lines.get(sid) or set()) for sid in _holders):
                violations.append({
                    "code": "plan_refs_pairing_broken", "shot": _holders[0],
                    "detail": "承载 D%d 的 B%d 被 %d 个镜头声明，但这些镜头都没有声明说 "
                              "D%d（一个节拍可展开多镜，但至少有一镜要说这句）"
                              % (k, b, len(_holders), k)})

        # (iii) 声音条目里的**旁白**必须在承载它的**连续镜头片段**里逐字出现。
        #       复核第 6 轮：`旁白k` 只是编号，编号有效不等于旁白在成片里真被念出来；
        #       复核第 7 轮 P1：判据必须与台词侧**同一份**——旧实现要求「整条落在
        #       某一个镜头里」，而计划层的可表示性判据本来就允许按句末切分成 ≤4 段
        #       （`check_dialogue_representable`），两份假设不一致 ⇒ 计划判可行、
        #       终检却报 `plan_refs_narration_missing`。现在与台词共用
        #       `_line_span_in_units`：单镜整句包含，或起点对齐 + 跨镜连续分解。
        if _has_carrier_contract:
            for _v in voice_units(plan, shots):
                if _v["kind"] != VOICE_KIND_NARRATION:
                    continue
                if _v.get("declared_shot") is None:
                    continue          # 没有任何镜头声明承载它的节拍：由覆盖门单独报
                if _v["shot_indexes"]:
                    continue
                violations.append({
                    "code": "plan_refs_narration_missing",
                    "shot": _v["declared_shot"],
                    "detail": "承载旁白 N%d 的节拍由镜头 %s 起声明，但从该镜起**连续**的"
                              "镜头旁白里拼不出这条旁白（判据与台词同源：单镜整句包含，"
                              "或起点对齐 + 按句末跨镜连续分解——**不截句**）："
                              "「%s…」" % (_v["index"], _v["declared_shot"],
                                           str(_v["text"])[:24])})

    # ② **Dk 必须锚在声明它的那一镜**（2026-09-27 复核）
    # 契约块要求「台词 Dk 必须**逐字**落在声明它的那个镜头的 narration_segment 里」，
    # 但本门此前只核编号范围/顺序，整稿台词门只证明 Dk **在某处**——两门各自都过、
    # 合起来是**假绿**：shot 1 声明 D1、shot 2 才说 D1 能一路通过。判据与整稿门同源
    # （`_line_hit_in_units`，只把起点钉在声明那一镜），不新造第二套匹配口径。
    _decl_shots: dict = {}        # D 编号 → 按镜序**最早**声明它的镜头序号
    for _sh, _r in zip(shots, refs_list):
        for _raw in _r["lines"]:
            _d = coerce_ref_index(_raw, "D")
            if _d is None or not 1 <= _d <= n_lines:
                continue          # 非编号/越界已在上方报过，不重复计
            _decl_shots.setdefault(_d, str(_sh.get("index")))
    _plan_lines = _line_text
    for _d, _sid in sorted(_decl_shots.items()):
        _pos = _unit_pos.get(_sid)
        if _pos is None:
            violations.append({
                "code": "plan_refs_line_not_in_shot", "shot": _sid,
                "detail": "镜头 %s 声明承载 D%d，但该镜没有旁白（台词不在本镜）"
                          % (_sid, _d)})
            continue
        _hit, _ = _line_hit_in_units(_plan_lines[_d - 1], _units_raw, start=_pos)
        if not _hit:
            violations.append({
                "code": "plan_refs_line_not_in_shot", "shot": _sid,
                "detail": "镜头 %s 声明承载 D%d，但该镜旁白里找不到这句台词"
                          "（逐字/跨镜连续分解均不成立）：%s…"
                          % (_sid, _d, str(_plan_lines[_d - 1])[:24])})
    return (not violations), violations, True
def dump_dialogue_incomplete(chapter_dir, broken_batches, *, total_lines: int = 0,
                             attempt_stats: dict | None = None,
                             conclusion: str | None = None,
                             layer: str = "候选层",
                             plan=None) -> None:
    """台词完整性门失败的**显式诊断**（决策点 2；五审：结论随实际失败类型区分）.

    `conclusion` 缺省按批次**自动归类**（五审 2026-09-26）：
    - 全部条目的 `reason` 以 `gate_error` 开头（且批次非空）→ `dialogue_gate_error`：
      **检查故障**结论——稿件完整性**未被判定**，不是生成稿完整性结论；
    - 否则（含真实破损；含破损+门异常的**混合失败**）→ `dialogue_incomplete`：
      生成稿完整性结论，混合失败的各类计数留在 `attempt_stats`
      （`{"total", "dialogue_broken", "gate_errors", "other_failed"}`，三审 P2-2
      + 四审 P1 分账口径）。

    消费者不得把任何一种解释成 `replan_incomplete`／触发计划重选（审核
    2026-09-26）。正式三件套不动。`layer` 只影响 note 文案（候选层/终稿层共用）。
    """
    if chapter_dir is None:
        return
    _gate_only = bool(broken_batches) and all(
        str((b or {}).get("reason") or "").startswith("gate_error")
        for batch in (broken_batches or []) for b in batch)
    _conclusion = conclusion or ("dialogue_gate_error" if _gate_only
                                 else "dialogue_incomplete")
    if _conclusion == "dialogue_gate_error":
        _note = (f"{layer}台词完整性门自身异常（检查故障）：稿件完整性**未被判定**，"
                 "不进入选稿/提交门；这不是计划可行性结论，不触发计划重选")
    else:
        _note = (f"{layer}台词完整性硬门：破损稿不进入 BEST-GUARD／提交门；"
                 "这不是计划可行性结论，不触发计划重选")
    # **自己的文件**（2026-10-01 复核 P2）：候选层的台词结论原先写进
    # `step01_plan_infeasible.json` —— 既没有身份，又会**覆盖**真正的预算层诊断，
    # 读取方按文件名归层 ⇒ 候选层失败被记成计划层。
    from pathlib import Path
    _stop_layer = (STOP_LAYER_FINAL if "终稿" in str(layer or "")
                   else STOP_LAYER_CANDIDATE)
    # `plan=` 不能省（复核第 11 轮 P2-①）：缺计划时契约版本落成 0，读取方会以为
    # "这轮不是 v4 计划"；落盘走公共出口（准则 7：写盘失败必告警，不再静默 pass）。
    _dump_diagnostic_json(
        Path(chapter_dir) / "step01_dialogue_incomplete.json",
        dict(_diag_identity(_stop_layer, plan),
             **{"verdict": _conclusion,
                "conclusion": _conclusion,
                "layer": layer,
                "note": _note,
                "total_lines": total_lines,
                "attempt_stats": dict(attempt_stats or {}),
                "broken_batches": list(broken_batches or [])}),
        what="台词诊断")

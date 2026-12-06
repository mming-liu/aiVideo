"""Step01 plan_feasibility 拆分件：呈现与时长预算：presentation_records/阅读预算/卡片朗读秒数。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations


from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)


from .pf_common import (
    budget_band
)
from .voice_carrier import (
    dialogue_seconds
)
from .voice_represent import (
    _source_norm
)
from .contract_checks import (
    _problem_record
)

# ---------------------------------------------------------------------------
# 版本 6（`screen_hybrid`）：读**结构化关系**的计划契约验收（主专题 §2/§3.3）
# ---------------------------------------------------------------------------
def presentation_records(plan, *, novel_text: str = "", verification=None,
                         require_verification: bool = True) -> list:
    """v6 计划契约验收：**只核形状、引用、出处、时长与证据完整性**.

    语义（"这段正文是否完整表达了这条事实"）**不在这里判**——那是 `shared.content_verification`
    的独立核验（R4 / 主专题 §3.3）。旧模式的逐分句文字重合门是**对"用文字复述"这一形态
    的近似**；新模式允许"画面演出 + 卡片补足"的联合承载，那个近似既会误收（只重合 6 字）
    也会误拒（合法演出不复述引文）。所以这里不叠加它。

    核什么：

    1. `presentation` 块存在、schema/mode 正确；`narration_lines` 必须显式为空（模式合同）；
    2. `beat_uids` 与节拍**一一对应**（数量与稳定性）；
    3. 每条冻结事实**恰好一项** `fact_bindings`，载体非空且引用可解析（悬空即拒收，
       不按相似度猜）；
    4. 每个载体的**实际正文**：声音/卡片必须**逐字来自原文**；画面节拍必须有正文；
    5. 卡片**阅读预算**（"放得进去"不等于"读得完"，两张预算分别判）；
    6. 钩子绑定与 `hook_spoken`/`hook_carrier` 一致；
    7. 该计划摘要**必须有内容核验记录且结论全是 `supported`**（R4：缺记录不得判通过）。
    """
    from shared.presentation_contract import (KIND_CARD, KIND_DIALOGUE, KIND_NARRATION,
                                              KIND_VISUAL, PRESENTATION_SCHEMA,
                                              MODE_HYBRID, parse_view, ref_uid,
                                              view_from_plan, view_problems)
    problems: list = []
    _basis = ("新模式契约：`presentation` 结构化关系是唯一承载事实源；画面/卡片/声音必须"
              "有实际正文，来源逐字可核，卡片阅读预算可满足，且必须有内容核验记录")
    _pres = plan.get("presentation")

    def _add(code, kind, index, path, reason, fix="", uid="", fact_uid=""):
        _record = _problem_record(code, kind, index, path, reason, _basis, fix=fix,
                                  fact_uid=fact_uid)
        if uid:
            _record["uid"] = uid
        problems.append(_record)

    if not isinstance(_pres, dict):
        _add("presentation_block_missing", "plan", None, "presentation",
             "v6 计划必须带 `presentation` 块（schema=%s）——新模式的结构化关系是唯一"
             "承载事实源，不能退回解析 `｜承载：` 文案" % PRESENTATION_SCHEMA)
        return problems
    if str(_pres.get("schema") or "") != PRESENTATION_SCHEMA:
        _add("presentation_schema_unknown", "plan", None, "presentation.schema",
             "`presentation.schema` 必须是 %s（现在是 %r）"
             % (PRESENTATION_SCHEMA, _pres.get("schema")))
        return problems
    if str(_pres.get("mode") or "") != MODE_HYBRID:
        _add("presentation_mode_invalid", "plan", None, "presentation.mode",
             "`presentation.mode` 必须是 %s（现在是 %r）" % (MODE_HYBRID, _pres.get("mode")))
        return problems
    if plan.get("narration_lines"):
        _add("presentation_narration_forbidden", "plan", None, "narration_lines",
             "新模式必须显式 `narration_lines=[]`——图外旁白不再生成独立音轨，必要的"
             "信息要重新分配给画面或文字卡；**不自动清空**、也不静默降级")

    # 解析成视图（引用闭合、uid 唯一、模式合同都在这一处）
    _view, _vp = view_from_plan(plan)
    if _view is None:
        for _x in _vp:                      # 逐条透传，不压成一条"读不成"
            _add(str(_x.get("code") or "presentation_unreadable"),
                 str(_x.get("kind") or "plan"), None,
                 str(_x.get("path") or ""), str(_x.get("reason") or ""),
                 fix=str(_x.get("fix") or ""), uid=str(_x.get("ref") or ""))
        return problems
    # ⚠️ 读取准入现在是**二值**的（`view is None` ⇔ `problems` 非空），所以这里没有
    # "视图读得出来、但读盘同时报了问题"这一档——旧写法考虑过这一档（"模式合同/类型
    # 已被拒"），那是按码名白名单判可读性时的残留。模式合同（新模式带旁白）改由下面的
    # `parse_view` 报 `view_hybrid_narration_forbidden`，一条不漏。
    _pv, _vpp = parse_view(_view, expected_mode=MODE_HYBRID)
    if _pv is None:
        for _x in _vpp:
            _add(str(_x.get("code") or "presentation_relation_invalid"),
                 str(_x.get("kind") or "plan"), None,
                 str(_x.get("path") or ""), str(_x.get("reason") or ""),
                 fix=str(_x.get("fix") or ""), uid=str(_x.get("ref") or ""))
        return problems
    for _x in view_problems(_view):
        _add(str(_x.get("code") or "presentation_relation_invalid"),
             str(_x.get("kind") or "plan"), None,
             str(_x.get("path") or ""), str(_x.get("reason") or ""),
             fix=str(_x.get("fix") or ""), uid=str(_x.get("ref") or ""))

    # `beat_uids` 与节拍一一对应（数量与稳定性）
    _uids = [str(x) for x in (_pres.get("beat_uids") or [])]
    _beats = list(plan.get("shot_beats") or [])
    if len(_uids) != len(_beats):
        _add("presentation_beat_uids_mismatch", "plan", None, "presentation.beat_uids",
             "`beat_uids` 有 %d 项而节拍有 %d 条——节拍 uid 必须与节拍一一对应"
             % (len(_uids), len(_beats)))
    elif len(set(_uids)) != len(_uids):
        _add("presentation_beat_uids_duplicate", "plan", None, "presentation.beat_uids",
             "`beat_uids` 里有重复 uid：%s" % _uids)

    _novel = _source_norm(novel_text)
    _beat_by_uid = {str(b.get("uid")): b for b in _view["beats"]}
    _card_by_uid = {ref_uid(c): c for c in _view["screen_cards"]}
    _unit_by_uid = {}
    for _u in _view["dialogue_units"]:
        _unit_by_uid[str(_u["uid"])] = ("dialogue", _u)
    for _u in _view["narration_units"]:
        _unit_by_uid[str(_u["uid"])] = ("narration", _u)

    _reading_sec = 0.0
    #: **按卡片去重后**累计阅读时间（工作包 3 第 3 条）：一张卡被 N 条事实引用时，
    #: 观众**只读一遍**。原先在绑定循环里累加，于是"一条卡承载三条事实"被计三次，
    #: 预算凭空翻三倍——合法计划被误判成超预算。阅读时间按**实际卡片/分页**算一次。
    _read_cards: set = set()
    _fact_indexes = {f["uid"]: i for i, f in enumerate(_view["frozen_facts"], 1)}
    for _binding_i, _b in enumerate(_pres.get("fact_bindings") or [], 1):
        _fu = _b["fact_uid"]
        _i = _fact_indexes[_fu]
        for _ci, _c in enumerate((_b or {}).get("carriers") or []):
            _kind = str((_c or {}).get("kind") or "")
            _path = "presentation.fact_bindings[%d].carriers[%d]" % (_binding_i - 1, _ci)
            _uid = ref_uid(_c)
            if _kind == KIND_VISUAL:
                _bt = _beat_by_uid.get(_uid)
                if _bt is None:
                    _add("presentation_carrier_dangling", "fact", _i, _path,
                         "%s 指向不存在的节拍 %r" % (_fu, _uid), uid=_fu)
                    continue
                if not str(_bt.get("text") or "").strip():
                    _add("presentation_visual_body_missing", "fact", _i, _path,
                         "%s 声明由节拍 %s 的**画面**承载，但该节拍没有正文（画面里"
                         "什么都没有）" % (_fu, _uid), uid=_fu)
                _ev = str(_bt.get("evidence") or "")
                if not _ev.strip():
                    _add("presentation_beat_evidence_missing", "beat", None,
                         "shot_beats[%s].原文依据" % _uid,
                         "节拍 %s 没有「原文依据」——画面承载必须有原文出处" % _uid, uid=_uid)
                elif _novel and _source_norm(_ev) not in _novel:
                    _add("presentation_beat_evidence_not_in_novel", "beat", None,
                         "shot_beats[%s].原文依据" % _uid,
                         "节拍 %s 的「原文依据」不在原文里（逐字核验未通过）" % _uid, uid=_uid)
            elif _kind == KIND_CARD:
                _card = _card_by_uid.get(_uid)
                if _card is None:
                    _add("presentation_carrier_dangling", "fact", _i, _path,
                         "%s 指向不存在的卡片 %r" % (_fu, _uid), uid=_fu)
                    continue
                _t = str(_card.get("text") or "").strip()
                if not _t:
                    # **实体是卡片**（`uid` = 卡片身份），受影响事实另记（复核 P1）
                    _add("presentation_card_text_empty", "card", None,
                         "presentation.screen_cards[%s].text" % _uid,
                         "卡片 %s 没有正文（它承载事实 %s）" % (_uid, _fu),
                         uid=_uid, fact_uid=_fu)
                elif _novel and _source_norm(_t) not in _novel:
                    _add("presentation_card_not_in_novel", "card", None,
                         "presentation.screen_cards[%s].text" % _uid,
                         "卡片 %s 的正文不是原文逐字片段——卡片正文必须取自原文"
                         % _uid, uid=_uid)
                _reading_sec += card_reading_seconds(_t) if _uid not in _read_cards else 0.0
                _read_cards.add(_uid)
            elif _kind in (KIND_DIALOGUE, KIND_NARRATION):
                _u = _unit_by_uid.get(_uid)
                if _u is None:
                    _add("presentation_carrier_dangling", "fact", _i, _path,
                         "%s 指向不存在的%s单位 %r"
                         % (_fu, "对白" if _kind == KIND_DIALOGUE else "旁白", _uid), uid=_fu)
                    continue
                _t = str(_u[1].get("text") or "").strip()
                if not _t:
                    # 同一条口径：实体是**声音单位**，受影响事实另记
                    _add("presentation_voice_text_empty", _u[0], None,
                         "%s_units[%s]" % ("dialogue" if _kind == KIND_DIALOGUE
                                           else "narration", _uid),
                         "%s 的声音单位 %s 没有正文" % (_fu, _uid),
                         uid=_uid, fact_uid=_fu)
                elif _novel and _source_norm(_t) not in _novel:
                    _add("presentation_voice_not_in_novel", _u[0], None,
                         "%s_units[%s]" % ("dialogue" if _kind == KIND_DIALOGUE
                                           else "narration", _uid),
                         "%s 的正文不在原文里（逐字核验未通过）" % _uid, uid=_uid)
            else:
                _add("presentation_carrier_kind_invalid", "fact", _i, _path,
                     "载体 kind 非法：%r（合法：画面/卡片/对白/旁白）" % _kind, uid=_fu)

    # 声音单位必须由**某条节拍**标着（否则它是孤儿：计划里有、镜头里没有）
    _voiced = {ref_uid(b.get("voice_ref")) for b in _view["beats"]
               if isinstance(b.get("voice_ref"), dict)}
    for _uid, (_k, _u) in _unit_by_uid.items():
        if _uid not in _voiced:
            _add("presentation_voice_orphan", _k, None, "%s_units[%s]" % (_k, _uid),
                 "%s 没有任何节拍标着它（`voice_ref` 指向它）——计划里有这条声音、"
                 "镜头里没人说它" % _uid, uid=_uid)

    # 阅读预算（展示预算，独立于 TTS 估时与模型能力常量）
    _budget = _reading_budget_sec()
    if _reading_sec > _budget:
        _add("presentation_reading_budget_exceeded", "plan", None, "presentation.screen_cards",
             "文字卡合计阅读需求 %.2fs 超过展示预算 %.2fs——保留完整主张，将可演出的信息转交画面/对白，或重选完整表达主张的更短原文片段；单纯拆页不会减少总阅读需求，"
             "**不自动加时/慢放/截字/减少核心事实**" % (_reading_sec, _budget))

    # 钩子：绑定与声明一致
    _hb = _pres.get("hook_bindings") or {}
    _spoken = [str(x) for x in (_hb.get("spoken_uids") or [])]
    _cra = _hb.get("carriers")
    if _cra is None and _hb.get("carrier") is not None:
        _cra = [_hb.get("carrier")]
    if _spoken or _cra:
        _d_texts = [str(u.get("text") or "") for u in _view["dialogue_units"]]
        for _u in _spoken:
            if _u not in [str(x["uid"]) for x in _view["dialogue_units"]]:
                _add("presentation_hook_spoken_dangling", "hook", None,
                     "presentation.hook_bindings.spoken_uids",
                     "钩子要求说出口的对白单位不存在：%r" % _u)
        if plan.get("hook_spoken") and not _d_texts:
            _add("presentation_hook_spoken_lost", "hook", None, "hook_spoken",
                 "`hook_spoken` 有内容但计划里没有对白——钩子要求说出口的台词不能失去")

    # 内容核验：拆成**确定性上下文准入**与**记录准入**两步（工作包②职责拆分）。
    #
    # - 上下文准入（`verification_context_of`）**两模式都跑**，与有没有记录无关：
    #   它判的是"这份候选声明的核验上下文本身是否合法"，属确定性判据。
    # - 记录准入由 `require_verification` 决定：
    #   · True（完整验收，**默认**）：无记录 ⇒ 拒收；**带旧摘要记录** ⇒ 仍走记录检查
    #     （摘要/身份不符照样拒）；
    #   · False（应用阶段）：只跳过"必须已有记录"这一步，不跳过上下文与确定性契约。
    from shared.content_verification import verification_context_of, verification_problems
    _ctx_bad, _tbl = verification_context_of(plan, _view)
    problems.extend(_ctx_bad)
    if not require_verification:
        # 应用阶段：上下文准入已判完，**记录准入整段跳过**——无记录与**旧摘要记录**
        # 一视同仁（旧记录也不能让应用阶段执行最终核验检查）。统一候选出口会在候选
        # 定稿后绑定记录，届时按完整验收再判。
        return problems
    if verification is None:
        _add("verify_record_missing", "verification", None, "plan_verification",
             "新模式计划的**内容核验记录**缺失——确定性判据只核形状/引用/出处/时长，"
             "完整支持关系必须由独立核验给出（缺记录不得判通过）")
    elif not _ctx_bad:
        # 上下文坏 ⇒ **只报上下文问题**（fail-closed）。不要顺手按根义务再判一遍：
        # 那会给一份分量记录报出一串"自造条目"，把真正的原因（上下文不合法）盖住。
        # ⚠️ **最终验收与缓存/控制器用同一份上下文**（复核 r6 §4.2 第四处入口）。
        _novel_dig = None
        if str(novel_text or ""):
            from step01_script_gen.content_verify import novel_identity
            _novel_dig = novel_identity(novel_text)["digest"]
        problems.extend(verification_problems(verification, _view, plan=plan,
                                              decomposition=_tbl,
                                              novel_text=novel_text,
                                              novel_digest=_novel_dig))
    return problems
def _reading_budget_sec() -> float:
    """展示预算（秒）：从**显示 profile** 取生效值，不假装已验."""
    from shared.screen_cards import profile as _profile
    return float(_profile.active_profile().reading_budget_sec)
def planning_resource_context(view=None) -> dict:
    """给规划者的预算事实：参数与逐条估时直接使用验收侧的事实源。

    这是一份请求信息，不是候选自报预算。原文/主张取舍仍由生产者负责；
    不自动截字、删除条目或改变验收上限。初版无 view 时只提供有效参数。
    """
    from shared.screen_cards import profile
    from shared.media_contract import MERGE_FPS
    from shared.presentation_contract import view_admission_problems, PresentationContractError
    if view is not None:
        problems = view_admission_problems(view)
        if problems:
            raise PresentationContractError(problems, where="规划资源请求")
    effective = profile.active_profile()
    minimum, maximum = budget_band()
    cards = [{"uid": card.get("card_id") or card.get("uid"),
              "characters": profile.countable_chars(card["text"]),
              "seconds": card_reading_seconds(card["text"])}
             for card in (view or {}).get("screen_cards", [])]
    voices = []
    for kind, field in (("dialogue", "dialogue_units"), ("narration", "narration_units")):
        for unit in (view or {}).get(field, []):
            voices.append({"uid": unit["uid"], "kind": kind,
                           "seconds": dialogue_seconds([unit["text"]])})
    return {"duration_band_sec": {"min": minimum, "max": maximum},
            "single_shot_cap_sec": active_shot_cap(),
            "card_reading": {"profile_version": effective.version,
                             "budget_sec": effective.reading_budget_sec,
                             "reading_chars_per_sec": effective.reading_chars_per_sec,
                             "settle_sec": effective.settle_sec,
                             "fps": MERGE_FPS,
                             "count_rule": "非空白 Unicode 字符，标点计入",
                             "formula": "ceil((characters/reading_chars_per_sec+settle_sec)*fps)/fps"},
            "card_costs": cards, "voice_costs": voices}
def card_reading_seconds(text) -> float:
    """一张卡的**阅读帧数**换算出的秒数（主专题 §6.1 的固定公式）.

    `ceil((非空白 Unicode 码点数 / reading_chars_per_sec + settle_sec) * MERGE_FPS)`；
    **标点计数、换行不计数**。这是展示假设，必须随清单记录。
    """
    from shared.screen_cards import profile as _profile
    _p = _profile.active_profile()
    _n = _profile.countable_chars(text)
    _frames = _profile.reading_frames(_n, _p)
    from shared.media_contract import MERGE_FPS
    return _frames / float(MERGE_FPS)

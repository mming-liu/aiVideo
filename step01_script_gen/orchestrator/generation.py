# -*- coding: utf-8 -*-
# <split:generated>
"""step01_script_gen.orchestrator.generation —— spy/hook 脚本生成、候选生成.

顶层语句原样迁自 `step01_script_gen/main.py`（2026-11-19 S00–S10 拆分）。
跨模块引用一律经模块属性访问（如 `_rt.X`），测试对
`step01_script_gen.main.X` 的打桩由门面（`orchestrator/_facade.py`）转发到这里。
"""
from __future__ import annotations

import hashlib
import json
import os

from step01_script_gen.orchestrator import runtime as _mrt
from step01_script_gen.orchestrator import scoring as _msc
# </split:generated>

# ---- 以下顶层语句原样迁自 step01_script_gen/main.py（tools/split_step01_main.py 生成）----
def _warn_silent_video_model() -> None:
    """VIDEO_MODEL_VOICE=1（对话交给视频模型）但当前视频模型无声时告警.

    适配 2026-08 新接入模型：Seedance 1.0 系列（generate_audio=False）、
    MiniMax v1 Hailuo 均不生成语音；此时若仍按「对话交给视频模型」架构运行，
    成片会无对白/背景音。提示换有声模型或设 VIDEO_MODEL_VOICE=0 走 step03 TTS。
    """
    from shared.model_caps import active_video_supports_audio
    voice_enabled = os.getenv("VIDEO_MODEL_VOICE", "1").strip() == "1"
    if voice_enabled and not active_video_supports_audio():
        _mrt._console(
            "[!] 当前视频模型不生成语音（VIDEO_MODEL_VOICE=1 默认把对话/背景音交给"
            "视频模型，但该模型无声）。\n"
            "    成片将无对白/背景音。建议：换有声模型（Seedance 2.0+/wan2.7-r2v），"
            "或设 VIDEO_MODEL_VOICE=0 走 step03 TTS。"
        )


# ============================================================================
# 1. 从小说提取指定章节
# ============================================================================

def read_chapter(path: str | None = None, chapter: int = 1, *, analyze_scenes: bool = True) -> str:
    """提取小说指定章节（合并多个小节），返回完整内容."""
    resolved = _mrt.resolve_novel_file(path)
    if analyze_scenes:
        full_text = _mrt.extract_section(resolved, chapter)
    else:
        full_text = _mrt.extract_section(resolved, chapter, analyze_scenes=False)
    _mrt._logger.info(f"[INFO] 选取第 {chapter} 章全文 {len(full_text)} 字符作为素材")
    return full_text


def _check_fps_consistency(script: dict) -> None:
    """C5 修复（08-11）：接线 validate_fps_consistency（此前定义后无调用点）.

    在 _compute_timecodes 之后调用——timeline 此时才存在。分镜时长 × fps 若
    不对齐整数帧，视频生成会多/少一帧导致卡顿。只 WARN 不阻断。
    """
    from shared.style_prefix import validate_fps_consistency
    try:
        validate_fps_consistency(script)
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/main.py:_check_fps_consistency", _degrade_exc)


# ============================================================================
# 2. 文本生成
# ============================================================================

def _handoff_generation_block() -> str:
    """前章交接事实块（注入**生成提示词**；无前章/不可读时返回空串）.

    `chapter_handoff.handoff_prompt_block` 的定位一直是"生成提示词中的只读前章事实块"，
    但旧接线只把它接进了规划提示词——生成端看不到"谁已死、哪些道具已失落"，第 2 章于是
    把上一章已死角色作为活人放进 frame_layouts（审计 DEAD_CHARACTER_ON_SCREEN /
    DECEASED_AS_LIVE 反复 BLOCK）。这里按同一份交接事实补齐生成端只读约束。
    """
    try:
        from step01_script_gen.chapter_handoff import (
            handoff_prompt_block, load_prior_handoff)
        info = load_prior_handoff(_mrt.CHAPTER_DIR)
    except Exception as _degrade_exc:                                  # noqa: BLE001
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/orchestrator/generation.py:_handoff_generation_block",
                       _degrade_exc)
        return ""
    if not isinstance(info, dict) or info.get("status") != "loaded":
        return ""
    handoff = info.get("handoff")
    if not isinstance(handoff, dict):
        return ""
    try:
        return handoff_prompt_block(handoff)
    except Exception as _degrade_exc:                                  # noqa: BLE001
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/orchestrator/generation.py:handoff_prompt_block",
                       _degrade_exc)
        return ""


_TRUNCATION_RETRY_NOTE = (
    "\n\n# 截断紧凑重试指令（上一轮因达到输出长度上限被截断）\n"
    "1. 必须保留全部必达事实、台词原文、声音窗口（speech.windows）、"
    "plan_refs 与空间契约（spatial_contract / frame_layouts / frame_prop_states）完整无缺；\n"
    "2. 压缩每个镜头的 prompt / ff_desc / lf_desc / motion_desc / keyframes 描述中的"
    "重复修辞与冗余形容词，用凝练准确的画面短句表达，确保完整 JSON 在输出上限内正常闭合。"
)


class _ScriptGenerationTruncatedError(RuntimeError):
    """整稿生成触发 finish_reason=length / truncated 截断（继承 RuntimeError 保兼容）."""

    def __init__(self, message: str, *, usage=None, max_tokens: int | None = None,
                 raw_text_len: int = 0):
        super().__init__(message)
        self.truncated = True
        self.usage = usage
        self.max_tokens = max_tokens
        self.raw_text_len = int(raw_text_len or 0)


def _truncation_retry_max_retries() -> int:
    raw = os.environ.get("STEP01_SCRIPT_TRUNCATION_MAX_RETRIES", "1")
    try:
        return max(0, int(str(raw).strip()))
    except (TypeError, ValueError):
        return 1


def _truncation_retry_max_tokens() -> int | None:
    raw = os.environ.get("STEP01_SCRIPT_TRUNCATION_RETRY_MAX_TOKENS", "0")
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def gen_spy_script(novel_text: str, bank=None, objects_bank=None,
                   outline: dict | None = None,
                   temperature: float = 0.2,
                   model: str | None = None,
                   timeout_sec: int | None = None,
                   max_tokens: int | None = None,
                   truncation_retry_note: str = "") -> str:
    """调用 LLM 生成脚本，返回原始文本.

    Args:
        outline: 预提取的章节大纲（v6.43 08-25 改为 main() 入口并发预提取，
            避免本函数再独立调一次 LLM 浪费 ~6s）。
        timeout_sec: 请求级客户端超时（v6.70.3 分级——候选 300s，防 600s 慢请求
            拖死整轮；None=provider 默认）。
    """
    from _text_gen.deepseek_schema import SCRIPT_SCHEMA
    # v6.23：大纲两阶段（ShortVideoDirector director-outline 吸收）——大纲作分镜
    # 锚点，保证冲突/高潮分布。
    # v6.132（用户 2026-09-25）：构造失败**不再降级为「无锚点继续生成」**——见下方 except。
    # 提示剖面随实际模型解析；压缩剖面的锚点要保留原来的选行。
    _main_builder, _system = _mrt.resolve_model_prompt_profile(model)
    outline_anchor = ""
    prop_anchor_block = ""
    contract_block = ""
    if outline:
        # v6.131（2026-09-25 收口）：**可行性门不在本函数里**。本函数是"每个候选都会走"
        # 的路径，门放这里等于每个候选重算一遍，而且会被候选循环的 `except RuntimeError`
        # 当成生成失败重试。门已上移到候选扇出入口 `_generate_script_candidates()`，
        # 一轮只验算一次、在**完整分镜生成之前**（角色/场景物体/大纲三个提取模型此前
        # 已并发调用过，所以不是"任何模型调用之前"）。
        try:
            from step01_script_gen.outline import _render_outline_anchor, _validate_outline
            from step01_script_gen.prompts import outline_dedup_contract
            validated = _validate_outline(outline, novel_text)
            # v6.132（用户 2026-09-25）：**生成执行契约**（不压缩）——本集选用的全部台词 +
            # 必保留事实 + 事件顺序。200 字大纲摘要（doubao/agent_plan 剖面）只能装摘要，
            # 选材必须走这一块；四个完整稿生成入口共用。
            contract_block = _mrt.render_execution_contract(outline)
            outline_anchor = _render_outline_anchor(
                validated, outline_dedup_contract(contract_block, _main_builder))
            # v6.128（用户 2026-09-25 决定）：道具候选短提示**默认不再注入**。
            # 两次诊断生成都没过验收（提前释放且布局不跟随 / 连释放都不写），提示词
            # 路线暂停；离线代码与取证保留，`STEP01_PROP_ANCHOR_BLOCK=1` 可复测。
            from step01_script_gen.prop_state_anchor import prop_anchor_block_for
            prop_anchor_block = prop_anchor_block_for(outline)
            if prop_anchor_block:
                _mrt._logger.info("[INFO] 道具状态候选锚点 %d 条已注入独立短提示"
                             % len((outline or {}).get("prop_state_candidates") or []))
            elif (outline or {}).get("prop_state_candidates"):
                _mrt._logger.info("[INFO] 道具候选短提示已关闭（默认；"
                             "STEP01_PROP_ANCHOR_BLOCK=1 可开启），本轮不注入")
            _mrt._logger.info("[INFO] 章节大纲已预提取（并发），注入分镜 prompt")
        except Exception as e:
            # v6.132（用户 2026-09-25 收口）：这里**不再吞异常**。门已经判过计划可行，
            # 走到本函数说明计划应当被完整传递；构造失败还继续生成，就会产出一份
            # **没有执行契约**的稿子（选材不受约束），而报告仍会说"已过计划门"。
            # 显式失败 —— 异常在 `create_service()` 之前抛出，**不会调用模型**。
            # 用 `PlanInfeasibleError`（非 RuntimeError）：候选循环的 `except RuntimeError`
            # 是"生成失败→重试"语义，而这是确定性的计划传递失败，重试没有意义。
            from step01_script_gen.plan_feasibility import PlanInfeasibleError
            raise PlanInfeasibleError(
                "计划锚点／执行契约构造失败 ⇒ 不生成（否则稿件不受选材约束）：%s" % e
            ) from e
    prompt = _mrt.append_execution_contract(
        _main_builder(novel_text, bank, objects_bank, outline_anchor,
                      prop_anchor_block=prop_anchor_block),
        contract_block)
    # 前章交接只读事实块（已故角色/失落道具/章末场景）——跨章生成不得与之矛盾。
    _handoff_block = _handoff_generation_block()
    if _handoff_block:
        prompt = prompt + "\n" + _handoff_block
    if truncation_retry_note:
        prompt = prompt + truncation_retry_note
    _mrt._metrics_inc("calls.script_generation")
    service = _mrt.create_service()
    _req_kwargs = dict(
        system_prompt=_system,
        user_prompt=prompt,
        temperature=temperature,  # v6.5: 降低温度防止幻觉；v6.64 多候选用不同温度增加多样性
        json_schema=SCRIPT_SCHEMA,
        model=model,  # v6.66: 跨模型候选池——per-request model 覆盖（None=用 provider 默认）
        timeout_sec=timeout_sec,  # v6.70.3: 候选 300s 分级超时
    )
    if max_tokens is not None:
        _req_kwargs["max_tokens"] = max_tokens
    req = _mrt.TextGenerationRequest(**_req_kwargs)
    _mrt._logger.info("[INFO] 正在调用 LLM 生成分镜脚本...")
    _mrt._console("  [生成] 正在调用 LLM 生成分镜脚本（18 镜，约需 3-6 分钟）...")
    result = service.generate(req)
    if not result.success:
        if bool(getattr(result, "truncated", False)):
            raise _ScriptGenerationTruncatedError(
                f"LLM 生成截断: {result.error}",
                usage=getattr(result, "usage", None),
                max_tokens=max_tokens,
                raw_text_len=len(str(getattr(result, "text", "") or "")),
            )
        raise RuntimeError(f"LLM 生成失败: {result.error}")
    return _mrt._strip_json_fences(result.text)


# ============================================================================
# 3. 后处理：注入全局配置 + 合规过滤 + 敏感词校验（v6增强）
# ============================================================================

def _post_process(script: dict, *, plan: dict | None = None) -> dict:
    """增强：注入全局渲染配置 + 合规过滤 + 敏感词校验."""
    # 注入全局渲染参数（若 LLM 未输出则补上）
    script = _mrt.style_prefix.inject_global_config_into_script(script)

    # 自动合规过滤
    if _mrt.COMPLIANCE_AUTO_FIX:
        script = _mrt.style_prefix.sanitize_script_shots(script, verbose=True)
        script = _mrt.scene_compliance.auto_sanitize_shot_prompts(script, verbose=True)
        # v6.32（08-12）：台词（narration/subtitle）做「台词级」敏感词替换——只替换
        # 语义风险词表里的词（如「杀人」→「出人命」），不套用画面 prompt 的全表
        # （「死了→倒了」「杀了→击了」会把对话语义改碎，step01.log 镜头16/18 实测）。
        # 让「杀人」类风险词不再触发 semantic_risk 硬检查，同时保留对话原意。
        from shared.dialogue import speaker_prefix
        from shared.speech_execution import plan_declares_contract

        approved_plan = plan if isinstance(plan, dict) else script.get("chapter_outline")
        locked_adaptation = (plan_declares_contract(approved_plan)
                             and bool(approved_plan.get("voice_adaptations")))
        if not locked_adaptation:
            chars = script.get("characters") or []
            for _shot in script.get("shots", []):
                for _f in ("narration_segment", "subtitle"):
                    value = _shot.get(_f)
                    if not value:
                        continue
                    head, sep, payload = value.partition("：")
                    if not sep:
                        head, sep, payload = value.partition(":")
                    if sep and speaker_prefix(head + sep, chars):
                        _shot[_f] = head + sep + _mrt.content_safety.sanitize_narration(payload)
                    else:
                        _shot[_f] = _mrt.content_safety.sanitize_narration(value)

    # v6 新增：敏感词校验（强制级）
    validation_result = _mrt.style_prefix.validate_sensitive_words(script, verbose=True)
    if validation_result["has_issues"]:
        _mrt._logger.warn("[WARN] 检测到残留敏感词，再次进行合规过滤...")
        # 再次过滤确保干净
        script = _mrt.style_prefix.sanitize_script_shots(script, verbose=True)
        # 再次校验
        validation_result = _mrt.style_prefix.validate_sensitive_words(script, verbose=True)
        if validation_result["has_issues"]:
            _mrt._logger.error("[ERROR] 仍有残留敏感词，请检查脚本!")

    return script


# ============================================================================
# 4. 钩子分镜生成（v6新增）
# ============================================================================

def gen_hook_script(novel_text: str, bank=None, objects_bank=None,
                    forbidden_lines: list[str] | None = None,
                    dup_note: str | None = None,
                    model: str | None = None) -> dict | None:
    """调用 LLM 生成钩子分镜，返回 hook dict 或 None.

    Args:
        novel_text: 小说原文
        bank: CharacterBank 实例，用于注入角色锚点（prompt 中用角色名而非模糊称呼）
        objects_bank: SceneObjectsBank 实例，用于注入场景物体尺寸锚点（prompt 中写出锚定尺寸）
        forbidden_lines: v6.32（08-12）主分镜各镜头台词体列表（_speech_body），
            注入钩子 prompt 防「钩子台词与主分镜重复」倒叙穿帮。
        dup_note: v6.32（08-12）重生成时的去重反馈——上一版钩子台词与主分镜镜头
            重复，把具体重复台词 + 换台词/改纯画面开场的选择喂给 LLM，引导它换一句。
        model: v6.70.1 钩子后置校验轮——互补模型重生钩子（None=provider 默认，
            零行为变化）
    """
    if not _mrt.HOOK_ENABLED:
        return None

    prompt = _mrt.build_hook_prompt(novel_text, bank=bank, objects_bank=objects_bank,
                               forbidden_lines=forbidden_lines)
    if dup_note:
        prompt = prompt + f"\n\n# 钩子台词去重反馈（必须遵守）\n{dup_note}"
    _mrt._metrics_inc("calls.hook_generation")
    service = _mrt.create_service()
    from _text_gen.deepseek_schema import HOOK_SCHEMA
    req = _mrt.TextGenerationRequest(
        system_prompt="你是短视频脚本大师，擅长在视频开头制造悬念和吸引力。禁止血腥暴力细节。",
        user_prompt=prompt,
        temperature=0.2,  # v6.5: 降低温度防止幻觉；v6.64 多候选用不同温度增加多样性
        json_schema=HOOK_SCHEMA,
        model=model,  # v6.70.1 钩子后置校验轮：互补模型重生（None=provider 默认）
        timeout_sec=_mrt._repair_timeout_sec(),  # v6.70.3: hook 180s（09-13 实测 600s 超时已让重生白等）
    )
    from shared.call_ledger import call_phase as _call_phase
    _mrt._logger.info("[INFO] 正在调用 LLM 生成钩子分镜...")
    _mrt._console("  [生成] 正在生成钩子分镜（约 30 秒）...")
    with _call_phase("hook"):
        result = service.generate(req)
    if not result.success:
        _mrt._logger.warn(f"[WARN] 钩子分镜生成失败: {result.error}，跳过钩子")
        return None

    raw = _mrt._strip_json_fences(result.text)

    try:
        hook_data = _mrt.parse_hook_response(raw)
        hook = hook_data.get("hook")
        if hook:
            # 钩子也需合规过滤
            hook["prompt"] = _mrt.style_prefix.sanitize_prompt(hook.get("prompt", ""), verbose=False)
            # 钩子镜头也需要做敏感词校验
            for field in ("ff_desc", "lf_desc", "motion_desc"):
                if hook.get(field):
                    hook[field] = _mrt.style_prefix.sanitize_prompt(hook[field], verbose=False)
            # v6.32：钩子台词（narration/subtitle）做「台词级」敏感词替换——只替换
            # 语义风险词表里的词（如「杀人」→「出人命」），不套用画面 prompt 的全表
            # （「死了→倒了」会把对话改得语义破碎）。见 shared.content_safety.sanitize_narration。
            for field in ("narration_segment", "subtitle"):
                if hook.get(field):
                    hook[field] = _mrt.content_safety.sanitize_narration(hook[field])
            # W16/W17 兜底：标记 is_hook=True，让 step02a vimax_bridge 在生成层
            # 追加泳池/室内禁词（即使 W17 因 hook ff_desc 缺水面词未触发）。
            hook["is_hook"] = True
        return hook
    except Exception as e:
        _mrt._logger.warn(f"[WARN] 钩子分镜解析失败: {e}，跳过钩子")
        return None


class _CandidateDialogueBroken(Exception):
    """单候选台词完整性破损（内部控制流标记）：携带 broken 明细，不进候选池.

    不继承 RuntimeError——候选循环的 `except RuntimeError` 是"生成失败→重试"语义，
    台词破损是**内容结论**，必须与 LLM 调用失败分开计数、分开报告。
    """

    def __init__(self, broken):
        super().__init__("%d 句破损" % len(broken or []))
        self.broken = list(broken or [])


class _CandidateGateError(Exception):
    """台词完整性门**自身异常**（如净化器 `sanitize_narration` 抛错），不是稿件破损.

    v6.135 四审 P1：门内匹配不再吞净化异常退回原样（那会在"两侧原样恰好相同"时
    静默放行、fail-closed 分支收不到错误）——异常向外传播到这里转成独立控制流标记。
    fail-closed：异常候选判无效不进池、尝试名额照常消耗；计数进 attempt_stats 的
    `gate_errors` 桶，**不得混入 dialogue_broken**（把检查故障统计成稿件截断 =
    四审 P2 同型误归因）。
    """


class _CandidateContractBroken(Exception):
    """候选违反**事件履约契约**（v6.138）——节拍覆盖/声明顺序/引用越界.

    与台词破损同性质（内容结论、非检查故障）：fail-closed 不进池、尝试名额照常
    消耗；独立类型独立计数（attempt_stats.contract_broken），**不得混入
    dialogue_broken**——把「节拍无承载」统计成「台词截断」= 五审同型误归因。
    """

    def __init__(self, violations):
        super().__init__(violations)
        #: check_event_contract 的 violations（list[dict]：code/shot/detail）
        self.violations = violations


def _stop_if_outline_unavailable(res, novel_text: str, deadline_monotonic) -> None:
    """结构化大纲不可执行 ⇒ 写对应诊断并**停止**（工作包 §4 D / §7.6）.

    - **调用类失败**（`call_failed` / `illegal_response` / `outline_invalid`）：**它就是主
      终局**——即使手上还有一份基线计划（复核 2026-10-02 之三 P1：旧写法把这种情形交给
      生成前内容门，终局变成 `PlanContractInvalidError` / `plan_contract_invalid`，真实的
      调用失败只剩在修订历史里，归因反了）。基线的内容问题用 `baseline_problems` **单独
      记录**在同一份诊断里，不改终局。
    - **计划层结论候选**（`contract_unclosed` / `budget_infeasible` / `no_change` / `loop`）
      且有基线：交给**生成前统一入口**（同一份验收链、同一份诊断）——它必定抛出；截止已到
      时由那里新增的**时间门**负责，错误文本与"故事不可行"分开。
    - **没有基线**：写 `unevaluable` 的"判不了"诊断（`conclusion=<失败码>`），**不冒充**
      内容结论，也不把 None 继续传成"无计划"。
    - `res is None`（未启用大纲提取）⇒ 什么都不做：后续由生成前门按"计划缺失"fail-closed。
    """
    if not isinstance(res, dict) or res.get("executable"):
        return
    from step01_script_gen.plan_feasibility import (
        dump_plan_unavailable, check_plan_before_generation, PlanInfeasibleError,
        OUTLINE_CALL_FAILURE_CODES)
    # 复核 2026-10-04：失败投影一律走**有界且显式标注**的展示出口，
    # 不用裸 `[:N]`（切在句中断开语义边界，读起来像另一句话）。
    from step01_script_gen.plan_revision import rejection_display
    _f = dict(res.get("failure") or {})
    _code = str(_f.get("code") or "unknown")
    _detail = str(_f.get("detail") or "")
    _plan = res.get("plan")
    _mrt._logger.error("[PLAN] 大纲未产出可执行计划（%s）⇒ 停在计划层，不生成候选：%s"
                  % (_code, rejection_display(_detail, limit=200)))
    if _code in OUTLINE_CALL_FAILURE_CODES:
        # 基线的内容问题**由生产者给**（`acceptance.problems`——大纲侧已算过同一份验收链）：
        # 报告层只组合透传，不重算第二份。复核 2026-10-02 之四 D-1：旧写法在这里重算，
        # 重算自己抛异常时兜底项是**字符串**，接着被 `.get()` 调用 ⇒ `AttributeError`，
        # 诊断一次也没写成。现在归一集中在一处（`problem_records` / `record_text`），
        # 兜底项也保持**记录形状**。
        from step01_script_gen.plan_revision import problem_records, record_text
        _acc = res.get("acceptance")
        _base = problem_records(_acc.get("problems") if isinstance(_acc, dict) else None)
        if not _base and isinstance(_plan, dict) and _plan:
            try:
                from step01_script_gen.outline import plan_acceptance_problems
                _base = problem_records(plan_acceptance_problems(_plan, novel_text))
            except Exception as _e:                   # noqa: BLE001 —— 另列栏不许拖垮终局
                _base = [{"code": "baseline_problems_unavailable",
                          "detail": "基线内容问题无法列出：%s: %s" % (type(_e).__name__, _e)}]
        if _base:
            _rest = max(0, len(_base) - 3)
            _mrt._logger.error(
                "[PLAN] 基线计划仍有 %d 条内容问题（**另列**，不改本轮终局）：%s%s"
                % (len(_base), "；".join(record_text(x) for x in _base[:3]),
                   "（另有 %d 条未显示，完整清单见 step01_plan_infeasible.json）" % _rest
                   if _rest else ""))
        # 本轮**响应为什么被拒**的具体记录（复核 2026-10-02 之五）：诊断只有一句
        # "关键字段缺失/类型错误"时，人看不出违反哪条规则、也回灌不了下一轮。
        _fprobs = problem_records(_f.get("problems"))
        if _fprobs:
            _mrt._logger.error("[PLAN] 首版被拒的具体原因（%d 条）：%s"
                          % (len(_fprobs), "；".join(record_text(x) for x in _fprobs[:3])))
        # **逐轮**拒收记录（复核 2026-10-02 之五）：`failure.detail` 只留最后一条，
        # 三轮各自为什么被拒收是收敛分析的输入（"留档要宽"）。
        _rev = res.get("revision")
        _rej = problem_records(_rev.get("rejections") if isinstance(_rev, dict) else None)
        dump_plan_unavailable(_mrt.CHAPTER_DIR, code=_code, detail=_detail, plan=_plan,
                              baseline_problems=_base, failure_problems=_fprobs or None,
                              replan_rejections=_rej or None)
        raise PlanInfeasibleError(
            "大纲未产出可执行计划（%s）⇒ 停在计划层，不生成完整稿：%s"
            % (_code, rejection_display(_detail, limit=200)))
    if isinstance(_plan, dict) and _plan:
        check_plan_before_generation(_plan, chapter_dir=_mrt.CHAPTER_DIR, novel_text=novel_text,
                                     deadline_monotonic=deadline_monotonic)
        # 走到这里说明基线通过了生成前门——与 `executable=False` 自相矛盾（两处判据不一致）
        raise PlanInfeasibleError(
            "大纲判定为不可执行，但基线计划通过了生成前统一入口——两处判据不一致，"
            "按 fail-closed 停在计划层")
    dump_plan_unavailable(_mrt.CHAPTER_DIR, code=_code, detail=_detail)
    raise PlanInfeasibleError(
        "大纲未产出可执行计划（%s）⇒ 停在计划层，不生成完整稿：%s" % (_code, _detail[:200]))


def _generate_script_candidates(
    novel_text: str,
    character_bank=None,
    scene_objects_bank=None,
    outline: dict | None = None,
    deadline_monotonic=None,
) -> list:
    """多路径候选生成（v6.65 并行化，09-12）.

    生成 SCRIPT_CANDIDATE_TOPK 个独立候选，返回 [(score_dict, script)]（分数降序）。
    score_dict 额外带 "_model" 键（生成本候选的模型 ID，供 v6.67 接力修复选互补模型）。
    - TOPK=1：串行路径零变化（deepseek 默认）
    - TOPK>1：并行生成——doubao 单候选 2-3 分钟，串行 3 候选 8 分钟是流水线
      最大耗时项；AGENT_PLAN_TEXT_RPM=10 限速下 3 路并发合法。
      每轮并行补齐差额，失败/解析坏的候选进入下一轮重试（至 _max_attempts）。
    - 不同候选用不同温度增加多样性（第1个默认 0.2，后续 +0.15 递增）
    """
    # v6.131（2026-09-25 收口）：**生成前的计划门**——原文核验 + 预算核算，挂在候选扇出
    # **之前**，因此一轮只验算一次；不可行/不可评估/缺计划时**零次候选生成**，直接终止。
    # `PlanInfeasibleError` 不是 `RuntimeError`，下方候选循环的 `except RuntimeError`
    # （"生成失败→重试"语义）接不住它，不存在"每个候选重试一次"。
    from step01_script_gen.plan_feasibility import check_plan_before_generation
    # 工作包 §4 D：生成前门接**同一个**绝对截止时刻（默认 None 保持旧行为）——
    # 截止已到时它先写 `deadline_exhausted` 诊断再停，不把"时间用尽"写成"故事不可行"。
    check_plan_before_generation(outline, chapter_dir=_mrt.CHAPTER_DIR, novel_text=novel_text,
                                 deadline_monotonic=deadline_monotonic)

    import time as _time
    _fg_t0 = _time.monotonic()
    try:
        return _run_candidate_pool(
            novel_text, character_bank, scene_objects_bank,
            outline=outline,
        )
    finally:
        _mrt._timing_accum("first_gen_sec", _time.monotonic() - _fg_t0)


def _record_candidate_attempt_error(
    exc: Exception,
    *,
    attempt: int,
    max_attempts: int,
    dlg_total: int,
    dialogue_broken: list,
    dialogue_gate_errs: list,
    contract_broken: list,
    dialogue_broken_cls: type,
    gate_err_cls: type,
    contract_broken_cls: type,
    on_before_runtime_log=None,
    on_after_runtime_log=None,
    emit_dialogue_console: bool = True,
) -> Exception | None:
    """Classify and log a failed candidate attempt; return last_err if retryable."""
    if isinstance(exc, dialogue_broken_cls):
        dialogue_broken.append(exc.broken)
        _mrt._logger.warn(
            "[CANDIDATE] dialogue integrity failed（台词完整性硬门，判无效不进池，"
            f"{len(exc.broken)}/{dlg_total} 句破损）："
            + "；".join("%s（%s）" % (b.get("line", "")[:40], b.get("reason"))
                        for b in exc.broken[:3]))
        if emit_dialogue_console:
            _mrt._console(f"  [候选] 台词破损（{len(exc.broken)}/{dlg_total} 句），判无效"
                     f"（{attempt}/{max_attempts}）...")
        return None
    if isinstance(exc, gate_err_cls):
        dialogue_gate_errs.append(str(exc))
        _mrt._logger.error(
            "[CANDIDATE] dialogue gate error（台词门自身异常，fail-closed 判无效"
            f"不进池，{attempt}/{max_attempts}）：{exc}")
        _mrt._console(f"  [候选] 台词门异常（fail-closed，{attempt}/{max_attempts}）...")
        return None
    if isinstance(exc, contract_broken_cls):
        contract_broken.append(exc.violations)
        _mrt._logger.warn(
            "[CANDIDATE] event contract failed（事件履约契约，判无效不进池，"
            f"{attempt}/{max_attempts}）："
            + "；".join("%s@%s:%s" % (v.get("code"), v.get("shot"),
                                     str(v.get("detail"))[:60])
                        for v in exc.violations[:3]))
        _mrt._console(f"  [候选] 事件契约破损（{len(exc.violations)} 条），判无效"
                 f"（{attempt}/{max_attempts}）...")
        return None
    if isinstance(exc, RuntimeError):
        if on_before_runtime_log is not None:
            on_before_runtime_log(exc)
        _mrt._logger.warn(f"[WARN] LLM 生成失败（尝试 {attempt}/{max_attempts}）: {exc}")
        _mrt._console(f"  [重试] LLM 生成失败（{attempt}/{max_attempts}）...")
        if on_after_runtime_log is not None:
            on_after_runtime_log(exc)
        return exc
    if isinstance(exc, (ValueError, json.JSONDecodeError)):
        _mrt._logger.warn(f"[WARN] 分镜 JSON 解析失败（尝试 {attempt}/{max_attempts}）: {exc}")
        _mrt._console(f"  [重试] JSON 解析失败（{attempt}/{max_attempts}）...")
        return exc
    raise exc


def _classify_candidate_failure(exc: Exception | None) -> str:
    if exc is None:
        return "none"
    if isinstance(exc, _ScriptGenerationTruncatedError) or getattr(exc, "truncated", False):
        return "truncated"
    if isinstance(exc, (ValueError, json.JSONDecodeError)):
        return "json_parse_error"
    if isinstance(exc, RuntimeError):
        if getattr(exc, "candidate_timed_out", False) or "超时" in str(exc) or "timeout" in str(exc).lower():
            return "timeout"
        return "request_failed"
    return type(exc).__name__


def _raise_no_candidate_error(
    *,
    attempt: int,
    max_attempts: int,
    last_err: Exception | None,
    dlg_total: int,
    outline: dict | None,
    dialogue_broken: list,
    dialogue_gate_errs: list,
    contract_broken: list,
    dump_dialogue_incomplete,
    dialogue_incomplete_cls: type,
    event_contract_broken_cls: type,
    dialogue_gate_err_cls: type,
    pool_state: dict | None = None,
) -> None:
    """Raise structured failure when candidate pool produces zero valid candidates."""
    if dialogue_broken or dialogue_gate_errs or contract_broken:
        _n_broken = len(dialogue_broken)
        _n_gate = len(dialogue_gate_errs)
        _n_contract = len(contract_broken)
        _n_other = max(0, attempt - _n_broken - _n_gate - _n_contract)
        _stats = {"total": attempt, "dialogue_broken": _n_broken,
                  "gate_errors": _n_gate, "contract_broken": _n_contract,
                  "other_failed": _n_other}
        _mix = ("%d 次台词破损、%d 次台词门异常、%d 次事件契约破损、%d 次生成/解析失败"
                % (_n_broken, _n_gate, _n_contract, _n_other))
        if dialogue_broken:
            _dump_batches = dialogue_broken
            _first = dialogue_broken[0][0] if dialogue_broken[0] else {}
            _exc_cls = dialogue_incomplete_cls
            _head = "候选层台词完整性硬门"
            _tail = "（破损稿在提交门不可修复，见 09-26 实跑 locked_changed 死锁）"
        elif contract_broken:
            _dump_batches = [[{"line": "",
                               "reason": "event_contract: %s"
                                         % contract_broken[0][0].get("code")}]]
            _first = {"line": "事件履约契约违规（%s…）"
                              % str(contract_broken[0][0].get("detail"))[:40],
                      "reason": "event_contract: %s"
                                % contract_broken[0][0].get("code")}
            _exc_cls = event_contract_broken_cls
            _head = "候选层事件履约契约（节拍承载/声明顺序）"
            _tail = "（无承载节拍的稿子在提交门不可修复，见 09-26 实跑 MISSING_PLOT 死锁）"
        else:
            _first = {"line": "",
                      "reason": "gate_error: %s" % dialogue_gate_errs[0]}
            _dump_batches = [[_first]]
            _exc_cls = dialogue_gate_err_cls
            _head = "候选层台词完整性门自身异常"
            _tail = "（fail-closed 不进入选稿/提交）"
        dump_dialogue_incomplete(_mrt.CHAPTER_DIR, _dump_batches,
                                 total_lines=dlg_total, attempt_stats=_stats,
                                 plan=outline,
                                 conclusion=("event_contract_broken"
                                             if _exc_cls is event_contract_broken_cls
                                             else None))
        raise _exc_cls(
            "%s：%d 次尝试中 %s"
            "（计划 %d 句；示例：%s…［%s］）⇒ 无合格候选，不进入选稿/提交%s"
            % (_head, attempt, _mix, dlg_total,
               str(_first.get("line") or "")[:40], _first.get("reason"), _tail),
            broken_batches=_dump_batches)
    _state = dict(pool_state or {})
    _actual_attempts = int(_state.get("attempt_count", attempt) or attempt)
    _kind = str(_state.get("last_failure_kind") or _classify_candidate_failure(last_err))
    _stop_reason = str(_state.get("stop_reason") or "attempt_budget_exhausted")
    _trunc_cnt = int(_state.get("truncation_count", 0) or 0)
    _compact_cnt = int(_state.get("compact_retry_count", 0) or 0)
    if _kind == "truncated":
        _msg = (
            f"整稿生成截断（实际尝试 {_actual_attempts} 次，截断 {_trunc_cnt} 次，"
            f"紧凑重试 {_compact_cnt} 次，停止原因={_stop_reason}）: {last_err}"
        )
    elif _kind in ("request_failed", "timeout"):
        _msg = (
            f"整稿生成请求失败（实际尝试 {_actual_attempts} 次，"
            f"失败类别={_kind}，停止原因={_stop_reason}）: {last_err}"
        )
    else:
        _msg = (
            f"分镜 JSON 连续 {_actual_attempts} 次解析失败"
            f"（停止原因={_stop_reason}）: {last_err}"
        )
    _err = RuntimeError(_msg)
    _err.candidate_retry_state = {
        "attempt_count": _actual_attempts,
        "max_attempts": max_attempts,
        "truncation_count": _trunc_cnt,
        "compact_retry_count": _compact_cnt,
        "last_failure_kind": _kind,
        "stop_reason": _stop_reason,
        "last_request": _state.get("last_request"),
    }
    raise _err


def _run_candidate_pool(
    novel_text: str,
    character_bank=None,
    scene_objects_bank=None,
    *,
    outline: dict | None = None,
) -> list:
    from shared.call_ledger import call_phase as _call_phase
    from step01_script_gen.plan_feasibility import (DialogueGateError,
                                                    DialogueIncompleteError,
                                                    EventContractBrokenError,
                                                    check_event_contract,
                                                    check_script_dialogue_integrity,
                                                    bind_plan_identity,
                                                    dump_dialogue_incomplete,
                                                    plan_dialogue_lines)
    from shared.config import SCRIPT_CANDIDATE_TOPK, SCRIPT_CANDIDATE_MODELS
    import threading as _threading
    _candidates: list = []  # [(score_dict, script)]
    _last_err: Exception | None = None
    # v6.135：台词完整性硬门的破损明细（每元素 = 一个破损候选的 broken 列表）
    _dialogue_broken: list = []
    _dialogue_gate_errs: list = []
    # v6.138：事件履约契约的违规明细（每元素 = 一个违规候选的 violations 列表）
    _contract_broken: list = []
    _dlg_total = len(plan_dialogue_lines(outline))
    _max_attempts = _mrt.SCRIPT_PARSE_RETRIES * max(1, SCRIPT_CANDIDATE_TOPK)
    _attempt = 0
    _task_idx = 0  # 候选序号（温度梯度 0.2 + 0.15*idx）
    _model_list = list(SCRIPT_CANDIDATE_MODELS or [])
    _model_cooldowns: set[str] = set()
    _model_lock = _threading.Lock()

    def _pick_model(_idx: int) -> str | None:
        """候选模型轮转；超时模型本 run 冷却，优先改用其他模型."""
        if not _model_list:
            return None
        with _model_lock:
            _cooled = set(_model_cooldowns)
        _available = [m for m in _model_list if m not in _cooled]
        _pool = _available or _model_list
        return _pool[_idx % len(_pool)]

    def _cool_model_after_timeout(_err: RuntimeError) -> None:
        """把超时模型加入本 run 冷却，避免同模型继续高成本重试."""
        if not getattr(_err, "candidate_timed_out", False):
            return
        _model = getattr(_err, "candidate_model", None)
        if not _model:
            return
        with _model_lock:
            if _model in _model_cooldowns:
                return
            _model_cooldowns.add(_model)
        _mrt._logger.warn(
            f"[CANDIDATE] 模型 {_model} 候选超时，本 run 冷却，"
            f"后续候选改用其他模型"
        )

    def _gen_one_candidate(_idx: int, *, truncation_retry_note: str = "",
                           max_tokens: int | None = None):
        """生成单个候选：调 LLM → 解析 → 打分（线程内完成，返回 (score, script)）."""
        with _call_phase("first_gen"):
            return _gen_one_candidate_inner(
                _idx,
                truncation_retry_note=truncation_retry_note,
                max_tokens=max_tokens,
            )

    def _gen_one_candidate_inner(_idx: int, *, truncation_retry_note: str = "",
                                 max_tokens: int | None = None):
        _temp = 0.2 + 0.15 * _idx
        # v6.66: 跨模型候选池——候选按序号轮转分配模型；空列表=全用默认模型
        _model = _pick_model(_idx)
        _gen_kwargs = dict(
            outline=outline,
            temperature=_temp,
            model=_model,
            timeout_sec=_mrt._candidate_gen_timeout_sec(),  # v6.70.3: 300s——慢候选由早停+超时双通道兜住
        )
        if truncation_retry_note:
            _gen_kwargs["truncation_retry_note"] = truncation_retry_note
        if max_tokens is not None:
            _gen_kwargs["max_tokens"] = max_tokens
        try:
            raw = gen_spy_script(
                novel_text, character_bank, scene_objects_bank,
                **_gen_kwargs,
            )
        except RuntimeError as _e:
            _e.candidate_model = _model
            _e.candidate_timed_out = (
                "超时" in str(_e) or "timeout" in str(_e).lower()
            )
            raise
        _cand = _mrt.parse_response(raw, novel_text=novel_text, plan=outline)

        # v6.135（工作包 sunny-kindling-wilkinson；预算语义 2026-09-26 二审 C1 定稿）：
        # 候选层**台词完整性硬门**——破损候选直接判无效、不占合格名额；**差额在既有
        # `_max_attempts` 预算内继续补取**（与解析失败共用同一预算池，不扩预算）；
        # 预算用尽仍不足 → 按实际合格数收池，**全部候选破损才显式失败**；早停只由
        # 合格候选触发。
        # ⚠️ 职责边界（二审 H3）：本门在 parse（含 post_fix/hard_fix）之后、但在
        # `finalize_step01_script` 与 `_scoped_split_over_cap_shots` **之前**——
        # 拆分层产生的句中碎片**不由本门负责**，由主流程 finalize 后、BEST-GUARD 前
        # 的终稿门负责（那里才盖到送选稿/提交门的最终形态）。
        # 在评分之前跑（确定性、零模型调用），省掉破损稿的评分/质检开销。
        try:
            _dlg_ok, _dlg_broken = check_script_dialogue_integrity(_cand, outline)
        except Exception as _e:
            # v6.135 四审 P1：门自身异常（净化器故障等）不得退回原样匹配放行，
            # 也不得计入"台词破损"——独立类型，循环层 fail-closed 分账。
            raise _CandidateGateError(str(_e)) from _e
        if not _dlg_ok:
            raise _CandidateDialogueBroken(_dlg_broken)
        # v6.138（九审根因 1）：**事件履约契约**——plan_refs 声明的节拍覆盖/顺序/
        # 越界（确定性、零模型调用）。台词逐字已由上一道门收口；这里核「声明与
        # 计划一致」，缺载节拍（如「恐吓隐瞒」无承载）在入池前就判无效，不再等
        # 提交点语义审计撞上修复轮不可修复死锁。
        # 2026-09-27（复核 P0-1）：**先绑定身份、再核验**。绑定是「替新稿声明来源」，
        # 不是「免检」——已有身份**不覆盖**（覆盖会把「对另一版计划作的声明」洗成对
        # 当前计划的），随后 `require_declaration=True` 要求它真的声明过并逐项核验。
        # 旧顺序（先核验、通过后才落戳）有洞：新稿没有 `plan_id` ⇒ 校验函数直接按
        # 「未声明」返回 ⇒ **未经覆盖/顺序核验**就被盖上「已核验」的身份。
        bind_plan_identity(_cand, outline)
        # 2026-11-07（P1-5，候选解析入口）：按**实际旁白落点**校正 plan_refs——只改
        # 声明、不改正文。必须在绑定身份之后（复核要机器读得懂 plan_id），并且
        # 只有「复核违例数不上升」时才保留（见 normalize_plan_refs 内的回滚闸门）。
        from step01_script_gen.plan_feasibility import normalize_plan_refs as _norm_refs
        try:
            _norm_refs(_cand, outline)
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step01_script_gen/main.py:_gen_one_candidate", _degrade_exc)
        try:
            _ct_ok, _ct_viol, _ct_declared = check_event_contract(
                _cand, outline, require_declaration=True)
        except Exception as _e:
            raise _CandidateGateError(str(_e)) from _e
        if not _ct_ok:
            raise _CandidateContractBroken(_ct_viol)
        _scr = _msc._score_script(_cand, novel_text)
        # v6.73: attach the same blocking-risk/integrity view used by the final
        # gate before candidate ranking and early-stop decide anything.
        _scr.update(_msc._candidate_quality_summary(_cand, novel_text))
        content_score = float(_scr.get("total", 0) or 0)
        q = _scr
        gate_pass = (
            q.get("quality_checked") is True
            and int(q.get("blocking_risk_count", 0) or 0) == 0
            and q.get("integrity_ok") is True
        )
        _scr["content_score"] = round(content_score, 1)
        _scr["final_score"] = round(content_score if gate_pass else min(content_score, 95.0), 1)
        _scr["gate_status"] = "PASS" if gate_pass else "BLOCK"
        _tps = _scr.get("temporal_plan_stats") or {}
        # 2026-12-05：detail 里不再拼 `plan 0/25（valid 0, grounded 0）`。模板早已不输出
        # `temporal_plan`，这串数字**恒为 0/0**，既不参与任何判定也不进分数，却让人误以为
        # 「规划全丢了」。统计仍写 metrics（见下方 `_metrics_update`），只是不进分数行。
        _scr["detail"] = (
            f"{_scr.get('detail', '')}，内容{_scr['content_score']:.0f}"
            f"，最终{_scr['final_score']:.0f}，{_scr['gate_status']}"
            f"，风险{_scr.get('blocking_risk_count')}"
            f"{'' if _scr.get('integrity_ok') else '，完整性异常'}"
        )
        _mrt._metrics_update("candidate.temporal_plan", _tps)
        # v6.67 接力修复：把生成本候选的模型挂在分数上，main() 据此选互补修复模型
        _scr["_model"] = _model
        return _scr, _cand

    def _handle_attempt_err(
        exc: Exception,
        *,
        on_before_runtime_log=None,
        on_after_runtime_log=None,
        emit_dialogue_console: bool = True,
    ) -> None:
        nonlocal _last_err
        err = _record_candidate_attempt_error(
            exc,
            attempt=_attempt,
            max_attempts=_mrt.SCRIPT_PARSE_RETRIES if SCRIPT_CANDIDATE_TOPK <= 1 else _max_attempts,
            dlg_total=_dlg_total,
            dialogue_broken=_dialogue_broken,
            dialogue_gate_errs=_dialogue_gate_errs,
            contract_broken=_contract_broken,
            dialogue_broken_cls=_CandidateDialogueBroken,
            gate_err_cls=_CandidateGateError,
            contract_broken_cls=_CandidateContractBroken,
            on_before_runtime_log=on_before_runtime_log,
            on_after_runtime_log=on_after_runtime_log,
            emit_dialogue_console=emit_dialogue_console,
        )
        if err is not None:
            _last_err = err

    def _request_meta(idx: int, *, compact_note: str = "", max_tokens: int | None = None) -> dict:
        _m = _pick_model(idx)
        _t_val = round(0.2 + 0.15 * idx, 4)
        _raw_sig = f"{_m}|{_t_val}|{max_tokens}|{hashlib.sha256(compact_note.encode('utf-8')).hexdigest()[:12]}"
        return {
            "model": _m,
            "temperature": _t_val,
            "max_tokens": max_tokens,
            "compact": bool(compact_note),
            "fingerprint": hashlib.sha256(_raw_sig.encode("utf-8")).hexdigest()[:16],
        }

    _pool_state = {
        "attempt_count": 0,
        "truncation_count": 0,
        "compact_retry_count": 0,
        "last_failure_kind": "none",
        "stop_reason": "attempt_budget_exhausted",
        "last_request": None,
    }
    _seen_compact_fps: set[str] = set()

    if SCRIPT_CANDIDATE_TOPK <= 1:
        # TOPK=1：串行路径；R5-B.1 统一状态、紧凑重试实际发出即消费、混合失败不重发同紧凑请求
        import time as _t
        _trunc_limit = _truncation_retry_max_retries()
        _next_trunc_note = ""
        _next_max_tokens: int | None = None
        while _attempt < _mrt.SCRIPT_PARSE_RETRIES:
            _attempt += 1
            _pool_state["attempt_count"] = _attempt
            _using_compact = bool(_next_trunc_note)
            _req_meta = _request_meta(
                _task_idx,
                compact_note=_next_trunc_note,
                max_tokens=_next_max_tokens,
            )
            _pool_state["last_request"] = _req_meta
            if _using_compact:
                _pool_state["compact_retry_count"] += 1
                _seen_compact_fps.add(_req_meta["fingerprint"])
            try:
                _scr, _cand = _gen_one_candidate(
                    _task_idx,
                    truncation_retry_note=_next_trunc_note,
                    max_tokens=_next_max_tokens,
                )
                _next_trunc_note = ""
                _next_max_tokens = None
                _pool_state["stop_reason"] = "completed"
                _candidates.append((_scr, _cand))
                _mrt._logger.info(f"[CANDIDATE] 候选 1/1: {_scr.get('detail', '')}")
                _mrt._console(f"  [候选] 1/1: {_scr.get('detail', '')}")
                if _msc._candidate_only_splittable(_scr):
                    _mrt._logger.info(
                        "[CANDIDATE] 候选只有「内容超载」（可被定向拆分确定性修掉）→ "
                        f"提前采纳，不再耗费候选：{(_scr.get('structural_issues') or [])[:2]}"
                    )
                    _mrt._console("  [候选] 仅超载（定向拆分可修），提前采纳")
                    break
                if _scr.get("structural_ok") is not True and _attempt < _mrt.SCRIPT_PARSE_RETRIES:
                    _mrt._logger.warn(
                        "[CANDIDATE] 候选结构不合法（内容超 cap / 低于下限），"
                        f"拒收并重取（{_attempt}/{_mrt.SCRIPT_PARSE_RETRIES}）："
                        f"{(_scr.get('structural_issues') or [])[:2]}"
                    )
                    _mrt._console(
                        f"  [候选] 结构不合法（超载/过短），重新生成"
                        f"（{_attempt}/{_mrt.SCRIPT_PARSE_RETRIES}）..."
                    )
                    _task_idx += 1
                    continue
                if _scr.get("structural_ok") is not True:
                    _mrt._logger.warn(
                        "[CANDIDATE] 生成预算用尽，结构仍不合法——明确结束为 BLOCK："
                        f"{(_scr.get('structural_issues') or [])[:3]}"
                    )
                    _mrt._console("  [候选] 预算用尽，结构仍不合法（结果将判 BLOCK）")
                break
            except _ScriptGenerationTruncatedError as _exc:
                _pool_state["truncation_count"] += 1
                _pool_state["last_failure_kind"] = "truncated"
                _has_budget = _attempt < _mrt.SCRIPT_PARSE_RETRIES
                if not _has_budget:
                    _pool_state["stop_reason"] = "attempt_budget_exhausted"
                    _handle_attempt_err(_exc)
                    break
                if _pool_state["compact_retry_count"] >= _trunc_limit:
                    _pool_state["stop_reason"] = "truncation_budget_exhausted"
                    _handle_attempt_err(_exc)
                    _mrt._logger.warn(
                        f"[CANDIDATE] 整稿生成截断（已达紧凑重试上限 "
                        f"{_pool_state['compact_retry_count']}/{_trunc_limit}），停止重复生成"
                    )
                    break
                _cand_idx = _task_idx + 1
                _cand_max_tokens = _truncation_retry_max_tokens()
                _cand_meta = _request_meta(
                    _cand_idx,
                    compact_note=_TRUNCATION_RETRY_NOTE,
                    max_tokens=_cand_max_tokens,
                )
                if _cand_meta["fingerprint"] in _seen_compact_fps:
                    _pool_state["stop_reason"] = "no_effective_request_diff"
                    _handle_attempt_err(_exc)
                    _mrt._logger.warn(
                        "[CANDIDATE] 整稿生成截断且无可用有效请求差异，停止重复生成"
                    )
                    break
                _task_idx = _cand_idx
                _next_trunc_note = _TRUNCATION_RETRY_NOTE
                _next_max_tokens = _cand_max_tokens
                _mrt._logger.warn(
                    f"[CANDIDATE] 整稿生成触发截断（raw_len={_exc.raw_text_len}），"
                    f"切换紧凑输出重试（{_pool_state['compact_retry_count'] + 1}/{_trunc_limit}，"
                    f"temp={_cand_meta['temperature']:.2f}）"
                )
                _handle_attempt_err(
                    _exc,
                    on_after_runtime_log=lambda _e: _t.sleep(_mrt.SCRIPT_PARSE_RETRY_SLEEP_SEC),
                )
            except Exception as _exc:
                _pool_state["last_failure_kind"] = _classify_candidate_failure(_exc)
                if _using_compact:
                    _pool_state["stop_reason"] = "compact_retry_failed"
                    _handle_attempt_err(_exc)
                    _mrt._logger.warn(
                        f"[CANDIDATE] 紧凑重试失败（{_pool_state['last_failure_kind']}），"
                        "停止重复发送相同紧凑请求"
                    )
                    break
                _has_budget = _attempt < _mrt.SCRIPT_PARSE_RETRIES
                if not _has_budget:
                    _pool_state["stop_reason"] = "attempt_budget_exhausted"
                _handle_attempt_err(
                    _exc,
                    on_after_runtime_log=(
                        (lambda _e: _t.sleep(_mrt.SCRIPT_PARSE_RETRY_SLEEP_SEC))
                        if _has_budget else None
                    ),
                )
    else:
        import concurrent.futures as _fut
        _early_stop_hit = False
        while len(_candidates) < SCRIPT_CANDIDATE_TOPK and _attempt < _max_attempts:
            _need = SCRIPT_CANDIDATE_TOPK - len(_candidates)
            _batch = min(_need, _max_attempts - _attempt)
            if _batch <= 0:
                break
            _ex = _fut.ThreadPoolExecutor(max_workers=_batch)
            _futs = {
                _ex.submit(_gen_one_candidate, _task_idx + _j): _j
                for _j in range(_batch)
            }
            _task_idx += _batch
            _batch_done = 0
            try:
                for _f in _fut.as_completed(_futs):
                    _attempt += 1
                    _pool_state["attempt_count"] = _attempt
                    _batch_done += 1
                    try:
                        _scr, _cand = _f.result()
                        _candidates.append((_scr, _cand))
                        _mrt._logger.info(
                            f"[CANDIDATE] 候选 {len(_candidates)}/{SCRIPT_CANDIDATE_TOPK}: "
                            f"{_scr['detail']}"
                        )
                        if _mrt._candidate_is_early_stop(_scr, _cand):
                            _remaining = len(_futs) - _batch_done
                            _mrt._logger.info(
                                f"[CANDIDATE] 早停：候选分 {_scr['total']} ≥ "
                                f"CANDIDATE_EARLY_STOP_SCORE={_mrt._early_stop_score()}，"
                                f"放弃等待 {_remaining} 个慢候选"
                            )
                            _early_stop_hit = True
                            _pool_state["stop_reason"] = "early_stop"
                            break
                    except Exception as _exc:
                        _kind = _classify_candidate_failure(_exc)
                        _pool_state["last_failure_kind"] = _kind
                        if _kind == "truncated":
                            _pool_state["truncation_count"] += 1
                        _handle_attempt_err(
                            _exc,
                            on_before_runtime_log=_cool_model_after_timeout,
                            emit_dialogue_console=False,
                        )
            finally:
                _ex.shutdown(wait=not _early_stop_hit)
            if _early_stop_hit:
                break
        if _candidates and _pool_state["stop_reason"] == "attempt_budget_exhausted":
            _pool_state["stop_reason"] = "completed"

    _mrt._metrics_update("candidate.retry_state", dict(_pool_state))

    if not _candidates:
        _raise_no_candidate_error(
            attempt=_attempt,
            max_attempts=_mrt.SCRIPT_PARSE_RETRIES if SCRIPT_CANDIDATE_TOPK <= 1 else _max_attempts,
            last_err=_last_err,
            dlg_total=_dlg_total,
            outline=outline,
            dialogue_broken=_dialogue_broken,
            dialogue_gate_errs=_dialogue_gate_errs,
            contract_broken=_contract_broken,
            dump_dialogue_incomplete=dump_dialogue_incomplete,
            dialogue_incomplete_cls=DialogueIncompleteError,
            event_contract_broken_cls=EventContractBrokenError,
            dialogue_gate_err_cls=DialogueGateError,
            pool_state=_pool_state,
        )
    _candidates.sort(key=_msc._candidate_sort_key)
    return _candidates

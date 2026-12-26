"""step01_script_gen - 分镜脚本生成入口（v6 增强版）

功能：
  - 从小说提取章节内容
  - 调用 LLM 生成分镜脚本
  - 生成钩子分镜（v6新增）用于吸引观众
  - 验证音画同步 + 合规校验 + 敏感词校验（v6增强）
  - 注入全局渲染参数（style_prefix.inject_global_config_into_script）
  - 计算时间轴（含运镜量化参数）
  - 角色提取与持久化

输出：
  - script_result.json: 分镜脚本（位于 OUTPUT_BASE/book_N/chapter_N/）
"""
# <split:generated>
from __future__ import annotations
import sys
import os
from pathlib import Path
import json
# </split:generated>

# 确保从项目根目录解析导入
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

# 运行范围（--chapter / --book / --book-name）必须在下面第一个 config/env 读取之前生效：
# shared.config 的 NOVEL_CHAPTER 与本章的 CHAPTER_DIR/OUTPUT_FILE/_logger 都是 import 时求值，
# 在 main() 里再设 env 已经晚了（会静默用错章）。守卫见 shared/run_scope.bootstrap 文档。
if __name__ == "__main__":
    from shared.run_scope import bootstrap as _bootstrap_scope
    _bootstrap_scope("step01 分镜脚本生成", presentation_mode=True, episode=True, step01_engine=True)

# <split:generated>
# 编排实现已按职责拆到 step01_script_gen/orchestrator/；本文件保留入口 main()。
# 门面：对本模块的读写（含 mock.patch / monkeypatch）转发到实现所在模块。
from step01_script_gen.orchestrator import _facade
from step01_script_gen.orchestrator import runtime as _mrt
from step01_script_gen.orchestrator import scoring as _msc
from step01_script_gen.orchestrator import regen as _mrg
from step01_script_gen.orchestrator import repair_apply as _mra
from step01_script_gen.orchestrator import final_audit as _mfa
from step01_script_gen.orchestrator import repair_accept as _mrc
from step01_script_gen.orchestrator import finalize as _mfz
from step01_script_gen.orchestrator import repair_targets as _mtg
from step01_script_gen.orchestrator import repair_round as _mrr
from step01_script_gen.orchestrator import persist as _mps
from step01_script_gen.orchestrator import blocked_ledger as _mbl
from step01_script_gen.orchestrator import generation as _mgn
from step01_script_gen.orchestrator import commit as _mcm
from step01_script_gen.orchestrator import best_guard as _mbg
_facade.install(sys.modules[__name__], [_mrt, _msc, _mrg, _mra, _mfa, _mrc, _mfz, _mtg, _mrr, _mps, _mbl, _mgn, _mcm, _mbg])
# </split:generated>



def _fatal_summary(exc, tb: str) -> str:
    """失败摘要的**单行完整**形态（复核 2026-10-04）.

    `tb.strip().splitlines()[-1]` 在异常消息**含换行**时只拿到最后**一行片断**——计划层的
    停止原因恰好是多行的（问题清单逐条列全），于是控制台上只剩半句：

        [FATAL] 2) F8 声明由 B8 的**画面**承载，但该节拍标的是「载体：台词2」——一条节拍）——额度已耗尽；这是**响应违约**（模型没

    前半截（"连续 2 次响应被拒收…1) F6 …"）在别的行上，读失败摘要的人看不到。改成从
    **异常对象**取完整消息并压掉换行——与 `shared.error_fmt` 的单行打印约定一致。
    """
    if exc is not None:
        _text = "%s: %s" % (type(exc).__name__, exc)
    else:
        _tb = (tb or "").strip()
        _text = _tb.splitlines()[-1] if _tb else ""
    return " ".join(str(_text).split())


def _presentation_mode_argv(argv=None) -> str:
    """早期解析 `--presentation-mode`（**不用 argparse**：本模块没有顶层 parser，
    且必须能在任何配置/日志求值之前跑完）.

    只认这一个参数；其余 argv 原样忽略（Step01 由上层 runner 传参）。非法值抛
    `ValueError` —— 由 `main()` 的调用方转成退出码 2，**不在生成侧才发现**。
    """
    import sys as _sys
    _av = list(_sys.argv[1:] if argv is None else argv)
    _flag = "--presentation-mode"
    if _flag not in _av:
        return ""
    _i = _av.index(_flag)
    if _i + 1 >= len(_av):
        raise ValueError("--presentation-mode 缺少取值（legacy_audio|screen_hybrid）")
    return _av[_i + 1]


def _step01_engine_argv(argv=None) -> str:
    """早期解析 `--step01-engine`（v2 默认，v1 回退）。"""
    import sys as _sys
    _av = list(_sys.argv[1:] if argv is None else argv)
    _flag = "--step01-engine"
    for _tok in _av:
        if isinstance(_tok, str) and _tok.startswith(_flag + "="):
            val = _tok.split("=", 1)[1]
            if not val:
                raise ValueError("--step01-engine 缺少取值（v2|v1）")
            return val
    if _flag not in _av:
        return ""
    _i = _av.index(_flag)
    if _i + 1 >= len(_av):
        raise ValueError("--step01-engine 缺少取值（v2|v1）")
    return _av[_i + 1]


def resolve_step01_engine(argv=None) -> str:
    """解析生效的 Step01 引擎：CLI `--step01-engine` > 环境变量 `STEP01_ENGINE` > 默认 `v2`。"""
    raw = _step01_engine_argv(argv) or os.getenv("STEP01_ENGINE", "")
    engine = str(raw or "v2").strip().lower() or "v2"
    if engine not in ("v1", "v2"):
        raise ValueError(f"非法 Step01 引擎 {engine!r}（仅支持 v2|v1）")
    return engine


def _run_step01_v2_main(*, novel_text: str, preset_outline=None) -> int:
    """Step01 V2 正式生产入口（默认引擎）：复用 single-flight 锁、台账与统一提交门。"""
    from shared.paths import book_index as _book_index, book_name as _book_name
    from shared.assets_bank import PropAssetsBank, SceneAssetsBank
    from shared.character_bank import CharacterBank
    from step01_v2.handoff import read_chapter_history
    from step01_v2.production import run_v2_chapter_pipeline

    chap_idx = int(_mrt.NOVEL_CHAPTER)
    identity = {
        "book_name": _book_name(),
        "book_index": int(_book_index()),
        "chapter_index": chap_idx,
    }
    prior_dir, history = read_chapter_history(_mrt.CHAPTER_DIR, identity)
    characters, scenes, props = CharacterBank(), SceneAssetsBank(), PropAssetsBank()
    for bank in (characters, scenes, props):
        bank.load(read_only=True)
    allow_time_jump = str(os.getenv("STEP01_V2_ALLOW_TIME_JUMP", "1")).strip().lower() not in ("0", "false", "no")
    _mrt._logger.info(
        f"[STEP01-V2] 启动导演 IR V2 生产流水线: {identity['book_name']} 第{chap_idx}章 "
        f"(prior_dir={prior_dir or 'none'})"
    )
    max_total_calls = (
        int(os.getenv("STEP01_V2_MAX_TOTAL_CALLS"))
        if os.getenv("STEP01_V2_MAX_TOTAL_CALLS", "").strip().isdigit()
        else None
    )
    from shared import outbound_guard as _og
    _prev_guard = None
    _installed_guard = False
    _active_guard = _og.current()
    if _active_guard is None and max_total_calls is not None:
        _active_guard = _og.OutboundGuard(
            total_logical=int(max_total_calls),
            total_attempts=int(max_total_calls),
            log_dir=_mrt.CHAPTER_DIR / "_outbound_guard",
        )
        _prev_guard = _og.install(_active_guard)
        _installed_guard = True
    try:
        res = run_v2_chapter_pipeline(
            identity=identity,
            novel_text=novel_text,
            chapter_dir=_mrt.CHAPTER_DIR,
            plan=preset_outline,
            prior_dir=prior_dir,
            prior_history=history,
            character_bank=characters,
            scene_bank=scenes,
            prop_bank=props,
            allow_time_jump=allow_time_jump,
            commit_fn=_mcm._commit_step01_outputs,
            compile_limit=4,
            audit_limit=2,
            author_retries=(
                int(os.getenv("STEP01_V2_AUTHOR_RETRIES", "2").strip())
                if os.getenv("STEP01_V2_AUTHOR_RETRIES", "2").strip().isdigit()
                else 2
            ),
            replan_limit=(
                int(os.getenv("STEP01_V2_REPLAN_LIMIT", "1").strip())
                if os.getenv("STEP01_V2_REPLAN_LIMIT", "1").strip().isdigit()
                else 1
            ),
            max_total_calls=max_total_calls,
            verify_next_handoff=True,
        )
    finally:
        if _installed_guard:
            _og.install(_prev_guard)
    status = str(res.get("status") or "BLOCK")
    rev = str(res.get("revision") or "")
    og_snap = res.get("outbound_guard") or (_active_guard.snapshot() if _active_guard is not None else {})
    _mrt._logger.info(
        f"[STEP01-V2] 完成: status={status} revision={rev} "
        f"next_handoff_ready={bool(res.get('next_handoff_ready'))} "
        f"outbound_guard={og_snap}"
    )
    _mrt._console(
        f"  [STEP01-V2] status={status} revision={rev} "
        f"next_handoff_ready={bool(res.get('next_handoff_ready'))}"
    )
    return 0 if status == "COMMITTED" else 1


_normalize_speech_text_spans = _mps._normalize_speech_text_spans


def _speech_gate(script, plan, chapter_dir, *, logger=None, allow_candidate_repair=False):
    """终稿**发声契约门**（S03）：reject 级阻断，advisory 只记录，诊断落盘.

    位置：`check_event_contract` / `check_script_dialogue_integrity` **之后**、
    BEST-GUARD **之前**——这一版才是实际送入选稿/提交门的最终形态；定向拆分与
    finalize 可能重排 `narration_segment`，必须在它们之后核。
    调用方先跑 `_mps._fill_missing_narration_windows` 与
    `_normalize_speech_text_spans`（均为派生结构归一），再进本门——判据不变。

    判据**单源**在 `shared.speech_execution.gate_problems`：这里只做
    "记录 → 日志/诊断 → 抛 `SpeechExecutionBlocked`"，不重算窗口、重叠或覆盖。
    旧稿（计划未声明 `speech_execution.v1`）状态是 `legacy_unclassified`，
    `gate_problems` 不产生 reject ⇒ 本门放行，旧稿行为不变。

    Args:
        script: 待提交稿（含 `shots[].speech`）。
        plan: 本轮计划（`chapter_outline`）；缺 `speech` 块 ⇒ 旧稿。
        chapter_dir: 诊断落盘目录（`step01_speech_blocked.json`）；`None` 不落盘。
        logger: 日志器（缺省 `_mrt._logger`）。

    Returns:
        `execution`（`resolve_speech_execution` 的读数），便于调用方/单测核对。

    Raises:
        SpeechExecutionBlocked: 存在 reject 级问题时（携带原始记录）。
    """
    from shared.speech_execution import SpeechExecutionBlocked, gate_problems, rejects
    _log = logger if logger is not None else _mrt._logger
    _execution, _problems = gate_problems(
        script, plan=plan, require_broadcast=_mrt.COMPLIANCE_AUTO_FIX)
    _bad = rejects(_problems)
    # advisory 级只记录，不阻断（估时装不下、可见说话人标 none 等规划风险）
    for _p in _problems:
        if _p.get("severity") == "reject":
            continue
        _log.warn("[SPEECH] advisory %s@%s %s" % (
            _p.get("code"), _p.get("shot_index", "-"), str(_p.get("reason"))[:80]))
    if not _bad:
        return _execution
    for _p in _bad:
        _log.error("[SPEECH] reject %s@%s %s" % (
            _p.get("code"), _p.get("shot_index", "-"), str(_p.get("reason"))[:80]))
    # Only the conflict already collected by WP8 may reach candidate repair.
    # All speech rejects still block final publication.
    if allow_candidate_repair and all(p["code"] == "speech_mouth_conflict" for p in _bad):
        return _execution
    # 结构化诊断在 `orchestrator/persist.py` 落盘（原子写、失败只告警）：
    # main.py 的 BEST-GUARD→main() 区间禁止出现落盘调用（既有静态守卫）。
    _mps.dump_speech_blocked(chapter_dir, script=script, plan=plan,
                             execution=_execution, problems=_problems,
                             where="终稿发声门")
    raise SpeechExecutionBlocked(_bad, where="终稿发声门")


def _cleanup_stale_media_after_commit(status, *, preserve_shots=(),
                                      changed_shots=(), removed_shots=()) -> None:
    """**S12（2026-11-21）+ G5 可逆归档（2026-12-04）**：提交 `COMMITTED` 后将过期媒体可逆归档至 `output/_work/backups/`."""
    return _mcm._cleanup_stale_media_after_commit_impl(
        status, preserve_shots=preserve_shots,
        changed_shots=changed_shots, removed_shots=removed_shots,
    )


from step01_script_gen.character_identity import (
    apply_extracted_characters_to_bank as _apply_extracted_characters_to_bank,
    sync_script_characters_address_forms as _sync_script_characters_address_forms,
)


def _build_scene_objects_map(scene_objects_bank) -> dict:
    """Serialize scene_objects_bank entries into script['scene_objects'] format."""
    out = {}
    for oid in scene_objects_bank.get_all_identifiers():
        obj = scene_objects_bank.get_object(oid)
        if obj:
            out[oid] = {
                k: obj[k]
                for k in ("category", "subtype", "length_m", "width_m",
                          "height_m", "capacity", "structure", "consistent_terms")
                if k in obj
            }
    return out


_print_step01_final_summary = _mps._print_step01_final_summary


def main() -> int:
    """主流程：读取章节 → 生成脚本 → 生成钩子 → 验证 → 后处理 → 保存.

    控制台静默策略：运行期间所有 print()（校验 WARN、LLM 推理过程等）
    重定向到 step01.log，控制台只显示关键进度和最终摘要。

    **早期 CLI**（主专题 §6.3）：`--presentation-mode legacy_audio|screen_hybrid`，
    **缺省仍是 `legacy_audio`**。在拿锁、建目录、算缓存键**之前**解析并写入运行身份——
    模式进计划/缓存身份（`presentation.mode` + `plan_contract_version`），下游 Step03/04
    从**经提交验证的稿件**读它，不在下游另传开关改稿。非法模式在启动期就退出（码 2），
    不走到生成侧才发现。
    """
    from step01_script_gen.validation_parts.state import reset_validation_warn_dedup
    reset_validation_warn_dedup()

    from step01_script_gen.outline import presentation_mode
    from step01_script_gen.lightweight_plan import plan_mode_setting

    plan_mode_setting()
    _cli_mode = presentation_mode(_presentation_mode_argv())
    globals()["PRESENTATION_MODE"] = _cli_mode
    os.environ["STEP01_PRESENTATION_MODE"] = _cli_mode
    _step01_engine = resolve_step01_engine()
    os.environ["STEP01_ENGINE"] = _step01_engine

    _mrt._logger.separator()
    _mrt._logger.info("  步骤1: 分镜脚本生成 (v6.0)")
    _mrt._logger.info("  新增: 钩子分镜 + 敏感词校验")
    _mrt._logger.separator()

    # v6.70.2：章节级 single-flight 锁——禁止两个 step01 并发写同一章
    # （09-14 实测两个 Python 进程交错写 step01.log/script_result.json）。
    if not _mrt._acquire_step01_lock():
        return 1

    _mrt._timing_start()  # v6.70.3: 阶段计时起点（拿锁成功 = 本 run 独占计时器）
    # 每次模型调用记一条**带 run_id** 的台账（2026-10-02 复核：metrics.calls 全空、
    # 日志里也没有 run_id，事后无法对账）。落点：章节目录的 step01_calls.jsonl。
    from shared.call_ledger import set_ledger_path
    try:
        set_ledger_path(_mrt._runtime_path("step01_calls.jsonl"))
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step01_script_gen/main.py:main", _degrade_exc)

    try:
        # 无声视频模型告警：VIDEO_MODEL_VOICE=1（对话交给视频模型）但当前模型不生成语音时，
        # 成片会无对白/背景音。Seedance 1.0 系列 / MiniMax v1 Hailio 均无声（08-16 适配）。
        _mgn._warn_silent_video_model()

        # 创建输出目录
        _mrt.CHAPTER_DIR.mkdir(parents=True, exist_ok=True)

        # 运行期间 print() 全部重定向到 step01.log，控制台静默
        # 最终摘要用 _console() 写 _REAL_STDOUT（模块级保存的真实 stdout）
        # 同时让 logger 控制台输出静默，避免 logger.print 经重定向回流日志造成双写
        sys.stdout = _mrt._redirect_to_log()
        _mrt._logger.console_silent = True

        # Stage 1：进入规划/提取前 0 秒前置校验前章/前集交接，缺失直接终止。
        from step01_script_gen.chapter_handoff import (
            PriorHandoffMissingError as _PriorHandoffMissingError,
            ensure_prior_handoff_ready as _ensure_prior_handoff_ready,
        )
        try:
            _ensure_prior_handoff_ready(
                _mrt.CHAPTER_DIR, novel_chapter=_mrt.NOVEL_CHAPTER)
        except _PriorHandoffMissingError as _handoff_exc:
            _mrt._logger.error(f"[HANDOFF] {_handoff_exc}")
            _mrt._console(f"  [BLOCK] {_handoff_exc}")
            raise

        # 读取章节（V2 运行前安装 OutboundGuard 并默认跳过 scene_analysis 模型调用）
        _is_v2_run = (
            _step01_engine == "v2"
            and not getattr(_mrt, "AUDIT_ONLY", False)
            and str(os.getenv("STEP01_AUDIT_ONLY", "0")).strip() != "1"
        )
        _v2_guard_prev = None
        _v2_guard_installed = False
        if _is_v2_run:
            _v2_max_calls = (
                int(os.getenv("STEP01_V2_MAX_TOTAL_CALLS"))
                if os.getenv("STEP01_V2_MAX_TOTAL_CALLS", "").strip().isdigit()
                else None
            )
            if _v2_max_calls is not None:
                from shared import outbound_guard as _og_main
                if _og_main.current() is None:
                    _v2_guard = _og_main.OutboundGuard(
                        total_logical=_v2_max_calls,
                        total_attempts=_v2_max_calls,
                        log_dir=_mrt.CHAPTER_DIR / "_outbound_guard",
                    )
                    _v2_guard_prev = _og_main.install(_v2_guard)
                    _v2_guard_installed = True
        try:
            if _is_v2_run:
                _v2_analyze_scenes = (
                    str(os.getenv("STEP01_V2_ANALYZE_SCENES", "0")).strip().lower()
                    in ("1", "true", "yes", "on")
                )
                novel_text = _mgn.read_chapter(
                    None, chapter=_mrt.NOVEL_CHAPTER, analyze_scenes=_v2_analyze_scenes,
                )
            else:
                novel_text = _mgn.read_chapter(None, chapter=_mrt.NOVEL_CHAPTER)
            # v6.115（审核）：缓存指纹此前只取章节**前 1000 字**——后文改动不会改变
            # 指纹，于是「原文变了但缓存命中」→ 用旧稿当新稿用。指纹必须覆盖全部输入。
            novel_source_text = novel_text

            # Stage 2：识别当前是否处于子集模式（--episode k / ep_0k 目录），
            # 并尝试加载分集切分好的 episode_subplan.json（零额外大纲 LLM）。
            from step01_script_gen.chapter_handoff import episode_index_of as _episode_index_of
            from step01_script_gen.episode_split import load_episode_subplan as _load_episode_subplan
            _ep_idx_now = _episode_index_of(_mrt.CHAPTER_DIR)
            if _ep_idx_now is None and str(os.getenv("STEP01_EPISODE") or "").strip():
                try:
                    _ep_idx_now = int(str(os.getenv("STEP01_EPISODE") or "").strip())
                except ValueError:
                    _ep_idx_now = None
            _preset_outline, _preset_subplan_digest = _load_episode_subplan(
                _mrt.CHAPTER_DIR, novel_text) if _ep_idx_now is not None else (None, "")

            # Step01 V2 正式接入（默认 v2；通过 --step01-engine v1 或 STEP01_ENGINE=v1 随时回退 V1）
            if _is_v2_run:
                return _run_step01_v2_main(novel_text=novel_text, preset_outline=_preset_outline)
        finally:
            if _v2_guard_installed:
                from shared import outbound_guard as _og_main
                _og_main.install(_v2_guard_prev)

        # 加载角色库（v6.1 新增）
        _baseline_character_bank = _mrt.CharacterBank()
        _baseline_character_bank.load()
        character_bank = _baseline_character_bank.clone_in_memory()

        # 加载场景物体库（v6.6 新增）
        scene_objects_bank = _mrt.SceneObjectsBank()
        scene_objects_bank.load()

        # v6.43（08-25）：3 个 LLM 预提取并发跑（角色/场景物体/大纲）
        _deadline_monotonic = _mrt._planning_deadline_at()
        (
            _split_exit,
            pre_extracted_chars,
            pre_extracted_outline,
            _outline_result,
            _consumed_prior_handoff_revision,
            _char_extract_ctx,
        ) = _run_pre_extraction_and_subplan(
            novel_text,
            character_bank=character_bank,
            scene_objects_bank=scene_objects_bank,
            preset_outline=_preset_outline,
            ep_idx_now=_ep_idx_now,
            cli_mode=_cli_mode,
            deadline_monotonic=_deadline_monotonic,
        )
        if _split_exit is not None:
            return _split_exit

        objects_bank_data, _script_rule_version, prompt_changed = _compute_script_cache_state(
            novel_source_text,
            scene_objects_bank=scene_objects_bank,
            preset_subplan_digest=_preset_subplan_digest,
        )
        if not prompt_changed:
            return _commit_cached_script(
                novel_text,
                character_bank=character_bank,
                scene_objects_bank=scene_objects_bank,
                pre_extracted_outline=pre_extracted_outline,
                consumed_prior_handoff_revision=_consumed_prior_handoff_revision,
            )

        script, _producer_model, _contract = _select_initial_candidate(
            novel_text,
            character_bank=character_bank,
            scene_objects_bank=scene_objects_bank,
            pre_extracted_outline=pre_extracted_outline,
            outline_result=_outline_result,
            deadline_monotonic=_deadline_monotonic,
        )

        # ========== 差距分析（v5.0 新增）==========
        # 若差距过大，重新生成（最多2次）

        if _mrt.GAP_ANALYSIS_ENABLED:
            from step01_script_gen.gap_analysis import (
                gap_trigger_reasons as _gap_trigger_reasons,
                resolve_gap_regen_budget as _resolve_gap_regen_budget,
            )
            from shared.quality_gate import compute_script_revision as _script_rev

            def _safe_rev(s: dict | None) -> str:
                try:
                    return str(_script_rev(s)) if isinstance(s, dict) else ""
                except Exception:
                    return ""

            _gap_budget = _resolve_gap_regen_budget(_mrt.GAP_MAX_REGEN_ATTEMPTS)
            _zero_climax_bonus_used = False
            _gap_rounds: list[dict] = []
            _gap_outcome = "budget_exhausted"
            _gap_final_source = "initial"
            _gap_final_rechecked = False
            _gap_final_pass: bool | None = None
            attempt = 0

            if _gap_budget <= 0:
                with _mrt._timing_span("gap_analysis_sec", phase="gap_analysis"):
                    validation = _mrt.validate_script_gap(script, novel_text)
                _gap_final_rechecked = True
                _gap_final_pass = bool(validation.get("overall_pass"))
                _gap_outcome = (
                    "passed" if _gap_final_pass
                    else ("soft_warning_skipped" if not _mrt.gap_needs_full_regen(validation)
                          else "budget_exhausted")
                )
                _gap_rounds.append({
                    "attempt": 0,
                    "input_revision": _safe_rev(script),
                    "output_revision": _safe_rev(script),
                    "gap_result": {
                        "overall_pass": _gap_final_pass,
                        "low_coverage_count": len(validation.get("low_coverage_shots") or []),
                        "climax_shots": int((validation.get("distribution") or {}).get("climax_shots", 0) or 0),
                    },
                    "trigger_reasons": _gap_trigger_reasons(validation),
                    "regen_requested": False,
                    "regen_succeeded": False,
                    "regen_accepted": False,
                    "reject_reason": "",
                })
            while attempt < _gap_budget:
                _in_rev = _safe_rev(script)
                with _mrt._timing_span("gap_analysis_sec", phase="gap_analysis"):
                    validation = _mrt.validate_script_gap(script, novel_text)
                _dist = validation.get("distribution", {}) or {}
                _round_rec = {
                    "attempt": attempt + 1,
                    "input_revision": _in_rev,
                    "output_revision": _in_rev,
                    "gap_result": {
                        "overall_pass": bool(validation.get("overall_pass")),
                        "low_coverage_count": len(validation.get("low_coverage_shots") or []),
                        "climax_shots": int(_dist.get("climax_shots", 0) or 0),
                    },
                    "trigger_reasons": _gap_trigger_reasons(validation),
                    "regen_requested": False,
                    "regen_succeeded": False,
                    "regen_accepted": False,
                    "reject_reason": "",
                }

                if validation["overall_pass"]:
                    _gap_outcome = "passed"
                    _gap_final_rechecked = True
                    _gap_final_pass = True
                    _gap_rounds.append(_round_rec)
                    _mrt._logger.info(f"[GAP] 差距分析通过 (尝试 {attempt + 1}/{_gap_budget})")
                    with _mrt._timing_span("gap_analysis_sec", phase="gap_analysis"):
                        from step01_script_gen.gap_analysis import build_gap_report

                        _mrt.print_gap_report(
                            build_gap_report(script, novel_text, chapter=_mrt.NOVEL_CHAPTER))
                    break
                if not _mrt.gap_needs_full_regen(validation):
                    _gap_outcome = "soft_warning_skipped"
                    _gap_final_rechecked = True
                    _gap_final_pass = False
                    _gap_rounds.append(_round_rec)
                    _mrt._logger.warn(
                        "[GAP] 仅软告警（角色特征锚点等确定性可修复项），"
                        "跳过整稿重生，转交下游约束修复"
                    )
                    _mrt._console("  [GAP] 仅软告警，跳过整稿重生")
                    break

                if (_dist.get("climax_shots", 0) == 0
                        and not _zero_climax_bonus_used
                        and attempt + 1 >= _gap_budget):
                    _gap_budget += 1
                    _zero_climax_bonus_used = True
                    _mrt._logger.warn(
                        "[GAP] 正片零高潮覆盖（结构性缺陷：原文核心冲突整段未拍）"
                        f"→ 额外追加 1 次重试预算（{_gap_budget} 次）"
                    )
                    _mrt._console("  [GAP] 正片零高潮覆盖 → 额外追加 1 次重试")

                _round_rec["regen_requested"] = True
                _mrt._logger.warn(f"[GAP] 发现差距问题， 重新生成 (尝试 {attempt + 1}/{_gap_budget})...")

                with _mrt._timing_span("gap_regen_sec", phase="gap_regen"):
                    gap_context = _mrt._load_gap_analysis_context(validation)
                    gap_context = _mrt._build_regen_iron_rules() + gap_context
                    _checklist_fb = _mrt.build_regen_feedback(script, novel_text)
                    if _checklist_fb:
                        gap_context = gap_context + _checklist_fb

                    prompt, _gap_system = _mrg._build_gap_regen_prompt(
                        novel_text, character_bank, scene_objects_bank,
                        pre_extracted_outline, _contract, gap_context)

                    result, new_script, parse_error, call_error = _mrt._generate_script_outcome(
                        system_prompt=_gap_system,
                        user_prompt=prompt,
                        metric_key="calls.gap_regen",
                        novel_text=novel_text,
                        plan=pre_extracted_outline or script.get("chapter_outline"),
                        temperature=0.2,
                        timeout_sec=_mrt._full_script_timeout_sec(),
                    )
                    if call_error is not None:
                        raise call_error
                    if not result.success:
                        _gap_outcome = "regen_failed"
                        _round_rec["reject_reason"] = f"request_failed:{result.error}"
                        _gap_rounds.append(_round_rec)
                        _mrt._logger.warn(f"[WARN] GAP 重生成失败，保留上一版: {result.error}")
                        _mrt._console("  [GAP] 重生成失败（详见 step01.log），保留上一版")
                        break
                    if parse_error is not None:
                        _gap_outcome = "regen_failed"
                        _round_rec["reject_reason"] = f"parse_error:{parse_error}"
                        _gap_rounds.append(_round_rec)
                        _mrt._logger.warn(
                            f"[WARN] 重生成 JSON 解析失败，保留上一版: {parse_error}")
                        break
                    _round_rec["regen_succeeded"] = True
                    _new_val = _mrt.validate_script_gap(new_script, novel_text)
                    _new_climax = ((_new_val.get("distribution") or {}).get("climax_shots", 0))
                    _climax_rescue = _dist.get("climax_shots", 0) == 0 and _new_climax > 0
                    _waived = (_msc._retry_degrade_reason(script, new_script, novel_text)
                               if _climax_rescue else None)
                    _reason = _msc._retry_degrade_reason(
                        script, new_script, novel_text, climax_rescue=_climax_rescue)
                    if _reason:
                        _gap_outcome = "regen_rejected"
                        _round_rec["reject_reason"] = f"degraded:{_reason}"
                        _gap_rounds.append(_round_rec)
                        _mrt._logger.warn(f"[GAP] 重试版质量退化：{_reason}，回退保留上一版")
                        _mrt._console(f"  [GAP] 重试版质量退化，回退保留上一版（{_reason}）")
                        break
                    _id_why = _mrg._bind_regen_plan_identity(script, new_script,
                                                        plan=pre_extracted_outline)
                    if _id_why:
                        _gap_outcome = "regen_rejected"
                        _round_rec["reject_reason"] = "identity:" + "；".join(_id_why[:2])
                        _gap_rounds.append(_round_rec)
                        _mrt._logger.warn("[GAP] 重生成稿未保住计划身份/契约：%s，回退保留上一版"
                                     % "；".join(_id_why[:2]))
                        _mrt._console("  [GAP] 重生成稿未保住计划身份/契约，回退保留上一版")
                        break
                    if _world_problem := _mrg._regen_world_state_problem(script, new_script):
                        _gap_outcome = "regen_rejected"
                        _round_rec["reject_reason"] = f"world_state:{_world_problem}"
                        _gap_rounds.append(_round_rec)
                        _mrt._logger.warn(f"[GAP] {_world_problem}，回退保留上一版")
                        _mrt._console("  [GAP] 未通过生成态世界状态检查，回退保留上一版")
                        break
                    if _climax_rescue:
                        _mrt._logger.warn(
                            f"[GAP] 零高潮救援：上一版 0 个高潮镜 → 重试版 {_new_climax} 个，"
                            f"采纳重试版" + (f"（已豁免软判据：{_waived}）" if _waived else "")
                        )
                        _mrt._console(f"  [GAP] 零高潮救援：采纳重试版（+{_new_climax} 高潮镜）")
                    script = new_script
                    _producer_model = None
                    _gap_final_source = "gap_regen"
                    _gap_outcome = "regen_accepted"
                    _round_rec["regen_accepted"] = True
                    _round_rec["output_revision"] = _safe_rev(script)
                    _gap_rounds.append(_round_rec)
                    attempt += 1
            else:
                if _gap_budget > 0 and _gap_final_source == "gap_regen":
                    with _mrt._timing_span("gap_analysis_sec", phase="gap_analysis"):
                        _final_val = _mrt.validate_script_gap(script, novel_text)
                    _gap_final_rechecked = True
                    _gap_final_pass = bool(_final_val.get("overall_pass"))
                    if _gap_final_pass:
                        _mrt._logger.info("[GAP] 重生成稿已采纳且复检通过（达到预算上限）")
                    else:
                        _mrt._logger.warn(
                            "[GAP] 重生成稿已采纳（达到预算上限，复检仍有差距项，将继续处理）"
                        )
                elif _gap_budget > 0:
                    _gap_outcome = "budget_exhausted"
                    _mrt._logger.warn("[GAP] 达到最大重试次数，仍有差距问题，将继续处理")
            _mrt._metrics_update("gap.decision_summary", {
                "outcome": _gap_outcome,
                "budget": _gap_budget,
                "final_script_source": _gap_final_source,
                "final_rechecked": _gap_final_rechecked,
                "final_validation_pass": _gap_final_pass,
                "rounds": _gap_rounds,
            })
            _mrt._timing_mark("gap_loop")  # v6.70.3: 通过/耗尽均在此收口（含 else 分支）

        # v6.67（09-12）接力修复：赢家生成、输家修复——修复轮用互补模型换视角。
        # 修复 prompt 已有「只动告警镜头」+ Mask 字段约束，换模型影响面可控。
        # 候选池空/单模型/产出者无标识（GAP 重生成已采纳）→ _repair_model=None=
        # 同 provider 默认模型，零行为变化。GAP 重生成本身暂不接力（方案②范围）。
        _repair_model = _mrg._complementary_repair_model(_producer_model)
        if _repair_model:
            if _repair_model == _producer_model:
                _mrt._logger.info(f"[RELAY] 单模型继续修复: {_repair_model}")
                _mrt._console(f"  [单模型] 规划/生成/审查/修复均使用 {_repair_model}")
            else:
                _mrt._logger.info(
                    f"[RELAY] 产出模型 {_producer_model} → 修复轮接力 {_repair_model}"
                )
                _mrt._console(
                    f"  [接力] 修复轮改用 {_repair_model}（产出模型 {_producer_model} 的互补模型）"
                )

        from step01_script_gen.prompts import outline_dedup_contract
        _regen_anchor_contract = outline_dedup_contract(
            _contract, _mrt.resolve_model_prompt_profile(_repair_model)[0])

        # v6.7: 镜头数严重超限时收敛重生成（独立于 gap_analysis，默认开启）
        # v6.70.3: 超总预算 → 跳过可选修复轮（失败即保留原版语义，跳过无数据风险）
        # M04：额外动作启动**之前**为最终审计预留完整时间（不是等到审计开始时
        # 才截短额度）。动作耗时取最终生效的通道超时上限，保守按最坏情况算。
        _adm_regen = (_mrt._action_budget_admission(
            "regen_over_limit", _mrt._action_cost_sec("regen"))
            if _mrt.SHOT_COUNT_REGEN_ENABLED else {"allowed": False})
        if _mrt.SHOT_COUNT_REGEN_ENABLED and _adm_regen.get("allowed"):
            _mrt._timing_mark("pre_regen_over_limit")
            from step01_script_gen.outline import outline_to_anchor as _o2a
            script = _mrg._regen_over_limit(
                script, novel_text,
                bank=character_bank, objects_bank=scene_objects_bank,
                model=_repair_model,
                # v6.131：与 GAP 重生/结构收敛同源——带上大纲锚点（含核验过的选用台词）
                outline_anchor=_o2a(pre_extracted_outline, novel_text, execution_contract=_regen_anchor_contract),
                contract_block=_contract,
                # 2026-09-30 复核第 5 轮 P1-1：**本请求的权威计划**显式交给采纳入口
                # （不能让它去基线里翻 `chapter_outline`——候选阶段它还没写入）
                plan=pre_extracted_outline,
            )
            _mrt._timing_mark("regen_over_limit")
        elif _mrt.SHOT_COUNT_REGEN_ENABLED:
            _mrt._timing_mark("regen_over_limit", status="skipped_budget")
            _freeze_regen = _mfa._freeze_budget_exhausted(
                script, action="regen_over_limit", admission=_adm_regen)
            _mrt._metrics_set("budget.frozen_candidate", _freeze_regen)
            _mrt._logger.warn("[BUDGET] 跳过镜头超限收敛轮（保留当前稿；终局=%s）"
                         % _freeze_regen.get("terminal"))
            _mrt._console("  [预算] 未给最终审计留下完整时间，冻结候选后停止额外生成")

        # v6.84（二次审核发现 1，P0）：**结构收敛轮**——单镜内容需求超 cap /
        # 时长低于下限。这两类缺陷字段级修复轮修不了（不是文本问题，是镜头切分
        # 问题），此前只有报告没有收敛路径，必然带着 BLOCK 落盘。这里让 LLM
        # **重做 shot-plan**（超限段落拆成多个完整子镜；过短镜头并入相邻剧情）。
        _adm_structural = (_mrt._action_budget_admission(
            "regen_structural_over_limit", _mrt._action_cost_sec("regen"))
            if _mrt.SHOT_COUNT_REGEN_ENABLED else {"allowed": False})
        if _mrt.SHOT_COUNT_REGEN_ENABLED and _adm_structural.get("allowed"):
            _mrt._timing_mark("pre_regen_structural")
            from step01_script_gen.outline import outline_to_anchor as _o2a
            # v6.128：结构收敛轮的道具候选短提示同样默认关闭（用户 2026-09-25 决定）
            from step01_script_gen.prop_state_anchor import (
                prop_anchor_block_for as _pabf)
            script = _mrg._regen_structural_over_limit(
                script, novel_text,
                bank=character_bank, objects_bank=scene_objects_bank,
                model=_repair_model,
                outline_anchor=_o2a(pre_extracted_outline, novel_text, execution_contract=_regen_anchor_contract),
                prop_anchor_block=_pabf(pre_extracted_outline),
                contract_block=_contract,
                plan=pre_extracted_outline,      # 同上（复核第 5 轮 P1-1）
            )
            _mrt._timing_mark("regen_structural")
        elif _mrt.SHOT_COUNT_REGEN_ENABLED:
            _mrt._timing_mark("regen_structural", status="skipped_budget")
            _freeze_structural = _mfa._freeze_budget_exhausted(
                script, action="regen_structural_over_limit",
                admission=_adm_structural)
            _mrt._metrics_set("budget.frozen_candidate", _freeze_structural)

        if isinstance(script, dict):
            script["characters"] = _sync_script_characters_address_forms(
                script.get("characters") or [], character_bank,
                baseline_bank=_baseline_character_bank,
            )

        # v6.73: same-model independent audit before targeted repair.
        _audit_issues = []
        try:
            from shared.config import SCRIPT_CANDIDATE_MODELS as _audit_models
            _audit_enabled = (
                len(_audit_models) == 1
                and os.getenv("SINGLE_MODEL_AUDIT", "1").strip() == "1"
            )
            _budget_hit_mid = _mrt._budget_exceeded_with_pause("mid_pipeline_audit")
            if _audit_enabled and not _budget_hit_mid:
                from step01_script_gen.audit import run_same_model_audit_with_status
                _mrt._metrics_inc("calls.audit")
                _allow, _deadline, _to_info = _mrt._audit_budget_allowance()
                _mrt._logger.info("[AUDIT] 本次审计可用 %ss（%s）｜总预算剩余 %s 秒"
                             % (_allow, _to_info.get("why") or "-",
                                _to_info.get("left") if _to_info.get("left") is not None
                                else "未知"))
                _audit_result = run_same_model_audit_with_status(
                    novel_text, pre_extracted_outline, script,
                    model=_repair_model or _producer_model,
                    timeout_sec=int(_to_info.get("cap") or _mrt.AUDIT_TIMEOUT_CAP_SEC),
                    deadline_ts=_deadline,
                )
                _audit_issues = _audit_result.issues
                # M04：中间轮审计同样分别记四项读数（不进产物，只进 metrics/日志）。
                _mid_timing = _mrt._audit_budget_timing(
                    _audit_result, allowance_sec=_allow,
                    left_sec=_to_info.get("left"), phase="mid_pipeline")
                _mrt._metrics_set("audit.budget_timing_mid", _mid_timing)
                _mrt._logger.info(
                    "[AUDIT][BUDGET] mid_pipeline 剩余预算=%s｜审计允许=%ss｜"
                    "服务端等待=%ss｜流式耗时=%s（来源=%s）"
                    % (_mid_timing["remaining_budget_sec"],
                       _mid_timing["audit_allowance_sec"],
                       _mid_timing["server_wait_sec"],
                       _mid_timing["stream_elapsed_sec"],
                       _mid_timing["stream_timing_source"]))
                _mrt._metrics_set("audit.status", _audit_result.status)
                _mrt._metrics_set("audit.issues", len(_audit_issues))
                # v6.112：中间轮审计也进同一个台账（phase 区分），
                # 否则「修复轮之前那一次审计说了什么」仍然无处可查。
                _mfa._record_audit_diag(
                    {"status": _audit_result.status, "error": _audit_result.error,
                     # v6.117（方案 A）：中间轮审计与提交轮走同一个解析器，可能同样走
                     # 专用通道——台账必须记实际通道/模型，否则同一份台账里两个 phase
                     # 的 provider 归属口径不一致。
                     "model": (getattr(_audit_result, "channel_model", "") or ""
                               or _repair_model or _producer_model),
                     "channel_provider": getattr(_audit_result, "channel_provider", "") or "",
                     "schema_deviations": [str(d) for d in (
                         getattr(_audit_result, "schema_deviations", None) or [])],
                     "usage": getattr(_audit_result, "usage", None),
                     "issues": [i.to_dict() for i in _audit_issues]},
                    phase="mid_pipeline", round_index=0, script=script)
                try:
                    from shared.json_io import atomic_dump_json as _audit_dump
                    # v6.103：中间轮的 advisory 审计**不得**写正式
                    # `step01_audit.json`——那是唯一提交点的产物，被这里覆盖会
                    # ① 让「提交点之外的第二个写入者」重新出现；
                    # ② 破坏 final audit 的复用判据（revision/scope 都对不上）。
                    _audit_dump(
                        _mrt.CHAPTER_DIR / "step01_audit.advisory.json",
                        {
                            "status": _audit_result.status,
                            # 与提交轮同一口径：记**实际提交**的模型/通道
                            "model": (getattr(_audit_result, "channel_model", "") or ""
                                      or _repair_model or _producer_model),
                            "channel_provider": getattr(_audit_result, "channel_provider", "") or "",
                            "usage": getattr(_audit_result, "usage", None),
                            "error": _audit_result.error,
                            "issues": [i.to_dict() for i in _audit_issues],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                except Exception as _audit_dump_err:
                    _mrt._logger.warn(f"[AUDIT] 审查结果落盘失败（不阻断）: {_audit_dump_err}")
                if _audit_result.status == "ok":
                    _mrt._logger.info(f"[AUDIT] same-model audit issues={len(_audit_issues)}")
                else:
                    _mrt._metrics_set("audit.error", _audit_result.error)
                    _mrt._logger.warn(
                        f"[AUDIT] same-model audit {_audit_result.status}"
                        f"（区别于 0 issue，不阻断）: {_audit_result.error}"
                    )
        except Exception as _audit_err:
            _mrt._metrics_set("audit.status", "exception")
            _mrt._metrics_set("audit.error", str(_audit_err))
            _mrt._logger.warn(f"[AUDIT] same-model audit failed（不阻断）: {_audit_err}")

        # v6.35（08-15，P18 闭环）：GAP 通过后仍存在的高价值告警（开篇冲突/
        # 爆点密度/威胁源朝向/关键帧质量/内容密度等）→ 定向修复轮，只重写
        # 告警镜头（此前这些 WARN 纯打印落盘，无人修，带伤进 step02）。
        _adm_repair = (_mrt._action_budget_admission(
            "repair_rounds", _mrt._action_cost_sec("repair"))
            if _mrt.REPAIR_ROUNDS_ENABLED else {"allowed": False})
        if _mrt.REPAIR_ROUNDS_ENABLED and _adm_repair.get("allowed"):
            _mrt._timing_mark("pre_repair_rounds")
            with _mrt._timing_span("repair_sec", phase="repair"):
                script = _mrr._repair_shot_warnings(
                    script, novel_text,
                    bank=character_bank, objects_bank=scene_objects_bank,
                    model=_repair_model,
                    audit_issues=_audit_issues,
                )
            _mrt._timing_mark("repair_rounds")
        elif _mrt.REPAIR_ROUNDS_ENABLED:
            _mrt._timing_mark("repair_rounds", status="skipped_budget")
            _freeze_repair = _mfa._freeze_budget_exhausted(
                script, action="repair_rounds", admission=_adm_repair)
            _mrt._metrics_set("budget.frozen_candidate", _freeze_repair)
            _mrt._logger.warn("[BUDGET] 跳过定向修复轮（保留当前稿，告警仍会落 SAVE-WARN；"
                         "终局=%s）" % _freeze_repair.get("terminal"))
            _mrt._console("  [预算] 未给最终审计留下完整时间，跳过定向修复轮")

        # 后处理：注入全局配置 + 合规过滤 + 敏感词校验
        script = _mgn._post_process(script, plan=pre_extracted_outline)

        # 脚本已更新：**先算逐镜保留范围，不在提交前删任何媒体**（S12，2026-11-21）。
        # 旧实现此处就删除音频/vimax/stretched/成片：提交门一旦 BLOCK，正式稿仍是旧版，
        # 配套媒体却已被删，下游要付费重做。删除动作改到提交 `COMMITTED` 之后执行
        # （`_cleanup_stale_media_after_commit`）；BLOCK 时媒体原样保留。
        _preserve_shots: list[int] = []
        _changed_shots: list[int] = []
        _removed_shots: list[int] = []
        try:
            from shared.shot_diff import compute_shot_diff, should_preserve_artifacts
            _old_script = json.load(open(_mrt.SCRIPT_FILE, encoding="utf-8")) if _mrt.SCRIPT_FILE.exists() else None
            if _old_script and should_preserve_artifacts(_old_script, script):
                _diff = compute_shot_diff(_old_script, script)
                _preserve_shots = _diff.get("unchanged", [])
                _changed_shots = list(_diff.get("changed", []))
                _removed_shots = list(_diff.get("removed", []))
                _mrt._logger.info(
                    f"[PRESERVE] 逐镜对比放行：未变 {len(_preserve_shots)} 镜"
                    f"（保留旧产物），新增/改动 {len(_diff.get('added', [])) + len(_changed_shots)} 镜重新生成"
                )
        except Exception as _preserve_err:
            _mrt._logger.warn(f"[PRESERVE] 逐镜对比失败，提交成功后全量清理: {_preserve_err}")

        # ========================================================================
        # 钩子分镜生成（v6 沿用 + v6.39 调用顺序硬约束）
        # ========================================================================
        # 严格 3 步调用顺序（C4 修复 08-11 + v6.32 强化 08-12），禁止任何步骤乱序：
        #
        #   ┌─────────────────────────────────────────────────────────────┐
        #   │  ① 提取 forbidden_lines  ← 必须在主分镜 shots 落盘后做         │
        #   │     (剥说话人前缀的台词体列表，注入钩子 prompt 防重复穿帮)      │
        #   │                          ↓                                  │
        #   │  ② 调用 hook = gen_hook_script(forbidden_lines=...)          │
        #   │     (钩子 LLM 在 prompt 看到禁止清单，从源头不写重复台词)       │
        #   │                          ↓                                  │
        #   │  ③ 合并 + 去重 retry + 兜底清空                               │
        #   │     (挂载后比对台词，仍重复则重试 2 次；再重复则清空台词字段)     │
        #   └─────────────────────────────────────────────────────────────┘
        #
        # 关键 invariant（破坏任意一条会引发「钩子台词=主分镜台词」倒叙穿帮）：
        #   - 步骤① forbidden_lines 必须在 shots 落盘后才能采集（空列表=无效）
        #   - 步骤② gen_hook_script 调用时 forbidden_lines 必须非 None
        #   - 步骤③ _hook_dup_hits 比对时 shots 列表未变（避免 race）
        # ========================================================================
        _forbidden_lines: list[str] | None = None
        if _mrt.HOOK_ENABLED and _mfz._hook_max_sends() > 0:
            with _mrt._timing_span("hook_sec", phase="hook"):
                #: 钩子分类预算（初始 1 次 + 重复重试；上限 `_hook_max_sends()`）
                _hook_sends = 0
                # ===== ① 提取 forbidden_lines（assert 保护调用顺序）=====
                _shots_for_hook = script.get("shots", [])
                assert _shots_for_hook, (
                    "HOOK pipeline 顺序保护：步骤②前必须先生成主分镜 shots。"
                    "当前 script['shots'] 为空——主分镜 LLM 调用可能失败或被跳过。"
                )
                _forbidden_lines: list[str] = []
                for _s in _shots_for_hook:
                    _body = _mrg._speech_body(_s.get("narration_segment", ""))
                    if _body:
                        _forbidden_lines.append(_body)
                _mrt._logger.info(f"[INFO] 钩子禁止台词清单已就绪（{len(_forbidden_lines)} 条）")

                # ===== ② 调用 hook LLM（注入 forbidden_lines）=====
                _mrt._logger.info("\n[INFO] 开始生成钩子分镜...")
                hook = _mgn.gen_hook_script(
                    novel_text,
                    bank=character_bank,
                    objects_bank=scene_objects_bank,
                    forbidden_lines=_forbidden_lines,  # 必传参数，v6.32 强约束
                )
                _hook_sends += 1
                _mrt._timing_mark("hook_generation", ok=hook is not None)

                if hook:
                    # ===== ③ 合并 + 去重 retry + 兜底清空 =====
                    script["hook"] = hook
                    _mrt._logger.info(f"[OK] 钩子分镜已生成: {hook.get('narration_segment', '')[:30]}...")

                    # 闭包：引用外层 _shots_for_hook（步骤③ shots 列表不变 invariant）
                    def _hook_dup_hits() -> list:
                        """钩子台词与主分镜任一镜头台词重复的镜头 index 列表（空=无重复）."""
                        _hl = _mrg._speech_body(hook.get("narration_segment", ""))
                        _hits = []
                        if not _hl:
                            return _hits
                        for _s in _shots_for_hook:  # ← 闭包用 _shots_for_hook 而非 script.get，避免 race
                            _sb = _mrg._speech_body(_s.get("narration_segment", ""))
                            if _sb and (_hl == _sb or _hl in _sb or _sb in _hl):
                                _hits.append(_s.get("index", "?"))
                        return _hits

                    # C4 修复（08-11）+ v6.32 强化（08-12）：挂载后立即比对台词去重，
                    # 重复则自动重新生成钩子（换一句台词），最多再试 2 次；仍重复才 WARN
                    # 提示人工处理。钩子是「最精彩瞬间」的倒叙，与主分镜台词重复会直接
                    # 穿帮（观众刚在钩子听到、又在下个镜头原样听到）。
                    _dup_hits = _hook_dup_hits()
                    _regen_attempt = 0
                    while (_dup_hits and _regen_attempt < 2
                           and _hook_sends < _mfz._hook_max_sends()):
                        _regen_attempt += 1
                        _hook_line_prev = _mrg._speech_body(hook.get("narration_segment", ""))
                        _mrt._logger.warn(
                            f"[WARN] 钩子台词与主分镜镜头 {_dup_hits} 重复（C4 修复），"
                            f"自动重新生成钩子换台词（尝试 {_regen_attempt}/2）..."
                        )
                        _mrt._console(f"  [WARN] 钩子台词与主分镜镜头 {_dup_hits} 重复，重新生成钩子（{_regen_attempt}/2）...")
                        _dup_note = (
                            f"上一版钩子台词「{_hook_line_prev[:30]}」与主分镜镜头 {_dup_hits} 的台词重复"
                            f"（观众刚在钩子听到、又在正片听到，倒叙穿帮）。请严格换一句完全不同的台词：\n"
                            f"1. 优先选主分镜其它镜头未用过的对话（如角色丙的质问/密谋、角色甲的台词、管事丁的试探）；\n"
                            f"2. 若所有人物对话都与主分镜重复，则把 narration_segment 和 subtitle 设为空字符串\"\"，"
                            f"钩子改纯画面动作开场（袭击者破水而出、匕首出鞘的瞬间），靠视觉冲击不靠台词。"
                        )
                        _hook_retry = _mgn.gen_hook_script(
                            novel_text, bank=character_bank, objects_bank=scene_objects_bank,
                            forbidden_lines=_forbidden_lines, dup_note=_dup_note,
                        )
                        _hook_sends += 1
                        if not _hook_retry:
                            break  # 重生成失败，保留原钩子
                        hook = _hook_retry
                        script["hook"] = hook
                        _mrt._logger.info(f"[OK] 钩子分镜已重新生成: {hook.get('narration_segment', '')[:30]}...")
                        _dup_hits = _hook_dup_hits()
                    if _dup_hits:
                        # 确定性兜底（08-12）：重试仍重复则清空钩子台词，改纯画面开场——
                        # 钩子画面（刺客破水+匕首下刺）本身是强开场，宁可无台词也不倒叙穿帮。
                        hook["narration_segment"] = ""
                        hook["subtitle"] = ""
                        _mrt._logger.warn(
                            f"[WARN] 钩子台词与主分镜镜头 {_dup_hits} 重复且重生成仍未解决，"
                            f"已强制改为纯画面开场（narration_segment 清空）——无台词优于倒叙穿帮。"
                        )
                        _mrt._console(f"  [WARN] 钩子台词仍重复，已改为纯画面开场")
                    # v6.18：钩子在 parse_response 之后才挂载（_validate_script 已跑完），
                    # 必须补自动修复 + 校验，否则钩子 ff_desc 零校验零修复（多动作堆叠
                    # 直接落盘，导致首帧图画不出三个同时态动作）。
                    try:
                        from step01_script_gen.validation import post_fix_shot_prompts, validate_hook
                        post_fix_shot_prompts(script)  # 幂等：shots 已修复过，主要触发 hook 分支
                        validate_hook(script["hook"], script.get("characters", []))
                    except Exception as _hook_fix_err:
                        _mrt._logger.warn(f"[WARN] 钩子修复/校验异常（不阻断）: {_hook_fix_err}")

                    # ===== ④ 钩子后置校验轮（v6.70.1，09-13；09-14 抽出共享门）=====
                    # 结构性缺口：钩子生成时点在定向修复轮之后，checklist 的 LLM 修复轮
                    # 永远轮不到 hook——09-13 实测：修复轮 600s 超时保留原版 + 钩子原生
                    # 输出带无主刀尖直接落盘 → step02a QC 名单打架整镜烧穿。质量门抽为
                    # _ensure_hook_quality 共享：对两条正式输出来源（本次 run /
                    # BEST-GUARD 恢复的快照）同等生效。
                    try:
                        _mcm._ensure_hook_quality(
                            script, novel_text=novel_text, bank=character_bank,
                            objects_bank=scene_objects_bank,
                            forbidden_lines=_forbidden_lines,
                            producer_model=_producer_model)
                    except Exception as _e:
                        _mrt._logger.warn(f"[WARN] 钩子后置校验异常（不阻断）: {_e}")
                else:
                    _mrt._logger.info("[INFO] 跳过钩子分镜")

        # 提取角色（跨章节一致性）
        if _mrt.CHARACTER_EXTRACTION_ENABLED:
            _resolve_final_characters(
                script,
                novel_text,
                character_bank=character_bank,
                baseline_character_bank=_baseline_character_bank,
                pre_extracted_chars=pre_extracted_chars,
                char_extract_ctx=_char_extract_ctx,
                deadline_monotonic=_deadline_monotonic,
            )

        # 写入场景物体锚定（v6.6）：供下游 step02/validation 引用统一尺寸
        script["scene_objects"] = _build_scene_objects_map(scene_objects_bank)

        # v7: 场景/道具资产提取（依赖 script 的 shots[].scene/location/prompt，
        # 必须在脚本生成/收敛之后执行；缓存命中路径也调用同一函数）
        _pending_asset_banks = _mps._extract_assets_and_update_script(script) or {}
        _mrt._timing_mark("asset_extraction")

        # 计算时间轴（v5.0 运镜量化参数）
        _mrt._compute_timecodes(script)
        # 08-23 v6.41 P19 闭环：硬修复层必须在 _compute_timecodes 之后调用——
        # 此前 hard_fix 在 REPAIR 内部调用，但 line 1659 _compute_timecodes 会按
        # motion_desc 重算 duration_sec，覆盖 W6 时长拉伸的值。改为：每次落盘前
        # 跑一次 hard_fix_shot_prompts（含 W6 时长拉伸），保证最终值持久化。
        # v6.42：改用新 Constraint 框架（is_final_pass=True 让 RuntimeExtendConstraint 拉伸时长）
        # v6.83（09-20，二次审核发现 1 实施 #3）：三条路径统一走
        # `finalize_step01_script()` —— hard-fix（含阶段屏障）+ timeline 序列化 +
        # 最终时间不变量，顺序写在一处，任何入口都不能绕过。
        script, _finalize_errs = _mfz.finalize_step01_script(
            script, novel_text=novel_text, label="落盘前")
        # C5 修复（08-11）：fps 一致性校验（timeline 此时已存在）
        _mgn._check_fps_consistency(script)

        # 章节元信息（部名/章名，来自小说标题行「第一部 杀青州 第NNN章 章名」）
        script.update(_mrt.get_chapter_meta(_mrt.resolve_novel_file(), _mrt.NOVEL_CHAPTER))

        # 写入 hash
        # v6.83（二次审核发现 6）：**必须用非下划线键**。
        #
        # 落盘前会调 `_strip_runtime_fields()`，它递归删除所有下划线开头的键——
        # 写 `_source_hash` 等于写了个立刻被删的字段，`_prompt_changed()` 下次
        # 永远读到空值、永远返回 True：**每次运行 step01 都会重新调用模型**，
        # 「重跑 = 缓存重验」这条路径从未生效过（chapter 001 实测
        # `_source_hash=None`）。缓存/version 迁移测试也因此失去意义。
        # 读侧仍兼容旧文件里的 `_source_hash`（见 hash_cache._prompt_changed）。
        script["source_hash"] = _mrt._hash_source(
            str(Path(__file__).parent / "prompts.py"), novel_source_text, _mrt.NOVEL_CHAPTER,
            objects_bank_data, rule_version=_script_rule_version,
        )

        # v6.50（08-29）：保存前重算 shot_count——timecode pre-pass 拆镜发生在
        # parse 期校正之后，元数据会落后实际镜头数（15:12 run 16 vs 20 实测）
        script["shot_count"] = len(script.get("shots", []))

        # v6.70.1（09-14）：BEST-GUARD 可能选中历史快照——v6.103 起它**只选候选**，
        # 不再落盘、不再 finalize、不再跑钩子门；被选中的快照与本次终稿走**同一条**
        # 公共提交管线（hook QC → finalize → revision → quality → final audit）。
        script, _bg_meta, _require_world_state = _run_final_gates_and_best_guard(
            script, novel_text, pre_extracted_outline=pre_extracted_outline
        )
        return _commit_and_finalize_main_output(
            script,
            novel_text,
            pre_extracted_outline=pre_extracted_outline,
            character_bank=character_bank,
            scene_objects_bank=scene_objects_bank,
            scene_assets_bank=_pending_asset_banks.get("scene_assets_bank"),
            prop_assets_bank=_pending_asset_banks.get("prop_assets_bank"),
            forbidden_lines=_forbidden_lines,
            producer_model=_producer_model,
            repair_model=_repair_model,
            bg_meta=_bg_meta,
            require_world_state=_require_world_state,
            consumed_prior_handoff_revision=_consumed_prior_handoff_revision,
            preserve_shots=_preserve_shots,
            changed_shots=_changed_shots,
            removed_shots=_removed_shots,
        )
    finally:
        sys.stdout = _mrt._REAL_STDOUT
        _mrt._logger.console_silent = False
        _mrt._release_step01_lock()
        # **终局判定单点**（2026-10-02 复核）：`finally` 里 `sys.exc_info()` 非空 ⇒ 本轮
        # 是带着异常退出的（含 `PlanInfeasibleError` 这类"计划层停下"）⇒ metrics/timing
        # 如实写 failed + 码；旧实现无论怎么死都写 `_total status=ok`。
        _exc = sys.exc_info()[0]
        if _exc is not None:
            _mrt._run_finish("failed", getattr(_exc, "__name__", str(_exc)))
        _mrt._timing_dump(_mrt._runtime_path("step01_timing.json"))  # v6.70.3: 阶段耗时指标落盘
        _mrt._metrics_dump(_mrt._runtime_path("step01_metrics.json"))  # 调用/修复/时长结构化指标


def _commit_exit_code(summary: dict) -> int:
    return 0 if summary.get("status") == "COMMITTED" else 1

def _run_pre_extraction_and_subplan(
    novel_text: str,
    *,
    character_bank,
    scene_objects_bank,
    preset_outline,
    ep_idx_now,
    cli_mode: str,
    deadline_monotonic: float,
):
    """Run 3-way concurrent pre-extraction and optional dynamic episode split."""
    pre_extracted_outline = None
    pre_extracted_chars = None
    outline_result, consumed_prior_handoff_revision = None, ""
    char_extract_ctx: dict = {
        "prior_handoff_facts": None,
        "prior_dead_characters": set(),
        "timed_out": False,
    }
    run_outline_extract = _mrt.OUTLINE_ENABLED and (preset_outline is None)
    if _mrt.CHARACTER_EXTRACTION_ENABLED or _mrt.SCENE_OBJECT_EXTRACTION_ENABLED or run_outline_extract:
        _mrt._logger.info("[INFO] 并发预提取 角色/场景物体/大纲（3 路并发）...")
        from step01_script_gen.concurrent_extract import extract_all_concurrent
        from shared.config import SCRIPT_CANDIDATE_MODELS as _pre_models
        _pre_model = _pre_models[0] if len(_pre_models) == 1 else None
        pre_results = extract_all_concurrent(
            novel_text,
            character_bank,
            scene_objects_bank,
            enable_characters=_mrt.CHARACTER_EXTRACTION_ENABLED,
            enable_scene_objects=_mrt.SCENE_OBJECT_EXTRACTION_ENABLED,
            enable_outline=run_outline_extract,
            model=_pre_model,
            outline_cache_path=_mrt.CHAPTER_DIR / "chapter_outline.cache.json",
            outline_deadline_monotonic=deadline_monotonic,
            log_func=_mrt._logger.info,
            chapter_num=_mrt.NOVEL_CHAPTER,
        )
        _mrt._record_pre_extract_timing(pre_results)
        consumed_prior_handoff_revision = str(pre_results.get("prior_handoff_revision") or "")
        char_extract_ctx = {
            "prior_handoff_facts": pre_results.get("prior_handoff_facts"),
            "prior_dead_characters": set(pre_results.get("prior_dead_characters") or ()),
            "timed_out": bool(pre_results.get("characters_timed_out")),
        }
        chars = pre_results.get("characters")
        if chars is None:
            _mrt._logger.warn("[WARN] 角色预提取未产出（不写库；既有角色库原样保留）")
        else:
            pre_extracted_chars = _apply_extracted_characters_to_bank(
                chars,
                character_bank,
                _mrt.NOVEL_CHAPTER,
                prior_dead_characters=set(pre_results.get("prior_dead_characters") or ()),
                logger=_mrt._logger,
            )
            _mrt._logger.info(
                f"[INFO] 预提取到 {len(chars)} 个角色特征（已写入运行级内存候选角色库，待提交采纳后落盘）"
            )
        objs = pre_results.get("scene_objects")
        if objs is None:
            _mrt._logger.warn("[WARN] 场景物体预提取未产出（不写库；既有物体库原样保留）")
        else:
            for o in objs:
                scene_objects_bank.register_object(o, _mrt.NOVEL_CHAPTER)
            from shared import call_ledger as _cl
            # 预提取只准备运行级内存候选（别名合并/统计/来源登记与旧 save 同口径），
            # 不触碰全局 objects_bank；只有 COMMITTED 发布事务才持久化。
            _ok = scene_objects_bank.prepare_in_memory(
                run_id=_mrt._step01_run_id(),
                call_ids=_cl.call_ids_for(schema="scene_objects"))
            if _ok:
                _mrt._logger.info(
                    f"[INFO] 预提取到 {len(objs)} 个场景物体（已写入运行级内存候选物体库，待提交采纳后落盘）")
            else:
                _mrt._logger.warn("[WARN] 场景物体候选库准备失败（盘上原样保留）")
        outline_result = pre_results.get("outline")
        if isinstance(outline_result, dict) and outline_result.get("executable"):
            pre_extracted_outline = outline_result.get("plan")

    if preset_outline is not None:
        pre_extracted_outline = preset_outline
        outline_result = {
            "executable": True,
            "source": "episode_split",
            "plan": pre_extracted_outline,
            "acceptance": {"problems": [], "codes": [], "residual_class": "none", "verdict": "ok"},
            "revision": {"stop_reason": "ok", "problems": [], "residual_class": "none", "calls": 0, "rounds": 0},
            "failure": None,
            "cache": {"hit": True},
        }
        if not consumed_prior_handoff_revision:
            from step01_script_gen.chapter_handoff import load_prior_handoff as _lph_sub
            try:
                _ph_sub = _lph_sub(_mrt.CHAPTER_DIR)
            except Exception:  # noqa: BLE001
                _ph_sub = {}
            if isinstance(_ph_sub, dict) and isinstance(_ph_sub.get("handoff"), dict):
                consumed_prior_handoff_revision = str(
                    _ph_sub["handoff"].get("script_revision") or "").strip()

    from shared.config import episode_split_enabled as _episode_split_enabled
    if ep_idx_now is None and _episode_split_enabled() and pre_extracted_outline is not None:
        from shared.paths import episode_plan_file as _episode_plan_file
        from step01_script_gen.episode_split import (
            dispatch_split_episodes as _dispatch_split_episodes,
            plan_episodes as _plan_episodes,
            write_episode_plan as _write_episode_plan,
        )
        _ep_plan = _plan_episodes(novel_text, pre_extracted_outline)
        _ep_plan_path = _episode_plan_file(_mrt.NOVEL_CHAPTER, _mrt.BOOK_INDEX)
        _write_episode_plan(_ep_plan_path, _ep_plan)
        _mrt._logger.info(
            "[EPISODE-SPLIT] 分集方案: N=%d, total_est=%.1fs, reason=%s → %s"
            % (_ep_plan["episode_count"], _ep_plan["total_est_sec"],
               _ep_plan["split_reason"], _ep_plan_path)
        )
        if int(_ep_plan["episode_count"]) > 1:
            _dispatch_split_episodes(
                _ep_plan, pre_extracted_outline, novel_text,
                ep_plan_path=_ep_plan_path,
                chapter=_mrt.NOVEL_CHAPTER,
                book=_mrt.BOOK_INDEX,
                novel_file=_mrt.resolve_novel_file(),
                python_exe=sys.executable,
                presentation_mode=cli_mode,
                console_func=_mrt._console,
                timing_mark_func=_mrt._timing_mark,
            )
            return 0, pre_extracted_chars, pre_extracted_outline, outline_result, consumed_prior_handoff_revision, char_extract_ctx
        from step01_script_gen.outline import plan_acceptance_problems as _plan_acc
        _single_probs = list(_plan_acc(pre_extracted_outline, novel_text) or [])
        if _single_probs:
            outline_result = dict(outline_result or {})
            outline_result["executable"] = False
            outline_result["failure"] = {
                "code": "outline_invalid",
                "detail": "单集路径未通过常规单集预算校验: %s"
                          % "；".join(str(x.get("reason") or x.get("code"))
                                    for x in _single_probs[:3]),
                "source": "single_episode_check",
            }
            pre_extracted_outline = None

    return None, pre_extracted_chars, pre_extracted_outline, outline_result, consumed_prior_handoff_revision, char_extract_ctx


def _resolve_final_characters(
    script: dict,
    novel_text: str,
    *,
    character_bank,
    baseline_character_bank,
    pre_extracted_chars,
    char_extract_ctx: dict,
    deadline_monotonic: float | None,
) -> None:
    """Resolve final script characters from pre-extraction or at most one bounded fallback call."""
    import inspect as _inspect
    import time as _time
    from shared.call_ledger import call_phase as _call_phase
    from step01_script_gen.character_identity import reconcile_candidate_characters_with_bank

    if pre_extracted_chars is not None:
        chars = pre_extracted_chars
        _mrt._logger.info(f"[INFO] 复用预提取的 {len(chars)} 个角色")
    elif char_extract_ctx.get("timed_out"):
        _mrt._logger.warn("[WARN] 角色预提取仍在超时后台执行，跳过重复补提并回退既有角色")
        chars = script.get("characters", []) or []
    elif deadline_monotonic is not None and _time.monotonic() >= deadline_monotonic:
        _mrt._logger.warn("[WARN] 规划/提取预算已耗尽，跳过角色补提并回退既有角色")
        chars = script.get("characters", []) or []
    else:
        _mrt._logger.info("[INFO] 提取角色信息...")
        raw_chars = None
        _extract_failed = False
        try:
            _prior_facts = char_extract_ctx.get("prior_handoff_facts")
            _sig = _inspect.signature(_mrt.extract_characters)
            _kw = {}
            if "prior_handoff" in _sig.parameters:
                _kw["prior_handoff"] = _prior_facts
            if "deadline_monotonic" in _sig.parameters:
                _kw["deadline_monotonic"] = deadline_monotonic
            with _call_phase("characters"):
                raw_chars = _mrt.extract_characters(novel_text, character_bank, **_kw)
        except Exception as _char_err:
            _extract_failed = True
            _mrt._logger.warn(f"[WARN] 角色提取失败（不阻断）: {_char_err}，回退使用脚本内已有 characters")
        if raw_chars is None:
            if not _extract_failed:
                _mrt._logger.warn("[WARN] 角色提取未产出（调用/解析失败）——回退使用脚本内已有 characters")
            chars = script.get("characters", []) or []
        else:
            chars = _apply_extracted_characters_to_bank(
                raw_chars,
                character_bank,
                _mrt.NOVEL_CHAPTER,
                prior_dead_characters=set(char_extract_ctx.get("prior_dead_characters") or ()),
                logger=_mrt._logger,
            )

    script["characters"], _ = reconcile_candidate_characters_with_bank(
        script,
        chars,
        character_bank,
        chapter_num=int(getattr(_mrt, "NOVEL_CHAPTER", 1) or 1),
        baseline_bank=baseline_character_bank,
        logger=_mrt._logger,
    )
    _mrt._logger.info(f"[INFO] 已提取 {len(chars)} 个角色")


def _compute_script_cache_state(
    novel_source_text: str,
    *,
    scene_objects_bank,
    preset_subplan_digest: str,
):
    """Compute script cache identity and whether prompt/source/config changed."""
    objects_bank_data = json.dumps(
        scene_objects_bank._data, ensure_ascii=False, sort_keys=True
    )
    from step01_script_gen.lightweight_plan import plan_mode_setting as _plan_mode
    _pm_now = _plan_mode()
    from shared.config import duration_band as _db, voice_allocation_limits as _vl
    _config_identity = {"duration": _db(), "voice": _vl()}
    if preset_subplan_digest:
        _config_identity["episode_subplan_digest"] = preset_subplan_digest
    _script_rule_version = "%s|plan_mode=%s|config=%s" % (
        _mrt.RULE_VERSION, _pm_now,
        json.dumps(_config_identity, ensure_ascii=False, sort_keys=True))
    prompt_changed = _mrt._prompt_changed(
        Path(__file__).parent / "prompts.py", _mrt.SCRIPT_FILE, novel_source_text, _mrt.NOVEL_CHAPTER,
        objects_bank_data, rule_version=_script_rule_version,
    )
    return objects_bank_data, _script_rule_version, prompt_changed


def _commit_cached_script(
    novel_text: str,
    *,
    character_bank,
    scene_objects_bank,
    pre_extracted_outline,
    consumed_prior_handoff_revision: str,
) -> int:
    """Commit cached script through the shared submission pipeline and report summary."""

    _mrt._logger.info(f"[CACHE] 脚本已缓存: {_mrt.SCRIPT_FILE}")
    with open(_mrt.SCRIPT_FILE, "r", encoding="utf-8") as f:
        script = json.load(f)
    if not _mrt.HOOK_ENABLED:
        script.pop("hook", None)
    if not script.get("chapter_title"):
        script.update(_mrt.get_chapter_meta(_mrt.resolve_novel_file(), _mrt.NOVEL_CHAPTER))
    _mrt._compute_timecodes(script)
    _pending_asset_banks = _mps._extract_assets_and_update_script(script) or {}
    _mgn._check_fps_consistency(script)
    _cached_forbidden: list = []
    for _cs in script.get("shots") or []:
        _cb = _mrg._speech_body(_cs.get("narration_segment", ""))
        if _cb:
            _cached_forbidden.append(_cb)
    if pre_extracted_outline:
        script["chapter_outline"] = pre_extracted_outline
    script, _commit_summary = _mcm._commit_step01_outputs(
        script, novel_text,
        plan=script.get("chapter_outline") or {},
        hook_ctx={"bank": character_bank,
                  "objects_bank": scene_objects_bank,
                  "scene_assets_bank": _pending_asset_banks.get("scene_assets_bank"),
                  "prop_assets_bank": _pending_asset_banks.get("prop_assets_bank"),
                  "forbidden_lines": _cached_forbidden,
                  "producer_model": None},
        audit_model=_mrg._candidate_model_for_audit(),
        label="缓存命中提交", bind_identity=True, prior_handoff_revision=consumed_prior_handoff_revision)
    _mrt._project_commit_outcome(_commit_summary)
    _mrt._timing_mark("commit", status=_commit_summary.get("status"))
    _mps._snapshot_run_artifacts(script)
    _mrt._logger.info("时间轴已重新计算")
    sys.stdout = _mrt._REAL_STDOUT
    _mrt._logger.console_silent = False
    shots = script.get("shots", [])
    _mrt._console("")
    _mrt._console("=" * 56)
    _mrt._console("  [步骤1] 分镜脚本摘要（缓存命中，未重新生成）"
             if _commit_summary.get("status") == "COMMITTED"
             else "  [步骤1] ✗ BLOCK —— 正式产物未更新（缓存命中路径）")
    _mrt._console("=" * 56)
    if _commit_summary.get("status") != "COMMITTED":
        _mrt._console(f"  [BLOCK] {_commit_summary.get('detail')}")
    _mrt._console(f"  输出: {_mrt.SCRIPT_FILE}")
    _mrt._console(f"  镜头数: {len(shots)}" + ("  + 钩子" if script.get("hook") else ""))
    _mrt._console(f"  总时长: {script.get('total_duration', 0):.1f}s")
    _sa = script.get("scene_assets", {})
    _pa = script.get("prop_assets", {})
    if _sa or _pa:
        _mrt._console(f"  资产: 场景{len(_sa)} / 道具{len(_pa)}")
    _mrt._console("=" * 56)
    return _commit_exit_code(_commit_summary)


def _select_initial_candidate(
    novel_text: str,
    *,
    character_bank,
    scene_objects_bank,
    pre_extracted_outline,
    outline_result,
    deadline_monotonic: float,
):
    """Validate outline availability, generate candidate pool, and select top candidate."""
    _mgn._stop_if_outline_unavailable(outline_result, novel_text, deadline_monotonic)

    _contract = _mrt.render_execution_contract(pre_extracted_outline)
    _mrt._logger.info("[INFO] 生成执行契约 %d 字符（选用台词 %d 句）"
                 % (len(_contract),
                    len((pre_extracted_outline or {}).get("dialogue_lines") or [])))
    _candidates = _mgn._generate_script_candidates(
        novel_text, character_bank, scene_objects_bank, pre_extracted_outline,
        deadline_monotonic=deadline_monotonic,
    )
    _mrt._timing_mark("candidate_generation",
                 n_candidates=len(_candidates),
                 best_score=_candidates[0][0]["total"] if _candidates else None)

    _candidates.sort(key=_msc._candidate_sort_key)
    _best_score, script = _candidates[0]
    _producer_model = _best_score.get("_model")
    _mrt._logger.warn(f"[DEBUG-RELAY] _best_score keys={list(_best_score.keys())[:5]}, _producer_model={_producer_model!r}")
    if _mrt.SCRIPT_CANDIDATE_TOPK > 1:
        _mrt._logger.info(
            f"[CANDIDATE] 多路径择优完成：{len(_candidates)} 个候选 → "
            f"最优分 {_best_score['total']}（{_best_score['detail']}）"
        )
        _mrt._console(
            f"  [择优] {len(_candidates)} 个候选 → 最优 {_best_score['total']}分 "
            f"（{_best_score['detail']}）"
        )
        import copy as _cp
        try:
            from shared.json_io import atomic_dump_json as _adj
            _cand_dir = _mrt.CHAPTER_DIR / "candidates"
            _cand_dir.mkdir(parents=True, exist_ok=True)
            for _ci, (_cs, _cscript) in enumerate(_candidates):
                _cpath = _cand_dir / f"candidate_{_ci+1}_score{int(_cs['total'])}.json"
                _adj(_cpath, _msc._strip_runtime_fields(_cp.deepcopy(_cscript)),
                     ensure_ascii=False, indent=2)
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step01_script_gen/main.py:main", _degrade_exc)
    return script, _producer_model, _contract


def _run_final_gates_and_best_guard(script: dict, novel_text: str, *, pre_extracted_outline):
    """Run final contract/dialogue/speech gates and cross-run BEST-GUARD selection."""
    if not _mrt.HOOK_ENABLED:
        script.pop("hook", None)
    from step01_script_gen.plan_feasibility import (DialogueGateError,
                                                    DialogueIncompleteError,
                                                    EventContractBrokenError,
                                                    check_event_contract,
                                                    check_script_dialogue_integrity,
                                                    dump_dialogue_incomplete,
                                                    plan_dialogue_lines)
    try:
        _ct_ok, _ct_viol, _ = check_event_contract(
            script, pre_extracted_outline, require_declaration=True)
    except Exception as _e:
        _ct_ok = False
        _ct_viol = [{"code": "gate_error", "shot": "", "detail": str(_e)}]
        _mrt._logger.error(f"[CANDIDATE] 事件履约契约门异常（终稿层，fail-closed）：{_e}")
    if not _ct_ok:
        _mrt._logger.error(
            "[CANDIDATE] event contract failed（终稿层，拆分/finalize 后）："
            + "；".join("%s@%s %s" % (v.get("code"), v.get("shot") or "-",
                                      str(v.get("detail"))[:60])
                        for v in _ct_viol[:3]))
        raise EventContractBrokenError(_ct_viol)
    try:
        _dlg_ok, _dlg_broken = check_script_dialogue_integrity(script, pre_extracted_outline)
    except Exception as _e:
        _dlg_ok = False
        _dlg_broken = [{"line": "", "reason": "gate_error: %s" % _e}]
        _mrt._logger.error(f"[CANDIDATE] 台词门异常（终稿层，fail-closed BLOCK）：{_e}")
    if not _dlg_ok:
        _dlg_total = len(plan_dialogue_lines(pre_extracted_outline))
        dump_dialogue_incomplete(_mrt.CHAPTER_DIR, [_dlg_broken], total_lines=_dlg_total,
                                 layer="终稿层", plan=pre_extracted_outline)
        _dlg_gate_err = str(_dlg_broken[0].get("reason") or "").startswith("gate_error")
        _mrt._logger.error(
            "[CANDIDATE] dialogue integrity failed（终稿台词完整性门，拆分/finalize 后）："
            + "；".join("%s（%s）" % (b.get("line", "")[:40], b.get("reason"))
                        for b in _dlg_broken[:3]))
        if _dlg_gate_err:
            raise DialogueGateError(
                "终稿台词完整性硬门自身异常（fail-closed 不放行）：%s"
                % str(_dlg_broken[0].get("reason") or "")[:200],
                broken_batches=[_dlg_broken])
        raise DialogueIncompleteError(
            "终稿台词完整性硬门：%d/%d 句破损（示例：%s…［%s］）——"
            "碎片大概率由定向拆分产生，破损稿不进入选稿/提交门"
            % (len(_dlg_broken), _dlg_total,
               str(_dlg_broken[0].get("line") or "")[:40],
               _dlg_broken[0].get("reason")),
            broken_batches=[_dlg_broken])
    _normalize_speech_text_spans(script, pre_extracted_outline)
    _mps._fill_missing_narration_windows(script, pre_extracted_outline)
    _speech_gate(script, pre_extracted_outline, _mrt.CHAPTER_DIR,
                 allow_candidate_repair=True)
    from step01_script_gen.constraints.world_state import (
        blocking_generated_world_state_findings, requires_generated_world_state,
    )
    _require_world_state = requires_generated_world_state(script)
    _bg_selected, _bg_meta = _mbg._cross_run_best_guard(script, novel_text,
                                                   plan=pre_extracted_outline)
    if (_bg_selected is not None and _require_world_state
            and blocking_generated_world_state_findings(_bg_selected)):
        _bg_selected = None
        _bg_meta = {"selected": False, "reason": "historical_world_state_incomplete"}
    if _bg_selected is not None:
        script = _bg_selected
    if pre_extracted_outline:
        script["chapter_outline"] = pre_extracted_outline
    _mrt._metrics_update("best_guard", {
        "selected": bool(_bg_meta.get("selected")),
        "reason": _bg_meta.get("reason"),
        "new_score": _bg_meta.get("new_score"),
        "best_score": _bg_meta.get("best_score"),
        "prefilter_rejected": list(
            _bg_meta.get("prefilter_rejected_snapshots") or []),
    })
    return script, _bg_meta, _require_world_state


def _commit_and_finalize_main_output(
    script: dict,
    novel_text: str,
    *,
    pre_extracted_outline,
    character_bank,
    scene_objects_bank,
    scene_assets_bank=None,
    prop_assets_bank=None,
    forbidden_lines,
    producer_model,
    repair_model,
    bg_meta: dict,
    require_world_state: bool,
    consumed_prior_handoff_revision: str,
    preserve_shots,
    changed_shots,
    removed_shots,
) -> int:
    """Commit final script through _commit_step01_outputs, run post-commit cleanup, and report."""
    from shared import call_ledger as _cl
    script, _commit_summary = _mcm._commit_step01_outputs(
        script, novel_text,
        plan=script.get("chapter_outline") or pre_extracted_outline,
        hook_ctx={"bank": character_bank,
                  "best_guard_selected": bool(bg_meta.get("selected")),
                  "character_call_ids": _cl.call_ids_for(schema="characters"),
                  "objects_bank": scene_objects_bank,
                  "scene_assets_bank": scene_assets_bank,
                  "prop_assets_bank": prop_assets_bank,
                  "forbidden_lines": forbidden_lines,
                  "producer_model": producer_model},
        audit_model=repair_model or producer_model,
        label="落盘前提交",
        source_revision=str(bg_meta.get("selected_revision") or ""),
        source_aliases=dict(bg_meta.get("selected_revision_aliases") or {}),
        bind_identity=True, prior_handoff_revision=consumed_prior_handoff_revision,
        require_world_state=require_world_state)
    _mrt._project_commit_outcome(_commit_summary)
    _mgn._check_fps_consistency(script)
    if _commit_summary.get("status") == "COMMITTED":
        _mps._snapshot_run_artifacts(script)
    _cleanup_stale_media_after_commit(
        _commit_summary.get("status"),
        preserve_shots=preserve_shots,
        changed_shots=changed_shots,
        removed_shots=removed_shots)
    _mrt._timing_mark("commit", status=_commit_summary.get("status"))

    try:
        _final_hook_issues = _msc._collect_hook_issues(script) if script.get("hook") else []
        _final_hard = _msc._collect_repair_warnings(script, novel_text)
        _n_hard_shots = len([k for k in (_final_hard.get("shots") or {})
                             if k not in ("_has_hard",)])
        if _final_hard.get("_has_hard") or _final_hook_issues:
            _mrt._logger.warn(
                f"[SAVE-WARN] ⚠️ 落盘脚本仍带未解决 issue：{_n_hard_shots} 镜 + "
                f"钩子 {len(_final_hook_issues)} 条——修复轮可能超时保留原版，"
                f"请过目 step01 日志再进 step02a")
            _mrt._console(f"  ⚠️ 落盘前仍有未解决 issue（{_n_hard_shots} 镜 / 钩子 "
                     f"{len(_final_hook_issues)} 条），详见日志")
    except Exception as _e:
        _mrt._logger.warn(f"[WARN] 落盘前 issue 汇总异常（不阻断）: {_e}")

    _quality = _commit_summary.get("quality") or {}
    _shot_total = sum(float(s.get("duration_sec") or 0) for s in script.get("shots", []))
    _hook_total = float((script.get("hook") or {}).get("duration_sec") or 0)
    _mrt._metrics_update("duration", {
        "duration_band": _mrt.duration_band(),
        "shots_total_sec": round(_shot_total, 3),
        "hook_sec": round(_hook_total, 3),
        "total_sec": round(_shot_total + _hook_total, 3),
        "budget_status": (
            "PASS" if _mrt.DURATION_MIN_SEC - 0.01 <= _shot_total <= _mrt.DURATION_MAX_SEC + 0.01 else "BLOCK"
        ),
    })
    _mrt._metrics_update("quality", {
        "status": _quality.get("status"),
        "hard_count": _quality.get("hard_count", 0),
        "visual_risk_count": _quality.get("visual_risk_count", 0),
        "advisory_count": _quality.get("advisory_count", 0),
        "video_advisory_count": _quality.get("video_advisory_count", 0),
        "blocking_categories": _quality.get("blocking_categories", []),
        "rule_version": _quality.get("rule_version"),
    })
    if not _quality or _quality.get("status") is None:
        _mrt._logger.warn(
            "[QUALITY-GATE] 未产出质量报告（提交提前中止 / 审计未完成）——"
            "本次没有可用的质量判定，不得据此认为无阻塞项"
        )
    elif _quality.get("blocking"):
        _mrt._logger.warn(
            f"[QUALITY-GATE] BLOCK: hard={_quality.get('hard_count', 0)}, "
            f"visual={_quality.get('visual_risk_count', 0)}; "
            f"categories={_quality.get('blocking_categories', [])}"
        )
        _mrt._console("  [QUALITY-GATE] BLOCK: 仍有生图阻塞告警，见 step01_quality.json")
    else:
        _mrt._logger.info("[QUALITY-GATE] PASS: 无 HARD / VisualRisk 阻塞项")
    _print_step01_final_summary(script, _commit_summary)

    sys.stdout = _mrt._REAL_STDOUT
    _mrt._logger.console_silent = False
    return _commit_exit_code(_commit_summary)




if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback
        tb = traceback.format_exc()
        # 完整 traceback 写入 step01.log（verbose 仅文件，不依赖 stderr）
        for line in tb.splitlines():
            _mrt._logger.verbose(line)
        # 恢复真实 stdout，控制台显示一行错误摘要
        sys.stdout = _mrt._REAL_STDOUT
        _mrt._logger.console_silent = False
        _mrt._logger.error(f"[FATAL] {_fatal_summary(sys.exc_info()[1], tb)}")
        sys.exit(1)


def run_final_semantic_audit(script, novel_text, plan, **kwargs):
    """台账增量与工具入口复用的终审入口（orchestrator 仅允许在本模块导入）。"""
    from step01_script_gen.orchestrator.final_audit import _run_final_semantic_audit
    return _run_final_semantic_audit(script, novel_text, plan, **kwargs)

"""step03_tts_audio - TTS audio generation entry point"""
import json
import sys
from pathlib import Path
import os

# Ensure imports resolve from project root
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

# 运行范围（--chapter / --book / --book-name）与**候选参数**（--candidate-root /
# --video-candidates / --plan-only）必须在下面的 env 读取之前生效：
# CHAPTER_DIR / SCRIPT_FILE / AUDIO_OUTPUT_DIR 与 tts.config 的 OUTPUT_PATH 都是
# import 时求值，main() 里再设 env 已经晚了（会静默用错章）。
# 守卫与参数定义见 shared/run_scope.bootstrap 与 step03_tts_audio/cli.py 的文档。
_options = None
if __name__ == "__main__":
    from step03_tts_audio.cli import bootstrap as _bootstrap_scope
    _options = _bootstrap_scope("step03 TTS 语音生成")

from dotenv import load_dotenv
load_dotenv(_PROJECT_ROOT / ".env.content")
load_dotenv(_PROJECT_ROOT / ".env.keys")


# Configuration
CHAPTER_INDEX = int(os.getenv("NOVEL_CHAPTER", "1"))
BOOK_INDEX = int(os.getenv("BOOK_INDEX", "1"))

# 输出目录（统一路径来源: shared/paths.py）
from shared.paths import (audio_dir, audio_file, chapter_dir, narration_audio_file,
                          script_file)
CHAPTER_DIR = chapter_dir()
SCRIPT_FILE = script_file()
AUDIO_OUTPUT_DIR = audio_dir()

from step03_tts_audio.cli import (ENV_ATTEMPT_ID, StageOptions,
                                  attempt_id_from_env, candidate_root_from_env,
                                  plan_only_from_env, new_attempt_id)


def _plan_for_script(script: dict, *, scope: dict | None = None,
                     script_revision: str = "") -> dict:
    """优先用稿件内计划，其次从正式章节目录读取**已绑定身份**的计划缓存（S44/S48）."""
    from shared.plan_cache import load_script_plan
    return load_script_plan(
        CHAPTER_DIR, script, scope=scope or {}, script_revision=script_revision)


class _LogContext:
    """给 `shared.paths.execution_log_file` 的最小上下文（它只读 log_dir/attempt_dir）."""

    def __init__(self, log_dir):
        self.log_dir = Path(log_dir)


def _candidate_log_dir():
    """候选模式的日志目录（attempt 内）——**不写生产 step03.log**（§T4）."""
    from shared.enhancement_io import ATTEMPTS_DIRNAME
    root = candidate_root_from_env()
    if not root:
        return None
    aid = os.getenv(ENV_ATTEMPT_ID, "").strip() or "unassigned"
    return Path(root) / ATTEMPTS_DIRNAME / aid / "logs"


def _log_file() -> Path:
    """执行日志单源：有候选上下文 ⇒ attempt 内；否则原生产日志合同."""
    from shared.paths import execution_log_file
    ctx = _candidate_log_dir()
    return execution_log_file("step03", _LogContext(ctx) if ctx else None)


# 模块级日志
from shared.tee_logger import get_logger
_logger = get_logger(_log_file(), console_level="INFO")

# Submodule imports
from step03_tts_audio.shot_tts import (build_speech_units, current_scope,
                                       gen_all_shot_tts, gen_narration_tts,
                                       load_script as load_script_module,
                                       script_revision_of)
from tts.config import config as tts_config
from tts.voice_registry import get_registry
from shared.media_inputs import (MediaInputError, load_candidate_clips,
                                 probe_actual_audio, resolve_clip_input)


def _resolve_clip_inputs(hook, shots, scope, clips_ctx) -> list:
    """逐镜素材解析（唯一 resolver；hook 就是 idx=0，不再有旧特殊路径）."""
    indexes = ([0] if hook else []) + [s.get("index", 0) for s in shots]
    out = []
    for idx in indexes:
        try:
            out.append(resolve_clip_input(idx, scope, None, clips_ctx, must_exist=False))
        except MediaInputError as exc:
            raise MediaInputError(
                exc.code,
                "第 %s 镜素材解析失败（候选 manifest 里没登记就显式失败，不回退正式目录）: %s"
                % (idx, exc.message),
                field_path=exc.field_path, idx=idx, path=exc.path,
                candidates=exc.candidates) from exc
    return out


def _audio_context(script: dict, *, scope: dict, revision: str,
                   actual_audio_present: bool, only_indices=None):
    """解析一次有效计划，供策略、生成、缺轨检查共用（S44/P1）."""
    from shared.audio_policy import (require_narration_contract,
                                     resolve_audio_policy)
    from step03_tts_audio.shot_tts import narration_subset_entries
    plan = _plan_for_script(script, scope=scope, script_revision=revision)
    contract = require_narration_contract(plan)
    entries = [{"index": i, **e} for i, e in narration_subset_entries(
        plan, script.get("shots") or [], only_indices)]
    policy = resolve_audio_policy(actual_audio_present=actual_audio_present,
                                  narration_present=bool(entries))
    return plan, contract, entries, policy


def _candidate_attempt_dir(candidate_root, attempt_id: Path | str) -> Path:
    from shared.enhancement_io import ATTEMPTS_DIRNAME
    return Path(candidate_root) / ATTEMPTS_DIRNAME / str(attempt_id)


def _run_candidate(*, candidate_root, attempt_id, experiment_id, scope, revision,
                   source, clips_ctx, script, provider=None, plan_only=False) -> list:
    """候选运行：attempt 事务内合成全部声音单元并发布 manifest + accepted 指针."""
    from shared import enhancement_io as eio
    from tts.synthesis_job import (TtsCandidateContext, freeze_and_record,
                                   publish_attempt, synthesize_units)

    attempt = _candidate_attempt_dir(candidate_root, attempt_id)
    for name in (eio.MANIFEST_FILENAME, eio.EVENTS_FILENAME):
        if (attempt / name).exists():
            raise RuntimeError(
                "候选 attempt %s 已存在（%s）——拒绝覆盖既有 attempt；"
                "换 --attempt-id 或另给 --candidate-root" % (attempt_id, name))

    # 声音单元的 provider **必须**与真正拿去合成的 provider 一致：否则能力事实
    # （speaker 白名单/单次上限/是否支持 instruction）会取错一家，
    # 规划与实际请求分叉。
    from tts.service import provider_capabilities as _caps_of
    provider_name = (str(getattr(provider, "PROVIDER_NAME", "") or "")
                     or (_caps_of(provider).provider if provider is not None else "")
                     or tts_config.PROVIDER)
    plan = _plan_for_script(script, scope=scope, script_revision=revision)
    units = build_speech_units(script, scope=scope, script_revision=revision,
                               provider_name=provider_name, plan=plan)
    ctx = TtsCandidateContext.create(
        candidate_root, attempt_id=attempt_id, experiment_id=experiment_id,
        scope=scope, script_revision=revision, source=source, clips=clips_ctx,
        plan_only=plan_only)
    with ctx:
        freeze_and_record(ctx, {
            "scope": scope, "script_revision": revision, "source": source,
            "provider": tts_config.PROVIDER,
            "units": [u.unit_id for u in units],
            "video_manifest": (str(clips_ctx.manifest_path)
                               if clips_ctx is not None and clips_ctx.manifest_path else None),
            "plan_only": bool(plan_only),
        })
        if plan_only:
            attempt.mkdir(parents=True, exist_ok=True)
            # 规划阶段也落估算审计（prepared），候选路径与正式路径同一 schema。
            try:
                _write_duration_audit(
                    script=script, gen_script=script, plan=plan, scope=scope,
                    revision=revision,
                    provider=str(getattr(provider, "PROVIDER_NAME", "") or tts_config.PROVIDER),
                    target_dir=attempt, units=units, audio_paths={})
            except Exception as _plan_audit_exc:  # noqa: BLE001
                eio.append_event(attempt, "duration_audit_failed",
                                 message=str(_plan_audit_exc)[:500])
            return []
        artifacts = synthesize_units(units, ctx, provider=provider)
        checks = []
        unresolved = [u.unit_id for u in units
                      if u.unit_id not in {a.unit_id for a in artifacts}]
        if unresolved:
            checks.append({"name": "units", "status": "failed",
                           "detail": "未产出: %s" % unresolved})
        # 2026-12-05 复核 P1：候选发布的**体检必须先于 publish**——旧实现先发布
        # `completed`、后写 voice_preparation 报告且不用其结果拒收，坏音轨以
        # "已完成"状态进入 accepted 指针。现在报告结果直接进 checks 表并决定
        # 发布状态；下游按 required_checks=("voice_preparation",) fail-closed。
        _paths = {a.unit_id: str(a.path) for a in artifacts}
        _vp_ok = False
        try:
            from step03_tts_audio.shot_tts import _compute_voice_windows
            from shared.voice_preparation import build_voice_preparation
            _wins, _ = _compute_voice_windows(script, script.get("shots") or [])
            _windows = {str(k): max(0.0, e - s) for k, (s, e) in _wins.items()}
            _report = build_voice_preparation(
                script, scope=scope, windows=_windows, audio_paths=_paths,
                require_audio_artifacts=True, plan=plan)
            _target = attempt / "voice_preparation.json"
            eio.commit_json_swap(_target, eio.prepare_json_swap(
                _target, _report, ensure_ascii=False, indent=2))
            _vp_ok = (str(_report.get("status") or "") == "ready")
            if not _vp_ok:
                checks.append({"name": "voice_preparation", "status": "failed",
                               "detail": "体检 blocked：%s"
                                         % (list(_report.get("codes") or [])[:6])})
            else:
                checks.append({"name": "voice_preparation", "status": "pass",
                               "detail": "voice_preparation=ready"})
        except Exception as _vp_exc:  # noqa: BLE001 - 报告失败必须可见且不得放行
            eio.append_event(attempt, "voice_preparation_failed",
                             message=str(_vp_exc)[:500])
            checks.append({"name": "voice_preparation", "status": "failed",
                           "detail": "体检执行失败: %s" % str(_vp_exc)[:200]})
        _vp_clean = (not unresolved) and _vp_ok
        publish_attempt(ctx, artifacts, status="completed" if _vp_clean else "partial",
                        checks=checks)
        # S05/A2：候选运行同样落实测时长审计（Step02b 候选/正式 plan 都可读）。
        # 路径取**本次实际产物**（attempt 内），不是正式章目录的 audio_file()。
        try:
            from shared.audio_policy import resolve_audio_policy as _resolve_policy
            _write_duration_audit(
                script=script, gen_script=script, plan=plan, scope=scope,
                revision=revision,
                provider=str(getattr(provider, "PROVIDER_NAME", "") or tts_config.PROVIDER),
                target_dir=attempt,
                audio_mode=_resolve_policy().effective_merge_mode,
                units=units,
                audio_paths={a.unit_id: str(a.path) for a in artifacts})
        except Exception as _audit_exc:  # noqa: BLE001
            eio.append_event(attempt, "duration_audit_failed",
                             message=str(_audit_exc)[:500])
        # Step E：候选运行也是**真实合成**，但状态落 attempt 内（不写正式章目录）。
        try:
            _paths = {a.unit_id: str(a.path) for a in artifacts}
            _tracks = [{
                "unit_id": u.unit_id,
                "kind": "narration" if str(getattr(u, "kind", "")) == "narration"
                        else "tts_dialogue",
                "shot_index": getattr(u, "shot_index", None),
                "path": _paths.get(u.unit_id, ""),
            } for u in units if u.unit_id in _paths]
            _vs, _vs_path = _write_voice_state(
                script=script, scope=scope, revision=revision, tracks=_tracks,
                target_dir=attempt, source="step03.candidate_synthesis")
            eio.append_event(attempt, "voice_state_written",
                             state=_vs.get("state"), path=str(_vs_path),
                             units=len(_vs.get("units") or []))
        except Exception as _vs_exc:  # noqa: BLE001
            eio.append_event(attempt, "voice_state_failed",
                             message=str(_vs_exc)[:500])
        return artifacts


def _duration_audit_dir(candidate_root, chapter_dir=None):
    """时长审计（step03_duration_audit.json）的落点：候选模式只能落在候选根内.

    候选运行的产物/日志/注册表全部隔离在候选根；审计也是候选产物，不得写入正式章目录。
    正式运行（无候选根）才落在章目录。
    """
    if candidate_root is not None:
        return Path(candidate_root) / "plan"
    return Path(chapter_dir if chapter_dir is not None else CHAPTER_DIR)


def _attach_signal_qc(audit: dict, rows: list[dict]) -> dict:
    """Q03/A4：给审计里**已存在音频**的单元行挂只读信号体检 `signal_qc`.

    只读行内 ``audio_path``（候选 attempt / 桩产物 / 正式产物同口径）；探测异常按
    ``unavailable`` 记账并继续，绝不阻断审计写出与既有判定，也不吞成 ``ok``。

    Returns:
        结构化汇总（供 `step03_quality.json` 成品验收消费）::

            {"counts": {status: n},
             "enforce": bool,                      # TTS_SIGNAL_QC_ENFORCE
             "files": [{"unit_id", "audio_path", "status",
                        "codes", "issues"}],
             "critical_files": [file...],          # status == critical
             "warning_files": [file...],
             "unavailable_files": [file...],
             "issues_by_file": {audio_path: [issue...]}}
    """
    from step03_tts_audio.audio_signal_qc import (STATUS_CRITICAL, STATUS_UNAVAILABLE,
                                                  STATUS_WARNING, enforce_enabled,
                                                  probe_audio_signal,
                                                  unavailable_record)

    enforce = enforce_enabled()
    units = {str(u.get("unit_id")): u for u in (audit.get("units") or [])
             if isinstance(u, dict)}
    counts: dict[str, int] = {}
    files: list[dict] = []
    issue_index: dict[str, list] = {}
    for row in rows or []:
        path_text = str(row.get("audio_path") or "")
        unit = units.get(str(row.get("unit_id")))
        if unit is None or not path_text:
            continue
        path = Path(path_text)
        try:
            record = probe_audio_signal(path)
            if not isinstance(record, dict):
                record = unavailable_record(path, code="probe_not_dict",
                                            message="信号体检返回了非对象结果")
        except Exception as exc:  # noqa: BLE001 - 体检异常不得阻断审计
            record = unavailable_record(
                path, code="probe_exception",
                message="%s: %s" % (type(exc).__name__, str(exc)[:300]))
        unit["signal_qc"] = record
        status = str(record.get("status") or STATUS_UNAVAILABLE)
        counts[status] = counts.get(status, 0) + 1
        entry = {
            "unit_id": str(row.get("unit_id")),
            "audio_path": path_text,
            "status": status,
            "codes": [str(c) for c in (record.get("codes") or [])],
            "issues": list(record.get("issues") or []),
        }
        files.append(entry)
        if entry["issues"]:
            issue_index[path_text] = entry["issues"]
    return {
        "schema": "step03.signal_qc_summary/1",
        "counts": dict(sorted(counts.items())),
        "enforce": bool(enforce),
        "files": files,
        "critical_files": [f for f in files if f["status"] == STATUS_CRITICAL],
        "warning_files": [f for f in files if f["status"] == STATUS_WARNING],
        "unavailable_files": [f for f in files if f["status"] == STATUS_UNAVAILABLE],
        "issues_by_file": issue_index,
    }


def _write_duration_audit(*, script: dict, gen_script: dict, plan: dict | None,
                          scope: dict, revision: str, provider: str,
                          target_dir, audio_mode: str = "",
                          units: list | None = None,
                          audio_paths: dict | None = None,
                          only_indices=None) -> dict:
    """S05/A2：实测音频时长对账 → `step03_duration_audit.json`（供 Step02b 消费）.

    单元身份与窗口来自**生产构造器** `build_speech_units`（与生成/消费同一判据）；
    时长由 `shared.voice_preparation._probe_duration`（ffprobe）实测，未测到就记
    ``state=prepared``（不冒充超窗证据）。``audio_paths`` 给定时按单元 id 取**本次实际
    产物**路径（候选 attempt / 桩产物），不再假定正式 `audio_file()`——候选音频不在
    章目录。旁白只按**真实承载镜头与整段窗口**登记：N 序号是音轨编号，不是镜头号。

    Q03：审计落盘前为每个**已存在音频**的单元行挂只读 ``signal_qc``（纯 FFmpeg
    空音/削波/首尾死寂体检）；原有 audit 合同字段不变，体检异常只记
    ``unavailable``，不影响审计写出与既有判定。
    """
    from shared.json_io import atomic_dump_json
    from shared.paths import audio_file, narration_audio_file
    from shared.voice_preparation import _probe_duration, build_duration_audit

    from step01_script_gen.timecode import _estimate_duration
    from step01_script_gen.plan_feasibility import voice_units
    from step03_tts_audio.shot_tts import _compute_voice_windows, build_speech_units

    if units is None:
        units = build_speech_units(gen_script, scope=scope, script_revision=revision,
                                   provider_name=provider, only_indices=only_indices,
                                   full_shots=script.get("shots"), plan=plan)
    wins, _ = _compute_voice_windows(script, script.get("shots") or [])
    window_durs = {str(k): max(0.0, float(e) - float(s)) for k, (s, e) in wins.items()}
    _shots = script.get("shots") or []
    carrier_map = {
        int(u.get("index")): [int(x) for x in (u.get("shot_indexes") or [])]
        for u in voice_units(plan, _shots) if str(u.get("kind")) == "narration"
    } if plan else {}
    _paths = {str(k): str(v) for k, v in (audio_paths or {}).items()}

    def _sha256(path: Path) -> str:
        import hashlib
        try:
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            return h.hexdigest()
        except OSError:
            return ""

    rows: list[dict] = []
    # S05：发声语义/窗口/引用与单元构造**同一入口**（精确文本绑定，不猜）。
    from shared.speech_execution import resolve_speech_execution
    from step03_tts_audio.parts.units import speech_binding_for_text
    _execution = resolve_speech_execution(script, plan=plan) if plan else {}
    for unit in units:
        idx = int(getattr(unit, "source_index", 0) or 0)
        is_narration = str(getattr(unit, "kind", "")) == "narration"
        if is_narration:
            carriers = carrier_map.get(idx) or []
            path = Path(_paths[unit.unit_id]) if unit.unit_id in _paths \
                else narration_audio_file(idx)
            planned = getattr(unit, "planned_window", None)
            if isinstance(planned, (list, tuple)) and len(planned) >= 2:
                window = max(0.0, float(planned[1]) - float(planned[0]))
            elif carriers:
                window = sum(window_durs.get(str(s), 0.0) for s in carriers)
            else:
                window = None
            shot_index = carriers[0] if carriers else None
        else:
            carriers = [idx]
            path = Path(_paths[unit.unit_id]) if unit.unit_id in _paths else audio_file(idx)
            window = window_durs.get(str(idx))
            shot_index = idx
            if window is None:
                planned = getattr(unit, "planned_window", None)
                if isinstance(planned, (list, tuple)) and len(planned) >= 2:
                    window = max(0.0, float(planned[1]) - float(planned[0]))
        measured, why = (_probe_duration(str(path)) if path.is_file()
                         else (None, "audio_missing"))
        text = str(getattr(unit, "text", "") or "")
        binding = speech_binding_for_text(
            _execution, shot_index=(None if is_narration else idx),
            kind=("narration" if is_narration else "dialogue"), text=text)
        speech_window = getattr(unit, "speech_window", None)
        rows.append({
            "unit_id": unit.unit_id,
            "kind": ("narration" if is_narration else "tts_dialogue"),
            "shot_index": shot_index,
            "shot_indexes": carriers,
            "source_index": idx,
            "speaker": str(getattr(unit, "voice_role", "") or ""),
            "text": text,
            "declared_sec": round(float(_estimate_duration(text)), 6) if text else None,
            "actual_sec": measured,
            "available_window_sec": window,
            "state": "confirmed" if measured is not None else "prepared",
            "measurement": ("ffprobe" if measured is not None else why),
            "audio_path": str(path) if path.is_file() else "",
            "audio_sha256": _sha256(path) if path.is_file() else "",
            # S05：窗口回验的输入（镜头局部窗口 + 声音引用/语义）
            "speech_window": (list(speech_window)
                              if isinstance(speech_window, (list, tuple)) else None),
            "voice_ref": str(binding.get("voice_ref") or ""),
            "voice_delivery": str(getattr(unit, "voice_delivery", "") or
                                  binding.get("voice_delivery") or ""),
        })
    audit = build_duration_audit(rows, script=gen_script, scope=scope,
                                 script_revision=revision, audio_mode=audio_mode,
                                 provider=provider)
    try:
        signal_qc = _attach_signal_qc(audit, rows)
    except Exception as _signal_exc:  # noqa: BLE001 - 审计合同优先，体检失败只记账
        signal_qc = {}
        _logger.warn("[WARN] signal_qc 挂载失败（审计继续写出）: %s" % _signal_exc)
    if signal_qc:
        # A4：汇总随审计一起交还调用方，供 step03_quality.json 成品验收消费
        # （`_attach_signal_qc` 已把逐单元记录挂在 `audit.units[*].signal_qc`）。
        audit["signal_qc"] = signal_qc
    target = Path(target_dir) / "step03_duration_audit.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_dump_json(target, audit, ensure_ascii=False, indent=2)
    _logger.info("[STEP03-DURATION] units=%d measured=%d overflow_shots=%d "
                 "overflow_narr=%d max_overflow=%.2fs path=%s"
                 % (audit["summary"]["unit_count"], audit["summary"]["measured_units"],
                    audit["summary"]["overflow_shot_count"],
                    len(audit["summary"].get("overflow_narrations") or []),
                    audit["summary"]["max_overflow_sec"], target))
    if audit.get("speech_overflow"):
        # S05：实测超出镜头局部发声窗口 ⇒ 明确记账（不截音、不自动加速）。
        # Step04 按同一判据拒收并带结构化字段退回生产者；这里先让运行可见。
        _logger.warn(
            "[STEP03-SPEECH] 实测超出镜头局部发声窗口 %d 条：%s（不截音、不加速；"
            "请回 Step01 改台词/停顿或拆镜）"
            % (len(audit["speech_overflow"]),
               [r.get("voice_ref") or r.get("unit_id")
                for r in audit["speech_overflow"]]))
    if signal_qc:
        _logger.info("[STEP03-SIGNAL] signal_qc=%s enforce=%s"
                     % (signal_qc.get("counts"), bool(signal_qc.get("enforce"))))
    return audit


def _voice_state_tracks(required: list, narr_entries: list) -> list[dict]:
    """本章成片必需音轨 → 声音状态登记项（单元身份与生成器同源）."""
    tracks: list[dict] = []
    for shot in required or []:
        try:
            idx = int(shot.get("index", 0))
        except (TypeError, ValueError):
            continue
        tracks.append({"unit_id": "shot-%d" % idx, "kind": "tts_dialogue",
                       "shot_index": idx, "path": str(audio_file(idx))})
    for entry in narr_entries or []:
        try:
            index = int(entry.get("index", 0))
        except (TypeError, ValueError):
            continue
        tracks.append({"unit_id": "narration-N%d" % index, "kind": "narration",
                       "shot_index": entry.get("shot_index"),
                       "path": str(narration_audio_file(index))})
    return tracks


def _write_voice_state(*, script: dict, scope: dict, revision: str,
                       tracks: list[dict], target_dir, source: str,
                       prepared_reason: str = "") -> tuple[dict, Path]:
    """把章节声音状态落盘（两态：真实合成完成=confirmed，其余=prepared）."""
    from shared import voice_state as vs
    from shared.json_io import atomic_dump_json

    state = vs.build_voice_state(
        script, tracks=tracks, scope=scope, script_revision=revision,
        source=source, prepared_reason=prepared_reason)
    target = Path(target_dir) / vs.FILENAME
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_dump_json(target, state, ensure_ascii=False, indent=2)
    return state, target


def _write_step03_quality(script: dict, required: list, narr_entries: list, *,
                          signal_qc: "dict | None" = None) -> dict:
    """写出 step03 成品验收报告（S18-2：与 step02a/02b 的 product_acceptance 同构）.

    只核**必须有音轨**的单元：有台词的镜头（对白轨）+ 计划里的每条图外旁白。
    没有台词的纯画面镜头不产出对白音轨，不能据此判 BLOCK。

    A4（2026-12-04）：`signal_qc`（`_attach_signal_qc` 的结构化汇总）接入成品
    验收——凡命中 **critical**（全静音、不可解码、无音频流、零时长，以及
    `TTS_SIGNAL_QC_ENFORCE=1` 下升级的削波/首尾死寂）的音轨，直接记
    `failed_signal_qc` 并把整体 `status` 判为 **FAIL**（`product_acceptance`
    不得再是 PASS）；仅 `warning`（未 enforce）保持影子告警，不阻断 PASS。
    """
    import hashlib
    from shared.json_io import atomic_dump_json
    from shared.quality_gate import attach_gate_metadata
    from step01_script_gen.quality_issues import RULE_VERSION
    from step03_tts_audio.audio_signal_qc import STATUS_CRITICAL

    def _sha1(path: Path) -> str:
        h = hashlib.sha1()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    signal_qc = signal_qc if isinstance(signal_qc, dict) else {}
    _signal_by_path = {
        str(item.get("audio_path") or ""): item
        for item in (signal_qc.get("files") or []) if isinstance(item, dict)
    }

    outputs: dict = {}
    missing: list = []
    for shot in required:
        idx = int(shot.get("index", 0))
        path = audio_file(idx)
        if path.exists() and path.stat().st_size > 10240:
            outputs[str(idx)] = {"path": str(path), "sha1": _sha1(path)}
        else:
            missing.append(f"shot {idx}: missing dialogue audio")
    for entry in narr_entries:
        index = int(entry.get("index", 0))
        path = narration_audio_file(index)
        if path.exists() and path.stat().st_size > 10240:
            outputs["N%d" % index] = {"path": str(path), "sha1": _sha1(path)}
        else:
            missing.append(f"narration N{index}: missing audio")

    # 同一条音轨可能在 outputs 里出现多次（极少）；按 output key 去重记录问题。
    failed_signal_qc: list = []
    for output_key, item in outputs.items():
        record = _signal_by_path.get(str(item.get("path") or ""))
        if not isinstance(record, dict):
            continue
        if str(record.get("status") or "") != STATUS_CRITICAL:
            continue
        failed_signal_qc.append({
            "output": output_key,
            "unit_id": str(record.get("unit_id") or ""),
            "path": str(record.get("audio_path") or item.get("path") or ""),
            "codes": [str(c) for c in (record.get("codes") or [])],
            "issues": list(record.get("issues") or []),
        })
    payload = {
        "source": "step03.product_acceptance",
        "report_type": "product_acceptance",
        "rule_version": RULE_VERSION,
        "status": "FAIL" if (missing or failed_signal_qc) else "PASS",
        "blocking": bool(missing or failed_signal_qc),
        "passed": not bool(missing or failed_signal_qc),
        "missing": missing,
        "failed_signal_qc": failed_signal_qc,
        # A4：signal_qc 汇总显式落盘（critical 文件清单 / 每文件问题 / 生效 enforce）
        "signal_qc_summary": dict(signal_qc.get("counts") or {}),
        "signal_qc_critical": [
            str(item.get("audio_path") or "") for item in failed_signal_qc],
        "signal_qc_enforce": bool(signal_qc.get("enforce")),
        "outputs": outputs,
        "scope": {"shots": sorted(int(s.get("index", 0)) for s in required)},
    }
    attach_gate_metadata(payload, script, stage="step03.product_acceptance")
    atomic_dump_json(CHAPTER_DIR / "step03_quality.json", payload, ensure_ascii=False, indent=2)
    return payload


def main(options=None, ctx=None):
    # 2026-11-28 O3：统一运行上下文（未传时 from_env）；只读上下文下日志/JSON 写入受保护。
    from shared.run_context import bind as _bind_run_context
    ctx = _bind_run_context(ctx)
    opts = options if options is not None else (_options or StageOptions())
    _logger.separator()
    _logger.info("  Step 3: TTS Audio Generation")
    _logger.info("  (Multi-voice support enabled)")
    _logger.separator()

    # 2026-11-28 O1：跨键配置一致性预检（默认只记录；CONFIG_GUARD_STRICT=1 时 error 阻断）
    from shared.env_guard import assert_config_consistent
    assert_config_consistent(stage="step03", logger=_logger)

    candidate_root = opts.candidate_root or candidate_root_from_env()
    plan_only = bool(opts.plan_only or plan_only_from_env())
    if plan_only and not candidate_root:
        raise ValueError("--plan-only 需要 --candidate-root（只规划不合成，产物落候选根）")

    # 检查前置步骤产物
    if not SCRIPT_FILE.exists():
        raise FileNotFoundError(
            f"分镜脚本不存在: {SCRIPT_FILE}\n"
            f"请先运行 step01: python step01_script_gen/main.py"
        )

    if candidate_root is None:
        # 候选模式**不建**正式目录（隔离优先）
        CHAPTER_DIR.mkdir(parents=True, exist_ok=True)
        AUDIO_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Load script
    script = load_script_module(SCRIPT_FILE)
    from shared.quality_gate import require_gate, verify_step01_commit_manifest
    require_gate(CHAPTER_DIR / "step01_quality.json", script, stage="step01",
                 required_report_type="quality_gate")
    # v6.103：三份 step01 产物必须属于同一个提交批次（见 shared/quality_gate）
    verify_step01_commit_manifest(CHAPTER_DIR, script, stage="step01",
                                  expected_chapter=CHAPTER_INDEX)
    shots = script.get("shots", [])
    hook = script.get("hook") if isinstance(script.get("hook"), dict) else None
    # S18-2：--shots 子集合成。script 本身保持完整（revision/门禁都按整稿核），
    # 只把**生成用**的镜头表换成子集。
    only_indices = None
    if getattr(opts, "shots", None):
        from shared.shot_selector import parse_shot_selector
        only_indices = parse_shot_selector(opts.shots)
    gen_script = script
    if only_indices is not None:
        gen_script = dict(script)
        gen_script["shots"] = [s for s in shots
                               if int(s.get("index", -1)) in only_indices]
        shots = gen_script["shots"]
        if 0 in only_indices:
            hook = hook
        else:
            # 子集不含 hook：必须从**生成用**脚本里同步移除，否则 build_speech_units
            # 仍按全章 hook 产声音单元（S18-2 缺口）。
            hook = None
            gen_script.pop("hook", None)

    scope = current_scope(CHAPTER_INDEX)
    clips_ctx = None
    clips_path = (opts.video_candidates
                  or os.getenv("STEP03_VIDEO_CANDIDATES", "").strip())
    if clips_path:
        from step03_tts_audio.cli import ENV_VIDEO_CANDIDATES  # noqa: F401  (env 名单源)
        clips_ctx = load_candidate_clips(clips_path, expect_package="video")

    revision = script_revision_of(script)
    source = "accepted_script"
    if clips_ctx is not None:
        # 候选准入 + 身份核对（2026-10-03 复核 P1-7）：候选必须被 accepted 指针
        # **指名**，而且必须与**本次运行的章/稿**一致。旧写法直接继承候选自己声明的
        # scope/revision —— 那等于让另一章/旧稿的音频冒充本次正文的配音。
        import json as _json

        from shared.candidate_inputs import required_checks_for, require_accepted_manifest
        _raw = _json.loads(Path(clips_path).read_text(encoding="utf-8"))
        # 消费侧必需检查**按包**给：视频候选要过 media 轴，否则"检查未通过"的候选
        # 也能拿来配音（2026-10-04 复核 P1-2）。
        require_accepted_manifest(Path(clips_path), _raw,
                                  required_checks=required_checks_for("video"))

        from shared.run_scope import scope_identity

        want_scope = scope_identity(scope)
        cand_scope = scope_identity(clips_ctx.scope or {})
        if not cand_scope:
            raise RuntimeError(
                "视频候选 manifest 没有 scope：无法判断它属于哪一章，拒绝使用"
                "（不继承、不猜）")
        if cand_scope != want_scope:
            raise RuntimeError(
                "视频候选的 scope 与本次运行不符：候选 %s，本次 %s"
                "——上一章/上一批的候选不得配到本章正文上" % (cand_scope, want_scope))
        cand_rev = str(clips_ctx.script_revision or "")
        if not cand_rev:
            raise RuntimeError(
                "视频候选 manifest 没有 script_revision：无法判断它属于哪一稿，拒绝使用")
        if cand_rev != revision:
            raise RuntimeError(
                "视频候选的 script_revision 与当前稿不符：候选 %s，当前 %s"
                "——旧稿的视频不得配到新稿的配音上" % (cand_rev[:12], revision[:12]))
        source = clips_ctx.source or "video_candidates"

    # v6.73: model capability + actual clip audio streams determine the source.
    # 2026-10-03：素材解析改走**唯一 resolver**（Step03/04 与 hook 同规则）。
    clip_inputs = _resolve_clip_inputs(hook, shots, scope, clips_ctx)
    actual_audio_present = probe_actual_audio(clip_inputs)
    # 图外旁白是正交的一维（复核第 7 轮）：视频模型不会念它（旁白是叙述文字，
    # step02 的 prompt 不把它当台词），所以**无论 native 还是 tts_mix** 都要有独立音轨。
    # **按计划自称的模式**核声音合同（主专题 §5）：新模式出现图外旁白 ⇒ **合同冲突**，
    # 退回规划者，不静默清空、也不"给它合成一条旁白轨"冒充合法无旁白。
    plan, _narr_contract, _narr_entries, policy = _audio_context(
        script, scope=scope, revision=revision,
        actual_audio_present=actual_audio_present, only_indices=only_indices)
    forced = (os.getenv("STEP03_FORCE", "0").strip() == "1" or candidate_root is not None
              or plan_only)
    _logger.info(
        f"[AUDIO-POLICY] mode={_narr_contract['mode']} "
        f"model={policy.video_model or 'unknown'} "
        f"native_supported={policy.model_supports_audio} "
        f"actual_clip_audio={actual_audio_present} "
        f"tts_required={policy.tts_required} effective={policy.effective_merge_mode} "
        f"narration_tts={policy.narration_tts_required}（旁白 %d 条） "
        f"reason={policy.reason} contract={_narr_contract['reason']}" % len(_narr_entries)
    )
    if not policy.tts_required and not policy.narration_tts_required and not forced:
        _logger.info(
            "[SKIP] 视频模型原生发声且实际 clips 已有音频；跳过对白 TTS。"
            "需要备音轨请设 MERGE_AUDIO_MODE=tts_mix 或 STEP03_FORCE=1"
        )
        return

    _logger.info(f"Shots: {len(shots)}")
    _logger.info(f"Chapter: {CHAPTER_INDEX}, Book: {BOOK_INDEX}")
    if candidate_root is not None:
        _logger.info("[CANDIDATE] 候选根: %s（产物/日志/注册表全部隔离在此）" % candidate_root)

    # 检查已生成音频（仅作进度提示；M10 修复 2026-08-14：不能凭 mp3 存在就
    # 整体跳过——音色可能已变更，缓存由生成器逐镜校验并对变化的镜头自动重生成）
    existing_count = 0
    for shot in shots:
        idx = shot.get("index", 0)
        audio_path = audio_file(idx)
        if audio_path.exists() and audio_path.stat().st_size > 10240:
            existing_count += 1
    if candidate_root is None:
        if existing_count == len(shots) and existing_count > 0:
            _logger.info(f"[INFO] 发现 {existing_count} 个已生成音频，将按身份缓存逐镜复用/重生成")
        elif existing_count > 0:
            _logger.info(f"[INFO] 部分音频已存在 ({existing_count}/{len(shots)})，将补充生成缺失的")

    # M10 修复 2026-08-14：阻断式 input() 改为可配置确认——TTS_AUTO_CONFIRM=1
    # 或 stdin 非交互（CI/批处理重定向）时自动继续，不阻塞管线。
    # 候选/规划模式不做交互确认（plan-only 无费用；候选模式按 §11 的批处理形态走）。
    auto_confirm = os.getenv("TTS_AUTO_CONFIRM", "0").strip().lower() in ("1", "yes", "y", "true")
    if (not auto_confirm and sys.stdin.isatty() and candidate_root is None
            and not plan_only):
        try:
            answer = input("确认 TTS 生成? (y/N): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            _logger.info("已取消.")
            sys.exit(0)
        if answer not in ("y", "yes"):
            _logger.info("已取消.")
            sys.exit(0)

    # ---- 只规划：产出 SpeechUnits，不调用任何 provider（§T4） ----
    if plan_only:
        from tts.synthesis_job import write_speech_unit_plan
        units = build_speech_units(gen_script, scope=scope, script_revision=revision,
                                   only_indices=only_indices,
                                   full_shots=script.get("shots"),
                                   plan=_plan_for_script(
                                       gen_script, scope=scope, script_revision=revision))
        # S18-3：plan-only 打印扣除转场后的真实可用窗口（与 step04 同一时间线）。
        from step03_tts_audio.shot_tts import _compute_voice_windows
        # 子集：用**生成用脚本**（hook 已按子集移除）算窗口，否则计划打印会带上
        # 不属于本次成片的 hook 偏移。
        _win, _total = _compute_voice_windows(gen_script, shots)
        _logger.info("[PLAN] 成片时间轴总长 %.2fs（含 hook 偏移、已扣转场重叠）" % _total)
        for _idx, (_start, _end) in sorted(_win.items(), key=lambda kv: int(kv[0])):
            _logger.info("[PLAN]   shot %s: %.2f–%.2fs（可用 %.2fs）"
                         % (_idx, _start, _end, max(0.0, _end - _start)))
        for _u in units:
            _logger.info("[PLAN]   %s: %d 字（预计时长按语速另算）"
                         % (_u.unit_id, len(str(getattr(_u, "text", "") or ""))))
        target = write_speech_unit_plan(Path(candidate_root) / "plan", units,
                                        scope=scope, script_revision=revision,
                                        provider=tts_config.PROVIDER, source="plan")
        _logger.info("[PLAN] 已写出 %d 个声音单元（未调用任何 provider）: %s"
                     % (len(units), target))
        # S05：准备报告（所需/实际/窗口/冲突）与声音单元计划同目录落盘。
        try:
            from shared.voice_preparation import (
                build_voice_preparation, feedback_for_conflicts,
            )
            _windows = {str(k): max(0.0, e - s) for k, (s, e) in _win.items()}
            _vp = build_voice_preparation(gen_script, scope=scope, windows=_windows,
                                          plan=plan)
            _vp["feedback"] = feedback_for_conflicts(_vp)
            _vp_path = Path(candidate_root) / "plan" / "voice_preparation.json"
            _vp_path.write_text(json.dumps(_vp, ensure_ascii=False, indent=2),
                                encoding="utf-8")
            _logger.info("[PLAN] 声音准备报告: %s status=%s codes=%s"
                         % (_vp_path, _vp.get("status"), _vp.get("codes")))
        except Exception as _vp_exc:  # noqa: BLE001 - 规划失败要显式报出
            _logger.warn("[PLAN] 声音准备报告失败: %s" % _vp_exc)
        # S05/A2：规划阶段就落审计（state=prepared，无实测），让超窗风险在付费前可见。
        try:
            _write_duration_audit(
                script=script, gen_script=gen_script,
                plan=_plan_for_script(gen_script, scope=scope, script_revision=revision),
                scope=scope, revision=revision, provider=tts_config.PROVIDER,
                target_dir=Path(candidate_root) / "plan", units=units,
                audio_paths={}, only_indices=only_indices)
        except Exception as _plan_audit_exc:  # noqa: BLE001
            _logger.warn("[PLAN] 时长审计写入失败: %s" % _plan_audit_exc)
        # Step E：plan-only **没有**真实合成 ⇒ 章节声音状态显式落 prepared
        # （不是「合成失败」，是「还没合成」；Step04 正式合成会据此拒收）。
        try:
            from step01_script_gen.plan_feasibility import shot_needs_dialogue_track
            _audio_units = ([hook] if hook else []) + shots
            _plan_required = [s for s in _audio_units
                              if shot_needs_dialogue_track(s, plan)]
            _vs, _vs_path = _write_voice_state(
                script=gen_script, scope=scope, revision=revision,
                tracks=_voice_state_tracks(_plan_required, _narr_entries),
                target_dir=Path(candidate_root) / "plan",
                source="plan_only", prepared_reason="plan_only_no_synthesis")
            _logger.info("[PLAN] 章节声音状态: %s state=%s（%d 条音轨登记，未合成）"
                         % (_vs_path, _vs.get("state"), len(_vs.get("units") or [])))
        except Exception as _vs_exc:  # noqa: BLE001 - 状态缺失必须可见
            _logger.warn("[PLAN] 章节声音状态写入失败: %s" % _vs_exc)
        # M4：精准分轨（期望集合与生成/消费同一判据，不读盘、不合成）。
        from step03_tts_audio.track_cleanup import expected_tracks
        _expected = expected_tracks(gen_script, only_indices=only_indices,
                                    full_shots=script.get("shots"), plan=plan)
        _logger.info("[PLAN] 期望音轨：对白 %d 条、旁白 %d 条（精准分轨，未写盘）"
                     % (len(_expected["dialogue"]), len(_expected["narration"])))
        # M8.3：音色绑定一一关系（同一档案不绑多声线、同一声线不复用多档案）。
        from shared.voice_fit import binding_issues
        _bind_issues = binding_issues(units)
        if _bind_issues:
            _logger.warn("[PLAN] 音色绑定冲突 %d 条: %s"
                         % (len(_bind_issues),
                            [i.get("code") for i in _bind_issues[:4]]))
        return

    # S05/A2：合成**前**先落一份估算审计（state=prepared）。这样合成失败/被时长
    # 守卫拒收时仍有可读的窗口与预测超窗，而不是"审计只在成功后才出现"。
    try:
        _write_duration_audit(
            script=script, gen_script=gen_script,
            plan=_plan_for_script(gen_script, scope=scope, script_revision=revision),
            scope=scope, revision=revision, provider=tts_config.PROVIDER,
            target_dir=_duration_audit_dir(candidate_root), audio_mode=policy.effective_merge_mode,
            units=None, only_indices=only_indices)
    except Exception as _pre_audit_exc:  # noqa: BLE001 - 预审计失败不阻断合成
        _logger.warn("[WARN] 合成前时长审计写入失败: %s" % _pre_audit_exc)

    try:
        tts_config.validate()
        if candidate_root is not None:
            # ---- 候选运行：attempt 事务内合成 + 发布 manifest/accepted ----
            attempt_id = opts.attempt_id or attempt_id_from_env() or new_attempt_id()
            artifacts = _run_candidate(
                candidate_root=candidate_root, attempt_id=attempt_id,
                experiment_id=opts.experiment_id or "", scope=scope, revision=revision,
                source=source, clips_ctx=clips_ctx, script=gen_script)
            produced = {a.unit_id for a in artifacts}
            units = build_speech_units(gen_script, scope=scope, script_revision=revision,
                                       only_indices=only_indices,
                                       full_shots=script.get("shots"),
                                       plan=_plan_for_script(
                                           gen_script, scope=scope, script_revision=revision))
            missing_d = [u.unit_id for u in units
                         if u.kind == "dialogue" and u.unit_id not in produced]
            missing_n = [u.unit_id for u in units
                         if u.kind == "narration" and u.unit_id not in produced]
            if missing_d or missing_n:
                _logger.error(
                    "[ERROR] 候选运行缺少音轨：对白 %s、旁白 %s——判定 step03 候选失败"
                    % (missing_d, missing_n))
                sys.exit(1)
            _logger.info("[OK] 候选 TTS 完成：%d 个声音单元（attempt=%s）"
                         % (len(artifacts), attempt_id))
            return

        voice_registry = get_registry()
        if policy.tts_required or forced:
            _logger.info("\n=== Generate per-shot TTS (dynamic voice) ===")
            # 初始化音色注册表（跨章节保持角色声音一致）
            gen_all_shot_tts(gen_script, AUDIO_OUTPUT_DIR, voice_registry, use_async=True,
                             scope=scope, script_revision=revision, plan=plan)
        if policy.narration_tts_required:
            # 图外旁白：独立音轨（固定旁白音色，一条旁白一个文件）
            _logger.info("\n=== Generate off-screen narration TTS ===")
            gen_narration_tts(gen_script, AUDIO_OUTPUT_DIR, scope=scope,
                              script_revision=revision, voice_registry=voice_registry,
                              only_indices=only_indices,
                              full_shots=script.get("shots"), plan=plan)
    except Exception as e:
        _logger.error(f"[ERROR] {e}")
        sys.exit(1)

    # 2026-09-13 审计修复：单镜 TTS 失败此前被吞（返回 None 仅打印 [FAIL]），
    # step04 tts_mix 只记缺失数量——缺对白镜头会静默保留原声进成片。
    # 现在收尾核对：有台词的镜头必须存在有效音频，否则本阶段失败。
    audio_units = ([hook] if hook else []) + shots
    # 对白轨：判据与生成器单源——有声音条目走**结构化分流**（只有旧稿才回退标点
    # 启发式）。旧实现按「narration_segment 非空」要求音轨，于是每个纯叙述镜都被记成
    # "缺失"——要求了一个生成器**刻意不产出**的文件。
    from step01_script_gen.plan_feasibility import shot_needs_dialogue_track
    required = [s for s in audio_units
                if shot_needs_dialogue_track(s, plan)]
    missing = [
        s.get("index", 0) for s in required
        if not (audio_file(s.get("index", 0)).exists()
                and audio_file(s.get("index", 0)).stat().st_size > 10240)
    ] if (policy.tts_required or forced) else []
    if missing:
        _logger.error(
            f"[ERROR] {len(missing)}/{len(required)} 个有台词镜头缺少 TTS 音频"
            f"（shot index: {missing}）——tts_mix 模式会缺对白，判定 step03 失败"
        )
        sys.exit(1)
    # 旁白轨：计划里每一条旁白都必须有音轨（缺 = 成片没人念）
    _narr_missing = [
        e["index"] for e in _narr_entries
        if not (narration_audio_file(e["index"]).exists()
                and narration_audio_file(e["index"]).stat().st_size > 10240)
    ] if policy.narration_tts_required else []
    if _narr_missing:
        _logger.error(
            f"[ERROR] {len(_narr_missing)} 条图外旁白缺少 TTS 音轨（N{_narr_missing}）"
            "——旁白轨缺文件等于成片没人念，判定 step03 失败"
        )
        sys.exit(1)
    _logger.info(
        f"[OK] TTS 完成：对白轨 {len(required)} 镜、旁白轨 {len(_narr_entries)} 条音频齐全")

    # C.9（防局部 --shots N 覆盖整章门禁）：局部重跑只合成并检查目标镜头，
    # 但落盘 step03_duration_audit.json / voice_state / step03_quality.json
    # 必须按全章所有镜头汇总裁定，防止单镜 PASS 覆盖其他静音/缺失镜头的 FAIL。
    if only_indices is not None:
        _full_hook = script.get("hook") if isinstance(script.get("hook"), dict) else None
        _full_shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
        _full_clip_inputs = _resolve_clip_inputs(_full_hook, _full_shots, scope, clips_ctx)
        _full_actual_audio = probe_actual_audio(_full_clip_inputs)
        _full_plan, _full_nc, _full_narr_entries, _full_policy = _audio_context(
            script, scope=scope, revision=revision,
            actual_audio_present=_full_actual_audio, only_indices=None)
        _full_audio_units = ([_full_hook] if _full_hook else []) + _full_shots
        _full_required = [s for s in _full_audio_units
                          if shot_needs_dialogue_track(s, _full_plan)]
        _audit_gen_script = script
        _audit_plan = _full_plan
        _audit_only_indices = None
        _audit_audio_mode = _full_policy.effective_merge_mode
    else:
        _full_required = required
        _full_narr_entries = _narr_entries
        _audit_gen_script = gen_script
        _audit_plan = _plan_for_script(gen_script, scope=scope, script_revision=revision)
        _audit_only_indices = only_indices
        _audit_audio_mode = policy.effective_merge_mode

    # S05/A2：实测时长对账（Step02b 生视频前消费；超窗提前暴露，不盲生短视频）
    _duration_audit = None
    try:
        _duration_audit = _write_duration_audit(
            script=script, gen_script=_audit_gen_script,
            plan=_audit_plan,
            scope=scope, revision=revision, provider=tts_config.PROVIDER,
            target_dir=_duration_audit_dir(candidate_root), audio_mode=_audit_audio_mode,
            only_indices=_audit_only_indices)
    except Exception as _audit_exc:  # noqa: BLE001 - 审计失败不掩盖已生成音轨
        _logger.warn("[WARN] step03_duration_audit.json 写入失败（Step02b 将无实测下限）: %s"
                     % _audit_exc)
    # A4：`_write_duration_audit` 已把 signal_qc 结构化汇总挂在审计顶层 `signal_qc`。
    _signal_qc = (_duration_audit.get("signal_qc")
                  if isinstance(_duration_audit, dict) else None)

    # Step E：真实合成完成且音轨齐全后，把章节声音状态显式升级为 confirmed
    # （含每条音轨的文件摘要与绑定 revision）。时长不可读/文件为空/摘要不可算
    # 时**不**升级——build_voice_state 会把具体原因写进 blocking。
    try:
        _vs, _vs_path = _write_voice_state(
            script=script, scope=scope, revision=revision,
            tracks=_voice_state_tracks(_full_required, _full_narr_entries),
            target_dir=CHAPTER_DIR, source="step03.real_synthesis")
        _logger.info("[STEP03-VOICE-STATE] state=%s units=%d blocking=%d path=%s"
                     % (_vs.get("state"), len(_vs.get("units") or []),
                        len(_vs.get("blocking") or []), _vs_path))
        if _vs.get("state") != "confirmed":
            _logger.error(
                "[ERROR] 章节声音状态未达 confirmed（%s）——step04 正式合成会拒收：%s"
                % (_vs.get("counts"),
                   [b.get("code") for b in (_vs.get("blocking") or [])][:6]))
    except Exception as _vs_exc:  # noqa: BLE001 - 状态写不出必须可见，但不掩盖已生成音轨
        _logger.error("[ERROR] 章节声音状态写入失败（step04 会按缺失拒收）: %s" % _vs_exc)
    try:
        _pq = _write_step03_quality(script, _full_required, _full_narr_entries,
                                    signal_qc=_signal_qc)
        _logger.info(f"[STEP03-QUALITY] status={_pq.get('status')} "
                     f"missing={len(_pq.get('missing') or [])} "
                     f"failed_signal_qc={len(_pq.get('failed_signal_qc') or [])}")
    except Exception as exc:
        _logger.warn(f"[WARN] step03_quality.json 写入失败（不阻断已生成的音轨）: {exc}")
        _pq = {}
    # A4（2026-12-04）：成品验收 FAIL（含 signal_qc=critical 的全静音/坏音轨）
    # 必须让本阶段以非零状态结束——否则下游会带着坏音轨继续合并，静默混入成片。
    if _pq and str(_pq.get("status") or "").strip().upper() != "PASS":
        _logger.error(
            "[ERROR] step03 成品验收 FAIL：missing=%d，signal_qc critical=%s——"
            "坏音轨不得进入成片（已写 step03_quality.json，下游 Step04 会拒收）"
            % (len(_pq.get("missing") or []),
               [item.get("codes") for item in (_pq.get("failed_signal_qc") or [])][:6]))
        sys.exit(1)

    # M4：脏轨清理。默认关闭（只读生产环境不做意外移动）；显式
    # STEP03_DIRTY_TRACK_CLEANUP=report 只报告，=quarantine/apply 才把旧轨移入
    # audio/_dirty_tracks/ 隔离目录。候选模式不碰正式 audio/。
    _clean_mode = os.getenv("STEP03_DIRTY_TRACK_CLEANUP", "").strip().lower()
    if _clean_mode and candidate_root is None:
        try:
            from step03_tts_audio.track_cleanup import run as _track_cleanup
            _plan = _track_cleanup(
                script, only_indices=only_indices, plan=plan,
                apply=_clean_mode in ("1", "apply", "quarantine", "move"))
            _logger.info("[TRACKS] 期望 %d 条，保留 %d 条，脏轨 %d 条，缺轨 %d 条"
                         % (len(_plan["expected"]), len(_plan["keep"]),
                            len(_plan["dirty"]), len(_plan["missing"])))
            if _plan["dirty"]:
                _logger.warn("[TRACKS] 脏轨明细: %s"
                             % [d.get("name") for d in _plan["dirty"][:8]])
            if _plan.get("applied"):
                _logger.info("[TRACKS] 已隔离 %d 个文件 -> %s"
                             % (len(_plan["applied"]["moved"]),
                                _plan["applied"]["quarantine"]))
        except Exception as exc:
            _logger.warn(f"[WARN] 脏轨清理失败（不阻断已生成的音轨）: {exc}")


if __name__ == "__main__":
    main()

"""step01_script_gen.concurrent_extract - 并发预提取 helper.

v6.43（08-25）优化：3 个 LLM 预提取（角色/场景物体/大纲）无依赖关系，
原本按顺序执行 = 3 × LLM 延迟（~16s 总耗时）；改用并发后 = max(3) ≈ 5s。

R4-2：旧实现用 `ThreadPoolExecutor` + 无 timeout 的 `as_completed`。任一 worker
卡在导入锁/网络/回调时，整个 pytest/生产进程会永久等待；`with` 退出还会
`shutdown(wait=True)` 再等一次。现在改成 **daemon 线程 + 有界 join**：
- 每个任务一个 daemon 线程，超时后主线程返回，不阻塞解释器退出；
- `outline` 超时返回结构化 `worker_timeout`（不被 None 吞掉）；
- 未给 deadline 时用 `DEFAULT_WAIT_TIMEOUT_SEC` 兜底，避免无限等待。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

VERSION = "concurrent_extract.v2"


def _env_seconds(name: str, default: float) -> float:
    """读秒数环境变量；缺失/非法/非正值一律回退默认（不让配置写错关掉兜底）."""
    try:
        value = float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return float(default)
    return value if value > 0 else float(default)


#: 预提取（角色/场景物体/大纲）并发等待的**兜底上限**。
#: 2026-12-07：300 → 600，与 `AUDIT_TIMEOUT_SEC` 对齐。实测大纲预提取内的单次
#: 内容核验已耗 44.8–47.6s，叠加槽位定向修订与同源再核验后必然撞 300s；
#: 无计划缓存的新章节每次都会 `worker_timeout`（第 1 章实跑 300.1s 留证）。
#: 可用 `PRE_EXTRACT_WAIT_TIMEOUT_SEC` 覆盖。
DEFAULT_WAIT_TIMEOUT_SEC = _env_seconds("PRE_EXTRACT_WAIT_TIMEOUT_SEC", 600.0)
OUTLINE_TIMEOUT_GRACE_SEC = 10.0


def _outline_timeout_result() -> dict:
    from step01_script_gen.outline import _outline_result_skeleton
    _res = _outline_result_skeleton()
    _res["failure"] = {
        "code": "worker_timeout",
        "detail": "大纲预提取超过等待上限（worker 未在截止时刻内返回）",
        "source": "initial",
    }
    return _res


def _run_tasks(tasks, *, timeout_sec, log) -> dict:
    """并发跑 `[(key, fn), ...]`；超时返回部分结果，不等待卡住的 daemon 线程."""
    results: dict[str, Any] = {key: None for key, _fn in tasks}
    errors: dict[str, BaseException] = {}
    threads: dict[str, threading.Thread] = {}
    timed_out: set[str] = set()
    lock = threading.Lock()

    def _runner(key, fn):
        try:
            value = fn()
        except BaseException as exc:  # noqa: BLE001 - 失败要保真到调用方
            with lock:
                if key not in timed_out:
                    errors[key] = exc
            return
        with lock:
            if key not in timed_out:
                results[key] = value

    for key, fn in tasks:
        th = threading.Thread(target=_runner, args=(key, fn),
                              name="pre_extract_%s" % key, daemon=True)
        th.start()
        threads[key] = th

    deadline = (time.monotonic() + max(0.0, float(timeout_sec))
                if timeout_sec is not None else None)
    for key, th in threads.items():
        remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
        th.join(remaining)

    for key, th in threads.items():
        if th.is_alive():
            log("[WARN] 预提取 %s 超时（%.1fs），不等待卡住的 worker" % (
                key, float(timeout_sec) if timeout_sec is not None else -1.0))
            with lock:
                timed_out.add(key)
                if key == "outline":
                    results[key] = _outline_timeout_result()
                else:
                    results[key] = None
                    results[f"{key}_timed_out"] = True
            continue
        with lock:
            exc = errors.get(key)
        if exc is not None:
            log("[WARN] 预提取 %s 失败: %s" % (key, exc))
            if key == "outline":
                from step01_script_gen.outline import _outline_result_skeleton
                _res = _outline_result_skeleton()
                _res["failure"] = {
                    "code": "call_failed",
                    "detail": "%s: %s" % (type(exc).__name__, exc),
                    "source": "initial",
                }
                with lock:
                    results[key] = _res
            else:
                with lock:
                    results[key] = None
    with lock:
        return dict(results)


def extract_all_concurrent(
    novel_text: str,
    character_bank: Any,
    scene_objects_bank: Any,
    *,
    enable_characters: bool = True,
    enable_scene_objects: bool = True,
    enable_outline: bool = True,
    model: str | None = None,
    outline_cache_path: Path | None = None,
    outline_deadline_monotonic: float | None = None,
    log_func=None,
    wait_timeout_sec: float | None = None,
    chapter_num: int | None = None,
    semantic_reviewer: Any = None,
) -> dict[str, Any]:
    """并发跑 3 个 LLM 预提取（角色/场景物体/大纲），返回 dict 各项.

    超时上限：
    - 显式 `wait_timeout_sec` 优先；
    - 否则若有 `outline_deadline_monotonic`，用「剩余时间 + 10s 宽限」；
    - 否则用 `DEFAULT_WAIT_TIMEOUT_SEC`。
    """
    _log = log_func or (lambda msg: print(msg))

    # A3（2026-12-04）：前章交接在**输入读取时**读一次，并冻结「本章实际消费的
    # 交接修订号」。这里是 Step01 消费前章交接（注入大纲提示词）的唯一入口：
    # 若等到 commit 阶段再读盘，运行期间前章重跑会把消费修订号洗成新值，
    # `check_stale_prior_handoff` 于是永远检不出「本章用的是过期的前章交接」。
    from step01_script_gen.chapter_handoff import (episode_index_of,
                                                   handoff_has_facts,
                                                   load_prior_handoff)
    from shared.paths import chapter_dir as _current_chapter_dir
    _cur_dir = _current_chapter_dir()
    _is_sub_ep = bool(os.getenv("STEP01_EPISODE", "").strip()
                      or episode_index_of(_cur_dir) is not None)
    _prior_handoff_revision = ""
    _prior_handoff_facts = None
    if enable_outline or enable_characters or _is_sub_ep:
        try:
            _prior = load_prior_handoff(_cur_dir)
        except Exception as _prior_exc:  # noqa: BLE001 - 读取失败=不注入（与旧行为一致）
            _log("[WARN] 前章交接读取失败，本轮不注入前章事实: %s" % _prior_exc)
            _prior = {}
        _prior_handoff = _prior.get("handoff") if isinstance(_prior, dict) else None
        if isinstance(_prior_handoff, dict) and handoff_has_facts(_prior_handoff):
            # 只有携带事实的交接才注入；空交接保持请求与缓存键逐字节不变。
            _prior_handoff_facts = _prior_handoff
            _prior_handoff_revision = str(
                _prior_handoff.get("script_revision") or "").strip()

    _prior_dead_characters: set[str] = set()
    if isinstance(_prior_handoff_facts, dict):
        for _cname, _cstate in (_prior_handoff_facts.get("characters") or {}).items():
            if isinstance(_cstate, dict) and _cstate.get("alive") is False and str(_cname).strip():
                _prior_dead_characters.add(str(_cname).strip())

    def _do_characters() -> list[dict] | None:
        from shared.call_ledger import call_phase
        from step01_script_gen.character_extractor import extract_characters
        with call_phase("characters"):
            return extract_characters(novel_text, character_bank, prior_handoff=_prior_handoff_facts)

    def _do_scene_objects() -> list[dict] | None:
        from shared.call_ledger import call_phase
        from step01_script_gen.object_extractor import extract_scene_objects
        with call_phase("scene_objects"):
            return extract_scene_objects(novel_text, scene_objects_bank)

    # 规划模式在**任何发送之前**裁决（废弃旧开关 / 未知值 / 不支持组合直接抛）。
    # Phase 2（2026-12-07）：规划主线收敛为单一 `lightweight_plan`——旧 unified 外壳
    # 与独立内容核验已退役，这里只保留确定性生成入口。
    from step01_script_gen.lightweight_plan import (generate_lightweight_outline_result,
                                                    plan_mode_setting,
                                                    preflight_problems)
    plan_mode_setting()
    if enable_outline:
        _pf = preflight_problems()
        if _pf:
            raise ValueError(_pf)

    _outline_budget_max: float | None = None
    if not _is_sub_ep:
        from shared.config import episode_split_settings
        _split_cfg = episode_split_settings()
        if _split_cfg["enabled"]:
            _outline_budget_max = float(_split_cfg["max_count"] * _split_cfg["hard_max_sec"])

    _outline_elapsed: list[float | None] = [None]
    _canonical_characters: list[str] = []
    _character_address_forms: dict[str, list[dict]] = {}

    def _do_outline() -> dict:
        """**结构化**大纲结果（唯一生产入口：紧凑规划 + 确定性验收）."""
        from shared.call_ledger import call_phase
        from step01_script_gen.outline import _outline_result_skeleton
        _t0 = time.monotonic()
        try:
            # A3：使用上面**冻结**的前章交接快照（不再在 worker 里重新读盘）
            with call_phase("outline"):
                _kwargs: dict[str, Any] = {
                    "model": model,
                    "cache_path": outline_cache_path,
                    "deadline_monotonic": outline_deadline_monotonic,
                    "run_deadline_at": outline_deadline_monotonic,
                    "prior_handoff": _prior_handoff_facts,
                }
                if _outline_budget_max is not None:
                    _kwargs["budget_max"] = _outline_budget_max
                if _canonical_characters:
                    _kwargs["known_characters"] = list(_canonical_characters)
                if _character_address_forms:
                    _kwargs["character_address_forms"] = {
                        k: [dict(f) for f in v] for k, v in _character_address_forms.items()
                    }
                if semantic_reviewer is not None:
                    _kwargs["semantic_reviewer"] = semantic_reviewer
                return generate_lightweight_outline_result(novel_text, **_kwargs)
        except Exception as exc:                       # noqa: BLE001
            _log("[ERROR] 大纲预提取异常: %s: %s" % (type(exc).__name__, exc))
            _res = _outline_result_skeleton()
            _res["failure"] = {"code": "call_failed",
                               "detail": "%s: %s" % (type(exc).__name__, exc),
                               "source": "initial"}
            return _res
        finally:
            _outline_elapsed[0] = round(time.monotonic() - _t0, 3)

    if wait_timeout_sec is None:
        if outline_deadline_monotonic is not None:
            wait_timeout_sec = max(
                0.0,
                float(outline_deadline_monotonic) - time.monotonic(),
            ) + OUTLINE_TIMEOUT_GRACE_SEC
        else:
            wait_timeout_sec = DEFAULT_WAIT_TIMEOUT_SEC

    pre_tasks = []
    if enable_characters:
        pre_tasks.append(("characters", _do_characters))
    if enable_scene_objects:
        pre_tasks.append(("scene_objects", _do_scene_objects))
    _pre_t0 = time.monotonic()
    results = _run_tasks(pre_tasks, timeout_sec=float(wait_timeout_sec), log=_log) if pre_tasks else {}

    from shared.character_bank import CharacterBank
    from step01_script_gen.character_identity import resolve_extracted_characters_for_outline

    _extracted_chars = resolve_extracted_characters_for_outline(
        list(results.get("characters") or []),
        character_bank,
        chapter_num=chapter_num,
        prior_dead_characters=_prior_dead_characters,
    )
    _seen_chars: list[str] = []
    _forms_acc: dict[str, list[dict]] = {}
    for _c in _extracted_chars:
        if isinstance(_c, dict) and str(_c.get("identifier") or "").strip():
            _raw_cid = str(_c["identifier"]).strip()
            _cid = (
                character_bank.resolve_canonical_name(_raw_cid)
                if character_bank is not None and hasattr(character_bank, "resolve_canonical_name")
                else _raw_cid
            )
            _seen_chars.append(_cid)
            _c_forms = CharacterBank._normalize_address_forms(_c.get("address_forms"), canonical=_cid)
            if _cid != _raw_cid:
                _c_forms = CharacterBank._normalize_address_forms(
                    [*_c_forms, {"term": _raw_cid, "by": "", "context": ""}],
                    canonical=_cid,
                )
            if _c_forms:
                _forms_acc[_cid] = CharacterBank._normalize_address_forms(
                    [*(_forms_acc.get(_cid) or []), *_c_forms], canonical=_cid,
                )
    if character_bank is not None and hasattr(character_bank, "get_all_identifiers"):
        for _ident in (character_bank.get_all_identifiers() or ()):
            if str(_ident or "").strip():
                _bid = str(_ident).strip()
                _seen_chars.append(_bid)
                _bchar = character_bank.get_character(_bid) if hasattr(character_bank, "get_character") else None
                if isinstance(_bchar, dict):
                    _b_forms = CharacterBank._normalize_address_forms(
                        _bchar.get("address_forms"), canonical=_bid,
                    )
                    if _b_forms:
                        _forms_acc[_bid] = CharacterBank._normalize_address_forms(
                            [*(_forms_acc.get(_bid) or []), *_b_forms], canonical=_bid,
                        )
    _canonical_characters[:] = list(dict.fromkeys(_seen_chars))
    _character_address_forms.clear()
    _character_address_forms.update({k: v for k, v in _forms_acc.items() if v})

    if enable_outline:
        outline_results = _run_tasks(
            [("outline", _do_outline)],
            timeout_sec=float(wait_timeout_sec),
            log=_log,
        )
        results.update(outline_results)
        results["outline_elapsed_sec"] = (
            _outline_elapsed[0] if _outline_elapsed[0] is not None
            else round(time.monotonic() - _pre_t0, 3)
        )
    else:
        results["outline_elapsed_sec"] = 0.0
    # A3：把**冻结**的前章交接修订号随预提取结果一起交还入口；commit 阶段用它
    # 写 `step01_commit.json`，不再重新读盘。空串 = 本轮没有注入前章事实。
    results["prior_handoff_revision"] = _prior_handoff_revision
    results["prior_handoff_facts"] = _prior_handoff_facts
    results["prior_dead_characters"] = _prior_dead_characters
    return results


def extract_assets_concurrent(
    script: dict,
    scene_assets_bank: Any,
    prop_assets_bank: Any,
    *,
    enable_scene_assets: bool = True,
    enable_props: bool = True,
    log_func=None,
    wait_timeout_sec: float | None = None,
    chapter_num: int | None = None,
) -> dict[str, Any]:
    """并发跑 2 个 LLM 资产提取（场景/道具）；同样有界等待."""
    _log = log_func or (lambda msg: print(msg))

    def _do_scene_assets() -> list[dict] | None:
        from step01_script_gen.asset_extractor import extract_scene_assets
        return extract_scene_assets(script, scene_assets_bank)

    def _do_props() -> list[dict] | None:
        from step01_script_gen.asset_extractor import extract_props
        return extract_props(script, prop_assets_bank)

    tasks = []
    if enable_scene_assets:
        tasks.append(("scene_assets", _do_scene_assets))
    if enable_props:
        tasks.append(("props", _do_props))
    return _run_tasks(tasks, timeout_sec=float(
        wait_timeout_sec if wait_timeout_sec is not None else DEFAULT_WAIT_TIMEOUT_SEC),
        log=_log)


__all__ = ["VERSION", "DEFAULT_WAIT_TIMEOUT_SEC", "extract_all_concurrent",
           "extract_assets_concurrent"]

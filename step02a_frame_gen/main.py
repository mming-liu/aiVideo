"""step02a_frame_gen - 分镜图片生成模块
独立运行：只生成首帧/尾帧/关键帧图片，不提交视频

用途：方便调试 - 可以先单独运行图片生成，确认图片质量后再生成视频

使用方法：
    python step02a_frame_gen/main.py                 # 生成全部镜头帧
    python step02a_frame_gen/main.py --shots 3,5-7   # 只生成指定镜头帧
    python step02a_frame_gen/main.py --shots 3 --force  # 强制重生成（忽略缓存）
    python step02a_frame_gen/main.py --shots 3 --all-frames  # 一次生成 shot 3 全部图片
                            # （首帧+尾帧+全部关键帧；默认每镜已生成首帧）
    python step02a_frame_gen/main.py --shots 3 --frames lf   # 只生成 shot 3 尾帧
    python step02a_frame_gen/main.py --shots 3 --frames ff,kf0  # 首帧+第0个关键帧
"""
from __future__ import annotations
from shared.log_utils import resolve_log_file
import sys
from pathlib import Path

# 添加项目根目录到 Python 路径
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

import asyncio
import json
import os

from shared.vimax_adapters import ImageGeneratorAiVideoAdapter
from shared.paths import chapter_dir
from shared.tee_logger import get_logger
from shared.vimax_bridge import build_working_dir
from shared.shot_selector import parse_shot_selector, parse_frame_selector


async def gen_all_frames(script_path: Path, work_dir: Path, force: bool = False,
                         only_indices: set | None = None,
                         frames: set[str] | None = None,
                         concurrency: int | None = None,
                         visual_plan: dict | None = None,
                         scope: dict | None = None) -> dict:
    """生成所有镜头的首帧/尾帧/关键帧图片

    Args:
        force: 忽略缓存强制重生成
        only_indices: 只生成指定 index 的镜头帧（None=全部）
        frames: 帧类型选择（ff/lf/kf/kf0/kf1...，见 parse_frame_selector）——
            None=默认 Mode A/B 行为；提供时精确控制生成哪些图片（调试用）
        concurrency: 镜头级并发数（2026-09-12 新增；None=读 STEP02A_CONCURRENCY
            env，默认 3）。1=串行（旧行为）。每镜一个独立协程（gen_shot_frames
            只写自己的 shot dict 与 shot_dir，无共享可变状态），信号量限流，
            单镜失败只记日志不中断整轮。

    Returns:
        dict: {shot_index: {"ff": path, "lf": path, "kf": [paths]}}
    """
    from shared.vimax_bridge import gen_shot_frames
    from shared.vimax_adapters import ImageGeneratorAiVideoAdapter

    if frames is None:
        from shared.video_media_plan import active_media_policy, default_frame_selection
        # S02：显式素材策略优先（first_last→ff/lf；first_only→ff；reference→ff/lf/kf）
        frames = default_frame_selection(active_media_policy())
    log_dir = chapter_dir()
    logger = get_logger(log_dir / "step02a.log", console_level="INFO")

    if concurrency is None:
        concurrency = int(os.getenv("STEP02A_CONCURRENCY", "3") or "3")
    concurrency = max(1, concurrency)

    # 加载 script
    with open(script_path, "r", encoding="utf-8") as f:
        script = json.load(f)
    # S04：尺寸锚点只读本次运行的 script_path 快照，预检与发送共用同一上下文
    from shared.frame_world_projection import build_step02a_spatial_context as build_spatial_context
    spatial_context = build_spatial_context(script)

    # S03：发送前消费画面执行计划并重验输入身份。计划由 main() 统一构建；
    # 只有真实入口（提供 scope）强制走这条链，旧测试/库调用保持原行为。
    if scope is not None:
        if visual_plan is None:
            from step02a_frame_gen.execution_plan import build_visual_plan
            visual_plan = build_visual_plan(
                script, scope=scope, only_indices=only_indices, frames=frames)
        from step02a_frame_gen.execution_plan import validate_plan_identity
        _plan_issues = validate_plan_identity(visual_plan, script, scope=scope)
        if _plan_issues:
            logger = get_logger(resolve_log_file("step02a.log"), console_level="INFO")
            logger.error(f"[PLAN] 画面计划重验失败，拒绝发送生成: {_plan_issues[:3]}")
            raise SystemExit(2)
        # M05（2026-11-12 复核 P2）：身份通过还不够——计划内部的最终提示与参考摘要
        # 也必须仍能复算出来，否则会出现「计划验收通过、发送内容没采用计划」。
        # 第二轮复核补充：自洽**不等于**合法，还要核变化范围（保护/授权/理由）
        # 与覆盖范围（请求的镜头与帧必须都在计划里）。
        from step02a_frame_gen.execution_plan import (
            verify_plan_changes,
            verify_plan_coverage,
            verify_plan_execution,
        )
        _plan_problems = (
            verify_plan_execution(visual_plan, characters=script.get("characters") or [])
            + verify_plan_changes(visual_plan, script)
            + verify_plan_coverage(visual_plan, only_indices=only_indices,
                                   frames=frames, script=script)
        )
        # S04：计划所用的空间上下文必须等于本次发送所用的上下文（同一脚本身份）
        if ((visual_plan.get("spatial_context") or {}).get("digest")
                != (spatial_context or {}).get("digest")):
            _plan_problems.append({
                "code": "plan_spatial_context_mismatch", "severity": "reject",
                "path": "visual_plan.spatial_context",
                "message": "画面计划的空间上下文与本次发送所用稿件不一致，拒绝发送"})
        if _plan_problems:
            logger = get_logger(resolve_log_file("step02a.log"), console_level="INFO")
            logger.error("[PLAN] 计划执行参数/变化范围/覆盖范围未通过，拒绝发送生成: "
                         f"{_plan_problems[:3]}")
            raise SystemExit(2)
        _planned_shots = {int(s.get("shot_index")) for s in visual_plan.get("shots") or []
                          if s.get("status") != "blocked"}
        if only_indices is None:
            only_indices = _planned_shots or None

    shots = script.get("shots", [])
    hook = script.get("hook")
    characters = script.get("characters", [])
    shots_dir = work_dir / "shots"

    image_adapter = ImageGeneratorAiVideoAdapter()
    script_mtime = script_path.stat().st_mtime if script_path.exists() else None

    results: dict = {}
    failed: list[int] = []

    # 组装任务列表（hook + 各镜头，统一并发单元）
    # M05（2026-11-12 复核 P2）：**生成消费计划里的执行参数**，不再回读原稿 `shot`。
    # 计划与生成从此是同一份输入：计划改了什么，生成就收到什么。
    _plan_units: dict[int, dict] = {}
    if isinstance(visual_plan, dict):
        for _entry in visual_plan.get("shots") or []:
            if not isinstance(_entry, dict):
                continue
            _unit = ((_entry.get("execution") or {}).get("unit"))
            if isinstance(_unit, dict):
                try:
                    _plan_units[int(_entry.get("shot_index"))] = _unit
                except (TypeError, ValueError):
                    continue
    tasks_spec: list[tuple[int, dict, bool]] = []
    if hook and hook.get("prompt"):
        if only_indices is None or 0 in only_indices:
            hook["index"] = 0
            if scope is not None and 0 not in _plan_units:
                logger.error("[PLAN] 钩子不在画面计划内，计划模式不得回退原稿，拒绝生成")
                raise SystemExit(2)
            tasks_spec.append((0, _plan_units.get(0, hook), False))
    for shot in shots:
        idx = shot["index"]
        if only_indices is not None and idx not in only_indices:
            continue
        # v6.73: step02b 已统一为独立镜头提交，默认每镜必须有自己的首帧。
        # 仅显式设置 STEP02A_USE_CONTINUITY_FRAME=1 时才允许旧 Mode B 跳过。
        skip_first = (
            os.getenv("STEP02A_USE_CONTINUITY_FRAME", "0").strip() == "1"
            and idx >= 2
        )
        # 计划模式（给了 scope）下**不允许回退原稿**：覆盖检查已在上面拦过一次，
        # 这里再兜一层——缺单元就拒收，绝不拿原稿 `shot` 顶替。
        if scope is not None and idx not in _plan_units:
            logger.error(f"[PLAN] 镜头 {idx} 不在画面计划内，计划模式不得回退原稿，拒绝生成")
            raise SystemExit(2)
        tasks_spec.append((idx, _plan_units.get(idx, shot), skip_first))

    logger.info(f"[INFO] 帧生成并发数: {concurrency}（{len(tasks_spec)} 个镜头单元）")

    # ── WP2：scale_anchor 登记 + 组内首镜先行串行屏障 ──────────────────────
    # 1) 先把各组**已有且 QC 通过**的实景帧登记为「人-载具比例母帧」（零生成）；
    # 2) 组内还没有合格母帧时，该组最早镜头先串行生成，落盘后立即登记，
    #    其余同组镜头等屏障结束后再并发——保证「跨镜比例」有统一基准，而不是
    #    各镜独立抽卡（workpackage WP2 根因）。
    # 任一环节异常只降级为「无屏障的旧并发」，不阻断生成。
    _warmup_specs: list[tuple[int, dict, bool]] = []
    _rest_specs: list[tuple[int, dict, bool]] = list(tasks_spec)
    try:
        from shared.scale_anchor import (
            anchor_summary, register_existing_anchors, register_generated_anchor,
        )
        # 母帧候选从**整章镜头**里选（不只看本次 --shots 子集）：单镜重抽时也
        # 不能把当前要修的这一帧选成本组母帧，必须用本组更早的合格帧。
        _all_units = ([hook] if isinstance(hook, dict) else []) + [
            s for s in (script.get("shots") or []) if isinstance(s, dict)]
        _anchor_plan = register_existing_anchors(
            _all_units, work_dir=work_dir, characters=characters,
            spatial_context=spatial_context,
        )
        # P1-4：已有干净母帧同步登记实体级尺度锚（按实体+规格版本隔离）。
        _units_by_index: dict[int, dict] = {}
        for _i, _u in enumerate(_all_units, 1):
            if not isinstance(_u, dict):
                continue
            try:
                _units_by_index[int(_u.get("index", _i))] = _u
            except (TypeError, ValueError):
                continue
        for _key, _rec in (_anchor_plan.get("groups") or {}).items():
            if not isinstance(_rec, dict):
                continue
            try:
                _unit = _units_by_index.get(int(_rec.get("shot", -1)))
            except (TypeError, ValueError):
                _unit = None
            if _unit is not None:
                _register_entity_anchors_for_anchor(
                    _unit, str(_rec.get("anchor_path") or ""),
                    str(_rec.get("frame_kind") or "first_frame"),
                    spatial_context, characters=characters)
        _summary = anchor_summary()
        logger.info(
            f"[ANCHOR] scale_anchor 组数={_summary.get('group_count', 0)} "
            f"已登记={len(_anchor_plan.get('registered') or {})} "
            f"需预热={_anchor_plan.get('warmup') or []}")
        for _key, _rec in (_summary.get("groups") or {}).items():
            logger.info(f"[ANCHOR]   {_key} → shot{_rec.get('shot')} "
                        f"{_rec.get('frame_kind')} {_rec.get('anchor_path')}")
        _warmup_idxs = set(_anchor_plan.get("warmup") or [])
        if _warmup_idxs:
            _warmup_specs = [spec for spec in tasks_spec if spec[0] in _warmup_idxs]
            _rest_specs = [spec for spec in tasks_spec if spec[0] not in _warmup_idxs]
    except Exception as _anchor_exc:                       # noqa: BLE001
        logger.warn(f"[ANCHOR] scale_anchor 登记失败，降级为普通并发: {_anchor_exc}")

    async def _one(idx: int, shot: dict, skip_first: bool, batch_sem):
        async with batch_sem:
            logger.info(f"\n[INFO] ===== Shot {idx} frame generation =====")
            result = await gen_shot_frames(
                shot, shots_dir, image_adapter,
                script_mtime, force=force,
                characters=characters,
                skip_first_frame=skip_first,
                frames=frames,
                spatial_context=spatial_context,
            )
        return idx, result

    async def _run_batch(specs, batch_concurrency: int):
        """分批并发执行 + 失败隔离（单镜失败只记日志，不中断整轮）."""
        if not specs:
            return
        _sem = asyncio.Semaphore(max(1, int(batch_concurrency)))
        gathered = await asyncio.gather(
            *(_one(idx, shot, skip_first, _sem) for idx, shot, skip_first in specs),
            return_exceptions=True,
        )
        for (idx, shot, _skip), res in zip(specs, gathered):
            if isinstance(res, BaseException):
                failed.append(idx)
                logger.error(f"[ERROR] Shot {idx} 帧生成失败（不中断整轮）: {res}")
                continue
            idx_ok, result = res
            results[idx_ok] = result
            _log_shot_frames(idx_ok, result, logger)
            if _warmup_specs and idx_ok in {spec[0] for spec in _warmup_specs}:
                try:
                    _register = register_generated_anchor(
                        shot, work_dir=work_dir, frame_kind="first_frame",
                        spatial_context=spatial_context, characters=characters,
                    )
                    if _register:
                        logger.info(f"[ANCHOR] shot{idx_ok} 首帧登记为本组比例母帧")
                        _anchor_path = str(work_dir / "shots" / str(idx_ok) / "first_frame.png")
                        _register_entity_anchors_for_anchor(
                            shot, _anchor_path, "first_frame", spatial_context,
                            characters=characters)
                except Exception as _reg_exc:              # noqa: BLE001
                    logger.warn(f"[ANCHOR] shot{idx_ok} 母帧登记失败: {_reg_exc}")

    # 阶段 1：屏障预热（串行）——只在新组尚无母帧时非空
    await _run_batch(_warmup_specs, 1)
    # 阶段 2：其余镜头并发生成（母帧已就绪）
    await _run_batch(_rest_specs, concurrency)
    if failed:
        logger.error(
            f"[ERROR] 本轮 {len(failed)} 个镜头帧生成失败（部分失败，非全量成功）: "
            f"{sorted(failed)}——下游 step02b 对缺帧镜头自行按其帧计划处理")

    # v6.18 归一化发生在 gen_shot_frames 内（多动作/进行态 → 单一静态瞬间），但
    # **不得回写 `script_result.json`**（2026-10 复核 P0）：它是 step01 的已提交正式
    # 产物，`step01_commit.json` 锁着它的 SHA1，下游每个阶段入口都核
    # （`shared.quality_gate.verify_step01_commit_manifest`）。运行期回写 ⇒ 摘要失配
    # ⇒ step02a 之后 step02b/step03/step04 与任何重跑都被判
    # `artifact changed after commit` 拒收（跨阶段硬阻断）。
    #
    # 一致性**不依赖落盘**：归一化是确定性的（`shared.style_prefix.normalize_ff_desc`，
    # 幂等），每个消费点都在使用时各跑一次（生图与 step02b 组装视频提示同走
    # `step02_video_gen/prompt_builder`），所以磁盘上保留 step01 的字节即可。
    # 这里只比对并留痕，不写盘。
    with open(script_path, "r", encoding="utf-8") as f:
        on_disk = json.load(f)
    _normalized_in_memory = []
    disk_shots = {s.get("index"): s.get("ff_desc") for s in on_disk.get("shots", [])}
    for s in script.get("shots", []):
        if s.get("ff_desc") != disk_shots.get(s.get("index")):
            _normalized_in_memory.append(s.get("index"))
    if (script.get("hook") or {}).get("ff_desc") != (on_disk.get("hook") or {}).get("ff_desc"):
        _normalized_in_memory.append(0)
    if _normalized_in_memory:
        logger.info(
            "[INFO] ff_desc 归一化仅作用于内存（镜头 %s）：script_result.json 是 step01 "
            "已提交产物，保持只读；各消费点在使用时自行归一化"
            % sorted(k for k in _normalized_in_memory if k is not None)
        )

    return results


# 2026-10 复核 P0：本模块原有的 `_strip_runtime_fields` 与 `_atomic_dump_json` 只服务于
# 上面那段「把归一化结果回写 script_result.json」。回写已按「已提交产物字节级只读」
# 契约移除，两个本地帮助函数随之删除——留着等于给「再写一次已提交产物」留好路。
# step01 的 `_strip_runtime_fields` 仍在：它写的是自己的正式产物，且提交前要自验摘要。


def _log_shot_frames(idx: int, result: dict, logger):
    """日志输出帧生成结果"""
    ff = result.get("ff_path") or result.get("ff")
    lf = result.get("lf_path") or result.get("lf")
    kfs = result.get("keyframes_paths") or result.get("kf", [])

    logger.info(f"  Shot {idx} frames:")
    logger.info(f"    - First frame:  {Path(ff).name if ff else 'SKIP'}")
    logger.info(f"    - Last frame:   {Path(lf).name if lf else 'SKIP'}")
    logger.info(f"    - Keyframes:    {[Path(k).name for k in kfs] if kfs else 'NONE'}")


def _keyframes_unused_by_video() -> bool:
    """当前视频模型是否会把关键帧全部丢弃（不消费 reference_image）。

    seedance-1.0-pro 的 supports_reference_image=False，shared.video_media_plan
    会把 keyframe_*.png 全部丢掉——为它生成关键帧纯属多花约 60% 图费。
    STEP02A_FORCE_KEYFRAMES=1 可强制保留旧行为。
    """
    if os.getenv("STEP02A_FORCE_KEYFRAMES", "0").strip() == "1":
        return False
    try:
        from step02a_frame_gen.image_prompt_quality import _keyframes_consumed_by_video
        return not _keyframes_consumed_by_video()
    except Exception:
        return False


def _default_frames(frames, all_frames: bool):
    """未显式指定帧类型时，按视频模型能力决定默认集合。

    None 且模型不消费关键帧 ⇒ 只生成 ff/lf；显式 --all-frames / --frames 不动。
    """
    if frames is not None or all_frames:
        return frames
    if _keyframes_unused_by_video():
        return {"ff", "lf"}
    return frames


def _register_entity_anchors_for_anchor(
    unit: dict,
    anchor_path: str,
    frame_kind: str,
    spatial_context: dict | None,
    *,
    role: str = "scale",
    characters: list | None = None,
) -> list[str]:
    """P1-4：把干净合格母帧按实体+规格版本登记为实体级尺度锚（失败降级为空）."""
    try:
        from shared.scale_anchor import (
            anchor_scene_context,
            register_entity_scale_anchor,
            scene_object_entity_identity,
        )
        from shared.vimax_bridge_parts.contract_and_refs import _current_asset_specs
    except Exception:
        return []
    if not anchor_path or not Path(anchor_path).is_file() or not isinstance(unit, dict):
        return []
    fid = {"first_frame": "ff", "last_frame": "lf"}.get(frame_kind)
    if frame_kind == "keyframe":
        fid = "kf0"
    try:
        specs, _authoritative = _current_asset_specs(unit, spatial_context, fid)
    except Exception:
        return []
    objects = (spatial_context or {}).get("scene_objects") or {}
    if not isinstance(objects, dict):
        objects = {}
    ctx = anchor_scene_context(unit)
    registered: list[str] = []
    for spec in specs or ():
        if not isinstance(spec, dict):
            continue
        name = str(spec.get("scene_object") or "").strip()
        if not name:
            continue
        obj = objects.get(name) if isinstance(objects.get(name), dict) else {}
        ident = scene_object_entity_identity(name, obj)
        if not ident.get("entity_id") or not ident.get("spec_version"):
            continue
        try:
            if register_entity_scale_anchor(
                ident["entity_id"], ident["spec_version"], anchor_path,
                category=ident.get("category") or "",
                scene=ctx["scene"], time_of_day=ctx["time_of_day"],
                shot_index=ctx["shot_index"], frame_kind=frame_kind,
                role=role,
                shot=unit, characters=characters, spatial_context=spatial_context,
            ) and str(ident["entity_id"]) not in registered:
                registered.append(str(ident["entity_id"]))
        except Exception:
            continue
    return registered


KNOWN_ASSET_TYPES = frozenset({
    "character",
    "scene",
    "prop",
    "vehicle",
    "scene_object",
    "wearable",
    "style_anchor",
    "animal",
})


def resolve_complete_asset_scope(
    script: dict,
    units: list[dict],
    *,
    props_bank_data: dict | None = None,
    scenes_bank_data: dict | None = None,
    characters_bank_data: dict | None = None,
    visual_segments: dict | None = None,
) -> dict:
    """WP2 §2/§3 单一权威资产作用域解析（覆盖 FF/KF/LF 与派生视觉段、保留活跃闪回时间线）.

    - 收集角色（仅实际出镜，不凭纯文字提及）、场景/地点/区域、道具/持有物/穿戴物、
      载具/场景物件（含物理规格摘要）及其它已登记类型；
    - 遇不可识别资产类型显式记入 ``unknown_asset_types``；
    - 检查资产库 canonical ID 唯一性，重复项记入 ``duplicate_canonical_ids``；
    - 按 ``units`` 实际包含的 ``timeline`` 保留活跃闪回资产（如现代闪回场景/服装/道具），
      不把已结束且与本次运行无关的闪回资产混入活动集合；
    - 输出结构化 ``export_manifest``，供导出清单、plan-only 计数、执行范围与参考引用共用。
    """
    from shared.asset_physical_spec import compute_spec_digest, project_asset_physical_spec
    from shared.assets_bank import PropAssetsBank, SceneAssetsBank
    from shared.frame_spec import get_frame_spec, is_on_screen
    from shared.prompt_facts import _character_lookup, _resolve_character
    from shared.visual_segment_contract import derive_script_visual_segments

    script = script if isinstance(script, dict) else {}
    units = [u for u in (units or ()) if isinstance(u, dict)]

    # 加载只读资产库（测试/离线回放可直接注入 bank_data 避免触盘）
    if scenes_bank_data is None:
        sbank = SceneAssetsBank()
        loaded_s = sbank.load(read_only=True)
        scenes_map = (loaded_s.get("scenes") if isinstance(loaded_s, dict) and "scenes" in loaded_s
                      else loaded_s) if isinstance(loaded_s, dict) else {}
    else:
        scenes_map = (scenes_bank_data.get("scenes")
                      if isinstance(scenes_bank_data, dict) and "scenes" in scenes_bank_data
                      else scenes_bank_data) or {}

    if props_bank_data is None:
        pbank = PropAssetsBank()
        loaded_p = pbank.load(read_only=True)
        props_map = (loaded_p.get("props") if isinstance(loaded_p, dict) and "props" in loaded_p
                     else loaded_p) if isinstance(loaded_p, dict) else {}
    else:
        props_map = (props_bank_data.get("props")
                     if isinstance(props_bank_data, dict) and "props" in props_bank_data
                     else props_bank_data) or {}

    chars_bank_map = (
        (characters_bank_data.get("characters")
         if isinstance(characters_bank_data, dict) and "characters" in characters_bank_data
         else characters_bank_data) or {}
        if characters_bank_data is not None else {}
    )

    # 1. 活跃时间线（含闪回）：仅纳入当前运行 units 实际涉及的时间线；保留现代/历史闪回不删除
    active_timelines: set[str] = set()
    for u in units:
        tl = str(u.get("timeline") or "present").strip() or "present"
        active_timelines.add(tl)
    if not active_timelines:
        active_timelines.add("present")

    all_script_timelines: set[str] = {"present"}
    for sh in script.get("shots") or ():
        if isinstance(sh, dict):
            all_script_timelines.add(str(sh.get("timeline") or "present").strip() or "present")
    for fb in script.get("flashbacks") or ():
        if isinstance(fb, dict) and fb.get("id"):
            all_script_timelines.add(str(fb["id"]).strip())
    inactive_timelines = sorted(all_script_timelines - active_timelines)

    def _entry_allowed_for_active_timelines(entry: dict) -> bool:
        """若资产显式声明了 timeline_scope / story_scope，仅当与当前活跃时间线有交集才纳入."""
        raw_scope = entry.get("timeline_scope") or entry.get("story_scope") or entry.get("timeline")
        if not raw_scope:
            return True
        if isinstance(raw_scope, str):
            scopes = {raw_scope.strip()}
        elif isinstance(raw_scope, (list, tuple, set)):
            scopes = {str(x).strip() for x in raw_scope if str(x).strip()}
        else:
            return True
        if not scopes or "global" in scopes or "all" in scopes:
            return True
        return bool(scopes & active_timelines)

    # 2. Canonical ID 唯一性检查 (#51)
    duplicate_canonical_ids: list[dict] = []
    seen_cids: dict[tuple[str, str], str] = {}
    for bucket_name, mapping in (("prop", props_map), ("scene", scenes_map), ("character", chars_bank_map)):
        if not isinstance(mapping, dict):
            continue
        for ident, entry in mapping.items():
            if not isinstance(entry, dict):
                continue
            cid = str(entry.get("asset_id") or entry.get("canonical_id") or "").strip()
            if not cid:
                continue
            key = (bucket_name, cid)
            if key in seen_cids and seen_cids[key] != str(ident):
                duplicate_canonical_ids.append({
                    "bucket": bucket_name,
                    "canonical_id": cid,
                    "entries": [seen_cids[key], str(ident)],
                })
            else:
                seen_cids[key] = str(ident)

    # 3. 派生视觉段（把硬切后的每段空间/实体/道具也纳入收集范围）
    unit_indices = {int(u.get("index", 0)) for u in units if u.get("index") is not None}
    if visual_segments is None:
        vseg_plan = derive_script_visual_segments(script, only_indices=unit_indices or None)
    else:
        vseg_plan = visual_segments

    scene_ids: set[str] = set()
    prop_ids: set[str] = set()
    char_ids: set[str] = set()
    vehicle_ids: set[str] = set()
    scene_object_ids: set[str] = set()
    other_registered: dict[str, set[str]] = {}
    unknown_asset_types: list[dict] = []

    sources_by_asset: dict[tuple[str, str], list[str]] = {}
    timelines_by_asset: dict[tuple[str, str], set[str]] = {}

    def _record_use(asset_type: str, ident: str, source_ref: str, tl: str) -> None:
        if not ident:
            return
        k = (asset_type, ident)
        lst = sources_by_asset.setdefault(k, [])
        if source_ref not in lst:
            lst.append(source_ref)
        timelines_by_asset.setdefault(k, set()).add(tl)

    # 3a. 场景/地点/区域收集（跨 unit location/scene、spatial_contract、visual_segments）
    spatial_spaces = {
        str(sp.get("id") or "").strip(): sp
        for sp in ((script.get("spatial_contract") or {}).get("spaces") or ())
        if isinstance(sp, dict) and sp.get("id")
    }
    for unit in units:
        u_idx = unit.get("index", 0)
        tl = str(unit.get("timeline") or "present").strip() or "present"
        loc = str(unit.get("location") or unit.get("scene") or "").strip()
        for sid, sdata in (scenes_map.items() if isinstance(scenes_map, dict) else ()):
            if isinstance(sdata, dict) and not _entry_allowed_for_active_timelines(sdata):
                continue
            if loc and (sid in loc or loc in sid):
                scene_ids.add(str(sid))
                _record_use("scene", str(sid), f"shot-{u_idx}:location", tl)
        # 检查视觉段的独立地点标签（如 #13 四段店铺/作坊/田地/马场）
        seg_bundle = (vseg_plan.get("shots") or {}).get(int(u_idx)) if isinstance(vseg_plan, dict) else None
        for seg in (seg_bundle.get("segments") or () if isinstance(seg_bundle, dict) else ()):
            seg_i = seg.get("segment_index", 0)
            seg_loc = str(seg.get("location_label") or "").strip()
            seg_sp = str(seg.get("space_id") or "").strip()
            seg_reg = str(seg.get("region_id") or "").strip()
            for sid, sdata in (scenes_map.items() if isinstance(scenes_map, dict) else ()):
                if isinstance(sdata, dict) and not _entry_allowed_for_active_timelines(sdata):
                    continue
                if seg_loc and (sid in seg_loc or seg_loc in sid):
                    scene_ids.add(str(sid))
                    _record_use("scene", str(sid), f"shot-{u_idx}:seg{seg_i}", tl)
            if seg_sp and seg_sp in spatial_spaces:
                so = str(spatial_spaces[seg_sp].get("scene_object") or "").strip()
                if so:
                    scene_object_ids.add(so)
                    _record_use("scene_object", so, f"shot-{u_idx}:seg{seg_i}", tl)
            if seg_loc and not any(seg_loc in s or s in seg_loc for s in scene_ids):
                # 记录脚本声明的区域/地点即使尚未在 scenes_bank 建库
                _record_use("scene", f"{seg_sp}:{seg_reg}" if seg_sp and seg_reg else seg_loc,
                            f"shot-{u_idx}:seg{seg_i}", tl)

    # 3b. 角色（仅出镜角色，严禁凭纯文字提及要求生成角色图）、道具、穿戴、载具/场景物件
    chars_list = list(script.get("characters") or [])
    chars_map, alias_index = _character_lookup(chars_list)
    scene_objects = script.get("scene_objects") if isinstance(script.get("scene_objects"), dict) else {}
    prop_assets = script.get("prop_assets") if isinstance(script.get("prop_assets"), dict) else {}

    # 建立道具别名索引（过滤掉不属活跃时间线的闲置闪回道具）
    prop_terms_map: dict[str, list[str]] = {}
    for pid, pdata in (props_map.items() if isinstance(props_map, dict) else ()):
        if not pid:
            continue
        if isinstance(pdata, dict) and not _entry_allowed_for_active_timelines(pdata):
            continue
        terms = [str(pid)]
        if isinstance(pdata, dict):
            terms.extend(str(t).strip() for t in (pdata.get("consistent_terms") or ()) if str(t or "").strip())
        if isinstance(prop_assets.get(pid), dict):
            terms.extend(str(t).strip() for t in (prop_assets[pid].get("consistent_terms") or ()) if str(t or "").strip())
        prop_terms_map[str(pid)] = list(dict.fromkeys(terms))

    for unit in units:
        u_idx = unit.get("index", 0)
        tl = str(unit.get("timeline") or "present").strip() or "present"
        unit_text = json.dumps(unit, ensure_ascii=False)
        for pid, terms in prop_terms_map.items():
            if any(t in unit_text for t in terms):
                prop_ids.add(pid)
                _record_use("prop", pid, f"shot-{u_idx}:unit", tl)

        kf_indices = list(range(len(unit.get("keyframes") or [])))
        frame_iter = [("first_frame", "ff", None), ("last_frame", "lf", None)] + [
            ("keyframe", f"kf{ki}", ki) for ki in kf_indices
        ]
        for fk, flabel, kf_i in frame_iter:
            frame_ref = f"shot-{u_idx}:{flabel}"
            for spec_item in get_frame_spec(unit, fk, kf_i):
                if not is_on_screen(spec_item):
                    continue
                raw_name = str(spec_item.get("name") or "").strip()
                if raw_name:
                    cid, c_obj, _mk, _issue = _resolve_character(raw_name, chars_map, alias_index)
                    if c_obj and cid:
                        char_ids.add(cid)
                        _record_use("character", cid, frame_ref, tl)
                # 持有物 / 穿戴物
                for prop_token in list(spec_item.get("props") or ()) + list(spec_item.get("wearables") or ()):
                    pt = str(prop_token or "").strip()
                    if not pt:
                        continue
                    matched = [pid for pid, terms in prop_terms_map.items() if pt in terms]
                    if matched:
                        for pid in matched:
                            prop_ids.add(pid)
                            _record_use("prop", pid, frame_ref, tl)
                    else:
                        prop_ids.add(pt)
                        _record_use("prop", pt, frame_ref, tl)
                # 载体 / 场景物件 / 载具
                sup = spec_item.get("support")
                if isinstance(sup, dict):
                    sup_id = str(sup.get("id") or "").strip()
                    if sup_id in spatial_spaces:
                        so_name = str(spatial_spaces[sup_id].get("scene_object") or "").strip()
                        if so_name:
                            scene_object_ids.add(so_name)
                            _record_use("scene_object", so_name, frame_ref, tl)
                            if str(spatial_spaces[sup_id].get("kind") or "").lower() == "vehicle":
                                vehicle_ids.add(so_name)
                                _record_use("vehicle", so_name, frame_ref, tl)
                    elif sup_id in scene_objects:
                        scene_object_ids.add(sup_id)
                        _record_use("scene_object", sup_id, frame_ref, tl)

            # 显式 frame_assets 收集
            fa = unit.get("frame_assets")
            if isinstance(fa, dict):
                bucket = fa.get(flabel) if flabel in ("ff", "lf") else (
                    (fa.get("kfs") or [])[kf_i] if kf_i is not None and kf_i < len(fa.get("kfs") or []) else []
                )
                for a_item in (bucket if isinstance(bucket, list) else ()):
                    if isinstance(a_item, str) and a_item.strip():
                        scene_object_ids.add(a_item.strip())
                        _record_use("scene_object", a_item.strip(), frame_ref, tl)
                    elif isinstance(a_item, dict):
                        aid = str(a_item.get("id") or a_item.get("name") or "").strip()
                        atype = str(a_item.get("type") or a_item.get("asset_type") or "scene_object").strip().lower()
                        if not aid:
                            continue
                        if atype not in KNOWN_ASSET_TYPES:
                            unknown_asset_types.append({
                                "asset_id": aid,
                                "asset_type": atype,
                                "source_frame": frame_ref,
                                "message": f"unrecognized asset_type={atype!r} for {aid!r}",
                            })
                        elif atype == "vehicle":
                            vehicle_ids.add(aid)
                            _record_use("vehicle", aid, frame_ref, tl)
                        elif atype == "scene_object":
                            scene_object_ids.add(aid)
                            _record_use("scene_object", aid, frame_ref, tl)
                        elif atype == "prop":
                            prop_ids.add(aid)
                            _record_use("prop", aid, frame_ref, tl)
                        else:
                            other_registered.setdefault(atype, set()).add(aid)
                            _record_use(atype, aid, frame_ref, tl)

        # scene_objects 词条直接被 unit 文本或 support 命中
        for so_name, so_obj in scene_objects.items():
            if not isinstance(so_obj, dict):
                continue
            if not _entry_allowed_for_active_timelines(so_obj):
                continue
            so_cat = str(so_obj.get("category") or "").strip().lower()
            so_terms = [str(so_name)] + [str(t).strip() for t in (so_obj.get("consistent_terms") or ()) if str(t or "").strip()]
            if any(t in unit_text for t in so_terms):
                scene_object_ids.add(str(so_name))
                _record_use("scene_object", str(so_name), f"shot-{u_idx}:unit", tl)
                if "vehicle" in so_cat or any(k in so_cat for k in ("车", "船", "舟", "轿", "交通")):
                    vehicle_ids.add(str(so_name))
                    _record_use("vehicle", str(so_name), f"shot-{u_idx}:unit", tl)
                elif so_cat and so_cat not in KNOWN_ASSET_TYPES and not any(
                    k in so_cat for k in ("物", "景", "道", "动物", "建")
                ):
                    unknown_asset_types.append({
                        "asset_id": str(so_name),
                        "asset_type": so_cat,
                        "source_frame": f"shot-{u_idx}:unit",
                        "message": f"unrecognized scene_object category={so_cat!r} for {so_name!r}",
                    })

    # 4. 构造结构化导出清单（export_manifest）
    from shared.asset_scale_preflight import check_script_asset_scale_consistency
    scale_report = check_script_asset_scale_consistency(
        {"shots": units, "scene_objects": scene_objects, "spatial_contract": script.get("spatial_contract") or {}},
        props_bank={"props": props_map} if isinstance(props_map, dict) else {},
        scenes_bank={"scenes": scenes_map} if isinstance(scenes_map, dict) else {},
        render_scope_only=False,
    )
    conflicting_assets = {
        str(adj.get("asset_name") or "") for adj in (scale_report.get("scale_adjudications") or ())
    } | {
        str(adj.get("candidate_asset_name") or "") for adj in (scale_report.get("scale_adjudications") or ())
    }

    export_manifest: list[dict] = []
    for (atype, ident), src_frames in sorted(sources_by_asset.items()):
        cand_path: str | None = None
        missing_reason = ""
        spec_digest = ""
        compat_status = "compatible"
        if atype == "prop":
            pdata = props_map.get(ident) if isinstance(props_map, dict) else None
            if isinstance(pdata, dict):
                cand_path = str(pdata.get("image") or "") or None
                spec = project_asset_physical_spec(ident, prop=pdata)
                spec_digest = spec.spec_digest
            else:
                missing_reason = "prop_not_in_bank"
                compat_status = "missing"
            if ident in conflicting_assets:
                compat_status = "incompatible_scale"
            elif not cand_path and not missing_reason:
                missing_reason = "prop_image_missing"
                compat_status = "missing"
        elif atype in ("scene_object", "vehicle"):
            so_data = scene_objects.get(ident) if isinstance(scene_objects, dict) else None
            if isinstance(so_data, dict):
                spec = project_asset_physical_spec(ident, obj=so_data)
                spec_digest = compute_spec_digest(spec.intrinsic)
            if ident in conflicting_assets:
                compat_status = "incompatible_scale"
                missing_reason = "scale_conflict_unadjudicated"
        elif atype == "scene":
            sdata = scenes_map.get(ident) if isinstance(scenes_map, dict) else None
            if isinstance(sdata, dict):
                cand_path = str(sdata.get("wide") or sdata.get("near") or "") or None
                if not cand_path:
                    missing_reason = "scene_image_missing"
                    compat_status = "missing"
            else:
                missing_reason = "scene_not_in_bank"
                compat_status = "missing"
        elif atype == "character":
            cdata = chars_bank_map.get(ident) if isinstance(chars_bank_map, dict) else None
            if isinstance(cdata, dict):
                cand_path = str(cdata.get("portrait") or cdata.get("front") or "") or None
            if not cand_path:
                missing_reason = "portrait_check_required"
                compat_status = "pending_verify"

        needs_generation = compat_status in ("missing", "incompatible_scale")
        export_manifest.append({
            "canonical_id": ident,
            "asset_type": atype,
            "source_frames": list(src_frames),
            "spec_digest": spec_digest,
            "candidate_path": cand_path,
            "missing_reason": missing_reason,
            "compatibility_status": compat_status,
            "needs_generation": needs_generation,
            "timeline_scopes": sorted(timelines_by_asset.get((atype, ident), set())),
        })

    return {
        "scenes": scene_ids,
        "props": prop_ids,
        "characters": char_ids,
        "vehicles": vehicle_ids,
        "scene_objects": scene_object_ids,
        "other_registered": {k: sorted(v) for k, v in other_registered.items()},
        "unknown_asset_types": unknown_asset_types,
        "duplicate_canonical_ids": duplicate_canonical_ids,
        "active_timelines": sorted(active_timelines),
        "excluded_inactive_timelines": inactive_timelines,
        "export_manifest": export_manifest,
    }


def _scoped_asset_identifiers(script: dict, units: list[dict]) -> dict:
    """目标镜头实际引用的全资产范围（单源解析，供导出/plan-only/执行/引用共用）."""
    return resolve_complete_asset_scope(script, units)


def _asset_scope_for_run(script_path: Path, only_indices) -> dict:
    """本次运行允许触发的资产范围（与 --plan-only 同一口径）.

    WP2b（2026-12-10）：真实入口的 `gen_scene_assets(only_identifiers=None)` 会遍历
    **整库**全部场景（含其它章节/其它画风待迁移条目）。2026-12-10 14:49 全量跑
    因此重画了 27 张与本片无关的场景视图，挤占帧预算（计划 scene_assets=0、
    实发 27）。这里始终按**本次脚本实际引用的场景/道具**收窄，使真实资产生成
    与 --plan-only 预测同源；镜头子集（--shots）仍按其单元收窄。
    """
    from shared.vimax_bridge import _units_for_indices

    with open(script_path, "r", encoding="utf-8") as fh:
        script = json.load(fh)
    if only_indices is None:
        units: list[dict] = []
        if isinstance(script.get("hook"), dict):
            units.append(script["hook"])
        units.extend(s for s in (script.get("shots") or []) if isinstance(s, dict))
    else:
        units = _units_for_indices(script, only_indices)
    return _scoped_asset_identifiers(script, units)


class _ConsoleLogger:
    """--plan-only 专用：只打印、不落盘（对 chapter 目录 0 文件改动）."""

    def info(self, msg, *a, **k):
        print(msg)

    def warn(self, msg, *a, **k):
        print(msg)

    def warning(self, msg, *a, **k):
        print(msg)

    def error(self, msg, *a, **k):
        print(msg)


def _plan_frame_state(unit: dict, shot_dir: Path, characters: list,
                      frame_kind: str, *, spatial_context: dict | None = None,
                      force: bool = False) -> str:
    """plan-only 帧缓存判据：文件存在 + 内容哈希匹配（只读，不创建参考表）.

    旧实现只看文件是否存在，导致“改了 prompt 组装但哈希未命中”的旧帧在预检里
    仍显示 cached。这里复用生成链的哈希入口；参考图超上限时不落盘参考表，
    保守退回文件存在性判断。
    """
    from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME
    from shared.vimax_bridge import (
        _collect_frame_refs_for_shot, _get_frame_content_hash,
        _is_action_shot, is_empty_scene,
    )
    from shared.ref_compose import active_image_ref_limit, fit_refs

    idx = int(unit.get("index", 0))
    is_ff = frame_kind == "first_frame"
    path = shot_dir / (FIRST_FRAME_FILENAME if is_ff else LAST_FRAME_FILENAME)
    hash_path = shot_dir / ("frame_hash.txt" if is_ff else "last_frame_hash.txt")
    if not path.is_file():
        return "generate"
    # U7 收口（2026-11-15）：锁保帧防覆写已接入生成链（哈希失配/--force 均保留
    # 原图）——plan 口径同步：锁定且原图可读 ⇒ 真实运行零 POST，报 locked，
    # 不得计入 generate（否则预检账单会虚增待生成量）。
    from shared.vimax_bridge import _frame_is_protected, _validate_frame
    if (_frame_is_protected(unit, path, frame_kind)
            and _validate_frame(str(path))):
        return "locked"
    if force:
        return "generate"
    if not hash_path.is_file():
        return "generate"
    try:
        limit = active_image_ref_limit()
        if is_ff:
            # 与 `_compose_frame_refs_by_category`（生成链首帧）同一组合：分类
            # buckets + fit_refs(tag="ff")；dry_run 只预测路径、不拼图不写报告。
            _ff = _collect_frame_refs_for_shot(
                unit, characters, limit=5, for_frame="首帧",
                return_buckets=True, apply_head_crop=True, create_head_crop=False,
                spatial_context=spatial_context, include_scale_anchor=False)
            refs = fit_refs(_ff["buckets"], limit, shot_dir, "ff",
                            omissions=_ff.get("omissions"), dry_run=True)
        else:
            ff = shot_dir / FIRST_FRAME_FILENAME
            if not ff.is_file():
                return "generate"
            # 与 `gen_shot_frames` 的尾帧完全一致：首帧整图 + 分类 buckets 一次压缩。
            # dry_run 只预测路径、不拼图不落盘；上一轮生成留下的参考表仍在时，
            # 路径与字节摘要与实跑同源，缓存判据不会因组合方式不同而漂移。
            _lf = _collect_frame_refs_for_shot(
                unit, characters, limit=5, for_frame="尾帧",
                return_buckets=True, apply_head_crop=True, create_head_crop=False,
                spatial_context=spatial_context, include_scale_anchor=False)
            buckets = [("frame", [str(ff)])] + list(_lf["buckets"])
            refs = fit_refs(buckets, limit, shot_dir, f"shot{idx}_lf",
                            omissions=_lf.get("omissions"), dry_run=True)
        lock = "no_layout" if (not is_ff or _is_action_shot(unit, characters)) else "layout"
        current = _get_frame_content_hash(
            unit, is_empty_scene(unit, characters), refs,
            lock_kind=lock, characters=characters, frame_kind=frame_kind,
            spatial_context=spatial_context)
        saved = hash_path.read_text(encoding="utf-8").strip()
        return "cached" if current == saved else "generate"
    except Exception:
        # 哈希不可计算时不宣称缓存命中，避免预检低估本次生成量。
        return "generate"


def _report_image_budget() -> dict:
    """报告图片预算门禁的绑定点位（plan-only 也必须看得见）.

    2026-11-14 R6 S07 那个洞有一半是"看不见"：漏传 `STEP02A_IMAGE_BUDGET_TOTAL`
    时输出里没有任何预算字段，护栏是否生效只能靠事后翻账本才发现。这里把
    绑定来源（env / 账本自动发现）、已用/上限/剩余显式写进预检结果。

    用 `describe`（只读、不建锁文件）而不是 `usage`：plan-only 对章目录必须零写入。
    """
    try:
        from shared import post_budget
        return post_budget.describe("image")
    except Exception as exc:                                  # noqa: BLE001
        return {"enabled": False, "error": str(exc)[:300]}


def _plan_scene_prop_assets(scoped: dict, sbank, pbank, *,
                            scene_views: list[str],
                            script: dict | None = None,
                            only_shot_ids: set[int] | None = None,
                            force: bool = False) -> tuple[list[dict], list[dict]]:
    """plan-only 的场景/道具计划：只把当前画风**已核准**的图片算作已有.

    旧实现只看 `wide.png` / `prop.png` 是否存在，切画风后会把盘上旧图算成
    cached、把待生成量报成 0。这里与消费端同源：逐图走
    `resolve_scene()` / `resolve_prop()`；文件存在但标记缺失/异画风时仍计入
    待生成，并在 `reasons` / `reason` 里标出 `legacy_unstamped` /
    `style_mismatch` / `missing`。

    2026-12-09（用户指令）：分时段场景图（`wide_<period>.png` / `near_<period>.png`）
    也必须计入计划——真实入口 `gen_scene_assets` 会为 `_detect_scene_periods`
    命中的时段各发 wide(+near) 请求，旧计划漏计会导致"预检 4 张、实发 6 张"。
    """
    from shared.character_bank import (current_video_style, normalize_video_style,
                                       style_strict)
    from shared.config import SCENE_NEAR_SHOT_ENABLED
    from step02a_frame_gen.asset_gen import _detect_scene_periods

    _cur_style = current_video_style()
    _strict = style_strict()
    scene_plan: list[dict] = []
    for sid in sorted(scoped.get("scenes") or ()):
        scene_dir = sbank.get_asset_dir(sid)
        resolved = sbank.resolve_scene(sid)
        approved = set() if force else (set((resolved.get("images") or {})) if resolved.get("ok") else set())
        rejected = {str(row.get("view")): str(row.get("reason") or "")
                    for row in (resolved.get("rejected") or []) if isinstance(row, dict)}
        to_generate: list[str] = []
        reasons: dict[str, str] = {}
        for view in scene_views:
            if view in approved:
                continue
            to_generate.append(view)
            if force:
                reasons[view] = "forced"
            elif (scene_dir / (view + ".png")).is_file():
                reasons[view] = rejected.get(view) or "unapproved"
            else:
                reasons[view] = "missing"
        # 与 gen_scene_assets 同一判据：时段命中但对应图缺/异画风/未核准 → 要补画。
        entry = sbank.get_scene(sid) or {}
        periods = _detect_scene_periods(sid, entry, script=script, only_shot_ids=only_shot_ids)
        _p_imgs = entry.get("period_images") if isinstance(entry, dict) else {}
        missing_periods: list[str] = []
        for period in periods:
            rec = _p_imgs.get(period) if isinstance(_p_imgs, dict) else None
            rec_style = (normalize_video_style(rec.get("video_style"))
                         if isinstance(rec, dict) and rec.get("video_style") else "")
            style_ok = (not _strict) or (_cur_style and rec_style == _cur_style)
            wide_ok = (isinstance(rec, dict) and rec.get("wide")
                       and Path(rec["wide"]).is_file())
            near_ok = ((not SCENE_NEAR_SHOT_ENABLED)
                       or (isinstance(rec, dict) and rec.get("near")
                           and Path(rec["near"]).is_file()))
            if force or not (style_ok and wide_ok and near_ok):
                missing_periods.append(period)
        for period in missing_periods:
            to_generate.append("wide_" + period)
            if SCENE_NEAR_SHOT_ENABLED:
                to_generate.append("near_" + period)
            reasons["wide_" + period] = "forced" if force else "period_missing"
        scene_plan.append({"scene": sid, "to_generate": to_generate, "reasons": reasons,
                           "missing_periods": missing_periods})

    from step02a_frame_gen.asset_gen import prop_recheck_eligibility

    prop_plan: list[dict] = []
    for pid in sorted(scoped.get("props") or ()):
        elig = prop_recheck_eligibility(pbank, pid, force=force)
        action = elig.get("action")
        reason = str(elig.get("reason") or "")
        if action == "reuse":
            prop_plan.append({
                "prop": pid,
                "to_generate": 0,
                "to_recheck": 0,
                "conditional_regen": 0,
                "to_review": 0,
                "blocked": 0,
                "action": "reuse",
                "reason": "",
            })
        elif action == "recheck":
            prop_plan.append({
                "prop": pid,
                "to_generate": 0,
                "to_recheck": 1,
                "conditional_regen": 1,
                "to_review": 0,
                "blocked": 0,
                "action": "recheck",
                "reason": reason,
            })
        elif action in ("needs_review", "blocked"):
            prop_plan.append({
                "prop": pid,
                "to_generate": 0,
                "to_recheck": 0,
                "conditional_regen": 0,
                "to_review": 1 if action == "needs_review" else 0,
                "blocked": 1 if action == "blocked" else 0,
                "action": action,
                "reason": reason,
            })
        else:
            prop_plan.append({
                "prop": pid,
                "to_generate": 1,
                "to_recheck": 0,
                "conditional_regen": 0,
                "to_review": 0,
                "blocked": 0,
                "action": "generate",
                "reason": reason,
            })
    return scene_plan, prop_plan


# 肖像批次的 POST 上限（含重试）。总预算仍由跨进程账本 step02a_image_budget.json 约束。
PORTRAIT_BATCH_POST_CAP = 8


def _portrait_batch_plan() -> dict:
    """肖像批次将使用的生图参数（预演展示与实跑护栏共用同一口径）."""
    from shared.config import IMAGE_PROVIDER, VOLCENGINE_T2I_MODEL
    return {"image_provider": IMAGE_PROVIDER, "primary_model": VOLCENGINE_T2I_MODEL,
            "fallback_models": [], "post_cap": PORTRAIT_BATCH_POST_CAP,
            "max_attempts": 1, "fail_fast": True}


def _apply_portrait_batch_limits() -> dict:
    """实跑护栏（进程内）：禁用回退模型；单次生成只尝试一次（重试不另开额度）；
    本进程 POST 总数（含失败）不超过批次上限；任一视图失败即中止整批（不静默跳过）。"""
    os.environ["VOLCENGINE_IMAGE_NO_FALLBACK"] = "1"
    os.environ["VOLCENGINE_IMAGE_MAX_ATTEMPTS"] = "1"
    os.environ["STEP02A_FAIL_FAST"] = "1"
    try:
        current = int(os.getenv("VOLCENGINE_IMAGE_MAX_POSTS", "0") or "0")
    except ValueError:
        current = 0
    cap = PORTRAIT_BATCH_POST_CAP if current <= 0 else min(current, PORTRAIT_BATCH_POST_CAP)
    os.environ["VOLCENGINE_IMAGE_MAX_POSTS"] = str(cap)
    return {"fallback_models": [], "post_cap": cap, "max_attempts": 1, "fail_fast": True}


def _portrait_anchor_problem() -> str:
    """肖像建库前的画风锚图前置判据（fail-closed）：缺锚图、画风不符或未锁定一律拒绝。

    返回空串表示可以生成；否则返回拒绝原因。只读：不建目录、不盖章。
    """
    from shared.character_bank import BankLoadError, StyleBank
    from shared.vimax_bridge import _resolve_style_anchor_path
    if not _resolve_style_anchor_path():
        return "当前画风的锚图不可用（style_anchor.png 缺失、画风不符或损坏），拒绝生成肖像"
    bank = StyleBank()
    try:
        bank.load(read_only=True)
    except BankLoadError as exc:
        return f"风格库不可读（{exc.reason}），拒绝生成肖像"
    if not bank.is_locked():
        return "画风锚图未锁定（style_bank.json 的 is_locked 不为 true），拒绝生成肖像"
    return ""


def _is_offscreen_mention(desc_text: str, mention: str) -> bool:
    """Only waive an offscreen, vanished, or attributive-prop mention of the named role."""
    import re
    local_predicate = re.compile(
        r"^\s*(?:[（(]\s*)?(?:(?:仍|始终|现在)\s*)?"
        r"(?:在画外|位于画外|处于画外|画外音|画外[）)]|不出镜|不入镜|未入画|仅有声音|仅声音|OS[）)])",
        re.IGNORECASE,
    )
    vanished_predicate = re.compile(
        r"^\s*(?:的)?(?:身影|人影|背影)?\s*(?:已|已经|早已|彻底)?(?:消失|离场|退场|离去|离开画面|不见踪影|无影无踪)"
    )
    attributive_prop = re.compile(
        r"^\s*(?:提来|带来|拿来|送来|留下|遗落|扔下|递来|所用|佩带|佩戴|穿过|留存)(?:的|之)[\u4e00-\u9fff]{1,8}"
    )
    local_prefix = re.compile(
        r"(?:画外音\s*[:：]?\s*|(?:画外|场外)\s*(?:传来|响起)\s*|只听到)\s*$")
    audible = re.compile(r"^\s*(?:的)?(?:话音|声音|喊声|叫声|说话|说|喊|呼喊|问道|答道)")
    found = False
    for clause in re.split(r"[，、。；！？,;!?\n]", desc_text):
        for hit in re.finditer(re.escape(mention), clause):
            found = True
            before, after = clause[:hit.start()], clause[hit.end():]
            if (
                local_predicate.match(after)
                or vanished_predicate.match(after)
                or attributive_prop.match(after)
            ):
                continue
            if local_prefix.search(before) and (
                audible.match(after) or before.rstrip().endswith((":", "："))
            ):
                continue
            return False
    return found


def check_frame_layout_roster_consistency(
    unit: dict,
    frame_kind: str,
    frame_desc: str,
    characters: list | None,
    *,
    kf_index: int | None = None,
) -> list[dict]:
    """核对单帧描述文本提及的已登记角色/别名是否完整出现在 frame_layouts[frame_kind] 中."""
    if not isinstance(unit, dict) or not str(frame_desc or "").strip():
        return []
    layouts = unit.get("frame_layouts")
    if not isinstance(layouts, dict):
        return []

    from shared.frame_spec import get_frame_spec, is_on_screen

    layout_tokens: set[str] = set()
    offscreen_tokens: set[str] = set()
    short_key = {"first_frame": "ff", "last_frame": "lf", "keyframe": "kfs"}.get(frame_kind, frame_kind)
    raw_bucket = layouts.get(short_key) if short_key in layouts else layouts.get(frame_kind)
    if isinstance(raw_bucket, list):
        entries = get_frame_spec(unit, frame_kind, kf_index=kf_index)
    elif isinstance(raw_bucket, dict):
        entries = raw_bucket.get("characters")
        if not isinstance(entries, list):
            entries = raw_bucket.get("present") or raw_bucket.get("roster") or []
    else:
        return []
    for entry in entries:
        if isinstance(entry, str) and entry.strip():
            layout_tokens.add(entry.strip())
        elif isinstance(entry, dict):
            covered = (entry.get("presence") == "present"
                       and entry.get("visibility_reason") == "occluded"
                       and bool(str(entry.get("occluded_by") or "").strip()))
            visible = entry.get("presence") != "absent" and (is_on_screen(entry) or covered)
            target = layout_tokens if visible else offscreen_tokens
            for k in ("identifier", "id", "name", "character", "label"):
                val = str(entry.get(k) or "").strip()
                if val:
                    target.add(val)

    desc_text = str(frame_desc)
    shot_idx = unit.get("index")
    frame_short = short_key if kf_index is None else f"kf{kf_index}"
    problems: list[dict] = []
    seen_chars: set[str] = set()
    for char in (characters or []):
        if not isinstance(char, dict):
            continue
        names: list[str] = []
        primary = str(char.get("name") or char.get("identifier") or "").strip()
        ident = str(char.get("identifier") or "").strip()
        for cand in [primary, ident, *(char.get("aliases") or [])]:
            s = str(cand or "").strip()
            if len(s) >= 2 and s not in names:
                names.append(s)
        if not names:
            continue
        canon = primary or ident
        if canon in seen_chars:
            continue
        mentioned = [n for n in names if n in desc_text]
        if not mentioned:
            continue
        if any(n in layout_tokens for n in names):
            continue
        if all(_is_offscreen_mention(desc_text, m) for m in mentioned):
            continue
        seen_chars.add(canon)
        reason = ("布局标为画外或离场，但描述未将该角色置于画外"
                  if any(n in offscreen_tokens for n in names)
                  else f"frame_layouts.{frame_kind} 缺失该角色")
        problems.append({
            "code": "frame_layout_roster_mismatch",
            "shot": shot_idx,
            "frame": frame_short,
            "character": canon,
            "mentioned_as": mentioned[0],
            "message": (
                f"第{shot_idx}镜 {frame_short} 描述提及已登记角色「{canon}」"
                f"（命中「{mentioned[0]}」），但{reason}"
            ),
        })
    return problems


def format_product_acceptance_block_message(pq: dict | None) -> str:
    """按 _pq 实际阻断项分类生成 Step02a 验收失败退出文案."""
    pq = pq if isinstance(pq, dict) else {}
    missing = [str(x) for x in (pq.get("missing") or []) if x is not None]
    decode_failed = [str(x) for x in (pq.get("decode_failed") or []) if x is not None]
    counts: dict[str, int] = {}
    details: list[str] = []

    if missing:
        counts["missing"] = len(missing)
        details.append("missing=" + ",".join(missing[:6]) + ("..." if len(missing) > 6 else ""))
    if decode_failed:
        counts["decode_failed"] = len(decode_failed)
        details.append("decode_failed=" + ",".join(decode_failed[:6])
                       + ("..." if len(decode_failed) > 6 else ""))

    outputs = pq.get("outputs") if isinstance(pq.get("outputs"), dict) else {}
    for shot_key, entry in sorted(
        outputs.items(),
        key=lambda kv: (int(kv[0]) if str(kv[0]).isdigit() else 999999, str(kv[0])),
    ):
        if not isinstance(entry, dict):
            continue
        qc_states = entry.get("qc_states") if isinstance(entry.get("qc_states"), dict) else {}
        for fk, st in qc_states.items():
            if not isinstance(st, dict):
                continue
            status = str(st.get("status") or "").strip()
            reason = str(st.get("reason") or "").strip()
            if status in ("qc_needs_review", "qc_stale", "qc_rejected",
                          "qc_call_failed", "qc_not_run"):
                counts[status] = counts.get(status, 0) + 1
                if len(details) < 10:
                    details.append(f"{shot_key}_{fk}:{status}" + (f"({reason})" if reason else ""))
            if reason == "request_snapshot_shot_mismatch" or "request_snapshot_shot_mismatch" in reason:
                counts["request_snapshot_shot_mismatch"] = (
                    counts.get("request_snapshot_shot_mismatch", 0) + 1
                )

    for br in (pq.get("blocking_reasons") or []):
        s = str(br or "").strip()
        if not s:
            continue
        if "request_snapshot_shot_mismatch" in s and "request_snapshot_shot_mismatch" not in counts:
            counts["request_snapshot_shot_mismatch"] = 1
        if len(details) < 10 and s not in details:
            details.append(s[:120])

    if not counts:
        return f"[IMAGE-PRODUCT] BLOCK：验收未通过（status={pq.get('status')!r}），按失败退出"
    summary = ", ".join(f"{k}={v}" for k, v in counts.items())
    detail_str = ("；明细：" + "；".join(details)) if details else ""
    return f"[IMAGE-PRODUCT] BLOCK（{summary}）{detail_str}，按失败退出"


def _plan_only_report(script: dict, work_dir: Path, only_indices, frames,
                      scope: dict | None = None, *, portraits_only: bool = False,
                      force: bool = False) -> dict:
    """零网络账单预检：列出本次会生成多少张肖像/场景/道具/分镜帧.

    计数口径：场景/道具按逐图画风判据（`resolve_scene`/`resolve_prop`），肖像按文件存在性；分镜帧按“文件存在 + 内容哈希匹配”
    判断（与生成器缓存判据一致），哈希不匹配的旧帧计为 generate；
    **锁保帧**（.lock_frame 且原图可读）计为 locked——真实运行零 POST
    （U7 收口：防覆写护栏保证哈希失配/--force 不重画锁保原图）。参考图超
    模型上限时不落盘参考表，保守退回文件存在性判断。
    """
    from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME
    from shared.assets_bank import PropAssetsBank, SceneAssetsBank
    from shared.character_bank import CharacterBank
    from shared.frame_world_projection import build_step02a_spatial_context as build_spatial_context
    _spatial_ctx = build_spatial_context(script)
    from shared.config import SCENE_NEAR_SHOT_ENABLED
    from shared.vimax_bridge import _augment_portrait_characters, _characters_in_units, _units_for_indices

    if only_indices is not None:
        units = _units_for_indices(script, only_indices)
    else:
        units = ([script["hook"]] if isinstance(script.get("hook"), dict) else []) + \
                [s for s in (script.get("shots") or []) if isinstance(s, dict)]

    _all_chars = _augment_portrait_characters(script)
    characters = _characters_in_units(_all_chars, units) \
        if only_indices is not None else _all_chars
    bank = CharacterBank()
    bank_error = ""
    try:
        bank.load(read_only=True)    # S02：预检不建目录；损坏/非法结构显式记录
    except Exception as _exc:        # noqa: BLE001 - 兼容结构化 BankLoadError
        bank_error = f"{getattr(_exc, 'reason', 'load_error')}: {_exc}"
    portraits = []
    for char in characters:
        ident = str(char.get("identifier") or "")
        if not ident:
            continue
        resolved = (bank.resolve_portraits(ident) if not bank_error
                    else {"ok": False, "portraits": {}})
        allowed = dict(resolved.get("portraits") or {})
        have = set()
        for view in ("base", "side", "back", "face"):
            path = str((allowed.get(view) or {}).get("path") or "")
            if path and Path(path).is_file():
                have.add(view)
        # 与真实执行同一规则（paths_and_cache._generate_missing_portraits）：
        # 基础图不可用时，侧/背/面全部按新基础图重做，已有视图不保留。
        if "base" not in have:
            have = set()
        portraits.append({"character": ident,
                          "cached": sorted(have),
                          "to_generate": [v for v in ("base", "side", "back", "face")
                                          if v not in have]})

    scoped = _scoped_asset_identifiers(script, units)
    sbank = SceneAssetsBank()
    sbank.load(read_only=True)
    pbank = PropAssetsBank()
    pbank.load(read_only=True)
    views = ["wide"] + (["near", "side"] if SCENE_NEAR_SHOT_ENABLED else [])
    if portraits_only:
        # --portraits-only：场景/道具/分镜帧不进入计划，计数与写入清单都不包含它们。
        scene_plan, prop_plan = [], []
    else:
        scene_plan, prop_plan = _plan_scene_prop_assets(
            scoped, sbank, pbank, scene_views=views, script=script,
            only_shot_ids=only_indices, force=force)

    frame_plan = []
    # 哈希必须用与生成链相同的完整角色表；characters 变量按 --shots 过滤过，
    # 只用于肖像计划，不能拿来做帧哈希。
    _hash_characters = list(script.get("characters") or [])
    for unit in ([] if portraits_only else units):
        idx = int(unit.get("index", 0))
        shot_dir = Path(work_dir) / "shots" / str(idx)
        row = {"shot": idx}
        want_ff = frames is None or "ff" in frames
        want_lf = frames is None or "lf" in frames
        want_kf = frames is None or any(str(f).startswith("kf") for f in frames)
        if want_ff:
            row["ff"] = _plan_frame_state(unit, shot_dir, _hash_characters, "first_frame",
                                            spatial_context=_spatial_ctx, force=force)
        if want_lf:
            row["lf"] = _plan_frame_state(unit, shot_dir, _hash_characters, "last_frame",
                                            spatial_context=_spatial_ctx, force=force)
        if want_kf:
            expected = sum(1 for k in (unit.get("keyframes") or [])
                           if isinstance(k, dict) and str(k.get("desc") or "").strip())
            kf_files = list(shot_dir.glob("keyframe_*.png"))
            if force:
                from shared.vimax_bridge import _frame_is_protected, _validate_frame
                cached = sum(
                    1 for kf_p in kf_files
                    if _frame_is_protected(unit, kf_p, "keyframe") and _validate_frame(str(kf_p))
                )
            else:
                cached = len(kf_files)
            row["kf"] = {"expected": expected, "cached": cached}
        frame_plan.append(row)

    frames_to_gen = sum(1 for row in frame_plan for key in ("ff", "lf")
                        if row.get(key) == "generate")
    kf_to_gen = sum(max(0, (row.get("kf") or {}).get("expected", 0) - (row.get("kf") or {}).get("cached", 0))
                    for row in frame_plan)
    total = (sum(len(p["to_generate"]) for p in portraits)
             + sum(len(s["to_generate"]) for s in scene_plan)
             + sum(p["to_generate"] for p in prop_plan)
             + frames_to_gen + kf_to_gen)
    # S22-4：--plan-only 必须把"实跑会写哪些文件"完整列出（含共享注册表），
    # 便于在授权前核对写入范围。
    from shared.paths import chapter_dir as _chapter_dir
    from shared.paths import global_dir as _global_dir
    _writes: list = []
    for _p in portraits:
        for _view in _p["to_generate"]:
            _writes.append(str(bank.get_portrait_dir(_p["character"]) / ("%s.png" % _view)))
    _writes.append(str(_global_dir() / "characters_bank" / "characters_bank.json"))
    for _scene_row in scene_plan:
        _sdir = sbank.get_asset_dir(_scene_row["scene"])
        for _name in _scene_row["to_generate"]:
            _writes.append(str(_sdir / ("%s.png" % _name)))
    for _row in frame_plan:
        _sd = work_dir / "shots" / str(_row["shot"])
        if _row.get("ff") == "generate":
            _writes.append(str(_sd / FIRST_FRAME_FILENAME))
        if _row.get("lf") == "generate":
            _writes.append(str(_sd / LAST_FRAME_FILENAME))
        _writes.extend([str(_sd / "frame_hash.txt"), str(_sd / "last_frame_hash.txt"),
                        str(_sd / "shot_description.json")])
    _writes.extend([str(work_dir / "character_portraits_registry.json"),
                    str(work_dir / "characters.json"),
                    str(_chapter_dir() / "step02a.log")])
    if not portraits_only:
        # 产品验收与提示词质量报告只在完整运行（含帧）时写出。
        _writes.extend([str(_chapter_dir() / "step02a_quality.json"),
                        str(_chapter_dir() / "step02a_prompt_quality.json")])
    # S04：预检输出**组装阶段**文本（与生成共用 compose_frame_prompt）；
    # 适配器之后还会追加参考图说明/锁图指令，不能宣称这是最终发送文本。
    assembled_prompts: dict = {}
    prompt_problems: list = []
    try:
        from shared.vimax_bridge import compose_frame_prompt
        for _u in ([] if portraits_only else units):
            _idx = int(_u.get("index", 0))
            _entry: dict = {}
            for _kind, _field in (("first_frame", "ff"), ("last_frame", "lf")):
                _desc_key = "lf_desc" if _kind == "last_frame" else "ff_desc"
                _raw_desc = _u.get(_desc_key)
                if not _raw_desc:
                    continue
                if frames is None or _field in frames:
                    prompt_problems.extend(
                        check_frame_layout_roster_consistency(
                            _u, _kind, str(_raw_desc), _hash_characters))
                try:
                    _entry[_field] = compose_frame_prompt(
                        _u, characters, _kind, spatial_context=_spatial_ctx)
                except Exception as _exc:  # noqa: BLE001 - 单帧失败不拖垮整份预检
                    _entry[_field + "_error"] = str(_exc)[:500]
                    prompt_problems.append({"shot": _idx, "frame": _field,
                                            "message": str(_exc)[:500]})
            if frames is None or any(str(f).startswith("kf") for f in frames):
                from shared.video_media_plan import kf_consumption_enabled

                policy = (scope or {}).get("media_policy")
                if frames is not None or kf_consumption_enabled(policy):
                    for k, layout in enumerate(_u.get("keyframes") or []):
                        if not isinstance(layout, dict) or not layout.get("desc"):
                            continue
                        label = f"kf{k}"
                        if frames is not None and label not in frames and "kf" not in frames:
                            continue
                        prompt_problems.extend(check_frame_layout_roster_consistency(
                            _u, "keyframe", str(layout["desc"]), _hash_characters, kf_index=k))
            if _entry:
                assembled_prompts[str(_idx)] = _entry
    except Exception as _exc:  # noqa: BLE001 - 预检失败要显式报出，不静默
        assembled_prompts = {"error": str(_exc)}
        prompt_problems.append({"shot": None, "frame": None, "message": str(_exc)[:500]})
    visual_plan: dict = {}
    plan_issues: list = []
    if scope:
        try:
            from step02a_frame_gen.execution_plan import (
                build_visual_plan, validate_plan_identity,
            )
            visual_plan = build_visual_plan(
                script, scope=scope, only_indices=only_indices, frames=frames,
                props_bank=getattr(pbank, "_data", None),
                scenes_bank=getattr(sbank, "_data", None),
            )
            plan_issues = validate_plan_identity(visual_plan, script, scope=scope)
        except Exception as exc:  # noqa: BLE001 - 预检失败必须显式报出，不静默
            visual_plan = {"schema": "step02a.visual_plan.v1", "status": "blocked",
                           "error": str(exc)[:1000]}
            plan_issues = [{"code": "visual_plan_build_failed",
                            "severity": "reject", "path": "visual_plan",
                            "message": str(exc)[:1000]}]

    # S5（S7-PRE P2）：传入实际解析的参考图库（props_bank / scenes_bank）与最终组装提示词
    # 执行 0 模型调用物理尺度与形制一致性预检；硬冲突阻断，待核验单独记录。
    from shared.asset_scale_preflight import (
        check_script_asset_scale_consistency,
        scope_script_for_preflight,
    )

    _flat_assembled_prompts: dict[tuple[int, str], str] = {}
    if isinstance(assembled_prompts, dict):
        for _s_key, _s_entry in assembled_prompts.items():
            if not str(_s_key).isdigit() or not isinstance(_s_entry, dict):
                continue
            for _fk, _pt in _s_entry.items():
                if not str(_fk).endswith("_error") and isinstance(_pt, str) and _pt.strip():
                    _flat_assembled_prompts[(int(_s_key), str(_fk))] = _pt
    for _vp_frame in (visual_plan.get("frames") or []):
        if isinstance(_vp_frame, dict) and _vp_frame.get("shot_index") is not None and _vp_frame.get("prompt"):
            _k = (int(_vp_frame["shot_index"]), str(_vp_frame.get("frame") or ""))
            if _k[1] and _k not in _flat_assembled_prompts:
                _flat_assembled_prompts[_k] = str(_vp_frame["prompt"])
    _asset_scale_preflight = check_script_asset_scale_consistency(
        scope_script_for_preflight(script, only_indices),
        props_bank=getattr(pbank, "_data", None),
        scenes_bank=getattr(sbank, "_data", None),
        assembled_prompts=_flat_assembled_prompts,
        render_scope_only=True,
    )

    pre_shot_asset_gate: dict = {}
    try:
        from step02a_frame_gen.execution_plan import check_pre_shot_asset_gate
        pre_shot_asset_gate = check_pre_shot_asset_gate(
            script, only_indices=only_indices, frames=frames,
        )
    except Exception as exc:  # noqa: BLE001
        pre_shot_asset_gate = {"status": "error", "error": str(exc)[:500]}

    from shared.frame_spec import scale_plan_issues as _scale_plan_issues
    _scale_issues = [i for i in _scale_plan_issues(script.get("shots") or [])
                     if not only_indices or i.get("shot") in only_indices]
    from shared.publish_txn import check_stale_prior_handoff
    _ch_for_stale = work_dir.parent if work_dir.name == "vimax_working" else work_dir
    _stale_handoff = check_stale_prior_handoff(_ch_for_stale)
    # 预算校验与真实发送同源：计划张数（含分时段资产图）必须落在剩余额度内，
    # 否则实跑会在第一张超额 POST 上被熔断——预检阶段就要看见。
    _budget = _report_image_budget()
    _budget_check: dict = {"planned": total, "status": "ok", "message": ""}
    if _budget.get("error"):
        _budget_check.update(status="blocked",
                             message="预算配置无效：%s" % str(_budget["error"])[:200])
    elif not _budget.get("enabled"):
        _budget_check.update(
            status="blocked",
            message="未启用图片预算门禁：实跑入口会拒绝付费请求（除非显式 --allow-unbounded-budget）")
    elif _budget.get("remaining") is not None and total > int(_budget["remaining"]):
        _budget_check.update(status="exceeded",
                             message="计划 %d 张 > 剩余 %d 张" % (total, int(_budget["remaining"])))
    # P0（2026-12-11）：同场景相邻镜头切点衔接预检（纯离线；只读首/尾帧 sidecar）。
    _cut_warnings: list = []
    _cut_error = ""
    try:
        from shared.video_media_plan import cut_continuity_warnings
        _cut_warnings = cut_continuity_warnings(
            script, shots_dir=Path(work_dir) / "shots",
            only_shot_ids=only_indices if only_indices is not None else None)
    except Exception as _cut_exc:                            # noqa: BLE001
        # 预检本身失败不改变可生成性；显式记录错误，供报告读者区分
        # 「无断链」与「没检成」。
        _cut_error = str(_cut_exc)[:300]
    _report = {
        "schema": "step02a.plan/1",
        "mode": "portraits_only" if portraits_only else "full",
        "anchor_problem": _portrait_anchor_problem() if portraits_only else None,
        "image_batch": _portrait_batch_plan() if portraits_only else None,
        "model_sends": 0,
        "shots": sorted(int(u.get("index", 0)) for u in units),
        # 景别校验（SC2）：预演与实跑使用同一判据；只有非法枚举为 error
        "scale_issues": _scale_issues,
        "frames_requested": sorted(frames) if frames is not None else "default",
        "portraits": portraits,
        "scene_assets": scene_plan,
        "prop_assets": prop_plan,
        "shot_frames": frame_plan,
        "totals": {
            "portraits": sum(len(p["to_generate"]) for p in portraits),
            "scene_assets": sum(len(s["to_generate"]) for s in scene_plan),
            "prop_assets": sum(p["to_generate"] for p in prop_plan),
            "prop_assets_recheck": sum(p.get("to_recheck", 0) for p in prop_plan),
            "prop_assets_conditional_regen": sum(p.get("conditional_regen", 0) for p in prop_plan),
            "prop_assets_needs_review": sum(p.get("to_review", 0) for p in prop_plan),
            "prop_assets_blocked": sum(p.get("blocked", 0) for p in prop_plan),
            "shot_frames": frames_to_gen,
            "keyframes": kf_to_gen,
            "images_total": total,
        },
        "writes": _writes,
        "image_budget": _budget,
        "image_budget_check": _budget_check,
        "assembled_prompts": assembled_prompts,
        "prompt_stage": "assembled_pre_adapter",
        "prompt_preflight": {"status": "blocked" if prompt_problems else "ok",
                             "problems": prompt_problems},
        "asset_scale_preflight": _asset_scale_preflight,
        "pre_shot_asset_gate": pre_shot_asset_gate,
        "asset_bank_error": bank_error or None,
        "visual_plan": visual_plan,
        "visual_plan_status": visual_plan.get("status", "blocked"),
        "visual_plan_issues": plan_issues,
        "execution_binding": visual_plan.get("execution_binding"),
        "cut_continuity_warnings": _cut_warnings,
        "cut_continuity_error": _cut_error or None,
        "note": "分镜帧按文件存在 + 内容哈希判断；哈希不匹配的旧帧计为 generate；"
                "锁保帧（.lock_frame）计为 locked（真实运行保留原图，零 POST）",
    }
    if _stale_handoff is not None:
        import warnings as _warnings
        _warnings.warn(_stale_handoff["message"], UserWarning, stacklevel=2)
        _report["warnings"] = [_stale_handoff]
        _report["stale_prior_handoff"] = _stale_handoff
    return _report


def _plan_only_log_isolated(func):
    """plan-only 全程使用临时日志根；异常/SystemExit 也恢复原上下文."""
    import functools
    import sys

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if "--plan-only" in sys.argv:
            import os
            from shared.log_utils import isolated_log_context
            previous_step01 = os.environ.get("STEP01_LOG_PATH")
            with isolated_log_context() as log_dir:
                os.environ["STEP01_LOG_PATH"] = str(Path(log_dir) / "step01.log")
                try:
                    return func(*args, **kwargs)
                finally:
                    if previous_step01 is None:
                        os.environ.pop("STEP01_LOG_PATH", None)
                    else:
                        os.environ["STEP01_LOG_PATH"] = previous_step01
        return func(*args, **kwargs)

    return wrapper


@_plan_only_log_isolated
def main(ctx=None):
    import argparse
    import json
    from shared.paths import script_file, vimax_working_dir as wd
    from shared.run_scope import (add_scope_arguments, apply_scope, scope_log_line,
                                  step01_hint as _step01_hint)
    # 2026-11-28 O3：统一运行上下文（未传时 from_env）。安装后 step02a 的日志/JSON
    # 写入受 `read_only` 物理保护；画幅/时长/画风等调用时读取的键按上下文生效。
    from shared.run_context import bind as _bind_run_context
    ctx = _bind_run_context(ctx)

    parser = argparse.ArgumentParser(description="step02a 帧图片生成")
    parser.add_argument("--shots", "-s", default=None,
                        help="只生成指定镜头（逗号分隔，支持区间），如 3,5-7,9；默认全部")
    parser.add_argument("--force", "-f", action="store_true",
                        help="忽略缓存强制重生成")
    frame_grp = parser.add_mutually_exclusive_group()
    frame_grp.add_argument("--all-frames", action="store_true",
                           help="对指定分镜一次性生成全部图片（首帧+尾帧+全部关键帧）；"
                                "调试整镜视觉检查用")
    frame_grp.add_argument("--frames", default=None,
                           help="只生成指定图片类型（逗号分隔）：ff=首帧, lf=尾帧, "
                                "kf=全部关键帧, kf0/kf1...=指定关键帧；默认=Mode A/B 行为")
    parser.add_argument("--concurrency", "-c", type=int, default=None,
                        help="镜头级并发数（默认读 STEP02A_CONCURRENCY env，缺省 3；"
                             "1=串行旧行为）。图片供应商限速由 KeyScheduler 独立保证")
    parser.add_argument("--plan-only", action="store_true",
                        help="零网络账单预检：只打印本次将生成的肖像/场景/道具/帧张数，"
                             "不发任何生成请求")
    parser.add_argument("--allow-unbounded-budget", action="store_true",
                        help="显式接受无上限花费：未设 STEP02A_IMAGE_BUDGET_TOTAL>0 时"
                             "仍允许付费发送（默认拒绝裸奔）")
    parser.add_argument("--portraits-only", action="store_true",
                        help="只建角色肖像（缺失或 legacy_unstamped 的视图）；不生成场景、道具与分镜帧。"
                             "已按当前画风盖章的肖像不重复生成。可与 --plan-only 组合")
    parser.add_argument("--assets-only", action="store_true",
                        help="只生成显式列出的场景/道具资产（--asset-ids），不生成分镜帧")
    parser.add_argument("--asset-ids", default="",
                        help="--assets-only 的资产名（逗号分隔，须为本章场景或道具）")
    parser.add_argument("--plan-out", default=None,
                        help="把候选 visual_plan.json 写到显式路径（plan-only 与真实入口共用）")
    parser.add_argument("--verify-only", action="store_true",
                        help="零生成/零视觉 QC：按锁定且通过 QC 的资产重建并合并产品验收报告")
    parser.add_argument("--recheck-failed-qc", action="store_true",
                        help="零生图 POST：只读扫描并重检处于 qc_call_failed 状态的已生成帧")
    parser.add_argument("--recheck-qc-rules", action="store_true",
                        help="仅重验 compare_v2 规则过期的既有帧（需要 --shots；可能消耗视觉 QC 调用，不生图）")
    parser.add_argument("--verify-shots", default="1,2",
                        help="--verify-only 的镜头范围（默认 1,2）")
    parser.add_argument("--verify-policies", default="1:auto,2:first_only",
                        help="--verify-only 的逐镜策略，如 1:auto,2:first_only")
    parser.add_argument("--style-anchor-only", action="store_true",
                        help="只生成 1 张全局风格锚点（纯空镜，无人物）并锁入当前画风的 style_bank；"
                             "备份旧 style_bank 后替换。可与 --plan-only 组合（零请求预演）")
    parser.add_argument("--anchor-prompt", default=None,
                        help="--style-anchor-only 的环境描述（不含人物）；缺省用通用空镜描述")
    add_scope_arguments(parser)
    args = parser.parse_args()
    if (args.recheck_failed_qc or args.recheck_qc_rules) and args.plan_only:
        parser.error("QC 重验可能调用视觉模型，不能与 --plan-only 同用")
    if args.recheck_qc_rules and (not args.shots or args.verify_only or args.recheck_failed_qc
                                  or args.portraits_only or args.assets_only or args.style_anchor_only):
        parser.error("--recheck-qc-rules 需要 --shots，不能与其它工作模式同用")
    if args.style_anchor_only and (args.portraits_only or args.assets_only or args.verify_only
                                   or args.recheck_failed_qc or args.frames or args.all_frames
                                   or args.shots):
        parser.error("--style-anchor-only 只生成锚点，不能与 --portraits-only / --assets-only / "
                     "--verify-only / --recheck-failed-qc / --frames / --all-frames / --shots 同用")
    if args.portraits_only and (args.frames or args.all_frames):
        parser.error("--portraits-only 只建肖像，不能与 --frames / --all-frames 同用")
    if args.assets_only and (args.portraits_only or args.frames or args.all_frames or args.shots):
        parser.error("--assets-only 不能与 --portraits-only / --frames / --all-frames / --shots 同用")
    if args.assets_only and not str(args.asset_ids or "").strip():
        parser.error("--assets-only 必须用 --asset-ids 显式列出资产名")
    if args.assets_only and args.plan_only:
        parser.error("--assets-only 与 --plan-only 不能同用（预演不生成资产）")

    # 运行范围必须在 script_file()/chapter_dir() 之前生效（本入口的章级路径全部惰性解析）
    scope = apply_scope(args.chapter, args.book, args.book_name)

    # 2026-11-28 O1：跨键配置一致性预检（默认只记录；CONFIG_GUARD_STRICT=1 时 error 阻断）
    from shared.env_guard import assert_config_consistent
    assert_config_consistent(stage="step02a")

    if args.style_anchor_only:
        from step02a_frame_gen.asset_gen import gen_style_anchor_only
        anchor_report = asyncio.run(gen_style_anchor_only(args.anchor_prompt,
                                                          plan_only=args.plan_only))
        print(json.dumps(anchor_report, ensure_ascii=False, indent=2))
        return

    # plan-only 的日志隔离由 `_plan_only_log_isolated` 从进入 `main()` 起覆盖：
    # 不在这里按 `is None` 条件设置，避免继承到正式目录的旧上下文。
    only_indices = parse_shot_selector(args.shots)

    # 帧选择解析：--all-frames=全部帧；--frames=精确选择；均未给=默认 Mode A/B
    if args.all_frames:
        frames = {"ff", "lf", "kf"}
    elif args.frames:
        frames = parse_frame_selector(args.frames)
    else:
        frames = None

    # 未显式指定帧类型时，按当前视频模型是否消费关键帧决定默认集合
    # （gen_all_frames 对 None 也会用 default_frame_selection 兜底）
    frames = _default_frames(frames, args.all_frames)
    script_path = script_file()
    work_dir = wd()

    if args.recheck_failed_qc or args.recheck_qc_rules:
        from step02a_frame_gen.verify_acceptance import run_recheck_failed_qc
        raise SystemExit(run_recheck_failed_qc(
            script_path, work_dir,
            shots=only_indices,
            frames=parse_frame_selector(args.frames) if args.frames else ({"ff", "lf", "kf"} if args.all_frames else None),
            rules_only=args.recheck_qc_rules,
        ))

    if getattr(args, "verify_only", False):
        from step02a_frame_gen.verify_acceptance import run_verify_only
        _policies = {}
        for part in str(args.verify_policies or "").split(","):
            if ":" not in part:
                continue
            _k, _v = part.split(":", 1)
            try:
                _policies[int(_k)] = _v.strip()
            except ValueError:
                continue
        raise SystemExit(run_verify_only(
            script_path, work_dir,
            shots=parse_shot_selector(args.verify_shots),
            policies=_policies))

    logger = (_ConsoleLogger() if args.plan_only
              else get_logger(resolve_log_file("step02a.log"), console_level="INFO"))
    logger.info(f"[INFO] {scope_log_line(scope)}")
    # 缺 step01 产物时说清楚是**哪一章**缺、该跑什么命令：裸 FileNotFoundError 会被
    # 当成"路径写错"，与真正的原因——该章还没跑出 COMMITTED 的 script_result.json——无关。
    if not script_path.exists():
        logger.error(
            f"[ERROR] {script_path} 不存在：chapter_{scope['chapter']:03d} 还没有 step01 产物。"
            f"先跑：{_step01_hint(scope)}")
        raise SystemExit(2)
    # Step02a owns image-prompt validation. Seedream/Qwen image constraints
    # are checked against the image fields before any frame generation.
    try:
        from step02a_frame_gen.image_prompt_quality import collect_image_prompt_quality
        from shared.quality_gate import (require_semantic_gate,
                                         verify_step01_commit_manifest)
        with open(script_path, "r", encoding="utf-8") as _sf:
            _script_for_qa = json.load(_sf)
        require_semantic_gate(
            chapter_dir() / "step01_quality.json",
            chapter_dir() / "step01_audit.json",
            _script_for_qa,
            stage="step01",
        )
        # v6.103（总计划阶段 4）：三份产物还必须属于**同一个提交批次**——
        # 逐个文件检查 revision 只能证明「每份都对得上当前 script」，证明不了
        # 「它们是同一次提交写出来的」。manifest 缺失 / 状态非 COMMITTED /
        # 任一摘要不符，一律 fail-closed（step01 BLOCK 时不写新产物，只写
        # BLOCK manifest，下游因此不会带着未解决的 blocking 继续生图）。
        # A1/K02：按**本次运行实际会消费中间关键帧的镜头集合**判 K02，而不是只看
        # 全局 VIDEO_MEDIA_POLICY 是否等于 reference（auto 且模型支持参考图时同样
        # 会消费 kf，旧短路会放行）。逐镜策略与 Step02b 运行时同源解析。
        # 2026-12-06 复核 P2：`--shots` 子集运行必须与 Step02b（`only_indices` 已在
        # 同一位置解析）口径一致——不裁剪时「只跑镜 1」会按整章解析，别处缺策略/
        # 未闭合的 kf_advisory 会让子集启动即拒。不传 `--shots` 时 `only_indices`
        # 为 None，整章硬拒行为不变。
        from shared.quality_gate import QualityGateError
        from shared.video_media_plan import (active_media_policy_source,
                                             resolve_effective_kf_consuming_shots)
        try:
            _kf_consuming_context = resolve_effective_kf_consuming_shots(
                _script_for_qa,
                policy_source=active_media_policy_source(),
                only_shot_ids=only_indices,
            )
        except ValueError as _kf_ctx_err:
            raise QualityGateError(
                f"kf_consuming_policy_invalid: 无法解析本次运行的逐镜素材策略"
                f"（{_kf_ctx_err}）") from None
        _commit_manifest = verify_step01_commit_manifest(
            chapter_dir(), _script_for_qa, stage="step02a",
            expected_chapter=scope["chapter"],
            kf_consuming_context=_kf_consuming_context)
        from shared.publish_txn import check_stale_prior_handoff
        _stale_handoff = check_stale_prior_handoff(chapter_dir(), _commit_manifest)
        if _stale_handoff is not None:
            # WP3 G4b：前章交接状态与 revision/摘要/规则指纹不一致 = 付费入口硬阻断
            # （plan-only 仍只告警，用于离线暴露问题；不得静默放行下游生成）。
            _hard_stale = (bool(_stale_handoff.get("blocking"))
                           or str(_stale_handoff.get("severity") or "") == "hard")
            if _hard_stale and not args.plan_only:
                from shared.quality_gate import QualityGateError
                raise QualityGateError(
                    "前章交接状态过期/未绑定，禁止付费生成（%s）：%s" % (
                        _stale_handoff.get("code") or "stale_prior_handoff",
                        _stale_handoff.get("message") or ""))
            import warnings as _warnings
            _warnings.warn(_stale_handoff["message"], UserWarning, stacklevel=2)
            logger.warn(f"[WARN] {_stale_handoff['message']}")
        _iq = collect_image_prompt_quality(_script_for_qa, write=not args.plan_only)
        logger.info(f"[IMAGE-QA] warnings: {_iq.get('warning_count', 0)}")
    except Exception as e:
        logger.error(f"[IMAGE-QA] upstream quality gate failed: {e}")
        raise

    if args.plan_only:
        with open(script_path, "r", encoding="utf-8") as _sf_plan:
            _script_plan = json.load(_sf_plan)
        _report = _plan_only_report(_script_plan, work_dir, only_indices, frames,
                                    scope=scope, portraits_only=args.portraits_only,
                                    force=bool(args.force))
        print(json.dumps(_report, ensure_ascii=False, indent=2))
        if args.plan_out:
            from step02a_frame_gen.execution_plan import write_visual_plan
            _target = write_visual_plan(_report["visual_plan"], Path(args.plan_out))
            logger.info(f"[PLAN] 候选画面计划已写出: {_target}")
        if (_report.get("prompt_preflight") or {}).get("status") == "blocked" \
                or (_report.get("asset_scale_preflight") or {}).get("hard_count", 0) > 0 \
                or _report.get("visual_plan_status") == "blocked":
            raise SystemExit(2)
        if (_report.get("image_budget_check") or {}).get("status") in ("exceeded", "blocked"):
            logger.error("[BUDGET] %s" % _report["image_budget_check"].get("message"))
            raise SystemExit(2)
        return

    # 2026-12-09（用户指令）：付费入口默认拒绝"无预算裸奔"——未设
    # STEP02A_IMAGE_BUDGET_TOTAL>0 且没有 --allow-unbounded-budget 时，任何
    # 肖像/资产/分镜帧请求都不发。plan-only / verify-only 已在上面提前返回。
    from shared import post_budget as _post_budget
    try:
        _budget_info = _post_budget.require_budget(
            "image", allow_unbounded_flag=bool(args.allow_unbounded_budget))
    except _post_budget.PostBudgetExhausted as _budget_err:
        logger.error(f"[BUDGET] {_budget_err}")
        raise SystemExit(2)
    logger.info(f"[BUDGET] image enabled={_budget_info.get('enabled')} "
                f"limit={_budget_info.get('limit')} used={_budget_info.get('used')} "
                f"remaining={_budget_info.get('remaining')} "
                f"source={_budget_info.get('source')}")

    logger.info(f"[INFO] step02a_frame_gen start")
    logger.info(f"  script: {script_path}")
    logger.info(f"  output: {work_dir / 'shots'}")
    if only_indices is not None:
        logger.info(f"  shots:  {sorted(only_indices)} (指定镜头)")
    if args.force:
        logger.info(f"  force:  True (忽略缓存)")
    if frames is not None:
        logger.info(f"  frames: {sorted(frames)} (指定图片类型)")

    # S03：真实入口与 plan-only 共用同一套画面计划构建；发送前重验输入身份，
    # 阻塞项一律不进入生成。计划落在 vimax 工作目录（非 Step01 正式产物）。
    from step02a_frame_gen.execution_plan import (
        build_visual_plan, validate_plan_identity, write_visual_plan,
    )
    _visual_plan = build_visual_plan(
        _script_for_qa, scope=scope, only_indices=only_indices, frames=frames)
    _vp_scale = _visual_plan.get("asset_scale_preflight") or {}
    if _vp_scale.get("advisory_count", 0) > 0:
        logger.info(
            f"[SCALE-PREFLIGHT] Step02a 资产尺度预检 advisory={_vp_scale['advisory_count']}（不阻断生成）"
        )
    _plan_issues = validate_plan_identity(_visual_plan, _script_for_qa, scope=scope)
    # SC2：景别与实体相容（0 LLM）；只阻断本次请求范围内的 error（如 SCALE_ENTITY_CONFLICT）
    from shared.frame_spec import scale_plan_issues
    _scale_errors = [i for i in scale_plan_issues(_script_for_qa.get("shots") or [])
                     if i.get("severity") == "error"
                     and (not only_indices or i.get("shot") in only_indices)]
    _plan_issues = list(_plan_issues or []) + _scale_errors
    if _plan_issues:
        logger.error(f"[PLAN] 画面计划阻塞，拒绝发送生成: {_plan_issues[:5]}")
        raise SystemExit(2)
    _plan_path = write_visual_plan(_visual_plan, work_dir / "visual_plan.json")
    logger.info(f"[PLAN] visual_plan: {_plan_path} status={_visual_plan.get('status')} "
                f"frames={len(_visual_plan.get('frames') or [])}")

    if args.portraits_only:
        _anchor_problem = _portrait_anchor_problem()
        if _anchor_problem:
            logger.error(f"[PORTRAITS-ONLY] {_anchor_problem}")
            raise SystemExit(1)
        _guard = _apply_portrait_batch_limits()
        logger.info(f"[PORTRAITS-ONLY] 批次护栏: fallback=无, post_cap={_guard['post_cap']}")

    # 确保 working dir 结构（资产模式不建库：建库会为缺失肖像发起生图请求，超出显式范围）
    if not args.assets_only:
        asyncio.run(build_working_dir(
            script_path, work_dir,
            ImageGeneratorAiVideoAdapter(),
            force_first_frame=False,
            skip_frames=True,  # 只设置目录结构，不生成帧
            only_indices=only_indices,   # S13B：子集运行只补目标镜头的角色肖像
        ))

    # --portraits-only：肖像建库即止。门禁只看肖像与锚图；仍有缺口则非零退出，
    # 不进入场景/道具/分镜帧这些后续付费阶段。
    if args.portraits_only:
        from step02a_frame_gen.execution_plan import check_pre_shot_asset_gate
        _po_gate = check_pre_shot_asset_gate(
            _script_for_qa, only_indices=only_indices, frames=frames)
        logger.info(f"[PORTRAITS-ONLY] gate={_po_gate.get('status')} "
                    f"style_anchor_reason={_po_gate.get('style_anchor_reason')} "
                    f"missing={len(_po_gate.get('missing_portraits') or [])}")
        if _po_gate.get("status") != "ok":
            logger.error(f"[PORTRAITS-ONLY] 肖像仍有缺口，未进入场景/道具/分镜帧: "
                         f"{(_po_gate.get('missing_portraits') or [])[:5]} "
                         f"issues={(_po_gate.get('issues') or [])[:3]}")
            raise SystemExit(1)
        logger.info("[PORTRAITS-ONLY] 肖像已就位；已跳过场景、道具与分镜帧")
        return

    # --assets-only：只生成显式列出的场景/道具；名称必须属于本章，未知名称直接拒绝。
    if args.assets_only:
        requested = [s.strip() for s in str(args.asset_ids).split(",") if s.strip()]
        all_units = ([_script_for_qa["hook"]] if isinstance(_script_for_qa.get("hook"), dict) else []) \
            + [s for s in (_script_for_qa.get("shots") or []) if isinstance(s, dict)]
        known = _scoped_asset_identifiers(_script_for_qa, all_units)
        known_scenes = set(known.get("scenes") or ())
        known_props = set(known.get("props") or ())
        unknown = [n for n in requested if n not in known_scenes and n not in known_props]
        if unknown:
            logger.error(f"[ASSETS-ONLY] 以下名称不属于本章场景或道具，拒绝执行: {unknown}")
            raise SystemExit(2)
        anchor_problem = _portrait_anchor_problem()
        if anchor_problem:
            logger.error(f"[ASSETS-ONLY] {anchor_problem}")
            raise SystemExit(1)
        scoped_assets = {"scenes": {n for n in requested if n in known_scenes},
                         "props": {n for n in requested if n in known_props}}
        logger.info(f"[ASSETS-ONLY] 生成范围: 场景 {sorted(scoped_assets['scenes'])} / "
                    f"道具 {sorted(scoped_assets['props'])}")
        # 默认护栏：未显式设置时锁单次尝试、整批快停、禁用回退（与 --portraits-only 同口径）。
        os.environ.setdefault("VOLCENGINE_IMAGE_NO_FALLBACK", "1")
        os.environ.setdefault("VOLCENGINE_IMAGE_MAX_ATTEMPTS", "1")
        os.environ.setdefault("STEP02A_FAIL_FAST", "1")
        from step02a_frame_gen.asset_gen import gen_all_assets as _gen_assets
        asset_result = asyncio.run(_gen_assets(force=args.force, concurrency=args.concurrency,
                                               only_identifiers=scoped_assets))
        logger.info(f"[ASSETS-ONLY] 完成: 场景{asset_result.get('scenes', 0)} / 道具{asset_result.get('props', 0)}")
        # 落盘核对：以文件为准，不信任返回计数；请求的场景视图与道具图缺任何一个即失败。
        from shared.assets_bank import PropAssetsBank, SceneAssetsBank
        from shared.config import SCENE_NEAR_SHOT_ENABLED
        _sbank = SceneAssetsBank()
        _sbank.load(read_only=True)  # resolve_* 依赖已加载的条目，未加载会把已落盘资产误判为 not_found
        _pbank = PropAssetsBank()
        _pbank.load(read_only=True)
        _views = ["wide"] + (["near", "side"] if SCENE_NEAR_SHOT_ENABLED else [])
        # 核对按**当前画风**解析：旧画风遗留的图片（标记不符）不得充当本次生成结果。
        # 逐视图核对：必须在当前画风下可用（resolver 返回的 images 中），且路径真实存在。
        # 只要有一个合格视图不足以代表整个场景；未通过的视图逐个列出。
        _missing = []
        for sid in sorted(scoped_assets["scenes"]):
            _images = (_sbank.resolve_scene(sid).get("images") or {})
            _missing += [f"场景 {sid} {v}.png" for v in _views
                         if not (_images.get(v) and Path(_images[v]).is_file())]
        for pid in sorted(scoped_assets["props"]):
            _image = (_pbank.resolve_prop(pid).get("images") or {}).get("image")
            if not (_image and Path(_image).is_file()):
                _missing.append(f"道具 {pid} prop.png")
        if _missing:
            logger.error(f"[ASSETS-ONLY] 请求的资产未全部落盘，按失败退出: {_missing}")
            raise SystemExit(1)
        return

    # v7: 场景/道具资产图生成（大场景/近景/道具白底图，供 r2v 一致性参考）
    # 资产图是横屏参考，独立于竖屏帧；在帧生成前跑，保证 r2v 参考图就绪
    try:
        from step02a_frame_gen.asset_gen import gen_all_assets
        # WP2b：资产范围始终按本次脚本实际引用的场景/道具收窄（含全章运行），
        # 与 --plan-only 同源；避免把整库其它章节/其它画风待迁移视图一并重画。
        _scoped_assets = _asset_scope_for_run(script_path, only_indices)
        asset_result = asyncio.run(gen_all_assets(force=args.force,
                                                  concurrency=args.concurrency,
                                                  only_identifiers=_scoped_assets,
                                                  only_shot_ids=only_indices))
        logger.info(f"[ASSET] 资产图: 场景{asset_result.get('scenes', 0)} / 道具{asset_result.get('props', 0)}")
    except Exception as e:
        logger.warn(f"[ASSET] 资产图生成失败（不阻断帧生成）: {e}")

    # G3 Pre-Shot Asset Gate: after portrait/scene banks are built, refuse to spend
    # shot-frame POSTs if named on-screen characters still lack registered portraits.
    if os.getenv("STEP02A_REQUIRE_PORTRAIT_GATE", "1").strip() == "1":
        from step02a_frame_gen.execution_plan import check_pre_shot_asset_gate
        _asset_gate = check_pre_shot_asset_gate(
            _script_for_qa, only_indices=only_indices, frames=frames,
        )
        if _asset_gate.get("status") != "ok":
            logger.error(
                f"[ASSET-GATE] 出镜命名角色尚缺肖像建库，禁止继续抽分镜帧: "
                f"{_asset_gate.get('missing_portraits')[:5]}"
            )
            raise SystemExit(2)

    # 生成帧（全部或指定镜头）
    results = asyncio.run(gen_all_frames(
        script_path, work_dir, force=args.force,
        only_indices=only_indices, frames=frames,
        concurrency=args.concurrency, visual_plan=_visual_plan, scope=scope,
    ))

    # Product acceptance is separate from the pre-generation prompt report.
    try:
        from step02a_frame_gen.image_prompt_quality import write_image_product_quality
        with open(script_path, "r", encoding="utf-8") as _sf_final:
            _script_final = json.load(_sf_final)
        from shared.video_media_plan import (
            active_media_policy, default_frame_selection, required_frames,
        )
        _policy = active_media_policy()
        _effective_frames = frames if frames is not None else default_frame_selection(_policy)
        # P0-1（QC-R4）：正常生成流程在最终产品验收前接入连续性证据生产者。
        # 仅处理本次范围内应检查且缺失/过期的帧对；--plan-only/--verify-only
        # 已在上面提前返回，保持零模型调用；已有有效证据重复运行零新增调用。
        _need_frames = set(required_frames(_policy))
        if frames is not None:
            _requested_kinds = {
                ("kf" if str(f).startswith("kf") else str(f)) for f in _effective_frames
            }
            _need_frames = {k for k in _need_frames if k in _requested_kinds}
        _need_continuity_pairs = {"ff", "lf"} <= _need_frames
        _continuity_indices = only_indices
        if not _need_continuity_pairs and _policy == "reference":
            # reference 无关键帧时回退首/尾帧作为实际消费素材，同样只对范围内这类镜头补证据。
            _pair_shots: set[int] = set()
            for _u in (_script_final.get("shots") or []):
                if not isinstance(_u, dict):
                    continue
                try:
                    _idx = int(_u.get("index", 0))
                except (TypeError, ValueError):
                    continue
                if only_indices is not None and _idx not in only_indices:
                    continue
                _has_kf = any(
                    isinstance(k, dict) and str(k.get("desc") or "").strip()
                    for k in (_u.get("keyframes") or [])
                )
                if not _has_kf:
                    _pair_shots.add(_idx)
            if _pair_shots:
                _need_continuity_pairs = True
                _continuity_indices = _pair_shots
        if _need_continuity_pairs:
            try:
                from step02a_frame_gen.continuity_acceptance import (
                    produce_continuity_evidence,
                )
                _continuity_prod = asyncio.run(produce_continuity_evidence(
                    _script_final, work_dir, only_indices=_continuity_indices,
                ))
                logger.info(
                    "[CONTINUITY] produced=%s skipped_valid=%s skipped_disabled=%s failed=%s"
                    % (
                        _continuity_prod.get("produced") or [],
                        _continuity_prod.get("skipped_valid") or [],
                        _continuity_prod.get("skipped_disabled") or [],
                        _continuity_prod.get("failed") or [],
                    )
                )
            except Exception as _cont_exc:                      # noqa: BLE001
                logger.warn(
                    f"[CONTINUITY] 自动连续性证据生产失败（验收门禁仍会按缺失证据阻断）: {_cont_exc}"
                )
        _pq = write_image_product_quality(
            _script_final, work_dir, only_indices=only_indices,
            require_keyframes=any(f.startswith("kf") for f in _effective_frames),
            media_policy=_policy,
            requested_frames=frames)
        # P0（2026-12-11）：验收报告附同场景切点衔接告警（advisory，不改 status）。
        # 预检失败也必须把空列表 + 显式 error 落盘，不能把「没检成」写成「无断链」。
        try:
            from shared.video_media_plan import cut_continuity_warnings as _cut_fn
            _pq["cut_continuity_warnings"] = _cut_fn(
                _script_final, shots_dir=work_dir / "shots", only_shot_ids=only_indices)
            _pq.pop("cut_continuity_error", None)
        except Exception as _cut_err:                        # noqa: BLE001
            _pq["cut_continuity_warnings"] = []
            _pq["cut_continuity_error"] = str(_cut_err)[:300]
            logger.warn(f"[IMAGE-PRODUCT] 切点衔接预检失败（不影响验收结论）: {_cut_err}")
        try:
            from shared.json_io import atomic_dump_json as _atomic_dump
            _atomic_dump(chapter_dir() / "step02a_quality.json", _pq,
                         ensure_ascii=False, indent=2)
            logger.info("[IMAGE-PRODUCT] cut_continuity_warnings=%d"
                        % len(_pq.get("cut_continuity_warnings") or []))
        except Exception as _cut_write_err:                  # noqa: BLE001
            logger.warn(f"[IMAGE-PRODUCT] 验收报告回写失败（不影响验收结论）: {_cut_write_err}")
        logger.info(f"[IMAGE-PRODUCT] status={_pq.get('status')} missing={len(_pq.get('missing') or [])}")
        if _pq.get("status") != "PASS":
            # S22-4：按实际阻断项分类打印，不再硬编码为「缺帧或不可解码」。
            logger.error(format_product_acceptance_block_message(_pq))
            raise SystemExit(1)
    except Exception as _pq_err:
        logger.error(f"[IMAGE-PRODUCT] product acceptance failed: {_pq_err}")
        raise

    logger.info(f"\n[INFO] step02a_frame_gen done!")
    for idx, result in results.items():
        _log_shot_frames(idx, result, logger)


if __name__ == "__main__":
    main()

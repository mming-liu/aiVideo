# -*- coding: utf-8 -*-
"""step02a.execution_plan - 画面执行计划（S03）.

本模块把 Step01 语义稿转成**可保存、可消费、可重验**的 ``visual_plan.json``：

- 每个实际帧（ff/lf/kf）的时刻职责、最终提示、模型、内容哈希；
- 可见人物/道具与画外声音的关系、必要道具与静态载体；
- 参考图身份（sha256 + purpose）与未准备输入；
- 未决项与反馈路由。

它同时是 S02 R1 的**真实装载入口**：``build_visual_plan`` 调用
``shared.execution_contract.build_execution_binding`` 构建绑定并立即用
``validate_execution_binding`` 重验；``check_execution_semantics`` 的结果通过
``attach_semantic_checks`` 写入绑定。Step02a 的 ``--plan-only`` 与真实生成
（``gen_all_frames``）共用本模块，发送前再次核对输入身份。

生成前的结构检查（声明矛盾/引用缺失/参考能力/首尾状态）在这里完成；生成后的
实际人物/道具/身份/构图核对走 ``verify_frame_observations``——它消费显式观测
记录，不假装做了视觉模型判断。未提供观测时明确记 ``unverified``。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from shared.execution_contract import (
    attach_semantic_checks,
    build_execution_binding,
    script_digest,
    unresolved_gate_issues,
    validate_execution_binding,
)
from shared.execution_semantics import (
    CHECKER_VERSION,
    apply_execution_candidate,
    check_execution_semantics,
)

VISUAL_PLAN_SCHEMA = "step02a.visual_plan.v1"
VISUAL_PLAN_STAGE = "step02a.visual_plan"

#: 执行阶段允许细化的字段（必须与绑定里的 allowed_changes/check 记录一致）。
VISUAL_ALLOWED_CHANGES = [
    "prompt", "camera_movement", "frame_layouts", "visual_plan.visible_characters",
    "visual_plan.visible_props", "visual_plan.offscreen_speakers",
]

#: 需要语义检查通过记录才允许改写的字段。
VISUAL_GUARDED_PATHS = [
    "prompt", "frame_layouts", "visual_plan.visible_characters",
    "visual_plan.visible_props", "visual_plan.offscreen_speakers",
]

_PROP_HINT_RE = re.compile(r"(信封|铜灯|漆桶|砂纸|船|琴|道具|prop|letter|lamp|boat)", re.I)


class VisualPlanError(RuntimeError):
    """画面计划构建/重验失败（带 code 与结构化 issues）."""

    def __init__(self, code: str, message: str, *, issues: list[dict] | None = None,
                 path: str = ""):
        super().__init__(message)
        self.code = code
        self.path = path
        self.issues = list(issues or [])

    def payload(self) -> dict:
        return {"code": self.code, "path": self.path, "message": str(self),
                "issues": self.issues}


def _scope_of(scope: dict) -> dict:
    return {"chapter": scope.get("chapter"), "book_index": scope.get("book_index"),
            "book_name": scope.get("book_name")}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _layouts(unit: dict) -> dict:
    layouts = unit.get("frame_layouts")
    return layouts if isinstance(layouts, dict) else {}


def _visible_names(unit: dict, characters: list[dict] | None = None) -> list[str]:
    # The frame-facts projection is the same exact identity resolver used to
    # build render prompts. It also traverses the nested kf frame layouts.
    from shared.prompt_facts import project_video_facts
    facts = project_video_facts(unit, characters)
    return list(dict.fromkeys(_text(e.get("name")) for e in facts.get("entities") or []
                              if _text(e.get("name"))))


def _visible_props(unit: dict) -> list[str]:
    from shared.frame_spec import inspect_frame_spec, is_on_screen
    props: list[str] = []
    frames = [("first_frame", None), ("last_frame", None)]
    frames.extend(("keyframe", i) for i in range(len(unit.get("keyframes") or [])))
    for kind, kf_idx in frames:
        for entry in inspect_frame_spec(unit, kind, kf_idx).get("entries") or []:
            if not isinstance(entry, dict) or not is_on_screen(entry):
                continue
            for prop in entry.get("props") or []:
                name = _text(prop)
                if name and name not in props:
                    props.append(name)
    return props


def _unit_voice_units(script: dict, index: int) -> list[dict]:
    outline = script.get("chapter_outline") or {}
    units = outline.get("voice_units") if isinstance(outline, dict) else None
    if not isinstance(units, list):
        return []
    return [u for u in units if isinstance(u, dict)
            and u.get("shot_index") == index]


def _image_model() -> str:
    try:
        from shared import config as _cfg
        from shared.model_alias import canonical_image_model_id

        provider = str(getattr(_cfg, "IMAGE_PROVIDER", "") or "unknown").strip() or "unknown"
        model_attr = {
            "volcengine": "VOLCENGINE_T2I_MODEL",
            "bailian": "BAILIAN_T2I_MODEL",
            "agent_plan": "AGENT_PLAN_T2I_MODEL",
            "agnes": "AGNES_IMAGE_MODEL",
            "minimax": "MINIMAX_T2I_MODEL",
        }.get(provider, "")
        raw_model = str(getattr(_cfg, model_attr, "") or "").strip() if model_attr else ""
        if not raw_model:
            for attr in ("VOLCENGINE_T2I_MODEL", "BAILIAN_T2I_MODEL",
                         "AGENT_PLAN_T2I_MODEL", "AGNES_IMAGE_MODEL",
                         "MINIMAX_T2I_MODEL"):
                v = str(getattr(_cfg, attr, "") or "").strip()
                if v:
                    raw_model = v
                    break
        if not raw_model:
            from _image_gen.config import ImageGenCfg
            for attr in ("VOLCENGINE_T2I_MODEL", "AGNES_IMAGE_MODEL",
                         "VOLCENGINE_IMAGE_MODEL", "MINIMAX_IMAGE_MODEL"):
                v = str(getattr(ImageGenCfg, attr, "") or "").strip()
                if v:
                    raw_model = v
                    break
        model = canonical_image_model_id(raw_model) if raw_model else "unknown"
        return f"{provider}:{model or 'unknown'}"
    except Exception:
        return "unknown:unknown"


def _frame_kinds(frames: set[str] | None) -> list[str]:
    if frames is None:
        return ["ff", "lf"]
    out = []
    if "ff" in frames:
        out.append("ff")
    if "lf" in frames:
        out.append("lf")
    if "kf" in frames or any(str(f).startswith("kf") for f in frames):
        out.append("kf")
    return out or ["ff"]


def _frame_prompt(
    unit: dict, characters: list[dict], kind: str, kf_index: int | None = None,
    *, spatial_context: dict | None = None,
) -> tuple[str, str | None]:
    try:
        from shared.vimax_bridge import compose_frame_prompt
        frame_kind = (
            "last_frame" if kind == "lf"
            else "keyframe" if kind == "kf"
            else "first_frame"
        )
        return compose_frame_prompt(unit, characters, frame_kind, kf_index=kf_index,
                                    spatial_context=spatial_context), None
    except Exception as exc:  # noqa: BLE001 - 单帧失败不拖垮整份计划
        return "", str(exc)[:500]


def _keyframe_plan_refs(unit: dict, characters: list[dict], kf_index: int | None,
                        spatial_context: dict | None,
                        planned_frames: set[str] | None = None,
                        prop_omissions: list[dict] | None = None,
) -> list[dict]:
    """关键帧参考清单：与生成端共用 keyframe_base_refs / assemble_keyframe_refs。

    首帧/尾帧路径：本次计划要生成的帧视为存在（生成端先于关键帧生成它们）；
    未计划的帧只在磁盘上已存在时才纳入，与生成端的存在性判断一致。
    """
    from shared.paths import FIRST_FRAME_FILENAME, LAST_FRAME_FILENAME
    from shared.ref_compose import active_image_ref_limit
    from shared.vimax_bridge import (_collect_scene_asset_refs, _frame_spec_closeup,
                                     assemble_keyframe_refs, keyframe_base_refs,
                                     shot_work_dir)

    idx = unit.get("index", 0)
    shot_dir = shot_work_dir(idx)
    ff = shot_dir / FIRST_FRAME_FILENAME
    lf = shot_dir / LAST_FRAME_FILENAME
    ff_planned = planned_frames is None or "ff" in planned_frames
    lf_planned = planned_frames is None or "lf" in planned_frames
    ff_path = str(ff) if (ff_planned or ff.is_file()) else None
    lf_path = str(lf) if (lf_planned or lf.is_file()) else None
    ref_limit = active_image_ref_limit()
    base, portraits, props = keyframe_base_refs(
        unit, characters, ff_image_path=ff_path, ref_limit=ref_limit, ff_planned=ff_planned)
    kfs = unit.get("keyframes") or []
    kf = (kfs[kf_index] if kf_index is not None and 0 <= kf_index < len(kfs)
          and isinstance(kfs[kf_index], dict) else {})
    paths = assemble_keyframe_refs(
        unit, characters, kf_index,
        base_refs=base or None, portrait_refs=portraits or None, prop_refs=props or None,
        ff_image_path=ff_path, lf_image_path=lf_path,
        scene_alt_refs=_collect_scene_asset_refs({**unit, "_active_frame_desc": str(kf.get("desc") or "").strip()}),
        kf_desc_raw=str(kf.get("desc") or "").strip(), kf_stage=kf.get("stage"),
        closeup=_frame_spec_closeup(unit, "keyframe", kf_index),
        spatial_context=spatial_context, ref_limit=ref_limit, prop_omissions=prop_omissions,
    )
    return _ref_entries(list(paths or []))


def _frame_refs(
    unit: dict, characters: list[dict], kind: str, kf_index: int | None = None,
    *, spatial_context: dict | None = None, planned_frames: set[str] | None = None,
    prop_omissions: list[dict] | None = None,
) -> list[dict]:
    """画面计划里的参考图清单（**只读**：不拼图、不写报告）.

    关键帧（kf）与生成端共用 `keyframe_base_refs` / `assemble_keyframe_refs`，
    计划看到的列表即发送给适配器的列表（同一磁盘状态下）。
    """
    if kind == "kf":
        return _keyframe_plan_refs(unit, characters, kf_index, spatial_context, planned_frames,
                                   prop_omissions)

    from shared.paths import FIRST_FRAME_FILENAME
    from shared.vimax_bridge import _collect_frame_refs_for_shot, shot_work_dir
    from shared.ref_compose import active_image_ref_limit, fit_refs

    for_frame = "尾帧" if kind == "lf" else "关键帧" if kind == "kf" else "首帧"
    data = _collect_frame_refs_for_shot(
        unit, characters, limit=12,
        for_frame=for_frame, return_buckets=True, kf_index=kf_index,
        apply_head_crop=False, spatial_context=spatial_context,
    )
    shot_dir = shot_work_dir(unit.get("index", 0))
    if prop_omissions is not None:
        prop_omissions.extend(o for o in data.get("omissions") or () if o.get("kind") == "props")
    buckets = list(data["buckets"])
    if kind == "lf":
        first_frame = shot_dir / FIRST_FRAME_FILENAME
        if planned_frames is None or "ff" in planned_frames or first_frame.is_file():
            from shared.vimax_bridge import _select_lf_buckets
            buckets = _select_lf_buckets(unit, first_frame, buckets)
    tag = "lf" if kind == "lf" else f"kf{kf_index}" if kind == "kf" and kf_index is not None else "ff"
    paths = fit_refs(
        buckets, active_image_ref_limit(), shot_dir, tag,
        omissions=data.get("omissions"), dry_run=True, allow_planned_frames=True,
    )
    return _ref_entries(list(paths or []))


def _ref_entries(paths: list) -> list[dict]:
    entries: list[dict]
    entries = []
    for raw in paths:
        if not raw:
            continue
        path = Path(str(raw))
        name = path.name.lower()
        role = "reference"
        if "first_frame" in name:
            role = "first_frame"
        elif "last_frame" in name:
            role = "last_frame"
        elif "keyframe" in name:
            role = "keyframe"
        elif "portrait" in name or "characters_bank" in str(path).lower():
            role = "design_reference"
        is_sheet = name.startswith("ref_sheet")
        is_planned_frame = role in ("first_frame", "last_frame") and not path.is_file()
        prepared: bool | None = None if (is_sheet or is_planned_frame) else path.is_file()
        entries.append({
            "role": role,
            "path": str(path),
            "purpose": ("身份锚点" if role == "design_reference"
                        else "连续性/构图参考" if role in ("first_frame", "last_frame")
                        else "参考"),
            "sha256": _sha256_file(path),
            "prepared": prepared,
            **({"materialized_at_execution": True} if (is_sheet or is_planned_frame) else {}),
        })
    return entries


def _preflight_unit(unit: dict, characters: list[dict], frames: set[str] | None,
                    ref_limit: int | None, *, spatial_context: dict | None = None) -> list[dict]:
    issues: list[dict] = []
    idx = unit.get("index", 0)
    from shared.prompt_contradiction import find_contradictions
    try:
        seen_problems: set[str] = set()
        for k in ("prompt", "ff_desc", "lf_desc", "motion_desc"):
            part = _text(unit.get(k))
            if not part:
                continue
            for problem in find_contradictions(part):
                if problem in seen_problems:
                    continue
                seen_problems.add(problem)
                issues.append({"code": "prompt_contradiction", "shot_index": idx,
                               "path": f"shots[{idx}].{k}", "message": problem})
    except Exception as _degrade_exc:
        from shared.degrade import note_degraded as _note_degraded
        _note_degraded("step02a_frame_gen/execution_plan.py:_preflight_unit", _degrade_exc)
    kinds = _frame_kinds(frames)
    if "lf" in kinds and "ff" not in kinds:
        from shared.paths import FIRST_FRAME_FILENAME
        from shared.vimax_bridge import shot_work_dir

        first_frame = shot_work_dir(idx) / FIRST_FRAME_FILENAME
        if not first_frame.is_file():
            issues.append({
                "code": "last_frame_first_frame_missing", "severity": "reject",
                "shot_index": idx, "frame": "lf", "path": f"shots[{idx}].lf.references",
                "message": f"镜头 {idx} 的尾帧需要本镜首帧；请先生成首帧，或同时选择 ff 和 lf。",
            })
    for kind in kinds:
        if kind == "kf":
            continue
        if not _text(unit.get("ff_desc" if kind == "ff" else "lf_desc")):
            issues.append({"code": "frame_description_missing", "shot_index": idx,
                           "path": f"shots[{idx}].{'ff_desc' if kind == 'ff' else 'lf_desc'}",
                           "message": f"{kind} 帧描述为空，无法构建可核对的画面计划"})
    from shared.prompt_facts import _character_lookup, _resolve_character
    names = _visible_names(unit, characters)
    subject = _text(unit.get("main_subject"))
    registry, aliases = _character_lookup(characters)
    known = {_text(c.get("identifier") or c.get("name"))
             if isinstance(c, dict) else _text(c) for c in characters}
    identity, _, match_kind, alias_issue = _resolve_character(subject, registry, aliases)
    if subject and alias_issue:
        issues.append({"code": "frame_contract_invalid", "shot_index": idx,
                       "path": f"shots[{idx}].main_subject", "issues": [alias_issue],
                       "message": f"主主体 {subject!r} 身份别名不唯一"})
    elif subject and (match_kind in {"exact", "alias"} or subject in known) and identity not in names:
        issues.append({"code": "required_character_missing", "shot_index": idx,
                       "path": f"shots[{idx}].main_subject",
                       "message": f"主主体 {subject!r} 不在任何可见布局中"})
    if ref_limit is not None:
        from shared.spatial_contract import SpatialBindingError
        try:
            refs = _frame_refs(unit, characters, kinds[0] if kinds else "ff",
                               spatial_context=spatial_context, planned_frames=frames)
            if len(refs) > ref_limit:
                issues.append({"code": "reference_capacity", "shot_index": idx,
                               "path": f"shots[{idx}].references",
                               "message": f"参考图 {len(refs)} 张超过当前上限 {ref_limit}"})
        except SpatialBindingError as exc:
            # 绑定非法或必需参考缺失：计划必须阻断，不得继续标为 ready
            issues.append({"code": "spatial_binding_blocked", "severity": "reject",
                           "shot_index": idx, "path": f"shots[{idx}].spatial",
                           "message": str(exc)[:500]})
        except Exception as exc:  # noqa: BLE001 - 其余预检异常登记降级，不静默
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step02a_frame_gen/execution_plan.py:_preflight_refs", exc)
    try:
        from shared.prompt_facts import project_frame_facts
        for kind in kinds:
            if kind == "kf":
                for kf_i in range(len(unit.get("keyframes") or [])):
                    proj = project_frame_facts(unit, "keyframe", characters, kf_index=kf_i)
                    if proj.get("spec_status") == "invalid":
                        issues.append({
                            "code": "frame_contract_invalid",
                            "shot_index": idx,
                            "frame": f"kf{kf_i}",
                            "path": f"shots[{idx}].frame_layouts.kfs[{kf_i}]",
                            "issues": proj.get("spec_issues") or [],
                            "message": f"关键帧 {kf_i} 契约校验失败",
                        })
            else:
                fk = "last_frame" if kind == "lf" else "first_frame"
                proj = project_frame_facts(unit, fk, characters)
                if proj.get("spec_status") == "invalid":
                    issues.append({
                        "code": "frame_contract_invalid",
                        "shot_index": idx,
                        "frame": kind,
                        "path": f"shots[{idx}].frame_layouts.{kind}",
                        "issues": proj.get("spec_issues") or [],
                        "message": f"{kind} 帧契约校验失败",
                    })
    except Exception:
        pass
    return issues


def _frame_entry(unit: dict, characters: list[dict], kind: str, model: str,
                 *, frame_label: str | None = None,
                 kf_index: int | None = None,
                 spatial_context: dict | None = None,
                 planned_frames: set[str] | None = None) -> dict:
    idx = unit.get("index", 0)
    label = frame_label or kind
    prompt, prompt_error = _frame_prompt(unit, characters, kind, kf_index=kf_index,
                                         spatial_context=spatial_context)
    from shared.spatial_contract import SpatialBindingError
    binding_error: str | None = None
    prop_omissions: list[dict] = []
    try:
        refs = _frame_refs(unit, characters, kind, kf_index=kf_index, planned_frames=planned_frames,
                           spatial_context=spatial_context, prop_omissions=prop_omissions)
    except SpatialBindingError as exc:
        # 空间绑定非法或必需参考缺失：该帧阻断，不得以空参考继续进入 ready
        refs = []
        binding_error = str(exc)[:500]
    except Exception as exc:  # noqa: BLE001
        refs = []
        prompt_error = prompt_error or str(exc)[:500]
    ref_digests = [{"role": r["role"], "sha256": r["sha256"]}
                   for r in refs if r.get("sha256")]
    content_hash = _sha256_text(_canonical({
        "shot_index": idx, "frame": label, "model": model, "prompt": prompt,
        "references": ref_digests,
    }))
    moment = {"ff": "start", "lf": "end", "kf": "key_moment"}[kind]
    responsibility = {
        "ff": "本镜动作起始时刻的构图（不得提前画出终态）",
        "lf": "本镜动作终态（与首帧同一外观/空间连续）",
        "kf": "关键帧时刻的中间状态",
    }[kind]
    unresolved: list[dict] = []
    pending_materialization: list[dict] = []
    for ref in refs:
        prepared = ref.get("prepared")
        if prepared is False:
            # 真实源资产缺失：生成前必须解决，fail-closed 拒收。
            unresolved.append({"code": "reference_unprepared", "path": ref.get("path"),
                               "message": f"参考素材尚未准备: {ref.get('path')}"})
        elif prepared is None:
            # 执行期自物化的派生参考表（fit_refs 拼表）：可见但不阻断。
            pending_materialization.append({"code": "reference_materialized_at_execution",
                                            "path": ref.get("path")})
    if prompt_error:
        unresolved.append({"code": "frame_prompt_unavailable", "path": f"shots[{idx}].{kind}",
                           "message": prompt_error})
    if binding_error:
        unresolved.append({"code": "spatial_binding_blocked", "path": f"shots[{idx}].{kind}",
                           "message": binding_error})
    frame_advisories: list[dict] = [
        {"code": o["reason"], "severity": "advisory", "blocking": False,
         "shot_index": idx, "frame": label, "entity": o["detail"],
         "message": "未找到唯一可复用的道具参考图，保留文字描述。"}
        for o in prop_omissions
    ]
    frame_visible_characters: list[str] = []
    frame_visible_props: list[str] = []
    try:
        from shared.prompt_facts import project_frame_facts
        _fk = {"ff": "first_frame", "lf": "last_frame", "kf": "keyframe"}[kind]
        _proj = project_frame_facts(unit, _fk, characters, kf_index=kf_index)
        entities = _proj.get("entities") or []
        frame_visible_characters = list(dict.fromkeys(_text(e.get("name")) for e in entities if _text(e.get("name"))))
        frame_visible_props = list(dict.fromkeys(_text(p) for e in entities for p in (e.get("current") or {}).get("props", []) if _text(p)))
        for adv in (_proj.get("spec_advisories") or []):
            if isinstance(adv, dict):
                frame_advisories.append({
                    "code": str(adv.get("code") or "unverified_relation"),
                    "severity": "advisory",
                    "blocking": False,
                    "shot_index": idx,
                    "frame": label,
                    "entity": adv.get("entity"),
                    "message": adv.get("message") or adv.get("token") or "",
                })
    except Exception as exc:
        unresolved.append({"code": "frame_contract_invalid", "path": f"shots[{idx}].{label}",
                           "message": str(exc)[:500]})
    return {
        "shot_index": idx,
        "frame": label,
        "kind": kind,
        "frame_id": f"shot-{idx}:{label}",
        "moment": moment,
        "responsibility": responsibility,
        "prompt": prompt,
        "model": model,
        "content_hash": content_hash,
        "references": refs,
        "visible_characters": frame_visible_characters,
        "visible_props": frame_visible_props,
        "status": "blocked" if unresolved else "planned",
        "unresolved": unresolved,
        "advisories": frame_advisories,
        "pending_materialization": pending_materialization,
    }


def build_visual_plan(script: dict, *, scope: dict, stage: str = VISUAL_PLAN_STAGE,
                      only_indices: set[int] | None = None,
                      frames: set[str] | None = None,
                      characters: list | None = None,
                      source_digest: str | None = None,
                      candidate: dict | None = None,
                      props_bank: dict | None = None,
                      scenes_bank: dict | None = None) -> dict:
    """构建并重验画面执行计划（纯离线；不写盘、不调 provider）.

    ``candidate`` 是待评估的执行细化（``visual_plan``/``frame_layouts``/``prompt``
    等）；给出时计划按合并后的候选构建，语义检查也针对候选后的结果。绑定来源
    仍是原稿，因此候选改变不了输入身份。
    """
    if not isinstance(script, dict):
        raise VisualPlanError("script_invalid", "script 必须是对象", path="script")
    scope_norm = _scope_of(scope)
    from shared.frame_world_projection import build_step02a_spatial_context
    digest = source_digest or script_digest(script)
    binding = build_execution_binding(
        script, scope=scope_norm, stage=stage, source_digest=digest)
    binding_issues = validate_execution_binding(
        binding, script, expected_scope=scope_norm, expected_stage=stage)
    if binding_issues:
        raise VisualPlanError("binding_invalid", "执行绑定未通过消费前重验",
                              issues=binding_issues, path="execution_binding")
    semantic = check_execution_semantics(script, candidate)
    binding = attach_semantic_checks(
        binding, checked_paths=VISUAL_GUARDED_PATHS, findings=semantic,
        checker=CHECKER_VERSION)
    binding["allowed_changes"] = list(VISUAL_ALLOWED_CHANGES)
    # 始终走 `apply_execution_candidate`：它**先深拷贝**再合并，避免计划构建过程中
    # 的运行期写入（`_scene_match` 等由参考收集器写进 shot 的缓存）污染调用方稿件。
    planned = apply_execution_candidate(script, candidate)
    # S04：空间上下文取**计划所用的稿件**（候选运行即候选规格），随计划落盘，
    # 供发送前复算与生成侧比对。
    spatial_context = build_step02a_spatial_context(planned)
    # 2026-11-12 复核：候选相对原稿改了哪些路径必须写进绑定——消费前的
    # `validate_execution_changes` 要求每条合法变化都带理由，否则一律
    # `change_reason_missing`。差异实现与校验同一份（`diff_script_paths`）。
    if candidate:
        from shared.execution_contract import diff_script_paths
        binding["changes"] = [
            {"path": item["path"], "reason": "execution_candidate"}
            for item in diff_script_paths(script, planned)
        ]
    unresolved = list(binding.get("unresolved") or [])
    feedback = list(binding.get("feedback") or [])

    units = ([planned["hook"]] if isinstance(planned.get("hook"), dict) else []) + \
            [s for s in (planned.get("shots") or []) if isinstance(s, dict)]
    if only_indices is not None:
        units = [u for u in units if int(u.get("index", -1)) in only_indices]
    chars = (list(planned.get("characters") or []) if characters is None
             else list(characters))
    model = _image_model()
    try:
        from shared.ref_compose import active_image_ref_limit
        ref_limit = active_image_ref_limit()
    except Exception:
        ref_limit = None

    preflight: list[dict] = []
    shot_entries: list[dict] = []
    all_frames: list[dict] = []
    for unit in units:
        idx = int(unit.get("index", 0))
        issues = _preflight_unit(unit, chars, frames, ref_limit,
                                 spatial_context=spatial_context)
        preflight.extend(issues)
        shot_issues = list(issues)
        for finding in semantic:
            if finding.get("shot_index") == idx:
                shot_issues.append(dict(finding))
        entry = {
            "shot_index": idx,
            "main_subject": _text(unit.get("main_subject")),
            "visible_characters": _visible_names(unit, chars),
            "visible_props": _visible_props(unit),
            "necessary_props": _visible_props(unit),
            "offscreen_speakers": sorted({
                _text(u.get("speaker")) for u in _unit_voice_units(planned, idx)
                if _text(u.get("speaker"))
                and ("offscreen" in _text(u.get("kind")).lower()
                     or u.get("on_screen") is False)
            }),
            "voice_units": _unit_voice_units(planned, idx),
            "frames": [],
            "issues": shot_issues,
            # M05（2026-11-12 复核 P2）：**生成侧要消费的那一份参数**。
            # 此前计划只做验收、生成仍从原稿 `script` 取 `shot` 重新构建请求，
            # 于是「计划通过、发送内容没采用计划」可以同时成立。这里把合并后的
            # 单元整份带进计划，`gen_all_frames` 直接把它交给 `gen_shot_frames`。
            # `_` 前缀是运行期缓存（如 `_scene_match`），不进计划、也不参与差异比较。
            "execution": {"unit": {k: v for k, v in copy.deepcopy(unit).items()
                                   if not str(k).startswith("_")}},
            "status": "blocked" if any(i.get("code") in {
                "prompt_contradiction", "required_character_missing",
                "reference_capacity", "frame_contract_invalid", "last_frame_first_frame_missing",
            } for i in shot_issues) else "planned",
        }
        for kind in _frame_kinds(frames):
            if kind == "kf":
                for i, kf in enumerate(unit.get("keyframes") or []):
                    frame = _frame_entry(
                        unit, chars, "kf", model,
                        frame_label=f"kf{i}", kf_index=i,
                        spatial_context=spatial_context, planned_frames=frames,
                    )
                    frame.update({"moment": "key_moment",
                                  "responsibility": f"关键帧 {i}: {_text(kf.get('desc')) or '关键状态'}"})
                    entry["frames"].append(frame)
                    all_frames.append(frame)
                continue
            frame = _frame_entry(unit, chars, kind, model,
                                 spatial_context=spatial_context, planned_frames=frames)
            if shot_issues and entry["status"] == "blocked":
                frame["status"] = "blocked"
            entry["frames"].append(frame)
            all_frames.append(frame)
        entry["advisories"] = [
            adv for f in entry["frames"] for adv in (f.get("advisories") or [])
        ]
        shot_entries.append(entry)

    # S5（S7-PRE P2）：传入实际解析出的参考图库（props_bank / scenes_bank）与最终组装提示词
    # 执行 0 模型调用物理尺度与形制一致性预检；hard 阻断计划，advisory 单独记录不阻断。
    from shared.asset_scale_preflight import (
        check_script_asset_scale_consistency,
        load_banks_readonly_for_preflight,
        scope_script_for_preflight,
    )

    if props_bank is None or scenes_bank is None:
        _loaded_pb, _loaded_sb = load_banks_readonly_for_preflight()
        _effective_pb = props_bank if props_bank is not None else _loaded_pb
        _effective_sb = scenes_bank if scenes_bank is not None else _loaded_sb
    else:
        _effective_pb, _effective_sb = props_bank, scenes_bank

    _assembled_for_scale: dict[tuple[int, str], str] = {}
    for _fr in all_frames:
        if not isinstance(_fr, dict):
            continue
        _s_idx = _fr.get("shot_index")
        _fk = str(_fr.get("frame") or "")
        _pr = str(_fr.get("prompt") or "")
        if _s_idx is not None and _fk and _pr:
            _assembled_for_scale[(int(_s_idx), _fk)] = _pr

    _scale_preflight = check_script_asset_scale_consistency(
        scope_script_for_preflight(planned, only_indices),
        props_bank=_effective_pb,
        scenes_bank=_effective_sb,
        assembled_prompts=_assembled_for_scale,
        render_scope_only=True,
    )
    for _hard_item in (_scale_preflight.get("hard_issues") or []):
        _affected_ids = set(int(i) for i in (_hard_item.get("affected_shot_ids") or ()) if i is not None)
        if _hard_item.get("shot_id") is not None:
            _affected_ids.add(int(_hard_item["shot_id"]))
        _pref_issue = {
            "code": str(_hard_item.get("code") or "asset_scale_conflict"),
            "severity": "reject",
            "shot_index": _hard_item.get("shot_id"),
            "affected_shot_ids": sorted(_affected_ids),
            "asset_name": _hard_item.get("asset_name", ""),
            "path": str(_hard_item.get("field") or "asset_scale_preflight"),
            "message": str(_hard_item.get("message") or ""),
            "evidence": str(_hard_item.get("evidence") or ""),
        }
        preflight.append(_pref_issue)
        for _se in shot_entries:
            if _se["shot_index"] in _affected_ids:
                _se["issues"].append(_pref_issue)
                _se["status"] = "blocked"
                for _fr in _se.get("frames") or []:
                    _fr["status"] = "blocked"

    # 2026-11-12（复核 P4）：只有**阻塞级**语义 finding 才把计划判成 blocked。
    # advisory 是计划结构记录（例如 `causal_chain` 缺「行动」标签、而镜头里过程完整），
    # 让它在 Step02a 再次拦下合法省略，等于把 Step01 已经通过的结论推翻。
    _semantic_blocking = [f for f in semantic
                          if str(f.get("severity") or "reject").strip().lower()
                          != "advisory"]
    plan_advisories = [
        adv for s in shot_entries for adv in (s.get("advisories") or [])
    ]
    for _adv_item in (_scale_preflight.get("advisories") or []):
        plan_advisories.append({
            "code": str(_adv_item.get("code") or "asset_scale_advisory"),
            "severity": "advisory",
            "blocking": False,
            "shot_index": _adv_item.get("shot_id"),
            "asset_name": _adv_item.get("asset_name", ""),
            "field": str(_adv_item.get("field") or ""),
            "message": str(_adv_item.get("message") or ""),
            "evidence": str(_adv_item.get("evidence") or ""),
        })
    # WP1/WP2：派生视觉分段计划与逐帧 ready/blocked/missing/reusable 清单（只读、零调用）
    from shared.visual_segment_contract import derive_script_visual_segments
    _visual_segments = derive_script_visual_segments(
        planned,
        only_indices=only_indices,
        parent_script_revision=str(planned.get("script_revision") or digest),
    )
    _ready_frames: list[str] = []
    _blocked_frames: list[dict] = []
    _missing_items: list[dict] = []
    _reusable_refs: list[str] = []
    for _fr in all_frames:
        _fid = str(_fr.get("frame_id") or "")
        for _r in _fr.get("references") or ():
            if _r.get("prepared") is True and _r.get("path"):
                if _r["path"] not in _reusable_refs:
                    _reusable_refs.append(_r["path"])
            elif _r.get("prepared") is False and _r.get("path"):
                _missing_items.append({
                    "kind": "reference",
                    "frame_id": _fid,
                    "path": _r["path"],
                    "reason": "reference_unprepared",
                })
        if _fr.get("status") == "blocked":
            _blocked_frames.append({
                "frame_id": _fid,
                "shot_index": _fr.get("shot_index"),
                "reasons": [u.get("code") for u in (_fr.get("unresolved") or ())] or ["shot_blocked"],
            })
        else:
            _ready_frames.append(_fid)
    for _mb in _visual_segments.get("missing_boundary_frames") or ():
        _missing_items.append({"kind": "boundary_frame", **_mb})
    _readiness_summary = {
        "ready": _ready_frames,
        "ready_count": len(_ready_frames),
        "blocked": _blocked_frames,
        "blocked_count": len(_blocked_frames),
        "missing": _missing_items,
        "missing_count": len(_missing_items),
        "reusable": _reusable_refs,
        "reusable_count": len(_reusable_refs),
        "hard_cut_shots": list(_visual_segments.get("hard_cut_shots") or ()),
        "continuity_blocked_shots": list(_visual_segments.get("blocked_shots") or ()),
        "scale_adjudications": list(_scale_preflight.get("scale_adjudications") or ()),
    }

    plan = {
        "schema": VISUAL_PLAN_SCHEMA,
        "stage": stage,
        "scope": scope_norm,
        "source": dict(binding["source"]),
        "execution_binding": binding,
        "allowed_changes": list(VISUAL_ALLOWED_CHANGES),
        "model": model,
        "frames": all_frames,
        "shots": shot_entries,
        "visual_segments": _visual_segments,
        "readiness_summary": _readiness_summary,
        # S04：提示组装所用的空间上下文快照（尺寸与空间登记 + digest），发送前据此复算
        "spatial_context": {
            "digest": spatial_context["digest"] if spatial_context else None,
            "contract_version": spatial_context["contract_version"] if spatial_context else None,
            "scene_objects": spatial_context["scene_objects"] if spatial_context else {},
            "spaces": spatial_context["spaces"] if spatial_context else [],
            **({"world_state_shots": spatial_context["world_state_shots"],
                "world_state_digest": script_digest(spatial_context["world_state_shots"])}
               if spatial_context and "world_state_shots" in spatial_context else {}),
            **({"prop_names": dict(spatial_context["prop_names"])}
               if spatial_context and isinstance(spatial_context.get("prop_names"), dict) else {}),
        },
        "asset_scale_preflight": _scale_preflight,
        "checks": {
            "binding": binding_issues,
            "semantic": semantic,
            "preflight": preflight,
            "advisories": plan_advisories,
            "asset_scale": _scale_preflight,
            "unresolved_gate": unresolved_gate_issues(binding),
        },
        "unresolved": unresolved,
        "feedback": feedback,
        "unverified": [],
        "status": "blocked" if (_semantic_blocking or unresolved_gate_issues(binding)
                                or _scale_preflight.get("hard_count", 0) > 0
                                or any(s["status"] == "blocked" for s in shot_entries))
        else "planned",
    }
    # S04：把发声契约的帧要求并入计划（首帧口型起始/闭口、占嘴区间）；旧稿
    # status != resolved 时该函数原样返回，计划字段零变化。
    from shared import speech_execution as _speech
    from shared.speech_request import execution_digest as _execution_digest
    _execution = _speech.resolve_speech_execution(planned)
    attach_speech_frame_requirements(plan, _execution)
    if str(_execution.get("status") or "") == _speech.STATUS_RESOLVED:
        plan["speech_execution"] = {
            "status": _execution.get("status"),
            "digest": _execution_digest(_execution),
        }
    plan["unverified"] = _unverified_items(plan)
    return plan


def _unverified_items(plan: dict) -> list[dict]:
    items: list[dict] = []
    for shot in plan.get("shots") or []:
        for frame in shot.get("frames") or []:
            items.append({
                "code": "actual_pixels_unverified",
                "path": frame.get("frame_id"),
                "message": "计划阶段只核对声明/身份/引用；实际人物、道具、构图需视觉 QC 或显式观测",
            })
    return items


def validate_plan_identity(plan: dict, script: dict, *, scope: dict,
                           stage: str = VISUAL_PLAN_STAGE) -> list[dict]:
    """发送前重验：计划自带的绑定必须仍对应当前稿件与 scope."""
    binding = plan.get("execution_binding") if isinstance(plan, dict) else None
    if not isinstance(binding, dict):
        return [{"code": "execution_binding_missing", "severity": "reject",
                 "path": "visual_plan.execution_binding",
                 "message": "画面计划没有执行绑定"}]
    issues = validate_execution_binding(binding, script, expected_scope=scope,
                                        expected_stage=stage)
    issues.extend(unresolved_gate_issues(binding))
    if plan.get("status") == "blocked":
        issues.extend(i for i in (plan.get("checks") or {}).get("preflight", [])
                      if i.get("code") in ("last_frame_first_frame_missing",
                                           "shape_trait_conflict",
                                           "cross_frame_dim_jump",
                                           "ref_spec_conflict",
                                           "scene_ref_embedded_prop_conflict"))
        issues.append({"code": "visual_plan_blocked", "severity": "reject",
                       "path": "visual_plan.status",
                       "message": "画面计划存在阻塞项，不得发送生成"})
    declared = plan.get("source") or {}
    if declared.get("source_digest") != script_digest(script):
        issues.append({"code": "source_digest_stale", "severity": "reject",
                       "path": "visual_plan.source.source_digest",
                       "message": "画面计划的 source_digest 与当前稿件不一致"})
    return issues


def _restore_plan_spatial_context(plan: dict, issues: list[dict]) -> dict | None:
    """从计划落盘的 `spatial_context` 复原空间上下文，并核对 digest（S04）。

    缺失或 digest 与内容不符时登记 reject，并返回 None；调用方不得回退读取其他脚本。
    """
    from shared.frame_world_projection import build_step02a_spatial_context
    stored = (plan or {}).get("spatial_context")
    if not isinstance(stored, dict) or not stored.get("digest"):
        issues.append({"code": "plan_spatial_context_missing", "severity": "reject",
                       "path": "visual_plan.spatial_context",
                       "message": "画面计划缺少空间上下文快照，无法复算尺寸锚点"})
        return None
    pseudo: dict = {"scene_objects": stored.get("scene_objects") or {}}
    version = stored.get("contract_version")
    if version is not None:
        pseudo["spatial_contract"] = {"version": version,
                                      "spaces": stored.get("spaces") or []}
    rebuilt = build_step02a_spatial_context(pseudo)
    if rebuilt is None or rebuilt["digest"] != stored.get("digest"):
        issues.append({"code": "plan_spatial_context_drift", "severity": "reject",
                       "path": "visual_plan.spatial_context.digest",
                       "message": "空间上下文快照与其 digest 不一致（计划被改过）"})
        return None
    # Replay spans predecessor shots even for a subset plan; do not reconstruct
    # it from selected execution units. Keep its integrity separate from the
    # established spatial/execution binding digest.
    if "world_state_shots" in rebuilt and "world_state_shots" not in stored:
        issues.append({"code": "plan_world_state_missing", "severity": "reject",
                       "path": "visual_plan.spatial_context.world_state_shots",
                       "message": "Typed visual plan must be rebuilt with its world-state replay"})
        return None
    world = stored.get("world_state_shots")
    if "world_state_shots" in stored or "world_state_digest" in stored:
        if not isinstance(world, dict) or script_digest(world) != stored.get("world_state_digest"):
            issues.append({"code": "plan_world_state_drift", "severity": "reject",
                           "path": "visual_plan.spatial_context.world_state_digest",
                           "message": "Persisted world-state replay fingerprint changed"})
            return None
        rebuilt["world_state_shots"] = world
    if isinstance(stored.get("prop_names"), dict):
        rebuilt["prop_names"] = dict(stored["prop_names"])
    return rebuilt


def verify_plan_execution(plan: dict, *, characters: list | None = None,
                          check_reference_files: bool = True) -> list[dict]:
    """发送前：**计划里的最终提示与参考摘要必须仍能由计划自己的参数复算出来**.

    2026-11-12（复核 P2）：`validate_plan_identity` 只核上游身份（绑定/scope/digest），
    不核计划内部的最终提示与参考文件。于是「计划被改过」「参考文件在计划之后被替换」
    都能通过身份检查，而生成侧仍然照旧构建请求——出现「计划验收通过、发送内容没采用
    计划」的假贯通。本函数补的就是这一段：

    - 逐帧用 `execution.unit` 重算 `compose_frame_prompt`，与计划记录的 `prompt` 比对；
    - 逐参考重算文件 sha256，与计划记录的 `sha256` 比对（文件缺失也算失配）。

    Returns:
        问题列表（空 = 通过）；每条含 `code` / `severity` / `path` / `message`。
    """
    import hashlib as _hashlib
    from pathlib import Path as _Path

    issues: list[dict] = []
    chars = list(characters or [])
    spatial_ctx: dict | None = None
    spatial_loaded = False
    for shot in (plan or {}).get("shots") or []:
        if not isinstance(shot, dict):
            continue
        idx = shot.get("shot_index")
        unit = ((shot.get("execution") or {}).get("unit"))
        if not isinstance(unit, dict):
            issues.append({"code": "plan_execution_missing", "severity": "reject",
                           "path": f"visual_plan.shots[{idx}].execution",
                           "message": "计划缺少生成侧要消费的执行参数"})
            continue
        if str(unit.get("index")) != str(idx):
            issues.append({"code": "plan_execution_identity", "severity": "reject",
                           "path": f"visual_plan.shots[{idx}].execution.unit",
                           "message": f"执行参数属于镜 {unit.get('index')}，与条目镜 {idx} 不一致"})
            continue
        for frame in shot.get("frames") or []:
            if not isinstance(frame, dict):
                continue
            kind = frame.get("kind") or frame.get("frame")
            if not spatial_loaded:
                # 只有需要复算提示时才核对空间快照（无执行单元的计划不要求它）
                spatial_ctx = _restore_plan_spatial_context(plan, issues)
                spatial_loaded = True
            kf_index = None
            if kind == "kf":
                label = str(frame.get("frame") or "")
                kfs = unit.get("keyframes")
                if isinstance(kfs, list):
                    kf_index = next((i for i, row in enumerate(kfs)
                                     if isinstance(row, dict) and label == f"kf{i}"), None)
                if kf_index is None:
                    issues.append({
                        "code": "plan_execution_identity", "severity": "reject",
                        "path": f"visual_plan.{frame.get('frame_id')}.frame",
                        "message": "计划关键帧不对应执行参数中的槽位",
                    })
                    continue
            prompt, err = _frame_prompt(unit, chars, str(kind), kf_index=kf_index,
                                        spatial_context=spatial_ctx)
            if err or prompt != frame.get("prompt"):
                issues.append({
                    "code": "plan_prompt_drift", "severity": "reject",
                    "path": f"visual_plan.{frame.get('frame_id')}.prompt",
                    "message": ("计划的最终提示与执行参数复算结果不一致"
                                + (f"（{err}）" if err else "")),
                })
            if not check_reference_files:
                continue
            for ref in frame.get("references") or []:
                if not isinstance(ref, dict):
                    continue
                expected = str(ref.get("sha256") or "")
                path = str(ref.get("path") or "")
                if not path:
                    # F4：缺 path/sha 不能静默跳过——否则被篡改的计划删掉字段
                    # 就能绕过参考摘要重算。缺任一项都按参考缺失拒收。
                    issues.append({
                        "code": "plan_reference_missing", "severity": "reject",
                        "path": f"visual_plan.{frame.get('frame_id')}.references",
                        "message": "参考条目缺少 path，无法核对参考身份"})
                    continue
                if not expected:
                    from shared.ref_compose import _is_planned_frame_or_sheet
                    if (
                        ref.get("prepared") is None
                        and ref.get("materialized_at_execution") is True
                        and _is_planned_frame_or_sheet(path)
                    ):
                        # Deferred runtime artifact (e.g., planned first_frame or ref_sheet) is
                        # materialized during execution and has no pre-run sha256.
                        continue
                    issues.append({
                        "code": "plan_reference_missing", "severity": "reject",
                        "path": f"visual_plan.{frame.get('frame_id')}.references",
                        "message": f"参考条目缺少 sha256，无法核对参考身份：{path}"})
                    continue
                target = _Path(path)
                if not target.is_file():
                    issues.append({
                        "code": "plan_reference_missing", "severity": "reject",
                        "path": f"visual_plan.{frame.get('frame_id')}.references",
                        "message": f"计划引用的参考文件不存在：{path}"})
                    continue
                actual = _hashlib.sha256(target.read_bytes()).hexdigest()
                if actual != expected:
                    issues.append({
                        "code": "plan_reference_drift", "severity": "reject",
                        "path": f"visual_plan.{frame.get('frame_id')}.references",
                        "message": f"参考文件在计划之后被替换：{path}"})
    return issues


def verify_plan_changes(plan: dict, script: dict, *,
                        protection: dict | None = None) -> list[dict]:
    """消费前：计划单元相对**冻结原稿**的变化必须仍在授权与保护范围内.

    2026-11-12 复核：`verify_plan_execution` 只能证明「计划自洽」——单元和提示一起
    变化时，内部一致性检查完全无法独立守住上游内容保护。这里把计划代表的合并结果
    还原成一份稿件，交给 :func:`shared.execution_contract.validate_execution_changes`
    逐路径判定：受保护字段、需语义证据字段、越界字段、缺理由字段四类都会被拒。
    """
    from shared.execution_contract import validate_execution_changes

    binding = (plan or {}).get("execution_binding")
    if not isinstance(binding, dict):
        return [{"code": "execution_binding_missing", "severity": "reject",
                 "path": "visual_plan.execution_binding",
                 "message": "画面计划没有执行绑定，无法核对变化范围"}]
    units: dict[int, dict] = {}
    for entry in (plan or {}).get("shots") or []:
        if not isinstance(entry, dict):
            continue
        unit = ((entry.get("execution") or {}).get("unit"))
        if isinstance(unit, dict):
            try:
                units[int(entry.get("shot_index"))] = unit
            except (TypeError, ValueError):
                continue
    after = copy.deepcopy(script)
    if isinstance(after.get("shots"), list):
        after["shots"] = [
            {k: v for k, v in units[int(s.get("index", -1))].items()
             if not str(k).startswith("_")}
            if int(s.get("index", -1)) in units else s
            for s in after["shots"] if isinstance(s, dict)]
    if isinstance(after.get("hook"), dict) and 0 in units:
        after["hook"] = {k: v for k, v in units[0].items()
                         if not str(k).startswith("_")}
    allowed = list((plan or {}).get("allowed_changes") or VISUAL_ALLOWED_CHANGES)
    issues = validate_execution_changes(script, after, binding=binding,
                                        allowed_changes=allowed, protection=protection)
    stored = (plan or {}).get("spatial_context")
    if not issues and isinstance(stored, dict) and "world_state_digest" in stored:
        from shared.frame_world_projection import build_step02a_spatial_context

        current = build_step02a_spatial_context(after) or {}
        if script_digest(current.get("world_state_shots")) != stored["world_state_digest"]:
            issues.append({"code": "plan_world_state_drift", "severity": "reject",
                           "path": "visual_plan.spatial_context.world_state_digest",
                           "message": "Current world-state replay changed; rebuild the visual plan"})
    return issues


def verify_plan_coverage(plan: dict, *, only_indices: set | None = None,
                         frames: set | None = None,
                         script: dict | None = None) -> list[dict]:
    """消费前：**请求的镜头与帧必须都在计划里**，否则拒绝发送（不允许回退原稿）.

    2026-11-12 复核：任务构造此前是 `_plan_units.get(idx, shot)`——显式请求的镜头
    没被计划覆盖时仍会用原稿生成。计划模式下缺单元必须零调用拒收。

    2026-11-13 复核补充（F1）：`only_indices is None` 表示**全量运行**，此时必须用
    完整稿 `script["shots"]` 的全集比较，而不是计划自己的条目——否则计划漏掉的
    镜头不会出现在 `wanted` 里，主入口随后又把 `only_indices` 收窄为计划镜头，
    漏镜就被静默跳过。只有显式给出 `only_indices` 时才保留「只核请求范围」语义。
    """
    issues: list[dict] = []
    entries: dict[int, dict] = {}
    for entry in (plan or {}).get("shots") or []:
        if not isinstance(entry, dict):
            continue
        try:
            entries[int(entry.get("shot_index"))] = entry
        except (TypeError, ValueError):
            continue
    if only_indices is not None:
        wanted = sorted(int(i) for i in only_indices)
    elif isinstance(script, dict):
        wanted = sorted({
            int(shot.get("index"))
            for shot in (script.get("shots") or [])
            if isinstance(shot, dict) and shot.get("index") is not None
        })
    else:
        wanted = sorted(entries)
    for idx in wanted:
        entry = entries.get(idx)
        if entry is None:
            issues.append({"code": "plan_coverage_missing_shot", "severity": "reject",
                           "path": f"visual_plan.shots[{idx}]",
                           "message": f"镜头 {idx} 不在画面计划内，计划模式不得回退原稿"})
            continue
        if not frames:
            continue
        labels = {str(f.get("frame")) for f in entry.get("frames") or []
                  if isinstance(f, dict)}
        kinds = {str(f.get("kind")) for f in entry.get("frames") or []
                 if isinstance(f, dict)}
        for token in frames:
            token = str(token)
            if token in ("ff", "lf"):
                ok = token in labels
            elif token == "kf":
                ok = "kf" in kinds
            elif token.startswith("kf"):
                ok = token in labels
            else:
                ok = True
            if not ok:
                issues.append({"code": "plan_coverage_missing_frame",
                               "severity": "reject",
                               "path": f"visual_plan.shots[{idx}].frames",
                               "message": f"镜头 {idx} 的计划里没有请求的帧 {token}"})
    return issues


def write_visual_plan(plan: dict, path: Path) -> Path:
    """原子写候选计划（只写调用方显式给出的路径）."""
    from shared.enhancement_io import commit_json_swap, prepare_json_swap
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    commit_json_swap(target, prepare_json_swap(target, plan, ensure_ascii=False, indent=2))
    return target


# ---------------------------------------------------------------------------
# 生成后的观测核对（显式观测，不假装视觉模型）
# ---------------------------------------------------------------------------

def verify_frame_observations(plan: dict, observations: list[dict]) -> dict:
    """把显式观测记录与计划逐帧对照，返回 ``{checks, attempts}``.

    observation 形状::

        {"frame_id": "shot-2:ff",
         "visible_characters": [...], "visible_props": [...],
         "reference_sha256": {"design_reference": "..."},
         "composition": "..."}

    单个帧失败只让该帧 attempt 失效；其它已验证帧按 frame_id 保留。
    """
    by_id = {frame.get("frame_id"): frame for frame in plan.get("frames") or []}
    attempts: dict[str, dict] = {}
    issues: list[dict] = []
    for obs in observations or []:
        if not isinstance(obs, dict):
            continue
        frame_id = str(obs.get("frame_id") or "")
        frame = by_id.get(frame_id)
        if frame is None:
            issues.append({"code": "observation_unknown_frame", "path": frame_id,
                           "message": "观测记录指向计划中不存在的帧"})
            continue
        frame_issues: list[dict] = []
        expected_chars = set(frame.get("visible_characters") or [])
        expected_props = set(frame.get("visible_props") or [])
        observed_chars = {_text(c) for c in (obs.get("visible_characters") or [])
                          if _text(c)}
        observed_props = {_text(p) for p in (obs.get("visible_props") or []) if _text(p)}
        for missing in sorted(expected_chars - observed_chars):
            frame_issues.append({"code": "required_character_missing", "path": frame_id,
                                 "message": f"计划要求 {missing!r} 可见，观测未检出",
                                 "expected": missing})
        for missing in sorted(expected_props - observed_props):
            frame_issues.append({"code": "required_prop_missing", "path": frame_id,
                                 "message": f"计划要求道具 {missing!r} 可见，观测未检出",
                                 "expected": missing})
        offscreen = set(frame.get("offscreen_speakers") or [])
        for leaked in sorted(offscreen & observed_chars):
            frame_issues.append({"code": "offscreen_speaker_visible", "path": frame_id,
                                 "message": f"画外说话人 {leaked!r} 被观测为可见",
                                 "speaker": leaked})
        expected_refs = {str(r.get("role")): r.get("sha256")
                         for r in (frame.get("references") or []) if r.get("sha256")}
        for role, observed_sha in (obs.get("reference_sha256") or {}).items():
            expected_sha = expected_refs.get(str(role))
            if expected_sha and observed_sha and expected_sha != str(observed_sha):
                frame_issues.append({"code": "reference_identity_mismatch",
                                     "path": f"{frame_id}.references[{role}]",
                                     "message": f"{role} 参考身份摘要与计划不符",
                                     "expected": expected_sha, "actual": observed_sha})
        if obs.get("composition") and frame.get("responsibility"):
            if not str(obs["composition"]).strip():
                frame_issues.append({"code": "composition_unverified", "path": frame_id,
                                     "message": "观测未给出构图描述"})
        ok = not frame_issues
        attempts[frame_id] = {
            "frame_id": frame_id, "status": "verified" if ok else "failed",
            "issues": frame_issues,
        }
        issues.extend(frame_issues)
    return {
        "checks": [
            {"frame_id": fid, "status": rec["status"],
             "issue_codes": sorted({i["code"] for i in rec["issues"]})}
            for fid, rec in attempts.items()
        ],
        "attempts": attempts,
        "issues": issues,
        "verified_count": sum(1 for a in attempts.values() if a["status"] == "verified"),
        "failed_count": sum(1 for a in attempts.values() if a["status"] == "failed"),
    }


def apply_frame_observations(plan: dict, observations: list[dict]) -> dict:
    """把观测结果写回计划副本；失败帧标 failed，其它帧的已验证状态保留."""
    import copy
    updated = copy.deepcopy(plan)
    result = verify_frame_observations(updated, observations)
    by_shot = {s.get("shot_index"): s for s in updated.get("shots") or []}
    for frame in updated.get("frames") or []:
        frame_id = frame.get("frame_id")
        attempt = result["attempts"].get(frame_id)
        if attempt is None:
            continue
        frame["verification"] = attempt
        if attempt["status"] == "failed":
            frame["status"] = "failed"
            shot = by_shot.get(frame.get("shot_index"))
            if shot is not None:
                shot["status"] = "failed_attempt"
    updated["verification"] = {k: v for k, v in result.items() if k != "attempts"}
    updated["unverified"] = [u for u in updated.get("unverified") or []
                             if u.get("path") not in result["attempts"]]
    return updated


_GENERIC_CROWD_ROLES = frozenset({
    "群演", "路人", "群众", "百姓", "侍卫", "士兵", "婢女", "家丁", "庄仆", "伙计",
})


def check_pre_shot_asset_gate(
    script: dict,
    *,
    only_indices: set[int] | None = None,
    frames: set[str] | None = None,
) -> dict:
    """G3/F5 Pre-Shot Asset Gate: read-only check unified with portrait collector."""
    from shared.paths import style_bank_dir
    from shared.vimax_bridge import (
        _frame_spec_closeup,
        _load_portrait_stores_readonly,
        _resolve_style_anchor_path,
        _units_for_indices,
        resolve_character_portrait_assets,
    )
    from shared.character_bank import BankLoadError, StyleBank, style_reason_text
    from shared.prompt_facts import project_frame_facts

    chars = list(script.get("characters") or []) if isinstance(script, dict) else []
    known_named = {
        _text(c.get("identifier") or c.get("name"))
        for c in chars if isinstance(c, dict)
    } - _GENERIC_CROWD_ROLES

    style_anchor = _resolve_style_anchor_path()
    # 找到可用锚图时原因必须是 ok；只有确实找不到时才保留 not_found（否则报告误导）。
    anchor_reason = "ok" if style_anchor else "not_found"
    style_bank_load_error: dict | None = None
    if not style_anchor:
        try:
            _sb = StyleBank()
            _sb.load(read_only=True)
            anchor_reason = str(_sb.get_anchor_for_style().get("reason") or "not_found")
        except BankLoadError as _exc:
            anchor_reason = f"bank_{_exc.reason}"
            style_bank_load_error = {
                "code": "asset_bank_load_error",
                "severity": "reject",
                "reason": _exc.reason,
                "path": _exc.path,
                "message": str(_exc),
            }
    bank_load_error: dict | None = None
    try:
        reg, bank, bank_dir = _load_portrait_stores_readonly()
    except BankLoadError as _exc:
        # 损坏/非法结构必须显式阻断，不能当成“没有肖像”继续放行。
        reg, bank, bank_dir = {}, None, None
        bank_load_error = {"code": "asset_bank_load_error",
                           "severity": "reject", "reason": _exc.reason,
                           "path": _exc.path, "message": str(_exc)}

    all_shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    idx_set = only_indices if only_indices is not None else {
        int(s.get("index", 0)) for s in all_shots
    }
    units = _units_for_indices(script, idx_set) if idx_set else []
    kinds = _frame_kinds(frames)
    missing_portraits: list[dict] = []
    seen_missing: set[tuple[int, str, str]] = set()
    for unit in units:
        s_idx = int(unit.get("index", 0))
        for k in kinds:
            fk = "last_frame" if k == "lf" else ("keyframe" if k == "kf" else "first_frame")
            if fk == "keyframe":
                kf_indices = list(range(len(unit.get("keyframes") or []))) or [None]
            else:
                kf_indices = [None]
            for kf_i in kf_indices:
                proj = project_frame_facts(unit, fk, chars, kf_index=kf_i)
                closeup = _frame_spec_closeup(unit, "keyframe" if fk == "keyframe" else k, kf_i)
                for ent in (proj.get("entities") or []):
                    nm = _text(ent.get("name"))
                    if not nm or nm in _GENERIC_CROWD_ROLES:
                        continue
                    if known_named and nm not in known_named:
                        continue
                    res = resolve_character_portrait_assets(
                        nm,
                        characters=chars,
                        reg=reg,
                        bank=bank,
                        bank_dir=bank_dir,
                        closeup=closeup,
                    )
                    if not res.get("selected_path") or res.get("missing_reason"):
                        reason = str(res.get("missing_reason") or "portrait_not_registered")
                        dedup_key = (s_idx, nm, reason)
                        if dedup_key not in seen_missing:
                            seen_missing.add(dedup_key)
                            missing_portraits.append({
                                "shot_index": s_idx,
                                "frame": k,
                                "character": nm,
                                "reason": reason,
                            })

    issues: list[dict] = []
    if bank_load_error:
        issues.append(bank_load_error)
    if style_bank_load_error:
        issues.append(style_bank_load_error)
    if not style_anchor and not style_bank_load_error:
        # 拒收原因透传：除“确实没有锚点”外，画风不符、历史资产、画风未知、
        # 字段/合同非法都不能伪装成“全局 style_anchor.png 缺失”。
        _style_rejected = bool(anchor_reason) and anchor_reason != "not_found"
        issues.append({
            "code": "style_anchor_rejected" if _style_rejected else "style_anchor_missing",
            "severity": "reject" if _style_rejected else "warn",
            "reason": anchor_reason,
            "path": str(style_bank_dir() / "style_anchor.png"),
            "message": (
                f"全局画风锚点不可用（{anchor_reason}：{style_reason_text(anchor_reason)}）"
                if _style_rejected else
                "全局 style_anchor.png 缺失；缺肖像或空镜帧将无法用视觉参考锚定画风"
            ),
        })
    for item in missing_portraits:
        issues.append({
            "code": "character_portrait_missing",
            "severity": "reject",
            "reason": item["reason"],
            "path": f"shots[{item['shot_index']}].{item['frame']}",
            "character": item["character"],
            "message": f"镜头 {item['shot_index']} 出镜角色「{item['character']}」肖像不可用（{item['reason']}）",
        })
    status = "blocked" if (missing_portraits or bank_load_error
                           or style_bank_load_error) else "ok"
    return {
        "status": status,
        "style_anchor": style_anchor,
        "style_anchor_reason": anchor_reason,
        "missing_portraits": missing_portraits,
        "issues": issues,
    }


# ---------------------------------------------------------------------------
# S04：发声执行契约 → 帧要求（首帧口型起始/闭口状态）
# ---------------------------------------------------------------------------

def speech_frame_requirements(shot: dict, execution: dict, *,
                              frame_labels: set | None = None) -> list[str]:
    """纯函数：该镜发声契约对**帧**的要求（只读 `resolve_speech_execution` 读数）.

    - `spoken` + 嘴部可见且窗口从 0 开始 ⇒ 首帧应体现对应口型起始状态；
    - 窗口起点 > 0 ⇒ 首帧不得提前张口（体现占嘴/闭口状态）；
    - `inner_monologue` / `narration` ⇒ 画内人物不因此张口，不加口型要求；
    - 占嘴区间原样列出，用于首帧闭口状态；
    - 未计划首帧 / 帧身份失配 ⇒ 只标「缺口」，不伪造要求（`attach_*` 负责帧身份）。

    `frame_labels` 给定时是该镜计划里实际存在的帧标签集合（如 `{"ff", "lf"}`）；
    `None` 表示调用方未提供帧清单（按首帧存在处理）。
    """
    from shared import speech_execution as se

    if not isinstance(execution, dict) \
            or str(execution.get("status") or "") != se.STATUS_RESOLVED:
        return []
    idx = (shot or {}).get("index")
    shots = execution.get("shots") or {}
    entry = shots.get(idx) or shots.get(str(idx)) or {}
    windows = sorted((w for w in (entry.get("windows") or []) if isinstance(w, dict)),
                     key=lambda w: (float(w.get("start_sec") or 0),
                                    float(w.get("end_sec") or 0),
                                    str(w.get("voice_ref") or "")))
    blocks = sorted((b for b in (entry.get("mouth_blocks") or []) if isinstance(b, dict)),
                    key=lambda b: (float(b.get("start_sec") or 0),
                                   float(b.get("end_sec") or 0),
                                   str(b.get("actor") or "")))
    if not windows and not blocks:
        return []
    labels = None if frame_labels is None else {str(x) for x in frame_labels}
    if labels is not None and "ff" not in labels:
        return ["缺口：本镜未计划首帧，发声起点无法与首帧对齐；不伪造口型要求"]

    lines: list[str] = []
    for block in blocks:
        start = float(block["start_sec"])
        end = float(block["end_sec"])
        if start <= 0.0 < end:
            lines.append("首帧（0.00s）：%s 处于占嘴状态（%s），保持闭口"
                         % (block.get("actor") or "（未知）",
                            block.get("reason") or "动作占嘴"))

    for window in windows:
        delivery = str(window.get("voice_delivery") or "")
        mouth = str(window.get("mouth_visibility") or "")
        who = str(window.get("speaker") or "").strip() or "（旁白）"
        ref = str(window.get("voice_ref") or "")
        start = float(window["start_sec"])
        end = float(window["end_sec"])
        if delivery == se.DELIVERY_SPOKEN and mouth == se.MOUTH_VISIBLE:
            if start > 0.0:
                reasons = [str(b.get("reason") or "动作占嘴") for b in blocks
                           if str(b.get("actor") or "") == who
                           and float(b["start_sec"]) < start < float(b["end_sec"])]
                state = "；".join(reasons) or "尚未到开口时刻"
                lines.append(
                    "首帧（0.00s）：%s 不得提前张口（%s），到 %.2f–%.2fs 才开口说 %s"
                    % (who, state, start, end, ref))
            else:
                lines.append(
                    "首帧（0.00s）：%s 应处于开口起始状态（%s，口型起始，不提前说完文本）"
                    % (who, ref))
        elif delivery in (se.DELIVERY_INNER, se.DELIVERY_NARRATION):
            lines.append("首帧：画内人物不因 %s 张口（%s），不加口型要求" % (ref, delivery))
        elif delivery == se.DELIVERY_SPOKEN and mouth != se.MOUTH_VISIBLE:
            lines.append("首帧：%s 嘴部 %s，不做口型要求（%s）"
                         % (who, mouth or "未知", ref))
    return list(dict.fromkeys(lines))


def attach_speech_frame_requirements(plan: dict, execution: dict) -> dict:
    """把发声帧要求写进画面计划（**原地**，只在契约 resolved 时）.

    无契约（legacy/missing/invalid）⇒ 一个字段都不加，旧计划逐字不变。
    """
    from shared import speech_execution as se

    if not isinstance(plan, dict) or not isinstance(execution, dict) \
            or str(execution.get("status") or "") != se.STATUS_RESOLVED:
        return plan
    for entry in plan.get("shots") or []:
        if not isinstance(entry, dict):
            continue
        idx = entry.get("shot_index")
        unit = ((entry.get("execution") or {}).get("unit"))
        if not isinstance(unit, dict):
            unit = {"index": idx}
        frames = [f for f in (entry.get("frames") or []) if isinstance(f, dict)]
        labels = {str(f.get("frame") or "") for f in frames}
        requirements = speech_frame_requirements(unit, execution, frame_labels=labels)
        gaps: list[str] = []
        for frame in frames:
            if str(frame.get("shot_index")) != str(idx):
                gaps.append("帧身份失配：%s 属于镜 %s，与计划条目镜 %s 不一致"
                            % (frame.get("frame_id"), frame.get("shot_index"), idx))
                continue
            frame_id = str(frame.get("frame_id") or "")
            if frame_id and not frame_id.startswith("shot-%s:" % idx):
                gaps.append("帧身份失配：%s 的 frame_id 不属于镜 %s" % (frame_id, idx))
        if gaps:
            # 帧身份失配时只标缺口，不把要求绑到可能错误的帧上。
            entry["speech_frame_gaps"] = gaps
        elif requirements:
            entry["speech_requirements"] = requirements
            # 首帧是口型起始/闭口状态的承担者：同一条要求挂到 ff 帧条目，
            # 生成侧按帧读取时不必再从镜头级备注反查。
            for frame in frames:
                if str(frame.get("frame") or "") == "ff":
                    frame["speech_requirements"] = list(requirements)
    return plan


__all__ = [
    "VISUAL_PLAN_SCHEMA", "VISUAL_PLAN_STAGE", "VISUAL_ALLOWED_CHANGES",
    "VisualPlanError", "build_visual_plan", "validate_plan_identity",
    "write_visual_plan", "verify_frame_observations", "apply_frame_observations",
    "check_pre_shot_asset_gate", "speech_frame_requirements",
    "attach_speech_frame_requirements",
]

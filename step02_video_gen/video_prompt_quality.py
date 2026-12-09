"""Step02b video-prompt quality gate.

Ownership contract:
- Step01 owns story facts, image-safe frame fields, and timing structure.
- Seedream skill governs image prompt construction (step02a).
- Seedance skill governs video prompt construction (step02b): duration,
  motion, camera, transitions, fixed-camera and audio capabilities belong here.

This module checks the prompt actually built for video generation, not the
legacy Step01 aggregate prompt.
"""
from __future__ import annotations

import copy
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from shared.json_io import atomic_dump_json
from shared.model_caps import active_video_duration_cap, active_video_prompt_cap
from shared.paths import chapter_dir
from shared.quality_gate import attach_gate_metadata


_MOVEMENT_WORDS = (
    "推镜", "推近", "推进", "拉镜", "拉远", "拉出", "跟拍", "摇镜", "摇摄",
    "移镜", "横移", "环绕", "仰拍", "俯拍", "仰角", "俯角",
    "固定机位", "固定镜头", "静态锁定",
)

# 相互矛盾的运镜组合：固定机位 + 任何运动、推 + 拉、仰 + 俯。
# 官方口径是「一个镜头尽量只 1 种运镜」+「避免相互冲突的镜头运动
# （如固定机位 + 快速环绕）」；单条连续长镜 + 时间窗的顺序多运镜是允许的。
_LOCK_WORDS = ("固定机位", "固定镜头", "静态锁定")
_PUSH_WORDS = ("推镜", "推近", "推进")
_PULL_WORDS = ("拉镜", "拉远", "拉出")
_UP_WORDS = ("仰拍", "仰角")
_DOWN_WORDS = ("俯拍", "俯角")

# 时间窗标记：0-5s / 5-12秒 / 【时间窗】 / 【时间分段】
_TIME_WINDOW_RE = re.compile(
    r"\d+(?:\.\d+)?\s*[-–~至到]\s*\d+(?:\.\d+)?\s*(?:s|秒)")
# 顺序标记：「先…再/又/随后/接着」或显式连接词
_SEQUENCE_WORDS = ("随后", "接着", "然后", "继而", "紧接着", "最后")
_SEQUENCE_RE = re.compile(r"先[^。；;]{0,20}(?:再|又|随后|接着)")


def _has_any(text: str, words) -> bool:
    return any(w in text for w in words)


def _camera_movements(text: str) -> list[str]:
    return sorted({w for w in _MOVEMENT_WORDS if w in (text or "")})


def _has_time_window(text: str) -> bool:
    return bool(_TIME_WINDOW_RE.search(text or "")) or any(
        m in (text or "") for m in ("【时间窗", "【时间分段】", "时间窗"))


def _has_sequence_marker(text: str) -> bool:
    return _has_any(text or "", _SEQUENCE_WORDS) or bool(
        _SEQUENCE_RE.search(text or ""))


def _has_conflicting_movements(text: str) -> bool:
    """固定机位 + 运动 = 必然冲突；推/拉、仰/俯只在**无时间窗/顺序**时算冲突.

    官方点名的冲突是「固定机位 + 快速环绕」这类同时成立的组合。推近→拉远、
    仰拍→俯拍在有时间窗/顺序标记时是合法的连续变化，不应一刀切报警。
    """
    text = text or ""
    locked = _has_any(text, _LOCK_WORDS)
    others = [m for m in _camera_movements(text) if m not in _LOCK_WORDS]
    if locked and others:
        return True
    if _has_time_window(text) or _has_sequence_marker(text):
        return False
    if _has_any(text, _PUSH_WORDS) and _has_any(text, _PULL_WORDS):
        return True
    if _has_any(text, _UP_WORDS) and _has_any(text, _DOWN_WORDS):
        return True
    return False


def _camera_stacking_issue(prompt: str) -> dict | None:
    """单镜多运镜的判定（T3）.

    只在这两种情况下报警：
    1. 运镜相互矛盾（固定机位 + 运动；无时间窗/顺序时的推 + 拉、仰 + 俯）；
    2. 多运镜但**既无时间窗也无顺序标记**（模型无法判断先后，易抖动）。

    「一条连续镜头 + 0-5s/5-12s 时间窗」的顺序多运镜放行——这是官方 2.5
    长镜案例的合法形态。返回值只进 warning 报告，**不改变 blocking 语义**。
    """
    moves = _camera_movements(prompt)
    if len(moves) <= 1:
        return None
    if _has_conflicting_movements(prompt):
        return {"reason": "conflicting",
                "message": f"single shot has conflicting camera movements: {moves}"}
    if not (_has_time_window(prompt) or _has_sequence_marker(prompt)):
        return {"reason": "unordered_multi_move",
                "message": f"single shot has multiple camera movements without "
                           f"time window/sequence marker: {moves}"}
    return None


def collect_video_prompt_quality(script: dict) -> dict:
    """Build video prompts and return/write non-blocking video QA report."""
    from step02_video_gen.prompt_builder import _build_prompt, _build_seedance_concise_prompt
    from shared.model_caps import active_video_is_seedance

    work = copy.deepcopy(script)
    shots = list(work.get("shots") or [])
    hook = work.get("hook")
    targets = ([hook] if isinstance(hook, dict) else []) + shots

    warnings: list[dict] = []
    prompt_cap = active_video_prompt_cap() or 0
    duration_cap = active_video_duration_cap() or 0

    for shot in targets:
        if not isinstance(shot, dict):
            continue
        idx = shot.get("index", 0)
        try:
            if active_video_is_seedance():
                prompt = _build_seedance_concise_prompt(shot)
                if prompt_cap:
                    from _video_gen.volcengine_provider import _seedance_compress_prompt
                    prompt = _seedance_compress_prompt(
                        prompt, max_chars=max(200, prompt_cap - 20)
                    )
            else:
                prompt = _build_prompt(shot, work, mode="A")
        except Exception as exc:
            warnings.append({"category": "video_prompt_build", "shot": idx,
                             "message": str(exc)})
            continue
        from shared.prompt_facts import (
            project_video_facts, audit_prompt_against_projection)
        try:
            _proj = project_video_facts(shot, work.get("characters"))
            if _proj.get("spec_present"):
                for p in audit_prompt_against_projection(
                        prompt, _proj, work.get("characters")):
                    p.update({"category": "video_final_prompt_offscreen_entity",
                              "shot": idx})
                    warnings.append(p)
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step02_video_gen/video_prompt_quality.py:collect_video_prompt_quality", _degrade_exc)
        if prompt_cap and len(prompt) > prompt_cap:
            warnings.append({
                "category": "video_prompt_length",
                "shot": idx,
                "message": f"video prompt {len(prompt)} > cap {prompt_cap}",
            })
        moves = _camera_movements(prompt)
        issue = _camera_stacking_issue(prompt)
        if issue:
            warnings.append({
                "category": "video_camera_stacking",
                "shot": idx,
                "message": issue["message"],
                "reason": issue["reason"],
                "movements": moves,
            })
        try:
            duration = float(shot.get("duration_sec") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        if duration_cap and duration > duration_cap:
            warnings.append({
                "category": "video_duration_cap",
                "shot": idx,
                "message": f"duration {duration:.2f}s > model cap {duration_cap}s",
            })

    for prev, curr in zip(shots, shots[1:]):
        if not isinstance(prev, dict) or not isinstance(curr, dict):
            continue
        prev_scene = str(prev.get("scene") or prev.get("location") or "")
        curr_scene = str(curr.get("scene") or curr.get("location") or "")
        if prev_scene and curr_scene and prev_scene != curr_scene:
            transition = str(curr.get("clip_transition") or "").strip()
            if not transition:
                warnings.append({
                    "category": "video_transition_missing",
                    "shot": curr.get("index"),
                    "message": f"scene switch {prev_scene} -> {curr_scene} has no clip_transition",
                })

    payload = {
        "warning_count": len(warnings),
        "warnings": warnings,
        "source": "step02b.prompt_builder._build_prompt",
        "report_type": "prompt_precheck",
        "status": "PASS",
        "skill_contract": ["byted-ark-seedance-skill", "byted-ark-seedream-skill"],
    }
    # v6.103（总计划阶段 7 / 工作包 E）：把「实验可追踪」字段接进生产报告——
    # 它们让静态 prompt 检查、真实视频 QC 与人工 A/B 评分能关联到同一次实验。
    # 只进报表，**不**回写 script、**不**改 revision；缺 experiment_id 时字段为
    # None，老报告读取不受影响。
    from step02_video_gen.experiment_context import (
        apply_upstream_override, build_step02_context)
    payload.update(build_step02_context(script, chapter_dir_path=chapter_dir()))
    apply_upstream_override(payload)
    attach_gate_metadata(payload, script, stage='step02b.video_prompt_quality')
    atomic_dump_json(chapter_dir() / "step02b_prompt_quality.json", payload,
                     ensure_ascii=False, indent=2)
    return payload


def _file_digest(path: Path) -> str:
    import hashlib
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_video_product_quality(script: dict, work_dir: Path, *,
                                 only_indices=None,
                                 failed_count: int = 0,
                                 quota_tripped: bool = False) -> dict:
    """Validate actual Step02b video products and write acceptance report.

    only_indices: 只验收这些镜头（--shots 子集试跑）；None=全章。
    子集报告带 `scope.shots` 与 `issues_by_shot`，与 step02a 的
    `write_image_product_quality` 同构，step04 的子集门禁据此投影。
    """
    from pathlib import Path as _Path
    from shared.paths import SHOT_VIDEO_FILENAME
    from shared.audio_policy import resolve_audio_policy
    from step04_merge.stretch import get_media_duration, has_audio_stream
    from step01_script_gen.quality_issues import RULE_VERSION

    policy = resolve_audio_policy()
    require_audio = policy.effective_merge_mode == "native"
    units = []
    if isinstance(script.get("hook"), dict):
        units.append(script["hook"])
    units.extend([s for s in (script.get("shots") or []) if isinstance(s, dict)])
    if only_indices is not None:
        wanted = {int(i) for i in only_indices}
        available = {int(u.get("index", 0)) for u in units}
        if not wanted or wanted - available:
            raise ValueError(f"invalid shot subset: {sorted(wanted - available)}")
        units = [u for u in units if int(u.get("index", 0)) in wanted]
    missing = []
    outputs = {}
    issues_by_shot: dict = {}
    expected_rev = str(script.get("script_revision") or "").strip()
    for shot in units:
        idx = shot.get("index", 0)
        issue_start = len(missing)
        video = _Path(work_dir) / "shots" / str(idx) / SHOT_VIDEO_FILENAME
        if not video.exists() or video.stat().st_size <= 20 * 1024:
            missing.append(f"shot {idx}: missing/too small {video.name}")
            issues_by_shot[str(idx)] = missing[issue_start:]
            continue
        if expected_rev:
            _req_meta = _Path(work_dir) / "shots" / str(idx) / "video_request.json"
            if _req_meta.is_file():
                try:
                    import json as _json_req
                    _req_data = _json_req.loads(_req_meta.read_text(encoding="utf-8"))
                    _rec_rev = str((_req_data or {}).get("script_revision") or "").strip()
                    if _rec_rev and _rec_rev != expected_rev:
                        missing.append(
                            f"shot {idx}: stale video script_revision={_rec_rev[:12]} != {expected_rev[:12]}"
                        )
                except Exception:
                    pass
        duration = get_media_duration(video)
        if duration <= 0:
            missing.append(f"shot {idx}: duration probe failed")
        if require_audio and not has_audio_stream(video):
            missing.append(f"shot {idx}: missing audio stream")
        issues_by_shot[str(idx)] = missing[issue_start:]
        outputs[str(idx)] = {
            "video": {"path": str(video), "sha1": _file_digest(video)},
            "duration_sec": round(float(duration or 0), 3),
            "has_audio": bool(has_audio_stream(video)),
        }
    if quota_tripped:
        missing.append("quota_exhausted: video quota circuit breaker tripped")
    if failed_count > 0:
        missing.append(f"failed_shots: {failed_count} shot(s) failed")
    payload = {
        "source": "step02b.product_acceptance",
        "report_type": "product_acceptance",
        "rule_version": RULE_VERSION,
        "status": "BLOCK" if missing else "PASS",
        "blocking": bool(missing),
        "quota_exhausted": bool(quota_tripped),
        "failed_count": int(failed_count),
        "missing": missing,
        "outputs": outputs,
        "issues_by_shot": issues_by_shot,
        "scope": {"shots": sorted(int(u.get("index", 0)) for u in units)},
    }
    # v6.103（工作包 E）：产品验收报告同样带上实验上下文与上游状态。
    # ⚠️ **不**在这里把 status 降级成 upstream_blocked：本报告是 step02b/step04 的
    # 准入门（`require_gate(..., verify_outputs=True)`），降级会让「视频已经生成完
    # 了却因为上游 manifest 缺失而无法合并」。上游阻塞的拦截点在**step02a**
    # （生图之前），那里已经 fail-closed；`upstream_gate_status` 字段供报告读者
    # 判断本次产物是否可用于 A/B 结论。
    from step02_video_gen.experiment_context import build_step02_context
    payload.update(build_step02_context(script, chapter_dir_path=chapter_dir()))
    attach_gate_metadata(payload, script, stage="step02b.product_acceptance")
    atomic_dump_json(chapter_dir() / "step02b_quality.json", payload,
                     ensure_ascii=False, indent=2)
    return payload

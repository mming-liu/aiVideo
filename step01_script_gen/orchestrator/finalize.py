# -*- coding: utf-8 -*-
# <split:generated>
"""step01_script_gen.orchestrator.finalize —— 确定性定稿与提交投影（finalize / 折叠重复 / project_for_commit / 钩子开关）.

顶层语句原样迁自 `step01_script_gen/main.py`（2026-11-19 S00–S10 拆分）。
跨模块引用一律经模块属性访问（如 `_rt.X`），测试对
`step01_script_gen.main.X` 的打桩由门面（`orchestrator/_facade.py`）转发到这里。
"""
from __future__ import annotations

import os
import copy

from step01_script_gen.orchestrator import runtime as _mrt
from step01_script_gen.orchestrator import scoring as _msc
from step01_script_gen.orchestrator import repair_apply as _mra
# </split:generated>

# ---- 以下顶层语句原样迁自 step01_script_gen/main.py（tools/split_step01_main.py 生成）----
class FinalizeError(RuntimeError):
    """`finalize_step01_script` 返回了**非空错误**（时间轴不自洽 / 声音身份不成立）.

    为什么要一个专门的类型（2026-10-28）：提交入口原来把 `_finalize` 的失败写成
    `raise ValueError(...)`，再在调用点 `except ValueError` 转成 `finalize_failed`。
    于是 finalize **内部**或它调用的任何代码抛出的 `ValueError`（例如时间轴/窗口
    计算的普通取值错误）都会被记成「finalize 失败」，掩盖真实原因。
    只有这个类型代表「finalize 正常返回、但报告了错误」；其它异常一律向上抛，
    由调用方按崩溃处理，**不**折算成内容结论。
    """


# ============================================================================
# Layer 1: Deterministic Derivation Post-Processing (R02)
# ============================================================================

def _normalize_layout_presence_gaps(script: dict) -> int:
    """R02: 后处理布局在场缺口——复用 `shared.script_preflight.find_layout_presence_gaps`.

    按单角色集合差（前帧在场 & 后帧在场 - 中间帧在场，且中间帧无离场证据）
    把缺失的那个角色条目从最近前序关键帧深拷贝追加进中间帧列表；
    即使中间帧已有其他角色（如张十三、听香）也能精准补齐缺失的那个角色（如杨旭）。
    """
    from shared.script_preflight import find_layout_presence_gaps, _norm as _preflight_norm
    from shared.spatial_contract import entry_in_scene, spatial_contract_verified

    if not isinstance(script, dict):
        return 0
    verified = spatial_contract_verified(script)
    changed = 0
    for shot in (script.get("shots") or []):
        if not isinstance(shot, dict):
            continue
        layouts = shot.get("frame_layouts")
        if not isinstance(layouts, dict):
            continue
        kfs_list = layouts.get("kfs")
        if not isinstance(kfs_list, list) or len(kfs_list) < 3:
            continue

        gaps = find_layout_presence_gaps(shot, verified=verified)
        if not gaps:
            continue

        shot_changed = False
        for gap in sorted(gaps, key=lambda g: g["frame_index"]):
            fi = gap["frame_index"]
            name = gap["name"]
            if fi >= len(kfs_list):
                continue

            src_entry = None
            for prev_idx in range(fi - 1, -1, -1):
                prev_bucket = kfs_list[prev_idx]
                if not isinstance(prev_bucket, list):
                    continue
                for candidate in prev_bucket:
                    if (isinstance(candidate, dict)
                            and entry_in_scene(candidate, verified)
                            and _preflight_norm(candidate.get("name")) == name):
                        src_entry = candidate
                        break
                if src_entry is not None:
                    break
            if src_entry is None:
                continue

            target_bucket = kfs_list[fi]
            if not isinstance(target_bucket, list):
                target_bucket = []
                kfs_list[fi] = target_bucket

            existing = next(
                (e for e in target_bucket
                 if isinstance(e, dict) and _preflight_norm(e.get("name")) == name),
                None,
            )
            if existing is not None:
                if existing.get("on_screen") is False:
                    existing["on_screen"] = True
                    shot_changed = True
                if verified and existing.get("presence") == "absent":
                    existing["presence"] = "present"
                    shot_changed = True
            else:
                target_bucket.append(copy.deepcopy(src_entry))
                shot_changed = True

        if shot_changed:
            changed += 1

    return changed


def _normalize_released_props(script: dict) -> int:
    """R02: 后处理道具放下同步——复用 `cross_field_checks.find_released_props`.

    直接消费 `prop_possession_consistency` 同源检测器识别的精确
    `(shot, frame, character, prop)`，只移除实锤被该角色在该帧释放的那几个道具，
    保留同角色未放下的其它道具与同帧其它角色的道具。
    """
    from step01_script_gen.cross_field_checks import find_released_props

    if not isinstance(script, dict):
        return 0
    changed = 0
    targets = []
    if isinstance(script.get("hook"), dict):
        targets.append(script["hook"])
    targets.extend(s for s in (script.get("shots") or []) if isinstance(s, dict))

    for shot in targets:
        findings = find_released_props(shot)
        if not findings:
            continue
        shot_changed = False
        for rec in findings:
            entry = rec["entry"]
            bad_set = {str(p).strip() for p in rec["props"] if str(p).strip()}
            orig_props = entry.get("props")
            if not isinstance(orig_props, list) or not bad_set:
                continue
            new_props = [p for p in orig_props if str(p).strip() not in bad_set]
            if len(new_props) != len(orig_props):
                entry["props"] = new_props
                shot_changed = True
        if shot_changed:
            changed += 1

    return changed


_PROP_EVIDENCE_RE = None


def _frame_layout_entry_surface(entry) -> str:
    """帧布局条目的承重面（`support.surface`）；缺失/非法结构返回空串."""
    if not isinstance(entry, dict):
        return ""
    support = entry.get("support")
    if isinstance(support, dict):
        return str(support.get("surface") or "").strip()
    return ""


def _surface_from_frame_layouts(shot: dict, name: str) -> str:
    """在同镜 ff/lf/kfs 里找该角色**已登记的承重面**（F3：删补乒乓修复用）."""
    layouts = shot.get("frame_layouts") if isinstance(shot, dict) else None
    if not isinstance(layouts, dict):
        return ""
    buckets = []
    for frame_key in ("ff", "lf"):
        bucket = layouts.get(frame_key)
        if isinstance(bucket, list):
            buckets.append(bucket)
    for bucket in layouts.get("kfs") or []:
        if isinstance(bucket, list):
            buckets.append(bucket)
    for bucket in buckets:
        for entry in bucket:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("name") or "").strip() != name:
                continue
            surface = _frame_layout_entry_surface(entry)
            if surface:
                return surface
    return ""


def _normalize_frame_sandwich_gaps(script: dict) -> int:
    """Layer 1: 首尾帧三明治同步——直接复用 `cross_field_checks` 的同源检测结果.

    1. `frame_presence_gap`：`ff` 与 `lf` 均在场、中间帧 `kf_i` 缺失且无离场/遮挡过渡词 →
       从 `ff` 深拷贝该角色条目补入 `kf_i`（保持 `on_screen=True`；若已有条目但
       被标成 `on_screen=False`/`presence=absent` 则恢复为在场）。
    2. `prop_sandwich_gap`：`ff` 与 `lf` 均持有道具 X、中间帧 `kf_i` 缺 X 且无拾取/脱手/
       夺取过渡词 → 将 X 同步补入 `kf_i` 该角色 `props`。

    直接调用 `cross_field_checks._sandwich_issues` / `_sandwich_prop_issues` 作为唯一判据来源，
    仅同步派生中间帧，不改 `ff`/`lf` 与文本字段，也不放宽任何门禁。
    """
    import re as _re
    from shared.spatial_contract import entry_in_scene, spatial_contract_verified
    from step01_script_gen.cross_field_checks import (
        _name_in_frame_entries,
        _sandwich_issues,
        _sandwich_prop_issues,
        frame_entries,
    )

    if not isinstance(script, dict):
        return 0
    verified = spatial_contract_verified(script)
    changed = 0
    targets = []
    if isinstance(script.get("hook"), dict):
        targets.append(("hook", script["hook"]))
    for s in (script.get("shots") or []):
        if isinstance(s, dict):
            targets.append((s.get("index"), s))

    prop_pat = _re.compile(r"^ff/lf 均持有\s+(.+?)，kf\d+\s+缺失$")
    for shot_id, shot in targets:
        layouts = shot.get("frame_layouts")
        if not isinstance(layouts, dict):
            continue
        kfs_list = layouts.get("kfs")
        if not isinstance(kfs_list, list) or not kfs_list:
            continue

        shot_changed = False
        # 先补全角色三明治空洞（`frame_presence_gap`）
        presence_issues = _sandwich_issues(shot, shot_id, verified=verified)
        ff_entries = frame_entries(shot, "ff")
        for issue in presence_issues:
            if issue.code != "frame_presence_gap":
                continue
            fid = str(issue.frame_id or "")
            if not (fid.startswith("kf") and fid[2:].isdigit()):
                continue
            fi = int(fid[2:])
            if fi >= len(kfs_list):
                continue
            name = str(issue.entity_id or "").strip()
            src_entry = _name_in_frame_entries(ff_entries, name)
            if src_entry is None or not entry_in_scene(src_entry, verified):
                continue
            bucket = kfs_list[fi]
            if not isinstance(bucket, list):
                bucket = []
                kfs_list[fi] = bucket
            existing = _name_in_frame_entries(bucket, name)
            if existing is not None:
                if existing.get("on_screen") is not True:
                    existing["on_screen"] = True
                    shot_changed = True
                if verified and existing.get("presence") == "absent":
                    existing["presence"] = "present"
                    shot_changed = True
            else:
                cloned = copy.deepcopy(src_entry)
                cloned["on_screen"] = True
                if verified:
                    cloned["presence"] = "present"
                # 仅在同镜存在合法承重面时顺带补齐；两端均无 support.surface
                # （如背景群演）时仍同步补入 kfs，避免为躲 warning-only 的
                # char_layout_surface 反而制造 frame_presence_gap blocking。
                if not _frame_layout_entry_surface(cloned):
                    _surface = _surface_from_frame_layouts(shot, name)
                    if _surface:
                        _support = cloned.get("support")
                        if not isinstance(_support, dict):
                            _support = {}
                        _support["surface"] = _surface
                        cloned["support"] = _support
                bucket.append(cloned)
                shot_changed = True

        # 再补全道具三明治空洞（`prop_sandwich_gap`）
        prop_issues = _sandwich_prop_issues(shot, shot_id, verified=verified)
        lf_entries = frame_entries(shot, "lf")
        for issue in prop_issues:
            if issue.code != "prop_sandwich_gap":
                continue
            fid = str(issue.frame_id or "")
            if not (fid.startswith("kf") and fid[2:].isdigit()):
                continue
            fi = int(fid[2:])
            if fi >= len(kfs_list) or not isinstance(kfs_list[fi], list):
                continue
            name = str(issue.entity_id or "").strip()
            kf_entry = _name_in_frame_entries(kfs_list[fi], name)
            if kf_entry is None:
                continue
            m = prop_pat.match(str(issue.evidence or "").strip())
            if m:
                props_to_add = [m.group(1).strip()]
            else:
                ff_e = _name_in_frame_entries(ff_entries, name) or {}
                lf_e = _name_in_frame_entries(lf_entries, name) or {}
                lf_set = {str(p).strip() for p in (lf_e.get("props") or []) if str(p).strip()}
                props_to_add = [
                    str(p).strip() for p in (ff_e.get("props") or [])
                    if str(p).strip() in lf_set
                ]
            if not isinstance(kf_entry.get("props"), list):
                kf_entry["props"] = []
            cur_props = {str(p).strip() for p in kf_entry["props"] if str(p).strip()}
            for prop in props_to_add:
                if prop and prop not in cur_props:
                    kf_entry["props"].append(prop)
                    cur_props.add(prop)
                    shot_changed = True

        if shot_changed:
            changed += 1

    return changed


def _normalize_lf_exit_removal(script: dict) -> int:
    """D3-1: 尾帧不再画出**已离场**的角色（复用 `_presence_issues` 的离场判据）.

    第 1 章镜 13 型：`lf_desc` 写「已没入水中不见」，`frame_layouts.lf` 仍留着潜水者。
    尾帧是「本镜终态」——人已经不在了，布局还挂着他就等于要求模型把画回来。

    **离场口径唯一化（2026-12-05，运行 A/B 实测）**：一律保留条目并置
    `on_screen=false`，**不再删除条目**。旧实现「同帧 >1 人时直接 remove」有两个
    后果：① 与 Prompt 的「保留条目并置 false」两种写法给出不同结果；② 删条目会让
    `static_subject_frame_gap` 认为该角色在尾帧蒸发（它的 `present` 含
    `on_screen=false` 条目），修复轮刚补进来的目标被本步反手抹掉，立刻触发
    `postprocess_target_lost` 整轮回滚。保留条目 + false 同时满足离场语义与在场记录，
    下游按 `is_on_screen()` 计数即可。
    """
    from step01_script_gen.cross_field_checks import _norm_name, _presence_issues

    if not isinstance(script, dict):
        return 0
    changed = 0
    targets = []
    if isinstance(script.get("hook"), dict):
        targets.append(("hook", script["hook"]))
    targets.extend((s.get("index"), s) for s in (script.get("shots") or []) if isinstance(s, dict))

    for shot_id, shot in targets:
        layouts = shot.get("frame_layouts")
        if not isinstance(layouts, dict):
            continue
        # ⚠️ 必须操作**真实桶**：`frame_entries()` 返回的是过滤后的新列表，
        # 在它上面 remove 不会改动布局（改了也白改，统计还会虚报）。
        lf_bucket = layouts.get("lf")
        if not isinstance(lf_bucket, list) or not lf_bucket:
            continue
        lf_entries = [e for e in lf_bucket if isinstance(e, dict)]
        lf_issues = [i for i in _presence_issues(shot, shot_id) if i.frame_id == "lf"]
        if not lf_issues:
            continue
        shot_changed = False
        for issue in lf_issues:
            target = _norm_name(issue.entity_id)
            entry = next((e for e in lf_entries if _norm_name(e.get("name")) == target), None)
            if entry is None:
                continue
            # 统一口径：保留条目 + on_screen=false（见函数 docstring）。
            # 删除会让忽略 on_screen 的消费者把该角色当作「在帧内」，也会让
            # `static_subject_frame_gap` 判成蒸发（它把 false 条目算作在场）。
            if entry.get("on_screen") is not False:
                entry["on_screen"] = False
                shot_changed = True
        if shot_changed:
            changed += 1
    return changed


def _normalize_static_subject_frames(script: dict) -> int:
    """D3-2: 静止主体在 ff/lf 蒸发时按最近的 kfs 条目补齐（复用同源判据）.

    第 1 章镜 17-19 型：尸体只写在 kfs 里，首/尾帧看不见他，视频模型于是让人凭空消失。
    仅在本镜该角色姿态**全程未变**（首末 kf 的 pose+states+props 一致）时自动补齐；一旦
    中途有变化就不猜——保留 `static_subject_frame_gap` 的 visual_risk 交给定向修复。
    """
    from step01_script_gen.cross_field_checks import (
        _name_in_frame_entries,
        _norm_name,
        _static_subject_coverage,
        _static_subject_frame_gap_issues,
    )
    from shared.spatial_contract import is_v1

    if not isinstance(script, dict):
        return 0
    changed = 0
    targets = []
    if isinstance(script.get("hook"), dict):
        targets.append(("hook", script["hook"]))
    targets.extend((s.get("index"), s) for s in (script.get("shots") or []) if isinstance(s, dict))

    typed = is_v1(script)

    def _sig(entry: dict) -> tuple:
        support = entry.get("support")
        support = support if isinstance(support, dict) else {}
        return (str(entry.get("pose") or ""),
                tuple(sorted(str(s) for s in entry.get("states") or [])),
                tuple(sorted(str(p) for p in entry.get("props") or [])),
                support.get("id"), support.get("region_id"), entry.get("position"))

    for shot_id, shot in targets:
        layouts = shot.get("frame_layouts")
        if not isinstance(layouts, dict):
            continue
        kf_buckets = [b for b in (layouts.get("kfs") or []) if isinstance(b, list) and b]
        if not kf_buckets:
            continue
        gaps = _static_subject_frame_gap_issues(shot, shot_id)
        if not gaps:
            continue
        shot_changed = False
        for issue in gaps:
            name = _norm_name(issue.entity_id)
            if not name:
                continue
            seen = [(idx, _name_in_frame_entries(bucket, name))
                    for idx, bucket in enumerate(kf_buckets)]
            seen = [(idx, e) for idx, e in seen if e is not None]
            if not seen:
                continue
            first, last = seen[0][1], seen[-1][1]
            if any(_sig(e) != _sig(first) or e.get("on_screen") is False
                   or e.get("presence") == "absent" for _, e in seen):
                continue  # changed position, support or visibility: do not invent an endpoint
            fid = str(issue.frame_id)
            bucket = layouts.get(fid)
            if not isinstance(bucket, list) or not bucket:
                continue
            if _name_in_frame_entries(bucket, name) is not None:
                continue
            seed = last if fid == "lf" else first
            covered = _static_subject_coverage(shot, fid, seed)
            if covered is False or (typed and covered is not True):
                continue
            bucket.append(copy.deepcopy(seed))
            shot_changed = True
        if shot_changed:
            changed += 1
    return changed


def _sync_char_layout_from_frame_layouts(script: dict) -> int:
    """F1（2026-12-05）：`frame_layouts`（v6.57+ 事实源）单向派生补齐 `char_layout`.

    `multi_person_staging` 的 blocking 语义是「多人同框缺/错 `char_layout`」，而修复轮
    与 Layer 1（MISSING_LAYOUT_SUBJECT / 静止主体补齐）往往先补 `frame_layouts`；旧字段
    `char_layout` 不会自己同步 → 下一轮立刻再报同一条（「修好 A 反手炸出 B」死锁）。

    本步**只做单向派生**：以 ff/lf/kfs 的并集为准，给缺失角色补 `char_layout` 条目；
    不覆写已存在的合法条目、不改文本字段、不增删镜头。位置/朝向取该角色最完整的
    一帧条目（position 缺省回退「画中」，gaze_target 转「面向X」），保证派生条目
    本身能通过 `_check_multi_person_staging`，不会二次引爆 blocking。
    """
    if not isinstance(script, dict):
        return 0
    targets = []
    if isinstance(script.get("hook"), dict):
        targets.append(script["hook"])
    targets.extend(s for s in (script.get("shots") or []) if isinstance(s, dict))
    changed = 0
    for shot in targets:
        layouts = shot.get("frame_layouts")
        if not isinstance(layouts, dict):
            continue
        buckets = []
        for frame_key in ("ff", "lf"):
            bucket = layouts.get(frame_key)
            if isinstance(bucket, list):
                buckets.append(bucket)
        for bucket in layouts.get("kfs") or []:
            if isinstance(bucket, list):
                buckets.append(bucket)
        # 每个角色取「最完整」的一帧条目（字段越多越优先；同分取先出现的）。
        best: dict[str, tuple[int, dict]] = {}
        for bucket in buckets:
            for entry in bucket:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or "").strip()
                if not name:
                    continue
                score = sum(1 for key in ("position", "facing", "gaze_target",
                                          "support", "pose", "role")
                            if entry.get(key))
                if name not in best or score > best[name][0]:
                    best[name] = (score, entry)
        if not best:
            continue
        char_layout = shot.get("char_layout")
        if not isinstance(char_layout, list):
            char_layout = []
            shot["char_layout"] = char_layout
        existing = {str(item.get("name") or "").strip()
                    for item in char_layout if isinstance(item, dict)}
        shot_changed = False
        for name, (_score, entry) in best.items():
            if name in existing:
                continue
            item = {"name": name,
                    "position": str(entry.get("position") or "").strip() or "画中"}
            gaze = str(entry.get("gaze_target") or "").strip()
            if gaze:
                item["facing"] = "面向%s" % gaze
            surface = _frame_layout_entry_surface(entry)
            if surface:
                item["surface"] = surface
            char_layout.append(item)
            shot_changed = True
        if shot_changed:
            changed += 1
    return changed


def apply_layer1_deterministic_sync(script: dict, *, label: str = "") -> dict[str, int]:
    """R02/Layer1: 在修复事务验收前与 finalize 共用的确定性派生同步（幂等）.

    按序执行：连续重复词句折叠 → 邻帧在场缺口补齐 → 首尾帧三明治在场/道具补齐 →
    已离场角色在尾帧置 on_screen=false（保留条目） → 静止主体首尾帧保真 → 已放下道具剔除 →
    frame_layouts→char_layout 单向派生。仅调整可 100% 确定闭合的派生状态，不放宽
    任何门禁。
    """
    tag = f"（{label}）" if label else ""
    prefix = "[FINALIZE]" if label else "[REPAIR]"
    stats = {"repetition": 0, "layout_gaps": 0, "sandwich_gaps": 0,
             "lf_exit_removal": 0, "static_subject_frames": 0, "released_props": 0,
             "char_layout": 0}
    steps = (
        ("repetition", collapse_repetition_fields, "折叠连续重复词句"),
        ("layout_gaps", _normalize_layout_presence_gaps, "补齐布局在场缺口"),
        ("sandwich_gaps", _normalize_frame_sandwich_gaps, "同步首尾帧三明治缺口"),
        ("lf_exit_removal", _normalize_lf_exit_removal, "剔除尾帧已离场角色"),
        ("static_subject_frames", _normalize_static_subject_frames, "补齐静止主体首尾帧"),
        ("released_props", _normalize_released_props, "同步已放下道具"),
        # 必须最后跑：以 ff/lf/kfs 的最终并集为准派生 char_layout，避免前面几步
        # 补进去的帧条目（如静止主体）在 char_layout 侧缺登记。
        ("char_layout", _sync_char_layout_from_frame_layouts, "同步 frame_layouts→char_layout 站位"),
    )
    for key, fn, desc in steps:
        try:
            count = int(fn(script) or 0)
            stats[key] = count
            if count:
                _mrt._logger.info(f"{prefix} {desc} {count} 处{tag}")
        except Exception as exc:
            _mrt._logger.warn(f"{prefix} {desc}失败（保留原版）: {exc}")
    return stats


def _is_hook_enabled() -> bool:
    """运行期读取 HOOK_ENABLED（S16-1 根因 B）.

    `HOOK_ENABLED` 是 import 期常量；同一进程里先 import main、再改
    `os.environ["HOOK_ENABLED"]` 时，提交投影仍按旧值决定 hook 去留，与新进程
    对同一份输入的结果不同（M09 跨进程 revision 分叉）。提交点改为动态读取：
    env 存在时以 env 为准，缺失时回退 import 期常量。
    """
    if _mrt.HOOK_ENABLED != _mrt._HOOK_ENABLED_DEFAULT:
        return bool(_mrt.HOOK_ENABLED)
    raw = os.environ.get("HOOK_ENABLED")
    if raw is None:
        return bool(_mrt.HOOK_ENABLED)
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _hook_max_sends() -> int:
    """运行期读取**钩子分类发送预算**（0..3；缺失/非法回退 import 期常量）.

    2026-11-15（P05 实测）：钩子初始 1 次 + 重复重试 2 次 = 3 次，全部走同一通道；
    固定输入验证需要把它收窄（如 1），否则审计/修复额度会被钩子挤占。
    """
    if _mrt.HOOK_MAX_SENDS != _mrt._HOOK_MAX_SENDS_DEFAULT:
        return max(0, int(_mrt.HOOK_MAX_SENDS))
    raw = os.environ.get("HOOK_MAX_SENDS")
    if raw is None:
        return max(0, int(_mrt.HOOK_MAX_SENDS))
    try:
        return max(0, min(3, int(str(raw).strip())))
    except (TypeError, ValueError):
        return max(0, int(_mrt.HOOK_MAX_SENDS))


#: 视线/指向动词：分句里出现在人名之前时，该人名是动作对象，不是在场证据
#: （只收「X向」方向性动词；「看着某人走来」里对象通常在场，不在此列）
_GAZE_VERBS = ("射向", "看向", "望向", "瞥向", "指向", "转向", "扫向", "投向", "瞪向")

#: 明确非在场/画外/否定/间接提及语境：命中时绝不将角色补入在场布局
_OFFSCREEN_PRE_TOKENS = (
    "不见", "没有", "未见", "未出现", "未曾出现", "未曾现身", "并未现身",
    "空无一人", "离开", "离去", "消失", "并未", "未曾", "不在", "并无", "毫无",
    "画外", "画面外", "画面之外", "镜外", "镜头外", "幕后",
    "门外", "屋外", "窗外", "岸外", "墙外", "船外",
    "传来", "响起", "传出", "只听", "听见", "听到", "听得", "闻得",
    "想起", "想到", "回想", "回忆", "提及", "提到", "谈及", "谈起",
    "提起", "说起", "议论", "寻思", "思念", "挂念", "打听", "听闻", "听说",
    "呼唤", "寻找", "寻觅", "去寻", "找寻", "为了", "梦中", "心中", "脑海",
)
_OFFSCREEN_POST_TOKENS = (
    "画外", "画面外", "画面之外", "镜外", "镜头外", "幕后",
    "门外", "屋外", "窗外", "岸外", "墙外", "船外",
    "未现身", "并未现身", "不在场", "未在场", "未上镜", "未入画",
    "未出现", "没入水中", "潜入水中", "沉入水中", "消失在",
)


def _sync_missing_onscreen_layout_entries(script: dict, *, skip_shot_indices=None) -> int:
    """确定性补齐 prompt/ff/lf/kfs 中「明确在场、布局完全漏登记」的已注册角色条目，并同步 char_layout.

    严格口径：
      - 只补顶层 `characters[].identifier` 已注册角色；
      - 排除画外/否定/视线宾语/听觉或抽象提及等非在场语境（真正画外提及保留 leak 阻断）；
      - 目标帧已存在该角色条目（含显式 `on_screen=false`）绝不覆盖；
      - 补齐后同步 `char_layout`（通过 `_sync_char_layout_from_frame_layouts`）。
    """
    import copy as _copy
    import re as _re
    names = [str(c.get("identifier") or "").strip()
             for c in (script.get("characters") or []) if isinstance(c, dict)]
    names = [n for n in names if n]
    if not names:
        return 0

    _clause_sep = _re.compile(r"[，。；,;！？!?]")
    _post_noun_re = _re.compile(
        r"^(?:的?(?:声音|喊声|呼喊|笑声|哭声|脚步声|话音|话语|嘱托|名字|命令|吩咐|消息|下落|踪影|流言))"
    )
    _post_absent_re = _re.compile(
        r"^(?:已|仍|早|已然|已经)?(?:离开|离去|消失|不在|不见|未出现|没入|潜入|退去|退下|退走)"
    )

    def _match_clauses(name: str, text: str):
        for m in _re.finditer(_re.escape(name), text or ""):
            c_start = 0
            for sep in _clause_sep.finditer(text[:m.start()]):
                c_start = sep.end()
            sep_after = _clause_sep.search(text[m.end():])
            c_end = m.end() + sep_after.start() if sep_after else len(text)
            pre = text[c_start:m.start()]
            post = text[m.end():c_end]
            prefix = text[max(0, m.start() - 12):m.start()]
            yield text[c_start:c_end], pre, post, prefix

    def _clause_is_offscreen_or_object(pre: str, post: str, prefix: str) -> bool:
        if any(neg in prefix or neg in pre for neg in _OFFSCREEN_PRE_TOKENS):
            return True
        if pre.rstrip().endswith(("无", "非", "喊", "叫", "唤")):
            return True
        # 2026-11-22（S14 M04 ch2 镜15）：视线/指向动作的**宾语**不是在场证据
        if any(v in pre for v in _GAZE_VERBS):
            return True
        if any(tok in post for tok in _OFFSCREEN_POST_TOKENS):
            return True
        _post_s = post.strip()
        if _post_noun_re.match(_post_s) or _post_absent_re.match(_post_s):
            return True
        return False

    def _visible(name: str, text: str) -> bool:
        if not text:
            return False
        for _clause, pre, post, prefix in _match_clauses(name, text):
            if _clause_is_offscreen_or_object(pre, post, prefix):
                continue
            return True
        return False

    def _position(name: str, text: str, fallback: str) -> str:
        tokens = ("画中偏左", "画中偏右", "画左", "画右", "画中",
                  "船头", "船尾", "船中", "岸边", "岸上", "水面", "前景", "背景",
                  "左侧", "右侧")
        for clause, pre, post, prefix in _match_clauses(name, text):
            if any(neg in prefix or neg in pre for neg in _OFFSCREEN_PRE_TOKENS):
                continue
            if any(v in pre for v in _GAZE_VERBS):
                continue
            for token in tokens:
                if token in clause:
                    return token
        for token in tokens:
            if token in (text or ""):
                return token
        return fallback or "画面内"

    from step01_script_gen.chapter_handoff import sanitize_layout_pose

    _completed_paren_prefix_re = _re.compile(r"^[（(][^）)\n]*[）)]\s*")
    _pose_redundant_prefix_re = _re.compile(r"^(?:的|是|在|正|已|仍|还)+")
    _pose_redundant_suffix_re = _re.compile(r"(可见|出现|位于|站在|坐在|跪在|躺在)$")

    def _cap_pose_cleanly(frag: str, *, other_names: list[str], limit: int = 18) -> str:
        cleaned = sanitize_layout_pose(frag, other_names=other_names, strict_other_cut=True)
        if not cleaned:
            return ""
        if len(cleaned) <= limit:
            return cleaned
        head = cleaned[:limit]
        # 超长时优先停在顿号/空格边界，再洗截断残尾（绝不留下「…与」等半截词）
        for sep in ("、", " "):
            cut = head.rfind(sep)
            if cut >= 4:
                head = head[:cut]
                break
        return sanitize_layout_pose(head, other_names=other_names, strict_other_cut=True)

    def _pose(name: str, text: str, fallback: str) -> str:
        other_names = [n for n in names if n != name]
        clean_fallback = sanitize_layout_pose(
            fallback, other_names=other_names, strict_other_cut=True,
        )
        for _clause, pre, post, prefix in _match_clauses(name, text or ""):
            if _clause_is_offscreen_or_object(pre, post, prefix):
                continue
            raw_post = post.strip()
            # 括号外貌注释若与动作同在一条分句内，先剥完整括号前注再提姿态
            stripped = _completed_paren_prefix_re.sub("", raw_post).strip()
            # 若紧跟未闭合「（外貌...」且无后续实质动作，跳过以免把「（魁梧大汉」当成姿态
            if stripped.startswith(("（", "(")):
                stripped = ""
            frag = _pose_redundant_prefix_re.sub("", stripped).strip()
            frag = sanitize_layout_pose(frag, other_names=other_names, strict_other_cut=True)
            frag = _pose_redundant_suffix_re.sub("", frag).strip()
            frag = _cap_pose_cleanly(frag, other_names=other_names)
            if frag:
                return frag
        return clean_fallback or "按本帧描述"

    def _entry_for(name, text, existing, seed):
        base = _copy.deepcopy(existing or seed or {})
        support = base.get("support") or {}
        if not support:
            for cand in (seed or {}).get("_all_entries") or []:
                if isinstance(cand, dict) and cand.get("support"):
                    # 借同镜他人的支撑物时只沿用**物体**（id/kind，同一条船/同一张桌），
                    # 不沿用他的**座位面**——否则凭空占了别人的位置（S14 M04 ch2 镜15）。
                    support = {k: v for k, v in _copy.deepcopy(cand["support"]).items()
                               if k != "surface"}
                    break
        return {
            "name": name,
            "on_screen": True,
            "position": _position(name, text, str(base.get("position") or "")),
            "pose": _pose(name, text, str(base.get("pose") or "")),
            "gaze_target": str(base.get("gaze_target") or "画面内"),
            "props": _copy.deepcopy(base.get("props") or []),
            "support": _copy.deepcopy(support or {}),
            "states": list(dict.fromkeys(list(base.get("states") or []) + ["在场"])),
        }

    _skip_set = set(skip_shot_indices or ())
    added = 0
    prev_entries = []
    for shot in script.get("shots") or []:
        if not isinstance(shot, dict):
            continue
        _sidx = shot.get("index")
        if _skip_set and (_sidx in _skip_set or str(_sidx) in _skip_set):
            layouts = shot.get("frame_layouts")
            if isinstance(layouts, dict):
                prev_entries = [e for e in (layouts.get("lf") or []) if isinstance(e, dict)]
            continue
        layouts = shot.get("frame_layouts")
        if not isinstance(layouts, dict):
            layouts = {}
            shot["frame_layouts"] = layouts
        all_entries = []
        for key in ("ff", "lf"):
            if isinstance(layouts.get(key), list):
                all_entries.extend(layouts[key])
        for kf_list in (layouts.get("kfs") or []):
            if isinstance(kf_list, list):
                all_entries.extend(kf_list)
        for e in all_entries:
            if isinstance(e, dict) and e.get("on_screen", True):
                e["_all_entries"] = all_entries
        known = {str(e.get("name") or ""): e for e in all_entries if isinstance(e, dict)}
        known.update({str(e.get("name") or ""): e for e in prev_entries
                      if isinstance(e, dict) and e.get("name")})
        ff_desc = str(shot.get("ff_desc") or "")
        lf_desc = str(shot.get("lf_desc") or "")
        frames = [("ff", ff_desc), ("lf", lf_desc)]
        kfs = shot.get("keyframes") or []
        if not isinstance(layouts.get("kfs"), list):
            layouts["kfs"] = []
        kf_layouts = layouts["kfs"]
        kf_descs: dict[int, str] = {}
        for i, kf in enumerate(kfs):
            if isinstance(kf, dict):
                desc = str(kf.get("desc") or "")
                kf_descs[i] = desc
                frames.append(("kfs[%d]" % i, desc))
        shot_added_names: set[str] = set()
        for fkey, text in frames:
            if not text:
                continue
            if fkey.startswith("kfs["):
                idx = int(fkey[4:-1])
                while len(kf_layouts) <= idx:
                    kf_layouts.append([])
                target = kf_layouts[idx]
                if not isinstance(target, list):
                    target = []
                    kf_layouts[idx] = target
            else:
                target = layouts.get(fkey)
                if not isinstance(target, list):
                    target = []
                    layouts[fkey] = target
            present = {str(e.get("name") or "").strip() for e in target if isinstance(e, dict)}
            for name in names:
                if name in present or not _visible(name, text):
                    continue
                entry = _entry_for(name, text, known.get(name),
                                   {"_all_entries": all_entries})
                entry.pop("_all_entries", None)
                target.append(entry)
                known[name] = entry
                all_entries.append(entry)
                entry["_all_entries"] = all_entries
                shot_added_names.add(name)
                added += 1
                _mrt._logger.info("[FINALIZE] 自动补齐漏登记的在场角色布局条目: shot=%s frame=%s name=%s"
                             % (shot.get("index"), fkey, name))

        # 镜头级 prompt 肯定在场但任何帧都未登记 on_screen=true 时，补入缺失帧
        prompt_text = str(shot.get("prompt") or "")
        if prompt_text:
            on_screen_any = {
                str(e.get("name") or "").strip()
                for b in [layouts.get("ff"), layouts.get("lf"), *kf_layouts]
                if isinstance(b, list)
                for e in b if isinstance(e, dict) and e.get("on_screen", True)
            }
            for name in names:
                if name in on_screen_any or not _visible(name, prompt_text):
                    continue
                prompt_buckets: list[tuple[str, str, list]] = []
                for fkey, ftext in (("ff", ff_desc), ("lf", lf_desc)):
                    b = layouts.get(fkey)
                    if not isinstance(b, list):
                        b = []
                        layouts[fkey] = b
                    prompt_buckets.append((fkey, ftext, b))
                for i, b in enumerate(kf_layouts):
                    if isinstance(b, list):
                        prompt_buckets.append(("kfs[%d]" % i, kf_descs.get(i, ""), b))
                for fkey, ftext, target in prompt_buckets:
                    present = {str(e.get("name") or "").strip()
                               for e in target if isinstance(e, dict)}
                    if name in present:
                        continue
                    if ftext and name in ftext and not _visible(name, ftext):
                        continue
                    entry = _entry_for(name, prompt_text, known.get(name),
                                       {"_all_entries": all_entries})
                    entry.pop("_all_entries", None)
                    target.append(entry)
                    known[name] = entry
                    all_entries.append(entry)
                    entry["_all_entries"] = all_entries
                    shot_added_names.add(name)
                    added += 1
                    _mrt._logger.info(
                        "[FINALIZE] 自动补齐漏登记的在场角色布局条目（prompt）: "
                        "shot=%s frame=%s name=%s" % (shot.get("index"), fkey, name))

        # 本镜新补入 ff 与 lf 的角色若在既有 kfs 中仍缺登记（且无过渡/否定），同步补入 kfs 防三明治空洞
        if shot_added_names and kf_layouts:
            ff_on = {str(e.get("name") or "").strip()
                     for e in (layouts.get("ff") or [])
                     if isinstance(e, dict) and e.get("on_screen", True)}
            lf_on = {str(e.get("name") or "").strip()
                     for e in (layouts.get("lf") or [])
                     if isinstance(e, dict) and e.get("on_screen", True)}
            motion_blob = str(shot.get("motion_desc") or "")
            from step01_script_gen.cross_field_checks import _SANDWICH_TRANSIT_WORDS
            has_transit = any(w in motion_blob for w in _SANDWICH_TRANSIT_WORDS)
            if not has_transit:
                for name in sorted(shot_added_names & ff_on & lf_on):
                    seed_entry = known.get(name)
                    seed_text = ff_desc or lf_desc or prompt_text
                    for i, target in enumerate(kf_layouts):
                        if not isinstance(target, list):
                            continue
                        present = {str(e.get("name") or "").strip()
                                   for e in target if isinstance(e, dict)}
                        if name in present:
                            continue
                        ktext = kf_descs.get(i, "")
                        if ktext and name in ktext and not _visible(name, ktext):
                            continue
                        entry = _entry_for(name, seed_text, seed_entry,
                                           {"_all_entries": all_entries})
                        entry.pop("_all_entries", None)
                        target.append(entry)
                        added += 1
                        _mrt._logger.info(
                            "[FINALIZE] 自动同步中间帧在场角色布局条目: "
                            "shot=%s frame=kfs[%d] name=%s" % (shot.get("index"), i, name))

        for e in all_entries:
            if isinstance(e, dict):
                e.pop("_all_entries", None)
        prev_entries = [e for e in (layouts.get("lf") or []) if isinstance(e, dict)]
    if added:
        _sync_char_layout_from_frame_layouts(script)
    return added


def project_for_commit(script: dict, novel_text: str = "", *, label: str = "落盘前",
                       repair_shot_indices=None) -> tuple[dict, list[str]]:
    """提交点**实际会审计并落盘**的投影——唯一实现.

    2026-10-28（M07）：离线交付工具与提交入口此前各跑一遍 finalize，于是同一个候选
    出现两个 revision（离线 `73726ff…` / 提交 `8c7ab915…`），而审计只对后者有效；
    「离线通过」与「审计通过的同一 revision」因此对不上。现在两边都调这一个函数：

      ① hook 归一（`HOOK_ENABLED` 关闭时丢弃钩子——缓存稿/历史快照可能仍带旧钩子）；
      ② `finalize_step01_script`（就地写，所以先复制）；
      ③ 剥运行字段（`_strip_runtime_fields`）并绑定 revision。

    Returns `(projected, errors)`；`errors` 非空表示 finalize **报告了错误**，调用方
    必须拒收（提交入口据此 BLOCK/finalize_failed）。异常不被折算成错误字符串。
    """
    from step01_script_gen.validation_parts.spatial_draft import normalize_spatial_draft

    from step01_script_gen.director_projection import is_director_projection

    _s = copy.deepcopy(script)
    director = is_director_projection(_s)
    if not director:
        normalize_spatial_draft(_s)
    if director and "hook" in _s:
        return _s, ["director_projection_drift: hook is not part of the Director IR"]
    if not _is_hook_enabled():
        _s.pop("hook", None)
    _s, _errs = (
        finalize_step01_script(_s, novel_text=novel_text, label=label,
                               repair_shot_indices=repair_shot_indices)
        if repair_shot_indices
        else finalize_step01_script(_s, novel_text=novel_text, label=label)
    )
    if _errs:
        return _s, [str(e) for e in _errs]
    # 布局自愈：已由修复轮改写提交的镜头跳过启发式补齐，防止覆写模型的整镜修复决策。
    _autofill = str(os.getenv("STEP01_LAYOUT_AUTOFILL", "1")).strip().lower() not in (
        "0", "false", "off", "no")
    from shared.spatial_contract import is_v1

    _added = (0 if is_v1(_s) or not _autofill
              else _sync_missing_onscreen_layout_entries(_s, skip_shot_indices=repair_shot_indices))
    if _added:
        _mrt._logger.info("[FINALIZE] 布局自愈共补齐 %d 条在场角色条目" % _added)
    _s = _msc._strip_runtime_fields(_s)
    _mrt.ensure_script_revision(_s)
    return _s, []


def collapse_repetition_fields(script: dict) -> int:
    """折叠各文本字段里**连续 ≥3 次**的重复词/句组；返回改动字段数（v6.115）.

    为什么由 `finalize` 兜底：三个入口（正常生成 / 缓存命中 / BEST-GUARD 恢复）
    都经过 `finalize_step01_script`，而**历史快照会绕过 `post_fix_shot_prompts`**
    ——实测 run 18 的 BLOCK 快照里 shot 8 仍有 6 个连续「眼神」与 6 组重复短句
    （折叠规则本身没失效，是旧快照没走早段）。

    必须在 `write_timeline_from_durations`（时间派生）**之前**调用——`motion_desc`
    含时段标记，被时间屏障视为时间字段，晚写会让已派生的 timecode 失配。
    """
    from shared.content_safety import collapse_repetition as _cr
    changed = 0
    units = list(script.get("shots") or []) + [script.get("hook")]
    for shot in units:
        if not isinstance(shot, dict):
            continue
        for fld in ("prompt", "ff_desc", "lf_desc", "motion_desc"):
            v = shot.get(fld)
            if isinstance(v, str) and v:
                nv = _cr(v)
                if nv != v:
                    shot[fld] = nv
                    changed += 1
        for kf in shot.get("keyframes") or []:
            if isinstance(kf, dict):
                v = kf.get("desc")
                if isinstance(v, str) and v:
                    nv = _cr(v)
                    if nv != v:
                        kf["desc"] = nv
                        changed += 1
    return changed


def finalize_step01_script(script: dict, *, novel_text: str = "",
                           label: str = "落盘前",
                           repair_shot_indices=None) -> tuple[dict, list[str]]:
    """时间收口：hard-fix（含阶段屏障）→ timeline 序列化 → 最终时间不变量.

    三条路径（正常生成 / 缓存命中 / BEST-GUARD 恢复）此前各写一遍
    「hard-fix → write_timeline_from_durations → 一致性检查」，顺序与守卫各不
    相同（缓存命中路径曾长期漏跑 hard-fix）。这里收成一个入口，任何入口都不能
    绕过阶段屏障与最终不变量检查。

    **顺序是契约的一部分**：最终时间不变量必须在**最后一个**时间写入者之后判定
    ——即 hard-fix 与 `write_timeline_from_durations`（`duration_sec` /
    `timecode` 的派生点）都跑完之后。

    Returns:
        (script, errors)：errors 为空表示时间轴自洽；非空由调用方决定是告警
        （正常 / 缓存路径）还是放弃（BEST-GUARD 恢复）。
    """
    from shared.narration_voice import narration_role
    _voice_errors = []
    for _ni, _entry in enumerate((script.get("chapter_outline") or {}).get("narration_lines") or [], 1):
        if isinstance(_entry, dict):
            try:
                narration_role(_entry, script.get("characters") or [])
            except ValueError as exc:
                _voice_errors.append("N%d: %s" % (_ni, exc))
    if _voice_errors:
        return script, _voice_errors

    from step01_script_gen.director_projection import add_compat_defaults, is_director_projection, projection_drift

    if is_director_projection(script):
        # Apply only additive adapter defaults. Legacy heuristics repair model
        # output, so running them here would create a second author of the IR.
        baseline = copy.deepcopy(script)
        add_compat_defaults(script, _sync_char_layout_from_frame_layouts)
        errors = _final_time_errors(script, label)
        drift = projection_drift(baseline, script, allow_defaults=True)
        if drift:
            return script, ["director_projection_drift: " + ", ".join(drift)]
        return script, errors

    # v6.115 + R02（2026-12-04）：早段确定性清理与 Layer 1 派生同步（时间派生前；幂等）
    # 直接复用 `apply_layer1_deterministic_sync()`，与修复事务验收前保持单源一致。
    apply_layer1_deterministic_sync(script, label=label)

    from step01_script_gen.constraints import run_hard_fix as _hfix_final
    from shared.semantic_barrier import TimeFieldWriteTracker
    tracker = TimeFieldWriteTracker(script)
    try:
        script = (
            _hfix_final(script, is_in_repair_loop=False, is_final_pass=True,
                        novel_text=novel_text,
                        on_constraint_done=tracker.observe,
                        repair_shot_indices=repair_shot_indices)
            if repair_shot_indices
            else _hfix_final(script, is_in_repair_loop=False, is_final_pass=True,
                             novel_text=novel_text,
                             on_constraint_done=tracker.observe)
        )
    except Exception as _hfe:
        # 环境故障（依赖缺失 / 语法不兼容 / 名字未定义）意味着**约束链根本没跑完**。
        # 既不能降级成「保留原版」，更不能让后续提交照常写正式产物——2026-10 复核 P0：
        # `engine.apply_constraints` 上抛后若在此吞掉，排在该约束后面的全部约束都被
        # 连带跳过，而流程照旧打出 `[COMMIT] OK 三份产物已提交`。必须 fail-closed。
        from step01_script_gen.constraints.engine import (ENV_FAULT_TYPES,
                                                          fail_closed_types)
        if isinstance(_hfe, ENV_FAULT_TYPES):
            raise
        if isinstance(_hfe, fail_closed_types()):
            # 合同不可消费（改编块/呈现契约）同样等于「约束链没跑完」：返回错误让调用方
            # 拒收，不把「一半约束没跑」的稿子当成通过（2026-10-28 M07 实测的 155/400
            # 两份对象就是从这里来的）。
            _mrt._logger.error(f"[WARN] {label} hard_fix 因合同不可消费而中止: {_hfe}")
            return script, ["constraint_failed: %s: %s" % (type(_hfe).__name__, _hfe)]
        _mrt._logger.warn(f"[WARN] {label} hard_fix 失败（保留原版）: {_hfe}")
    _mra._record_time_field_write_audit(script, tracker, label=label)
    # v6.98（审核 P0-3）：时间字段之外，审计段的**语义/结构**写入同样要收口。
    _mra._record_semantic_write_audit(script, tracker, label=label)

    return script, _final_time_errors(script, label)


def _final_time_errors(script: dict, label: str) -> list[str]:
    from step01_script_gen.quality_issues import final_time_invariant_issues

    errors: list[str] = []
    try:
        _mrt.write_timeline_from_durations(script)
        _tl_errs = _mrt.timeline_consistency_errors(script)
        if _tl_errs:
            errors.extend(str(e) for e in _tl_errs)
    except Exception as _tl_e:
        errors.append(f"timeline 序列化失败: {_tl_e}")

    # 最后一个时间写入者之后：查「帧是否落在镜内」「时长是否单一口径」
    _inv = final_time_invariant_issues(script)
    if _inv:
        errors.extend(f"{i.code}@shot{i.shot_id}: {i.message}" for i in _inv)
        _mrt._logger.warn(
            f"[WARN] {label} 最终时间不变量不成立（{len(_inv)} 条，已交 quality gate "
            f"判 blocking）：{[i.code for i in _inv][:5]}"
        )
    if errors and not _inv:
        _mrt._logger.warn(f"[WARN] {label} 最终时间轴归一失败: {'; '.join(errors[:3])}")
    return errors

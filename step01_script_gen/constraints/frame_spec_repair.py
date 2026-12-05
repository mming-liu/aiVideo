"""Fill missing frame-layout fields without provider-specific behavior."""
from __future__ import annotations

import copy
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from .base import Constraint
from .types import RepairRecord, Severity
from shared.frame_spec import is_on_screen, strip_polluted_char_anchor_block
from step01_script_gen.scene_anchors import is_valid_position


#: 叠词/数字后缀的非法站位（`画左画中3`）→ 其中真正合法的空间词。
_CONCAT_POS_RE = re.compile(r"^画[左右](画中|前景|后景|中景|船中|船头|船尾|水面)(\d+)?$")


def _strip_concat_suffix(pos: str) -> str:
    """拆掉叠词与数字后缀，只留合法空间词；合法站位原样返回."""
    pos = str(pos or "").strip()
    match = _CONCAT_POS_RE.match(pos)
    return match.group(1) if match else pos


class FrameSpecRepairConstraint(Constraint):
    """Complete pose, on-screen flags, and keyframe layout length."""

    name = "frame_spec_repair"
    severity = Severity.WARN
    fields = ("frame_layouts", "keyframes", "main_subject")

    @staticmethod
    def _frame_buckets(layouts: dict) -> list[tuple[str, list]]:
        """`ff` / `kfs[i]` / `lf` 按时间顺序展开（站位取证与归一都用这一份顺序）."""
        buckets: list[tuple[str, list]] = []
        for key in ("ff",):
            if isinstance(layouts.get(key), list):
                buckets.append((key, layouts[key]))
        if isinstance(layouts.get("kfs"), list):
            for i, bucket in enumerate(layouts["kfs"]):
                if isinstance(bucket, list):
                    buckets.append((f"kfs[{i}]", bucket))
        if isinstance(layouts.get("lf"), list):
            buckets.append(("lf", layouts["lf"]))
        return buckets

    def _normalize_staging_positions(self, shot, layouts, repairs, idx) -> None:
        """把非法站位取值归一成合法空间词——只在唯一事实源 `frame_layouts` 上做。

        2026-12-05（Wave 1）：本能力从 `char_layout_sync`（S04b 状态词归一）与
        `multi_char_layout_depth`（叠词/数字后缀归一）迁入。两者原本改的都是
        `char_layout`——那是按 `frame_layouts.ff` 派生的只读视图，改视图既不改画面，
        又会被下一次派生倒灌覆盖（运行 B 实测：正向修复被后处理抹成
        `postprocess_target_lost`）。判据与落点现在同一字段。

        两类处置，都只动 `position`：
          ① 叠词/数字后缀（`画左画中3`）→ 取其中合法的空间词；
          ② 状态词当站位（`画外水下` / `画外屋内`）→ 用该角色**首次入画的合法
             站位**替换（时间序 ff → kfs[0..N] → lf）；判不出来就保留原值交
             audit / 修复轮。**不删条目**：条目承载的是在场事实（`on_screen`），
             删掉等于让角色从这一帧消失。
        """
        location = str(shot.get("location") or "")
        candidates: dict[str, str] = {}
        for _key, bucket in self._frame_buckets(layouts):
            for entry in bucket:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or "").strip()
                if not name or name in candidates or not is_on_screen(entry):
                    continue
                pos = str(entry.get("position") or "").strip()
                if pos and is_valid_position(pos, location):
                    candidates[name] = pos
        for bucket_key, bucket in self._frame_buckets(layouts):
            for entry in bucket:
                if not isinstance(entry, dict):
                    continue
                old_pos = str(entry.get("position") or "").strip()
                if not old_pos:
                    continue
                fixed = _strip_concat_suffix(old_pos)
                detail = "叠词/数字后缀归一为合法空间词"
                if fixed == old_pos and not is_valid_position(old_pos, location):
                    station = candidates.get(str(entry.get("name") or "").strip())
                    if not station:
                        # 无合法候选：保留原值（在场事实优先于字面好看），
                        # 由 `multi_person_staging` 报出、修复轮定向补。
                        continue
                    fixed = station
                    detail = "状态词不是空间词：按本镜首次入画的合法站位归一"
                if fixed == old_pos:
                    continue
                entry["position"] = fixed
                repairs.append(RepairRecord(
                    constraint_name=self.name,
                    shot_index=shot.get("index", idx),
                    action="rewrite",
                    target=f"frame_layouts.{bucket_key}[*].position",
                    before=old_pos,
                    after=fixed,
                    detail=detail,
                ))

    def apply(self, ctx) -> list[RepairRecord]:
        repairs: list[RepairRecord] = []
        for shot, is_hook, idx in self.iter_shots_and_hook(ctx):
            # v6.62（09-06）历史坏块自救：09-05/06 存盘 kf desc 的【角色锚定】
            # 块被 _FALLBACK_SURFACE="未指定" 占位符污染（root-fix 见
            # shared/vimax_bridge.py surface 空值守卫 + validation.py post_fix
            # 重生成）。存盘旧数据走新框架回放时在此剥坏块——下次锚定注入
            # （step02a / vimax_bridge 组装）会用干净 surface 重建。
            keyframes = shot.get("keyframes") or []
            for _kf in keyframes:
                if not isinstance(_kf, dict):
                    continue
                # v6.62（09-06）历史坏块自救：09-05/06 存盘 kf desc 的【角色锚定】
                # 块被 _FALLBACK_SURFACE="未指定" 占位符污染（root-fix 见
                # shared/vimax_bridge.py surface 空值守卫 + validation.py post_fix
                # 重生成）。存盘旧数据走新框架回放时在此剥坏块——下次锚定注入
                # （step02a / vimax_bridge 组装）会用干净 surface 重建。
                # 剥离逻辑单源 shared.frame_spec（与 validation.py post_fix 共用）。
                _kd = _kf.get("desc") or ""
                _kd_clean = strip_polluted_char_anchor_block(_kd)
                if _kd_clean != _kd:
                    _kf["desc"] = _kd_clean
                    repairs.append(
                        RepairRecord(
                            constraint_name=self.name,
                            shot_index=shot.get("index", idx),
                            action="rewrite",
                            target="keyframes[*].desc",
                            before=_kd[:50],
                            after=_kd_clean[:50],
                        )
                    )
            layouts = shot.get("frame_layouts")
            if not isinstance(layouts, dict):
                continue
            # 站位归一（状态词/叠词 → 合法空间词）先做，后面的 pose/on_screen
            # 补齐与 kfs 长度对齐都按已归一的值处理。
            self._normalize_staging_positions(shot, layouts, repairs, idx)
            for frame_key in ("ff", "lf"):
                frames = layouts.get(frame_key)
                if not isinstance(frames, list):
                    continue
                for frame in frames:
                    if not isinstance(frame, dict):
                        continue
                    if not frame.get("pose"):
                        # main_subject is not a pose.  Copying it into pose
                        # produced entries such as “杨旭” and then the anchor
                        # layer rendered that as a state fact.  Missing pose
                        # remains unresolved until a current-frame source or
                        # audit supplies evidence.
                        repairs.append(
                            RepairRecord(
                                constraint_name=self.name,
                                shot_index=shot.get("index", idx),
                                action="warn",
                                target=f"frame_layouts.{frame_key}[*].pose",
                                detail="帧姿态缺失；保留空值交由 audit，禁止用 main_subject 冒充姿态",
                            )
                        )
                    if "on_screen" not in frame:
                        # Visibility is semantic state.  Defaulting every
                        # missing entry to True can resurrect departed
                        # characters, so report it instead of guessing.
                        repairs.append(
                            RepairRecord(
                                constraint_name=self.name,
                                shot_index=shot.get("index", idx),
                                action="warn",
                                target=f"frame_layouts.{frame_key}[*].on_screen",
                                detail="帧在场状态缺失；保留未填交由 audit，禁止默认 True",
                            )
                        )

            keyframes = shot.get("keyframes") or []
            layouts_kfs = layouts.get("kfs")
            if not isinstance(layouts_kfs, list):
                layouts_kfs = []
            first_layout = layouts.get("ff")
            # v6.62（09-06）：补帧按「相邻 kf spec 插值」而非一律复制 ff——
            # 实测 shot9 跳水上船 4 个 kf 共享同一静态锚（张十三画左岸边提灯欲跃），
            # 缺的那帧 spec 回退到全镜静态 char_layout，锚定块凝固不动。
            # LLM 尾部漏写 kfs 时，缺的多是最后 1-N 帧 → 用已有的最后一个 kf spec
            # 兜底（动作时序上比 ff 更接近缺帧）；kfs 全空才回退 ff。
            last_valid = next(
                (k for k in reversed(layouts_kfs) if isinstance(k, list) and k),
                None,
            )
            fill_src = last_valid if last_valid is not None else (
                first_layout if isinstance(first_layout, list) else []
            )
            while len(layouts_kfs) < len(keyframes):
                layouts_kfs.append(copy.deepcopy(fill_src))
                repairs.append(
                    RepairRecord(
                        constraint_name=self.name,
                        shot_index=shot.get("index", idx),
                        action="set_field",
                        target="frame_layouts.kfs",
                        after=f"len={len(layouts_kfs)}",
                    )
                )
            changed = False
            while len(layouts_kfs) > len(keyframes):
                layouts_kfs.pop()
                changed = True
            if changed:
                repairs.append(
                    RepairRecord(
                        constraint_name=self.name,
                        shot_index=shot.get("index", idx),
                        action="set_field",
                        target="frame_layouts.kfs",
                        after=f"len={len(layouts_kfs)}",
                    )
                )
            layouts["kfs"] = layouts_kfs
        return repairs

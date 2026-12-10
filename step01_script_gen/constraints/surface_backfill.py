"""F12. char_layout.surface 承重面回填（v6.62.1，09-06）.

历史问题：v6.45 把 surface 定为「LLM 必填 + warning-only 不硬填」——但实测
doubao/deepseek 从不填（9/11 镜缺），每轮 8-9 条 warning 纯噪音；且 surface
为空 → bridge 锚定块缺「（在船头上）」承重面 → LLM 自由发挥站位（08-26 hook
听香站水里实测）。v6.62 删了「未指定」占位符后，空 surface 连兜底都没有。

v6.62.1 裁决：承重面**可确定性回填**——承重面是物理事实（船头/甲板/岸边/
厅内/亭内/车辕…），不是语义创作。从本镜已有文本（location/prompt/ff_desc/
lf_desc + position）按表匹配即得，违反「硬修复层不写死语义」的红线不成立：
表是封闭空间词枚举，与 scene_anchors 同构。

回填顺序（首个命中者胜）：
  1. 文本显式 surface 词（船头/船尾/甲板/岸边/亭内/厅中/车辕…）
  2. position 派生（画中央船头→船头；画右中舱→中舱）
  3. scene/location 场景派生（*湾*→船板；*厅*→厅内地面；*车*→车板）
全部未命中 → 不填（真无法确定，留 warning 给修复轮）。

幂等：已有非空 surface（≠"未指定"）跳过。
"""
from __future__ import annotations

import re

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from .base import Constraint
from .types import RepairRecord, Severity
from shared.frame_spec import is_on_screen

# 表 1：显式承重面词（长词优先——「船头甲板」命中「甲板」前先试「船头」）
_SURFACE_WORDS = (
    "船头甲板", "船尾甲板",
    "船头", "船尾", "船中", "船舷", "船梢", "中舱", "舱内", "甲板", "船板",
    "岸边", "岸上", "堤上", "门槛", "田埂", "亭内", "亭中", "廊下", "廊上",
    "厅中", "厅内", "厅前", "堂内", "堂中",
    "楼上", "楼下", "车内", "车辕", "车前", "车后",
    "门口", "门内", "门边", "阶前", "石阶", "台阶",
    "窗边", "案前", "桌前", "院中", "院内", "庭中",
    "桥头", "桥上", "塔顶", "城墙", "屋顶", "树上",
    "水中", "水面", "水下", "马背", "鞍上",
    "床榻", "榻上", "床上", "席上", "地面", "地上",
)

_GAZE_AT_WATER_RE = re.compile(
    r"(?:看|望|指|盯|俯视|凝视|朝|面向|指向|望向|看向|垂落|伸向)(?:着|向)?水[面中下]?"
)
_NON_WATER_BEARINGS = (
    "堤上", "岸上", "岸边", "门槛", "地面", "地上", "石阶", "台阶",
    "船头", "船尾", "中舱", "舱内", "甲板", "船板", "船梢",
)

# 表 2：场景（scene/location）→ 兜底承重面（scene_anchors 同构思路，
# 表是「场景类型 → 物理承重面」的封闭映射，跨小说通用）

_CONTAINER_POSITION_FALLBACK = (
    ("车厢", "车厢内"), ("车内", "车厢内"), ("轿内", "轿内"),
    ("船舱", "舱内"), ("舱内", "舱内"), ("马背", "马背"), ("鞍上", "鞍上"),
)


def _derive_surface(shot: dict, item: dict, on_stage_count: int) -> str:
    """Derive one character's bearing surface without cross-character leakage.

    Multi-person shots must only use that character's own ``position``.  The
    old whole-shot scan could assign "院内地面" to a person whose own position
    was "画左" merely because the scene was 杨府别庄 or another character was
    standing in the courtyard.
    """
    # 1) Role-local fields are authoritative.  ``pose`` may contain an explicit
    #    bearing-surface word ("跪坐船头", "坐在车辕"), but generic posture alone
    #    ("站立") must never be promoted to "地面".
    raw_role_text = " ".join(str(item.get(k) or "") for k in ("position", "facing", "pose"))
    role_text = _GAZE_AT_WATER_RE.sub("", raw_role_text)
    for w in _SURFACE_WORDS:
        if w in role_text:
            return w
    for key, surf in _CONTAINER_POSITION_FALLBACK:
        if key in role_text:
            return surf
    has_non_water_hint = any(k in raw_role_text for k in _NON_WATER_BEARINGS)

    # 2) Only single-character shots may use whole-shot/scene fallback.
    if on_stage_count <= 1:
        scan_fields = (
            shot.get("location", "") or "",
            shot.get("ff_desc", "") or "",
            shot.get("lf_desc", "") or "",
            shot.get("prompt", "") or "",
        )
        for text in scan_fields:
            if not text:
                continue
            cleaned = _GAZE_AT_WATER_RE.sub("", str(text))
            for w in _SURFACE_WORDS:
                if has_non_water_hint and w in ("水中", "水面", "水下"):
                    continue
                if w in cleaned:
                    return w
        # Scene-name fallback is not proof of the character's bearing
        # surface: “湾” can mean bank, pier, boat, or water.  Without an
        # explicit surface/container in the character's own text or in a
        # single-character shot, leave it unresolved for audit/LLM repair.
    return ""


#: 承重面词 → 承载实体类别（供 `vimax_bridge` S25 承载面合同拼「位于{kind}的{surface}」）。
#: 不在表内的承重面（岸边/地面/床榻…）不写 kind：S25 会退回中性的「承载面」措辞。
_SURFACE_KIND = (
    (("船头甲板", "船尾甲板", "船头", "船尾", "船中", "船舷", "船梢", "中舱",
      "舱内", "甲板", "船板"), "船"),
    (("车内", "车辕", "车前", "车后"), "车"),
    (("马背", "鞍上"), "马"),
)


def _support_kind(surface: str) -> str:
    for words, kind in _SURFACE_KIND:
        if surface in words:
            return kind
    return ""


class SurfaceBackfillConstraint(Constraint):
    """F12. 承重面空值确定性回填（position→文本→场景三级派生）.

    2026-12-05（Wave 1）：落点从派生的 `char_layout[].surface` 迁到
    **`frame_layouts[].support`**——后者是 `vimax_bridge` 的显式承载面合同
    （S25 按 `support.{id,kind,surface}` 拼「位于{kind}的{surface}」）真正读取的
    字段。派生视图上回填既不改画面，又会被下一次派生清空（`derive_char_layout`
    把 surface 固定写空串）。

    severity=WARN: 回填失败仍留 warning（真无法确定的场景交给修复轮）。
    """

    name = "surface_backfill"
    severity = Severity.WARN

    @staticmethod
    def _frame_buckets(layouts: dict) -> list[tuple[str, list]]:
        buckets: list[tuple[str, list]] = []
        if isinstance(layouts.get("ff"), list):
            buckets.append(("ff", layouts["ff"]))
        if isinstance(layouts.get("kfs"), list):
            for i, bucket in enumerate(layouts["kfs"]):
                if isinstance(bucket, list):
                    buckets.append((f"kfs[{i}]", bucket))
        if isinstance(layouts.get("lf"), list):
            buckets.append(("lf", layouts["lf"]))
        return buckets

    def apply(self, ctx) -> list[RepairRecord]:
        repairs: list[RepairRecord] = []
        for shot, is_hook, idx in self.iter_shots_and_hook(ctx):
            layouts = shot.get("frame_layouts")
            if not isinstance(layouts, dict):
                # 老章只有 char_layout：保留原路径回填，供旧数据回放时锚定块不退化。
                self._backfill_legacy(shot, is_hook, idx, repairs)
                continue
            buckets = self._frame_buckets(layouts)
            on_stage = {
                str(entry.get("name") or "").strip()
                for _key, bucket in buckets
                for entry in bucket
                if isinstance(entry, dict) and is_on_screen(entry)
            }
            on_stage.discard("")
            for bucket_key, bucket in buckets:
                for j, item in enumerate(bucket):
                    if not isinstance(item, dict) or not is_on_screen(item):
                        continue
                    if not str(item.get("name", "")).strip():
                        continue
                    support = item.get("support")
                    support = dict(support) if isinstance(support, dict) else {}
                    surface = str(support.get("surface", "") or "").strip()
                    if surface and surface != "未指定":
                        continue  # 已有真值，幂等
                    derived = _derive_surface(shot, item, len(on_stage))
                    if not derived:
                        continue
                    support["surface"] = derived
                    kind = _support_kind(derived)
                    if kind and not str(support.get("kind", "") or "").strip():
                        support["kind"] = kind
                    item["support"] = support
                    repairs.append(
                        RepairRecord(
                            constraint_name=self.name,
                            shot_index=shot.get("index") if not is_hook else None,
                            action="set_field",
                            target=f"frame_layouts.{bucket_key}[{j}].support.surface",
                            before=surface,
                            after=derived,
                        )
                    )
        return repairs

    def _backfill_legacy(self, shot, is_hook, idx, repairs) -> None:
        layout = shot.get("char_layout")
        if not isinstance(layout, list) or not layout:
            return
        on_stage = len(layout)
        for j, item in enumerate(layout):
            if not isinstance(item, dict):
                continue
            if not str(item.get("name", "")).strip():
                continue
            surface = str(item.get("surface", "") or "").strip()
            if surface and surface != "未指定":
                continue
            derived = _derive_surface(shot, item, on_stage)
            if not derived:
                continue
            item["surface"] = derived
            repairs.append(
                RepairRecord(
                    constraint_name=self.name,
                    shot_index=shot.get("index") if not is_hook else None,
                    action="set_field",
                    target=f"char_layout[{j}].surface",
                    before=surface,
                    after=derived,
                )
            )

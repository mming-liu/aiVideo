"""N. char_layout 同步约束（v6.42 迁移自 _hard_fix_char_layout_sync）.

扫 shot 文本（prompt/ff_desc/lf_desc/motion_desc）中"画左/画右"位置词，若
char_layout 同一角色 position 与文本矛盾 → 改 char_layout.position。

幂等：char_layout position 已匹配则跳过。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from .base import Constraint
from .types import RepairRecord, Severity, Violation
from shared.frame_spec import derive_char_layout, is_on_screen
from step01_script_gen.scene_anchors import is_valid_position


class CharLayoutSyncConstraint(Constraint):
    """N. char_layout 同步：text 写'画X'但 char_layout position 矛盾 → 改 position.

    severity=WARN: position 矛盾可由后续 repair round 修.
    无 repair_marker（按 position 实际值检测）.
    """

    name = "char_layout_sync"
    severity = Severity.WARN
    fields = ("prompt", "ff_desc", "lf_desc", "motion_desc")

    def _normalize_invalid_positions(self, shot, layout, repairs, idx, is_hook):
        """把「状态词当站位」的 `char_layout.position` 归一成合法空间词（S04b）.

        `char_layout` 是**本镜出镜角色**的初始站位表；`frame_layouts` 才是逐帧在场
        事实（含 `on_screen=false`）。实测（run 20261205T132332）：模型把「画外水下」
        「画外屋内」这类叙事状态写进 `position`，`multi_person_staging` 判「缺空间词」
        → 每轮修复都造新阻塞 → 零改善 BLOCK。

        修法（确定性、不改故事）：
          ① 该角色在本镜某一帧 `on_screen=true` 且那帧站位合法 → 用**首次入画的
             合法站位**替换（如「画中水面」「画中湾堤」）；
          ② 该角色全程不在画内 → 条目移出 `char_layout`（在场事实仍在
             `frame_layouts.on_screen=false` 里，不丢内容）；
          ③ 判不出来 → 保持原样，交模型/审计决定。
        只处理**不含任何合法空间词**的取值；合法站位一个都不动。
        """
        location = str(shot.get("location") or "")
        layouts = shot.get("frame_layouts")
        candidates: dict = {}
        seen: set = set()
        on_screen: set = set()
        if isinstance(layouts, dict):
            # 时间顺序：ff → kfs[0..N] → lf（取「首次入画」的站位）。
            buckets = [layouts.get("ff")]
            buckets += [b for b in (layouts.get("kfs") or []) if isinstance(b, list)]
            buckets.append(layouts.get("lf"))
            for bucket in buckets:
                if not isinstance(bucket, list):
                    continue
                for item in bucket:
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name") or "").strip()
                    if not name:
                        continue
                    seen.add(name)
                    if not is_on_screen(item):
                        continue
                    on_screen.add(name)
                    pos = str(item.get("position") or "").strip()
                    if pos and is_valid_position(pos, location) and name not in candidates:
                        candidates[name] = pos
        kept = []
        for i, item in enumerate(layout):
            if not isinstance(item, dict):
                kept.append(item)
                continue
            name = str(item.get("name") or "").strip()
            pos = str(item.get("position") or "").strip()
            if not name or not pos or is_valid_position(pos, location):
                kept.append(item)
                continue
            cand = candidates.get(name)
            if cand:
                fixed = dict(item)
                fixed["position"] = cand
                repairs.append(RepairRecord(
                    constraint_name=self.name,
                    shot_index=None if is_hook else shot.get("index", idx),
                    action="rewrite",
                    target=f"char_layout[{i}].position",
                    before=pos,
                    after=cand,
                    detail="状态词不是空间词：按本镜首次入画的合法站位归一",
                ))
                kept.append(fixed)
                continue
            if name in seen and name not in on_screen:
                # 全程不在画内：移除条目（在场事实仍由 frame_layouts 承载）。
                repairs.append(RepairRecord(
                    constraint_name=self.name,
                    shot_index=None if is_hook else shot.get("index", idx),
                    action="rewrite",
                    target=f"char_layout[{i}].position",
                    before=pos,
                    after="（条目移除：本镜该角色全程不在画内）",
                    detail="离场/画外角色只保留 frame_layouts.on_screen=false，"
                           "不进入 char_layout 站位表",
                ))
                continue
            kept.append(item)
        return kept

    @staticmethod
    def _protected(ctx, idx, path: str) -> bool:
        """该字段是否属于本轮授权修复目标（轻量 ctx 无此能力时按未保护处理）."""
        fn = getattr(ctx, "is_repair_protected", None)
        return bool(fn and fn(idx, path))

    def apply(self, ctx) -> list[RepairRecord]:
        repairs: list[RepairRecord] = []
        for shot, is_hook, idx in self.iter_shots_and_hook(ctx):
            layout = shot.get("char_layout")
            # S04b（2026-12-05 实跑）：先把「状态词当站位」归一成合法空间词，
            # 再做后续同步/回填（`derive_char_layout` 本就跳过 on_screen=false）。
            if isinstance(layout, list) and layout:
                layout = self._normalize_invalid_positions(shot, layout, repairs, idx, is_hook)
                shot["char_layout"] = layout
            if not isinstance(layout, list) or not layout:
                derived = derive_char_layout(shot)
                if derived:
                    shot["char_layout"] = derived
                    repairs.append(
                        RepairRecord(
                            constraint_name=self.name,
                            shot_index=None if is_hook else shot.get("index", idx),
                            action="backfill",
                            target="char_layout",
                            before="[]",
                            after=f"{len(derived)} 个角色",
                        )
                    )
                continue
            # The first-frame spec is the authoritative source for the
            # initial staging.  Sync char_layout from it before any text-based
            # inference; this prevents two competing initial layouts.
            layouts = shot.get("frame_layouts")
            ff_spec = layouts.get("ff") if isinstance(layouts, dict) else None
            if isinstance(ff_spec, list):
                by_name = {
                    str(item.get("name") or "").strip(): item
                    for item in ff_spec
                    if isinstance(item, dict) and item.get("name")
                }
                for j, item in enumerate(layout):
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name") or "").strip()
                    source = by_name.get(name)
                    if not source:
                        continue
                    source_pos = str(source.get("position") or "").strip()
                    current_pos = str(item.get("position") or "").strip()
                    if not source_pos or source_pos == current_pos:
                        continue
                    # 2026-12-05（运行 B 实测）：本条只该「搬站位」，不该把
                    # `frame_layouts.ff[].position` 里的**非法值**搬进被校验字段。
                    # 第 1 章镜 12 的 ff 布局写着 `画外屋内`（缺空间词），旧实现
                    # 原样倒灌回 char_layout，`multi_person_staging` 立刻复活 →
                    # 修复轮刚改对的目标被后处理抹掉（postprocess_target_lost）。
                    if not is_valid_position(source_pos, str(shot.get("location") or "")):
                        ctx.record_violation(Violation(
                            constraint_name=self.name,
                            severity=Severity.WARN,
                            shot_index=None if is_hook else shot.get("index", idx),
                            field=f"char_layout[{j}].position",
                            message=(
                                f"首帧布局站位「{source_pos}」不含合法空间词，"
                                "未同步到 char_layout（避免把非法值倒灌）"
                            ),
                            repaired=False,
                        ))
                        continue
                    # 修复轮里该字段是本轮授权目标 ⇒ 不得覆写（其余镜头逐字不变）。
                    if self._protected(ctx, idx, f"char_layout.{j}.position"):
                        continue
                    item["position"] = source_pos
                    repairs.append(RepairRecord(
                        constraint_name=self.name,
                        shot_index=idx,
                        action="rewrite",
                        target=f"char_layout[{j}].position",
                        before=current_pos,
                        after=source_pos,
                        detail="以首帧 frame spec 统一初始站位",
                    ))
                # Once a first-frame spec exists it is authoritative for
                # initial staging; do not let text proximity re-infer it.
                continue

            text = " ".join([
                shot.get("prompt", ""),
                shot.get("ff_desc", ""),
                shot.get("lf_desc", ""),
                shot.get("motion_desc", ""),
            ])
            if "画左" not in text and "画右" not in text:
                continue
            for j, item in enumerate(layout):
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                pos_now = str(item.get("position", "")).strip()
                # v6.43（08-23 审计）：旧正则 `name[^。]*?(画左|画右)` 会把
                # 「刺客侧身朝画右的杨旭」误判成刺客 position=画右——紧跟
                # 朝向词（朝/向/望/盯）之后的画左/画右描述的是视线/面向，
                # 不是站位。改为：枚举名字后同句内的全部（画左|画右），
                # 跳过前面带朝向词的，取第一个真正的站位词。
                dir_in_text = None
                for nm in re.finditer(re.escape(name), text):
                    seg_end = text.find("。", nm.end())
                    seg = text[nm.end(): seg_end if seg_end >= 0 else len(text)]
                    for dm in re.finditer(r"(画左|画右)", seg):
                        prev2 = seg[max(0, dm.start() - 2):dm.start()]
                        if any(c in "朝向望盯" for c in prev2):
                            continue  # 朝向/视线词，非站位词
                        dir_in_text = dm.group(1)
                        break
                    if dir_in_text:
                        break
                if not dir_in_text:
                    continue
                if dir_in_text in pos_now:
                    continue
                # 修复轮里该字段是本轮授权目标 ⇒ 不得覆写。
                if self._protected(ctx, idx, f"char_layout.{j}.position"):
                    continue
                new_pos = re.sub(r"画左|画右", dir_in_text, pos_now)
                if new_pos != pos_now:
                    item["position"] = new_pos
                else:
                    item["position"] = dir_in_text
                repairs.append(
                    RepairRecord(
                        constraint_name=self.name,
                        shot_index=idx,
                        action="rewrite",
                        target=f"char_layout[{j}].position",
                        before=pos_now,
                        after=item["position"],
                    )
                )
        return repairs

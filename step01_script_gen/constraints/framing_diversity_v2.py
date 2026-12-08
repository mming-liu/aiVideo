"""I2. 景别多样性 v2 约束（v6.42 迁移自 _hard_fix_framing_diversity_v2）.

检测连续 3+ 镜同 framing 词 → 把中间一镜的 framing 词替换为相邻景别
（中近景→中景/特写，中景→全景，全景→远景），打破连镜。

注意：旧版 _hard_fix_shot_size_diversity（全局缺项景别补 shot[0] 末尾）保留为
独立 constraint；本 constraint 只做"连续 3+ 镜同景别"修正。

幂等：替换后景别与前后不同，再次调用扫描会跳过。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from shared.frame_spec import explicit_shot_scale, is_on_screen
from step01_script_gen.validation import _FRAMING_REPLACE
from .base import Constraint
from .types import RepairRecord, Severity


_FRAMING_WORDS = (
    "大特写", "中远景", "中近景", "大远景",
    "特写", "中景", "全景", "远景", "鸟瞰",
)
_CLOSEUP_TARGETS = frozenset({"特写", "大特写"})
_ROLE_ANCHOR_BLOCK_RE = re.compile(r"\[[^\]\n:：]{1,24}[：:][^\]\n]+\]\s*")
_GROUP_SUBJECT_SPLIT_RE = re.compile(r"[、,，/&]+")
_GROUP_TEXT_MARKERS = (
    "三人", "四人", "五人", "六人", "七人", "八人",
    "众人", "人群", "群演", "围坐", "围桌", "满堂",
    "三四个", "三五个", "三五好友", "三五成群",
)
_WIDE_SCENE_ANCHORS = (
    "马车", "牛车", "轿子", "车厢", "车队",
    "大门", "院门", "城门", "宫门", "门楼", "门阶", "石阶",
    "别庄", "院落", "庭院", "大厅", "大殿", "宫殿", "祠堂", "广场", "校场", "战场",
    "长街", "街道", "官道", "巷道", "酒家", "酒楼", "客栈", "田埂", "荒原", "山谷",
    "渡口", "码头", "河面", "湖面", "江面", "岸上", "岸边", "岸线",
    "船头", "船尾", "船梢", "船舷", "一叶小舟", "木船", "画舫", "渔船",
    "骑马", "骏马", "战马",
    "全身", "全景", "飞掠", "疾驰", "奔跑",
)
_WIDE_OBJECT_CATEGORIES = frozenset({"船", "车", "马车", "建筑", "院落", "建筑群"})


def strip_role_anchor_blocks(text: str) -> str:
    """剥离 `[角色名: 外貌锚点]` 注入块，避免人物常驻五官词误触发特写判定."""
    return _ROLE_ANCHOR_BLOCK_RE.sub("", str(text or ""))


def _max_frame_onscreen_count(shot: dict) -> int:
    """统计单帧最多在场人数（frame_layouts > char_layout > main_subject）."""
    max_count = 0
    fl = shot.get("frame_layouts")
    if isinstance(fl, dict):
        frames: list = []
        for k in ("ff", "lf"):
            if isinstance(fl.get(k), list):
                frames.append(fl[k])
        for kf in fl.get("kfs") or []:
            if isinstance(kf, list):
                frames.append(kf)
        for frame in frames:
            names = {
                str(e.get("name") or "").strip()
                for e in frame
                if isinstance(e, dict) and is_on_screen(e) and str(e.get("name") or "").strip()
            }
            if len(names) > max_count:
                max_count = len(names)
    if max_count == 0 and isinstance(shot.get("char_layout"), list):
        names = {
            str(e.get("name") or "").strip()
            for e in shot["char_layout"]
            if isinstance(e, dict)
            and e.get("on_screen", True) is not False
            and str(e.get("name") or "").strip()
        }
        max_count = len(names)
    ms = str(shot.get("main_subject") or "").strip()
    if ms:
        parts = [p.strip() for p in _GROUP_SUBJECT_SPLIT_RE.split(ms) if p.strip()]
        if len(parts) > max_count:
            max_count = len(parts)
    return max_count


def is_closeup_forbidden(shot: dict, ctx=None) -> bool:
    """单镜在场人数>=3 或存在大尺度物象/空间锚点时，禁止强设为 `[特写]`/`[大特写]`."""
    if not isinstance(shot, dict):
        return False
    if _max_frame_onscreen_count(shot) >= 3:
        return True
    if explicit_shot_scale(shot) in ("wide", "medium_long"):
        return True
    body_prompt = strip_role_anchor_blocks(shot.get("prompt") or "")
    body_text = " ".join(
        part for part in (
            body_prompt,
            str(shot.get("ff_desc") or ""),
            str(shot.get("lf_desc") or ""),
            str(shot.get("location") or ""),
            str(shot.get("scene") or ""),
        )
        if part
    )
    if any(m in body_text for m in _GROUP_TEXT_MARKERS):
        return True
    if any(w in body_text for w in _WIDE_SCENE_ANCHORS):
        return True
    script = getattr(ctx, "script", None) if ctx is not None else None
    scene_objects = script.get("scene_objects") if isinstance(script, dict) else None
    if isinstance(scene_objects, dict):
        for obj_name, spec in scene_objects.items():
            if not obj_name or not isinstance(spec, dict) or obj_name not in body_text:
                continue
            cat = str(spec.get("category") or "").strip()
            try:
                length_m = float(spec.get("length_m") or 0.0)
                height_m = float(spec.get("height_m") or 0.0)
            except (TypeError, ValueError):
                length_m, height_m = 0.0, 0.0
            if cat in _WIDE_OBJECT_CATEGORIES or length_m >= 2.0 or height_m >= 1.8:
                return True
    return False


def safe_wide_replacement(framing: str, prompt: str, *, shot: dict, ctx=None) -> str | None:
    """为连续同景别片段选择安全替换景别；不合适时避开 `[特写]`/`[大特写]`."""
    new_framing = _FRAMING_REPLACE.get(framing, "中景")
    if new_framing in _CLOSEUP_TARGETS and is_closeup_forbidden(shot, ctx):
        for cand in ("全景", "中景", "中远景"):
            if cand != framing and cand not in prompt:
                return cand
        return None
    if new_framing == framing or new_framing in prompt:
        return None
    return new_framing


def _extract_framing(prompt: str) -> str | None:
    """从 prompt 提取第一个景别词（按 _FRAMING_WORDS 顺序匹配）."""
    if not isinstance(prompt, str):
        return None
    for kw in _FRAMING_WORDS:
        if kw in prompt:
            return kw
    return None


class FramingDiversityV2Constraint(Constraint):
    """I2. 景别多样性 v2：连续 3+ 镜同景别 → 中间一镜替换.

    severity=WARN: 景别多样性可由后续 repair round 修.
    repair_marker=None: 本约束不依赖 repair_marker；通过「再次扫描发现景别已
    不同」实现幂等（替换后 framing 词与前后镜不同 → 连续 run 被打破）.
    """

    name = "framing_diversity_v2"
    severity = Severity.WARN
    fields = ("prompt",)
    skip_hook = True  # hook 单独成镜，混入会污染判定

    def apply(self, ctx) -> list[RepairRecord]:
        repairs: list[RepairRecord] = []
        if not isinstance(ctx.shots, list) or len(ctx.shots) < 3:
            return repairs

        # 2026-11-01 S16-1（M09 根因 A）：**一趟内跑到不动点**。
        # 旧实现每段只改一个中点：12 镜全同景别时第 1 趟改 mid=5，左右两侧
        # [0..4]（5 镜）与 [6..11]（6 镜）仍 >=3；第 2 趟又改 mid=2/8，末尾
        # [9..11] 仍 >=3；第 3 趟再改 mid=10。于是同进程多次 finalize 每次
        # revision 都变（fb465089 → 2d9aa118 → 9a02374d）。
        # 有界循环保证一次 apply 即达不动点，且不改任何调用方契约。
        for _ in range(len(ctx.shots)):
            if not self._apply_once(ctx, repairs):
                break
        return repairs

    def _apply_once(self, ctx, repairs: list[RepairRecord]) -> bool:
        """扫一遍连续同景别段并各改一个中点；返回本轮是否发生替换."""
        changed = False
        # 第一步：扫连续同景别段
        sequences: list[tuple[int, int, str | None]] = []
        cur_start = 0
        cur_framing: str | None = None
        for i, s in enumerate(ctx.shots):
            if not isinstance(s, dict):
                continue
            sz = _extract_framing(s.get("prompt", "") or "")
            if sz == cur_framing:
                continue
            if cur_framing is not None and i - cur_start >= 3:
                sequences.append((cur_start, i - 1, cur_framing))
            cur_start = i
            cur_framing = sz
        if cur_framing is not None and len(ctx.shots) - cur_start >= 3:
            sequences.append((cur_start, len(ctx.shots) - 1, cur_framing))

        # 第二步：每段挑中间一镜换 framing（人数>=3 或含大尺度场景物象时禁改特写/大特写）
        for start, end, framing in sequences:
            if start >= end or not framing:
                continue
            mid = start + (end - start) // 2
            target = ctx.shots[mid]
            if not isinstance(target, dict):
                continue
            prompt = target.get("prompt", "") or ""
            new_framing = safe_wide_replacement(framing, prompt, shot=target, ctx=ctx)
            if not new_framing:
                continue
            new_prompt = prompt.replace(framing, new_framing, 1)
            if new_prompt == prompt:
                continue
            before = prompt
            target["prompt"] = new_prompt
            repairs.append(
                RepairRecord(
                    constraint_name=self.name,
                    shot_index=target.get("index", mid),
                    action="rewrite",
                    target="prompt",
                    before=before,
                    after=new_prompt,
                )
            )
            changed = True
        return changed

"""Shared stage quality-gate contract.

Every stage report carries the upstream ``script_revision`` it validated.  A
downstream stage may only consume a report when both conditions hold:

* report revision == current script revision (stale reports are rejected);
* report is not blocking.

The revision is intentionally stored on the script and copied downstream rather
than recomputed after every local metadata write.  That makes the report an
identity token for the story/visual plan, not a hash of transient file paths.
"""
from __future__ import annotations

from shared.config import duration_band, duration_band_matches

import hashlib
import json
import re
from pathlib import Path

# 正式产物的**文件名与清单单源在 `shared/paths.py`**（复核 2026-10-07 四轮 P1）：
# 保护集合、提交、核对都按同一份名字取路径，不允许各处自行拼字面量。
from shared.paths import STEP01_ARTIFACT_FILES, STEP01_COMMIT_FILENAME


QUALITY_RULE_VERSION = "2026-11-14.2"


class QualityGateError(RuntimeError):
    pass


_SEMANTIC_SHOT_FIELDS = (
    "index", "main_subject", "prompt", "ff_desc", "lf_desc", "motion_desc",
    "narration_segment", "subtitle", "frame_layouts", "char_layout",
    "keyframes", "camera_movement", "clip_transition", "context_bridge",
    "core_keywords", "duration_sec", "scene", "location", "time_of_day",
    "color_tone", "shot_type", "variation_type",
    # v6.79（2026-09-20）：`temporal_plan` 是**结构行为的消费对象**
    # （拆镜边界 `timecode._event_boundary_cut` 直接读它），却曾不在这份白名单里
    # ——于是事件表单独变化既不改 script revision 也不改 per-shot revision，
    # 已有的 semantic audit 会继续显示「revision 匹配」，而实际用于拆镜的时间
    # 语义早已变化；修复轮的 non-target gate 也看不见对未点名镜头事件表的改写。
    # 详见 docs/step01-temporal-writers-implementation-review-2026-09-19.md 发现 11。
    "temporal_plan",
    "speech",
)
_WORLD_SHOT_FIELDS = ("spatial_continuity", "spatial_transitions", "frame_coverage",
                      "frame_assets", "frame_prop_states", "visual_pair_contract", "director_prop_availability",
                      "director_state_delta", "director_vehicle_locations", "motion_segments",
                      "director_frame_views", "director_handoffs", "director_required_handoffs")

# `temporal_plan` 里**会影响结构行为**的字段。其余（派生诊断、模型自报元数据）
# 不入哈希——它们不改变任何消费方的决策，进了哈希只会让 revision 抖动。
_TEMPORAL_PLAN_EVENT_FIELDS = ("event_id", "start_sec", "end_sec", "description", "source_quote")


def _canonical_temporal_plan(plan):
    """规范化 `temporal_plan` → 可哈希的稳定结构；无有效事件 → None.

    数值统一 round 到 3 位小数：事件边界是浮点，2.0 与 2.0000000001 是同一个
    边界，不该产生两个 revision。
    """
    if not isinstance(plan, dict):
        return None
    events = plan.get("events")
    if not isinstance(events, list) or not events:
        return None
    items: list[dict] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        item: dict = {}
        for k in _TEMPORAL_PLAN_EVENT_FIELDS:
            if k not in ev:
                continue
            v = ev.get(k)
            if k in ("start_sec", "end_sec"):
                try:
                    v = round(float(v), 3)
                except (TypeError, ValueError):
                    v = None
            elif v is not None:
                v = str(v)
            item[k] = v
        items.append(item)
    if not items:
        return None
    out: dict = {"events": items}
    src = plan.get("source")
    if src:
        out["source"] = str(src)
    return out


def _semantic_shot(shot, *, include_world=True, include_speech=True) -> dict:
    if not isinstance(shot, dict):
        return {}
    fields = _SEMANTIC_SHOT_FIELDS + (_WORLD_SHOT_FIELDS if include_world else ())
    out = {k: shot[k] for k in fields if k in shot}
    if not include_speech:
        out.pop("speech", None)
    kfs = out.get("keyframes")
    if isinstance(kfs, list):
        out["keyframes"] = [
            {k: v for k, v in kf.items() if k in ("desc", "stage", "t_sec", "time_ratio")}
            for kf in kfs if isinstance(kf, dict)
        ]
    if "temporal_plan" in out:
        plan = _canonical_temporal_plan(out["temporal_plan"])
        if plan is None:
            out.pop("temporal_plan", None)
        else:
            out["temporal_plan"] = plan
    return out


def _semantic_character(char) -> dict:
    if not isinstance(char, dict):
        return {}
    keep = ("identifier", "gender", "age_range", "static_features",
            "dynamic_features", "is_visible", "is_new", "aliases", "address_forms")
    return {k: char.get(k) for k in keep if k in char}


def _stable_payload(script: dict, *, include_world=True, include_speech=True) -> dict:
    keys = (
        "title", "chapter_index", "chapter_title", "book_name",
        "outline", "chapter_outline", "characters", "shots", "hook", "narration",
        "negative_prompt", "scene_objects", "resolution", "ratio", "fps",
        "render_style", "fatal_victims", "fatal_victim",
    ) + (("spatial_contract", "director_source_placement_review") if include_world else ())
    payload = {k: script.get(k) for k in keys if k in script}
    if "shots" in payload:
        payload["shots"] = [_semantic_shot(s, include_world=include_world, include_speech=include_speech)
                            for s in (payload.get("shots") or [])]
    if "hook" in payload:
        payload["hook"] = _semantic_shot(payload.get("hook"), include_world=include_world, include_speech=include_speech)
    if "characters" in payload:
        payload["characters"] = [_semantic_character(c) for c in (payload.get("characters") or [])]
    return payload


def semantic_payload(script: dict) -> dict:
    """语义 payload（revision 哈希的那个对象），以可读结构返回.

    v6.77 新增：此前只有 `compute_script_revision` 一个不透明哈希，测试只能
    断言"哈希相等/不等"，**无法定位差异**。要写「连续跑两次 hard-fix 结果
    字节级一致」这类回归，必须先拿到可逐字段比较的对象。
    """
    return _stable_payload(script)


def semantic_payload_json(script: dict, *, include_world=True, include_speech=True) -> str:
    """语义 payload 的规范 JSON 文本——**逐字节可比**（排序键、无多余空白）."""
    return json.dumps(_stable_payload(script, include_world=include_world, include_speech=include_speech),
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def payload_diff(before: dict, after: dict, *, max_items: int = 12) -> list[str]:
    """逐镜头比较两个 script 的语义 payload，返回人类可读差异行.

    供回归测试在断言失败时打印"到底哪一镜的哪个字段变了"。
    仅覆盖 shots / hook 的逐字段差异（不含 characters 等 script 级字段）。
    """
    out: list[str] = []
    for key in ("shots", "hook"):
        a, b = before.get(key), after.get(key)
        if key == "hook":
            a, b = [a] if isinstance(a, dict) else [], [b] if isinstance(b, dict) else []
        a = [_semantic_shot(x) for x in (a or [])]
        b = [_semantic_shot(x) for x in (b or [])]
        if len(a) != len(b):
            out.append("%s: 镜头数 %d -> %d" % (key, len(a), len(b)))
        for i in range(min(len(a), len(b))):
            sa, sb = a[i], b[i]
            for f in sorted(set(sa) | set(sb)):
                if sa.get(f) != sb.get(f):
                    out.append("%s[%d].%s: %r -> %r"
                               % (key, i, f, sa.get(f), sb.get(f)))
                    if len(out) >= max_items:
                        return out
    return out


#: revision 算法版本（2026-09-30 复核 P1：「换哈希算法会让旧欠账失去匹配」）.
#: v1 = 只 hash 语义 payload；v2 = 语义 payload + 契约身份指纹。
#: 版本升级时**未解决的欠账不能因换哈希消失**——台账读写两侧一律用
#: `script_revision_aliases()` 的全部版本做匹配（见 `main._load_blocked_revisions`
#: 与 BEST-GUARD 候选筛选）。
SCRIPT_REVISION_VERSION = 4

#: 「字段不存在」的显式标记。**不能**用 `None` 代替——`null` 与缺失在事件契约里
#: 判据不同（`null`/标量 = 声明形态非法 → `plan_refs_missing`；缺失 = 没声明）。
_MISSING_FIELD = {"_absent": True}


def _typed(obj):
    """把任意值转成**保留存在性、原始类型与值**的可哈希结构.

    2026-09-30 复核第 4 轮 P1：契约身份此前用 `list(x or [])` / `list(x)` 取值，把
    `[]` 与 `null`、`["1"]` 与 `"1"` 折成同一个哈希，而事件契约对这两组的判据
    **不同** ⇒「同 revision、不同契约结论」；`beats=1` 更会让哈希函数直接抛
    `TypeError`（连结论都出不来）。未经校验的数据一律**不做隐式转换**。
    """
    if isinstance(obj, dict):
        return {"t": "dict",
                "v": [[_typed(k), _typed(v)] for k, v in
                      sorted(obj.items(),
                             key=lambda kv: (type(kv[0]).__name__, str(kv[0])))]}
    if isinstance(obj, (list, tuple)):
        return {"t": "list", "v": [_typed(x) for x in obj]}
    if isinstance(obj, bool):
        return {"t": "bool", "v": obj}
    if isinstance(obj, int):
        return {"t": "int", "v": obj}
    if isinstance(obj, float):
        return {"t": "float", "v": obj}
    if isinstance(obj, str):
        return {"t": "str", "v": obj}
    if obj is None:
        return {"t": "null", "v": None}
    return {"t": type(obj).__name__, "v": str(obj)}


def shot_contract_identity(shot) -> dict:
    """单镜**契约身份**：`index` + `plan_refs`——**全稿指纹与逐镜守卫共用这一处表示**.

    2026-09-30 复核第 4 轮 P2：契约声明此前有两套表示——全稿指纹自带一套，逐镜摘要
    (`shot_semantic_digest`) 完全看不见 ⇒ 改某一镜的 `plan_refs` 会换掉全稿 revision，
    却换不掉 `per_shot_revisions`，修复轮「未点名镜头不得变化」的守卫因此漏拦
    （`main.py` 的 `_non_target` 判定）。
    """
    if not isinstance(shot, dict):
        # 非 dict 镜头（含 `None`/标量）**原样留痕**，不静默丢弃：丢弃会把
        # 「第 3 个元素不是对象」与「只有 2 个元素」折成同一个哈希。
        return _typed(shot)
    return {k: (_typed(shot[k]) if k in shot else _MISSING_FIELD)
            for k in ("index", "plan_refs")}


def contract_identity(script: dict) -> dict:
    """全稿**契约身份**：`plan_id` + 逐镜（含 hook）契约身份——保留字段存在性."""
    if not isinstance(script, dict):
        return _typed(script)
    out = {"plan_id": (_typed(script["plan_id"]) if "plan_id" in script
                       else _MISSING_FIELD)}
    for _key, _single in (("shots", False), ("hook", True)):
        if _key not in script:
            out[_key] = _MISSING_FIELD
        elif _single or not isinstance(script[_key], list):
            # hook 是单对象；`shots` 不是列表（含 `None`）时原样留痕，不按空表处理。
            out[_key] = shot_contract_identity(script[_key])
        else:
            out[_key] = [shot_contract_identity(x) for x in script[_key]]
    return out


def contract_fingerprint(script: dict) -> str:
    """**事件履约契约**指纹：`plan_id` + 每镜（含 hook）的 `plan_refs`.

    2026-09-30 复核 P1：改 `plan_id` 或 `plan_refs` 会让事件检查从通过变成失败，但
    `compute_script_revision` **完全不变** ⇒ 「同一 revision」可以带着**不同的承载契约**
    复用审计/质检结论。契约是本集内容取舍的声明，必须与稿件语义一起进身份判定。
    """
    return _hash_json(contract_identity(script))


#: 各版 revision 算法的**已知版本号**（新增版本时往后追加；逐版一起算）
KNOWN_REVISION_VERSIONS = (1, 2, 3, 4)


def script_revision_for_version(script: dict, version: int) -> str:
    """按**指定版本**的算法算身份.

    版本 1 = 只 hash 语义 payload（历史算法，值逐字保持不变）；
    版本 2 = 语义 payload + 契约指纹（带 `v2|` 标签，避免与将来版本串号）。
    版本 3 = 纳入世界状态字段；
    版本 4 = 纳入 `speech` 发声窗口字段。
    """
    version = int(version)
    _payload = semantic_payload_json(script, include_world=False, include_speech=False)
    if version >= 4:
        complete_v4 = semantic_payload_json(script, include_world=True, include_speech=True)
        base_v3 = semantic_payload_json(script, include_world=True, include_speech=False)
        if complete_v4 == base_v3:
            return script_revision_for_version(script, 3)
        _payload = complete_v4
    elif version >= 3:
        complete = semantic_payload_json(script, include_world=True, include_speech=False)
        # Leave byte-for-byte legacy revisions alone if they have no world-state fields.
        version = version if complete != _payload else 2
        _payload = complete
    if version <= 1:
        return hashlib.sha256(_payload.encode("utf-8")).hexdigest()
    return hashlib.sha256(
        ("v%d|%s|%s" % (int(version), _payload,
                        contract_fingerprint(script))).encode("utf-8")).hexdigest()


def script_revision_aliases(script: dict) -> dict:
    """`{版本号: revision}`：同一份稿件在**各版算法**下的身份.

    2026-09-30 复核第 4 轮 P1：换哈希算法后，同一份**完全未改**的历史稿在新算法下
    拿到另一个 revision，而欠账台账里存的还是旧值 ⇒「旧审计欠账仍有效，但选稿查询
    命不中它」——所以各版身份要一起算出来。

    2026-09-30 复核第 5 轮 P1-2：**必须按版本比对，不能把各版本混成一个等价关系**。
    两份稿件文字相同、契约不同时，v2 身份不同而 v1 身份相同；若拿「任一版本命中」
    当判同/欠账匹配，「引用修好、契约已通过」的好稿就会被「同一段文字、契约破损」
    的旧欠账连坐（离线反例已确认）。调用方（台账读写、选稿判同）一律逐版比对：
    现行版本用完整身份，旧版本身份**只用于匹配明确属于那个版本的旧记录**。
    """
    return {int(v): script_revision_for_version(script, int(v))
            for v in KNOWN_REVISION_VERSIONS}


def compute_script_revision(script: dict) -> str:
    """稿件 revision = **现行版本**的完整身份（语义 payload + 契约指纹）."""
    return script_revision_for_version(script, SCRIPT_REVISION_VERSION)


def ensure_script_revision(script: dict, *, force: bool = False) -> str:
    """Recompute the content revision; stored values are never trusted.

    A stored ``script_revision`` is only a cache hint.  Recomputing on every
    gate check catches manual edits to story/visual fields that previously
    slipped through with an old revision.
    """
    revision = compute_script_revision(script)
    if force or str(script.get("script_revision") or "").strip() != revision:
        script["script_revision"] = revision
    return revision



def shot_semantic_digest(shot) -> str:
    """单镜摘要哈希：语义白名单字段 **+ 契约身份**（`plan_refs`/`index`）.

    2026-09-30 复核第 4 轮 P2：`plan_refs` 是**消费品**（事件履约契约、B↔D 配对、
    承载关系都读它），却不在 `_SEMANTIC_SHOT_FIELDS` 里 ⇒ 逐镜 revision 看不见
    它的变化，而全稿 revision 看得见（契约指纹）。修 v6.79 给 `temporal_plan`
    补白名单时是同一条道理：**消费方读的字段必须在逐镜身份里**。
    契约身份用 `shot_contract_identity()`——与全稿指纹共用同一处表示。
    """
    return _hash_json({"semantic": _semantic_shot(shot),
                       "contract": shot_contract_identity(shot)})


def semantic_payload_digest(script: dict) -> dict:
    """**结构 + 逐镜语义**的可比较摘要（v6.98，2026-09-22 审核 P0-3）.

    与 `per_shot_revisions` 的区别：那个按 `index` 为键（修复轮点名要用它），
    这个按**列表位置**为键——阶段屏障关心的是「这一镜的语义有没有被改」，
    而 `shot_index_renumber` 会让 index 平移，用 index 当键会把整次重编号
    报成「每一镜都变了」（正是屏障在 v6.84 踩过的坑）。

    屏障此前**只**快照时间字段（`duration` / `duration_sec` / `motion_desc` /
    `keyframes[*].t_sec`），于是「删掉一整个镜头对象」「重排镜头顺序」「改写
    prompt/ff/lf/布局/角色」这些**语义级**写入在审计段里完全不可见——审核 P0-3
    实测：`opening_empty_shot_remove` 在审计边界之后 `shots.pop(0)`，屏障毫无反应。
    """
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    hook = script.get("hook")
    digests = [shot_semantic_digest(s) for s in shots]
    return {
        "count": len(shots),
        "shots": digests,
        # `order` / `set` 只用于**区分「重排」与「逐镜改写」**：两者在逐位置比较
        # 下长得一样（都是「镜头#i 语义变化」），而语义完全不同——
        # 重排会改变分镜叙事顺序（必须拦），逐镜改写是本层约束的**设计行为**（不能拦）。
        "order": _hash_json(digests),
        "set": _hash_json(sorted(digests)),
        "hook": shot_semantic_digest(hook) if isinstance(hook, dict) else "",
        "characters": _hash_json([_semantic_character(c)
                                  for c in (script.get("characters") or [])]),
        # 结构红线的**粗粒度身份**：hook 只有「在不在」（整对象替换与整对象改写
        # 难以区分，而审计段对 hook 的合法写入就是追加文本）；characters 看
        # **identifier 集合**（新增/删除角色是结构变更，`dynamic_features` 随章节
        # 与约束改写是正常行为）。
        "hook_present": isinstance(hook, dict),
        "character_ids": sorted(str(c.get("identifier") or "")
                                for c in (script.get("characters") or [])
                                if isinstance(c, dict) and c.get("identifier")),
    }


def diff_semantic_structure(before: dict, after: dict, *, max_items: int = 20) -> list[str]:
    """只比**结构**：镜头数 / 顺序 / hook / characters——审计段真正的红线.

    v6.98（2026-09-22 审核 P0-3）：审核发现「审计段能静默删掉一整个镜头对象」。
    但**逐镜文本改写不能算红线**——`kf_time_window_alignment` 之后的硬修复层
    （补景别前缀 / 锚点重建 / 合规替换 / 冗余清洗…共 71 个约束）**本来就是靠写
    `prompt`/`ff_desc`/`lf_desc` 工作的**；把逐镜语义也判越权，等于让每一次运行
    都必然 BLOCK（实测该层每天在跑，这正是「自己造 blocking」）。
    所以红线只取结构与顺序：

      - 镜头数变化（增/删）→ 叙事被删或凭空多出；
      - **纯重排**（`set` 相同、`order` 不同）→ 叙事顺序被改；
      - hook **消失/出现**；characters 的 **identifier 集合**增删。

    **刻意不判**的：对 hook / 角色的**文本改写**——`transition_keywords` 之类的
    追加类约束本来就会写 hook 的 prompt，角色的 `dynamic_features` 也随章节更新
    （真实链条实测：把 hook 的「任何变化」当红线 → `transition_keywords` 立刻
    误报）。整对象替换难以与整对象改写区分，所以 hook 的红线只取「在不在」。
    """
    out: list[str] = []
    _bc, _ac = before.get("count"), after.get("count")
    if _bc != _ac:
        out.append("镜头数 %s -> %s" % (_bc, _ac))
    elif (before.get("set") == after.get("set")
          and before.get("order") != after.get("order")):
        out.append("镜头顺序变化（内容相同、顺序不同）")
    if bool(before.get("hook_present")) != bool(after.get("hook_present")):
        out.append("hook %s -> %s" % ("有" if before.get("hook_present") else "无",
                                      "有" if after.get("hook_present") else "无"))
    _bid, _aid = set(before.get("character_ids") or []), set(after.get("character_ids") or [])
    if _bid != _aid:
        out.append("角色集合变化 +%s -%s" % (sorted(_aid - _bid), sorted(_bid - _aid)))
    return out[:max_items]


def diff_semantic_payload(before: dict, after: dict, *, max_items: int = 20) -> list[str]:
    """比较两个 `semantic_payload_digest`，返回人可读差异（结构变更 + 逐镜语义变更）.

    诊断用（谁改了什么）；**判越权请用 `diff_semantic_structure`**——逐镜文本改写
    是审计段硬修复层的设计行为，不是违规。
    """
    out: list[str] = list(diff_semantic_structure(before, after, max_items=max_items))
    _bs, _as = before.get("shots") or [], after.get("shots") or []
    for i in range(min(len(_bs), len(_as))):
        if _bs[i] != _as[i]:
            out.append("镜头#%d 语义变化" % (i + 1))
            if len(out) >= max_items:
                return out
    return out


def per_shot_revisions(script: dict) -> dict:
    """逐镜语义 revision：`{index: sha256}`（hook 用 `"hook"` 为键）.

    v6.77 新增：验收条件「修复单个镜头不能改变其他镜头的语义 revision」
    需要**按镜**比较，而 `compute_script_revision` 只有整脚本一个哈希——
    修了 A 镜，整脚本哈希必然变，无法判定 B 镜有没有被动过。
    """
    out: dict = {}
    for i, s in enumerate(script.get("shots") or []):
        key = s.get("index") if isinstance(s, dict) and "index" in s else i
        # 2026-09-30 复核第 4 轮 P2：这里必须走 `shot_semantic_digest`（= 语义 +
        # **契约身份**）。旧实现直接调 `_semantic_shot`，于是同一次改动的两个摘要
        # 各说各话——`semantic_payload_digest` 看得见 `plan_refs` 变化，逐镜
        # revision 看不见，修复轮「未点名镜头不得变化」的守卫正好漏在这半边。
        out[key] = shot_semantic_digest(s)
    hook = script.get("hook")
    if isinstance(hook, dict):
        out["hook"] = shot_semantic_digest(hook)
    return out


def changed_shot_keys(before: dict, after: dict) -> list:
    """两个 `per_shot_revisions` 之间发生变化的镜 key（含新增/删除）."""
    keys = {k for k in list(before) + list(after) if before.get(k) != after.get(k)}
    return sorted(keys, key=lambda k: (isinstance(k, str), k))


def _hash_json(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()

def attach_gate_metadata(payload: dict, script: dict, *, stage: str) -> dict:
    revision = ensure_script_revision(script)
    if stage.startswith("step01"):
        payload["duration_band"] = duration_band()
    payload.setdefault("source", stage)
    payload.setdefault("report_type", "quality_gate")
    payload.setdefault("rule_version", QUALITY_RULE_VERSION)
    if "blocking" in payload and "status" not in payload:
        payload["status"] = "BLOCK" if payload.get("blocking") else "PASS"
    payload["script_revision"] = revision
    payload["script_revision_version"] = SCRIPT_REVISION_VERSION
    return payload


def _verified_legacy_v3_artifact(artifact_path: Path | None, script: dict) -> bool:
    """True only when `artifact_path` is an untampered pre-v4 artifact signed by a COMMITTED manifest."""
    if artifact_path is None or artifact_path.name not in STEP01_ARTIFACT_FILES:
        return False
    ch_dir = artifact_path.parent
    manifest_path = ch_dir / STEP01_COMMIT_FILENAME
    script_path = ch_dir / "script_result.json"
    if not manifest_path.is_file() or not artifact_path.is_file() or not script_path.is_file():
        return False
    try:
        manifest = load_gate(manifest_path)
    except QualityGateError:
        return False
    if str(manifest.get("status") or "").strip().upper() != "COMMITTED":
        return False
    if manifest.get("script_revision_version") is not None:
        return False
    artifacts = manifest.get("artifacts") or {}
    art_item = artifacts.get(artifact_path.name)
    scr_item = artifacts.get("script_result.json")
    if not isinstance(art_item, dict) or not isinstance(scr_item, dict):
        return False
    if sha1_file(artifact_path) != str(art_item.get("sha1") or ""):
        return False
    if sha1_file(script_path) != str(scr_item.get("sha1") or ""):
        return False
    try:
        import json as _json
        disk_script = _json.loads(script_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return compute_script_revision(script) == compute_script_revision(disk_script)


def _resolve_expected_revision(record: dict, script: dict, *, stage: str,
                               artifact_path: Path | None = None) -> str:
    raw_ver = record.get("script_revision_version")
    if raw_ver is not None:
        try:
            ver = int(raw_ver)
        except (TypeError, ValueError) as exc:
            raise QualityGateError(f"{stage} invalid script_revision_version: {raw_ver!r}") from exc
        if ver not in KNOWN_REVISION_VERSIONS:
            raise QualityGateError(f"{stage} unsupported script_revision_version: {ver}")
        return script_revision_for_version(script, ver)
    if _verified_legacy_v3_artifact(artifact_path, script):
        return script_revision_for_version(script, 3)
    return ensure_script_revision(script)


def load_gate(report_path: Path) -> dict:
    if not report_path.exists():
        raise QualityGateError(f"quality gate report missing: {report_path}")
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise QualityGateError(f"quality gate report unreadable: {report_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise QualityGateError(f"quality gate report is not an object: {report_path}")
    return data



def _sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _iter_output_files(obj):
    if isinstance(obj, dict):
        if "path" in obj and "sha1" in obj:
            yield obj
            return
        for value in obj.values():
            yield from _iter_output_files(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _iter_output_files(value)


def verify_report_outputs(report: dict) -> list[str]:
    errors = []
    items = list(_iter_output_files(report.get("outputs") or {}))
    if not items:
        return ["report contains no verifiable outputs"]
    for item in items:
        p = Path(str(item.get("path") or ""))
        if not p.exists():
            errors.append(f"missing output: {p}")
            continue
        actual = _sha1_file(p)
        if actual != str(item.get("sha1") or ""):
            errors.append(f"output changed: {p}")
    return errors



def _require_duration_band(record: dict, stage: str) -> None:
    if not duration_band_matches(record):
        raise QualityGateError(
            f"{stage} duration_band mismatch: report={record.get('duration_band')!r} "
            f"expected={duration_band()!r}; re-run the upstream stage")


def rule_source_compat_ok(compat, *, audit_fp: str, quality_fp: str) -> bool:
    """精确、可核验的旧审计兼容声明；缺任一证据字段即拒绝."""
    if not isinstance(compat, dict):
        return False
    if str(compat.get("from") or "") != str(audit_fp or ""):
        return False
    if str(compat.get("to") or "") != str(quality_fp or ""):
        return False
    if compat.get("deterministic_recheck") != "identical":
        return False
    if not str(compat.get("verified_at") or "").strip():
        return False
    ev = compat.get("evidence")
    if not isinstance(ev, dict):
        return False
    return (ev.get("status") == "PASS" and ev.get("blocking") == 0
            and ev.get("issues") == 0)


def require_semantic_gate(quality_path: Path, audit_path: Path, script: dict,
                          *, stage: str = "step01") -> dict:
    """Require both structural PASS and a non-blocking final audit."""
    quality = require_gate(
        quality_path, script, stage=stage, required_report_type="quality_gate"
    )
    _require_duration_band(quality, stage)
    audit = load_gate(audit_path)
    _require_duration_band(audit, stage)
    revision = _resolve_expected_revision(audit, script, stage=stage, artifact_path=audit_path)
    if str(audit.get("status") or "").strip().lower() != "ok":
        raise QualityGateError(
            f"{stage} semantic audit is not ok: status={audit.get('status') or 'missing'}"
        )
    ledger = audit.get("shot_ledger")
    if ledger is not None:
        # 计划阶段 2：镜头级台账替代整章修订号（未改动镜头按内容哈希锁定沿用）。
        # 台账拒收：镜头被偷改未复审 / 有未闭合 blocking / 整章 blocking / 镜头增删 / 指纹不符。
        from shared.shot_ledger import current_semantic_identity, verify_ledger
        problems = verify_ledger(
            ledger, script,
            rule_fingerprint=(None if audit.get("semantic_standard") else
                              str(quality.get("rule_source_fingerprint") or "").strip()),
            semantic_identity=current_semantic_identity(script))
        if problems:
            raise QualityGateError(
                f"{stage} shot ledger rejected: " + "; ".join(problems[:5]))
    elif str(audit.get("input_revision") or "").strip() != revision:
        raise QualityGateError(
            f"{stage} semantic audit is stale: audit={audit.get('input_revision') or 'missing'} current={revision}"
        )
    audit_fp = str(audit.get("rule_source_fingerprint") or "").strip()
    quality_fp = str(quality.get("rule_source_fingerprint") or "").strip()
    # A current deterministic PASS and a source-bound semantic verdict are
    # independent receipts. Keep old audit provenance, don't restamp it.
    scoped_standard = str(audit.get("semantic_standard") or "").strip()
    if scoped_standard:
        from shared.shot_ledger import semantic_standard_compatible
        if not semantic_standard_compatible(audit, script):
            raise QualityGateError(f"{stage} semantic audit standard is stale")
    independent = (bool(scoped_standard)
                   and audit.get("audit_scope") == "final_after_deterministic_fixes"
                   and all(isinstance(value, str) and len(value) == 64
                           and set(value) <= set("0123456789abcdef")
                           for value in (audit.get("content_identity"), audit.get("source_identity"))))
    if audit_fp != quality_fp and not independent:
        compat = quality.get("rule_source_compat")
        if not rule_source_compat_ok(compat, audit_fp=audit_fp, quality_fp=quality_fp):
            raise QualityGateError(
                f"{stage} semantic audit fingerprint mismatch: "
                f"audit={audit_fp or 'missing'} quality={quality_fp or 'missing'}"
            )
    if stage == "step01":
        try:
            from step01_script_gen.quality_issues import rule_source_fingerprint_for
            current_rule_fp = rule_source_fingerprint_for(script)
        except ImportError:
            current_rule_fp = ""
        report_fp = str(quality.get("rule_source_fingerprint") or "").strip()
        if current_rule_fp and report_fp != current_rule_fp:
            raise QualityGateError(
                f"{stage} quality gate was produced by different rule sources: "
                f"report={report_fp or 'missing'} current={current_rule_fp}"
            )
    if not str(audit.get("audit_scope") or "").strip():
        raise QualityGateError(f"{stage} semantic audit scope is missing")
    blocking = [
        issue for issue in (audit.get("issues") or [])
        if str(issue.get("severity") or "").strip() in ("hard", "visual_risk", "blocking")
    ]
    if blocking:
        first = blocking[0]
        raise QualityGateError(
            f"{stage} semantic audit contains {len(blocking)} blocking issue(s): "
            f"shot={first.get('shot_id')} frame={first.get('frame_id')} "
            f"code={first.get('code')} message={first.get('message')}"
        )
    return {"quality": quality, "audit": audit}


# ===========================================================================
# step01 唯一提交点的 manifest（v6.103，总计划阶段 4）
# ===========================================================================
# 三份正式产物必须**同属一个提交批次**。文件系统不支持「三个文件同时原子替换」，
# 所以提交完成的标志是一个独立的 manifest：它记录 revision / 规则指纹 / audit
# scope 与三份文件的 SHA1。下游除了原有的三份检查，还要核对 manifest——
# 缺失、状态非 COMMITTED、revision 不符或任一摘要不符，一律 fail-closed。
#
# 这样即使进程在替换中途崩溃（正式路径出现新旧混合），manifest 也对不上，
# 混合版本不会被误用。
# `STEP01_COMMIT_FILENAME` / `STEP01_ARTIFACT_FILES` 由 `shared.paths` 提供（见文件头 import）
STEP01_MANIFEST_VERSION = 1


def sha1_file(path: Path) -> str:
    return _sha1_file(Path(path))


def _cap_blocking_for_manifest(blocking: list, *, cap: int = 20) -> list:
    """BLOCK manifest 的 blocking 清单：截断但**每个 code 至少留一条**（v6.143 P6）.

    此前是裸 `[:20]`：`blocking_count` 是真值，而清单只留**顺序前 20 条**，于是
    「这一轮到底有哪些类缺陷」从清单读不出来——2026-09-27 十次连跑里 36 条的 run
    只留 20 条，问题报告只能按清单统计出**下限**（kf 族被漏掉一部分）。

    现在：先按出现顺序保证每个 `code` 至少一条，再用原顺序补齐到 `cap`。
    形状不变（仍是原来的 record 列表，只是选法变了），计数仍是 `blocking_count`。
    是否发生截断由 `blocking_truncated` 显式声明——读者不必数。
    """
    items = list(blocking or [])
    if len(items) <= cap:
        return items
    picked: list = []
    seen_codes: set = set()
    for rec in items:
        code = str((rec or {}).get("code") or "")
        if code in seen_codes:
            continue
        seen_codes.add(code)
        picked.append(rec)
        if len(picked) >= cap:
            return picked
    for rec in items:
        if rec in picked:
            continue
        picked.append(rec)
        if len(picked) >= cap:
            break
    return picked


def _normalize_kf_shot_ids(raw_ids) -> list:
    """规范化并确定性排序触发 `kf_*` 规则的镜头号（兼容 int 与 `'hook'` 等字符串）."""
    seen: dict[tuple[int, int | str], int | str] = {}
    for raw in raw_ids or ():
        if raw is None or isinstance(raw, bool):
            continue
        s = str(raw).strip()
        if not s:
            continue
        if s.startswith("shot_") and s[5:].isdigit():
            s = s[5:]
        if s.isdigit():
            val: int | str = int(s)
            key = (0, val)
        else:
            val = s
            key = (1, val)
        seen.setdefault(key, val)
    return [seen[k] for k in sorted(seen)]


def collect_kf_gated_issues(quality: dict | None) -> tuple[list, bool]:
    """从 `step01_quality.json`（或同构 quality 报告）提取 `KF_CONSUMPTION_GATED_CODES` 命中.

    Returns:
        `(sorted_shot_ids, found_any)`：`found_any=True` 表示至少存在一条
        `KF_CONSUMPTION_GATED_CODES` 记录（即使该记录未标注 `shot_id`）。
    """
    if not isinstance(quality, dict):
        return [], False
    from step01_script_gen.rule_registry import KF_CONSUMPTION_GATED_CODES

    found_any = False
    raw_shots: list = []
    for bucket in ("advisory", "visual_risk", "hard"):
        entries = quality.get(bucket)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("code") or "").strip()
            if code not in KF_CONSUMPTION_GATED_CODES:
                continue
            found_any = True
            sid = entry.get("shot_id")
            if sid is not None and str(sid).strip():
                raw_shots.append(sid)
    return _normalize_kf_shot_ids(raw_shots), found_any


def build_step01_commit_manifest(*, run_id: str, created_at: str, revision: str,
                                 rule_source_fingerprint: str, rule_version: str,
                                 audit_scope: str, chapter_dir: Path,
                                 status: str = "COMMITTED",
                                 blocking: list | None = None,
                                 detail: str = "",
                                 prompt_source_fingerprint: str = "",
                                 audit_status: str = "",
                                 kf_gate_mode: str | None = None,
                                 kf_advisory_shots: list | None = None,
                                 prior_handoff_revision: str = "") -> dict:
    """构造 commit manifest；`status=COMMITTED` 时才带三份产物的摘要.

    `prompt_source_fingerprint`（v6.112）是**诊断字段**：记录本批产物出自哪一版
    生成/修复提示词与大纲预算。它**不参与**任何准入或复用判定——改提示词改变的
    是稿件内容，内容变化已由 `script_revision` 覆盖；只有
    `rule_source_fingerprint` 才决定旧报告是否仍然有效。

    `prior_handoff_revision`（A3，2026-12-04）：本章 Step01 **实际消费**的前章
    交接修订号；由入口在读取交接注入 prompt 时冻结后透传，commit 阶段不再重新
    读盘。离线重签/补丁/采纳路径必须原样继承（见
    `rebuild_step01_commit_manifest_preserving_contract`）。
    """
    from shared.video_media_plan import active_kf_gate_mode

    resolved_kf_mode = (
        str(kf_gate_mode).strip().lower()
        if kf_gate_mode is not None
        else active_kf_gate_mode()
    )
    resolved_kf_shots = _normalize_kf_shot_ids(kf_advisory_shots or [])
    resolved_prior_rev = str(prior_handoff_revision or "").strip()
    payload = {
        "manifest_version": STEP01_MANIFEST_VERSION,
        "duration_band": duration_band(),
        "status": status,
        "run_id": run_id,
        "created_at": created_at,
        "script_revision": revision,
        "script_revision_version": SCRIPT_REVISION_VERSION,
        "rule_source_fingerprint": rule_source_fingerprint,
        "rule_version": rule_version,
        "prompt_source_fingerprint": prompt_source_fingerprint,
        "audit_scope": audit_scope,
        "kf_gate_mode": resolved_kf_mode,
        "kf_advisory_shots": resolved_kf_shots,
        "blocking_count": len(blocking or []),

        # v6.143（P6）：清单截断与否**显式声明**——此前读者只能靠「正好 20 条」
        # 猜是否被截断（36 条的 run 也只看到 20 条）。
        "blocking_truncated": len(blocking or []) > 20,
        "blocking": _cap_blocking_for_manifest(blocking),
        # v6.152（C2）：本次终局审计的**状态**（ok / request_failed / truncated /
        # parse_failed …）。BLOCK 时正式产物 `step01_audit.json` 刻意保持旧 revision
        # 不动，读者只凭它无从知道「本次到底审没审出来」——这个字段就是那条区分：
        # 空串 = 本次 BLOCK 与审计无关（确定性门 / 台词门 / 结构门）。
        "audit_status": audit_status,
        "detail": detail,
        "artifacts": {},
    }
    # A3：只有**真的消费**了前章交接才写该键（首章/无事实交接保持既有形状）。
    if resolved_prior_rev:
        payload["prior_handoff_revision"] = resolved_prior_rev
    if status == "COMMITTED":
        for name in STEP01_ARTIFACT_FILES:
            path = Path(chapter_dir) / name
            if path.exists():
                payload["artifacts"][name] = {
                    "sha1": sha1_file(path),
                    "bytes": path.stat().st_size,
                }
        # S44/P1：外置计划缓存是提交产物的受校验依赖，纳入摘要清单。
        cache = Path(chapter_dir) / "chapter_outline.cache.json"
        payload["plan_cache_required"] = cache.is_file()
        if cache.is_file():
            payload["artifacts"]["chapter_outline.cache.json"] = {
                "sha1": sha1_file(cache), "bytes": cache.stat().st_size}
    return payload


def rebuild_step01_commit_manifest_preserving_contract(
    prev_manifest: "dict | None", *, run_id: str, created_at: str, revision: str,
    rule_source_fingerprint: str, rule_version: str, audit_scope: str,
    chapter_dir: Path, quality: "dict | None" = None,
    status: str = "COMMITTED", blocking: "list | None" = None, detail: str = "",
    prompt_source_fingerprint: str = "", audit_status: str = "",
    kf_gate_mode: "str | None" = None) -> dict:
    """离线重签/单镜补丁/台账采纳的 manifest：**保留上一版的保护字段合同**.

    A3（2026-12-04）根因：这三条入口此前都直接调 `build_step01_commit_manifest()`，
    而它缺省会取当前进程的 `active_kf_gate_mode()` 与空 `kf_advisory_shots=[]`。
    于是在 `VIDEO_MEDIA_POLICY=reference`（或显式 strict）环境下对一份历史
    `advisory` 稿做离线重签，会把：

    * `prior_handoff_revision` 丢掉（跨章交接修订号归空，`check_stale_prior_handoff`
      再也检不出前章已改动）；
    * `kf_gate_mode` 从 `advisory` 洗白成 `strict`、`kf_advisory_shots` 清空
      （下游 K02 因此放行——旧 advisory 稿的未闭合关键帧问题被静默掩盖）。

    本函数把三个字段按「宁可更严、不可洗白」的规则重建：

    - `prior_handoff_revision`：无条件继承 `prev_manifest` 的非空值；
    - `kf_gate_mode`：优先显式参数，其次继承 `prev_manifest`；**只要本次待落盘
      `quality` 仍带未闭合 kf 问题或继承到非空 `kf_advisory_shots`，就绝不写
      `strict`**（调用方未对新稿做完整 strict 级关键帧重验时，只能保持 advisory）；
    - `kf_advisory_shots`：基于当前 `quality` 重新 `collect_kf_gated_issues`，
      并与 `prev_manifest` 的清单**取并集**（只增不减，避免历史条目被悄悄清空）。

    ⚠️ 调用方负责证明「新稿已通过完整重验」——本函数不凭当前进程 env 自动升级。
    """
    from shared.video_media_plan import active_kf_gate_mode

    prev = prev_manifest if isinstance(prev_manifest, dict) else {}
    quality_report = quality if isinstance(quality, dict) else {}
    from_quality, quality_has_kf = collect_kf_gated_issues(quality_report)
    prev_shots = _normalize_kf_shot_ids(prev.get("kf_advisory_shots") or [])
    resolved_shots = _normalize_kf_shot_ids([*prev_shots, *from_quality])
    prev_mode = str(prev.get("kf_gate_mode") or "").strip().lower()
    if kf_gate_mode is not None:
        resolved_mode = str(kf_gate_mode).strip().lower()
    elif prev_mode:
        resolved_mode = prev_mode
    else:
        # 没有历史合同（旧章）才退回当前 env；不是"升级"路径。
        resolved_mode = str(active_kf_gate_mode()).strip().lower()
    if resolved_mode == "strict" and (resolved_shots or quality_has_kf):
        # 仍有未闭合 kf 问题却要写 strict = 洗白，必须降回 advisory。
        resolved_mode = "advisory"
    return build_step01_commit_manifest(
        run_id=run_id, created_at=created_at, revision=revision,
        rule_source_fingerprint=rule_source_fingerprint,
        rule_version=rule_version, audit_scope=audit_scope,
        chapter_dir=chapter_dir, status=status, blocking=blocking,
        detail=detail, prompt_source_fingerprint=prompt_source_fingerprint,
        audit_status=audit_status, kf_gate_mode=resolved_mode,
        kf_advisory_shots=resolved_shots,
        prior_handoff_revision=str(prev.get("prior_handoff_revision") or ""),
    )


def write_step01_commit_manifest(chapter_dir: Path, manifest: dict) -> Path:
    """原子写 manifest（提交完成的唯一标志）."""
    from shared.json_io import atomic_dump_json

    path = Path(chapter_dir) / STEP01_COMMIT_FILENAME
    atomic_dump_json(path, manifest, ensure_ascii=False, indent=2)
    return path


_CHAPTER_DIR_RE = re.compile(r"^chapter_(\d+)$")


def _chapter_from_dir(chapter_dir: Path) -> "int | None":
    """从章目录名解析章号（`chapter_002` -> 2）；不是章目录（如测试用的裸 tmp_path）返回 None。"""
    m = _CHAPTER_DIR_RE.match(Path(chapter_dir).name)
    return int(m.group(1)) if m else None


def _chapter_from_artifacts(chapter_dir: Path) -> "int | None":
    """脚本缺 chapter_index 时，从提交清单/采纳收据回退取章号（S16-2）.

    `finalize_step01_script` 的规范化只对**新生成**的稿子写入 chapter_index；
    已采纳的历史产物没有该键。此前这种情况只打 WARN、章号一致性形同虚设。
    回退读取 `step01_commit.json` / `step01_adoption.json` 记录的章号，
    让「目录名 vs 收据章号」仍能被核对。
    """
    import json as _json

    for name in ("step01_commit.json", "step01_adoption.json"):
        path = Path(chapter_dir) / name
        if not path.exists():
            continue
        try:
            record = _json.loads(path.read_text(encoding="utf-8"))
        except (OSError, _json.JSONDecodeError):
            continue
        raw = record.get("chapter_index")
        if raw is None:
            raw = (record.get("scope") or {}).get("chapter")
        try:
            if raw is not None:
                return int(raw)
        except (TypeError, ValueError):
            continue
    return None


def _verify_chapter_identity(chapter_dir: Path, script: dict, stage: str,
                             expected_chapter: "int | None") -> None:
    """章号三方一致性：请求的章（`expected_chapter`）/ 目录名 / 脚本内 `chapter_index`.

    为什么要有这道门：章号此前**没有任何跨产物校验**。用错章跑起来后果是静默的——
    `global/` 下的角色/场景/道具 bank 按章号记 `last_chapter`（跨章共享，写错就永久污染），
    窗口判据 `NOVEL_CHAPTER - 1` 依然成立，`source_hash` 里含章号只会让缓存持续 miss。
    目录名与脚本章号不一致 = 这个目录里的产物不是这一章的，读下去等于拿错章的内容生图。

    降噪（不误伤，也不静默）：目录名不含 `chapter_NNN`、或脚本缺 `chapter_index`
    字段时无法判定——打印 WARN 后继续，不 fail（测试用裸 tmp_path；
    `chapter_index` 由 `get_chapter_meta` 单点写入，历史产物可能没有）。
    """
    dir_chapter = _chapter_from_dir(chapter_dir)
    raw = script.get("chapter_index")
    try:
        script_chapter = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        script_chapter = None
    if script_chapter is None:
        # S16-2：历史产物没有 chapter_index，回退到提交清单/采纳收据的章号。
        script_chapter = _chapter_from_artifacts(chapter_dir)

    if expected_chapter is not None:
        want = int(expected_chapter)
        if dir_chapter is not None and dir_chapter != want:
            raise QualityGateError(
                f"{stage} chapter mismatch: 请求第 {want} 章，但目录是 {Path(chapter_dir).name}"
                f"（{chapter_dir}）——章/部参数与目标目录不一致，拒绝在错章产物上继续。"
                "检查 --chapter/--book/--book-name 与 .env.content 的 NOVEL_CHAPTER/BOOK_*。"
            )
        if script_chapter is not None and script_chapter != want:
            raise QualityGateError(
                f"{stage} chapter mismatch: 请求第 {want} 章，但 script_result.json 里是"
                f" chapter_index={script_chapter}（{chapter_dir}）。"
            )
    if dir_chapter is not None and script_chapter is not None and dir_chapter != script_chapter:
        raise QualityGateError(
            f"{stage} chapter mismatch: 目录 {Path(chapter_dir).name} 与 script_result.json 的"
            f" chapter_index={script_chapter} 不是同一章（{chapter_dir}）；产物放错目录，拒绝继续。"
        )
    if dir_chapter is None or script_chapter is None:
        missing = (f"目录名 {Path(chapter_dir).name!r} 不含 chapter_NNN"
                   if dir_chapter is None else "script_result.json 缺 chapter_index 字段")
        print(f"[WARN] {stage} 章号一致性未校验（{missing}）：{chapter_dir}")


def verify_step01_commit_manifest(chapter_dir: Path, script: dict,
                                  *, stage: str = "step01",
                                  expected_chapter: "int | None" = None,
                                  kf_consuming_context: "dict | None" = None,
                                  kf_qa_report: "dict | None" = None,
                                  kf_policy_source: "str | None" = None) -> dict:
    """核对三份正式产物与 `step01_commit.json` 的 revision 与摘要.

    失败一律抛 `QualityGateError`（fail-closed）：manifest 缺失、状态不是
    COMMITTED、revision 与当前 script 不符、任一产物缺失或摘要不符；
    另加章号一致性（见 `_verify_chapter_identity`）——`expected_chapter` 由
    **请求方**显式传入（阶段入口传本次生效的章号），不在此处读 env：
    工具（如联系表 / prompt 基线）允许按 `--chapter` 检查任意章目录，
    用 env 比对会把它们的合法调用判成错章。

    Step02a/02b 还会执行 K02：本次运行**实际会消费中间关键帧**时，带未闭合
    `kf_*` 的 advisory 稿必须拒收。`kf_consuming_context` 由阶段入口用
    `shared.video_media_plan.resolve_effective_kf_consuming_shots()` 算好后传入
    （含逐镜策略/Step02a 推荐策略/实际模式）；缺省则按当前 env 策略 + 脚本
    规划的 `keyframes` 自行解析（工具与旧调用方行为保守不变）。
    """
    _verify_chapter_identity(Path(chapter_dir), script, stage, expected_chapter)
    path = Path(chapter_dir) / STEP01_COMMIT_FILENAME
    if not path.exists():
        raise QualityGateError(
            f"{stage} commit manifest missing: {path}. "
            "step01 must finish its atomic commit before step02 consumes the outputs."
        )
    manifest = load_gate(path)
    _require_duration_band(manifest, stage)
    status = str(manifest.get("status") or "").strip().upper()
    if status != "COMMITTED":
        raise QualityGateError(
            f"{stage} commit manifest is not COMMITTED (status={status or 'missing'}, "
            f"blocking={manifest.get('blocking_count')}): {manifest.get('detail') or ''}"
        )
    raw_ver = manifest.get("script_revision_version")
    if raw_ver is not None:
        try:
            ver = int(raw_ver)
        except (TypeError, ValueError) as exc:
            raise QualityGateError(
                f"{stage} commit manifest invalid script_revision_version: {raw_ver!r}"
            ) from exc
        if ver not in KNOWN_REVISION_VERSIONS:
            raise QualityGateError(
                f"{stage} commit manifest unsupported script_revision_version: {ver}"
            )
        revision = script_revision_for_version(script, ver)
    else:
        # Pre-v4 historical manifests did not record script_revision_version; verify under v3
        # only when in-memory script matches on-disk script_result.json (prevents speech tampering).
        script_path = Path(chapter_dir) / "script_result.json"
        if script_path.is_file():
            import json as _json
            try:
                disk_script = _json.loads(script_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise QualityGateError(f"{stage} script_result.json unreadable: {exc}") from exc
            if compute_script_revision(script) != compute_script_revision(disk_script):
                raise QualityGateError(
                    f"{stage} script differs from committed script_result.json under current revision"
                )
        revision = script_revision_for_version(script, 3)
    manifest_rev = str(manifest.get("script_revision") or "").strip()
    if manifest_rev != revision:
        raise QualityGateError(
            f"{stage} commit manifest revision mismatch: "
            f"manifest={manifest_rev or 'missing'} current={revision}"
        )
    artifacts = manifest.get("artifacts") or {}
    if not isinstance(artifacts, dict) or not artifacts:
        raise QualityGateError(f"{stage} commit manifest carries no artifact digests")
    for name in STEP01_ARTIFACT_FILES:
        item = artifacts.get(name)
        if not isinstance(item, dict) or not item.get("sha1"):
            raise QualityGateError(
                f"{stage} commit manifest is missing the digest of {name}")
        target = Path(chapter_dir) / name
        if not target.exists():
            raise QualityGateError(f"{stage} committed artifact missing: {target}")
        actual = sha1_file(target)
        if actual != str(item.get("sha1")):
            raise QualityGateError(
                f"{stage} committed artifact changed after commit: {name} "
                f"(manifest={item.get('sha1')} actual={actual})"
            )
    cache_name = "chapter_outline.cache.json"
    if manifest.get("plan_cache_required") and cache_name not in artifacts:
        raise QualityGateError(f"{stage} commit manifest requires {cache_name} but has no digest")
    if cache_name in artifacts:
        item = artifacts[cache_name]
        target = Path(chapter_dir) / cache_name
        if not target.exists():
            raise QualityGateError(f"{stage} plan cache missing: {target}")
        if not isinstance(item, dict) or sha1_file(target) != str(item.get("sha1")):
            raise QualityGateError(f"{stage} plan cache changed after commit: {cache_name}")
    adoption_path = Path(chapter_dir) / "step01_adoption.json"
    if adoption_path.is_file():
        import json as _json
        try:
            adoption = _json.loads(adoption_path.read_text(encoding="utf-8"))
        except (OSError, _json.JSONDecodeError) as exc:
            raise QualityGateError(f"{stage} adoption receipt unreadable: {exc}") from exc
        if not isinstance(adoption, dict) or str(adoption.get("status") or "") != "adopted_and_verified":
            raise QualityGateError(f"{stage} adoption receipt invalid status")
        ad_rev = str(adoption.get("script_revision") or "").strip()
        ad_ver = adoption.get("script_revision_version")
        ad_expected = (
            script_revision_for_version(script, int(ad_ver))
            if ad_ver is not None and str(ad_ver).isdigit()
            else revision
        )
        if ad_rev and ad_rev != ad_expected:
            raise QualityGateError(
                f"{stage} adoption receipt revision mismatch: "
                f"adoption={ad_rev} current={ad_expected}")
        if expected_chapter is not None:
            ad_ch = (adoption.get("scope") or {}).get("chapter") if isinstance(adoption.get("scope"), dict) else None
            if ad_ch is not None and int(ad_ch) != int(expected_chapter):
                raise QualityGateError(
                    f"{stage} adoption receipt chapter mismatch: "
                    f"expected={expected_chapter} adoption={ad_ch}")
    _verify_kf_consumption_gate(
        Path(chapter_dir), manifest, stage, script=script,
        kf_consuming_context=kf_consuming_context,
        qa_report=kf_qa_report, policy_source=kf_policy_source)
    return manifest


def _kf_consuming_context(
    script: "dict | None", *,
    kf_consuming_context: "dict | None",
    qa_report: "dict | None",
    policy_source: "str | None",
) -> "tuple[set | None, str]":
    """解析「本次运行实际消费中间关键帧的镜头集合」与错误文案（K02/A1 单源）.

    Returns:
        `(consuming_set, note)`；`consuming_set is None` 表示旧调用方缺脚本上下文
        （只能按当前生效策略/模型能力粗判，保持 fail-closed）。
    """
    from shared.video_media_plan import (describe_kf_consuming_sources,
                                         resolve_effective_kf_consuming_shots,
                                         run_consumes_intermediate_frames)

    if isinstance(kf_consuming_context, dict):
        shots = kf_consuming_context.get("shots") or []
        note = describe_kf_consuming_sources(kf_consuming_context.get("sources"))
        return set(_normalize_kf_shot_ids(shots)), note
    if kf_consuming_context is not None:
        return set(_normalize_kf_shot_ids(kf_consuming_context)), \
            "本次运行将消费中间关键帧（调用方显式声明）"
    if not isinstance(script, dict) or not script:
        if not run_consumes_intermediate_frames():
            return set(), ""
        return None, "当前策略/模型会消费中间关键帧（无脚本上下文，按保守口径）"
    try:
        resolved = resolve_effective_kf_consuming_shots(
            script, qa_report=qa_report, policy_source=policy_source)
    except ValueError as exc:
        raise QualityGateError(
            f"kf_consuming_policy_invalid: 无法解析本次运行的逐镜素材策略（{exc}）") from exc
    return set(_normalize_kf_shot_ids(resolved.get("shots"))), \
        describe_kf_consuming_sources(resolved.get("sources"))


def _verify_kf_consumption_gate(chapter_dir: Path, manifest: dict, stage: str, *,
                                script: "dict | None" = None,
                                kf_consuming_context: "dict | set | list | None" = None,
                                qa_report: "dict | None" = None,
                                policy_source: "str | None" = None) -> None:
    """K02/A1：下游**实际会消费中间关键帧**时，拦下带未闭合 `kf_*` 的 `advisory` 稿（fail-closed）.

    修复前的粗粒度短路只看「全局 `VIDEO_MEDIA_POLICY` 是否等于 `reference`」：
    `auto` 实际落到 reference（模型支持参考图 + 镜头有中间帧）或 Step02b 按
    Step02a 验收逐镜继承 reference 时都会被绕过。现在按**消费镜头集合**判定：

    - 本次运行不消费任何镜头的 keyframes ⇒ 不拦（首尾帧主线下 advisory 是
      合法记录，即使本章还有别处的 kf 降级也不误杀）；
    - 消费集合非空且当次质量报告在消费镜头上无未闭合项 ⇒ 放行（strict 与
      advisory 均可：严格度只约束**实际消费 kf** 的镜头，first_last 镜头的
      历史 kf 遗留不升级为 mismatch）；
    - 否则，只有**未闭合 kf 问题与消费镜头有交集**（或存在无法归属镜头的
      kf 问题）才硬拦，并在文案里写明触发来源（全局 reference / auto 实际
      落到 reference / 逐镜 reference 覆写）。strict 签发也以当次质量报告
      为准复核，避免旧报告/手工重签把 strict 洗白。
    """
    if stage not in ("step02a", "step02b"):
        return
    consuming, note = _kf_consuming_context(
        script, kf_consuming_context=kf_consuming_context,
        qa_report=qa_report, policy_source=policy_source)
    if consuming is not None and not consuming:
        return

    kf_mode = str(manifest.get("kf_gate_mode") or "").strip().lower()
    invalid_mode = kf_mode not in ("", "advisory", "strict")
    manifest_shots = _normalize_kf_shot_ids(manifest.get("kf_advisory_shots") or [])
    quality_path = chapter_dir / "step01_quality.json"
    if not quality_path.exists():
        if kf_mode == "strict" and not invalid_mode:
            # 旧章未必留下 step01_quality.json；strict 签发本身已是「已闭合」的
            # 声明，无质量报告可核时不追加阻断（保持既有行为）。但不静默放行：
            # 在返回的 manifest 上留下结构化审计条目，报告/调用方可区分
            # 「有质量报告且已闭合」与「strict 签发但缺报告」。
            audit = manifest.setdefault("kf_gate_audit", [])
            if isinstance(audit, list):
                audit.append({
                    "code": "strict_without_quality_report",
                    "stage": stage,
                    "message": ("step01_commit.json 已按 strict 签发，但本章缺失 "
                                "step01_quality.json，无法复核中间关键帧闭合证据；"
                                "按旧章兼容放行"),
                })
            return
        raise QualityGateError(
            f"kf_gate_mode_mismatch: {stage} 本次运行将消费中间关键帧（{note}），"
            "但缺失 step01_quality.json 无法核验中间关键帧状态"
        )
    quality = load_gate(quality_path)
    quality_shots, quality_has_kf = collect_kf_gated_issues(quality)
    all_shots = _normalize_kf_shot_ids([*manifest_shots, *quality_shots])
    if consuming is None:
        affected = list(all_shots)
        unattributable = bool(quality_has_kf and not quality_shots)
    else:
        # 2026-12-11（逐镜混合策略 P0）：只有**本次实际消费 kf** 的镜头才要求
        # strict 闭合；first_last / first_only 镜头的历史 kf 未闭合项是合法的
        # advisory 记录，不得把整章挡在 kf_gate_mode_mismatch 之外。
        affected = [s for s in all_shots if s in set(consuming)]
        unattributable = bool(quality_has_kf and not quality_shots)
    if not invalid_mode and not affected and not unattributable:
        return
    if invalid_mode:
        raise QualityGateError(
            f"kf_gate_mode_mismatch: {stage} 本次运行将消费中间关键帧（{note}），"
            f"但 step01_commit.json 的 kf_gate_mode={kf_mode!r} 非法"
            "（合法值：strict / advisory）。请重签 step01_commit.json。"
        )
    shots_label = ", ".join(str(s) for s in affected) if affected else "未标注镜头"
    raise QualityGateError(
        f"kf_gate_mode_mismatch: {stage} 本次运行将消费中间关键帧（{note}），"
        f"但 step01_commit.json 记录 kf_gate_mode={kf_mode or 'missing'!r} 且存在未闭合的中间关键帧问题"
        f"（受影响镜头：[{shots_label}]）。请在消费关键帧的模式下"
        "定向补修上述镜头 keyframes 并重签 step01_commit.json（无需推倒整章）。"
    )


def require_prior_handoff_binding(chapter_dir: Path, *, stage: str = "step01") -> "dict | None":
    """下游交接校验入口（WP3 G4b）：本章消费过的前章交接必须与正式稿绑定且未过期.

    只读 `step01_commit.json` 里冻结的 `prior_handoff_revision`，再用
    `shared.publish_txn.check_stale_prior_handoff` 对照前章正式收据/提交清单：
    旧格式缺 `source_binding`、revision/SHA-256/规则指纹不一致、前章重跑后本章未跟进，
    一律 `QualityGateError`（fail-closed，不再只打 warning）。首章/未消费前章交接返回 None。
    """
    from shared.publish_txn import check_stale_prior_handoff

    stale = check_stale_prior_handoff(Path(chapter_dir))
    if stale is None:
        return None
    raise QualityGateError(
        f"{stage} prior handoff binding failed: code={stale.get('code')} "
        f"{stale.get('reason') or stale.get('message')}"
    )


def require_step01_upstream(chapter_dir: Path, script: "dict | None" = None,
                           *, stage: str = "step01",
                           expected_chapter: "int | None" = None) -> dict:
    """**step01 上游准入的唯一入口**：语义门 + commit manifest 两道都要过（v6.111）.

    为什么要有这个函数：此前四个消费点各写各的——`video_ab_experiment` 调两道，
    而 `experiment_context` / 联系表 / prompt 基线工具只调 `verify_step01_commit_manifest`。
    manifest 只证明「三份产物的摘要与 revision 一致」，**不直接证明 quality/audit
    是 PASS**（报告文件若被单独改动，manifest 摘要校验未必覆盖到）。只调一道的
    工具会把不 eligible 的上游标成 `eligible`。

    与真实生成走**同一对检查**（`require_semantic_gate` + `verify_step01_commit_manifest`），
    避免「工具说可以、真跑被拒」的分叉。

    WP3 G4b（2026-12-10）：再加一道**跨集交接绑定**。本章若是消费前章交接生成的，
    `step01_commit.json` 冻结了当时的 `prior_handoff_revision`；前章重跑/离线重签后
    交接若已过期或未绑定正式稿，下游工具消费本章即基于过期祖先事实——必须 fail-closed
    而不是静默放行。首章/未消费交接的章节该检查为 None，保持既有行为。

    Returns:
        manifest dict（调用方常要 revision / blocking_count）。

    Raises:
        QualityGateError: 任一环节不通过。
    """
    ch = Path(chapter_dir)
    if script is None:
        import json as _json
        try:
            script = _json.loads((ch / "script_result.json").read_text(encoding="utf-8"))
        except Exception as exc:
            raise QualityGateError(f"{stage} 上游 script_result.json 读取失败: {exc}")
    require_semantic_gate(ch / "step01_quality.json", ch / "step01_audit.json",
                          script, stage=stage)
    manifest = verify_step01_commit_manifest(ch, script, stage=stage,
                                             expected_chapter=expected_chapter)
    require_prior_handoff_binding(ch, stage=stage)
    return manifest


def require_step03_product_quality(chapter_dir: Path, script: dict, *,
                                   stage: str = "step04") -> "dict | None":
    """A4（2026-12-04）：**消耗 Step03 音轨的下游**必须核 `step03_quality.json`.

    Step03 成品验收在 `signal_qc=critical`（全静音/不可解码/无音频流/零时长，
    以及 `TTS_SIGNAL_QC_ENFORCE=1` 升级的削波/首尾死寂）或必需音轨缺失时写
    `status=FAIL`。若下游（Step04 tts_mix 合并）不读它，坏音轨仍可静默混入成片。

    - 文件不存在（该章没跑过 Step03 / 非 TTS 模式）：返回 ``None``，保持旧行为；
    - 存在但 `status != PASS`（或 blocking）：抛 `QualityGateError`，fail-closed。

    与 `require_gate` 同口径（revision / status / blocking 全部核对），不另造判据。
    """
    path = Path(chapter_dir) / "step03_quality.json"
    if not path.is_file():
        return None
    return require_gate(path, script, stage=stage,
                        required_report_type="product_acceptance")


def require_gate(report_path: Path, script: dict, *, stage: str,
                 allow_blocking: bool = False,
                 required_report_type: str | None = None,
                 verify_outputs: bool = False,
                 output_indices: set[int] | None = None) -> dict:
    report = load_gate(report_path)
    if output_indices is not None:
        # 2026-11-01 S19-3：step02b 与 step02a 同为 product_acceptance，
        # 产物键都是 str(shot index)；按子集投影后同样要逐项核 SHA1。
        if stage not in ("step02a", "step02b") or \
                report.get("report_type") != "product_acceptance":
            raise QualityGateError("output subset is only supported for product acceptance")
        wanted = {str(int(i)) for i in output_indices}
        outputs = report.get("outputs") or {}
        if not wanted or not wanted.issubset(outputs):
            raise QualityGateError(f"{stage} report does not cover requested shots")
        # A structured per-shot issue map permits projecting a new report with unrelated failures.
        # A legacy BLOCK without this evidence must remain blocked.
        report = dict(report)
        issues = report.get("issues_by_shot")
        if isinstance(issues, dict) and wanted.issubset(issues):
            if any(not isinstance(issues[i], list) for i in wanted):
                raise QualityGateError(f"invalid {stage} per-shot issues")
            selected_issues = [item for i in wanted for item in issues[i]]
            report["blocking"] = bool(selected_issues)
            report["status"] = "BLOCK" if selected_issues else "PASS"
            report["admission_status"] = report["status"]
            report["admitted"] = report["status"] == "PASS"
            report["missing"] = selected_issues
        report["outputs"] = {i: outputs[i] for i in wanted}
        _evidence_key = "ff" if stage == "step02a" else "video"
        if any(not isinstance(outputs[i], dict) or not outputs[i].get(_evidence_key)
               for i in wanted):
            raise QualityGateError(
                f"{stage} subset lacks {_evidence_key} evidence")
    if (stage.startswith("step01") or str(report.get("source") or "").startswith("step01")
            or Path(report_path).name == "step01_quality.json"):
        _require_duration_band(report, stage)
    revision = _resolve_expected_revision(report, script, stage=stage, artifact_path=Path(report_path))
    report_revision = str(report.get("script_revision") or "").strip()
    if not report_revision or report_revision != revision:
        raise QualityGateError(
            f"{stage} quality gate is stale: report={report_revision or 'missing'} "
            f"current={revision}. Re-run the upstream stage."
        )
    if report.get("blocking") and not allow_blocking:
        raise QualityGateError(
            f"{stage} quality gate is blocking: "
            f"hard={report.get('hard_count')} visual={report.get('visual_risk_count')} "
            f"categories={report.get('blocking_categories')}"
        )
    report_status = str(report.get("status") or "").strip().upper()
    if report_status != "PASS":
        raise QualityGateError(
            f"{stage} quality gate has no explicit PASS status "
            f"(status={report_status or 'missing'}). Re-run the upstream stage."
        )
    report_rule = str(report.get("rule_version") or "").strip()
    if report_rule != QUALITY_RULE_VERSION:
        raise QualityGateError(
            f"{stage} quality gate rule_version mismatch: "
            f"report={report_rule or 'missing'} expected={QUALITY_RULE_VERSION}; re-run the upstream stage"
        )
    if required_report_type and report.get("report_type") != required_report_type:
        raise QualityGateError(
            f"{stage} quality gate report_type mismatch: "
            f"report={report.get('report_type') or 'missing'} expected={required_report_type}"
        )
    if stage == "step02a" and report.get("report_type") == "product_acceptance":
        _validate_step02a_qc_binding(
            report, script=script, verify_outputs=verify_outputs,
            output_indices=output_indices)
    if verify_outputs:
        _out_errors = verify_report_outputs(report)
        if _out_errors:
            raise QualityGateError(
                f"{stage} product outputs failed verification: " + "; ".join(_out_errors[:5])
            )
    return report


def _validate_step02a_qc_binding(
    report: dict,
    *,
    script: dict | None = None,
    verify_outputs: bool = False,
    output_indices: set[int] | None = None,
) -> None:
    """Enforce S05/F1 triple-tuple bound QC admission on Step02a acceptance reports."""
    if report.get("schema_version") != "step02a.product_acceptance/2":
        raise QualityGateError(
            "step02a quality gate is legacy/unbound (missing schema_version="
            "'step02a.product_acceptance/2'); re-run step02a acceptance."
        )
    # P0-3：同一报告内 status/admission_status/admitted 必须语义一致。
    _gate_status = str(report.get("status") or "").strip().upper()
    _adm_status = str(report.get("admission_status") or "").strip().upper()
    _admitted = report.get("admitted")
    if _gate_status == "PASS" and (_adm_status == "BLOCK" or _admitted is False):
        raise QualityGateError(
            "step02a status/admission_status/admitted inconsistent: "
            f"status={_gate_status} admission_status={_adm_status or 'missing'} "
            f"admitted={_admitted!r}")
    if _gate_status and _gate_status != "PASS" and (
            _adm_status == "PASS" or _admitted is True):
        raise QualityGateError(
            "step02a status/admission_status/admitted inconsistent: "
            f"status={_gate_status} admission_status={_adm_status or 'missing'} "
            f"admitted={_admitted!r}")
    continuity = report.get("visual_continuity")
    if isinstance(continuity, dict):
        if str(continuity.get("status") or "").strip().upper() == "BLOCK":
            raise QualityGateError("step02a visual_continuity BLOCK; resolve the blocked frame pairs")
        from step02a_frame_gen.continuity_acceptance import (
            SCHEMA as continuity_schema,
            continuity_admission_problems,
        )

        if continuity.get("schema") != continuity_schema:
            raise QualityGateError("step02a visual_continuity evidence version changed; re-run pair acceptance")
        # P0-3：局部 output_indices 准入必须按目标镜头关联集合复核连续性，
        # 不得把缺失/待复核的硬条件 BLOCK 投影成 PASS。
        _scope = report.get("scope") or {}
        _scope_shots = {str(x) for x in (_scope.get("shots") or [])}
        _all_shots: set[str] = set()
        if isinstance(script, dict):
            _all_shots = {
                str(s.get("index", i)) for i, s in enumerate(script.get("shots") or [], 1)
                if isinstance(s, dict)
            }
        _report_is_full = (
            bool(_scope_shots) and _scope_shots == _all_shots
            if (_scope_shots and _all_shots) else output_indices is None
        )
        _signed_full = bool(
            isinstance(script, dict) and script.get("script_revision")
            and _report_is_full
        )
        _continuity_problems = continuity_admission_problems(
            continuity, script=script, only_indices=output_indices,
            signed_full=_signed_full, required_pair_ids=set())
        if _continuity_problems:
            raise QualityGateError(
                "step02a visual_continuity blocking: "
                + "; ".join(_continuity_problems[:5]))
    outputs = report.get("outputs") or {}
    scope = report.get("scope") or {}
    if scope.get("partial_frames") is True:
        raise QualityGateError(
            "step02a 局部帧验收（仅覆盖 %s，策略 %s 要求 %s）禁止直接放行；"
            "请补齐帧后执行零调用全帧验收（--verify-only）"
            % ((scope.get("requirements") or {}).get("frames"), scope.get("media_policy"),
               scope.get("required_frames")))
    from shared.video_media_plan import (
        active_media_policy,
        required_frames as _policy_frames,
        selected_frame_roles_for_admission as _selected_admission_roles,
    )
    _policy = str(scope.get("media_policy") or report.get("media_policy") or active_media_policy())
    _policies = scope.get("policies") if isinstance(scope.get("policies"), dict) else {}
    reqs = scope.get("requirements") or {}
    is_per_shot_req = any(str(k).lstrip("-").isdigit() for k in reqs) if isinstance(reqs, dict) else False

    from shared.image_qc import build_qc_frame_meta, qc_state

    needed_frames_by_shot: dict[str, set[str]] = {}
    units_by_id: dict[str, dict] = {}
    characters: list = []
    from shared.frame_world_projection import build_step02a_spatial_context as _bsc
    spatial_context = _bsc(script) if isinstance(script, dict) else None
    if isinstance(script, dict):
        characters = list(script.get("characters") or [])
        if isinstance(script.get("hook"), dict):
            units_by_id[str(script["hook"].get("index", 0))] = script["hook"]
        for u in (script.get("shots") or []):
            if isinstance(u, dict) and u.get("index") is not None:
                units_by_id[str(u["index"])] = u

    for shot_id, row in outputs.items():
        if not isinstance(row, dict):
            raise QualityGateError(f"step02a invalid output entry for shot {shot_id}")
        qc_states = row.get("qc_states")
        if not isinstance(qc_states, dict):
            raise QualityGateError(f"step02a shot {shot_id} missing qc_states binding")
        shot_req = reqs.get(str(shot_id), {}) if is_per_shot_req else (reqs if isinstance(reqs, dict) else {})
        # 覆盖判据 = 策略要求的帧 ∪ 报告声明的帧 ∪ 最终被选中的素材帧：
        # 报告把需求收窄也不能少验策略要求或实际被选中的参考帧（P0-4：reference
        # 无关键帧时回退首尾帧，尾帧也在最终素材集合内）。
        _declared = set(shot_req.get("frames") or (["ff"] if row.get("ff") else []))
        # 逐镜策略优先（报告可带 scope.policies：混合策略子集）；否则用报告的单一策略。
        _shot_policy = str(_policies.get(str(shot_id)) or _policy)
        _policy_need = set(_policy_frames(_shot_policy)) & {"ff", "lf"}
        _row_kfs = row.get("keyframes") if isinstance(row.get("keyframes"), dict) else {}
        _selected_roles = set(_selected_admission_roles(
            _shot_policy,
            has_ff=bool(row.get("ff")) or "ff" in qc_states,
            has_lf=bool(row.get("lf")) or "lf" in qc_states,
            has_keyframes=bool(_row_kfs),
        )) & {"ff", "lf"}
        needed_frames = [fk for fk in ("ff", "lf")
                         if fk in (_declared | _policy_need | _selected_roles)]
        needed_frames_by_shot[str(shot_id)] = set(needed_frames)
        from shared.image_qc_parts.qc_policy import publish_admits_status
        shot_obj = units_by_id.get(str(shot_id))
        for fk in needed_frames:
            if fk not in ("ff", "lf"):
                continue
            slot_qc = qc_states.get(fk)
            if not isinstance(slot_qc, dict) or not publish_admits_status(slot_qc.get("status")):
                st_str = (slot_qc or {}).get("status", "missing") if isinstance(slot_qc, dict) else "missing"
                raise QualityGateError(
                    f"step02a shot {shot_id} {fk} QC not passed (status={st_str})"
                )
            if verify_outputs:
                file_info = row.get(fk)
                fpath = Path(str((file_info or {}).get("path") or "")) if isinstance(file_info, dict) else None
                if not fpath or not fpath.is_file():
                    raise QualityGateError(f"step02a shot {shot_id} {fk} output missing: {fpath}")
                long_kind = "first_frame" if fk == "ff" else "last_frame"
                expected_frame = (
                    build_qc_frame_meta(shot_obj, long_kind, characters, frame_path=fpath,
                                                    spatial_context=spatial_context)
                    if isinstance(shot_obj, dict) else slot_qc.get("frame")
                )
                disk_qc = qc_state(
                    fpath, expected_frame=expected_frame, require_request_snapshot=True,
                )
                if not publish_admits_status(disk_qc.get("status")):
                    raise QualityGateError(
                        f"step02a shot {shot_id} {fk} on-disk QC stale/rejected/incomplete "
                        f"(status={disk_qc.get('status')}, reason={disk_qc.get('reason')})"
                    )
        kf_required = (bool(shot_req.get("keyframes"))
                       or (not is_per_shot_req and bool(scope.get("keyframes_required")))
                       or _shot_policy.strip().lower() == "reference")
        if kf_required:
            expected_kfs = {f"keyframe_{i}.png" for i, item in enumerate(
                (shot_obj or {}).get("keyframes") or [])
                if isinstance(item, dict) and str(item.get("desc") or "").strip()}
            files = row.get("keyframes")
            kf_qcs = qc_states.get("keyframes")
            if expected_kfs:
                present = set(files) if isinstance(files, dict) else set()
                missing_kfs = sorted(expected_kfs - present)
                if missing_kfs:
                    raise QualityGateError(
                        f"step02a shot {shot_id} required keyframes missing: {', '.join(missing_kfs)}")
            elif shot_obj is None and not files:
                raise QualityGateError(f"step02a shot {shot_id} required keyframes not bound")
            if files is not None and not isinstance(files, dict):
                raise QualityGateError(f"step02a shot {shot_id} invalid keyframes map")
            kf_qcs = kf_qcs if isinstance(kf_qcs, dict) else {}
            for kname, kinfo in (files or {}).items():
                k_qc = kf_qcs.get(kname)
                if not isinstance(k_qc, dict) or not publish_admits_status(k_qc.get("status")):
                    raise QualityGateError(
                        f"step02a shot {shot_id} {kname} QC not passed"
                    )
                if verify_outputs:
                    kf_path = Path(str((kinfo or {}).get("path") or "")) if isinstance(kinfo, dict) else None
                    if not kf_path or not kf_path.is_file():
                        raise QualityGateError(f"step02a shot {shot_id} {kname} missing")
                    if kf_path.name != kname:
                        raise QualityGateError(
                            f"step02a shot {shot_id} {kname} path does not match frame slot")
                    try:
                        kf_i = int(kf_path.stem.split("_")[1])
                    except (IndexError, ValueError):
                        kf_i = None
                    expected_frame = (
                        build_qc_frame_meta(shot_obj, "keyframe", characters, kf_index=kf_i, frame_path=kf_path,
                                                       spatial_context=spatial_context)
                        if isinstance(shot_obj, dict) else k_qc.get("frame")
                    )
                    disk_qc = qc_state(
                        kf_path, expected_frame=expected_frame, require_request_snapshot=True,
                    )
                    if not publish_admits_status(disk_qc.get("status")):
                        raise QualityGateError(
                            f"step02a shot {shot_id} {kname} on-disk QC {disk_qc.get('status')} "
                            f"({disk_qc.get('reason')})"
                        )
    # P0-3（QC-R4）：按实际媒体策略/镜头范围/分镜合同重算必检帧对，核验遗漏、
    # 重复、帧身份与证据绑定；缺失或空 visual_continuity 不再放行。
    if isinstance(script, dict):
        from step02a_frame_gen.continuity_acceptance import continuity_binding_problems
        _binding_problems = continuity_binding_problems(
            report, script=script, output_indices=output_indices,
            required_frames_by_shot=needed_frames_by_shot,
        )
        if _binding_problems:
            raise QualityGateError(
                "step02a visual_continuity binding failed: "
                + "; ".join(_binding_problems[:5])
            )


_IDENTITY_REFRESH_ALLOWED = {"book_name", "chapter_index", "script_revision"}


def build_identity_refresh(before_script: dict, after_script: dict, *,
                           source_audit: dict, source_commit: dict,
                           scope: dict, novel_text: str = "") -> dict:
    """构造**只包含身份补全**的刷新记录；任何镜头/声音/计划变化都拒收.

    它不重新执行审计，只证明：before -> after 仅补 `book_name` / `chapter_index`
    及派生 `script_revision`，其余内容完全一致；来源审计与提交记录本身有效。
    调用方不得把返回值描述成“对新 revision 重新审计过”。
    """
    if not isinstance(before_script, dict) or not isinstance(after_script, dict):
        raise QualityGateError("identity refresh 需要两份脚本对象")
    before = json.loads(json.dumps(before_script, ensure_ascii=False))
    after = json.loads(json.dumps(after_script, ensure_ascii=False))
    scope_book = str((scope or {}).get("book_name") or "").strip()
    raw_scope_chapter = (scope or {}).get("chapter")
    if isinstance(raw_scope_chapter, bool) or not isinstance(raw_scope_chapter, int):
        raise QualityGateError("identity refresh 的 scope.chapter 必须是整数")
    scope_chapter = raw_scope_chapter
    if not scope_book or scope_chapter < 1:
        raise QualityGateError("identity refresh 的 scope 不完整")

    # 只允许**补缺失**，不能把已有身份改成另一个值。
    before_book = before.get("book_name")
    before_chapter = before.get("chapter_index")
    missing_book = before_book is None or (isinstance(before_book, str) and not before_book.strip())
    missing_chapter = before_chapter is None or before_chapter == ""
    if not missing_book and not missing_chapter:
        raise QualityGateError("identity refresh 只允许补全缺失身份，不能改换已有身份")
    if not missing_book:
        if not isinstance(before_book, str) or before_book.strip() != scope_book:
            raise QualityGateError("identity refresh 的已有 book_name 与 scope 不一致")
    if not missing_chapter:
        if isinstance(before_chapter, bool) or not isinstance(before_chapter, int) \
                or before_chapter != scope_chapter:
            raise QualityGateError("identity refresh 的已有 chapter_index 与 scope 不一致")

    differences = []
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            if key not in _IDENTITY_REFRESH_ALLOWED:
                raise QualityGateError(
                    f"identity refresh 只允许身份字段变化，发现 {key} 变化")
            differences.append(key)
    if not differences:
        raise QualityGateError("identity refresh 没有任何身份字段变化")
    if not missing_book and after.get("book_name") != before_book:
        raise QualityGateError("identity refresh 不能改换已有 book_name")
    if not missing_chapter and after.get("chapter_index") != before_chapter:
        raise QualityGateError("identity refresh 不能改换已有 chapter_index")
    if str(after.get("book_name") or "").strip() != scope_book:
        raise QualityGateError("identity refresh 后的 book_name 与 scope 不一致")
    after_chapter = after.get("chapter_index")
    if isinstance(after_chapter, bool) or not isinstance(after_chapter, int) \
            or after_chapter != scope_chapter:
        raise QualityGateError("identity refresh 后的 chapter_index 与 scope 不一致")

    audit_status = str((source_audit or {}).get("status") or "").lower()
    if audit_status not in {"ok", "pass", "passed"}:
        raise QualityGateError("来源审计不是通过状态，不能做身份刷新")
    commit_status = str((source_commit or {}).get("status") or "").upper()
    if commit_status != "COMMITTED":
        raise QualityGateError("来源提交不是 COMMITTED，不能做身份刷新")

    # **重算**两稿 revision；不信任稿件自带的 script_revision。
    before_rev = compute_script_revision(before)
    after_rev = compute_script_revision(after)
    audit_rev = str((source_audit or {}).get("input_revision")
                    or (source_audit or {}).get("script_revision")
                    or (source_audit or {}).get("revision") or "")
    commit_rev = str((source_commit or {}).get("script_revision") or "")
    if audit_rev != before_rev:
        raise QualityGateError(
            f"来源审计不绑定旧稿：audit={audit_rev or 'missing'} before={before_rev}")
    if commit_rev != before_rev:
        raise QualityGateError(
            f"来源提交不绑定旧稿：commit={commit_rev or 'missing'} before={before_rev}")

    return {
        "schema": "step01.identity_refresh.v1",
        "identity_only": True,
        "scope": {"book_name": scope_book, "chapter": scope_chapter},
        "before": {"script_revision": before_rev,
                    "sha256": hashlib.sha256(json.dumps(before, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()},
        "after": {"script_revision": after_rev,
                   "sha256": hashlib.sha256(json.dumps(after, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()},
        "changed_fields": differences,
        "audit": {"status": audit_status, "reused": True, "input_revision": audit_rev,
                   "note": "身份补全后复用来源审计，未对新 revision 重新执行审计"},
        "commit": {"status": commit_status, "reused": True, "script_revision": commit_rev},
        "novel_text_digest": hashlib.sha256(
            str(novel_text or "").replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")).hexdigest(),
    }


__all__ = [
    "STEP01_ARTIFACT_FILES",
    "STEP01_COMMIT_FILENAME",
    "build_step01_commit_manifest",
    "collect_kf_gated_issues",
    "sha1_file",
    "verify_step01_commit_manifest",
    "write_step01_commit_manifest",
    "semantic_payload",
    "semantic_payload_digest",
    "shot_semantic_digest",
    "diff_semantic_payload",
    "diff_semantic_structure",
    "semantic_payload_json",
    "payload_diff",
    "per_shot_revisions",
    "changed_shot_keys",
    "QualityGateError",
    "SCRIPT_REVISION_VERSION",
    "KNOWN_REVISION_VERSIONS",
    "script_revision_for_version",
    "contract_identity",
    "contract_fingerprint",
    "shot_contract_identity",
    "script_revision_aliases",
    "compute_script_revision",
    "ensure_script_revision",
    "attach_gate_metadata",
    "load_gate",
    "require_gate",
    "require_semantic_gate",
    "verify_report_outputs",
    "build_identity_refresh",
]

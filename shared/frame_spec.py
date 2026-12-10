"""v6.57+ per-frame spec accessor（事实源唯一化第一步）.

LLM 输出 frame_layouts（ff/lf/kfs 三桶，per-frame 出镜表）作为 QC + prompt 组装
的事实源，替代散在 char_layout / 散文 desc / 组装期注入锚块三源的旧范式。

下游（validation/constraints/vimax_bridge/image_qc）在 M2/M3 切到 accessor。
M1 阶段：accessor 提供双路径，derive_char_layout 给老读者临时兼容，
不直接修改 shot['char_layout']（避免数据回写副作用）。

设计原则：
- **唯一读取入口** — 所有读 frame_layouts 的代码都走 get_frame_spec，别处再读
  shot['frame_layouts'] 一律视为违规（M4 删残留）
- **降级而非报错** — 老章只有 char_layout，按「全镜出镜表」派生 spec，on_screen
  保守填 True（旧数据无此信息，宁可误报在场也不漏掉）
- **kfs 长度不匹配留痕** — 越界返回 [] 并 warn（M2 由 Constraint 升级为违例）
"""
from __future__ import annotations

import logging
from typing import Optional

_log = logging.getLogger(__name__)

# char_layout 派生时填的占位字段（保持旧 reader 不崩）
_FALLBACK_SURFACE = "未指定"
_FALLBACK_FACING = ""


def is_on_screen(entry: dict, default: bool = True) -> bool:
    """spec 条目是否在场（on_screen 缺省判定，单一事实源）.

    缺省 True（保守估计在场）——与本站「缺失字段 on_screen=True」的降级原则
    一致（frame_spec_repair 也把缺失补 True）。**所有读 on_screen 的代码必须
    走本函数**：历史上 vimax_bridge._frame_spec_roster 用 `get("on_screen", True)`
    而 QC/spec_on_screen_names 用 falsy 判定，同一缺省字段一侧「在场」一侧
    「不在场」→ 参考图拼了肖像、QC 期望人数却不算，触发删帧死循环（09-13 审查）。
    """
    if not isinstance(entry, dict):
        return False
    return bool(entry.get("on_screen", default))


_FRAME_BUCKET_MAP = {
    "first_frame": "ff",
    "ff": "ff",
    "last_frame": "lf",
    "lf": "lf",
    "keyframe": "kfs",
    "kf": "kfs",
}


def _normalize_frame_bucket(frame_kind: str) -> Optional[str]:
    """Map caller frame_kind strings to canonical frame_layouts buckets."""
    return _FRAME_BUCKET_MAP.get(str(frame_kind or "").strip())


def _validate_spec_entries(raw: list, source: str) -> tuple[list[dict], list[dict]]:
    """Validate raw spec items and collect structured contract issues."""
    entries: list[dict] = []
    issues: list[dict] = []
    seen_names: dict[str, list[tuple[int, bool]]] = {}
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            issues.append({
                "code": "invalid_spec_entry_type",
                "source": source,
                "index": idx,
                "actual_type": type(item).__name__,
            })
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            issues.append({
                "code": "blank_entity_name",
                "source": source,
                "index": idx,
            })
            entries.append(item)
            continue
        if ("on_screen" in item and item["on_screen"] is not None
                and not isinstance(item["on_screen"], bool)):
            issues.append({
                "code": "invalid_on_screen_type",
                "source": source,
                "index": idx,
                "name": name,
                "actual_type": type(item["on_screen"]).__name__,
            })
        if ("states" in item and item["states"] is not None
                and not isinstance(item["states"], list)):
            issues.append({
                "code": "invalid_states_type",
                "source": source,
                "index": idx,
                "name": name,
                "actual_type": type(item["states"]).__name__,
            })
        seen_names.setdefault(name, []).append((idx, is_on_screen(item)))
        entries.append(item)
    for name, occs in seen_names.items():
        if len(occs) > 1:
            on_vals = {occ[1] for occ in occs}
            code = "conflicting_entity_on_screen" if len(on_vals) > 1 else "duplicate_entity_name"
            issues.append({
                "code": code,
                "source": source,
                "name": name,
                "indices": [occ[0] for occ in occs],
            })
    return entries, issues


def inspect_frame_spec(
    shot: dict,
    frame_kind: str,
    kf_index: Optional[int] = None,
) -> dict:
    """Inspect a frame's contract source, status, entries, and structural issues.

    Distinguishes:
    - source="frame_layouts", status="valid", all on_screen=False -> explicit empty frame
    - status="missing" -> missing frame_layouts/char_layout or empty [] list
    - status="invalid" -> malformed container/entries, out-of-range kf_index,
      blank/duplicate/conflicting entity names, or wrong field types.
    """
    bucket = _normalize_frame_bucket(frame_kind)
    if bucket is None:
        return {
            "source": "missing",
            "status": "invalid",
            "entries": [],
            "issues": [{"code": "unknown_frame_kind", "frame_kind": frame_kind}],
        }
    if not isinstance(shot, dict):
        return {
            "source": "missing",
            "status": "invalid",
            "entries": [],
            "issues": [{"code": "invalid_shot_type", "actual_type": type(shot).__name__}],
        }
    if "frame_layouts" in shot and shot.get("frame_layouts") is not None:
        fl = shot.get("frame_layouts")
        if not isinstance(fl, dict):
            return {
                "source": "frame_layouts",
                "status": "invalid",
                "entries": [],
                "issues": [{"code": "invalid_frame_layouts_type", "actual_type": type(fl).__name__}],
            }
        if bucket == "kfs":
            if "kfs" not in fl or fl.get("kfs") is None:
                return {
                    "source": "missing",
                    "status": "missing",
                    "entries": [],
                    "issues": [{"code": "missing_frame_spec", "bucket": "kfs", "kf_index": kf_index}],
                }
            kfs = fl.get("kfs")
            if not isinstance(kfs, list):
                return {
                    "source": "frame_layouts",
                    "status": "invalid",
                    "entries": [],
                    "issues": [{"code": "invalid_kfs_type", "actual_type": type(kfs).__name__}],
                }
            if not kfs:
                return {
                    "source": "frame_layouts",
                    "status": "missing",
                    "entries": [],
                    "issues": [{"code": "empty_kfs_bucket", "kf_index": kf_index}],
                }
            if (kf_index is None or isinstance(kf_index, bool)
                    or not isinstance(kf_index, int) or kf_index < 0 or kf_index >= len(kfs)):
                return {
                    "source": "frame_layouts",
                    "status": "invalid",
                    "entries": [],
                    "issues": [{
                        "code": "kf_index_out_of_range",
                        "kf_index": kf_index,
                        "kfs_len": len(kfs),
                    }],
                }
            raw = kfs[kf_index]
            if raw is None:
                return {
                    "source": "missing",
                    "status": "missing",
                    "entries": [],
                    "issues": [{"code": "missing_frame_spec", "bucket": "kfs", "kf_index": kf_index}],
                }
        else:
            if bucket not in fl or fl.get(bucket) is None:
                return {
                    "source": "missing",
                    "status": "missing",
                    "entries": [],
                    "issues": [{"code": "missing_frame_spec", "bucket": bucket}],
                }
            raw = fl.get(bucket)
        if not isinstance(raw, list):
            return {
                "source": "frame_layouts",
                "status": "invalid",
                "entries": [],
                "issues": [{
                    "code": "invalid_spec_list_type",
                    "bucket": bucket,
                    "kf_index": kf_index,
                    "actual_type": type(raw).__name__,
                }],
            }
        if not raw:
            return {
                "source": "frame_layouts",
                "status": "missing",
                "entries": [],
                "issues": [{"code": "empty_frame_spec", "bucket": bucket, "kf_index": kf_index}],
            }
        entries, issues = _validate_spec_entries(raw, source="frame_layouts")
        return {
            "source": "frame_layouts",
            "status": "invalid" if issues else "valid",
            "entries": entries,
            "issues": issues,
        }

    cl = shot.get("char_layout")
    if "char_layout" not in shot or cl is None or cl == []:
        return {
            "source": "missing",
            "status": "missing",
            "entries": [],
            "issues": [{"code": "missing_frame_spec"}],
        }
    if not isinstance(cl, list):
        return {
            "source": "char_layout",
            "status": "invalid",
            "entries": [],
            "issues": [{"code": "invalid_char_layout_type", "actual_type": type(cl).__name__}],
        }
    derived = _legacy_spec_from_char_layout(shot)
    entries, issues = _validate_spec_entries(derived, source="char_layout")
    return {
        "source": "char_layout",
        "status": "invalid" if issues else "valid",
        "entries": entries,
        "issues": issues,
    }


def get_frame_spec(shot: dict, frame_kind: str,
                   kf_index: Optional[int] = None) -> list[dict]:
    """Compatibility reader; strict consumers inspect provenance and issues."""
    record = inspect_frame_spec(shot, frame_kind, kf_index)
    if record["status"] == "invalid":
        _log.warning("invalid frame spec: %s", record["issues"])
        return []
    return record["entries"]


def _legacy_spec_from_char_layout(shot: dict) -> list[dict]:
    """旧章节只有 char_layout，按全镜出镜表派生 spec 兜底."""
    cl = shot.get("char_layout") or []
    if not cl:
        return []
    return [
        {
            "name": item.get("name", ""),
            "on_screen": True,  # 旧数据无此信息，保守
            "position": item.get("position", "画中"),
            "pose": "",
            "gaze_target": "无",
            "props": [],
        }
        for item in cl
        if isinstance(item, dict)
    ]


# ---------------------------------------------------------------------------
# gaze 状态豁免（09-13 hook ff 视线矛盾根因）
#
# schema 强制 spec 每角色必填 gaze_target，LLM 对「双目紧闭/昏迷」角色也只能
# 编一个视线目标 → QC 拿编出来的锚点问 VLM 必判 no → 删帧重抽 3 次耗尽
# （hook ff 杨旭双目紧闭 vs 「视线看向画右刺客」实测）。「无视线」是合法状态
# （gaze_target='无'本就豁免出题），此处提供状态判定，供 QC 出题跳过与
# step01 校验共用（单一事实源）。
# ---------------------------------------------------------------------------

GAZE_BLOCKED_STATES = (
    "双目紧闭", "双眼紧闭", "紧闭双眼", "紧闭", "闭眼", "闭目",
    "昏迷", "不省人事", "失去意识", "昏死", "晕厥",
)


def _find_all(text: str, sub: str) -> list[int]:
    out, p = [], text.find(sub)
    while p >= 0:
        out.append(p)
        p = text.find(sub, p + 1)
    return out


def gaze_blocked_names(frame_text: str, names: list) -> set:
    """帧文本中处于无视线状态的角色集合（最近名归属法）.

    每个状态词归属**离它最近的角色名**（前后 ≤16 字）——对称窗口会把旁边
    的健康角色一起误豁免（实测：「杨旭…双目紧闭…听香跪坐中舱」±12 窗口
    把听香也盖住；最近名归属下只有杨旭被豁免）。
    两个归属细节（实测校准）：
      1. 状态词区间先合并重叠——「双目紧闭」含子串「紧闭」，短词锚点右移
         会把状态错归给后一个角色；
      2. 等距时优先取状态词**之前**的名字（中文「主体…状态」语序，状态的
         主语在前）。
    """
    blocked: set = set()
    text = frame_text or ""
    cand = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not text or not cand:
        return blocked
    spans: list[tuple[int, int]] = []
    for w in GAZE_BLOCKED_STATES:
        for p in _find_all(text, w):
            spans.append((p, p + len(w)))
    spans.sort()
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    for a, b in merged:
        best, best_d, best_before = None, 17, False
        for n in cand:
            for q in _find_all(text, n):
                if q + len(n) <= a:            # 名在状态词前
                    d, before = a - (q + len(n)), True
                elif q >= b:                   # 名在状态词后
                    d, before = q - b, False
                else:                           # 名与状态词重叠（罕见）
                    d, before = 0, True
                if d < best_d or (d == best_d and before and not best_before):
                    best, best_d, best_before = n, d, before
        if best is not None:
            blocked.add(best)
    return blocked


def gaze_blocked_for(name: str, spec_entry: dict | None = None,
                     frame_text: str = "", names: list | None = None) -> bool:
    """角色在本帧是否处于「无视线」状态（双目紧闭/昏迷等）.

    判定两路（任一命中即豁免）：
      1. spec 条目自身的 pose/position 含状态词；
      2. 帧描述文本：names 提供时走最近名归属（gaze_blocked_names，精确）；
         未提供时退回 ±12 字窗口共现（粗粒度，兼容旧调用）。
    """
    if not name:
        return False
    if spec_entry:
        own = " ".join(str(spec_entry.get(k) or "") for k in ("pose", "position"))
        if any(w in own for w in GAZE_BLOCKED_STATES):
            return True
    text = frame_text or ""
    if not text:
        return False
    if names is not None:
        return name in gaze_blocked_names(text, names)
    for w in GAZE_BLOCKED_STATES:
        p = text.find(w)
        while p >= 0:
            if name in text[max(0, p - 12):p + len(w) + 12]:
                return True
            p = text.find(w, p + 1)
    return False


def derive_char_layout(shot: dict) -> list[dict]:
    """frame_layouts.ff → 旧 char_layout 视图（供未迁移读者临时使用，M4 删除）.

    字段映射：
      - name → name
      - position → position
      - pose → facing（兼容旧 reader；pose 是描述性状态，facing 也是描述性空间关系）
      - on_screen=False → 跳过（不出场就不写进 char_layout）
      - role: 旧 reader 关心主/次 → 第 1 个 on_screen 角色 role='主'，其余 '次'
      - surface: 新 spec 无此字段，填空串（v6.62 起不再填 _FALLBACK_SURFACE
        占位符——"未指定" 是 truthy，曾被 surface 注入当真数据拼进锚定块）

    旧章（无 frame_layouts）→ 原样返回 char_layout。
    """
    fl = shot.get("frame_layouts")
    if not isinstance(fl, dict):
        # 已是 char_layout（无 frame_layouts）→ 原样返回
        return [item for item in (shot.get("char_layout") or []) if isinstance(item, dict)]
    ff = fl.get("ff") or []
    on_screen_items = [s for s in ff if is_on_screen(s)]
    if not on_screen_items:
        return []
    out: list[dict] = []
    for i, item in enumerate(on_screen_items):
        out.append({
            "name": item.get("name", ""),
            "position": item.get("position", "画中"),
            "facing": item.get("pose", _FALLBACK_FACING),
            "role": "主" if i == 0 else "次",
            # v6.62（09-06）：surface 填空串而非 _FALLBACK_SURFACE——"未指定"
            # 是 truthy 占位符，曾被 vimax_bridge surface 注入当真数据拼进
            # 锚定块（13/13 镜「在未指定上」垃圾文本实测）。检查器对空串
            # 同样报「缺 surface」，占位符失去存在价值。
            "surface": "",
        })
    return out


def spec_on_screen_names(shot: dict, frame_kind: str, kf_index: Optional[int] = None) -> list[str]:
    """当帧在场角色名列表（on_screen=True 的 name）.

    替代 `_expected_persons` 的散文解析路径——人数 = spec on_screen 计数，
    互斥不可能（M3 QC 切到本函数）。
    """
    spec = get_frame_spec(shot, frame_kind, kf_index)
    return [
        s.get("name", "")
        for s in spec
        if is_on_screen(s) and s.get("name")
    ]


def spec_threat_visible(
    shot: dict,
    threat_keywords: tuple,
    frame_kind: str,
    kf_index: Optional[int] = None,
) -> bool:
    """当帧威胁源是否在场（spec on_screen 判定，替代 _threat_visible_in 窗口匹配）.

    threat_keywords: 威胁源关键词元组（如 ("刺客", "神秘人", ...)）。
    返回 True 当且仅当 spec 里有 on_screen=True 且 name 匹配任一关键词。
    """
    spec = get_frame_spec(shot, frame_kind, kf_index)
    for s in spec:
        if not is_on_screen(s):
            continue
        name = s.get("name", "")
        if any(kw in name for kw in threat_keywords):
            return True
    return False


def spec_roster_or_none(shot: dict, frame_kind: str,
                        kf_index: Optional[int] = None) -> Optional[set[str]]:
    """None means missing/legacy; an empty set means explicitly off-screen."""
    record = inspect_frame_spec(shot, frame_kind, kf_index)
    if record["status"] == "invalid":
        raise ValueError(str(record["issues"]))
    if record["status"] != "valid" or record["source"] != "frame_layouts":
        return None
    return {e['name'].strip() for e in record['entries'] if is_on_screen(e)}


# 【角色锚定】注入块标记（生成端：shared/vimax_bridge.py _extract_char_layout；
# validation post_fix / frame_spec_repair 坏块自救以该标记识别块边界）
CHAR_ANCHOR_BLOCK_MARKER = "【角色锚定】"


def strip_polluted_char_anchor_block(desc: str) -> str:
    """剥掉被「未指定」占位符污染的【角色锚定】坏块，保留块前正文（历史坏数据自救）.

    09-05/06 存盘 kf desc 的锚块内含 `_FALLBACK_SURFACE="未指定"` 占位符
    （root-fix：vimax_bridge surface 空值守卫 + derive_char_layout 改填空串）。
    块存在但未污染（无「未指定」）或块不存在时**原样返回**——调用方以
    「返回值 != 入参」判定是否发生过剥离；剥掉的坏块由下游锚定注入
    （validation post_fix / step02a / vimax_bridge 组装）用干净 surface 重建。

    实现单源：validation.py post_fix 与 constraints/frame_spec_repair.py 共用本函数。
    """
    if not desc:
        return desc
    if CHAR_ANCHOR_BLOCK_MARKER not in desc or "未指定" not in desc:
        return desc
    return desc.split(CHAR_ANCHOR_BLOCK_MARKER, 1)[0].rstrip("。！？，,;；")




# ---------------------------------------------------------------------------
# 景别（SC1–SC3）：显式 shot_scale、向后兼容解析、实体相容校验、9:16 构图模板
# ---------------------------------------------------------------------------
# 历史脚本没有 shot_scale 字段：解析只读 prompt / visual_desc 头部的 [景别] 标签，
# 都没有时默认 medium。解析结果用于校验、QC 豁免与构图模板注入；**模板注入对
# 显式字段与帧头标签是同一套规则**（WP2b 2026-12-10：旧 [中景] 稿与显式
# shot_scale 不得出现两套载具构图判断）。没有任何景别证据（无字段、无标签）的
# 镜头虽然解析为默认 medium，但不注入模板——默认值不是镜头事实，注入会让
# 无标签历史稿的提示词变更、帧哈希失效（全章重出图）。

SHOT_SCALES = ("wide", "medium_long", "medium", "close_up", "extreme_close_up")

#: 帧头 [景别] 标签 → 枚举（只认完整标签，「大特写」不会被「特写」截断）
SHOT_SCALE_LABELS = {
    "远景": "wide", "全景": "wide", "大远景": "wide",
    "中远景": "medium_long",
    "中景": "medium", "中近景": "medium", "近景": "medium",
    "特写": "close_up",
    "大特写": "extreme_close_up",
}

#: 大尺度实体/全身/完整空间词：特写镜头命中即冲突（SC2 阻断）
SCALE_ENTITY_WORDS = ("船", "舟", "马", "车", "全身", "仰卧", "躺", "奔跑",
                      "大厅", "院落", "河面", "岸线", "街道")
#: 仅微表情词（远景镜里只有这些而无环境主体时给 warning）
SCALE_MICRO_WORDS = ("眼神微动", "瞳孔", "嘴角微扬", "睫毛")

#: SC3：9:16 竖屏构图锚点（显式字段与帧头 [景别] 标签同源注入）
#: 构图/承载共用一套规则（WP2b 2026-12-10）：
#:   - 载具沿长轴自然出画：中景/中远景只拍局部，不为塞入全轮廓而缩小载具或人物；
#:   - 「人与载具完整入画」只属于 wide（确实要交代整船整车时才用远景并拉小人物）；
#:   - 脚有支撑由承载关系/脚部落点表达，与「全入画」解耦（不把整体入画当支撑前提）；
#:   - 载具句用条件措辞（若本帧含…），无载具的室内中景不因此断言载具存在。
SHOT_SCALE_9x16_TEMPLATES = {
    # 只给占比与景别幅度；不写画幅比例（以实际生成请求为准），也不无条件要求载具入画：
    # 「若输入含载具或建筑」才适用，不增加输入没有的物体。
    "wide": "【构图·远景/全景】只有远景才交代整船整车：若人物入画，约占画幅高度20%–30%；"
            "若输入含载具或建筑，完整入画、不裁切"
            "（拉车马匹的马头与马身、车篷/车厢、船体与船桨等任何部位不得被画框边缘切断）；"
            "大远景下载具整体占画幅高度不超过约25%，保留道路/水面纵深；"
            "主体偏画面下部，保留大面积环境；脚有支撑仍以承载关系与脚部落点为准。",
    "medium_long": "【构图·中远景】人物占画幅高度约35%–45%，保留周边环境；"
                   "若本帧含船/车等载具：拍载具可见局部与人物关系，船体/车身沿长轴自然出画，"
                   "不得为塞入全轮廓而缩小载具或人物，载具整体入画留给远景。",
    "medium": "【构图·中景】腰部以上占画幅约50%–60%，清晰交代手持道具与交互；"
              "若本帧含船/车等载具：只拍局部船舷与有余量的甲板/车板，"
              "船体/车身沿长轴自然出画，不得为塞入全轮廓而缩小载具或人物，"
              "人物动作落在承载面近缘（手扣船舷/车沿、脚踩甲板/车板），不挤到载具中央舱底；"
              "脚有支撑以承载关系与脚部落点为准，不以人或载具整体入画为前提。",
    "close_up": "【构图·特写】胸肩以上人脸或局部手部/道具占画幅约65%–80%，浅景深。",
    "extreme_close_up": "【构图·大特写】局部细节占画幅约80%以上，浅景深。",
}


def _leading_bracket_labels(text) -> list[str]:
    """扫描文本开头连续的所有 `[标签]` 文字列表；没有则空列表."""
    import re
    m = re.match(r"^(?:\s*\[[^\]\n]+\])+", str(text or ""))
    if not m:
        return []
    return [lbl.strip() for lbl in re.findall(r"\[([^\]\n]+)\]", m.group(0)) if lbl.strip()]


def explicit_shot_scale(shot: dict) -> Optional[str]:
    """显式 shot_scale（合法枚举）；缺失或非法返回 None。"""
    if not isinstance(shot, dict):
        return None
    raw = shot.get("shot_scale")
    return raw if isinstance(raw, str) and raw in SHOT_SCALES else None


def shot_scale_evidence(shot: dict) -> Optional[str]:
    """有来源的景别解析（显式字段 → prompt 头 → visual_desc 头）；无证据返回 None.

    与 :func:`resolve_shot_scale` 的唯一差别：不返回默认 ``medium``。
    「没有任何声明」不是镜头事实——构图模板注入只认有证据的来源（WP2b），
    否则无标签历史稿会被默认值改提示词、帧哈希失效（全章重出图）。
    """
    explicit = explicit_shot_scale(shot)
    if explicit:
        return explicit
    if isinstance(shot, dict):
        for field in ("prompt", "visual_desc"):
            for label in _leading_bracket_labels(shot.get(field)):
                if label in SHOT_SCALE_LABELS:
                    return SHOT_SCALE_LABELS[label]
    return None


def resolve_shot_scale(shot: dict) -> str:
    """确定性景别解析（向后兼容）：显式字段 → prompt 头 → visual_desc 头 → medium。

    不改写旧文件；非法 shot_scale 视同缺失（由 shot_scale_problems 报出）。
    """
    return shot_scale_evidence(shot) or "medium"


def shot_scale_problems(shot: dict) -> list[dict]:
    """shot_scale 字段本身的合法性（非法枚举 → error SHOT_SCALE_INVALID）。"""
    if not isinstance(shot, dict) or "shot_scale" not in shot:
        return []
    if explicit_shot_scale(shot) is None:
        return [{"code": "SHOT_SCALE_INVALID", "severity": "error",
                 "shot": shot.get("index"), "field": "shot_scale",
                 "detail": "shot_scale=%r 不在枚举 %s 内" % (shot.get("shot_scale"), SHOT_SCALES)}]
    return []


def scale_entity_issues(shot: dict) -> list[dict]:
    """SC2：景别与实体的确定性提示（非阻断）。

    - SCALE_ENTITY_CONFLICT（review）：特写/大特写镜头的描述里出现大尺度或全身词。
      子串命中会误判，只用于人工或评阅复核，不阻断出图。
    - SCALE_MICRO_WIDE（warning）：远景镜头只有微表情词、没有环境主体。
    检查文本取 prompt、visual_desc、ff_desc（含历史镜头的 [特写] 头）。
    """
    if not isinstance(shot, dict):
        return []
    scale = resolve_shot_scale(shot)
    text = " ".join(str(shot.get(f) or "") for f in ("prompt", "visual_desc", "ff_desc"))
    issues: list[dict] = []
    if scale in ("close_up", "extreme_close_up"):
        hits = [w for w in SCALE_ENTITY_WORDS if w in text]
        if hits:
            # 词表子串命中只是评阅提示（如「握住船舷的手部特写」「背景不出现街道」会误中），
            # 不作为阻断依据；阻断只限非法枚举（SHOT_SCALE_INVALID）。
            issues.append({"code": "SCALE_ENTITY_CONFLICT", "severity": "review",
                           "shot": shot.get("index"), "field": "prompt/ff_desc",
                           "scale": scale, "terms": hits,
                           "detail": "%s 镜头描述含大尺度/全身词 %s；请改中远景或拆镜"
                                     % (scale, "、".join(hits))})
    if scale == "wide":
        micro = any(w in text for w in SCALE_MICRO_WORDS)
        env = any(w in text for w in SCALE_ENTITY_WORDS)
        if micro and not env:
            issues.append({"code": "SCALE_MICRO_WIDE", "severity": "warning",
                           "shot": shot.get("index"), "field": "prompt/ff_desc",
                           "scale": scale,
                           "detail": "远景镜头仅含微表情词，建议改中近景或拆镜"})
    return issues


def scale_plan_issues(shots) -> list[dict]:
    """整章 shots 的景别校验汇总（字段合法性 + 实体相容）。"""
    out: list[dict] = []
    for shot in shots or []:
        out.extend(shot_scale_problems(shot))
        out.extend(scale_entity_issues(shot))
    return out


def shot_scale_template_block(
    shot: dict,
    *,
    frame_kind: str | None = None,
    kf_index: int | None = None,
) -> str:
    """SC3 景别构图锚点：显式 shot_scale 与帧头 [景别] 标签返回同一套模板.

    - 来源走 :func:`shot_scale_evidence`：显式字段、prompt 头标签、visual_desc
      头标签三者同权（旧 [中景] 稿与显式 medium 不再两套规则）；无任何证据
      （默认 medium）不注入，避免无标签历史稿全章变更。
    - 空镜帧（frame_layouts 本帧无 on_screen=True 角色）不注入人物/载具占幅模板。
    """
    scale = shot_scale_evidence(shot)
    if not scale:
        return ""
    if frame_kind is not None and isinstance(shot, dict):
        fk = {"first_frame": "ff", "last_frame": "lf", "keyframe": "keyframe"}.get(
            frame_kind, frame_kind
        )
        entries = get_frame_spec(shot, fk, kf_index)
        if entries is not None and not any(is_on_screen(e) for e in entries):
            return ""
    return SHOT_SCALE_9x16_TEMPLATES.get(scale, "")

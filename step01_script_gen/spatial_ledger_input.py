"""Offline request projection for the experimental spatial ledger compiler."""

from copy import deepcopy
import hashlib
import json

from _text_gen.models import TextGenerationRequest
from shared.quality_gate import compute_script_revision

_ROOT_FIELDS = frozenset({"spatial_contract", "characters", "props", "scene_objects"})
_SHOT_FIELDS = frozenset({
    "index", "scene", "location", "duration_sec", "ff_desc", "lf_desc", "motion_desc",
    "keyframes", "frame_layouts", "spatial_continuity", "spatial_transitions",
    "frame_coverage", "frame_assets", "frame_prop_states",
})


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def direct_projection(script: dict) -> dict:
    """Select the agreed evidence without changing values, presence or order."""
    projected = {key: value for key, value in script.items() if key in _ROOT_FIELDS}
    projected["source_revision"] = compute_script_revision(script)
    projected["shots"] = [{key: value for key, value in shot.items() if key in _SHOT_FIELDS}
                          for shot in script["shots"]]
    return deepcopy(projected)


def _layout_rows(shots, visit):
    def frame(value):
        return [visit(row) for row in value] if isinstance(value, list) else value

    for shot in shots:
        layout = shot.get("frame_layouts")
        if not isinstance(layout, dict):
            continue
        shot["frame_layouts"] = {
            key: (frame(value) if key in ("ff", "lf") else
                  [frame(item) for item in value] if key == "kfs" and isinstance(value, list) else value)
            for key, value in layout.items()
        }


def encode_input(script: dict) -> dict:
    """Intern exact layout rows and transmit only cells marked in their bitmap."""
    payload = direct_projection(script)
    columns = {}
    table = []
    row_indexes = {}

    def pack(row):
        if not isinstance(row, dict):
            return [row]  # distinguishes malformed scalar rows from row indices
        content = _json(row)
        key = hashlib.sha256(content.encode("utf-8")).digest(), content
        if key not in row_indexes:
            cols = [columns.setdefault(field, len(columns)) for field in row]
            mask = sum(1 << col for col in cols)
            cells = [row[field] for field in sorted(row, key=columns.__getitem__)]
            entry = [format(mask, "x"), cells]
            if cols != sorted(cols):
                entry.append(cols)  # preserve atypical source key order on replay
            row_indexes[key] = len(table)
            table.append(entry)
        return row_indexes[key]

    _layout_rows(payload["shots"], pack)
    payload["layout_columns"] = list(columns)
    payload["layout_rows"] = table
    return payload


def decode_input(encoded: dict) -> dict:
    """Expand the layout table for offline, lossless input verification."""
    payload = deepcopy(encoded)
    columns, table = payload.pop("layout_columns"), payload.pop("layout_rows")
    rows = []
    for mask, cells, *ordered in table:
        flags = int(mask, 16)
        active = [col for col in range(len(columns)) if flags & (1 << col)]
        values = dict(zip(active, cells, strict=True))
        rows.append({columns[col]: values[col] for col in (ordered[0] if ordered else active)})

    def unpack(ref):
        return deepcopy(rows[ref]) if type(ref) is int else ref[0]

    _layout_rows(payload["shots"], unpack)
    return payload


_SYSTEM_PROMPT = """只编制已有分镜的空间台账；不重写分镜、布局、根登记、镜号、关键帧、时间或声音。
source_revision 原样回填。输入布局 ff/lf/kfs 各帧的人物行用整数引用 layout_rows（从0开始）；
表项为[十六进制列位图,按列升序的值,可选原列序]，第i位对应 layout_columns[i]。未置位是缺键，null是显式值。非整数单元素数组保留了不规范原值。
只返回JSON对象，顶层恰为 source_revision、shots、layout_fills、unresolved。
shots 每镜恰为 shot_id、frame_rows、frame_refs、spatial_continuity、spatial_transitions。
shot_id 使用原镜号；frame_rows 每行恰为 coverage、assets、props，值使用原生逐帧台账格式；
frame_refs 必须精确包含 ff、按实际关键帧顺序的 kf0/kf1…、lf，值为零基 frame_rows 索引；仅完整事实逐字段相同的帧可以复用同一行，不得用空数组或 unknown 遮掉可见证据。
coverage 为 full/partial 时引用已登记空间；不确定用 unknown、不填 space_id。保留已有台账，不得替换；镜未声明承接时可返回 null，不能用 null 清除已存在的承接。
离场仅用已有动作和可核实状态；不能从画外、缺席或缺行推断离场，不编造承接、状态变化、恢复或根登记。
layout_fills 只补缺键，条目恰为 shot_id、frame_id、name、field、value、evidence；
field 仅 support 或 visibility_reason；evidence 必须是同镜对应帧描述（ff_desc、lf_desc、关键帧 desc/description）或 motion_desc 中的原文子串；同名歧义不能作为证据。
新增离场/转移事件引用终止帧描述或同镜动作原句；新增 reset 必须引用同镜明确的时间切换原句。补空间支撑的引用须同时指明角色与已登记位置；道具仅用唯一登记 ID，不用别名猜测。证据不足用 unresolved，不猜测或隐藏问题；条目恰为 shot_id、frame_id（镜级时为 null）、code、evidence。"""


def build_request(script: dict) -> TextGenerationRequest:
    """Only construct the request; never resolve a provider or send."""
    return TextGenerationRequest(
        system_prompt=_SYSTEM_PROMPT, user_prompt=_json(encode_input(script)), max_tokens=8192,
        json_schema={"name": "spatial_ledger", "schema": {"type": "object"}},
    )

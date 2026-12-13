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


_SYSTEM_PROMPT = """只补全已有分镜的空间台账。人物身份、画面、台词/旁白、时间、镜号、关键帧和根登记均只读。
输入 frame_layouts 的整数是零基 layout_rows 行号；行格式为[十六进制列位图,按列升序的值,可选原列序]。位图第i位对应 layout_columns[i]；未置位是缺键，null 是显式值。非整数单元素数组保留异常原值。
只返回一个裸 JSON 对象。原样回填输入的 source_revision，不抄示例的 revision 或 ID。shots 必须覆盖输入的全部镜号，每镜键与示例相同；不得改动已存在的台账记录。
七条禁止项：
1. coverage 禁止用裸字符串。full/partial 必须是带 coverage 与已登记 space_id 的对象；unknown 仅填 {"coverage":"unknown"}，不能遮掉已知画面。
2. assets 禁止填人物名、道具名或空间名称；仅填已登记空间 ID，确无才填 []。
3. props 禁止填字符串或别名；逐物填对象，必须有唯一登记 id 和 state（held/placed/lost/altered），有据才填写持有人、位置和变化事件。
4. 禁止用空间位置替代 spatial_continuity。未声明承接填 null；连续用 {"mode":"continuous","prev_shot":1} 这样的对象，必须填写真实前序镜号，不能猜测。新 reset 必须有同镜时间切换原句作 basis；不得覆盖已有承接。
5. 禁止缺帧槽、越界引用或留下未引用的 frame_rows。frame_refs 要覆盖 ff、实际出现的每个 kf0/kf1…、lf，零基索引；仅全行事实相同才可复用。
6. spatial_transitions 禁止 null，确无才填 []；有转移须填 name/from/to/start/end/event 六键。event 引用终止帧或同镜动作原句。禁止由画外或缺席推断离场。
7. layout_fills 禁止 null、占位、覆盖已有值或改其他字段。仅补唯一既有角色行缺失的 support/visibility_reason，引用该帧或同镜动作原句并指明角色；补支撑还须指明登记空间/区域。证据不足只列入 unresolved，引用原画面依据；其 frame_id 镜级时可为 null。
两镜完整输出示例（s/r/p 是匿名空间/区域/道具 ID；围栏只用于展示，实际答卷不要围栏）：
```json
{"source_revision":"2b4fbeff0ef38539ab61b0fe66aea6f65d1ed38dba9056b6932700987e25f002","shots":[{"shot_id":1,"frame_rows":[{"coverage":{"coverage":"full","space_id":"s"},"assets":["s"],"props":[{"id":"p","state":"placed","space_id":"s","region_id":"r"}]}],"frame_refs":{"ff":0,"kf0":0,"lf":0},"spatial_continuity":null,"spatial_transitions":[]},{"shot_id":2,"frame_rows":[{"coverage":{"coverage":"partial","space_id":"s","included_regions":["r"]},"assets":["s"],"props":[]}],"frame_refs":{"ff":0,"lf":0},"spatial_continuity":{"mode":"continuous","prev_shot":1},"spatial_transitions":[{"name":"甲","from":"s:r","to":"absent","start":"ff","end":"lf","event":"甲离台"}]}],"layout_fills":[{"shot_id":1,"frame_id":"ff","name":"甲","field":"support","value":{"id":"s","region_id":"r"},"evidence":"甲站台边"}],"unresolved":[{"shot_id":2,"frame_id":"lf","code":"bg_view","evidence":"远处不清"}]}
```"""


def build_request(script: dict) -> TextGenerationRequest:
    """Only construct the request; never resolve a provider or send."""
    return TextGenerationRequest(
        system_prompt=_SYSTEM_PROMPT, user_prompt=_json(encode_input(script)), max_tokens=24576,
        json_schema={"name": "spatial_ledger", "schema": {"type": "object"}},
    )

# -*- coding: utf-8 -*-
"""S2：全局资产物理规格统一投影、稳定规格摘要（spec_version）与按类别比例参照.

复用现有 `objects_bank`、`props_bank` 与 `spatial_contract`，不新建独立资产库。
核心设计原则：
1. 三层分离：实体身份（entity）、固有物理规格（intrinsic）、可变状态（mutable_state）。
2. 忠实投影：缺少可靠尺寸依据时保留 None（未知），不凭空编造精确米数；不反向推导相反形制。
3. 稳定摘要：`spec_digest` / `spec_version` 仅基于归一化后的固有物理规格计算，
   无关文学修饰文案变化不会导致规格版本失效；固有尺寸或形制变化必然触发版本更新。
4. 通用比例参照：按道具类别与使用关系选择人体、腰部/膝盖、手掌/前臂、手指/掌心、
   门框、双手/躯干、骑乘者等参照，避免所有物体一律与 1.7m 成人身高比较。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any

SPEC_SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# 1. 道具通用大类与比例参照表（零作品专名）
# ---------------------------------------------------------------------------

SCALE_REFERENCE_RULES: dict[str, dict[str, tuple[str, ...]]] = {
    "vehicle_water": {
        "anchors": ("人体", "乘员", "座位"),
        "checks": ("长宽", "容量", "乘坐空间"),
    },
    "vehicle_land": {
        "anchors": ("人体", "乘员", "座位"),
        "checks": ("长宽", "容量", "乘坐空间"),
    },
    "furniture": {
        "anchors": ("人体", "腰部", "膝盖"),
        "checks": ("高度", "坐卧关系"),
    },
    "long_weapon": {
        "anchors": ("手掌", "前臂", "身高"),
        "checks": ("握柄粗细", "武器长度"),
    },
    "tableware": {
        "anchors": ("手掌", "手指"),
        "checks": ("握持关系", "容器大小"),
    },
    "small_ornament": {
        "anchors": ("手指", "掌心"),
        "checks": ("局部尺寸",),
    },
    "architecture": {
        "anchors": ("人体", "门框", "楼层"),
        "checks": ("通行空间", "建筑比例"),
    },
    "container": {
        "anchors": ("双手", "躯干", "内部物品"),
        "checks": ("搬运方式", "容纳关系"),
    },
    "animal_mount": {
        "anchors": ("骑乘者", "肩高", "鞍具"),
        "checks": ("体型", "骑乘关系"),
    },
    "generic": {
        "anchors": ("周边接触人物", "相邻参照物"),
        "checks": ("相对比例",),
    },
}

_USAGE_RELATION_ANCHORS: dict[str, tuple[str, ...]] = {
    "holding": ("手掌", "手指"),
    "wielding": ("手掌", "前臂"),
    "wearing": ("手指", "掌心"),
    "carrying": ("双手", "躯干"),
    "sitting_in": ("人体", "乘员", "座位"),
    "standing_in": ("人体", "乘员", "座位"),
    "sitting_on": ("人体", "腰部", "膝盖"),
    "lying_on": ("人体", "身长"),
    "riding": ("骑乘者", "肩高", "鞍具"),
}

_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("vehicle_water", ("船", "舟", "艇", "筏", "画舫", "游船")),
    ("vehicle_land", ("马车", "汽车", "轿车", "卡车", "货车", "客车", "火车", "手推车", "独轮车", "牛车", "车厢", "轿子", "交通工具")),
    ("animal_mount", ("马匹", "战马", "骏马", "坐骑", "骡", "驴", "骆驼", "牛", "骏驹")),
    ("architecture", ("房屋", "厅堂", "院落", "门窗", "大门", "房门", "窗户", "庙", "酒肆", "酒店", "酒楼", "客栈", "阁楼", "凉亭")),
    ("furniture", ("桌", "椅", "凳", "床", "榻", "炕", "案几", "书案", "柜", "屏风", "家具")),
    ("long_weapon", ("长剑", "佩剑", "宝剑", "大刀", "长刀", "钢刀", "长枪", "红缨枪", "长矛", "棍", "棒", "竹篙", "木桨", "钓杆", "钓竿", "兵器", "武器")),
    ("small_ornament", ("玉佩", "戒指", "指环", "印章", "玉玺", "令牌", "吊坠", "耳环", "发簪", "步摇", "首饰", "饰品", "铜钱", "钥匙")),
    ("tableware", ("酒杯", "茶杯", "茶盏", "酒盏", "茶壶", "酒壶", "碗", "碟", "盘", "筷", "酒坛", "杯", "壶", "器皿", "餐具")),
    ("container", ("箱", "木箱", "宝箱", "包裹", "包袱", "布袋", "行囊", "水缸", "陶缸", "大缸", "桶", "篮", "筐", "匣")),
)

# 固有形制归一化词表（只提取明确声明的固有形制，不反推）
_SHAPE_TRAIT_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("narrow_hull", ("窄身", "狭长", "窄船", "窄体", "独木")),
    ("wide_hull", ("宽体", "宽身", "宽敞木船", "画舫", "大船")),
    ("open_deck", ("敞口", "无篷", "无船篷", "无遮棚")),
    ("has_canopy", ("带篷", "乌篷", "船篷", "车篷", "有篷")),
    ("flat_bottom", ("平底",)),
    ("pointed_hull", ("尖底", "船头略尖", "尖头")),
    ("raft_flat", ("木筏", "竹筏", "捆扎")),
    ("cylindrical", ("圆柱", "圆筒", "圆口", "鼓腹")),
    ("rectangular", ("方桌", "长方", "方形", "矩形")),
    ("round", ("圆桌", "圆形", "圆盘")),
    ("thin_blade", ("薄刃", "窄刃", "利刃", "细剑")),
    ("slender", ("细长", "修长", "纤长")),
    ("two_wheeled", ("两轮", "双轮")),
    ("four_wheeled", ("四轮",)),
    ("single_wheeled", ("独轮",)),
)

# 结构组成词表（归一化保留核心部件词）
_STRUCTURE_PART_WORDS: tuple[str, ...] = (
    "船头", "中舱", "船梢", "船舷", "舱板", "横板",
    "车辕", "车厢", "车轮", "车窗",
    "桌面", "桌腿", "椅背", "床榻", "炕头",
    "刀柄", "刀身", "剑柄", "剑身", "剑鞘", "枪头", "枪杆", "手柄", "握柄",
    "壶嘴", "壶柄", "杯口", "缸口", "缸沿",
    "伞面", "伞骨", "伞柄",
    "门板", "门框", "屋顶", "窗棂",
    "箱盖", "箱身", "锁扣",
)

# 可变状态词表（独立存放，不进入固有 spec_version）
_MUTABLE_STATE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("folded", ("折叠", "收起", "合拢", "卷起")),
    ("unfolded", ("展开", "撑开", "打开", "摊开")),
    ("damaged", ("破损", "断裂", "残缺", "碎裂", "缺口", "裂纹")),
    ("disassembled", ("拆卸", "拆开", "散架")),
    ("wet", ("打湿", "浸湿", "水渍", "湿痕")),
    ("burned", ("烧焦", "焦黑", "焚毁")),
)

# 文本尺寸解析正则（保守解析，仅提取明确带单位的数值）
_DIM_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "length_m": (
        re.compile(r"(?:长(?:约|度|为)?)\s*(\d+(?:\.\d+)?)(?:\s*[-~～至]\s*(\d+(?:\.\d+)?))?\s*(米|m|厘米|公分|cm|毫米|mm)\b", re.I),
    ),
    "width_m": (
        re.compile(r"(?:宽(?:约|度|为)?)\s*(\d+(?:\.\d+)?)(?:\s*[-~～至]\s*(\d+(?:\.\d+)?))?\s*(米|m|厘米|公分|cm|毫米|mm)\b", re.I),
    ),
    "height_m": (
        re.compile(r"(?:(?:舷高|车高|身高|高度|高)(?:约|为)?)\s*(\d+(?:\.\d+)?)(?:\s*[-~～至]\s*(\d+(?:\.\d+)?))?\s*(米|m|厘米|公分|cm|毫米|mm)\b", re.I),
    ),
    "diameter_m": (
        re.compile(r"(?:(?:直径|口径)(?:约|为)?)\s*(\d+(?:\.\d+)?)(?:\s*[-~～至]\s*(\d+(?:\.\d+)?))?\s*(米|m|厘米|公分|cm|毫米|mm)\b", re.I),
    ),
}

_UNIT_TO_METERS: dict[str, float] = {
    "米": 1.0,
    "m": 1.0,
    "厘米": 0.01,
    "公分": 0.01,
    "cm": 0.01,
    "毫米": 0.001,
    "mm": 0.001,
}


# ---------------------------------------------------------------------------
# 2. 数据模型
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AssetIdentity:
    canonical_name: str
    asset_id: str = ""
    instance_id: str = ""
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class IntrinsicPhysicalSpec:
    category: str
    length_m: float | None = None
    width_m: float | None = None
    height_m: float | None = None
    diameter_m: float | None = None
    shape_traits: tuple[str, ...] = ()
    structure_parts: tuple[str, ...] = ()
    capacity_class: str = "unknown"

    def has_any_dimension(self) -> bool:
        return any(
            v is not None
            for v in (self.length_m, self.width_m, self.height_m, self.diameter_m)
        )

    def canonical_payload(self) -> dict[str, Any]:
        """用于计算稳定 spec_digest 的归一化固有规格字典."""
        def _norm_dim(v: float | None) -> float | None:
            return round(v, 3) if v is not None else None

        return {
            "schema_version": SPEC_SCHEMA_VERSION,
            "category": self.category,
            "dimensions": {
                "length_m": _norm_dim(self.length_m),
                "width_m": _norm_dim(self.width_m),
                "height_m": _norm_dim(self.height_m),
                "diameter_m": _norm_dim(self.diameter_m),
            },
            "shape_traits": list(self.shape_traits),
            "structure_parts": list(self.structure_parts),
            "capacity_class": self.capacity_class,
        }


@dataclass(frozen=True)
class ScaleReference:
    category: str
    primary_anchors: tuple[str, ...]
    check_aspects: tuple[str, ...]
    usage_relation: str = ""


@dataclass(frozen=True)
class AssetPhysicalSpec:
    identity: AssetIdentity
    intrinsic: IntrinsicPhysicalSpec
    scale_reference: ScaleReference
    mutable_state: tuple[str, ...] = ()
    spec_digest: str = ""
    spec_version: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# 3. 解析与投影逻辑
# ---------------------------------------------------------------------------

def _parse_positive_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return round(num, 4) if num > 0 else None


def _extract_dims_from_text(text: str) -> dict[str, float | None]:
    found: dict[str, float | None] = {
        "length_m": None,
        "width_m": None,
        "height_m": None,
        "diameter_m": None,
    }
    if not text:
        return found
    for key, patterns in _DIM_PATTERNS.items():
        for pat in patterns:
            m = pat.search(text)
            if not m:
                continue
            low = float(m.group(1))
            high = float(m.group(2)) if m.group(2) else low
            unit = m.group(3).lower()
            factor = _UNIT_TO_METERS.get(unit, 1.0)
            val = ((low + high) / 2.0) * factor
            if val > 0:
                found[key] = round(val, 4)
                break
    return found


def classify_asset_category(name: str, category_raw: str = "", subtype: str = "",
                            appearance: str = "") -> str:
    """按通用词表归纳道具大类；优先看名称/子类/类别字段，避免被外观背景词干扰."""
    primary = f"{name} {subtype} {category_raw}".strip()
    for cat, words in _CATEGORY_KEYWORDS:
        if any(w in primary for w in words):
            return cat
    if appearance:
        head = appearance[:40]
        for cat, words in _CATEGORY_KEYWORDS:
            if any(w in head for w in words):
                return cat
    return "generic"


def _extract_shape_traits(text: str) -> tuple[str, ...]:
    traits: list[str] = []
    for tag, words in _SHAPE_TRAIT_PATTERNS:
        if any(w in text for w in words):
            traits.append(tag)
    # 若同时命中“无篷/无船篷”与“带篷/船篷”中的否定词，去掉误命中的 has_canopy
    if "open_deck" in traits and "has_canopy" in traits:
        # 仅当文本确实含正向“带篷/乌篷/有篷”且非“无篷/无船篷”否定语境时保留
        if not any(w in text for w in ("带篷", "有篷", "乌篷船")):
            traits.remove("has_canopy")
    return tuple(sorted(set(traits)))


def _extract_structure_parts(text: str) -> tuple[str, ...]:
    parts = [w for w in _STRUCTURE_PART_WORDS if w in text]
    return tuple(sorted(set(parts)))


def _normalize_capacity_class(capacity: str) -> str:
    cap = capacity.strip()
    if not cap:
        return "unknown"
    if any(k in cap for k in ("仅容一人", "仅容1人", "1人", "一人")) and not any(
        k in cap for k in ("2", "3", "4", "5", "二", "两", "三", "四", "五")
    ):
        return "single_person"
    if any(k in cap for k in ("5", "6", "7", "8", "多人", "五", "六", "七", "八")):
        return "multi_person_large"
    if any(k in cap for k in ("2", "3", "4", "二", "两", "三", "四")):
        return "multi_person_small"
    if any(k in cap for k in ("载货", "置物", "蓄水", "盛", "容纳")):
        return "cargo_or_storage"
    return "unknown"


def _extract_mutable_state(state_inputs: list[str]) -> tuple[str, ...]:
    joined = " ".join(s for s in state_inputs if s)
    if not joined:
        return ()
    states = [tag for tag, words in _MUTABLE_STATE_PATTERNS if any(w in joined for w in words)]
    return tuple(sorted(set(states)))


def compute_spec_digest(intrinsic: IntrinsicPhysicalSpec) -> str:
    payload = json.dumps(intrinsic.canonical_payload(), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def select_scale_reference(category: str, *, usage_relation: str = "") -> ScaleReference:
    rule = SCALE_REFERENCE_RULES.get(category, SCALE_REFERENCE_RULES["generic"])
    anchors = rule["anchors"]
    rel = usage_relation.strip().lower()
    if rel and rel in _USAGE_RELATION_ANCHORS:
        rel_anchors = _USAGE_RELATION_ANCHORS[rel]
        if category == "generic":
            anchors = rel_anchors
        else:
            # 合并使用关系优先参照与类别固有参照（去重保序）
            merged = list(rel_anchors) + [a for a in anchors if a not in rel_anchors]
            anchors = tuple(merged[:3])
    return ScaleReference(
        category=category,
        primary_anchors=anchors,
        check_aspects=rule["checks"],
        usage_relation=rel,
    )


def project_asset_physical_spec(
    name: str = "",
    *,
    obj: dict[str, Any] | None = None,
    prop: dict[str, Any] | None = None,
    space: dict[str, Any] | None = None,
    instance_id: str = "",
    usage_relation: str = "",
    mutable_states: list[str] | tuple[str, ...] | None = None,
) -> AssetPhysicalSpec:
    """从 objects_bank / props_bank / spatial_contract 投影统一物理规格."""
    obj = obj if isinstance(obj, dict) else {}
    prop = prop if isinstance(prop, dict) else {}
    space = space if isinstance(space, dict) else {}

    canonical_name = (
        str(name).strip()
        or str(obj.get("identifier") or "").strip()
        or str(prop.get("identifier") or "").strip()
        or str(space.get("scene_object") or "").strip()
    )
    asset_id = str(prop.get("asset_id") or obj.get("asset_id") or "").strip()
    resolved_instance = (
        str(instance_id).strip()
        or str(space.get("id") or "").strip()
        or asset_id
        or canonical_name
    )

    aliases_raw: list[str] = []
    for src in (obj, prop):
        for term in src.get("consistent_terms") or ():
            t = str(term).strip()
            if t and t not in aliases_raw:
                aliases_raw.append(t)
    if canonical_name and canonical_name not in aliases_raw:
        aliases_raw.insert(0, canonical_name)

    category_raw = str(obj.get("category") or prop.get("category") or "").strip()
    subtype = str(obj.get("subtype") or "").strip()
    structure = str(obj.get("structure") or "").strip()
    appearance = str(prop.get("appearance") or "").strip()
    capacity = str(obj.get("capacity") or "").strip()

    category = classify_asset_category(
        canonical_name, category_raw=category_raw, subtype=subtype, appearance=appearance
    )

    # 1. 优先结构化尺寸；缺失时保守从 appearance/subtype/structure 解析明确带单位数值
    text_dims = _extract_dims_from_text(f"{subtype} {structure} {appearance}")
    length_m = _parse_positive_float(obj.get("length_m")) or _parse_positive_float(prop.get("length_m")) or text_dims["length_m"]
    width_m = _parse_positive_float(obj.get("width_m")) or _parse_positive_float(prop.get("width_m")) or text_dims["width_m"]
    height_m = _parse_positive_float(obj.get("height_m")) or _parse_positive_float(prop.get("height_m")) or text_dims["height_m"]
    diameter_m = _parse_positive_float(obj.get("diameter_m")) or _parse_positive_float(prop.get("diameter_m")) or text_dims["diameter_m"]

    # 2. 固有形制与结构组成（仅提取结构化特征词，忽略无关文学修饰文案）
    intrinsic_text = f"{canonical_name} {subtype} {structure} {appearance}"
    shape_traits = _extract_shape_traits(intrinsic_text)
    structure_parts = _extract_structure_parts(intrinsic_text)
    capacity_class = _normalize_capacity_class(capacity or appearance)

    intrinsic = IntrinsicPhysicalSpec(
        category=category,
        length_m=length_m,
        width_m=width_m,
        height_m=height_m,
        diameter_m=diameter_m,
        shape_traits=shape_traits,
        structure_parts=structure_parts,
        capacity_class=capacity_class,
    )
    digest = compute_spec_digest(intrinsic)
    spec_version = f"pspec.v{SPEC_SCHEMA_VERSION}:{digest}"
    scale_ref = select_scale_reference(category, usage_relation=usage_relation)

    # 3. 可变状态独立存放，不参与 spec_version
    state_sources: list[str] = []
    if mutable_states:
        state_sources.extend(str(s) for s in mutable_states)
    if obj.get("mutable_state"):
        state_sources.append(str(obj.get("mutable_state")))
    if prop.get("mutable_state"):
        state_sources.append(str(prop.get("mutable_state")))
    resolved_states = _extract_mutable_state(state_sources)

    return AssetPhysicalSpec(
        identity=AssetIdentity(
            canonical_name=canonical_name,
            asset_id=asset_id,
            instance_id=resolved_instance,
            aliases=tuple(aliases_raw),
        ),
        intrinsic=intrinsic,
        scale_reference=scale_ref,
        mutable_state=resolved_states,
        spec_digest=digest,
        spec_version=spec_version,
    )


def format_scale_reference_hint(spec: AssetPhysicalSpec) -> str:
    """为非载具通用道具生成简洁的类别比例参照提示（不编造米数，不输出 0.0 倍）."""
    if not spec.intrinsic.has_any_dimension():
        return ""
    if spec.scale_reference.category == "generic":
        return ""
    anchors = "、".join(spec.scale_reference.primary_anchors)
    checks = "与".join(spec.scale_reference.check_aspects)
    return f"按{anchors}比例校准{checks}"

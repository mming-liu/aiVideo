# -*- coding: utf-8 -*-
"""WP5-1：`_boat_scope_clause` 泛化为通用载具约束（船/车/轿…，无载具不注入）.

背景（2026-12-10 WP5 去硬编码）：该约束块原先把「船/船板/船体/岸上/水中」措辞
写死在业务函数里，只有船戏会被约束；车/轿等同构载具没有对应表述。现在：

* 载具类别由**本帧证据**判定（角色 position/pose 的承载面词 → 本帧 support.kind
  → 镜头级 space kinds → 场景文本类别词），措辞模板集中在
  ``shared.vimax_bridge._VEHICLE_SCOPE_PROFILES``（结构化词表，函数里不写「船」）；
* 没有任何载具证据 → 不注入载具约束；
* 显式 support 合同（承载关系块）优先，兼容分支让位（S25 语义不变）；
* 船戏输出与改动前**逐字等价**（本文件用冻结字符串锁定）。

全部为纯函数/内存样例，不读生产 output、不发外部请求。
"""
from __future__ import annotations

import inspect

import pytest

import shared.vimax_bridge as bridge


def _shot(positions, poses, *, location="湖湾", ff_desc=None, support=None):
    ff = []
    for name, pos, pose in zip(("甲", "乙", "丙"), positions, poses):
        item = {"name": name, "on_screen": True, "position": pos, "pose": pose}
        if support and name in support:
            item["support"] = support[name]
        ff.append(item)
    desc = ff_desc if ff_desc is not None else "甲坐在船板上，乙站在船板上。"
    return {"index": 1, "location": location, "scene": location,
            "ff_desc": desc, "lf_desc": desc,
            "frame_layouts": {"ff": ff, "lf": ff}}


def _chars():
    return [{"identifier": "甲"}, {"identifier": "乙"}, {"identifier": "丙"}]


# ---------------------------------------------------------------------------
# 1) 船戏输出与改动前逐字等价（行为等价证据）
# ---------------------------------------------------------------------------

def test_boat_scope_clause_output_is_byte_identical_to_pre_wp5():
    block = bridge._extract_char_layout(
        _shot(("船板中央", "船板右侧", "远处岸上"),
              ("盘膝坐在船板中央", "站在船板上撑伞", "牵牛缓行")),
        _chars(), frame_kind="first_frame")
    assert block.endswith(
        "⚠️ 船上角色甲、乙各自所在船的船板宽度至少为单人居坐宽度的2.5倍；"
        "不同船分别计算，不合并；按前后/并排实际站位留出落脚空档，不要求并排，"
        "也不强制同一甲板平面；各自鞋底/裙摆在本船船板内侧。"
        "船上角色甲、乙各自落在本船船板/甲板内侧，鞋底与裙摆不越出船体轮廓，"
        "禁止站在船外水面或荷叶中；岸上/远景角色丙保持原位，"
        "不得被拉上船或改到水面"
    ), block


def test_boat_scope_clause_water_branch_is_byte_identical_to_pre_wp5():
    block = bridge._extract_char_layout(
        _shot(("船板中央", "船侧水面", "远处岸上"),
              ("盘膝坐在船板中央", "半身浸在水中", "牵牛缓行")),
        _chars(), frame_kind="first_frame")
    assert block.endswith(
        "船上角色甲各自落在本船船板/甲板内侧，鞋底与裙摆不越出船体轮廓，"
        "禁止站在船外水面或荷叶中；岸上/远景角色丙保持原位，"
        "不得被拉上船或改到水面；水中角色乙保持水中/原有承载面，"
        "不得改成站在船上"
    ), block


# ---------------------------------------------------------------------------
# 2) 通用载具：车/轿用同一套模板，且不再出现船措辞
# ---------------------------------------------------------------------------

def test_cart_uses_generic_vehicle_clause_without_boat_words():
    block = bridge._extract_char_layout(
        _shot(("车板中央", "车厢右侧", "远处道旁"),
              ("坐在车板上", "站在车厢里", "牵牛缓行"), location="官道",
              ff_desc="甲坐在车板上，乙站在车厢里。"),
        _chars(), frame_kind="first_frame")
    assert "车上角色甲、乙" in block
    assert "各自落在本车车板/车厢内侧" in block
    assert "车体轮廓" in block
    assert "车外/远景角色丙" in block
    assert "船" not in block, "通用载具约束不得再写死船措辞"


def test_sedan_uses_generic_vehicle_clause_without_boat_words():
    block = bridge._extract_char_layout(
        _shot(("轿厢左侧", "轿中右侧", "远处街口"),
              ("坐在轿厢里", "跪坐在轿中", "牵牛缓行"), location="长街",
              ff_desc="甲坐在轿厢里，乙跪坐在轿中。"),
        _chars(), frame_kind="first_frame")
    assert "轿中角色甲、乙" in block
    assert "各自落在本轿轿厢内侧" in block
    assert "轿体轮廓" in block
    assert "船" not in block, "通用载具约束不得再写死船措辞"


# ---------------------------------------------------------------------------
# 3) 无载具证据 → 不注入
# ---------------------------------------------------------------------------

def test_no_vehicle_evidence_injects_nothing():
    block = bridge._extract_char_layout(
        _shot(("画左", "画右", "远处门口"),
              ("坐着", "站着", "牵牛缓行"),
              location="厅堂", ff_desc="甲坐在椅上，乙站在桌旁。"),
        _chars(), frame_kind="first_frame")
    for marker in ("各自落在本", "载具", "船体轮廓", "车体轮廓", "保持原位"):
        assert marker not in block, f"无载具不应注入约束: {marker}"
    assert "船" not in block and "车" not in block


# ---------------------------------------------------------------------------
# 4) 显式 support 合同优先（S25 语义不变）：承载关系块出现时不叠加兼容约束
# ---------------------------------------------------------------------------

def test_explicit_support_contract_takes_precedence_over_compat_clause():
    support = {
        "甲": {"id": "cart_1", "kind": "马车", "surface": "车板"},
        "乙": {"id": "cart_1", "kind": "马车", "surface": "车厢"},
    }
    block = bridge._extract_char_layout(
        _shot(("画左", "画右", "远处道旁"),
              ("坐着", "站着", "牵牛缓行"), location="官道",
              ff_desc="甲坐在马车上，乙站在马车里。", support=support),
        _chars(), frame_kind="first_frame")
    assert "承载关系" in block
    assert "甲位于同一马车的车板" in block
    assert "各自落在本车" not in block, "显式 support 合同存在时应让位"


# ---------------------------------------------------------------------------
# 5) 结构化类别词表：profile 判定与模板完整性
# ---------------------------------------------------------------------------

def test_vehicle_profile_lookup_is_data_driven():
    assert bridge._vehicle_profile_for_text("敞口木舟")["role"] == "boat"
    assert bridge._vehicle_profile_for_text("载客马车")["role"] == "cart"
    assert bridge._vehicle_profile_for_text("青布小轿")["role"] == "sedan"
    # 非载具承载面（平台等）不是载具类别 → None（交由 support 合同描述）
    assert bridge._vehicle_profile_for_text("青石平台") is None
    assert bridge._vehicle_profile_for_text("") is None


def test_vehicle_profiles_are_complete_and_unique():
    required = {
        "role", "kind_words", "surface_words", "scan_words", "on_label",
        "shore_label", "noun", "surface", "body_outline", "off_surface",
        "boarding", "clause_marker", "require_occupant",
        "capacity_surface", "capacity_plane",
    }
    roles = [p["role"] for p in bridge._VEHICLE_SCOPE_PROFILES]
    assert roles == ["boat", "cart", "sedan"], "类别顺序固定（船类词表需保持历史触发等价）"
    assert len(roles) == len(set(roles)), "role 不得重复"
    for profile in bridge._VEHICLE_SCOPE_PROFILES:
        assert set(profile) == required, f"{profile['role']} 模板字段不完整"
        for key in ("kind_words", "surface_words", "scan_words"):
            words = profile[key]
            assert isinstance(words, tuple) and words
            assert len(words) == len(set(words)), f"{profile['role']}.{key} 有重复词"
        for key in ("on_label", "shore_label", "noun", "surface",
                    "body_outline", "off_surface", "boarding", "clause_marker"):
            assert isinstance(profile[key], str) and profile[key]
        assert isinstance(profile["require_occupant"], bool)


def test_clause_builder_has_no_hardcoded_boat_wording():
    """泛化后的**约束构造段**不再内联船措辞——措辞都在结构化模板常量里.

    S25/WP5 续：船上容量锚也已并入同一模板口径（容量锚 + scope 子句共用
    `_vehicle_profile`），`_vehicle_scope_clause` 与容量锚两段都不写死船措辞。
    """
    source = inspect.getsource(bridge._extract_char_layout)
    start = source.index("def _vehicle_scope_clause")
    end = source.index('if (not _support_rows and _vehicle_profile', start)
    clause_source = source[start:end]
    for literal in ("船上角色", "船体轮廓", "船板/甲板", "船外水面或荷叶",
                    "不得被拉上船", '"船"', "本船"):
        assert literal not in clause_source, f"约束块仍写死船措辞: {literal}"
    assert "_vehicle_profile" in source
    assert "profile[\"on_label\"]" in clause_source


# ---------------------------------------------------------------------------
# 6) 容量锚同样按载具模板（S25/WP5 续）：船戏逐字等价，车/轿用各自口径
# ---------------------------------------------------------------------------

def test_capacity_anchor_boat_output_is_byte_identical_to_pre_wp5():
    block = bridge._extract_char_layout(
        _shot(("船板中央", "船板右侧", "远处岸上"),
              ("盘膝坐在船板中央", "站在船板上撑伞", "牵牛缓行")),
        _chars(), frame_kind="first_frame")
    assert "⚠️ 船上角色甲、乙各自所在船的船板宽度至少为单人居坐宽度的2.5倍；" \
           "不同船分别计算，不合并；按前后/并排实际站位留出落脚空档，不要求并排，" \
           "也不强制同一甲板平面；各自鞋底/裙摆在本船船板内侧" in block


def test_capacity_anchor_cart_uses_generic_vehicle_wording():
    block = bridge._extract_char_layout(
        _shot(("车板中央", "车板右侧", "远处道旁"),
              ("坐在车板上", "站在车板上扶辕", "牵牛缓行"), location="官道",
              ff_desc="甲坐在车板上，乙站在车板上扶辕。"),
        _chars(), frame_kind="first_frame")
    assert "⚠️ 车上角色甲、乙各自所在车的车板宽度至少为单人居坐宽度的2倍" in block
    assert "2.5倍" not in block
    assert "不同车分别计算" in block
    assert "各自鞋底/裙摆在本车车板内侧" in block
    assert "船" not in block, "容量锚不得再写死船措辞"


def test_capacity_anchor_sedan_uses_generic_vehicle_wording():
    block = bridge._extract_char_layout(
        _shot(("轿厢左侧", "轿厢右侧", "远处街口"),
              ("坐在轿厢里", "跪坐在轿厢里", "牵牛缓行"), location="长街",
              ff_desc="甲坐在轿厢里，乙跪坐在轿厢里。"),
        _chars(), frame_kind="first_frame")
    assert "⚠️ 轿中角色甲、乙各自所在轿：" in block
    assert "2.5倍" not in block
    assert "宽度至少为单人居坐宽度的" not in block
    assert "不同轿分别计算" in block
    assert "各自鞋底/裙摆在本轿轿厢内侧" in block
    assert "船" not in block, "容量锚不得再写死船措辞"


def test_single_narrow_sedan_and_cart_omit_width_multiplier_negative():
    """单人窄轿/窄车或证据不足时不加「2.5倍宽度」下限，防止把窄载具画胖."""
    sedan_shot = _shot(
        ("轿厢中央", "远处街口", "画外"),
        ("坐在单人轿厢里", "街口站立", "站立"),
        location="长街", ff_desc="甲乘青布小轿经过长街。",
    )
    sedan_shot["scene_objects"] = {"青布小轿": {"category": "轿", "subtype": "单人窄轿", "capacity": 1}}
    sedan_block = bridge._extract_char_layout(sedan_shot, _chars(), frame_kind="first_frame")
    assert "各自落在本轿" in sedan_block
    assert "2.5倍" not in sedan_block
    assert "宽度至少为单人居坐宽度的" not in sedan_block

    cart_shot = _shot(
        ("车厢中央", "远处道旁", "画外"),
        ("坐在窄车车厢里", "道旁站立", "站立"),
        location="官道", ff_desc="甲乘独轮窄车前行。",
    )
    cart_shot["scene_objects"] = {"独轮窄车": {"category": "车", "subtype": "单人窄车", "capacity": 1}}
    cart_block = bridge._extract_char_layout(cart_shot, _chars(), frame_kind="first_frame")
    assert "各自落在本车" in cart_block
    assert "2.5倍" not in cart_block
    assert "宽度至少为单人居坐宽度的" not in cart_block


def test_deck_or_cabin_without_boat_literal_hits_boat_and_no_cross_category_fallback():
    """仅写「甲板/舱内」无字面「船/舟」仍命中 boat；且 _vehicle_names 为空时不跨类兜底."""
    assert bridge._vehicle_profile_for_text("甲板") is not None
    assert bridge._vehicle_profile_for_text("甲板")["role"] == "boat"
    assert bridge._vehicle_profile_for_text("舱内") is not None
    assert bridge._vehicle_profile_for_text("舱内")["role"] == "boat"

    deck_shot = _shot(
        ("甲板中央", "舱内右侧", "远处岸上"),
        ("站在甲板中央", "坐在舱内", "牵牛缓行"),
        location="江面", ff_desc="甲站在甲板中央，乙坐在舱内。",
    )
    deck_block = bridge._extract_char_layout(deck_shot, _chars(), frame_kind="first_frame")
    assert "船上角色甲、乙" in deck_block
    assert "各自落在本船" in deck_block

    # 场景文本先命中「甲板」(boat)，但场上角色实际绑定在「车厢」(cart) 上：
    # _vehicle_names(boat) 为空时不得跨类别兜底把车上角色写进「船上角色」。
    mixed_shot = _shot(
        ("车厢左侧", "远处道旁", "画外"),
        ("坐在车厢里", "牵牛缓行", "站立"),
        location="码头甲板旁", ff_desc="码头甲板旁，甲坐在车厢里。",
    )
    mixed_block = bridge._extract_char_layout(mixed_shot, _chars(), frame_kind="first_frame")
    assert "船上角色甲" not in mixed_block


def test_land_vehicle_half_body_pose_not_treated_as_water():
    """陆地载具中「半身探出车厢」不得被水词「半身」踢出载具或标为「水中角色」."""
    cart_shot = _shot(
        ("车厢左侧", "车板右侧", "远处道旁"),
        ("半身探出车厢张望", "坐在车板上", "牵牛缓行"),
        location="官道", ff_desc="甲半身探出车厢张望，乙坐在车板上。",
    )
    block = bridge._extract_char_layout(cart_shot, _chars(), frame_kind="first_frame")
    assert "车上角色甲、乙" in block
    assert "水中角色" not in block


def test_capacity_width_ratio_parses_cn_capacity_and_width_m():
    """P2：容量锚按每辆已绑定资产形制/容量判断——中文容量描述与 width_m 必须被解析.

    反例：两人各驾一辆单人车（仅容一人、宽 0.62m）——同镜总人数不得被当成同车容量
    而误加「2 倍宽度」下限。
    """
    profile = next(p for p in bridge._VEHICLE_SCOPE_PROFILES if p["role"] == "cart")
    scan = "官道 甲、乙各自驾一辆手推车沿官道前行"
    single_cart = {"category": "车", "subtype": "人力手推车",
                   "width_m": 0.62, "capacity": "仅容一人"}

    # ① 中文容量描述「仅容一人」→ 单人 → None（旧实现只认 int，会误判为 2 倍宽）
    shot = {"index": 1, "scene_objects": {"手推车": single_cart}}
    assert bridge._vehicle_capacity_width_ratio(profile, shot, ["甲", "乙"], scan) is None

    # ② 「可容1人」同理
    shot = {"index": 1, "scene_objects": {"手推车": {**single_cart, "capacity": "可容1人"}}}
    assert bridge._vehicle_capacity_width_ratio(profile, shot, ["甲", "乙"], scan) is None

    # ③ 「可容2-3人」→ 区间上限 ≥2 → 宽载具倍数
    shot = {"index": 1, "scene_objects": {"马车": {
        "category": "车", "subtype": "载客马车", "capacity": "可容2-3人"}}}
    assert bridge._vehicle_capacity_width_ratio(profile, shot, ["甲", "乙"], scan) == "2"

    # ④ width_m 单独作窄证据（capacity 无人数：「可载货」）
    shot = {"index": 1, "scene_objects": {"手推车": {
        "category": "车", "subtype": "人力手推车", "width_m": 0.8, "capacity": "可载货"}}}
    assert bridge._vehicle_capacity_width_ratio(profile, shot, ["甲", "乙"], scan) is None

    # ⑤ capacity 缺失时读 description 兜底字段
    shot = {"index": 1, "scene_objects": {"手推车": {
        "category": "车", "subtype": "人力手推车", "description": "仅容一人"}}}
    assert bridge._vehicle_capacity_width_ratio(profile, shot, ["甲", "乙"], scan) is None

    # ⑥ 资产命中但无任何容量/宽度/形制证据 → 保持既有兜底（按人数给倍数）
    shot = {"index": 1, "scene_objects": {"马车": {
        "category": "车", "subtype": "载客马车"}}}
    assert bridge._vehicle_capacity_width_ratio(profile, shot, ["甲", "乙"], scan) == "2"


def test_two_single_person_carts_do_not_get_double_width_negative():
    """P2 端到端反例：两人各驾一辆单人车（仅容一人、宽 0.62m）→ 不加宽度倍数下限."""
    shot = _shot(
        ("车板中央", "车板右侧", "远处道旁"),
        ("坐在车板上", "坐在车板上", "站立"),
        location="官道", ff_desc="甲、乙各自驾一辆手推车沿官道前行。")
    shot["scene_objects"] = {"手推车": {
        "category": "车", "subtype": "人力手推车",
        "width_m": 0.62, "capacity": "仅容一人"}}
    block = bridge._extract_char_layout(shot, _chars(), frame_kind="first_frame")
    assert "车上角色甲、乙" in block
    assert "宽度至少为单人居坐宽度的" not in block, block


def test_capacity_anchor_no_boat_collector_residual():
    """S25 遗留的船类收集器（`_boat_bound`）已并入 `_vehicle_bound`，不再残留."""
    source = inspect.getsource(bridge._extract_char_layout)
    for token in ("_boat_bound", "_boat_names"):
        assert token not in source, f"船类收集器残留: {token}"


@pytest.mark.parametrize("case", [
    # (角色位置/姿态样例, 期望模板词, 不应出现的船措辞)
    ("boat", ("船板中央", "盘膝坐在船板中央"), "各自落在本船", "车上角色"),
    ("cart", ("车板中央", "坐在车板上"), "各自落在本车", "船上角色"),
    ("sedan", ("轿厢左侧", "坐在轿厢里"), "各自落在本轿", "船上角色"),
])
def test_each_profile_is_actually_consumed_by_clause_builder(case):
    """每个类别的模板都必须被真实消费（不是只登记数据、没有注入路径）."""
    role, (pos, pose), expected, forbidden = case
    profile = next(p for p in bridge._VEHICLE_SCOPE_PROFILES if p["role"] == role)
    desc = f"甲{pose}。"
    block = bridge._extract_char_layout(
        _shot((pos, "画右", "远处"), (pose, "站着", "牵牛缓行"),
              location="外景", ff_desc=desc),
        _chars(), frame_kind="first_frame")
    assert expected in block, block
    assert forbidden not in block, block
    assert profile["clause_marker"] == expected

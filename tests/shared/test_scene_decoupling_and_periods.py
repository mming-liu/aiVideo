# -*- coding: utf-8 -*-
"""S7-B2-PRE：场景提示词通用解耦与分时段光影冲突清理（离线、100% 内容无关）."""
from __future__ import annotations

import asyncio
import re

from shared.asset_physical_spec import project_asset_physical_spec
from shared.asset_ref_compat import (
    build_ref_spec_metadata,
    decouple_scene_prompt_from_movable_props,
)


def _prop(identifier: str, category: str, appearance: str, terms: tuple[str, ...]) -> dict:
    return {
        "identifier": identifier,
        "asset_id": f"P-{identifier}",
        "category": category,
        "appearance": appearance,
        "consistent_terms": list(terms),
    }


def _fixture_props() -> dict[str, dict]:
    return {
        "测试木舟": _prop(
            "测试木舟", "船", "窄身敞口木舟，长4.2米、宽1.2米", ("测试木舟", "木舟")
        ),
        "测试马车": _prop(
            "测试马车", "马车", "双轮带篷马车，长2.4米、宽1.1米", ("测试马车", "马车")
        ),
        "测试炭炉": _prop(
            "测试炭炉", "器皿", "圆形小陶炉，高25厘米", ("测试炭炉", "炭炉")
        ),
        "测试酒壶": _prop(
            "测试酒壶", "器皿", "青瓷酒壶，高20厘米", ("测试酒壶", "酒壶")
        ),
    }


def _base_scene() -> dict:
    return {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "time_of_day": "黄昏",
        "weather": "微风",
        "color_tone": "暖橙余晖",
        "wide_desc": (
            "开阔河湾水面与青石码头，岸边垂柳依依、荷叶连片，远处石桥与青瓦屋舍；"
            "船头甲板上堆着渔网，船舷边挂着船桨，中舱里摆着测试炭炉，炭火暖光映着舱板；"
            "马车车厢与车篷停在路边，石桌旁残留酒渍与杯盘。"
        ),
        "near_desc": (
            "近景可见青石台阶与水面波纹，岸边荷叶青翠；"
            "船板与船舷占据画面，炉火与炉灰散落，酒渍与杯盘摆在案几旁。"
        ),
    }


def test_decouple_strips_dependent_structures_states_and_light_by_category():
    scene = _base_scene()
    decoupled, excluded = decouple_scene_prompt_from_movable_props(scene, _fixture_props())

    assert set(excluded) == {"测试木舟", "测试马车", "测试炭炉", "测试酒壶"}
    wide = decoupled["wide_desc"]
    near = decoupled["near_desc"]

    for literal in (
        "甲板", "船头", "船舷", "船桨", "渔网", "中舱", "船板",
        "车厢", "车篷", "车轮",
        "炉火", "炉灰", "炭火", "炭火暖光", "舱板",
        "酒渍", "杯盘",
    ):
        assert literal not in wide, literal
        assert literal not in near, literal

    # 固定自然与建筑环境完整保留；整子句剥离后不再保留「路边」等无主语残片
    for fixed in ("开阔河湾水面", "青石码头", "岸边垂柳", "荷叶", "石桥", "青瓦屋舍"):
        assert fixed in wide, fixed
    wide_body = wide.split("【场景参考图职责边界】")[0]
    for orphan in ("路边", "石桌", "停在"):
        assert orphan not in wide_body, orphan
    for fixed in ("青石台阶", "水面波纹", "岸边荷叶"):
        assert fixed in near, fixed
    assert "【场景参考图职责边界】" in wide
    assert "【场景参考图职责边界】" in near

    # 通用英文类别字段（vehicle_water）同样派生依附结构剥离
    en_props = {
        "测试舟艇": {
            "identifier": "测试舟艇",
            "category": "vehicle_water",
            "appearance": "窄身敞口木舟",
            "consistent_terms": ["测试舟艇"],
        }
    }
    en_scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "wide_desc": "开阔河湾水面与垂柳，船舷与中舱清晰，甲板上堆着渔网。",
        "near_desc": "岸边石阶与荷叶。",
    }
    decoupled_en, _ = decouple_scene_prompt_from_movable_props(en_scene, en_props)
    for literal in ("船舷", "中舱", "甲板", "渔网"):
        assert literal not in decoupled_en["wide_desc"], literal
    assert "开阔河湾水面" in decoupled_en["wide_desc"]
    assert "垂柳" in decoupled_en["wide_desc"]


def test_empty_stripped_desc_never_falls_back_to_raw_and_synthesizes_fixed_env():
    props = _fixture_props()
    scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "time_of_day": "黄昏",
        "weather": "微风",
        "color_tone": "暖橙余晖",
        "wide_desc": "开阔河湾水面与青石码头，岸边垂柳依依。",
        "near_desc": (
            "测试木舟的甲板与船舷，中舱里摆着测试炭炉，"
            "炭火暖光映着舱板，旁边残留酒渍与杯盘。"
        ),
    }
    decoupled, _excluded = decouple_scene_prompt_from_movable_props(scene, props)
    near = decoupled["near_desc"]

    assert near != scene["near_desc"]
    assert "固定环境近景" in near
    assert "河湾渡口" in near
    assert "开阔河湾水面" in near
    assert "【场景参考图职责边界】" in near
    for literal in ("甲板", "船舷", "中舱", "炭火暖光", "酒渍", "杯盘"):
        assert literal not in near, literal

    wide_only_prop = {
        **scene,
        "wide_desc": "测试木舟的甲板与船舷，中舱里摆着测试炭炉，炭火暖光映着舱板。",
        "near_desc": "开阔河湾水面与石桥，岸边垂柳。",
    }
    decoupled_wide, _ = decouple_scene_prompt_from_movable_props(wide_only_prop, props)
    wide = decoupled_wide["wide_desc"]
    assert wide != wide_only_prop["wide_desc"]
    assert "固定环境全景" in wide
    assert "河湾渡口" in wide
    assert "【场景参考图职责边界】" in wide
    for literal in ("甲板", "船舷", "中舱", "炭火暖光", "舱板"):
        assert literal not in wide, literal


def test_bound_embedded_prop_is_kept_while_unbound_movable_props_are_stripped():
    props = _fixture_props()
    boat_prop = props["测试木舟"]
    boat_spec = project_asset_physical_spec("测试木舟", prop=boat_prop)
    bound_meta = build_ref_spec_metadata(boat_spec)
    bound_meta["entity_id"] = boat_prop["asset_id"]

    scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "wide_desc": (
            "开阔河湾水面与青石码头，岸边垂柳与荷叶，"
            "测试木舟的船头甲板与船舷清晰可见；"
            "中舱里摆着测试炭炉，炭火映着舱板。"
        ),
        "near_desc": "近景水面与石阶，测试木舟的船头与甲板可见；旁边残留酒渍与杯盘。",
        "ref_spec_meta": {"embedded_props": {"测试木舟": bound_meta}},
    }
    decoupled, excluded = decouple_scene_prompt_from_movable_props(scene, props)

    assert "测试木舟" not in excluded
    assert "测试炭炉" in excluded and "测试酒壶" in excluded
    wide = decoupled["wide_desc"]
    assert "测试木舟" in wide
    assert "船头" in wide and "甲板" in wide and "船舷" in wide
    assert "中舱里摆着测试炭炉" not in wide
    assert "炭火映着舱板" not in wide
    assert "酒渍" not in decoupled["near_desc"]
    assert "杯盘" not in decoupled["near_desc"]
    assert "船头" in decoupled["near_desc"]

    # 版本不匹配时不视为已绑定，仍须解耦
    wrong_meta = {**bound_meta, "spec_version": "pspec.v0:mismatch"}
    mismatch_scene = {
        **scene,
        "ref_spec_meta": {"embedded_props": {"测试木舟": wrong_meta}},
    }
    _decoupled_bad, excluded_bad = decouple_scene_prompt_from_movable_props(
        mismatch_scene, props
    )
    assert "测试木舟" in excluded_bad


def test_build_period_scene_strips_conflicting_sky_and_light_for_dusk_night_day():
    from step02a_frame_gen.asset_gen import _build_period_scene

    scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "weather": "微风",
        "time_of_day": "黄昏至夜晚",
        "color_tone": "混合",
        "wide_desc": (
            "开阔河湾水面与垂柳，石桥横跨溪流，远山青翠。"
            "深夜月夜冷蓝色调，冷蓝月光洒在荷叶上，夜空挂着圆月，星夜寂静，夜色深沉。"
            "夕阳西下，落日熔金，晚霞满天，黄昏暖橙余晖洒在院墙上，白天晴空蓝天，烈日高照。"
        ),
        "near_desc": "近景石阶与水面，冷蓝月光映着船舷，深夜月夜冷清，夜色浓重。",
        "side_desc": "侧面远山与溪流，弯月挂在夜空，夕阳与晚霞染红院墙。",
    }

    dusk = _build_period_scene(scene, "dusk")
    for field in ("wide_desc", "near_desc", "side_desc"):
        for term in (
            "冷蓝月光", "冷蓝", "冷月", "月光", "圆月", "弯月", "星夜",
            "夜色", "夜空", "深夜月夜", "深夜", "月夜",
        ):
            assert term not in dusk[field], (field, term)
    assert "黄昏" in dusk["wide_desc"]
    for fixed in ("开阔河湾水面", "垂柳", "石桥", "溪流", "远山"):
        assert fixed in dusk["wide_desc"], fixed
    # 冷蓝月光整句剥离后不再残留无主语的「荷叶」片段
    assert "荷叶" not in dusk["wide_desc"]
    assert "石阶" in dusk["near_desc"] and "水面" in dusk["near_desc"]
    assert "远山" in dusk["side_desc"] and "溪流" in dusk["side_desc"]

    night = _build_period_scene(scene, "night")
    for field in ("wide_desc", "near_desc", "side_desc"):
        for term in (
            "黄昏", "暮色", "夕阳", "落日", "残阳", "晚霞", "日落",
            "暖橙", "余晖", "白天", "晴空", "蓝天", "烈日",
        ):
            assert term not in night[field], (field, term)
    assert "深夜" in night["wide_desc"]
    for fixed in ("开阔河湾水面", "垂柳", "石桥", "溪流", "远山", "荷叶"):
        assert fixed in night["wide_desc"], fixed
    # 黄昏夕照分句整句剥离后不再残留无主语的「院墙」片段
    assert "院墙" not in night["wide_desc"]

    day = _build_period_scene(scene, "day")
    for field in ("wide_desc", "near_desc", "side_desc"):
        for term in (
            "深夜", "午夜", "夜空", "夜色", "月夜", "星夜", "冷蓝", "冷月", "月光",
            "圆月", "弯月", "黄昏", "暮色", "夕阳", "落日", "晚霞", "日落",
        ):
            assert term not in day[field], (field, term)
    assert "白天" in day["wide_desc"]
    assert "开阔河湾水面" in day["wide_desc"]
    assert "石桥" in day["wide_desc"]
    assert "远山" in day["wide_desc"]

    # 剥离后变空不得回退原文，须给出固定环境空镜描述
    empty_scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "weather": "微风",
        "time_of_day": "night",
        "color_tone": "冷蓝",
        "wide_desc": "深夜月夜，冷蓝月光与圆月当空，夜空星夜。",
        "near_desc": "冷蓝月光映着夜空，圆月低垂。",
    }
    dusk_empty = _build_period_scene(empty_scene, "dusk")
    assert dusk_empty["wide_desc"] != empty_scene["wide_desc"]
    assert "冷蓝月光" not in dusk_empty["wide_desc"]
    assert "圆月" not in dusk_empty["wide_desc"]
    assert "固定环境" in dusk_empty["wide_desc"]
    assert "河湾渡口" in dusk_empty["wide_desc"]
    assert "冷蓝月光" not in dusk_empty["near_desc"]
    assert "固定环境" in dusk_empty["near_desc"]

    # 边界职责标记原样保留；正文仅剩矛盾色调时按固定环境重写，不回退原文
    note = "【场景参考图职责边界】仅表现固定环境与不可分割建筑结构，保留测试冷蓝月光标注原文。"
    noted_scene = {
        **empty_scene,
        "wide_desc": f"深夜冷蓝色调。{note}",
    }
    dusk_noted = _build_period_scene(noted_scene, "dusk")
    assert note in dusk_noted["wide_desc"]
    assert "深夜冷蓝色调" not in dusk_noted["wide_desc"]
    assert "固定环境全景" in dusk_noted["wide_desc"]


def test_fixed_architecture_prop_is_not_decoupled():
    props = {
        "测试石桥": {
            "identifier": "测试石桥",
            "category": "建筑",
            "consistent_terms": ["测试石桥"],
        },
        "测试木舟": _prop(
            "测试木舟", "船", "窄身敞口木舟，长4.2米、宽1.2米", ("测试木舟", "木舟")
        ),
    }
    scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "time_of_day": "清晨",
        "weather": "微风",
        "color_tone": "冷灰",
        "wide_desc": "河湾水面与测试石桥相映，岸边垂柳依依；测试木舟的船头甲板停在岸边。",
        "near_desc": "近景石桥栏杆与水面，船板边缘清晰。",
    }
    decoupled, excluded = decouple_scene_prompt_from_movable_props(scene, props)
    assert excluded == ["测试木舟"]
    assert "测试石桥" in decoupled["wide_desc"]
    assert "石桥" in decoupled["near_desc"]
    assert "甲板" not in decoupled["wide_desc"] and "船板" not in decoupled["near_desc"]


def test_decouple_then_period_build_then_generator_prompts_are_clean():
    from step02a_frame_gen.asset_gen import _build_period_scene
    from vimax.agents.scene_assets_generator import SceneAssetsGenerator

    scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "time_of_day": "黄昏至夜晚",
        "weather": "微风",
        "color_tone": "混合",
        "wide_desc": (
            "开阔河湾水面与柳岸，石桥与青瓦屋舍。"
            "测试木舟的甲板与船舷，船舷边挂着船桨，中舱里摆着测试炭炉，"
            "炭火暖光映着舱板，深夜冷蓝月光洒在荷叶上，夜空挂着圆月。"
        ),
        "near_desc": (
            "近景石阶与水面。甲板上残留酒渍与杯盘，"
            "测试酒壶倾倒在案几，冷蓝月光映着船舷。"
        ),
    }
    decoupled, excluded = decouple_scene_prompt_from_movable_props(scene, _fixture_props())
    assert "测试木舟" in excluded and "测试炭炉" in excluded and "测试酒壶" in excluded
    dusk_scene = _build_period_scene(decoupled, "dusk")

    captured: list[str] = []

    class _DummyAdapter:
        async def generate_single_image(self, prompt, **kwargs):
            captured.append(str(prompt))
            return object()

    gen = SceneAssetsGenerator(_DummyAdapter())
    asyncio.run(gen.generate_wide(dusk_scene, save_path="unused_wide.png"))
    asyncio.run(gen.generate_near(dusk_scene, "unused_wide.png", save_path="unused_near.png"))
    assert len(captured) == 2

    for prompt in captured:
        for literal in (
            "甲板", "船舷", "船桨", "中舱", "炭火", "舱板", "酒渍", "杯盘",
            "冷蓝", "月光", "圆月", "夜空", "深夜",
        ):
            assert literal not in prompt, (literal, prompt)
        assert "【场景参考图职责边界】" in prompt
    assert "开阔河湾水面" in captured[0]
    assert "近景石阶与水面" in captured[1]


def test_decouple_whole_clause_strip_cleans_fragments_brackets_and_heat_light():
    """含修饰语/括号/量词/方位的混合分句整段剥离，只保留干净固定环境."""
    props = {
        "测试木舟": _prop(
            "测试木舟", "船", "窄身敞口木舟，长4.2米、宽1.2米", ("测试木舟", "木舟")
        ),
        "测试灯笼": _prop(
            "测试灯笼", "灯具", "竹骨纸面灯笼，暖光照明", ("测试灯笼", "灯笼")
        ),
    }
    scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "time_of_day": "黄昏",
        "weather": "微风",
        "color_tone": "暖橙余晖",
        "wide_desc": (
            "水面波光粼粼，荷叶连片，柳树低垂，青瓦房屋错落。"
            "泊于荷叶间的窄身敞口测试木舟，"
            "（可容2-3人）泊于荷叶之间，"
            "船头探向湖面，"
            "柳条覆于舟上，"
            "荷叶在船外暗影中摇曳，"
            "堤上几盏测试灯笼，"
            "暖光映在岸边，"
            "窗棂透出灯火，"
            "夕阳暖光洒在湖面。"
        ),
        "near_desc": (
            "近景水面与石阶，荷叶田田。"
            "船头探向湖面，柳条覆于舟上，荷叶在船外暗影中摇曳，"
            "堤上几盏测试灯笼。"
        ),
    }
    decoupled, excluded = decouple_scene_prompt_from_movable_props(scene, props)
    assert set(excluded) == {"测试木舟", "测试灯笼"}
    wide = decoupled["wide_desc"]
    near = decoupled["near_desc"]
    wide_body = wide.split("【场景参考图职责边界】")[0]
    near_body = near.split("【场景参考图职责边界】")[0]

    # 固定地理/建筑与纯自然天光完整保留（灯笼局部暖光被剥离但不误伤夕阳暖光）
    for fixed in (
        "水面波光粼粼", "荷叶连片", "柳树低垂", "青瓦房屋错落", "夕阳暖光洒在湖面",
    ):
        assert fixed in wide_body, fixed
    for fixed in ("近景水面与石阶", "荷叶田田"):
        assert fixed in near_body, fixed

    for residual in (
        "测试木舟", "窄身", "敞口", "泊于", "可容", "2-3人",
        "探向湖面", "覆于舟上", "船外", "几盏", "测试灯笼",
        "暖光映", "窗棂", "灯火", "堤上",
    ):
        assert residual not in wide_body, residual
    for residual in (
        "探向湖面", "覆于舟上", "船外", "几盏", "测试灯笼", "荷叶在船外",
    ):
        assert residual not in near_body, residual

    for body in (wide_body, near_body):
        assert body.count("（") == body.count("）")
        assert body.count("(") == body.count(")")
        assert "（）" not in body and "()" not in body
        assert not re.search(r"[，、；;]{2,}", body), body
        assert not re.search(r"[，、；;][。！？!?]", body), body
        assert not re.search(r"^[，、；;。！？!?]", body), body
        assert body.endswith("。"), body


def test_strip_terms_cleans_unclosed_brackets_and_short_fragments():
    from shared.asset_ref_compat import strip_terms_preserving_fixed_env

    cleaned = strip_terms_preserving_fixed_env(
        "水面平静，窗棂，远处青瓦房屋（木构，灯火通明。",
        ["灯火"],
    )
    assert cleaned == "水面平静，远处青瓦房屋木构。"

    cleaned_brackets = strip_terms_preserving_fixed_env(
        "水面平静，可容2-3人）泊于荷叶之间，灯火通明。",
        ["可容", "泊于", "灯火"],
    )
    assert cleaned_brackets == "水面平静。"

    # 并列结构中未命中的独立固定环境子句保留，命中一侧整段丢弃
    cleaned_coord = strip_terms_preserving_fixed_env(
        "开阔河湾水面与测试木舟，测试灯笼。",
        ["测试木舟", "测试灯笼"],
    )
    assert cleaned_coord == "开阔河湾水面。"


def test_period_rewrite_strips_extended_sky_color_conflicts_by_whole_clause():
    from step02a_frame_gen.asset_gen import _build_period_scene

    scene = {
        "identifier": "河湾渡口",
        "location": "河湾渡口",
        "weather": "微风",
        "time_of_day": "黄昏至夜晚",
        "color_tone": "混合",
        "wide_desc": (
            "开阔河湾水面与垂柳，石桥横跨溪流，远山青翠。"
            "红日半没，余晖将云层染成烟红，残日余光染红山脊，"
            "落霞与火烧云铺展，晚风拂过，金光与金边闪烁，日影西斜。"
            "光线从画左低角度斜照，荷叶边缘镀金。"
            "入夜后转为冷蓝月色，弦月斜挂天边，星光初现，月光从画上方洒落，水面碎月摇晃。"
            "残星点点，星影稀疏，夜风轻拂，夜雾弥漫，夜露凝结，月影摇曳，月轮低悬。"
        ),
        "near_desc": (
            "近景水面与石阶，荷叶连片。"
            "红日半没，余晖将云层染成烟红，光线从画左低角度斜照，荷叶边缘镀金，"
            "水面碎月摇晃，月影婆娑，月轮低垂。"
        ),
    }
    dusk = _build_period_scene(scene, "dusk")
    night = _build_period_scene(scene, "night")
    day = _build_period_scene(scene, "day")

    for field in ("wide_desc", "near_desc"):
        for term in ("碎月", "月影", "月轮", "残星", "星影", "夜风", "夜雾", "夜露"):
            assert term not in dusk[field], (field, term)
        for term in (
            "红日", "残日", "落霞", "烟红", "火烧云", "晚风", "金光",
            "镀金", "金边", "低角度斜照", "斜照", "日影", "余光",
        ):
            assert term not in night[field], (field, term)
        for term in (
            "红日", "残日", "落霞", "烟红", "镀金", "余光",
            "低角度斜照", "斜照", "碎月", "月影", "月轮",
        ):
            assert term not in day[field], (field, term)

    # 跨时段分句整句清除，不留「云层染成」「半没」「边缘镀金」等残片
    for literal in (
        "红日半没", "余晖将云层染成烟红", "云层染成", "半没",
        "光线从画左低角度斜照", "荷叶边缘镀金", "边缘镀金", "低角度斜照",
    ):
        assert literal not in night["wide_desc"], literal
        assert literal not in day["wide_desc"], literal
    for field in ("wide_desc", "near_desc"):
        assert "水面碎月摇晃" not in dusk[field], field
        assert "水面碎月摇晃" not in day[field], field

    # 目标时段允许的既有天象保留：dusk 保留夕阳暖光；night 保留冷蓝月夜
    for allowed in ("红日半没", "云层染成烟红", "荷叶边缘镀金"):
        assert allowed in dusk["wide_desc"], allowed
    assert "冷蓝月色" in night["wide_desc"]
    assert "水面碎月摇晃" in night["wide_desc"]
    assert "水面碎月摇晃" in night["near_desc"]

    # 固定环境描述完整保留，标点无孤立残片
    for fixed in ("开阔河湾水面", "垂柳", "石桥", "溪流", "远山"):
        assert fixed in dusk["wide_desc"], fixed
        assert fixed in night["wide_desc"], fixed
        assert fixed in day["wide_desc"], fixed
    assert "近景水面与石阶" in dusk["near_desc"]
    assert "荷叶连片" in night["near_desc"]
    for output in (dusk, night, day):
        for field in ("wide_desc", "near_desc"):
            body = output[field]
            assert not re.search(r"[，、；;]{2,}", body), (field, body)
            assert not re.search(r"[，、；;][。！？!?]", body), (field, body)

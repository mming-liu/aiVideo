# -*- coding: utf-8 -*-
"""v6.52 帧图修复单元测试：参考图防泄漏 / 前景体型锚 / 船宽矛盾 / 人数锚.

hook ff 实测三问题：前景神秘人巨人化、船尾多出第 4 个蒙面人（参考图全身
站姿立绘照抄）、船宽 prompt 自相矛盾（desc 内嵌 1.4米 vs 注入 1.6米）。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import pytest

from PIL import Image

from shared.portrait_stitch import crop_head_portrait, _HEAD_BOX
from shared.ref_compose import _SHEET_LABELS, describe_ref
from shared.vimax_bridge import _extract_char_layout, _inject_object_size_anchor


# ── B. 前景体型锚（per-character）───────────────────────────────────

_CHARS = [{"identifier": "杨旭"}, {"identifier": "听香"}, {"identifier": "刺客"}]


def _hook_shot() -> dict:
    return {
        "ff_desc": "神秘人半身探出水面直指杨旭，听香在旁惊愕",
        "char_layout": [
            {"name": "刺客", "position": "画左前景", "surface": "船头水面交界处",
             "facing": "面朝画右的杨旭"},
            {"name": "杨旭", "position": "画右", "surface": "船头甲板", "facing": "仰卧"},
            {"name": "听香", "position": "画右中景", "surface": "中舱边缘", "facing": "面向船头"},
        ],
    }


def test_scale_anchor_foreground_entry_only():
    """前景条目带体型锚，中景条目不带（per-character 精确性）."""
    shot = _hook_shot()
    block = _extract_char_layout(shot, _CHARS, role_scan_text=shot["ff_desc"])
    assert "非巨人" in block
    i_k = block.find("刺客")
    i_y = block.find("杨旭")
    seg_k = block[i_k:i_y if i_y > i_k else len(block)]
    assert "体型与画面其他人物相当" in seg_k
    i_t = block.find("听香")
    seg_t = block[i_t:i_t + 60] if i_t >= 0 else ""
    assert "体型" not in seg_t


def test_scale_anchor_dynamic_verb_not_in_pose_table():
    """跃上/扑出/破水不在 _KF_POSE_STATES，但前景+这些动词必须触发体型锚."""
    shot = {
        "ff_desc": "张十三跃上小舟，俯身看向杨旭",
        "char_layout": [
            {"name": "张十三", "position": "画右前景", "surface": "船舷", "facing": "俯身"},
        ],
    }
    block = _extract_char_layout(
        shot, [{"identifier": "张十三"}, {"identifier": "杨旭"}],
        role_scan_text=shot["ff_desc"])
    assert "非巨人" in block


def test_scale_anchor_not_on_midshot():
    """无前景/无动态词 → 不注入体型锚（不污染常规镜头）."""
    shot = {
        "ff_desc": "听香站在船中",
        "char_layout": [{"name": "听香", "position": "画右中景", "facing": "面向画左"}],
    }
    block = _extract_char_layout(
        shot, [{"identifier": "听香"}], role_scan_text=shot["ff_desc"])
    assert "非巨人" not in block


def test_scale_anchor_idempotent():
    """同输入两次结果一致."""
    shot = _hook_shot()
    b1 = _extract_char_layout(shot, _CHARS, role_scan_text=shot["ff_desc"])
    b2 = _extract_char_layout(shot, _CHARS, role_scan_text=shot["ff_desc"])
    assert b1 == b2


# ── C1. 内嵌尺寸剥离 + 船宽相对锚 ──────────────────────────────────

def test_embedded_size_strip_both_formats():
    """两种实测内嵌格式整段剥离：「（宽1.4米，可容3人）」「（长6米宽1.4米无篷舴艋舟）」."""
    import re
    strip = lambda s: re.sub(r"[（(][^（）()]*\d+(?:\.\d+)?米[^（）()]*[）)]", "", s)
    t1 = strip("杨旭躺船上，无篷舴艋舟（宽1.4米，可容3人）停在水面")
    t2 = strip("（长6米宽1.4米无篷舴艋舟）船头，特写匕首")
    assert "1.4米" not in t1 and "可容3人" not in t1
    assert "6米" not in t2 and "1.4米" not in t2
    assert "杨旭躺船上" in t1 and "停在水面" in t1


def test_embedded_size_strip_idempotent():
    """同文本跑两次结果一致."""
    import re
    strip = lambda s: re.sub(r"[（(][^（）()]*\d+(?:\.\d+)?米[^（）()]*[）)]", "", s)
    t = "舴艋舟（宽1.4米，可容3人）靠岸"
    assert strip(strip(t)) == strip(t)


# ── 去重不得改变语义（2026-11-08 复核 P1）─────────────────────────────
@pytest.mark.parametrize("text", [
    "画面文字：不，放行。画面文字：不放行。",
    "甲站左，乙站右。甲站左、乙站右。",
    "少年（左）持刀。少年左持刀。",
    "他说：走。他说走。",
])
def test_dedupe_keeps_semantically_different_clauses(text):
    from shared.vimax_bridge import _dedupe_prompt_clauses
    out = _dedupe_prompt_clauses(text)
    # 标点不同 ⇒ 语义不同 ⇒ 一句都不能删
    assert out.count("。") == text.count("。"), out


def test_dedupe_removes_only_byte_identical_clauses():
    from shared.vimax_bridge import _dedupe_prompt_clauses
    text = "甲站左，乙站右。丙在门外。甲站左，乙站右。"
    out = _dedupe_prompt_clauses(text)
    assert out.count("甲站左，乙站右") == 1
    assert "丙在门外" in out


# ── 本帧可见性名单（2026-11-08 WP2）──────────────────────────────────
_CHARS3 = [{"identifier": "甲"}, {"identifier": "乙"}, {"identifier": "丙"}]


def _shot_with_layout(ff, lf, *, desc="甲与乙在船头"):
    return {"ff_desc": desc, "lf_desc": desc,
            "frame_layouts": {"ff": ff, "lf": lf}}


def _roster(out: str) -> str:
    i = out.find("【人物数量限制】")
    return out[i:i + 120] if i >= 0 else ""


def test_roster_follows_first_frame_visibility():
    from shared.style_prefix import add_image_strict_constraints
    shot = {"ff_desc": "甲与乙在船头，丙在岸上",
            "lf_desc": "甲与丙在船头，乙已离开",
            "frame_layouts": {
                "ff": [{"name": "甲", "on_screen": True},
                       {"name": "乙", "on_screen": True},
                       {"name": "丙", "on_screen": False}],
                "lf": [{"name": "甲", "on_screen": True},
                       {"name": "丙", "on_screen": True},
                       {"name": "乙", "on_screen": False}]}}
    ff = add_image_strict_constraints("x", "首帧", shot=shot, characters=_CHARS3)
    lf = add_image_strict_constraints("x", "尾帧", shot=shot, characters=_CHARS3)
    # 首帧看见甲、乙；尾帧看见甲、丙 —— 人数与名单都必须跟着本帧走
    assert "总共2人" in ff and "总共2人" in lf, (ff[-160:], lf[-160:])
    ff_names = ff[ff.find("【人物数量限制】"):][:40]
    lf_names = lf[lf.find("【人物数量限制】"):][:40]
    assert "乙" in ff_names and "丙" not in ff_names, ff_names
    assert "丙" in lf_names and "乙" not in lf_names, lf_names


def test_roster_keeps_full_list_when_all_off_screen():
    from shared.style_prefix import add_image_strict_constraints
    shot = _shot_with_layout(
        [{"name": "甲", "on_screen": False}, {"name": "乙", "on_screen": False}],
        [{"name": "甲", "on_screen": False}])
    ff = _roster(add_image_strict_constraints("x", "首帧", shot=shot, characters=_CHARS3))
    assert "总共0人" in ff, ff       # S03 契约统一：显式全离屏明确无人出镜（不再退回全员）


def test_roster_without_layout_keeps_everyone():
    from shared.style_prefix import add_image_strict_constraints
    shot = {"ff_desc": "甲与乙在船头", "lf_desc": "甲与乙在船头"}
    out = _roster(add_image_strict_constraints("x", "首帧", shot=shot, characters=_CHARS3))
    assert "甲" in out and "乙" in out, out


def test_roster_includes_on_screen_extras():
    from shared.style_prefix import add_image_strict_constraints
    shot = _shot_with_layout([{"name": "甲", "on_screen": True},
                              {"name": "群演老农", "on_screen": True}],
                             [{"name": "甲", "on_screen": True}])
    ff = _roster(add_image_strict_constraints("x", "首帧", shot=shot, characters=_CHARS3))
    assert "群演老农" in ff, ff


def test_roster_matches_alias_names():
    """布局写的是别名、角色记录写的是身份名：按身份判定可见性，不能把别名当陌生人."""
    from shared.style_prefix import add_image_strict_constraints
    # 威胁源在脚本里是"刺客"，合规替换后正文/布局写成"神秘人"
    chars = [{"identifier": "刺客"}, {"identifier": "乙"}]
    shot = {"ff_desc": "神秘人与乙在船头", "lf_desc": "乙独自在船头",
            "frame_layouts": {
                "ff": [{"name": "神秘人", "on_screen": True},
                       {"name": "乙", "on_screen": True}],
                "lf": [{"name": "乙", "on_screen": True}]}}
    ff = add_image_strict_constraints("x", "首帧", shot=shot, characters=chars)
    assert "总共2人" in ff, ff[-200:]
    lf = add_image_strict_constraints("x", "尾帧", shot=shot, characters=chars)
    assert "总共1人" in lf, lf[-200:]


# ── 载体构图锚（2026-11-08：由 support.kind 驱动，不再只认船）──────
def _support_shot(kind, people=("甲", "乙"), sid="s1"):
    return {"ff_desc": "同乘", "lf_desc": "同乘",
            "frame_layouts": {"ff": [
                {"name": n, "on_screen": True,
                 "support": {"id": sid, "kind": kind, "surface": "中段"},
                 "pose": "坐着"}
                for n in people]}}


@pytest.mark.parametrize("kind", ["窄身舴艋舟", "有篷马车"])
@pytest.mark.parametrize("frame_kind,layout_key", [("first_frame", "ff"), ("last_frame", "lf")])
def test_composed_prompt_preserves_camera_and_support(kind, frame_kind, layout_key):
    from shared.vimax_bridge import compose_frame_prompt
    shot = _support_shot(kind, people=("甲", "乙", "丙"))
    layout = shot["frame_layouts"]["ff"]
    for item, position in zip(layout, ["画右", "画左", "后方"]):
        item["position"] = position
    shot["frame_layouts"][layout_key] = layout
    shot["camera_movement"] = "固定机位"
    desc = "平视近景，甲在画右，乙在画左，丙在后方。"
    shot["ff_desc"] = shot["lf_desc"] = "甲与乙同乘，丙在后方。"
    out = compose_frame_prompt(shot, [{"identifier": n} for n in ("甲", "乙", "丙")],
                               frame_kind, desc=desc)
    assert desc in out
    for name in ("甲", "乙", "丙"):
        assert f"{name}位于同一{kind}的中段" in out
    assert "不落入承载面外侧" in out
    for invented in ("微俯视", "80%", "宽体敞口", "完整出现在画面", "【船内站位】"):
        assert invented not in out
    if frame_kind == "last_frame":
        assert "机位固定" in out


def test_composed_prompt_preserves_distinct_supports_and_absence():
    from shared.vimax_bridge import compose_frame_prompt
    shot = _support_shot("小艇", people=("甲", "乙", "丙"))
    layout = shot["frame_layouts"]["ff"]
    layout[1]["support"] = {"id": "shore", "kind": "石岸", "surface": "台阶"}
    layout[2]["on_screen"] = False
    shot["ff_desc"] = shot["lf_desc"] = "甲与乙同乘，丙在后方。"
    out = compose_frame_prompt(shot, [{"identifier": n} for n in ("甲", "乙", "丙")],
                               "first_frame", desc="甲坐在艇内，乙站在岸上。")
    assert "甲位于小艇的中段" in out
    assert "乙位于石岸的台阶" in out
    assert "丙位于" not in out
    assert "同一小艇" not in out


# ── 媒体过期按镜判定（2026-11-08 WP2-5）─────────────────────────────
def test_frame_content_hash_is_per_shot_and_change_sensitive():
    from shared.vimax_bridge import _get_frame_content_hash
    chars = [{"identifier": "甲"}, {"identifier": "乙"}]
    a = {"index": 1, "ff_desc": "甲站在船头", "lf_desc": "甲坐下"}
    b = {"index": 2, "ff_desc": "乙在岸上", "lf_desc": "乙离开"}

    def h(shot, kind="first_frame"):
        return _get_frame_content_hash(shot, characters=chars, frame_kind=kind)

    # 内容不变 ⇒ 同摘要 ⇒ 旧帧可复用
    assert h(a) == h(dict(a))
    # 只有 a 的 ff_desc 变了 ⇒ 只有 a 失效
    changed = dict(a, ff_desc="甲跌入水中")
    assert h(changed) != h(a)
    assert h(b) == h(dict(b))
    # 改尾帧只废尾帧：首帧不受影响（未受影响媒体保持可用）
    lf_changed = dict(a, lf_desc="甲站起"
                      )
    assert h(lf_changed, "last_frame") != h(a, "last_frame")
    assert h(lf_changed, "first_frame") == h(a, "first_frame")


def test_reference_change_invalidates_frame(tmp_path):
    from shared.vimax_bridge import _get_frame_content_hash
    shot = {"index": 3, "ff_desc": "丙在门口", "lf_desc": "丙转身"}
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"ref-1")
    before = _get_frame_content_hash(shot, reference_paths=[str(ref)],
                                     frame_kind="first_frame")
    ref.write_bytes(b"ref-2")
    after = _get_frame_content_hash(shot, reference_paths=[str(ref)],
                                    frame_kind="first_frame")
    assert before != after, "参考图内容变化必须让旧帧失效"


def test_boat_size_anchor_uses_only_sourced_attributes(tmp_path, monkeypatch):
    """S04（2026-11-13）：只注入有来源的名称/形制/长宽，不再补肩宽比例或裁切构图.

    旧契约注入「船宽约为人物肩宽的三倍」「只画船头/船舷局部…船体向画外延伸」——
    两段都没有输入来源（S04 复核点名），必须删除。
    """
    import json
    chapter = tmp_path / "chapter_x"
    chapter.mkdir()
    script = {"scene_objects": {"照月湾小舟": {
        "category": "船", "subtype": "窄身无篷舴艋舟",
        "length_m": 7.0, "width_m": 1.6}}}
    (chapter / "script_result.json").write_text(
        json.dumps(script, ensure_ascii=False), encoding="utf-8")
    # 兼容带参调用（script_file() 会以 chapter_dir(chapter) 形式间接调用）
    monkeypatch.setattr("shared.paths.chapter_dir", lambda *a, **k: chapter)
    shot = {"location": "小舟上", "ff_desc": "近景，甲仰卧船头"}
    from shared.spatial_contract import build_spatial_context
    out = _inject_object_size_anchor(shot, "近景，甲仰卧船头",
                                     spatial_context=build_spatial_context(script))
    assert "舴艋舟" in out
    assert "成人身高" in out and "4.1 倍" in out
    # WP2b：脚/坐姿有支撑与「完整入画」解耦——只写承载面接触，不写“完整位于”
    assert "在船人物的脚或坐姿落在船舱木板内侧" in out
    assert "完整位于船舱木板内" not in out
    assert "肩宽" not in out
    assert "只画船头" not in out and "向画外延伸" not in out


def test_boat_size_anchor_does_not_strip_sizes_without_a_source(tmp_path, monkeypatch):
    """S04（2026-11-13）：未命中 scene_objects 时不得先删掉 desc 里的尺寸."""
    chapter = tmp_path / "chapter_x"
    chapter.mkdir()
    (chapter / "script_result.json").write_text(
        '{"scene_objects": {}}', encoding="utf-8")
    monkeypatch.setattr("shared.paths.chapter_dir", lambda *a, **k: chapter)
    shot = {"location": "码头", "ff_desc": "渡船（长6米）靠岸"}
    out = _inject_object_size_anchor(shot, "渡船（长6米）靠岸")
    assert out == "渡船（长6米）靠岸"


# ── A1/A3. 肖像裁切 + 参考表标签 ───────────────────────────────────

def test_crop_head_portrait_window_and_aspect():
    """裁切窗口 = _HEAD_BOX；crop 不拉伸（像素宽高比 = 源图对应区域比例）."""
    img = Image.new("RGB", (1338, 768), (180, 180, 180))
    c = crop_head_portrait(img)
    l, t, r, b = _HEAD_BOX
    expect = (int(1338 * r) - int(1338 * l), int(768 * b) - int(768 * t))
    assert c.size == expect
    # crop 语义保证不变形：裁后像素比 == 源图该区域像素比（int 取整容差 <1%）
    src_ratio = img.width * (r - l) / (img.height * (b - t))
    out_ratio = c.width / c.height
    assert abs(src_ratio - out_ratio) < 0.01


def test_chars_sheet_label_semantics():
    """chars 标签：保留项（面部/发型/上装）与禁止项（站姿/持物/人数）并存."""
    label = _SHEET_LABELS["chars"]
    for keep in ("面部", "发型", "上装"):
        assert keep in label, f"缺少保留项 {keep}"
    for ban in ("站姿", "持物", "人数", "以文字描述为准"):
        assert ban in label, f"缺少禁止项 {ban}"


def test_describe_ref_recognizes_crop_cache():
    """portrait_crops 裁像缓存有专属用途标签（拼图与单图路径一致）."""
    p = str(Path("vimax_working") / "portrait_crops" / "刺客_front.png")
    label = describe_ref(p)
    assert "头肩" in label and "禁止" in label


# ── D. 人数锚两层补强 ──────────────────────────────────────────────

def test_count_anchor_reuse_ban_when_threat_visible():
    """威胁可见：人数限制含「复制/复用」禁令（第 4 蒙面人=别名复用漏网）."""
    from shared.style_prefix import add_image_strict_constraints
    shot = {
        "location": "小舟上",
        "ff_desc": "神秘人半身探出水面直指杨旭，听香在旁惊愕",
        "lf_desc": "", "motion_desc": "",
        "char_layout": _hook_shot()["char_layout"],
    }
    out = add_image_strict_constraints("神秘人半身探出水面", "首帧", shot=shot,
                                       characters=_CHARS)
    assert "复制/复用" in out and "只出现一次" in out


def test_count_anchor_invisible_threat_shows_entity_count():
    """威胁仅黑影：人数只数实体角色，黑影不计入且防「第二个黑影」.

    2026-08-29：措辞从「禁止…第二个黑影、第二个{名单}」改为「黑影只允许出现一个；
    禁止出现任何其他人物或第二名{名单}角色」——把「黑影」从禁止从句移出，
    避免命中 `禁止[^\n。]{0,24}?(黑影|人影)` 自检器（与剧情伏笔「水下黑影轮廓」自触）。
    """
    from shared.style_prefix import add_image_strict_constraints
    shot = {
        "location": "小舟上",
        # 含威胁名（has_threat）但黑影/水下非实体词压过可见性 → invisible 分支
        "ff_desc": "神秘人化作水下黑影一闪而过，杨旭仰卧未觉，听香在旁未察",
        "lf_desc": "", "motion_desc": "",
    }
    out = add_image_strict_constraints("杨旭仰卧，水下黑影", "首帧", shot=shot,
                                       characters=_CHARS)
    assert "不计入实体人数" in out
    # 新措辞：正向陈述「黑影只允许出现一个」+ 禁止「第二名{名单}角色」
    assert "黑影只允许出现一个" in out
    # 「第二名杨旭、听香角色」是连续子串；分别断言前 2 字 + 完整名单
    assert "第二名杨旭" in out and "听香角色" in out
    # 旧措辞「第二个黑影、第二个{名单}」必须废除（避免自触）
    assert "第二个黑影" not in out


def test_invisible_threat_wording_no_self_contradiction():
    """2026-08-29：新增 — 新措辞代入最终 prompt 跑矛盾自检器，必须 0 报矛盾.

    旧措辞「禁止…第二个黑影」+ 剧情「水下黑影轮廓」会触发对称矛盾
    （禁止[^\n。]{0,24}?(黑影|人影) 命中 24 字内的「黑影」），导致 shot
    fail-fast 整条链路崩。新措辞把「黑影」从禁止从句移出，正向陈述防第二黑影。

    走 invisible_only 分支：ff_desc 只让威胁以"水下黑影"形式出现（无完整
    刺客站姿/可见实体特征），触发 _threat_invisible_only=True → 应用新措辞。
    """
    from shared.style_prefix import add_image_strict_constraints
    from shared.prompt_contradiction import find_contradictions
    shot = {
        "location": "小舟上",
        "ff_desc": "神秘人化作水下黑影一闪而过，杨旭仰卧未觉，听香在旁未察",
        "lf_desc": "", "motion_desc": "",
    }
    base = "杨旭仰卧，水下黑影，"
    tail = add_image_strict_constraints(base, "首帧", shot=shot, characters=_CHARS)
    full = base + tail
    issues = find_contradictions(full)
    # 必须不报「对称矛盾：…禁止条款又禁掉它」
    assert not any("对称矛盾" in i for i in issues), \
        f"新措辞不应触发黑影自触矛盾，实测 issues={issues}"


def test_hard_count_anchor_from_char_layout():
    """char_layout ≥3 条 → 人数硬锚带名单（防线2）.

    2026-11-08：硬锚文案已不含"逐个清点"（那是代码注释），改为核对锚点+三人名单。
    """
    from shared.style_prefix import add_image_strict_constraints
    shot = _hook_shot()
    out = add_image_strict_constraints("神秘人半身探出水面", "首帧", shot=shot,
                                       characters=_CHARS)
    assert "【画面人数硬锚】" in out
    anchor = out[out.index("【画面人数硬锚】"):]
    for name in ("杨旭", "听香", "神秘人"):
        assert name in anchor, f"硬锚缺 {name}: {anchor[:80]}"


# ── 防线1. QC 人数断言 ─────────────────────────────────────────────

def test_qc_prompt_person_count_assertion(monkeypatch):
    """QC prompt 含具体人数断言（名单 N 人、多于 N+tolerance → critical）.

    v6.53 A.0：容差默认 0（try1 的 4 人图 vs 名单 3 人曾因 +1 容差漏放）。
    2026-11-08：本机 .env 设了 QC_PERSON_TOLERANCE=1，测试必须显式钉 0，
    否则断言随环境漂移。
    """
    import shared.image_qc as _qc
    monkeypatch.setattr(_qc, "_PERSON_TOLERANCE", 0, raising=False)
    from shared.image_qc import build_qc_prompt
    shot = {"scene": "照月湾", "main_subject": "神秘人",
            "ff_desc": "神秘人半身探出水面", "char_layout": _hook_shot()["char_layout"]}
    prompt = build_qc_prompt(shot, "first_frame", _CHARS)
    assert "extra_person" in prompt
    assert "多于 3" in prompt  # 3 人名单 + 容差 0
    assert "critical" in prompt


def test_qc_extra_person_category_in_whitelist():
    """extra_person 在类别白名单，模型返回可归一化不被丢弃."""
    from shared.image_qc import _map_category, _VALID_CATEGORIES
    assert "extra_person" in _VALID_CATEGORIES
    assert _map_category("extra_person") == "extra_person"

@pytest.mark.parametrize("frame_kind", ["first_frame", "last_frame"])
def test_qc_prompt_uses_generation_composer(frame_kind):
    from copy import deepcopy
    from shared.vimax_bridge import _build_final_frame_prompt, compose_frame_prompt
    shot = _support_shot("有篷渡船")
    shot["frame_layouts"]["lf"] = deepcopy(shot["frame_layouts"]["ff"])
    shot["ff_desc"] = shot["lf_desc"] = "甲坐在左侧，乙站在右侧。"
    chars = [{"identifier": "甲"}, {"identifier": "乙"}]
    desc = "平视近景，甲坐在左侧，乙站在右侧。"
    assert _build_final_frame_prompt(deepcopy(shot), desc, frame_kind, chars) == compose_frame_prompt(
        deepcopy(shot), chars, frame_kind, desc=desc)

@pytest.mark.parametrize("frame_kind,key", [("first_frame", "ff"), ("last_frame", "lf")])
@pytest.mark.parametrize("shared_support", [True, False])
def test_support_prompt_policy_scopes_cache_version(monkeypatch, frame_kind, key, shared_support):
    from copy import deepcopy
    import shared.vimax_bridge as bridge
    shot = _support_shot("窄身小艇")
    shot["frame_layouts"][key] = deepcopy(shot["frame_layouts"]["ff"])
    if not shared_support:
        shot["frame_layouts"][key][1]["support"]["id"] = "another"
    original_sha256 = bridge.hashlib.sha256
    inputs = []

    def capture(data=b""):
        inputs.append(data)
        return original_sha256(data)

    monkeypatch.setattr(bridge.hashlib, "sha256", capture)
    bridge._get_frame_content_hash(shot, frame_kind=frame_kind)
    assert (b"support_prompt=relations_only_v1" in inputs[-1]) is shared_support


def test_carriage_size_clause_requires_horse_and_grounded_wheels():
    from shared.vimax_bridge_parts.contract_and_refs import _size_clause
    clause = _size_clause("乙家马车", {
        "category": "车", "subtype": "两轮带篷载客马车",
        "length_m": 3.5, "width_m": 1.6, "capacity": "可容2-3人乘坐",
    })
    assert "拉车马匹" in clause
    assert "车轮稳稳着地" in clause
    assert "严禁出现无马孤立车架" in clause


def test_augment_portrait_characters_adds_cross_shot_and_subject_roles_only():
    from shared.vimax_bridge_parts.contract_and_refs import _augment_portrait_characters
    script = {
        "characters": [{"identifier": "主角甲", "is_visible": True}],
        "scene_objects": {"甲家马车": {"category": "车", "consistent_terms": ["马车"]}},
        "shots": [
            {
                "index": 1,
                "main_subject": "配角乙",
                "frame_layouts": {"ff": [{"name": "配角乙", "states": ["青衫"]}, {"name": "群演"}]},
            },
            {
                "index": 2,
                "main_subject": "空镜",
                "frame_layouts": {"ff": []},
            },
            {
                "index": 3,
                "main_subject": "甲家马车",
                "frame_layouts": {"ff": [{"name": "刺客丙", "states": ["黑衣", "离场"]}]},
            },
            {
                "index": 4,
                "main_subject": "主角甲",
                "frame_layouts": {"ff": [{"name": "刺客丙", "states": ["蒙面"]}]},
            },
        ],
    }
    res = _augment_portrait_characters(script)
    ids = [c["identifier"] for c in res]
    assert "主角甲" in ids
    assert "配角乙" in ids
    assert "刺客丙" in ids
    assert "甲家马车" not in ids
    assert "群演" not in ids
    assert "空镜" not in ids
    assassin = next(c for c in res if c["identifier"] == "刺客丙")
    assert "离场" not in assassin["static_features"]


def test_tone_anchor_treats_lantern_night_as_night():
    from shared.vimax_bridge_parts.contract_and_refs import _inject_tone_anchor
    out = _inject_tone_anchor(
        {"color_tone": "暖金", "ff_desc": "青年提灯笼推门而出，夜幕深沉"},
        "青年推门而出",
    )
    assert "【夜景硬色调】" in out
    assert "深蓝夜空" in out and "局部暖光" in out


def test_downstream_prioritizes_explicit_time_of_day(tmp_path, monkeypatch):
    from PIL import Image
    from shared.assets_bank import SceneAssetsBank
    from shared.vimax_bridge_parts.contract_and_refs import (
        _collect_scene_asset_refs,
        _inject_tone_anchor,
    )
    from step02a_frame_gen.asset_gen import _detect_scene_periods

    # 1. 显式 time_of_day="night" 时即便 color_tone="暖金" 且无夜景关键词也走夜景硬色调
    night_out = _inject_tone_anchor(
        {"time_of_day": "night", "color_tone": "暖金", "ff_desc": "车夫举灯走出大门"},
        "车夫走出大门",
    )
    assert "【夜景硬色调】" in night_out

    # 2. 显式 time_of_day="day" 时不被偶发"灯笼"词误判为夜景
    day_out = _inject_tone_anchor(
        {"time_of_day": "day", "color_tone": "明朗日光", "ff_desc": "门廊挂着旧灯笼，行人经过"},
        "行人经过",
    )
    assert "【夜景硬色调】" not in day_out

    # 3. _detect_scene_periods 优先消费 shot.time_of_day
    periods = _detect_scene_periods(
        "河湾",
        {"identifier": "河湾", "consistent_terms": ["河湾"]},
        script={
            "shots": [
                {"scene": "河湾", "time_of_day": "dusk", "ff_desc": "普通水面"},
                {"scene": "河湾", "time_of_day": "night", "ff_desc": "普通水面"},
            ]
        },
    )
    assert set(periods) == {"dusk", "night"}

    # 4. _collect_scene_asset_refs 优先消费 shot.time_of_day
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    bank_dir = tmp_path / "scenes_bank"
    sdir = bank_dir / "河湾"
    sdir.mkdir(parents=True)
    wide_dusk = sdir / "wide_dusk.png"
    near_night = sdir / "near_night.png"
    Image.new("RGB", (64, 64), (200, 120, 40)).save(wide_dusk)
    Image.new("RGB", (64, 64), (10, 20, 80)).save(near_night)

    bank = SceneAssetsBank(bank_dir=bank_dir)
    bank.register_scene({"identifier": "河湾", "location": "河湾", "time_of_day": "黄昏至夜晚", "wide_desc": "黄昏与夜晚"}, chapter_num=1)
    bank.set_assets("河湾", {"wide": {"path": str(wide_dusk), "description": "dusk"}}, source="generated")
    entry = bank.get_scene("河湾")
    entry["period_images"] = {
        "dusk": {"wide": str(wide_dusk), "video_style": "anime"},
        "night": {"near": str(near_night), "video_style": "anime"},
    }
    bank.save()

    _Orig = SceneAssetsBank
    monkeypatch.setattr("shared.assets_bank.SceneAssetsBank", lambda: _Orig(bank_dir=bank_dir))
    picked = _collect_scene_asset_refs({
        "index": 14, "scene": "河湾", "location": "河湾",
        "time_of_day": "night", "color_tone": "暖金", "ff_desc": "青年推门而出",
    })
    assert picked == [str(near_night)]


def test_size_clause_respects_structure_narrow_boat_and_handcart():
    from shared.vimax_bridge_parts.contract_and_refs import _inject_object_size_anchor, _size_clause

    # 1. structure 含无篷 → 锁死平底敞口木舟，严禁船篷或乌篷
    open_boat = _size_clause("小舟", {
        "category": "船", "subtype": "木舟", "structure": "平底无篷，舱面敞开",
        "length_m": 4.5, "width_m": 1.2, "capacity": "可容2-3人",
    })
    assert "严禁出现船篷、乌篷" in open_boat

    # 2. 独木舟/仅容一人 → 不硬写 2-3 名成人
    narrow_boat = _size_clause("独木舟", {
        "category": "船", "subtype": "独木舟", "length_m": 3.0, "width_m": 0.7, "capacity": "仅容一人",
    })
    assert "2–3 名成人" not in narrow_boat
    assert "窄身单人木舟" in narrow_boat

    # 3. 手推独轮车 → 不硬加双轮带篷和拉车马匹
    handcart = _size_clause("手推车", {
        "category": "车", "subtype": "木质独轮手推车", "length_m": 1.8, "width_m": 0.8, "capacity": "可载货",
    })
    assert "双轮带篷" not in handcart and "拉车马匹" not in handcart

    # 4. 非远景/非全景船戏注入构图余量约束
    out = _inject_object_size_anchor(
        {
            "location": "河湾",
            "ff_desc": "中景，角色甲盘坐船头",
            "frame_layouts": {
                "ff": [{"name": "角色甲", "on_screen": True, "support": {"id": "sp_boat", "relation": "sitting_in"}}],
            },
        },
        "中景，角色甲盘坐船头",
        spatial_context={
            "contract_version": 1,
            "scene_objects": {"小舟": {"category": "船", "subtype": "敞口木舟", "length_m": 4.5, "width_m": 1.2}},
            "spaces": [{"id": "sp_boat", "scene_object": "小舟"}],
        },
        frame_id="ff",
    )
    assert "物体首尾自然延伸出 9:16 画框之外" in out


def test_tone_anchor_covers_charcoal_stove_and_cart_lamp():
    from shared.vimax_bridge_parts.contract_and_refs import _inject_tone_anchor
    out = _inject_tone_anchor(
        {"time_of_day": "night", "color_tone": "暖金炉火+冷蓝夜色", "ff_desc": "角色甲在船舱炭炉旁温酒"},
        "角色甲温酒",
    )
    assert "【夜景硬色调】" in out and "局部暖光" in out


def test_augment_portrait_characters_does_not_split_known_compound_name():
    from shared.vimax_bridge_parts.contract_and_refs import _augment_portrait_characters
    script = {
        "characters": [{"identifier": "甲与乙"}],
        "shots": [{"index": 1, "main_subject": "甲与乙", "frame_layouts": {"ff": []}}],
    }
    res = _augment_portrait_characters(script)
    assert [c["identifier"] for c in res] == ["甲与乙"]


def test_lf_real_send_matches_execution_plan_prompt_and_refs(tmp_path, monkeypatch):
    import asyncio
    from PIL import Image
    from shared.vimax_bridge import (
        _gen_last_frame_async,
        _is_cross_subject_lf_cut,
        _select_lf_buckets,
    )
    from step02a_frame_gen.execution_plan import build_visual_plan

    # 同场固定机位离场（即使 lf 无人）不是跨主体切镜
    fixed_exit_shot = {
        "index": 22,
        "scene": "别院大门",
        "location": "别院大门",
        "camera_movement": "固定机位",
        "time_of_day": "night",
        "color_tone": "冷蓝夜色+灯笼暖黄",
        "ff_desc": "车夫丙坐车辕于敞开大门前",
        "lf_desc": "马车驶离，大门空荡",
        "motion_desc": "马车驶出大门",
        "frame_layouts": {
            "ff": [{"name": "车夫丙", "on_screen": True, "position": "画中", "pose": "坐车辕", "gaze_target": "画右", "props": []}],
            "lf": [{"name": "车夫丙", "on_screen": False, "position": "画外", "pose": "驶离", "gaze_target": "无", "props": []}],
        },
    }
    assert _is_cross_subject_lf_cut(fixed_exit_shot) is False

    shots_dir = tmp_path / "shots"
    sdir = shots_dir / "22"
    sdir.mkdir(parents=True)
    ff = sdir / "first_frame.png"
    Image.new("RGB", (64, 64), (20, 30, 50)).save(ff)
    assert _select_lf_buckets(fixed_exit_shot, ff, [("scene", ["s.png"])])[0] == ("frame", [str(ff)])

    script = {
        "script_revision": "rev-test-1",
        "chapter_index": 1,
        "book_name": "测试小说",
        "characters": [{"identifier": "车夫丙"}],
        "shots": [fixed_exit_shot],
    }
    monkeypatch.setattr("shared.vimax_bridge.shot_work_dir", lambda idx: shots_dir / str(idx))
    monkeypatch.setattr("shared.vimax_bridge._collect_frame_refs_for_shot",
                        lambda *a, **k: {"buckets": [], "omissions": [], "missing": []})
    plan = build_visual_plan(
        script,
        scope={"book_name": "测试小说", "book_index": 1, "chapter": 1},
        only_indices={22},
        frames={"ff", "lf"},
    )
    planned_lf = next(f for f in plan["shots"][0]["frames"] if f["kind"] == "lf")

    sent = []

    class _FakeAdapter:
        async def generate_single_image(self, prompt, reference_image_paths=None, **kwargs):
            sent.append((prompt, list(reference_image_paths or [])))
            return Image.new("RGB", (512, 512), (25, 35, 55))

    monkeypatch.setattr("shared.prompt_contradiction.assert_no_contradictions", lambda *a, **k: None)
    monkeypatch.setattr("shared.vimax_bridge._validate_frame", lambda *a, **k: True)
    monkeypatch.setattr("shared.vimax_bridge._maybe_qc_frame", lambda *a, **k: asyncio.sleep(0, result=False))
    asyncio.run(_gen_last_frame_async(
        _FakeAdapter(), shots_dir, fixed_exit_shot, force=True, max_retries=0,
        reference_paths=[str(ff)], characters=script["characters"],
    ))
    assert len(sent) == 1
    assert sent[0][0] == planned_lf["prompt"]
    assert "【尾帧终态（须与首帧起始态区分）】" in sent[0][0]
    assert sent[0][1] == [str(ff)]


def test_scene_period_split_blocks_dusk_ref_for_night_shot(tmp_path, monkeypatch):
    from PIL import Image
    from shared.assets_bank import SceneAssetsBank
    from shared.vimax_bridge_parts.contract_and_refs import _collect_scene_asset_refs

    monkeypatch.setenv("VIDEO_STYLE", "anime")
    bank_dir = tmp_path / "scenes_bank"
    sdir = bank_dir / "河湾"
    sdir.mkdir(parents=True)
    wide_dusk = sdir / "wide.png"
    near_night = sdir / "near_night.png"
    Image.new("RGB", (64, 64), (200, 120, 40)).save(wide_dusk)
    Image.new("RGB", (64, 64), (10, 20, 80)).save(near_night)

    bank = SceneAssetsBank(bank_dir=bank_dir)
    bank.register_scene(
        {"identifier": "河湾", "location": "河湾", "time_of_day": "黄昏至夜晚", "wide_desc": "黄昏余晖与入夜月光"},
        chapter_num=1,
    )
    bank.set_assets("河湾", {"wide": {"path": str(wide_dusk), "description": "dusk"}}, source="generated")
    bank.save()

    _OrigSceneBank = SceneAssetsBank
    monkeypatch.setattr("shared.assets_bank.SceneAssetsBank", lambda: _OrigSceneBank(bank_dir=bank_dir))
    night_shot = {"index": 11, "scene": "河湾", "location": "河湾", "color_tone": "冷蓝", "ff_desc": "深夜月夜，小舟泊水"}
    # 无夜专图时，不得把黄昏图喂给深夜镜头
    assert _collect_scene_asset_refs(night_shot) == []

    # 写入 period_images["night"] 后，深夜镜头命中夜专图
    entry = bank.get_scene("河湾")
    entry["period_images"] = {"night": {"near": str(near_night), "video_style": "anime"}}
    bank.save()
    picked = _collect_scene_asset_refs(night_shot)
    assert picked == [str(near_night)]


def test_cross_subject_lf_cut_omits_ff_path(tmp_path):
    from shared.vimax_bridge import _is_cross_subject_lf_cut, _select_lf_buckets
    ff = tmp_path / "first_frame.png"
    ff.write_bytes(b"x")
    cut_shot = {
        "index": 20,
        "ff_desc": "马车停在别庄大门中央",
        "lf_desc": "切至别院高门匾额特写",
        "frame_layouts": {"ff": [{"name": "车夫", "on_screen": True}], "lf": []},
    }
    same_shot = {
        "index": 5,
        "ff_desc": "主角甲站在门前石阶",
        "lf_desc": "主角甲退入门内",
        "frame_layouts": {
            "ff": [{"name": "主角甲", "on_screen": True}],
            "lf": [{"name": "主角甲", "on_screen": True}],
        },
    }
    assert _is_cross_subject_lf_cut(cut_shot) is True
    assert _select_lf_buckets(cut_shot, ff, [("scene", ["s.png"])]) == [("scene", ["s.png"])]
    assert _is_cross_subject_lf_cut(same_shot) is False
    assert _select_lf_buckets(same_shot, ff, [("scene", ["s.png"])])[0] == ("frame", [str(ff)])


def test_ancient_prop_constraints_injected_for_rod_and_xiao(monkeypatch):
    from shared.style_prefix import add_image_strict_constraints
    monkeypatch.setenv("VIDEO_STYLE", "anime")
    out = add_image_strict_constraints("青年持钓竿垂钓，旁人吹洞箫", "首帧")
    assert "严禁出现现代金属渔轮" in out
    assert "竖吹长洞箫" in out


def test_detect_scene_periods_single_night_and_location_priority(tmp_path, monkeypatch):
    from PIL import Image
    from shared.assets_bank import SceneAssetsBank
    from shared.vimax_bridge_parts.contract_and_refs import _collect_scene_asset_refs
    from step02a_frame_gen.asset_gen import _detect_scene_periods

    periods = _detect_scene_periods(
        "别院大门",
        {"identifier": "别院大门", "consistent_terms": ["别院大门"]},
        script={"shots": [{"scene": "庄园水湾", "location": "别院大门", "time_of_day": "night"}]},
    )
    assert periods == ["night"]

    monkeypatch.setenv("VIDEO_STYLE", "anime")
    bank_dir = tmp_path / "scenes_bank"
    for name, color in (("庄园水湾", (100, 100, 100)), ("别院大门", (15, 25, 65))):
        sdir = bank_dir / name
        sdir.mkdir(parents=True)
        Image.new("RGB", (64, 64), color).save(sdir / "wide.png")
    gate_night = bank_dir / "别院大门" / "wide_night.png"
    Image.new("RGB", (64, 64), (10, 20, 80)).save(gate_night)

    bank = SceneAssetsBank(bank_dir=bank_dir)
    bank.register_scene({"identifier": "庄园水湾", "location": "庄园水湾", "wide_desc": "水湾"}, chapter_num=1)
    bank.register_scene({"identifier": "别院大门", "location": "别院大门", "wide_desc": "大门"}, chapter_num=1)
    bank.set_assets("庄园水湾", {"wide": {"path": str(bank_dir / "庄园水湾" / "wide.png")}}, source="generated", stamp_views=["wide"])
    bank.set_assets("别院大门", {"wide": {"path": str(bank_dir / "别院大门" / "wide.png")}}, source="generated", stamp_views=["wide"])
    bank._data["scenes"]["别院大门"]["period_images"] = {
        "night": {"video_style": "anime", "wide": str(gate_night.resolve())}
    }
    bank.save()

    import shared.assets_bank as _ab
    orig_init = _ab.SceneAssetsBank.__init__
    def _patched_init(self, bank_dir=bank_dir):
        return orig_init(self, bank_dir=bank_dir)
    monkeypatch.setattr(_ab.SceneAssetsBank, "__init__", _patched_init)

    refs = _collect_scene_asset_refs({
        "index": 22,
        "scene": "庄园水湾",
        "location": "别院大门",
        "time_of_day": "night",
        "ff_desc": "马车停在门口",
    })
    assert refs and str(gate_night.resolve()) in refs


def test_duration_band_inherits_from_active_chapter_dir(tmp_path, monkeypatch):
    import json
    import shared.config as cfg
    monkeypatch.setattr("shared.paths.chapter_dir", lambda: tmp_path)
    for k in ("DURATION_MIN_SEC", "DURATION_MAX_SEC", "DURATION_TARGET_MIN_SEC", "DURATION_TARGET_MAX_SEC"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(cfg, "_EXPLICIT_DURATION_ENV", {})
    (tmp_path / "step01_quality.json").write_text(
        json.dumps({"duration_band": {"min": 60, "max": 180, "target_min": 90, "target_max": 160}}),
        encoding="utf-8",
    )
    band = cfg.duration_band()
    assert band == {"min": 60.0, "max": 180.0, "target_min": 90.0, "target_max": 160.0}


def test_collect_scene_asset_refs_routes_oblique_lateral_to_side_png(tmp_path, monkeypatch):
    from PIL import Image
    import shared.assets_bank as _ab
    from shared.assets_bank import SceneAssetsBank
    from shared.vimax_bridge_parts.contract_and_refs import _collect_scene_asset_refs

    monkeypatch.setenv("VIDEO_STYLE", "anime")
    bank_dir = tmp_path / "scenes_bank"
    sdir = bank_dir / "庄园大门"
    sdir.mkdir(parents=True)
    for fname in ("wide.png", "near.png", "side.png"):
        Image.new("RGB", (64, 64), (10, 20, 60)).save(sdir / fname)

    bank = SceneAssetsBank(bank_dir=bank_dir)
    # 2. wide_desc 含「严禁白天或黄昏」不得被误判为日/昏景
    bank.register_scene({
        "identifier": "庄园大门", "location": "庄园大门", "time_of_day": "night",
        "wide_desc": "深夜月夜大门，严禁白天或黄昏",
    }, chapter_num=1)
    bank.set_assets(
        "庄园大门",
        {
            "wide": {"path": str((sdir / "wide.png").resolve())},
            "near": {"path": str((sdir / "near.png").resolve())},
            "side": {"path": str((sdir / "side.png").resolve())},
        },
        source="generated",
        stamp_views=["wide", "near", "side"],
    )
    # 1. period_images.night 缺 side 时，基础 side.png 同属夜景 → 允许回退命中 side.png
    bank._data["scenes"]["庄园大门"]["period_images"] = {
        "night": {
            "video_style": "anime",
            "wide": str((sdir / "wide.png").resolve()),
            "near": str((sdir / "near.png").resolve()),
        }
    }
    bank.save()

    orig_init = _ab.SceneAssetsBank.__init__
    monkeypatch.setattr(_ab.SceneAssetsBank, "__init__", lambda self, bank_dir=bank_dir: orig_init(self, bank_dir=bank_dir))

    oblique_refs = _collect_scene_asset_refs({
        "index": 22, "location": "庄园大门", "time_of_day": "night", "shot_scale": "wide",
        "ff_desc": "门外斜侧3/4视角，马车驶离",
    })
    assert oblique_refs and oblique_refs[0].endswith("side.png")

    # 3. 白天 + 斜侧严禁跨时段回退夜景 side.png
    day_oblique_refs = _collect_scene_asset_refs({
        "index": 23, "location": "庄园大门", "time_of_day": "day", "shot_scale": "wide",
        "ff_desc": "门外斜侧3/4视角，日光下大门敞开",
    })
    assert day_oblique_refs == []

    # 4. 正面中景 + 人物朝画左看 → 不误判为 side.png
    frontal_look_refs = _collect_scene_asset_refs({
        "index": 5, "location": "庄园大门", "time_of_day": "night", "shot_scale": "medium",
        "ff_desc": "正面中景，人物朝画左看",
    })
    assert frontal_look_refs and frontal_look_refs[0].endswith("near.png")

    wide_frontal_refs = _collect_scene_asset_refs({
        "index": 6, "location": "庄园大门", "time_of_day": "night", "shot_scale": "wide",
        "ff_desc": "正面大门全景",
    })
    assert wide_frontal_refs and wide_frontal_refs[0].endswith("wide.png")


def test_unified_shot_scale_no_contradiction_empty_frame_and_diverse_cases():
    from shared.frame_spec import resolve_shot_scale, shot_scale_template_block
    from shared.vimax_bridge import compose_frame_prompt
    from shared.vimax_bridge_parts.contract_and_refs import _inject_object_size_anchor

    # 1. [角色甲: 青衣][远景] 多前置标签正确解析为 wide；与显式 wide 均无“完整入画 vs 首尾出画”冲突
    bracket_shot = {
        "index": 1,
        "prompt": "[角色甲: 青衣][远景] 角色甲站在院门外",
        "ff_desc": "院门外青石路",
        "frame_layouts": {
            "ff": [{"name": "角色甲", "on_screen": True, "support": {"id": "sp_cart", "relation": "sitting_on"}}]
        },
    }
    assert resolve_shot_scale(bracket_shot) == "wide"

    sc_ctx = {
        "contract_version": 1,
        "scene_objects": {
            "马车": {"category": "车", "subtype": "两轮带篷马车", "length_m": 3.5, "width_m": 1.6},
            "小舟": {"category": "船", "subtype": "敞口木舟", "length_m": 4.5, "width_m": 1.2},
        },
        "spaces": [
            {"id": "sp_cart", "scene_object": "马车"},
            {"id": "sp_boat", "scene_object": "小舟"},
        ],
    }
    wide_shot = {
        "index": 22,
        "shot_scale": "wide",
        "prompt": "[远景] 斜侧3/4视角，马车在青石路上",
        "ff_desc": "斜侧3/4视角，马车在青石路上",
        "lf_desc": "斜侧3/4视角，道路空荡",
        "frame_layouts": {
            "ff": [{"name": "角色甲", "on_screen": True, "support": {"id": "sp_cart", "relation": "sitting_on"}}],
            "lf": [{"name": "角色甲", "on_screen": False}],
        },
    }
    ff_prompt = compose_frame_prompt(
        wide_shot, frame_kind="first_frame", characters=[{"identifier": "角色甲"}],
        spatial_context=sc_ctx,
    )
    assert "【构图·远景/全景】" in ff_prompt
    assert "完整入画" in ff_prompt
    assert "首尾自然延伸出 9:16 画框之外" not in ff_prompt

    # 2. 空镜尾帧（on_screen=[]）不注入人物/载具占幅模板
    lf_prompt = compose_frame_prompt(
        wide_shot, frame_kind="last_frame", characters=[{"identifier": "角色甲"}],
        spatial_context=sc_ctx,
    )
    assert "【构图·远景/全景】" not in lf_prompt
    assert "占画幅高度" not in lf_prompt
    assert shot_scale_template_block(wide_shot, frame_kind="last_frame") == ""

    # 3a. 中景船体比例（允许首尾出画）
    med_boat = {
        "index": 5, "shot_scale": "medium", "ff_desc": "中景，角色甲坐船板",
        "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True, "support": {"id": "sp_boat", "relation": "sitting_in"}}]},
    }
    med_out = _inject_object_size_anchor(med_boat, "中景，角色甲坐船板", spatial_context=sc_ctx, frame_id="ff")
    assert "首尾自然延伸出 9:16 画框之外" in med_out

    # 3b. 近景人物与门内门外中景对话不被强改远景
    cu_shot = {"index": 6, "shot_scale": "close_up", "ff_desc": "近景，角色甲神情凝重"}
    assert resolve_shot_scale(cu_shot) == "close_up"
    door_dialogue = {
        "index": 7, "shot_scale": "medium",
        "ff_desc": "角色甲立于门内，角色乙站在门外台阶对话",
        "frame_layouts": {"ff": [{"name": "角色甲", "on_screen": True}, {"name": "角色乙", "on_screen": True}]},
    }
    assert resolve_shot_scale(door_dialogue) == "medium"

# -*- coding: utf-8 -*-
"""P1：角色锚点与**单镜发型状态**的确定性清洗（2026-12-07）.

现场（第 1 章 run 20261207T012306 之前批次，镜 11/13）：`prompts._build_character_anchors`
把角色卡 static+dynamic（含「一头乌黑青丝挽慵懒美人髻，斜插一枝步摇」）拼进全局参考，
模型生成后续镜头时把整段抄进 `[听香: ...]`，而同镜正文已写「听香披头散发」——
同镜两套造型。审计报 `STATE_CONFLICT`，修复轮又因为锚点由角色库固定改不掉。

修法：在本镜该角色**已散发**时，从前缀里剥掉**饰物/发式**分句，脸型肤色与衣着保留。

样本两路：真实文本（第 1 章镜 11/13）作回归夹具 + 匿名样本证通用性。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from tests.step01_script_gen.conftest import (              # noqa: E402
    make_ctx, make_script, make_shot,
)
from step01_script_gen.constraints.role_anchor import (     # noqa: E402
    RoleAnchorConstraint,
)

#: 第 1 章镜 11/13 的真实角色卡（static + dynamic 拼接后即锚点前缀）
_BANK_REAL = {"听香": {
    "static_features": "鹅蛋脸，柳叶眉，桃花眼，樱桃小嘴，冷白皮，一头乌黑青丝",
    "dynamic_features": "一袭春衫，轻腰欲折，挽慵懒美人髻，斜插一枝步摇",
}}

_BANK_ANON = {"乙": {"static_features": "方脸，浓眉，一头黑发"}}

#: 镜 11 真实 prompt 的角色前缀（模型抄了整段角色卡）
_REAL_PREFIX = ("[听香: 鹅蛋脸，柳叶眉，桃花眼，樱桃小嘴，冷白皮，一头乌黑青丝，"
                "一袭春衫，轻腰欲折，挽慵懒美人髻，斜插一枝步摇]")


def _apply(shots, bank):
    script = make_script(shots)
    RoleAnchorConstraint().apply(make_ctx(script, characters_bank=bank))
    return script


def _real_shot(index, body, *, ff="", lf="", subject="听香"):
    return make_shot(index=index, prompt=_REAL_PREFIX + body, ff_desc=ff, lf_desc=lf,
                     main_subject=subject)


def test_ch1_shot_11_prefix_loses_bun_and_hairpin():
    """第 1 章镜 11：正文「听香披头散发」⇒ 前缀不得再带美人髻/步摇."""
    script = _apply([
        _real_shot(11, " 夜色小舟中舱，听香披头散发，一袭春衫，脸色苍白，神情呆滞，"
                       "哆哆嗦嗦伸手摸自己濡湿的嘴唇，指尖沾上暗红痕迹，身子猛地一颤，"
                       "张嘴凄厉尖叫。",
                   ff="听香披头散发跪坐舱中，手指将触到嘴唇，脸色苍白",
                   lf="听香指尖沾着暗红痕迹，身子颤抖，张嘴尖叫"),
    ], _BANK_REAL)
    prompt = script["shots"][0]["prompt"]
    assert prompt.count("[听香:") == 1, prompt
    assert "美人髻" not in prompt, prompt
    assert "步摇" not in prompt, prompt
    # 身份锚点（脸型五官、青丝、衣着）必须保留
    for keep in ("鹅蛋脸", "柳叶眉", "桃花眼", "樱桃小嘴", "冷白皮",
                 "一头乌黑青丝", "一袭春衫"):
        assert keep in prompt, (keep, prompt)


def test_ch1_shot_13_state_from_layout_states_also_cleans_the_prefix():
    """镜 13：正文只有布局声明「披头散发」时同样要清洗（判据不只看正文）."""
    script = _apply([
        make_shot(index=13, prompt=_REAL_PREFIX + " 夜色小舟中舱，一袭春衫，脸色苍白，"
                                                 "满口牙齿打颤，向画右岸上方向答话。",
                  main_subject="听香",
                  frame_layouts={
                      "ff": [{"name": "听香", "on_screen": True,
                              "states": ["披头散发", "脸色苍白"]}],
                      "lf": [{"name": "听香", "on_screen": True,
                              "states": ["披头散发", "发抖"]}]}),
    ], _BANK_REAL)
    prompt = script["shots"][0]["prompt"]
    assert "美人髻" not in prompt and "步摇" not in prompt, prompt
    assert "一袭春衫" in prompt and "鹅蛋脸" in prompt, prompt


def test_anonymous_sample_is_handled_the_same_way():
    """换一份内容（乙/黑发/无饰物词）同一入口同样生效——不是作品特判."""
    script = _apply([
        make_shot(index=1, prompt="[乙: 方脸，浓眉，一头黑发，束发金冠] 乙披散着头发立于阶前",
                  main_subject="乙"),
    ], _BANK_ANON)
    prompt = script["shots"][0]["prompt"]
    assert "金冠" not in prompt and "束发" not in prompt, prompt
    assert "方脸" in prompt and "一头黑发" in prompt, prompt


def test_clean_shots_keep_their_hair_anchor_untouched():
    """没有散发依据的镜头不得动锚点（挽髻仍是有效造型）."""
    script = _apply([
        make_shot(index=1, prompt=_REAL_PREFIX + " 听香立在窗前，回身一笑",
                  main_subject="听香"),
    ], _BANK_REAL)
    prompt = script["shots"][0]["prompt"]
    assert "美人髻" in prompt and "步摇" in prompt, prompt


def test_another_character_loose_hair_does_not_clean_this_prefix():
    """别人散发不牵连本角色（判据按分句+姓名）."""
    script = _apply([
        make_shot(index=1, prompt=_REAL_PREFIX + " 听香立在窗前；丙披头散发闯进门来",
                  main_subject="听香"),
    ], _BANK_REAL)
    prompt = script["shots"][0]["prompt"]
    assert "美人髻" in prompt, prompt


def test_prefix_is_injected_clean_when_model_wrote_none():
    """模型没写前缀、而本镜已散发：前置的锚点也必须是清洗后的版本."""
    script = _apply([
        make_shot(index=1, prompt="中景，乙披头散发跌坐在地", main_subject="乙"),
    ], _BANK_ANON)
    prompt = script["shots"][0]["prompt"]
    assert prompt.startswith("[乙: "), prompt
    assert "方脸" in prompt and "一头黑发" in prompt, prompt

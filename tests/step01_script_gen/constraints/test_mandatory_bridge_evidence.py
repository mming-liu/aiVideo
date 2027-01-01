from step01_script_gen.constraints.mandatory_biz_fields import _bridge_from_prev


def test_fallback_keeps_complete_previous_tail_not_sixty_character_slice():
    text = "甲角色在门旁低头整理衣襟，" + "窗外竹叶轻摇，" * 9 + "乙角色站定不动。"
    assert len(text) > 60
    assert _bridge_from_prev({"lf_desc": text}) == "承接上一镜头：" + text


def test_fallback_keeps_actual_last_sentence_even_without_final_punctuation():
    text = "门已关上。乙角色仍站在木窗边"
    assert _bridge_from_prev({"lf_desc": text}) == "承接上一镜头：" + text


def test_fallback_missing_previous_does_not_invent_state():
    assert _bridge_from_prev(None) == "承接上一镜头剧情自然过渡"

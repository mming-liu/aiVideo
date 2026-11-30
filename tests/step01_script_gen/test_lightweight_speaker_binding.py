"""S05：引语说话人归属（匿名角色，纯离线）。

三类对照：合法绑定（姓名紧接言语动词）、背景人物不得仅因唯一出现而成为说话人、
多名并列仍为 ambiguous。不写任何当前小说的人物或句子。
"""
from step01_script_gen import lightweight_voice_repair as lvr

CHARS = ["赵一", "钱二"]


def _resolve(paragraph):
    quote = lvr._quote_span(paragraph, paragraph.index("“"))
    assert quote is not None, paragraph
    return lvr._resolve_speaker(paragraph, quote, CHARS)


def test_name_directly_before_speech_verb_is_speaker():
    speaker, _basis, status = _resolve("赵一低声道：“我来迟了。”")
    assert (speaker, status) == ("赵一", "ok")


def test_background_name_is_not_speaker_when_unbound_to_verb():
    paragraph = "钱二的身影在船尾一闪，有人低声道：“快走。”"
    speaker, _basis, status = _resolve(paragraph)
    assert status == "unresolved"
    assert speaker == ""


def test_name_with_particle_before_noun_verb_is_not_speaker():
    # 「随着赵一的惊叫……有人……问道」：唯一姓名后接「的惊叫」，不是赵一发言
    paragraph = "随着赵一的惊叫，有人拎着灯笼走了出来，扬声问道：“公子，出了什么事？”"
    speaker, _basis, status = _resolve(paragraph)
    assert speaker != "赵一"
    assert status != "ok"


def test_unbound_name_never_turns_into_automatic_speaker_change():
    # 计划声明 赵一 说话；原文只有背景中的 钱二，不得据此判定归属冲突
    speaker, _basis, status = _resolve("钱二站在一旁，有人惊叫：“救命！”")
    assert status != "ok" or speaker != "钱二"


def test_background_conjunction_with_single_known_name_is_not_speaker():
    # 复核反例：连词背景 + 唯一已知角色，但姓名后没有言语动词 ⇒ 不得因连词分支直接判为说话人
    paragraph = "随着赵一和丫鬟的惊叫，有人问道：“谁在那里？”"
    speaker, _basis, status = _resolve(paragraph)
    assert status != "ok"
    assert speaker != "赵一"


def test_two_names_joined_stay_ambiguous():
    speaker, _basis, status = _resolve("赵一和钱二道：“走吧。”")
    assert status == "ambiguous" and speaker == ""


def test_second_preposition_later_in_sentence_does_not_bind_speaker():
    # 审计反例：首个「朝」是动作，后文再次出现「朝他问道」——不得因后半句的介词把赵一判为说话人
    speaker, _basis, status = _resolve("赵一朝窗外望去，旁人朝他问道：“谁？”")
    assert status != "ok"
    assert speaker != "赵一"


def test_motion_preposition_is_not_addressee_for_speaker():
    # 复核反例：「朝」作为动作介词（朝窗外望去）后接他人的发言，不得把赵一判为说话人
    speaker, _basis, status = _resolve("赵一朝窗外望去，门外有人问道：“谁？”")
    assert status != "ok"
    assert speaker != "赵一"


def test_addressee_left_subject_must_be_in_same_clause():
    # 复审反例：主语在前一分句，介词所在的是另一个人的分句——不得把前分句的角色判为说话人
    for paragraph in (
        "赵一推门而出，店小二对钱二喊道：“客官留步！”",
        "赵一朝窗外摆手，旁人对钱二说道：“走。”",
        "赵一看了看天，路人向钱二问道：“几时了？”",
    ):
        speaker, _basis, status = _resolve(paragraph)
        assert status != "ok", paragraph
        assert speaker != "赵一", paragraph


def test_omitted_subject_after_comma_inherits_previous_clause_speaker():
    # 正例回归：「赵一皱眉，对钱二说道」是常见的省略主语句，前一分句主语仍应归属到赵一
    speaker, _basis, status = _resolve("赵一皱眉，对钱二说道：“走吧。”")
    assert (speaker, status) == ("赵一", "ok")


def test_two_names_before_addressee_stay_ambiguous_even_after_comma():
    speaker, _basis, status = _resolve("赵一和钱二相视一笑，对孙三说道：“开始吧。”")
    assert (speaker, status) == ("", "ambiguous")


def test_intermediate_non_cast_subject_does_not_inherit_speaker():
    # 「店小二，对钱二」：紧挨标点的主语是店小二（非角色），不得继承更前面的赵一
    speaker, _basis, status = _resolve("赵一推门而出，店小二，对钱二喊道：“留步！”")
    assert status != "ok"
    assert speaker != "赵一"


def test_same_clause_subject_with_addressee_still_binds():
    speaker, _basis, status = _resolve("赵一朝钱二问道：“好了吗？”")
    assert (speaker, status) == ("赵一", "ok")


def test_addressee_pattern_still_takes_left_side_as_speaker():
    speaker, _basis, status = _resolve("赵一对钱二说：“听我一言。”")
    assert (speaker, status) == ("赵一", "ok")

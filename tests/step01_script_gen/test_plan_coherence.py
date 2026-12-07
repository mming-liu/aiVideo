import copy
import json

import pytest

from step01_script_gen import plan_coherence as c
from shared.fact_metadata import LEGACY_ACCEPTANCE_FIELD, LEGACY_ACCEPTANCE_VERSION
from shared.presentation_contract import view_from_plan

pytestmark=pytest.mark.v2_request


NOVEL='仓库管理员周明去年辞职。仓库仍旧正常营业。周明说：“再见。”'


def plan_for_narration():
    """最小匿名计划夹具（原 `test_legacy_semantic.plan_for_narration` 的活子集）.

    Phase 2：旧语义核验链退役后，本文件只保留 `plan_coherence` 的**活**判据用例；
    夹具内联在此，不再依赖已删除的 legacy 测试模块。
    """
    return {
        'main_events': ['周明辞职', '周明离开仓库', '仓库仍在营业'], 'climax': '周明离开仓库',
        'required_facts': ['周明去年辞职。｜原文证据：“仓库管理员周明去年辞职。仓库仍旧正常营业。”｜承载：B1/旁白1'],
        'causal_chain': ['周明辞职后离开仓库'],
        'shot_beats': ['节拍：周明收拾东西｜载体：旁白1',
                       '节拍：周明告别同事｜载体：台词1',
                       '节拍：工人继续工作｜载体：画面'],
        'dialogue_lines': ['再见。'], 'omittable': [], 'hook_spoken': [],
        'time_budget': '动作约75秒', 'characters': ['周明'],
        'emotional_arc': '平静', 'key_scenes': ['仓库'],
        'character_motives': ['周明：离职'], 'end_hook': '仓库仍在营业',
        'hook_carrier': '',
        'narration_lines': [{'text': '仓库管理员周明去年辞职。',
                             'source': '仓库管理员周明去年辞职。', 'fact_refs': [1]}],
        LEGACY_ACCEPTANCE_FIELD: LEGACY_ACCEPTANCE_VERSION,
    }


def verdict(view, *, supported=True):
    return {'beat_uids':[b['uid'] for b in view['beats']],
            'dependencies':[{'beat_uid':b['uid'],'requires_before':[],
                             'reason':'显式夹具：无必要先行依赖'} for b in view['beats']],
            'verdict':'supported' if supported else 'contradicted',
            'conflict_beats':[] if supported else [view['beats'][1]['uid']],
            'evidence_spans':[NOVEL], 'reason':'时间、主体与前提成立' if supported else '回答先于提问者到场'}


def test_all_inverted_dependencies_are_returned_together():
    view,_=view_from_plan(c.mark_plan(plan_for_narration()))
    raw=verdict(view)
    raw['dependencies'][0]['requires_before']=['b03']
    raw['dependencies'][1]['requires_before']=['b03']
    bad=c.problems({'coherence':raw},view,NOVEL)
    assert [(p['code'],p['uid']) for p in bad]==[
        ('verify_plan_coherence','b01'),('verify_plan_coherence','b02')]


def test_coherence_action_table_does_not_mix_declared_purpose_or_source_into_action():
    view,_=view_from_plan(c.mark_plan(plan_for_narration()))
    view['beats'][0].update(purpose='只是假定目的XYZ',evidence='只是假定出处ABC',event_uids=['只是假定归属DEF'])
    prompt=c.prompt(view)
    assert all(text not in prompt for text in ('只是假定目的XYZ','只是假定出处ABC','只是假定归属DEF'))
    assert view['beats'][0]['text'] in prompt


@pytest.mark.parametrize('key,value',[
    ('verdict',None),('reason',' '),('beat_uids',None),('conflict_beats',['unknown']),
    ('beat_uids',['b02','b01','b03']),('evidence_spans',['不存在的原文']),
])
def test_bad_coherence_record_is_protocol_error(key,value):
    view,_=view_from_plan(c.mark_plan(plan_for_narration()))
    raw=verdict(view);raw[key]=value
    assert c.problems({'coherence':raw},view,NOVEL)
    assert all(p['code'] in c.PROTOCOL_CODES for p in c.problems({'coherence':raw},view,NOVEL))


@pytest.mark.parametrize('uids',[['b01','b02','b03'],['arrival','answer','departure']])
def test_code_rejects_inverted_dependency_even_if_judge_says_supported(uids):
    view,_=view_from_plan(c.mark_plan(plan_for_narration()))
    for beat,uid in zip(view['beats'],uids):beat['uid']=uid
    raw=verdict(view)
    raw['dependencies'][0]['requires_before']=[uids[1]]
    raw['dependencies'][0]['reason']='本动作需要另一主体先到场'
    issues=c.problems({'coherence':raw},view,NOVEL)
    assert len(issues)==1 and issues[0]['code']=='verify_plan_coherence'
    assert issues[0]['uid']==uids[0]
    raw['dependencies'][0]['requires_before']=[]
    raw['dependencies'][1]['requires_before']=[uids[0]]
    assert not c.problems({'coherence':raw},view,NOVEL)


@pytest.mark.parametrize('rows',[
    None,[],[{'beat_uid':'b01','requires_before':[],'reason':'无'}],
    [{'beat_uid':'b01','requires_before':['b01'],'reason':'自引'}],
])
def test_dependency_table_cannot_be_missing_partial_or_self_referential(rows):
    view,_=view_from_plan(c.mark_plan(plan_for_narration()));raw=verdict(view)
    raw['dependencies']=rows
    assert c.protocol_problems({'coherence':raw},view)

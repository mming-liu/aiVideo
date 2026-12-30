"""WP6-WP10 anonymous cross-novel offline regression suite (T01-T18, 0 live model calls)."""
import copy
import json

import pytest

from shared import config
from shared.plan_cache import plan_digest
from step01_script_gen import episode_split as es
from step01_script_gen import lightweight_plan as lw
from step01_script_gen import lightweight_plan_two_stage as lpt
from step01_script_gen import plan_voice_route as route
from step01_v2 import episodes, production
from tests.step01_script_gen.test_r12_routeA_batch2_two_stage_runner import _Svc

pytestmark = pytest.mark.v2_request


@pytest.fixture
def env_v2(monkeypatch):
    monkeypatch.setenv(lpt.TWO_STAGE_ENV, "1")
    monkeypatch.setenv(route.ENV, "1")
    log = []
    monkeypatch.setattr("step01_script_gen.outline.round_archive_writer", lambda: log.append)
    return log


def _menu(novel, cap=15):
    return lpt._source_menu(novel, cap)[1]


def _ids(novel, cap=15):
    return {novel[i:j]: ref for ref, (i, j) in _menu(novel, cap).items()}


def _extract_prompt_payload(prompt_text: str) -> dict:
    start = prompt_text.index("{")
    end = prompt_text.rindex("# 本章小说原文")
    return json.loads(prompt_text[start:end].strip())


def _capture_three_director_entries(bundle: dict, novel: str, identity: dict) -> dict[str, dict]:
    """Invoke author_ir / author_skeleton / author_details with a stubbed _call_json (0 live calls)."""
    captured: dict[str, dict] = {}
    adapter = production.OpenCodeTextAdapter()

    def _fake_call_json(*, system_prompt, user_prompt, phase, **kwargs):
        captured[phase] = _extract_prompt_payload(user_prompt)
        return {"shots": [], "actors": [], "spaces": [], "props": [], "initial": {}, "speech": {}}

    adapter._call_json = _fake_call_json
    adapter.author_ir(identity=identity, novel_text=novel, plan_bundle=bundle)
    adapter.author_skeleton(identity=identity, novel_text=novel, plan_bundle=bundle)
    adapter.author_details(
        identity=identity, novel_text=novel, plan_bundle=bundle, skeleton={"shots": []},
    )
    return captured


def _harbor_three_event_fixture():
    """Anonymous 3-event harbor inspection story with spoken, narration, and visual obligations."""
    s1 = "值班员拉开铁闸门，检查进港登记簿。"
    d1 = "先核对货单再进港。"
    s2 = "船长递出封蜡信封，并打开舱门验货。"
    d2 = "这批药材必须今晚入库。"
    s3 = "码头钟声敲响，夜雾漫过防波堤。"
    d3 = "若明早未见回执，全港立即封航。"
    novel = (
        f"{s1}值班员说：“{d1}”\n\n"
        f"{s2}船长答道：“{d2}”\n\n"
        f"{s3}港务长警告：“{d3}”"
    )
    ids = _ids(novel)
    stage1 = dict(
        characters=["值班员", "船长", "港务长"],
        events=[
            dict(id="E1", summary="值班员开闸核对货单。", kind="推进"),
            dict(id="E2", summary="船长交信封并开舱验货。", kind="推进"),
            dict(id="E3", summary="港务长下达封航警告。", kind="推进"),
        ],
        fatal_victims=[],
        facts=[
            dict(
                id="F1", event_id="E1", claim="值班员开闸并要求先核对货单再进港。",
                source_ids=[ids[s1], ids[d1]],
                requirements=[
                    dict(id="R1", statement="值班员拉开铁闸检查登记簿。", anchor_id=ids[s1], delivery="visual", speaker=""),
                    dict(id="R2", statement="值班员要求先核对货单再进港。", anchor_id=ids[d1], delivery="spoken", speaker="值班员"),
                ],
            ),
            dict(
                id="F2", event_id="E2", claim="船长递信封并强调药材今晚入库。",
                source_ids=[ids[s2], ids[d2]],
                requirements=[
                    dict(id="R3", statement="船长强调药材必须今晚入库。", anchor_id=ids[d2], delivery="spoken", speaker="船长"),
                ],
            ),
            dict(
                id="F3", event_id="E3", claim="港务长警告明早未见回执即刻封航。",
                source_ids=[ids[s3], ids[d3]],
                requirements=[
                    dict(id="R4", statement="夜雾漫过防波堤。", anchor_id=ids[s3], delivery="narration", speaker=""),
                    dict(id="R5", statement="港务长警告明早未见回执则全港封航。", anchor_id=ids[d3], delivery="spoken", speaker="港务长"),
                ],
            ),
        ],
        voice_picks=[
            dict(requirement_id="R2", source_id=ids[d1]),
            dict(requirement_id="R3", source_id=ids[d2]),
            dict(requirement_id="R4", source_id=ids[s3]),
            dict(requirement_id="R5", source_id=ids[d3]),
        ],
    )
    stage2 = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="值班员拉开铁闸翻看登记簿。", purpose="开闸检查", source_id=ids[s1], voice_id="", visual_ids=["R1"], fatal_victims=[]),
            dict(event_id="E1", text="值班员抬手拦住来船开口。", purpose="声明核验规则", source_id=ids[d1], voice_id="V1", visual_ids=[], fatal_victims=[]),
            dict(event_id="E2", text="船长递出封蜡信封开口催促。", purpose="交代药材入库", source_id=ids[d2], voice_id="V2", visual_ids=[], fatal_victims=[]),
            dict(event_id="E3", text="夜雾涌上防波堤，钟声回荡。", purpose="交代时间压力", source_id=ids[s3], voice_id="V3", visual_ids=[], fatal_victims=[]),
            dict(event_id="E3", text="港务长面向码头厉声警告。", purpose="章末封航悬念", source_id=ids[d3], voice_id="V4", visual_ids=[], fatal_victims=[]),
        ],
        end_hook="明早未见回执即封航。",
        hook_voice_ids=["V4"],
    )
    return novel, stage1, stage2, ids


def _multi_dialogue_collision_fixture():
    """Anonymous 14-dialogue chapter weighted so Ep1 takes <=5 lines and Ep2 takes >=9 lines (exact local/parent UID collision)."""
    lines = [
        ("值班员", "一号闸口今夜水位持续上涨，必须立刻安排双班人员轮流值守核验所有过闸船只。"),
        ("船长", "二号泊位已经按港务通知全部清空，所有卸货吊机与牵引缆绳都已收拢到位。"),
        ("港务长", "三号货箱装载的急救药材必须加挂铅封，未经双人复核签字一律不得擅自启封。"),
        ("值班员", "四号灯塔的雾航信号灯已经切换至最高亮度，外海来船在三海里外即可清晰辨认。"),
        ("船长", "五号驳船即将靠岸。"),
        ("港务长", "六号仓门立即查封。"),
        ("值班员", "七号名册核对完毕。"),
        ("船长", "八号航标已经复位。"),
        ("港务长", "九号货单存在缺页。"),
        ("值班员", "十号库房尚未开锁。"),
        ("船长", "十一号船员已经登岸。"),
        ("港务长", "十二号密信送抵港务局。"),
        ("值班员", "十三号警戒线已经拉起。"),
        ("港务长", "十四号终极封锁令即刻生效。"),
    ]
    paras = [f"{spk}说：“{txt}”" for spk, txt in lines]
    novel = "\n\n".join(paras)
    ids = _ids(novel)
    events = [dict(id=f"E{i}", summary=f"第{i}段港口巡检进展。", kind="推进") for i in range(1, 15)]
    facts = []
    picks = []
    beats = []
    for i, (spk, txt) in enumerate(lines, 1):
        ref = ids[txt]
        rid = f"R{i}"
        facts.append(dict(
            id=f"F{i}", event_id=f"E{i}", claim=f"{spk}交代：{txt}",
            source_ids=[ref],
            requirements=[dict(id=rid, statement=f"{spk}说出{txt}", anchor_id=ref, delivery="spoken", speaker=spk)],
        ))
        picks.append(dict(requirement_id=rid, source_id=ref))
        beats.append(dict(
            event_id=f"E{i}", text=f"{spk}在港口现场开口交代第{i}项。",
            purpose=f"推进第{i}项巡检", source_id=ref, voice_id=f"V{i}", visual_ids=[], fatal_victims=[],
        ))
    stage1 = dict(
        characters=["值班员", "船长", "港务长"],
        events=events,
        fatal_victims=[],
        facts=facts,
        voice_picks=picks,
    )
    stage2 = dict(
        unsupported_fact_ids=[],
        shot_beats=beats,
        end_hook="终极封锁令生效。",
        hook_voice_ids=["V14"],
    )
    return novel, stage1, stage2, lines


# T01: 顺序正常 + 全链路贯通（Stage1 -> 语义复核 -> Stage2 -> 冻结 -> 父准入 -> 导演三入口）
def test_t01_normal_order_end_to_end_through_director_three_entries(env_v2, tmp_path, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, stage2, _ = _harbor_three_event_fixture()
    svc = _Svc([stage1, {"findings": []}, stage2])
    bundle = production.prepare_frozen_plan(novel, service=svc, budget=production.CallBudget(4))
    assert bundle["admitted"] and len(svc.requests) == 3

    path = tmp_path / "frozen.json"
    path.write_text(json.dumps(bundle["plan"], ensure_ascii=False), encoding="utf8")
    restored = production.prepare_frozen_plan(
        novel, preset_plan_path=path,
        expected_plan_sha256=bundle["plan_sha256"],
        expected_novel_sha256=bundle["novel_sha256"],
    )
    assert restored["plan_sha256"] == bundle["plan_sha256"]

    identity = dict(book_index=1, book_name="匿名港卷", chapter_index=1)
    captured = _capture_three_director_entries(restored, novel, identity)
    assert set(captured) == {"step01_v2_author", "step01_v2_author_skeleton", "step01_v2_author_detail"}
    for payload in captured.values():
        refs = payload["chapter_hook"]["hook_voice_refs"]
        assert refs == [{
            "id": "D3",
            "beats": [5],
            "speaker_name": "港务长",
            "text": "若明早未见回执，全港立即封航。",
        }]


# T02: 相邻事件倒挂（Stage1 编译后、语义复核前拦截，含声音/事件/义务/坐标，0 语义复核 0 Stage2）
def test_t02_adjacent_event_inversion_blocked_before_semantic_review(env_v2):
    novel, stage1, _, _ = _harbor_three_event_fixture()
    inverted = copy.deepcopy(stage1)
    # Swap event assignment of F1 (E1 -> E2) and F2 (E2 -> E1) while V1 precedes V2 in novel text.
    inverted["facts"][0]["event_id"] = "E2"
    inverted["facts"][1]["event_id"] = "E1"
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(inverted, novel, _menu(novel), 15, 680)
    codes = [c for c, _, _ in exc_info.value.issues]
    assert codes == ["stage1_voice_event_order_conflict"]
    _, path, msg = exc_info.value.issues[0]
    assert path == "V2"
    assert "V2" in msg and "V1" in msg and "E1" in msg and "E2" in msg and "R3" in msg and "[" in msg

    sem_called = []

    def _reviewer(_packet):
        sem_called.append(True)
        return []

    svc = _Svc([inverted, stage1, _harbor_three_event_fixture()[2]])
    res = lw.generate_lightweight_outline_result(novel, service=svc, semantic_reviewer=_reviewer)
    assert res["executable"], res["failure"]
    assert len(sem_called) == 1  # Only called after attempt 2 passed order check


# T03: 交错事件 A -> B -> A（Stage1 确定性拦截）
def test_t03_interleaved_event_aba_blocked_at_stage1(env_v2):
    novel, stage1, _, _ = _harbor_three_event_fixture()
    interleaved = copy.deepcopy(stage1)
    # V1(E1) -> V2(E2) -> V3/V4(E1)
    interleaved["facts"][2]["event_id"] = "E1"
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(interleaved, novel, _menu(novel), 15, 680)
    codes = [c for c, _, _ in exc_info.value.issues]
    assert "stage1_voice_event_order_conflict" in codes


# T04: 闪回按播放顺序排布合法；flashback_evidence_id 不豁免真实顺序倒挂
def test_t04_flashback_playback_order_legal_and_not_exempt_from_inversion(env_v2):
    p1 = "值班员翻开旧航海日志。"
    d1 = "三年前那艘船沉在礁石区。"
    p2 = "记忆里，船长在暴风中倒下确认身亡。"
    d2 = "快把求救信号发出去。"
    p3 = "值班员合上日志抬头望海。"
    d3 = "今晚不能重蹈覆辙。"
    novel = f"{p1}值班员低声道：“{d1}”\n\n{p2}船长喊道：“{d2}”\n\n{p3}值班员说：“{d3}”"
    ids = _ids(novel)
    legal_fb = dict(
        characters=["值班员", "船长"],
        events=[
            dict(id="E1", summary="值班员翻开旧日志。", kind="推进"),
            dict(id="E2", summary="闪回三年前沉船事故。", kind="闪回"),
            dict(id="E3", summary="回到现实值班员决定警戒。", kind="推进"),
        ],
        fatal_victims=[dict(name="船长", event_id="E2", evidence_id=ids[p2], flashback_evidence_id=ids[p2])],
        facts=[
            dict(id="F1", event_id="E1", claim="值班员提及沉船往事。", source_ids=[ids[d1]],
                 requirements=[dict(id="R1", statement="提及沉船。", anchor_id=ids[d1], delivery="spoken", speaker="值班员")]),
            dict(id="F2", event_id="E2", claim="闪回中船长发出求救并身亡。", source_ids=[ids[p2], ids[d2]],
                 requirements=[dict(id="R2", statement="船长喊出求救。", anchor_id=ids[d2], delivery="spoken", speaker="船长")]),
            dict(id="F3", event_id="E3", claim="值班员发誓不再重蹈覆辙。", source_ids=[ids[d3]],
                 requirements=[dict(id="R3", statement="发誓不再重蹈覆辙。", anchor_id=ids[d3], delivery="spoken", speaker="值班员")]),
        ],
        voice_picks=[
            dict(requirement_id="R1", source_id=ids[d1]),
            dict(requirement_id="R2", source_id=ids[d2]),
            dict(requirement_id="R3", source_id=ids[d3]),
        ],
    )
    prepared = route.prepare(legal_fb, novel, _menu(novel), 15, 680)
    assert len(prepared.lock.units) == 3

    # Even with flashback_evidence_id populated, an inverted event assignment (E3 before E2) MUST be rejected.
    inverted_fb = copy.deepcopy(legal_fb)
    inverted_fb["facts"][1]["event_id"] = "E3"
    inverted_fb["facts"][2]["event_id"] = "E2"
    with pytest.raises(route.PickErrors) as exc_info:
        route.prepare(inverted_fb, novel, _menu(novel), 15, 680)
    assert any(c == "stage1_voice_event_order_conflict" for c, _, _ in exc_info.value.issues)


# T05: 同事件多声音合法
def test_t05_multiple_voices_in_same_event_allowed(env_v2):
    novel, stage1, _, _ = _harbor_three_event_fixture()
    same_ev = copy.deepcopy(stage1)
    same_ev["events"] = [dict(id="E1", summary="港口全程核验与封航警告。", kind="推进")]
    for fact in same_ev["facts"]:
        fact["event_id"] = "E1"
    prepared = route.prepare(same_ev, novel, _menu(novel), 15, 680)
    assert len(prepared.lock.units) == 4
    assert all(u.event_id == "E1" for u in prepared.lock.units)


# T06: 无声拍倒挂（Stage2 完整节拍序列检查含无声拍）
def test_t06_silent_beat_event_inversion_blocked_at_stage2(env_v2):
    novel, stage1, stage2, ids = _harbor_three_event_fixture()
    prepared = route.prepare(stage1, novel, _menu(novel), 15, 680)
    bad_stage2 = copy.deepcopy(stage2)
    # Append a silent beat belonging to E1 after E3 beats
    bad_stage2["shot_beats"].append(dict(
        event_id="E1", text="镜头切回铁闸空镜。", purpose="补拍铁闸",
        source_id=ids["值班员拉开铁闸门，检查进港登记簿。"], voice_id="", visual_ids=[], fatal_victims=[],
    ))
    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(bad_stage2, prepared, _menu(novel), novel)
    codes = [c for c, _, _ in exc_info.value.issues]
    assert "stage2_beat_event_order_conflict" in codes
    assert any("无声拍" in msg for c, _, msg in exc_info.value.issues if c == "stage2_beat_event_order_conflict")


# T07: 相邻交换不级联（V1, V3, V2, V4 仅报 1 条 voice_binding_order，无虚假 unmounted）
def test_t07_single_adjacent_voice_swap_does_not_cascade(env_v2):
    novel, stage1, stage2, _ = _harbor_three_event_fixture()
    # Put all voices in E1 so only voice order is tested without event conflicts.
    same_ev = copy.deepcopy(stage1)
    same_ev["events"] = [dict(id="E1", summary="港口统一流程。", kind="推进")]
    for fact in same_ev["facts"]:
        fact["event_id"] = "E1"
    prepared = route.prepare(same_ev, novel, _menu(novel), 15, 680)
    swapped = copy.deepcopy(stage2)
    for beat in swapped["shot_beats"]:
        beat["event_id"] = "E1"
    # Swap V2 (beat index 2) and V3 (beat index 3) -> V1, V3, V2, V4
    swapped["shot_beats"][2], swapped["shot_beats"][3] = swapped["shot_beats"][3], swapped["shot_beats"][2]
    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(swapped, prepared, _menu(novel), novel)
    order_issues = [item for item in exc_info.value.issues if item[0] == "voice_binding_order"]
    unmounted_issues = [item for item in exc_info.value.issues if item[0] == "stage2_voice_unmounted"]
    assert len(order_issues) == 1
    assert "V2" in order_issues[0][2] and "V3" in order_issues[0][2]
    assert unmounted_issues == []


# T08: 遗漏 + 重复分离（不混报 voice_binding_order）
def test_t08_duplicate_and_missing_voices_separated_from_order(env_v2):
    novel, stage1, stage2, _ = _harbor_three_event_fixture()
    same_ev = copy.deepcopy(stage1)
    same_ev["events"] = [dict(id="E1", summary="港口统一流程。", kind="推进")]
    for fact in same_ev["facts"]:
        fact["event_id"] = "E1"
    prepared = route.prepare(same_ev, novel, _menu(novel), 15, 680)
    broken = copy.deepcopy(stage2)
    for beat in broken["shot_beats"]:
        beat["event_id"] = "E1"
    # Mount V1, V1 (duplicate), V3, V4 -> V2 is missing, order V1->V3->V4 is valid!
    broken["shot_beats"][2]["voice_id"] = "V1"
    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(broken, prepared, _menu(novel), novel)
    codes = {c for c, _, _ in exc_info.value.issues}
    assert "voice_binding_duplicate" in codes
    assert "stage2_voice_unmounted" in codes
    assert "voice_binding_order" not in codes


# T09: 错序下合法对白钩子不误报 stage2_hook_spoken_unmatched
def test_t09_valid_spoken_hook_not_false_positive_under_prior_order_swap(env_v2):
    novel, stage1, stage2, _ = _harbor_three_event_fixture()
    same_ev = copy.deepcopy(stage1)
    same_ev["events"] = [dict(id="E1", summary="港口统一流程。", kind="推进")]
    for fact in same_ev["facts"]:
        fact["event_id"] = "E1"
    prepared = route.prepare(same_ev, novel, _menu(novel), 15, 680)
    swapped = copy.deepcopy(stage2)
    for beat in swapped["shot_beats"]:
        beat["event_id"] = "E1"
    swapped["shot_beats"][2], swapped["shot_beats"][3] = swapped["shot_beats"][3], swapped["shot_beats"][2]
    swapped["hook_voice_ids"] = ["V4"]  # V4 is a valid mounted spoken dialogue!
    with pytest.raises(route.PickErrors) as exc_info:
        route.bind(swapped, prepared, _menu(novel), novel)
    codes = {c for c, _, _ in exc_info.value.issues}
    assert codes == {"voice_binding_order"}
    assert "stage2_hook_spoken_unmatched" not in codes


# T10 & T11: 视觉义务共同来源同拍（T10） vs 无共同来源交集明确要求拆拍列合法来源（T11）+ P1-1 不重复报 visual_binding_missing
def test_t10_and_t11_visual_common_source_intersection_and_disjoint_split_guidance(env_v2):
    # Single >15s sentence with comma produces @1 (full sentence) + @1.1 (a1) + @1.2 (a2) in _source_menu.
    a1 = "技师双手握住主管道的铜制扳手用力拧紧锈蚀的六角阀门螺栓并逐一核对刻度环上的密封记号"
    a2 = "旁边监控台上的高压指针随液压泄放迅速回落至安全绿色区并停止剧烈抖动。"
    p1 = f"{a1}，{a2}"
    a3 = "大厅警示灯切换为绿色。"
    d1 = "管路压力已经恢复安全。"
    novel = f"{p1}\n\n{a3}技师报告：“{d1}”"
    menu = _menu(novel)
    ids = _ids(novel)
    assert p1 in ids and a1 in ids and a2 in ids and a3 in ids
    stage1 = dict(
        characters=["技师"],
        events=[dict(id="E1", summary="技师修复管路压力并报告恢复安全。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="技师拧紧阀门后压力回落、绿灯亮起并报告安全。",
            source_ids=[ids[p1], ids[a3], ids[d1]],
            requirements=[
                dict(id="R1", statement="技师拧紧阀门螺栓。", anchor_id=ids[a1], delivery="visual", speaker=""),
                dict(id="R2", statement="压力表指针回落。", anchor_id=ids[a2], delivery="visual", speaker=""),
                dict(id="R3", statement="大厅警示灯变绿。", anchor_id=ids[a3], delivery="visual", speaker=""),
                dict(id="R4", statement="技师报告管路安全。", anchor_id=ids[d1], delivery="spoken", speaker="技师"),
            ],
        )],
        voice_picks=[dict(requirement_id="R4", source_id=ids[d1])],
    )
    prepared = route.prepare(stage1, novel, menu, 15, 680)

    # T10: R1 (@1.1) and R2 (@1.2) share common source @1 (ids[p1]) -> valid on one beat!
    valid_joint = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="技师拧紧螺栓，压力表回落。", purpose="修阀降压", source_id=ids[p1], voice_id="", visual_ids=["R1", "R2"], fatal_victims=[]),
            dict(event_id="E1", text="大厅警示灯切为绿色。", purpose="状态提示", source_id=ids[a3], voice_id="", visual_ids=["R3"], fatal_victims=[]),
            dict(event_id="E1", text="技师对讲机汇报。", purpose="口头确认", source_id=ids[d1], voice_id="V1", visual_ids=[], fatal_victims=[]),
        ],
        end_hook="",
        hook_voice_ids=[],
    )
    bound = route.bind(valid_joint, prepared, menu, novel)
    assert len(bound["shot_beats"]) == 3

    # T10b: R1 and R2 have common source ids[p1], but beat picked ids[a1] -> suggests common source, no spurious missing
    wrong_src = copy.deepcopy(valid_joint)
    wrong_src["shot_beats"][0]["source_id"] = ids[a1]
    with pytest.raises(route.PickErrors) as exc_wrong:
        route.bind(wrong_src, prepared, menu, novel)
    wrong_codes = {c for c, _, _ in exc_wrong.value.issues}
    assert "visual_binding_missing" not in wrong_codes
    assert any(c == "visual_binding_invalid" and ids[p1] in msg for c, _, msg in exc_wrong.value.issues)

    # T11: R1 (sentence 1) and R3 (sentence 2) have NO common source -> demands splitting, lists legal sources, no spurious missing
    disjoint = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="拧阀同时绿灯亮。", purpose="合并展示", source_id=ids[p1], voice_id="", visual_ids=["R1", "R3"], fatal_victims=[]),
            dict(event_id="E1", text="压力表回落。", purpose="降压", source_id=ids[a2], voice_id="", visual_ids=["R2"], fatal_victims=[]),
            dict(event_id="E1", text="技师对讲机汇报。", purpose="口头确认", source_id=ids[d1], voice_id="V1", visual_ids=[], fatal_victims=[]),
        ],
        end_hook="",
        hook_voice_ids=[],
    )
    with pytest.raises(route.PickErrors) as exc_disjoint:
        route.bind(disjoint, prepared, menu, novel)
    disjoint_codes = {c for c, _, _ in exc_disjoint.value.issues}
    assert "visual_binding_missing" not in disjoint_codes
    msgs = [msg for c, _, msg in exc_disjoint.value.issues if c == "visual_binding_invalid"]
    assert msgs and any("拆分为独立节拍" in m and ids[a1] in m and ids[a3] in m for m in msgs)


# T12 & T13: 语义复核复合义务（命令+回应双保留、否定/条件结论删除检出）
def test_t12_and_t13_semantic_review_compound_obligations_and_negation_conclusion(env_v2, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    # Prompt explicitly covers compound obligations & visual-claim check without keyword hard gates.
    assert "命令与回应" in route.SEMANTIC_REVIEW_PROMPT
    assert "提问与回答" in route.SEMANTIC_REVIEW_PROMPT
    assert "前提与结论" in route.SEMANTIC_REVIEW_PROMPT
    assert "anchor_omits_key_conclusion" in route.SEMANTIC_REVIEW_PROMPT

    cmd = "把备用钥匙交出来。"
    reply = "除非收到书面调令，否则绝不交出。"
    novel = f"科长命令：“{cmd}”\n\n保管员拒绝：“{reply}”\n\n柜门紧闭。"
    ids = _ids(novel)
    # Draft 1 omits the command and only keeps the reply (T12)
    draft_missing_cmd = dict(
        characters=["科长", "保管员"],
        events=[dict(id="E1", summary="科长索要钥匙遭保管员以无调令拒绝。", kind="推进")],
        fatal_victims=[],
        facts=[dict(
            id="F1", event_id="E1", claim="科长命令交出钥匙，保管员以无书面调令拒绝。",
            source_ids=[ids[cmd], ids[reply]],
            requirements=[
                dict(id="R1", statement="科长命令交出钥匙遭保管员拒绝。", anchor_id=ids[reply], delivery="spoken", speaker="保管员"),
            ],
        )],
        voice_picks=[dict(requirement_id="R1", source_id=ids[reply])],
    )
    # Draft 2 preserves both command and conditional/negative reply
    draft_complete = copy.deepcopy(draft_missing_cmd)
    draft_complete["facts"][0]["requirements"] = [
        dict(id="R1", statement="科长命令交出备用钥匙。", anchor_id=ids[cmd], delivery="spoken", speaker="科长"),
        dict(id="R2", statement="保管员表示无书面调令绝不交出。", anchor_id=ids[reply], delivery="spoken", speaker="保管员"),
    ]
    draft_complete["voice_picks"] = [
        dict(requirement_id="R1", source_id=ids[cmd]),
        dict(requirement_id="R2", source_id=ids[reply]),
    ]
    stage2 = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id="E1", text="科长伸手索要钥匙。", purpose="下达命令", source_id=ids[cmd], voice_id="V1", visual_ids=[], fatal_victims=[]),
            dict(event_id="E1", text="保管员按住钥匙盒回应。", purpose="条件拒绝", source_id=ids[reply], voice_id="V2", visual_ids=[], fatal_victims=[]),
        ],
        end_hook="无调令绝不交钥匙。",
        hook_voice_ids=["V2"],
    )
    # T12: review catches missing command via anchor_omits_key_conclusion -> retries Stage1 -> passes
    for draft in (draft_missing_cmd, draft_complete):
        draft["facts"].append(dict(id="F2", event_id="E1", claim="柜门紧闭。", source_ids=[ids["柜门紧闭。"]],
                                   requirements=[dict(id="R3", statement="柜门紧闭。", delivery="visual",
                                                      speaker="", anchor_id=ids["柜门紧闭。"])]))
    stage2["shot_beats"].append(dict(event_id="E1", text="柜门紧闭。", purpose="柜门状态",
                                     source_id=ids["柜门紧闭。"], voice_id="", visual_ids=["R3"], fatal_victims=[]))
    svc_t12 = _Svc([
        draft_missing_cmd,
        {"findings": [{
            "dimension": "requirement_to_carrier",
            "code": "anchor_omits_key_conclusion",
            "requirement_id": "R1",
            "fact_id": "F1",
            "source_excerpt": "把备用钥匙交出来。",
            "reason": "复合义务仅保留保管员回应，缺失科长下达交钥匙命令的前半部分",
            "suggestion": "拆分为科长命令与保管员回应两项 spoken 义务分别锚定",
        }]},
        dict(replace_facts=draft_complete["facts"][:1], replace_voice_picks=draft_complete["voice_picks"],
             update_characters=[], update_fatal_victims=[],
             requirement_transitions=[dict(op="split", from_ids=["R1"], to_ids=["R1", "R2"],
                                           reason="命令和条件回应分别承载")]),
        {"findings": []},
        stage2,
    ])
    res = lw.generate_lightweight_outline_result(novel, service=svc_t12)
    assert res["executable"], res["failure"]
    assert len(svc_t12.requests) == 5

    # T13: full Runner loop catches deleted negation/condition conclusion via negation_polarity_error -> retries Stage 1 -> passes
    svc_t13 = _Svc([
        draft_complete,
        {"findings": [{
            "dimension": "fact_to_requirement",
            "code": "negation_polarity_error",
            "requirement_id": "R2",
            "fact_id": "F1",
            "source_excerpt": "除非收到书面调令，否则绝不交出。",
            "reason": "删去了「除非收到书面调令否则绝不交出」的否定条件结论",
            "suggestion": "在 statement 与锚点中保留完整否定条件",
        }]},
        draft_complete,
        {"findings": []},
        stage2,
    ])
    res_t13 = lw.generate_lightweight_outline_result(novel, service=svc_t13)
    assert res_t13["executable"], res_t13["failure"]
    assert len(svc_t13.requests) == 5


# T14: 同文不同人编号偏移（跨分集后导演三入口准确区分说话人、节拍与局部 D 编号）
def test_t14_identical_line_different_speakers_offset_preserved_in_director_prompts(env_v2, monkeypatch):
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_MIN_SEC", "15")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "38")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "48")
    monkeypatch.setattr(config, "DURATION_MIN_SEC", 15)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 48)
    line = "立刻封锁所有出口。"
    prefix_lines = [
        ("船长", "一号泊位已经按港务通知全部清空，所有卸货吊机与牵引缆绳都已收拢到位。"),
        ("值班员", "二号闸口今夜水位持续上涨，必须立刻安排双班人员轮流值守核验所有过闸船只。"),
        ("港务长", "三号货箱装载的急救药材必须加挂铅封，未经双人复核签字一律不得擅自启封。"),
    ]
    all_lines = [*prefix_lines, ("值班员", line), ("港务长", line)]
    novel = "\n\n".join(f"{spk}喊道：“{txt}”" for spk, txt in all_lines)
    menu = _menu(novel)
    by_text: dict[str, list[str]] = {}
    for ref, (start, end) in sorted(menu.items(), key=lambda kv: kv[1][0]):
        by_text.setdefault(novel[start:end], []).append(ref)
    assert len(by_text[line]) == 2
    refs = [by_text[txt][0] for _, txt in prefix_lines] + by_text[line]
    stage1 = dict(
        characters=["船长", "值班员", "港务长"],
        events=[dict(id=f"E{i}", summary=f"第{i}段港口封锁部署。", kind="推进") for i in range(1, 6)],
        fatal_victims=[],
        facts=[
            dict(
                id=f"F{i}", event_id=f"E{i}", claim=f"{spk}声明：{txt}", source_ids=[ref],
                requirements=[dict(id=f"R{i}", statement=f"{spk}说出{txt}", anchor_id=ref, delivery="spoken", speaker=spk)],
            )
            for i, ((spk, txt), ref) in enumerate(zip(all_lines, refs, strict=True), 1)
        ],
        voice_picks=[dict(requirement_id=f"R{i}", source_id=ref) for i, ref in enumerate(refs, 1)],
    )
    stage2 = dict(
        unsupported_fact_ids=[],
        shot_beats=[
            dict(event_id=f"E{i}", text=f"{spk}下达第{i}项指令。", purpose=f"指令{i}", source_id=ref, voice_id=f"V{i}", visual_ids=[], fatal_victims=[])
            for i, ((spk, _), ref) in enumerate(zip(all_lines, refs, strict=True), 1)
        ],
        end_hook="港务长下令封锁。",
        hook_voice_ids=["V5"],
    )
    res = lw.generate_lightweight_outline_result(novel, service=_Svc([stage1, stage2]), budget_max=680)
    assert res["executable"], res["failure"]
    identity = dict(book_index=1, book_name="匿名港卷", chapter_index=1)
    _, subplans = episodes.prepare_episodes(res["plan"], novel, identity, prior_revision="rev0")
    assert len(subplans) == 2
    ep2 = subplans[-1]
    ep2_bundle = production.admit_production_plan(ep2, novel)
    assert ep2_bundle["admitted"]
    ep2_n = len(ep2["dialogue_lines"])
    assert ep2_n >= 2 and ep2["dialogue_lines"][-2] == ep2["dialogue_lines"][-1] == line
    captured = _capture_three_director_entries(ep2_bundle, novel, identity)
    for payload in captured.values():
        assert payload["chapter_hook"]["hook_voice_refs"] == [{
            "id": f"D{ep2_n}",
            "beats": [ep2_n],
            "speaker_name": "港务长",
            "text": line,
        }]


# T15: 局部 UID 撞父 UID（分集后本集末句局部 dXX 与本集前序对白的父 dXX 相撞 -> 导演三入口全解析为末句 D，不误引前序 D）
def test_t15_local_uid_colliding_with_parent_uid_resolves_local_d9_across_three_entries(env_v2, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "1.0")
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_MIN_SEC", "15")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "56")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "70")
    monkeypatch.setattr(config, "DURATION_MIN_SEC", 15)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 70)
    novel, stage1, stage2, lines = _multi_dialogue_collision_fixture()
    res = lw.generate_lightweight_outline_result(novel, service=_Svc([stage1, stage2]), budget_max=680)
    assert res["executable"], res["failure"]
    base = res["plan"]
    identity = dict(book_index=1, book_name="匿名港卷", chapter_index=1)
    _, subplans = episodes.prepare_episodes(base, novel, identity, prior_revision="rev0")
    assert len(subplans) == 2
    last_ep = subplans[-1]
    last_bundle = production.admit_production_plan(last_ep, novel)
    assert last_bundle["admitted"]
    last_d_num = len(last_ep["dialogue_lines"])
    assert last_d_num >= 8
    expected_vid = f"D{last_d_num}"
    expected_speaker, expected_text = lines[-1]

    # Prove an actual local-UID == earlier-parent-UID collision exists inside last_ep.
    parent_uids = {
        vid: meta.get("unit_uid")
        for vid, meta in (last_ep.get("speech", {}).get("voices") or {}).items()
        if vid.startswith("D")
    }
    local_hook_uid = f"d{last_d_num:02d}"
    earlier_parent_uids = {uid for vid, uid in parent_uids.items() if vid != expected_vid}
    assert local_hook_uid in earlier_parent_uids
    assert parent_uids[expected_vid] != local_hook_uid

    captured = _capture_three_director_entries(last_bundle, novel, identity)
    assert set(captured) == {"step01_v2_author", "step01_v2_author_skeleton", "step01_v2_author_detail"}
    for payload in captured.values():
        refs = payload["chapter_hook"]["hook_voice_refs"]
        assert refs == [{
            "id": expected_vid,
            "beats": [last_d_num],
            "speaker_name": expected_speaker,
            "text": expected_text,
        }]


# T16: 多钩子部分映射全保留 + 无法解析/父身份空缺/部分非法 fail-closed 拒绝发矛盾导演请求
def test_t16_multi_hook_partial_episode_mapping_and_fail_closed_on_conflict(env_v2, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_TTS_RATE", "1.0")
    monkeypatch.setenv("EPISODE_SPLIT_ENABLED", "1")
    monkeypatch.setenv("EPISODE_MIN_SEC", "15")
    monkeypatch.setenv("EPISODE_TARGET_COMFORT_SEC", "56")
    monkeypatch.setenv("EPISODE_HARD_MAX_SEC", "70")
    monkeypatch.setattr(config, "DURATION_MIN_SEC", 15)
    monkeypatch.setattr(config, "DURATION_MAX_SEC", 70)
    novel, stage1, stage2, lines = _multi_dialogue_collision_fixture()
    # Declare 3 hooks: V1 (in Ep1), V13 & V14 (both in last episode)
    stage2["hook_voice_ids"] = ["V1", "V13", "V14"]
    res = lw.generate_lightweight_outline_result(novel, service=_Svc([stage1, stage2]), budget_max=680)
    assert res["executable"], res["failure"]
    base = res["plan"]
    identity = dict(book_index=1, book_name="匿名港卷", chapter_index=1)
    _, subplans = episodes.prepare_episodes(base, novel, identity, prior_revision="rev0")
    assert len(subplans) == 2
    last_ep = subplans[-1]
    last_bundle = production.admit_production_plan(last_ep, novel)
    captured = _capture_three_director_entries(last_bundle, novel, identity)
    last_n = len(last_ep["dialogue_lines"])
    for payload in captured.values():
        refs = payload["chapter_hook"]["hook_voice_refs"]
        assert len(refs) == 2
        assert [r["id"] for r in refs] == [f"D{last_n - 1}", f"D{last_n}"]
        assert [r["text"] for r in refs] == [lines[-2][1], lines[-1][1]]
        assert [r["speaker_name"] for r in refs] == [lines[-2][0], lines[-1][0]]

    # Fail-closed 1: unresolvable hook_carrier MUST raise ValueError
    bad_bundle = copy.deepcopy(last_bundle)
    bad_bundle["plan"]["hook_carrier"] = "B99/台词99"
    with pytest.raises(ValueError, match="hook_voice_refs"):
        production.build_author_user_prompt(identity=identity, novel_text=novel, plan_bundle=bad_bundle)

    # Fail-closed 2: partial valid + partial invalid multi-hook carrier MUST raise ValueError
    partial_bad = copy.deepcopy(last_bundle)
    partial_bad["plan"]["hook_carrier"] = f"B{last_n - 1}/台词{last_n - 1}；B99/台词99"
    with pytest.raises(ValueError, match="hook_voice_refs"):
        production.build_author_user_prompt(identity=identity, novel_text=novel, plan_bundle=partial_bad)

    # Fail-closed 3: tampered parent locked_unit_uid MUST raise ValueError
    tampered_parent = copy.deepcopy(last_bundle)
    tampered_parent["plan"]["voice_units"][-1]["locked_unit_uid"] = "v_tampered_wrong_parent"
    with pytest.raises(ValueError, match="hook_voice_refs_parent_mismatch"):
        production.build_author_user_prompt(identity=identity, novel_text=novel, plan_bundle=tampered_parent)

    # Fail-closed 4 (P1-2): empty locked_unit_uid MUST NOT fail-open
    empty_locked = copy.deepcopy(last_bundle)
    empty_locked["plan"]["voice_units"][-1]["locked_unit_uid"] = ""
    with pytest.raises(ValueError, match="hook_voice_refs_parent_mismatch"):
        production.build_author_user_prompt(identity=identity, novel_text=novel, plan_bundle=empty_locked)

    # Fail-closed 5 (P1-2): missing/empty voice_units MUST NOT fail-open
    empty_units = copy.deepcopy(last_bundle)
    empty_units["plan"]["voice_units"] = []
    with pytest.raises(ValueError, match="hook_voice_refs_parent_mismatch"):
        production.build_author_user_prompt(identity=identity, novel_text=novel, plan_bundle=empty_units)

    # Fail-closed 6 (P2-2): non-empty hook_spoken with pure-visual hook_carrier MUST conflict
    visual_conflict = copy.deepcopy(last_bundle)
    visual_conflict["plan"]["hook_carrier"] = "B1/画面"
    with pytest.raises(ValueError, match="hook_voice_refs_conflict"):
        production.build_author_user_prompt(identity=identity, novel_text=novel, plan_bundle=visual_conflict)


# T17: 冻结回读与分集前复用同一顺序联合可行性判断（含 Stage1 声音倒挂、Stage2 无声拍倒挂及直调 plan_episodes）
def test_t17_freeze_readback_and_pre_episode_split_reuse_event_order_gate(env_v2):
    novel, stage1, stage2, ids = _harbor_three_event_fixture()
    res = lw.generate_lightweight_outline_result(novel, service=_Svc([stage1, stage2]), budget_max=680)
    assert res["executable"], res["failure"]
    base = res["plan"]
    identity = dict(book_index=1, book_name="匿名港卷", chapter_index=1)

    # 1) Voice-event order inversion in frozen voice_contract
    tampered_voice = copy.deepcopy(base)
    tampered_voice["voice_contract"]["stage1"]["events"].reverse()
    tampered_voice["lightweight_plan"]["voice_lock_sha256"] = plan_digest(tampered_voice["voice_contract"])
    with pytest.raises(ValueError, match="stage1_voice_event_order_conflict"):
        es.plan_episodes(novel, tampered_voice)
    with pytest.raises(ValueError, match="stage1_voice_event_order_conflict"):
        episodes.prepare_episodes(tampered_voice, novel, identity, prior_revision="rev0")
    with pytest.raises(ValueError, match="stage1_voice_event_order_conflict"):
        production.admit_production_plan(tampered_voice, novel)

    # 2) Silent-beat event order inversion in frozen voice_contract.stage2
    tampered_silent = copy.deepcopy(base)
    tampered_silent["voice_contract"]["stage2"]["shot_beats"].append(dict(
        event_id="E1", text="补拍铁闸空镜。", purpose="回切空镜",
        source_id=ids["值班员拉开铁闸门，检查进港登记簿。"], voice_id="", visual_ids=[], fatal_victims=[],
    ))
    tampered_silent["lightweight_plan"]["voice_lock_sha256"] = plan_digest(tampered_silent["voice_contract"])
    with pytest.raises(ValueError, match="stage2_beat_event_order_conflict"):
        es.plan_episodes(novel, tampered_silent)
    with pytest.raises(ValueError, match="stage2_beat_event_order_conflict"):
        episodes.prepare_episodes(tampered_silent, novel, identity, prior_revision="rev0")
    with pytest.raises(ValueError, match="stage2_beat_event_order_conflict"):
        production.admit_production_plan(tampered_silent, novel)


# T18: 双 Stage1 失败止损不消耗语义复核与 Stage2
def test_t18_double_stage1_order_failure_stops_without_spending_review_or_stage2(env_v2, monkeypatch):
    monkeypatch.setenv(route.SEMANTIC_REVIEW_ENV, "1")
    novel, stage1, stage2, _ = _harbor_three_event_fixture()
    inverted = copy.deepcopy(stage1)
    inverted["facts"][0]["event_id"] = "E2"
    inverted["facts"][1]["event_id"] = "E1"
    svc = _Svc([inverted, inverted, {"findings": []}, stage2])
    res = lw.generate_lightweight_outline_result(novel, service=svc)
    assert not res["executable"]
    assert res["failure"]["code"] == "stage1_lock_invalid"
    assert len(svc.requests) == 2
    fail_attempts = res["failure"]["attempts"]
    assert len(fail_attempts) == 2
    assert all(a["stage"] == "stage1_lock" for a in fail_attempts)
    assert "stage1_voice_event_order_conflict" in res["acceptance"]["codes"]

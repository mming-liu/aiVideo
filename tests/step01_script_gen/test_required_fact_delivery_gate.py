# -*- coding: utf-8 -*-
"""WP3-G3：Step01 大纲必达信息交付校验的**入口级**正反例.

规则（`quality_issues._required_fact_delivery_issues`）：

1. `required_fact_not_delivered`（hard）：`plan.required_facts` 声明的承载
   （`B{n}/画面|台词k|旁白k` 或 presentation `fact_bindings`）没有任何镜头
   （含 hook）通过 `plan_refs` / 播出正文交付；
2. `required_fact_carrier_mismatch`（visual_risk）：承载被交付，但这条事实的
   主张/原文证据分句在交付镜头的画面文本或播出正文里**零关键词映射**。

全部用例只经真实入口 ``collect_structured_issues``（质量门收集器），不直接调用
私有检测函数——证明检查确实注册进了正式门。``checklist_runner`` 传最小桩（空
results），``blocking_categories`` / ``video_only_categories`` 传空集，避免把
checklist 分类告警混进断言。

样本遵守 AGENTS.md「内容无关性与夹具」：匿名角色（甲/乙/丙）、结构化字段由本文件
构造，不含任何具体作品的人名/情节/章节号，也不读 ``output/``、不调模型。
覆盖矩阵：

- 交付 hard：画面承载缺失 / 声音承载缺失 / 整稿无 plan_refs（旧稿 → 0）
- 载体文本一致性：可核 → 通过；同镜文本讲另一件事 → visual_risk（画面 / 声音两侧）
- 旧稿兼容：无 plan / 无 required_facts / 无承载机制 / 单独缺承载（计划层负责）
- 解析路径：presentation 视图不可读时退回 `｜承载：` 文案解析，判据不失效
- 多承载：任一承载被交付即不判 hard（保守口径）
- 故障：检测器异常 → ``checker_failed=True`` + ``CHECK_FAILED``（不得当 PASS）
- 注册表：severity / 收敛模式 / blocking+repair 集合与检测器一致，成对目标合法
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from step01_script_gen import quality_issues as qi  # noqa: E402
from step01_script_gen import rule_registry  # noqa: E402
from step01_script_gen.repair_fields import validate_repair_targets  # noqa: E402

#: 本包新增的两个 code（用于在整份 issue 表里过滤新判据的命中）。
CODES = ("required_fact_not_delivered", "required_fact_carrier_mismatch")


# ---------------------------------------------------------------------------
# 匿名最小夹具（内容无关：角色/道具/台词全部由本文件声明）
# ---------------------------------------------------------------------------
def _plan(facts, beats, lines, narration=None, **extra) -> dict:
    """最小 v5 形状计划：只填必达信息交付判据要读的字段."""
    plan = {
        "main_events": ["事件一"],
        "required_facts": list(facts),
        "fact_uids": ["f%02d" % (i + 1) for i in range(len(facts))],
        "shot_beats": list(beats),
        "dialogue_lines": list(lines),
        "narration_lines": list(narration or []),
        "hook_spoken": [],
        "hook_carrier": "",
        "plan_contract_version": 5,
    }
    plan.update(extra)
    return plan


def _shot(index: int, **overrides) -> dict:
    """最小镜头样本：字段给合法空值，只覆盖与本判据相关的项."""
    shot = {
        "index": index,
        "duration_sec": 6.0,
        "plan_refs": {"beats": [], "lines": []},
        "narration_segment": "",
        "subtitle": "",
        "ff_desc": "",
        "lf_desc": "",
        "motion_desc": "",
        "prompt": "",
        "content": "",
        "frame_layouts": {"ff": [], "lf": [], "kfs": []},
        "keyframes": [],
    }
    shot.update(overrides)
    return shot


def _collect(script: dict):
    """经真实质量门收集器取「本判据」的 issues 与 checker_failed."""
    issues, checker_failed, _rule_version = qi.collect_structured_issues(
        script, set(), set(),
        checklist_runner=lambda _script: {"results": {}},
    )
    return [issue for issue in issues if issue.code in CODES], checker_failed


#: 两镜计划：B1 画面承载「甲交玉佩」，B2 画面承载「甲连夜离城」。
_PLAN_TWO_VISUAL = _plan(
    ["甲把玉佩交给乙。｜原文证据：“甲解下腰间玉佩，递到乙手中”｜承载：B1/画面",
     "甲连夜离城。｜原文证据：“甲连夜出城，一路向北”｜承载：B2/画面"],
    ["节拍：甲解下腰间玉佩递给乙｜载体：画面",
     "节拍：甲连夜出城｜载体：画面"],
    [],
)


def _shot_carrying_beat1() -> dict:
    """只交付 B1、且画面文本真的写了「甲解下腰间玉佩递到乙手中」的镜头."""
    return _shot(
        1, plan_refs={"beats": [1], "lines": []},
        ff_desc="甲解下腰间玉佩递到乙手中",
        motion_desc="甲解下腰间玉佩递给乙")


# ---------------------------------------------------------------------------
# 1) 交付 hard：承载存在，但没有任何镜头引用/承载它
# ---------------------------------------------------------------------------
def test_declared_carrier_without_any_shot_delivery_is_hard():
    """正例：F2 的承载 B2/画面 没有被任何镜头的 plan_refs 引用 → hard（只报 F2）."""
    script = {"chapter_outline": _PLAN_TWO_VISUAL, "shots": [_shot_carrying_beat1()]}
    hits, checker_failed = _collect(script)
    assert checker_failed is False
    assert [issue.code for issue in hits] == ["required_fact_not_delivered"]
    issue = hits[0]
    assert issue.severity == "hard" and qi.is_blocking(issue)
    assert issue.repairable is True
    assert issue.shot_id == 1
    assert issue.field_path == "plan_refs"
    assert issue.entity_id == "f02"
    assert "F2" in issue.message and "B2/画面" in issue.message
    assert issue.repair_targets
    valid, rejected = validate_repair_targets(
        issue.repair_targets, {"shot_1": _shot_carrying_beat1()})
    assert valid and not rejected, (valid, rejected)


def test_voice_carrier_without_delivery_is_hard():
    """正例（声音侧）：F2 声明由 B2/台词1 承载，但没有任何镜头交付这条声音 → hard."""
    plan = _plan(
        ["乙说桥已修好。｜原文证据：“桥已修好”｜承载：B2/台词1"],
        ["节拍：甲解下玉佩递给乙｜载体：画面", "节拍：乙开口｜载体：台词1"],
        ["桥已修好"])
    shots = [_shot_carrying_beat1()]
    hits, checker_failed = _collect({"chapter_outline": plan, "shots": shots})
    assert checker_failed is False
    assert [issue.code for issue in hits] == ["required_fact_not_delivered"]
    issue = hits[0]
    assert issue.severity == "hard" and qi.is_blocking(issue)
    assert issue.shot_id == 1
    fields = [target["field_path"] for target in issue.repair_targets]
    assert "plan_refs" in fields and "narration_segment" in fields, fields
    valid, rejected = validate_repair_targets(
        issue.repair_targets, {"shot_1": shots[0]})
    assert valid and not rejected, (valid, rejected)


# ---------------------------------------------------------------------------
# 2) 载体存在且文本可核 → 通过
# ---------------------------------------------------------------------------
def test_delivered_carriers_with_mapping_text_pass():
    """反例（不应报）：画面与声音承载都被交付，且载体文本能核到事实要素."""
    plan = _plan(
        ["甲把玉佩交给乙。｜原文证据：“甲解下腰间玉佩，递到乙手中”｜承载：B1/画面",
         "乙说桥已修好。｜原文证据：“桥已修好”｜承载：B2/台词1"],
        ["节拍：甲解下腰间玉佩递给乙｜载体：画面", "节拍：乙开口｜载体：台词1"],
        ["桥已修好"])
    shots = [
        _shot_carrying_beat1(),
        _shot(2, plan_refs={"beats": [2], "lines": [1]},
              narration_segment="乙道：桥已修好。"),
    ]
    hits, checker_failed = _collect({"chapter_outline": plan, "shots": shots})
    assert checker_failed is False
    assert hits == []


def test_voice_carrier_delivered_by_broadcast_text_counts():
    """反例（不应报）：plan_refs 没引用节拍，但本镜播出正文逐字承载该台词 → 算交付.

    交付判据是「有没有交付载体」；`plan_refs` 覆盖缺失另由事件履约契约报，
    本判据不重复把它算成「必达信息未交付」。
    """
    plan = _plan(
        ["乙说桥已修好。｜原文证据：“桥已修好”｜承载：B1/台词1"],
        ["节拍：乙开口｜载体：台词1"], ["桥已修好"])
    shots = [_shot(1, plan_refs={"beats": [], "lines": []},
                   narration_segment="乙道：桥已修好")]
    hits, checker_failed = _collect({"chapter_outline": plan, "shots": shots})
    assert checker_failed is False
    assert hits == []


# ---------------------------------------------------------------------------
# 3) 载体存在但文本不符 → visual_risk（可修复）
# ---------------------------------------------------------------------------
def test_delivered_carrier_with_unrelated_text_is_visual_risk():
    """正例：B1 被交付，但该镜画面文本讲的是另一件事 → visual_risk（可修复）."""
    plan = _plan(
        ["甲把玉佩交给乙。｜原文证据：“甲解下腰间玉佩，递到乙手中”｜承载：B1/画面"],
        ["节拍：甲解下腰间玉佩递给乙｜载体：画面"], [])
    shot = _shot(
        1, plan_refs={"beats": [1], "lines": []},
        ff_desc="两人在院中对坐饮茶",
        motion_desc="院中两人对坐，桌上摆着茶壶",
        prompt="庭院中两人对坐饮茶，石桌上摆着茶具")
    hits, checker_failed = _collect({"chapter_outline": plan, "shots": [shot]})
    assert checker_failed is False
    assert [issue.code for issue in hits] == ["required_fact_carrier_mismatch"]
    issue = hits[0]
    assert issue.severity == "visual_risk" and qi.is_blocking(issue)
    assert issue.repairable is True
    assert issue.shot_id == 1
    assert issue.field_path in ("ff_desc", "lf_desc", "motion_desc", "prompt")
    assert "F1" in issue.message
    assert issue.repair_targets
    valid, rejected = validate_repair_targets(issue.repair_targets, {"shot_1": shot})
    assert valid and not rejected, (valid, rejected)


def test_voice_carrier_text_mismatch_is_visual_risk():
    """正例（声音侧）：承载节拍被声明，但本镜播出正文说的是另一件事 → visual_risk."""
    plan = _plan(
        ["乙说桥已修好。｜原文证据：“桥已修好”｜承载：B1/台词1"],
        ["节拍：乙开口｜载体：台词1"], ["桥已修好"])
    shots = [_shot(1, plan_refs={"beats": [1], "lines": []},
                   narration_segment="乙道：桥塌了")]
    hits, checker_failed = _collect({"chapter_outline": plan, "shots": shots})
    assert checker_failed is False
    assert [issue.code for issue in hits] == ["required_fact_carrier_mismatch"]
    issue = hits[0]
    assert issue.severity == "visual_risk"
    assert issue.field_path == "narration_segment"
    assert [t["field_path"] for t in issue.repair_targets] == ["narration_segment"]


def test_voice_fact_cannot_be_delivered_by_visual_description_or_subtitles():
    plan = _plan(["桥已经修好。｜承载：B1/台词1"],
                 ["节拍：甲开口｜载体：台词1"], ["桥已经修好"])
    shot = _shot(1, plan_refs={"beats": [1], "lines": [1]},
                 ff_desc="桥已经修好。", subtitle="桥已经修好。")
    hits, failed = _collect({"chapter_outline": plan, "shots": [shot]})
    assert not failed
    assert [issue.code for issue in hits] == ["required_fact_carrier_mismatch"]


def test_voice_fact_requires_actual_windows_when_speech_contract_is_declared():
    from tests.step01_script_gen.test_speech_execution_gate import make_script

    script = make_script()
    assert _collect(script) == ([], False)
    script["shots"][0]["speech"]["windows"] = []
    hits, failed = _collect(script)
    assert not failed
    assert [issue.code for issue in hits] == ["required_fact_carrier_mismatch"]


# ---------------------------------------------------------------------------
# 4) 旧稿 / 契约未声明 → 0（legacy 兼容）
# ---------------------------------------------------------------------------
def test_script_without_plan_has_no_hits():
    """旧稿 1：无 `chapter_outline`（历史快照）→ 0."""
    hits, checker_failed = _collect({"shots": [_shot(1)]})
    assert checker_failed is False
    assert hits == []


def test_plan_without_required_facts_has_no_hits():
    """旧稿 2：计划存在但没有 `required_facts`（没有必达信息契约）→ 0."""
    plan = _plan([], ["节拍：甲解下腰间玉佩递给乙｜载体：画面"], [])
    hits, checker_failed = _collect(
        {"chapter_outline": plan, "shots": [_shot(1)]})
    assert checker_failed is False
    assert hits == []


def test_plan_without_any_carrier_declaration_has_no_hits():
    """旧稿 3：计划有必达事实，但整份计划没有承载机制（早于承载契约）→ 0."""
    plan = _plan(["甲把玉佩交给乙。｜原文证据：“甲解下腰间玉佩，递到乙手中”"],
                 ["节拍：甲解下腰间玉佩递给乙｜载体：画面"], [])
    hits, checker_failed = _collect(
        {"chapter_outline": plan, "shots": [_shot_carrying_beat1()]})
    assert checker_failed is False
    assert hits == []


def test_whole_script_without_plan_refs_has_no_hits():
    """旧稿 4：整稿没有 `plan_refs` 声明 → 0（与事件履约契约同口径）.

    承载契约存在而整稿未声明时「无可核 ≠ 被破坏」——与 `check_event_contract`
    对历史快照的容忍口径一致，本判据不制造假 hard。
    """
    shot = _shot_carrying_beat1()
    shot.pop("plan_refs")
    hits, checker_failed = _collect(
        {"chapter_outline": _PLAN_TWO_VISUAL, "shots": [shot]})
    assert checker_failed is False
    assert hits == []


def test_single_fact_without_carrier_is_left_to_plan_layer():
    """契约混合形态：某条事实单独缺承载声明 → 计划层 `carrier_fact_missing` 负责.

    质量门只在「承载被声明但没人交付」时报；不把计划层契约缺口重复记成一条
    hard（否则同根因会两处各报一次）。
    """
    plan = _plan(
        ["甲把玉佩交给乙。｜原文证据：“甲解下腰间玉佩，递到乙手中”｜承载：B1/画面",
         "甲连夜离城。｜原文证据：“甲连夜出城，一路向北”"],
        ["节拍：甲解下腰间玉佩递给乙｜载体：画面", "节拍：甲连夜出城｜载体：画面"],
        [])
    hits, checker_failed = _collect(
        {"chapter_outline": plan, "shots": [_shot_carrying_beat1()]})
    assert checker_failed is False
    assert hits == []


# ---------------------------------------------------------------------------
# 5) 解析路径：视图不可读时退回旧形状 `｜承载：` 文案解析
# ---------------------------------------------------------------------------
def test_unreadable_presentation_view_falls_back_to_text_carriers():
    """视图读取准入失败（`hook_carrier` 类型非法）时，`｜承载：` 文案解析仍生效.

    `F2` 的 B2/画面 没人交付 ⇒ 仍应报 hard；证明回退不是「静默跳过」。
    """
    plan = _plan(
        ["甲把玉佩交给乙。｜原文证据：“甲解下腰间玉佩，递到乙手中”｜承载：B1/画面",
         "甲连夜离城。｜原文证据：“甲连夜出城，一路向北”｜承载：B2/画面"],
        ["节拍：甲解下腰间玉佩递给乙｜载体：画面", "节拍：甲连夜出城｜载体：画面"],
        [], hook_carrier=5)
    hits, checker_failed = _collect(
        {"chapter_outline": plan, "shots": [_shot_carrying_beat1()]})
    assert checker_failed is False
    assert [issue.code for issue in hits] == ["required_fact_not_delivered"]
    assert "F2" in hits[0].message


# ---------------------------------------------------------------------------
# 6) 多承载：任一承载被交付即不判 hard（保守口径）
# ---------------------------------------------------------------------------
def test_multi_carrier_fact_passes_when_any_carrier_is_delivered():
    """反例（不应报）：`B1/画面、B2/台词1` 多承载，B1 已交付 ⇒ 不判 hard.

    多承载是隔离实验形态（单承载是生产默认）；本判据按「至少一个承载被交付」
    保守口径，避免把「另一条承载未拍/未说」误报成整条必达信息丢失。
    """
    plan = _plan(
        ["甲把玉佩交给乙。｜原文证据：“甲解下腰间玉佩，递到乙手中”"
         "｜承载：B1/画面、B2/台词1"],
        ["节拍：甲解下腰间玉佩递给乙｜载体：画面", "节拍：乙开口｜载体：台词1"],
        ["桥已修好"])
    shots = [_shot_carrying_beat1()]
    hits, checker_failed = _collect({"chapter_outline": plan, "shots": shots})
    assert checker_failed is False
    assert hits == []


# ---------------------------------------------------------------------------
# 7) 故障：检测器异常 = 该章没有被检测（不得当 PASS）
# ---------------------------------------------------------------------------
def test_detector_failure_is_reported_as_check_failed(monkeypatch):
    """检测器自身异常 → checker_failed=True + CHECK_FAILED（fail-closed）."""

    def _boom(_script):
        raise RuntimeError("必达信息交付检测器故意故障")

    monkeypatch.setattr(qi, "_required_fact_delivery_issues", _boom)
    issues, checker_failed, _rule_version = qi.collect_structured_issues(
        {"shots": [_shot(1)]}, set(), set(),
        checklist_runner=lambda _script: {"results": {}},
    )
    assert checker_failed is True
    assert any(issue.code == "CHECK_FAILED" and "必达信息交付检查器异常" in issue.message
               for issue in issues), [issue.code for issue in issues]


# ---------------------------------------------------------------------------
# 8) 注册表口径：severity / 收敛模式 / 修复通路与检测器一致
# ---------------------------------------------------------------------------
def test_new_rules_registered_with_repair_path():
    """两个新 code 必须在注册表里，且与检测器 severity / 修复面同口径（零孤儿）."""
    expected = {
        "required_fact_not_delivered": "hard",
        "required_fact_carrier_mismatch": "visual_risk",
    }
    blocking = rule_registry.blocking_categories()
    repairable = rule_registry.repair_priority_categories()
    for code, severity in expected.items():
        spec = rule_registry.by_code(code)
        assert spec is not None, f"{code} 未登记"
        assert spec.severity == severity, (code, spec.severity)
        assert spec.layer == "Layer2", (code, spec.layer)
        assert spec.convergence_mode == "llm_repair", (code, spec.convergence_mode)
        assert code in blocking, code
        assert code in repairable, code
        assert qi.is_blocking(qi.Issue(code=code, severity=severity, message="x"))

def test_native_carry_exit_requires_all_physical_and_temporal_witnesses():
    from copy import deepcopy

    prop = {"id": "p1", "appearance": "蓝布包裹", "state": "held", "holder": "甲",
            "space_id": "s1", "region_id": "door"}
    shot = {"index": 2, "duration_sec": 9., "motion_segments": [
        {"start": 0., "end": 4., "text": "甲开口辞别。"},
        {"start": 4., "end": 9., "text": "话音刚落，他拎着蓝布包裹转身跨出门槛离去。"}],
        "spatial_transitions": [{"name": "甲", "start": "ff", "end": "lf",
                                 "from": "s1:door", "to": "absent", "event": "甲说罢拿了包裹就转身走出门"}],
        "director_state_delta": {"changes": [
            {"frame": "lf", "kind": "actor_location", "id": "a1", "label": "甲",
             "before": {"space_id": "s1", "region_id": "door"}, "after": {"state": "absent"}},
            {"frame": "lf", "kind": "prop_state", "id": "p1",
             "before": {"state": "held", "actor_id": "a1"}, "after": {"state": "not_present"}}]},
        "frame_layouts": {"ff": [{"name": "甲", "on_screen": True}, {"name": "乙", "on_screen": True}],
                          "lf": [{"name": "甲", "on_screen": False, "presence": "absent"}]},
        "frame_prop_states": {"ff": [prop], "lf": []},
        "director_prop_availability": [{"frame": "lf", "id": "p1", "state": "not_present"}]}
    script = {"step01_v2_source_sha256": "a" * 64, "shots": [shot]}
    windows = {2: {"windows": [{"voice_delivery": "spoken", "speaker": "甲",
                                "speaker_visibility": "on_screen", "end_sec": 4.}]}}
    units = ["说罢拿了包裹就走"]
    def check(x, w=windows, u=units, carrier=qi._FC_VISUAL):
        return qi._fc_native_carried_exit(x, {"kind": carrier}, x["shots"], u, w)
    assert check(script)
    assert not check(script, carrier=qi._FC_DIALOGUE)
    assert not check(script, u=["说罢拿了玉佩就走"])
    assert not check(script, u=["说罢拿了包裹就走", "乙留下等待"])
    wrong_actor = deepcopy(script); wrong_actor["shots"][0]["director_state_delta"]["changes"][1]["before"]["actor_id"] = "a2"
    assert not check(wrong_actor)
    remained = deepcopy(script); remained["shots"][0]["frame_prop_states"]["lf"] = [prop]
    assert not check(remained)
    wrong_speech = deepcopy(windows); wrong_speech[2]["windows"][0]["speaker"] = "乙"
    assert not check(script, w=wrong_speech)
    bad_time = deepcopy(windows); bad_time[2]["windows"][0]["end_sec"] = 7.
    assert not check(script, w=bad_time)
    no_exit = deepcopy(script); no_exit["shots"][0]["motion_segments"][-1]["text"] = "话音刚落，他拎着蓝布包裹站定。"
    assert not check(no_exit)
    no_prop = deepcopy(script); no_prop["shots"][0]["motion_segments"][-1]["text"] = "话音刚落，他转身跨出门槛离去。"
    assert not check(no_prop)
    negated = deepcopy(script); negated["shots"][0]["motion_segments"][-1]["text"] = "话音刚落，他没拎着蓝布包裹便跨出门槛离去。"
    assert not check(negated)

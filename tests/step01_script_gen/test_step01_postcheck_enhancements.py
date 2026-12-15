# -*- coding: utf-8 -*-
"""Q07：Step01 确定性后置检查增强（S1-1 ~ S1-5）的**入口级**正反例.

全部用例只经真实入口 ``collect_structured_issues``（质量门收集器）验证，不直接
调用私有检测函数——这样才能证明 5 项检查确实注册进了正式质量门，而不是一份
「函数自测」。``checklist_runner`` 传最小桩（空 results），
``blocking_categories`` / ``video_only_categories`` 传空集，避免把 checklist 分类
告警混进断言。

样本遵守 AGENTS.md「内容无关性与夹具」：匿名角色（阿甲/阿乙/阿丙）、结构化
字段由本文件构造，不含任何具体作品的人名/情节/章节号；阈值本身是**启发式判据**，
用例同时覆盖「应报」与「不应报」两侧（含旧格式兼容与边界豁免）。

覆盖矩阵：
- S1-1 audio_cue/narration_segment 人声载体一致性            正例 2 + 反例 3
- S1-2 同镜 ff/lf 文本雷同                                   正例 1 + 反例 3
- S1-3 台词估时 + 余量 > 本镜 duration_sec                   正例 1 + 反例 3
- S1-4 画外/未上镜角色名泄漏进视觉描述/prompt                正例 2 + 反例 2
- S1-5 support.id 未登记 / 载具缺尺寸（advisory，不阻断旧格式） 正例 2 + 反例 2
- WP3 动作时间标签倒置/零长度/负值/不可解析（visual_risk，只报不改） 正例 3 + 反例 2
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from step01_script_gen.quality_issues import (  # noqa: E402
    S1_FF_LF_SIM_THRESHOLD,
    collect_structured_issues,
    is_blocking,
)

#: 本包新增的 5 项检查全部 code（S1-5 含两个 code）。
S1_CODES = (
    "audio_cue_narration_mismatch",
    "ff_lf_near_duplicate",
    "speech_duration_over_shot_duration",
    "offscreen_character_name_leak",
    "support_id_unregistered",
    "scene_object_size_missing",
)

#: 匿名角色表（内容无关；运行期从输入取名字才是生产口径）。
CHARACTERS = [{"identifier": "阿甲"}, {"identifier": "阿乙"}, {"identifier": "阿丙"}]


def _shot(**overrides) -> dict:
    """最小 shot 样本：只填本项关心的字段，其余给合法空值."""
    shot = {
        "index": 1,
        "duration_sec": 12.0,
        "ff_desc": "",
        "lf_desc": "",
        "motion_desc": "",
        "prompt": "",
        "audio_cue": "",
        "narration_segment": "",
        "keyframes": [],
        "frame_layouts": {"ff": [], "lf": [], "kfs": []},
        "char_layout": [],
    }
    shot.update(overrides)
    return shot


def _collect(script: dict):
    """经真实质量门收集器取 issues（禁止绕过总入口直接调私有检测函数）."""
    payload = dict(script)
    payload.setdefault("shots", [])
    issues, checker_failed, _rule_version = collect_structured_issues(
        payload, set(), set(),
        checklist_runner=lambda _script: {"results": {}},
    )
    assert checker_failed is False, "质量检查器不应因本夹具异常（false fail）"
    return issues


def _by_code(issues, code: str):
    return [issue for issue in issues if issue.code == code]


def _s1_issues(issues):
    return [issue for issue in issues if issue.code in S1_CODES]


# ---------------------------------------------------------------------------
# S1-1：audio_cue 的人声声明 vs narration_segment 播出正文
# ---------------------------------------------------------------------------
def test_s1_1_declared_no_voice_but_narration_present():
    """正例：audio_cue 写「人声=无」，但旁白正文存在 → hard，指点 audio_cue."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            audio_cue="人声=无；音效=水波轻拍；背景音乐=舒缓弦乐",
            narration_segment="旁白：夜色渐深，船灯在风里摇晃。",
        )],
    }
    issues = _by_code(_collect(script), "audio_cue_narration_mismatch")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "hard" and is_blocking(issue)
    assert issue.repairable is True
    assert issue.shot_id == 1
    assert issue.field_path == "audio_cue"


def test_s1_1_narration_voice_declared_without_text():
    """正例（或反之）：声明「人声=旁白…」却无旁白正文 → hard，指点 narration_segment."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            audio_cue="人声=旁白（低沉男声，平缓叙述）；音效=远处蝉鸣",
            narration_segment="",
        )],
    }
    issues = _by_code(_collect(script), "audio_cue_narration_mismatch")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "hard" and is_blocking(issue)
    assert issue.shot_id == 1
    assert issue.field_path == "narration_segment"


def test_s1_1_nonverbal_vocalization_is_not_a_speech_mismatch():
    """反例：非言语发声（惊叫/闷哼/娇笑）不产生 TTS 台词，不因「有声明无正文」误报."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            audio_cue="人声=阿甲惊叫；音效=水花四溅、利刃入水",
            narration_segment="",
        )],
    }
    assert _by_code(_collect(script), "audio_cue_narration_mismatch") == []


def test_s1_1_consistent_voice_and_text_has_no_finding():
    """反例：人声声明与实际台词一致 → 不报."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            audio_cue="人声=阿甲，语速缓慢，音色清朗；音效=酒水晃荡",
            narration_segment="阿甲道：把话说清楚，别急着走。",
        )],
    }
    assert _by_code(_collect(script), "audio_cue_narration_mismatch") == []


def test_s1_1_legacy_audio_cue_without_voice_slot_is_not_judged():
    """反例：旧格式 cue 只有音效/背景音乐、没有「人声=」槽位 → 无法判定，不报."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            audio_cue="音效=水波声；背景音乐=古琴",
            narration_segment="旁白：船在水上缓缓前行。",
        )],
    }
    assert _by_code(_collect(script), "audio_cue_narration_mismatch") == []


# ---------------------------------------------------------------------------
# S1-2：同镜 ff_desc vs lf_desc 文本雷同
# ---------------------------------------------------------------------------
_S1_2_FF = "黄昏院中，阿甲坐在石凳上，双手放在膝头，目光低垂望向地面"


def test_s1_2_near_duplicate_ff_lf():
    """正例：同镜首尾帧描述只差装饰语 → visual_risk，指点 ff_desc/lf_desc."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            ff_desc=_S1_2_FF,
            lf_desc=_S1_2_FF + "，画面延续保持该状态",
            char_layout=[{"name": "阿甲"}],
        )],
    }
    issues = _by_code(_collect(script), "ff_lf_near_duplicate")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "visual_risk" and is_blocking(issue)
    assert issue.repairable is True
    assert issue.shot_id == 1
    assert issue.field_path == "ff_desc"
    assert "jaccard=" in issue.evidence


def test_s1_2_pose_change_is_not_a_duplicate():
    """反例：文本高度相似，但姿态有可证明变化（坐→跪坐）→ 不报."""
    from shared.split_similarity import jaccard_bigram

    from step01_script_gen.quality_issues import _kf_clean_text

    ff = ("黄昏院中，阿甲坐在石凳上，双手放在膝头，目光低垂望向地面，"
          "身旁石桌上摆着一盏冷茶，院子里很安静")
    lf = ("黄昏院中，阿甲跪坐石凳上，双手放在膝头，目光低垂望向地面，"
          "身旁石桌上摆着一盏冷茶，院子里很安静")
    # 前置：这对文本确实达到相似度阈值，否则用例证明不了「姿态豁免」在起作用。
    assert jaccard_bigram(_kf_clean_text(ff), _kf_clean_text(lf)) >= S1_FF_LF_SIM_THRESHOLD
    script = {"characters": CHARACTERS,
              "shots": [_shot(ff_desc=ff, lf_desc=lf, char_layout=[{"name": "阿甲"}])]}
    assert _by_code(_collect(script), "ff_lf_near_duplicate") == []


def test_s1_2_explicit_static_shot_is_exempt():
    """反例：显式静镜（固定机位/静止标记）首尾本就一致 → 不报（要求显式标记而非强制改写）."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            ff_desc="固定机位，" + _S1_2_FF,
            lf_desc="固定机位，" + _S1_2_FF,
            motion_desc="前2秒：固定机位，阿甲静坐不动",
            char_layout=[{"name": "阿甲"}],
        )],
    }
    assert _by_code(_collect(script), "ff_lf_near_duplicate") == []


def test_s1_2_distinct_frames_have_no_finding():
    """反例：首尾帧动作/构图明显不同 → 不报."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            ff_desc="阿甲立于船头，双手扶栏，目光望向远处水面",
            lf_desc="阿甲跪坐舱中，双手捧着酒盏，低头看着炭火",
            char_layout=[{"name": "阿甲"}],
        )],
    }
    assert _by_code(_collect(script), "ff_lf_near_duplicate") == []


# ---------------------------------------------------------------------------
# S1-3：台词估时 + 0.5s 余量 > 本镜 duration_sec
# ---------------------------------------------------------------------------
_S1_3_LINE = "阿甲道：你别走，把话说完，这里的事还没有了结，谁都不能离开。"


def test_s1_3_dialogue_estimate_exceeds_shot_duration():
    """正例：台词估时放不进本镜时长 → hard，指点 duration."""
    script = {"characters": CHARACTERS,
              "shots": [_shot(duration_sec=3.0, narration_segment=_S1_3_LINE)]}
    issues = _by_code(_collect(script), "speech_duration_over_shot_duration")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "hard" and is_blocking(issue)
    assert issue.repairable is True
    assert issue.shot_id == 1
    assert issue.field_path == "duration_sec"
    assert "estimate=" in issue.evidence and "duration=" in issue.evidence


def test_s1_3_adequate_duration_has_no_finding():
    """反例：本镜时长足够容纳台词 + 余量 → 不报."""
    script = {"characters": CHARACTERS,
              "shots": [_shot(duration_sec=15.0, narration_segment=_S1_3_LINE)]}
    assert _by_code(_collect(script), "speech_duration_over_shot_duration") == []


def test_s1_3_short_line_hitting_minimum_floor_is_skipped():
    """反例：极短台词触到最小镜长下限（3s），余量判据不适用 → 不报."""
    script = {"characters": CHARACTERS,
              "shots": [_shot(duration_sec=3.0, narration_segment="阿甲道：走。")]}
    assert _by_code(_collect(script), "speech_duration_over_shot_duration") == []


def test_s1_3_plain_narration_without_dialogue_is_out_of_scope():
    """反例：纯旁白行（无台词/说话人前缀）不由本项判定（时间轴估时已覆盖）→ 不报."""
    script = {"characters": CHARACTERS,
              "shots": [_shot(
                  duration_sec=3.0,
                  narration_segment="夜色渐深，船灯摇晃，远处传来桨声。")]}
    assert _by_code(_collect(script), "speech_duration_over_shot_duration") == []


# ---------------------------------------------------------------------------
# S1-4：画外/未上镜角色名泄漏进视觉描述 / prompt
# ---------------------------------------------------------------------------
def _leak_layout() -> dict:
    return {
        "ff": [{"name": "阿甲", "on_screen": True},
               {"name": "阿乙", "on_screen": False}],
        "lf": [{"name": "阿甲", "on_screen": True}],
        "kfs": [],
    }


def test_s1_4_offscreen_name_in_frame_desc():
    """正例：本帧 on_screen=false 的角色名出现在 ff_desc → visual_risk + frame_id."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            index=2,
            ff_desc="阿甲独自站在门前，阿乙已退到画外",
            frame_layouts=_leak_layout(),
            char_layout=[{"name": "阿甲"}, {"name": "阿乙"}],
        )],
    }
    issues = _by_code(_collect(script), "offscreen_character_name_leak")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "visual_risk" and is_blocking(issue)
    assert issue.repairable is True
    assert issue.shot_id == 2
    assert issue.frame_id == "ff"
    assert issue.field_path == "ff_desc"
    assert issue.entity_id == "阿乙"


def test_s1_4_prompt_mentions_character_never_on_screen():
    """正例：prompt 提到本镜任何帧都未上镜的角色 → visual_risk，指点 prompt."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            index=3,
            prompt="室内近景，阿甲沉默不语，阿丙在画面外等候",
            frame_layouts={"ff": [{"name": "阿甲", "on_screen": True}],
                           "lf": [{"name": "阿甲", "on_screen": True}],
                           "kfs": []},
            char_layout=[{"name": "阿甲"}],
        )],
    }
    issues = _by_code(_collect(script), "offscreen_character_name_leak")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "visual_risk"
    assert issue.shot_id == 3 and issue.frame_id == ""
    assert issue.field_path == "prompt"
    assert issue.entity_id == "阿丙"


def test_s1_4_onscreen_names_are_not_flagged():
    """反例：描述里只出现本帧确实在画面的角色名 → 不报."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            ff_desc="阿甲独自站在门前，衣角被风吹起",
            frame_layouts=_leak_layout(),
            char_layout=[{"name": "阿甲"}, {"name": "阿乙"}],
        )],
    }
    assert _by_code(_collect(script), "offscreen_character_name_leak") == []


def test_s1_4_legacy_without_frame_layouts_is_not_judged():
    """反例：旧格式无 frame_layouts（只有 char_layout）→ 无法确定逐帧在场，不猜."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            ff_desc="阿甲与阿乙并肩立在门前",
            frame_layouts=None,
            char_layout=[{"name": "阿甲"}, {"name": "阿乙"}],
        )],
    }
    assert _by_code(_collect(script), "offscreen_character_name_leak") == []


# ---------------------------------------------------------------------------
# S1-5：support.id 未登记 / 载具缺尺寸（advisory，旧格式兼容、不阻断）
# ---------------------------------------------------------------------------
def test_s1_5_legacy_support_id_is_advisory_not_blocking():
    """正例：旧格式（无 spatial_contract）出现 support.id → advisory，不阻断."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            frame_layouts={"ff": [{"name": "阿甲", "on_screen": True,
                                   "support": {"id": "载具一号", "kind": "小舟"}}],
                           "lf": [], "kfs": []},
        )],
    }
    issues = _by_code(_collect(script), "support_id_unregistered")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "advisory"
    assert is_blocking(issue) is False
    assert issue.repairable is False
    assert issue.shot_id is None  # Phase 3a：根因是脚本级，跨镜同因聚合为 1 条
    assert issue.field_path == "frame_layouts.support.id"
    assert "载具一号" in issue.evidence


def test_s1_5_same_root_cause_across_shots_is_aggregated():
    """Phase 3a：同一根因（缺 spatial_contract v1）跨 N 镜 → 只报 1 条脚本级 advisory.

    第 1 章实测这条规则独占 25 条同文告警（217 条里最大单一噪音源）。
    聚合后镜头号与 id 全部保留在 message/evidence，不丢定位信息。
    """
    layout = {"ff": [{"name": "阿甲", "on_screen": True,
                      "support": {"id": "载具一号"}}], "lf": [], "kfs": []}
    script = {
        "characters": CHARACTERS,
        "shots": [
            _shot(index=1, frame_layouts=layout),
            _shot(index=2, frame_layouts=layout),
            _shot(index=3, frame_layouts={"ff": [{"name": "阿甲", "on_screen": True,
                                                  "support": {"id": "载具二号"}}],
                                          "lf": [], "kfs": []}),
        ],
    }
    issues = _by_code(_collect(script), "support_id_unregistered")
    assert len(issues) == 1, "同根因不应按镜重复记账"
    issue = issues[0]
    assert issue.severity == "advisory" and is_blocking(issue) is False
    assert issue.repairable is False
    assert issue.shot_id is None
    assert "3 个镜头" in issue.message
    assert "1,2,3" in issue.evidence
    assert "载具一号" in issue.evidence and "载具二号" in issue.evidence


def test_s1_5_vehicle_scene_object_missing_dimensions():
    """正例：载具类 scene_objects 缺 length_m/width_m → advisory."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot()],
        "scene_objects": {"载具二号": {"category": "车", "subtype": "带篷马车"}},
    }
    issues = _by_code(_collect(script), "scene_object_size_missing")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "advisory" and is_blocking(issue) is False
    assert issue.field_path == "scene_objects.载具二号"
    assert "length_m" in issue.message and "width_m" in issue.message


def test_s1_5_registered_or_sized_objects_produce_no_finding():
    """反例：spatial_contract v1 已登记 support.id / 载具已给尺寸 → 不报 S1-5."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            frame_layouts={"ff": [{"name": "阿甲", "on_screen": True,
                                   "support": {"id": "载具一号"}}],
                           "lf": [], "kfs": []},
        )],
        "spatial_contract": {"version": 1,
                             "spaces": [{"id": "载具一号", "regions": []}]},
        "scene_objects": {"载具二号": {"category": "船", "length_m": 4.5,
                                       "width_m": 1.3}},
    }
    issues = _s1_issues(_collect(script))
    assert [issue for issue in issues
            if issue.code in ("support_id_unregistered", "scene_object_size_missing")] == []


def test_s1_5_non_vehicle_category_missing_size_not_flagged():
    """反例：非载具类场景对象（院落/厅堂）缺尺寸属正常（空间类不走米制尺寸）→ 不报."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot()],
        "scene_objects": {"院落甲": {"category": "院落"}, "厅堂乙": {"category": "厅堂"}},
    }
    assert _by_code(_collect(script), "scene_object_size_missing") == []


def test_s1_5_old_format_is_never_blocked_by_s1_5():
    """旧格式回归：S1-5 只产生 advisory，任何场景都不能因此把旧格式判 BLOCK."""
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            frame_layouts={"ff": [{"name": "阿甲", "on_screen": True,
                                   "support": {"id": "载具一号"}}],
                           "lf": [{"name": "阿甲", "on_screen": True,
                                   "support": {"id": "载具一号"}}],
                           "kfs": []},
        )],
        "scene_objects": {"载具二号": {"category": "船"}},
    }
    s1_5 = [issue for issue in _collect(script)
            if issue.code in ("support_id_unregistered", "scene_object_size_missing")]
    assert s1_5, "夹具应至少命中一条 S1-5 advisory"
    assert all(issue.severity == "advisory" and not is_blocking(issue)
               for issue in s1_5)


# ---------------------------------------------------------------------------
# 只读性：5 项检查只读检测，不得改写任何字段（修复必须走整镜替换）
# ---------------------------------------------------------------------------
def test_s1_checks_are_read_only_on_the_script():
    import copy

    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            duration_sec=3.0,
            audio_cue="人声=无；音效=水声",
            narration_segment="阿甲道：你别走，把话说完，这里的事还没有了结。",
            ff_desc="黄昏院中，阿乙坐在石凳上，双手放在膝头，目光低垂望向地面",
            lf_desc="黄昏院中，阿乙坐在石凳上，双手放在膝头，目光低垂望向地面，画面延续保持该状态",
            frame_layouts={
                "ff": [{"name": "阿甲", "on_screen": True,
                        "support": {"id": "载具一号"}},
                       {"name": "阿乙", "on_screen": False}],
                "lf": [{"name": "阿甲", "on_screen": True}],
                "kfs": [],
            },
            char_layout=[{"name": "阿甲"}, {"name": "阿乙"}],
        )],
        "scene_objects": {"载具二号": {"category": "船"}},
    }
    before = copy.deepcopy(script)
    issues = _collect(script)
    assert before == script, "后置检查必须是只读检测（不得改写任何字段）"
    hit_codes = {issue.code for issue in issues} & set(S1_CODES)
    assert {"audio_cue_narration_mismatch", "ff_lf_near_duplicate",
            "speech_duration_over_shot_duration",
            "offscreen_character_name_leak", "support_id_unregistered",
            "scene_object_size_missing"} <= hit_codes, hit_codes


# ---------------------------------------------------------------------------
# 组合反例：一份各项都自洽的最小脚本 → 5 项检查全静默（证明不是「见谁都报」）
# ---------------------------------------------------------------------------
def test_s1_checks_are_silent_on_consistent_minimal_script():
    script = {
        "characters": CHARACTERS,
        "shots": [_shot(
            duration_sec=12.0,
            audio_cue="人声=阿甲，语速平缓；音效=水声；背景音乐=古琴",
            narration_segment="阿甲道：船到岸了，把东西收好再走。",
            ff_desc="阿甲立在船头，双手扶着栏杆，望向远处的水面",
            lf_desc="阿甲俯身拾起船板上的包袱，转身走向船尾",
            motion_desc="前4秒：阿甲立在船头远望；4-8秒：俯身拾包袱走向船尾",
            prompt="近景，阿甲立在船头，衣角被风吹动",
            frame_layouts={"ff": [{"name": "阿甲", "on_screen": True}],
                           "lf": [{"name": "阿甲", "on_screen": True}],
                           "kfs": []},
            char_layout=[{"name": "阿甲"}],
        )],
        "scene_objects": {"载具二号": {"category": "船", "length_m": 4.5,
                                       "width_m": 1.3}},
    }
    assert _s1_issues(_collect(script)) == []


# ---------------------------------------------------------------------------
# WP3（2026-12-10）：`motion_desc` 时间标签非法（倒置/零长度/负值/不可解析）
#
# 判据单源 `shared.motion_segments.head_label()`，生产路径此前零消费：倒置被写入侧
# 静默交换、零长度/负值/残片被 `parse_segments()` 静默丢弃。本项**只报不改**。
# ---------------------------------------------------------------------------
_MOTION_VALID = "前2秒：阿甲立在船头远望；2-5秒：俯身拾起包袱走向船尾"


def _motion_label_issues(motion_desc, *, duration_sec=12.0):
    script = {"characters": CHARACTERS,
              "shots": [_shot(motion_desc=motion_desc, duration_sec=duration_sec)]}
    return _by_code(_collect(script), "motion_time_label_invalid")


def test_wp3_reversed_motion_label_is_reported():
    """正例：`4-2秒` 倒置（写入侧会静默交换）→ visual_risk，指点 motion_desc."""
    issues = _motion_label_issues("4-2秒：阿甲转身走出门外")
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "visual_risk" and is_blocking(issue)
    assert issue.repairable is True
    assert issue.shot_id == 1 and issue.field_path == "motion_desc"
    assert issue.repair_targets == [{"shot_id": "1", "field_path": "motion_desc"}]
    assert "倒置" in issue.message


def test_wp3_zero_length_and_unparseable_labels_are_reported():
    """正例：`2-2秒` / `前0秒` 零长度、`2秒：` 残片 → 各报一条（被静默丢弃的段可观测）."""
    assert len(_motion_label_issues("2-2秒：阿甲停步；前0秒：阿甲回头")) == 2
    assert len(_motion_label_issues("2秒：阿甲抬起右手")) == 1
    assert "残片" in _motion_label_issues("2秒：阿甲抬起右手")[0].message


def test_wp3_valid_sequential_labels_have_no_finding():
    """反例：合法顺序时段（前N秒 / N-M秒）→ 不报."""
    assert _motion_label_issues(_MOTION_VALID) == []


def test_wp3_out_of_range_label_is_not_double_reported():
    """反例：整段越出镜长由 `action_time_out_of_range` 负责，本判据不重复报."""
    assert _motion_label_issues("9-12秒：阿甲退到门外", duration_sec=4.0) == []

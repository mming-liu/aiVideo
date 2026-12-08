# -*- coding: utf-8 -*-
"""Commit 5（E1–E4）：生成/审计/修复三面的**文本契约**守卫.

## 为什么要专门锁文本

这四处修复的共同点是「代码判据已就位，但模型收不到要求」：

- **E1** `dynamic_features` 在三处提示里被定义成三种东西（服饰 / 性格习惯 / 单镜动作）。
  它是**拼进全章每个镜头**的角色前缀，定义一歪，整章每个镜头都长成同一个动作，
  且 `validation.py` 的服装锚点校验会拿动作词当衣着 token。
- **E2** 正式成稿面缺少四条反面铁律（离场必删、在画必留、跨场所禁合并、动静分级运镜），
  于是 D1–D5 那些**代码层已能检出**的问题，在生成侧仍然源源不断地被写出来——
  靠事后审计兜底等于每章多烧几轮。
- **E3** 审计模型的严重度标尺只有一句「blocking=确定影响剧情」，已定位的硬穿帮
  被标成 `warning` 降级放行（第 1 章 7 条 advisory 就是这么漏的）。
- **E4** 声音瘦身把「不可删」和「替换词不在候选里」挤在同一句报错里，
  重试轮拿不到修正方向（第 2 章 D12 连错两次）。

`main.md` 有过一次 159 行 → 60 行的精简（见文件头注释），**精简会不会顺手把规则删掉**
是本项目真实踩过的坑；所以这里按句子锁，删一句就红。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

PROMPTS = _PROJECT_ROOT / "step01_script_gen" / "prompts"

#: E1 三处必须共用的口径短语——改文案时三处一起改，漏一处本文件就失败
DYNAMIC_CANON = "本章常服基线"


def _read(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# E1：`dynamic_features` 三处定义统一
# ---------------------------------------------------------------------------
class TestDynamicFeaturesDefinitionIsUnified:
    def test_extraction_prompt_uses_the_canonical_scope(self):
        from step01_script_gen.character_extractor import CHARACTER_EXTRACTION_PROMPT
        assert DYNAMIC_CANON in CHARACTER_EXTRACTION_PROMPT
        # 必须写明「严禁」哪四类：瞬态 / 伤口 / 手持道具 / 动作
        assert "严禁写入单镜瞬态" in CHARACTER_EXTRACTION_PROMPT
        for banned in ("伤口", "手持道具", "动作"):
            assert banned in CHARACTER_EXTRACTION_PROMPT.split("dynamic_features 只写")[1][:400]

    def test_main_template_no_longer_calls_it_personality(self):
        text = _read("main.md")
        line = next((ln for ln in text.splitlines()
                     if '"dynamic_features"' in ln and ln.strip().startswith('"dynamic')), "")
        assert line, "main.md 的角色骨架里找不到 dynamic_features"
        assert DYNAMIC_CANON in line
        assert "性格" not in line and "动作习惯" not in line, (
            "main.md 仍把 dynamic_features 定义成性格/动作习惯——它会污染全章前缀"
            "与服装锚点校验：%r" % line)

    def test_doubao_examples_stop_teaching_actions_as_dynamic_features(self):
        """示例里的 `dynamic_features` 值必须是常服/发饰，不能是单镜动作。

        只扫 `"dynamic_features": "…"` 的取值——镜头 `prompt` 里出现动作词是合法的。
        """
        text = _read("doubao_system.md")
        values = re.findall(r'"dynamic_features"\s*:\s*"([^"]*)"', text)
        assert values, "doubao_system.md 的角色示例里找不到 dynamic_features"
        action_like = [v for v in values if any(w in v for w in ("质问", "怒喝", "一击", "被刺"))]
        assert action_like == [], (
            f"doubao_system.md 的示例仍在用单镜动作当 dynamic_features：{action_like}")
        for v in values:
            assert "服" in v or "衣" in v or "冠" in v or "簪" in v, (
                f"dynamic_features 示例值应写常服/发饰：{v!r}")

    def test_semantic_entity_doc_marks_it_cross_shot_stable(self):
        """判定层的字段说明也不能说它「随镜次变」——否则维护者会再往里塞瞬态."""
        from step01_script_gen.prompt_semantic import entities
        doc = entities.Character.__doc__ or ""
        assert "跨镜不变" in doc


# ---------------------------------------------------------------------------
# E2：正式成稿面补齐四条反面铁律
# ---------------------------------------------------------------------------
class TestMainTemplateCarriesTheFourHardRules:
    """四条铁律按句子锁：`main.md` 精简时删掉任一句都会红."""

    def test_off_screen_characters_are_marked_offscreen_in_lf(self):
        text = _read("main.md")
        assert "离场必标" in text
        # 命中判据必须点名「没入水中 / 走出画面」这类肯定离场句
        for phrase in ("没入水中", "走出画面"):
            assert phrase in text
        # 2026-12-05 口径收口：保留条目 + on_screen:false，**不再**给「移除条目」
        # 分支（删除会让 static_subject_frame_gap 判尾帧蒸发，整轮回滚）。
        assert "保留条目并置 `on_screen: false`" in text
        assert "不要删除条目" in text

    def test_static_subject_and_corpse_stay_in_ff_and_lf(self):
        text = _read("main.md")
        assert "在画必留" in text
        assert "尸体" in text
        assert "`frame_layouts.ff` 与 `frame_layouts.lf` 里**必须全程有条目**" in text

    def test_different_physical_places_must_not_share_a_location(self):
        """2026-12-05（S06 + 49c1f4a）：`scene` 按物理大区域归并，`location` 保持
        具体位置；互不相通场所禁止共用同一个 `location`。平台 ≤3 场景上限已退役，
        Prompt 面不再出现「为压上限精简剧情」的取舍。"""
        text = _read("main.md")
        # 判据要可操作：需要走动/骑马才算两个「具体位置」
        assert "需要「走/骑马/乘车」才能到达" in text
        assert "`scene` 写**物理大区域**" in text
        assert "`location` 写**具体位置**" in text
        # 互不相通的是 `location`，`scene` 按大区域归并
        assert "严禁把它们共用同一个 `location`" in text
        assert "按大区域归并 `scene`" in text
        assert "原文确有多少个互不相通的大区域就写多少个" in text
        # 红果平台专属上限措辞已退役
        assert "红果" not in text
        for place in ("水湾", "长街"):
            assert place in text

    def test_scene_location_derivation_is_not_read_as_a_hint_to_differ(self):
        text = _read("main.md")
        assert "不是要求你「让两者不同」" in text
        assert "互不相通的两个场所绝不可共用同一个 `location` 值" in text

    def test_camera_movement_is_graded_by_motion_intensity(self):
        text = _read("main.md")
        assert "动静分级运镜基线" in text
        # 静景可用固定机位；动作戏必须给运动镜头
        assert "固定机位" in text
        for move in ("推", "拉", "跟", "环绕"):
            assert move in text
        assert "禁止用固定机位拍动作戏" in text

    def test_stage1_three_high_frequency_hard_redlines_present(self):
        text = _read("main.md")
        assert "offscreen_character_name_leak" in text
        assert "multi_person_staging" in text
        assert "weapon_holder" in text


# ---------------------------------------------------------------------------
# E3：审计严重度标尺——四类硬穿帮必须 blocking
# ---------------------------------------------------------------------------
class TestAuditSeverityScaleIsTightened:
    @staticmethod
    def _rules() -> str:
        from step01_script_gen.audit import render_audit_rules
        return render_audit_rules(hook_present=True)

    def test_four_hard_categories_are_named_as_blocking(self):
        rules = self._rules()
        head = "必须判 `blocking` 的四类硬穿帮"
        assert head in rules
        tail = rules.split(head, 1)[1]
        for item in ("强地标与 `location` 互斥",
                     "主体/尸体在首尾帧消失",
                     "同帧单件唯一道具双人同时持有",
                     "明确致死角色后续误按存活处理"):
            assert item in tail, f"审计标尺缺少「{item}」（会被标成 warning 放行）"

    def test_rule_explicitly_forbids_downgrading(self):
        rules = self._rules()
        assert "不许降级成 warning" in rules
        assert "已经错了" in rules and "可能错" in rules

    def test_warning_scope_is_still_defined(self):
        """收紧 blocking 不等于把一切都升 blocking——warning 的边界必须还在."""
        rules = self._rules()
        assert "判 warning 的正确场景" in rules
        assert "色调跳变" in rules


# ---------------------------------------------------------------------------
# E4：声音瘦身——禁删项显性标注 + 两类精确报错
# ---------------------------------------------------------------------------
def _undeletable_ctx():
    """最小可判 ctx：一条被事实引用的声音（`deletable=False`，只能换短不能删）."""
    answer = {"events": [{"beats": [{"voice_text": "甲乙", "speaker": "角色甲"}]}]}
    rows = [{
        "id": "V9", "kind": "dialogue", "speaker": "角色甲", "text": "甲乙", "han": 2,
        "sec": 1.0, "single_sec": 1.0, "claims": ["某事实被这句话承载"],
        "replacements": ["丙丁"], "deletable": False, "editable": True,
        "event": 0, "beat": 0,
    }]
    ctx = {"rows": rows, "seconds": 10.0, "goal": 8.0}
    return answer, ctx


class TestVoiceSlimmingFeedbackIsPrecise:
    def test_row_view_marks_undeletable_entries_explicitly(self):
        from step01_script_gen import lightweight_voice_repair as vr
        _, ctx = _undeletable_ctx()
        view = vr._row_view(ctx["rows"][0])
        assert view["deletable"] is False
        policy = view.get("policy", "")
        assert "禁删项" in policy and "replacements" in policy
        assert "禁止用空串删除" in policy

    def test_deletable_row_gets_no_policy_noise(self):
        from step01_script_gen import lightweight_voice_repair as vr
        _, ctx = _undeletable_ctx()
        ctx["rows"][0]["deletable"] = True
        assert "policy" not in vr._row_view(ctx["rows"][0])

    def test_deleting_undeletable_row_says_why(self):
        from step01_script_gen import lightweight_voice_repair as vr
        answer, ctx = _undeletable_ctx()
        with pytest.raises(ValueError, match=r"V9 不可删除（deletable=false）"):
            vr.apply(answer, ctx, {"edits": [{"id": "V9", "text": ""}]})

    def test_replacement_outside_candidates_says_why(self):
        from step01_script_gen import lightweight_voice_repair as vr
        answer, ctx = _undeletable_ctx()
        with pytest.raises(ValueError, match=r"V9 替换文本不在 replacements 候选列表内"):
            vr.apply(answer, ctx, {"edits": [{"id": "V9", "text": "戊己"}]})

    def test_prompt_states_the_forbidden_delete_policy(self):
        from step01_script_gen import lightweight_voice_repair as vr
        _, ctx = _undeletable_ctx()
        prompt = vr.prompt(ctx)
        assert "deletable=false 是禁删项" in prompt
        assert "空串删除会被直接拒收" in prompt

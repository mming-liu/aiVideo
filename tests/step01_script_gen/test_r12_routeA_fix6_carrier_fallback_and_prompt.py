"""R12-RouteA-Fix6: carrier_repair rejection anchor preservation & trailing-punct prompt parity."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import plan_carrier_repair as pcr


_SENT_1 = "可是却从不见他张罗着回乡娶亲，甚至对应天府老家有些什么亲人都讳莫如深。"
_SENT_2_HEAD = "除了打理自家生意之外，这位公子便与三五知交到处浪荡，游戏风尘，逛青楼、"
_SENT_2_TAIL = "一年功夫下来就博了个寻花问柳的坏名声。"
_SENT_2_FULL = _SENT_2_HEAD + _SENT_2_TAIL
_OPENING = "他在城里置办了宅院和商号，很快就站稳了脚跟。"
_DIALOGUE = "我这就回房歇息。"
_DIALOGUE_SOURCE = f"杨旭说道：“{_DIALOGUE}”"
_NOVEL = f"{_OPENING}{_SENT_1}{_SENT_2_FULL}{_DIALOGUE_SOURCE}"


def _run6_isomorphic_outline() -> dict:
    """Committed frozen fixture isomorphic to Run 6 R3 (only 1 carrier_fact_voice_truncated)."""
    return {
        "characters": ["杨旭"],
        "emotional_arc": "表面风光暗藏风评崩坏",
        "climax": "流言四起",
        "end_hook": "名声传开",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {
                "summary": "杨旭在城里站稳脚跟却不回乡成亲且在外风流",
                "beats": [
                    {
                        "text": "宅院与商号外景，旁白交代杨旭站稳脚跟",
                        "purpose": "交代立足背景",
                        "source": _OPENING,
                        "voice_kind": "narration",
                        "voice_text": _OPENING,
                        "speaker": "",
                        "voice_delivery": "narration",
                    },
                    {
                        "text": "酒楼灯火下杨旭与人推杯换盏，旁白交代其坏名声",
                        "purpose": "交代坏名声",
                        "source": _SENT_2_TAIL,
                        "voice_kind": "narration",
                        "voice_text": _SENT_2_TAIL,
                        "speaker": "",
                        "voice_delivery": "narration",
                    },
                    {
                        "text": "杨旭饭后起身告辞",
                        "purpose": "收束场景",
                        "source": _DIALOGUE_SOURCE,
                        "voice_kind": "dialogue",
                        "voice_text": _DIALOGUE,
                        "speaker": "杨旭",
                        "voice_delivery": "spoken",
                    },
                ],
            }
        ],
        "facts": [
            {
                "claim": "杨旭迟迟不回乡成亲，在外风流，博得寻花问柳的坏名声。",
                "evidence": f"{_SENT_1}{_SENT_2_FULL}",
                "event": 1,
                "beat": 2,
                "carrier": "voice",
            }
        ],
    }


def _run6_r4_comma_patch() -> dict:
    """Isomorphic to Run 6 R4: splits comma-ending prefix into a separate beat."""
    return {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 2,
                "carriers": [{"event": 1, "beat": 2}],
            }
        ],
        "beat_voice_edits": [
            {
                "event": 1,
                "beat": 2,
                "voice_kind": "narration",
                "speaker": "",
                "voice_text": _SENT_1,
                "voice_delivery": "narration",
                "text": "旁白补述杨旭迟迟不回乡娶亲",
                "purpose": "补足不回乡成亲",
                "source": _SENT_1,
                "position": "before",
            },
            {
                "event": 1,
                "beat": 2,
                "voice_kind": "narration",
                "speaker": "",
                "voice_text": _SENT_2_HEAD,
                "voice_delivery": "narration",
                "text": "旁白补述杨旭在外浪荡风流",
                "purpose": "补足在外风流",
                "source": _SENT_2_HEAD,
                "position": "middle",
            },
        ],
        "unfixable": [],
    }


def _valid_counterfactual_patch() -> dict:
    """Minimal valid counterfactual: before sentence + in-place full-sentence expansion."""
    return {
        "fact_edits": [
            {
                "fact_index": 1,
                "carrier": "voice",
                "event": 1,
                "beat": 2,
                "carriers": [{"event": 1, "beat": 2}],
            }
        ],
        "beat_voice_edits": [
            {
                "event": 1,
                "beat": 2,
                "voice_kind": "narration",
                "speaker": "",
                "voice_text": _SENT_1,
                "voice_delivery": "narration",
                "text": "旁白补述杨旭迟迟不回乡娶亲",
                "purpose": "补足不回乡成亲",
                "source": _SENT_1,
                "position": "before",
            },
            {
                "event": 1,
                "beat": 2,
                "voice_kind": "narration",
                "speaker": "",
                "voice_text": _SENT_2_FULL,
                "voice_delivery": "narration",
                "text": "旁白补述杨旭在外浪荡风流并博得坏名声",
                "purpose": "补足在外风流与坏名声",
                "source": _SENT_2_FULL,
                "position": "after",
            },
        ],
        "unfixable": [],
    }


def _valid_full_outline() -> dict:
    ans = copy.deepcopy(_run6_isomorphic_outline())
    dialogue_beat = copy.deepcopy(ans["events"][0]["beats"][-1])
    ans["events"][0]["beats"] = [
        ans["events"][0]["beats"][0],
        {
            "text": "旁白补述杨旭迟迟不回乡娶亲",
            "purpose": "补足不回乡成亲",
            "source": _SENT_1,
            "voice_kind": "narration",
            "voice_text": _SENT_1,
            "speaker": "",
            "voice_delivery": "narration",
        },
        {
            "text": "旁白补述杨旭在外浪荡风流并博得坏名声",
            "purpose": "补足在外风流与坏名声",
            "source": _SENT_2_FULL,
            "voice_kind": "narration",
            "voice_text": _SENT_2_FULL,
            "speaker": "",
            "voice_delivery": "narration",
        },
        dialogue_beat,
    ]
    ans["facts"][0]["beat"] = 2
    ans["facts"][0]["carriers"] = [{"event": 1, "beat": 2}, {"event": 1, "beat": 3}]
    return ans


def _run_scripted(monkeypatch, responses: list[dict], *, max_attempts: int = 3):
    from step01_script_gen import outline

    rounds: list[dict] = []
    prompts: list[str] = []
    schemas: list[str] = []

    class _Replay:
        def generate(self, req):
            prompts.append(str(getattr(req, "user_prompt", "") or ""))
            schemas.append(str((req.json_schema or {}).get("name") or ""))
            payload = responses[len(schemas) - 1]
            return SimpleNamespace(
                success=True,
                text=json.dumps(payload, ensure_ascii=False),
                call_id=f"fix6-offline-{len(schemas)}",
                error="",
            )

    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", max_attempts)
    res = lp.generate_lightweight_outline_result(
        _NOVEL, service=_Replay(), budget_max=170.0,
    )
    return res, prompts, schemas, rounds


def test_bucket1_raw_comma_patch_rejected_and_preserves_original_anchor_and_baseline_problem(monkeypatch):
    """Raw Run 6 R3->R4 pattern: R4 stays rejected, R5 keeps R3 anchor + both problems."""
    outline_r1 = _run6_isomorphic_outline()
    res, prompts, schemas, rounds = _run_scripted(
        monkeypatch, [outline_r1, _run6_r4_comma_patch(), {}], max_attempts=3,
    )
    assert not res["executable"]
    assert schemas == ["lightweight_outline", "plan_carrier_repair", "lightweight_outline"]
    assert rounds[0]["next_action"] == lp.ACTION_CARRIER_REPAIR
    assert rounds[1]["next_action"] == lp.ACTION_REGENERATE
    assert {str(p.get("code") or "") for p in (rounds[1].get("problems_out") or [])} == {
        "lightweight_voice_truncated",
    }
    # R3 must keep R1's clean outline as anchor instead of falling back to a bare unanchored regen.
    r3_prompt = prompts[2]
    assert "## 上一版大纲 JSON" in r3_prompt
    assert _SENT_2_TAIL in r3_prompt
    # Rejected comma-ending beat must NOT leak into the anchored outline JSON.
    anchor_json = r3_prompt.split("## 上一版大纲 JSON\n", 1)[1]
    anchor_obj, _end = json.JSONDecoder().raw_decode(anchor_json)
    anchor_beats = [
        beat for event in anchor_obj.get("events") or []
        for beat in event.get("beats") or []
    ]
    assert all(
        _SENT_2_HEAD not in str(beat.get("voice_text") or "")
        and _SENT_2_HEAD not in str(beat.get("source") or "")
        for beat in anchor_beats
    )
    assert any(str(beat.get("voice_text") or "") == _SENT_2_TAIL for beat in anchor_beats)
    # R3 feedback must carry BOTH the original baseline issue and the R2 rejection reason.
    assert "从原文证据的半句处起头" in r3_prompt
    assert "以「、」结尾" in r3_prompt


def test_bucket2_carrier_repair_prompt_forbids_trailing_clause_punct_and_allows_inplace_expand():
    """Policy prompt explicitly states sentence-ending requirement and in-place full-sentence expansion."""
    outline_r1 = _run6_isomorphic_outline()
    problems = [
        {
            "code": "carrier_fact_voice_truncated",
            "path": "narration_lines[1]",
            "reason": "台词/旁白未能覆盖事实主张关键信息",
            "required_fact_index": 1,
        }
    ]
    diag = pcr.classify_carrier_problems(outline_r1, problems)
    assert diag["eligible"] is True
    prompt = pcr.build_carrier_repair_prompt(
        outline_r1, _NOVEL, diag, problems, budget_max=170.0,
    )
    assert "完整句末标点结束" in prompt
    assert "不可停在逗号、顿号、分号或冒号处" in prompt
    assert "就地扩展为包含原后半段的完整单句" in prompt


def test_bucket3a_counterfactual_inplace_expand_converges_and_passes_v2_prepare_episodes(monkeypatch):
    """Minimal valid counterfactual patch on carrier_repair converges and passes V2 episode split."""
    from step01_v2.episodes import prepare_episodes

    res, _prompts, schemas, rounds = _run_scripted(
        monkeypatch, [_run6_isomorphic_outline(), _valid_counterfactual_patch()], max_attempts=3,
    )
    assert res["executable"] is True
    assert schemas == ["lightweight_outline", "plan_carrier_repair"]
    assert rounds[-1]["next_action"] == "accept"
    schedule, _plans = prepare_episodes(
        res["plan"], _NOVEL, {"book": "测试", "part": "P1", "chapter_index": 1}, None,
    )
    assert schedule["episode_count"] >= 1
    assert not schedule["over_max_count_cap"]


def test_bucket3b_rejected_carrier_repair_recovers_on_anchored_next_round(monkeypatch):
    """After R2 carrier_repair fails, R3 uses the preserved R1 anchor and converges."""
    res, prompts, schemas, rounds = _run_scripted(
        monkeypatch,
        [_run6_isomorphic_outline(), _run6_r4_comma_patch(), _valid_full_outline()],
        max_attempts=3,
    )
    assert res["executable"] is True
    assert schemas == ["lightweight_outline", "plan_carrier_repair", "lightweight_outline"]
    assert "## 上一版大纲 JSON" in prompts[2]
    assert rounds[-1]["next_action"] == "accept"


def test_bucket4_exact_repeat_guard_still_clears_anchor_after_carrier_rejection(monkeypatch):
    """Degenerate repeat after carrier rejection still triggers unanchor guard (_prev_doc=None)."""
    bad_truncated_outline = copy.deepcopy(_run6_isomorphic_outline())
    bad_truncated_outline["events"][0]["beats"][0]["voice_text"] = "他在城里置办了宅院和商号，"
    bad_truncated_outline["events"][0]["beats"][0]["source"] = "他在城里置办了宅院和商号，"

    res, prompts, schemas, rounds = _run_scripted(
        monkeypatch,
        [
            bad_truncated_outline,           # R1: lightweight_voice_truncated -> regen (sets _prev_regen_sig)
            _run6_isomorphic_outline(),      # R2: carrier_fact_voice_truncated -> carrier_repair
            _run6_r4_comma_patch(),          # R3: lightweight_voice_truncated -> exact repeat with R1!
            {},                              # R4: must unanchor (_prev_doc=None)
        ],
        max_attempts=4,
    )
    assert not res["executable"]
    assert schemas == [
        "lightweight_outline",
        "lightweight_outline",
        "plan_carrier_repair",
        "lightweight_outline",
    ]
    assert rounds[2]["next_action"] == lp.ACTION_REGENERATE
    assert "## 上一版大纲 JSON" not in prompts[3]

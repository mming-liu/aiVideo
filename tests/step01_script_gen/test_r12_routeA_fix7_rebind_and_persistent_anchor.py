"""R12-RouteA-Fix7: 0-LLM missing_claim_terms rebind & identity-scoped persistent unanchor."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

from step01_script_gen import lightweight_plan as lp


_S1 = "四年前杨家老主人杨炳坤病逝的时候，把兴步维艰的的家当一股脑儿交到了他年仅十六岁的独生子杨旭手中。"
_S2 = "财富像滚雪团一般暴增，如今已跻身青州十大豪门之列了。"
_DIALOGUE = "我这就回房歇息。"
_DIALOGUE_SRC = f"杨旭说道：“{_DIALOGUE}”"
_UNRELATED = "老农牵牛从田埂走过，回头望了一眼便低头赶路。"
_NOVEL = f"{_S1}{_S2}{_UNRELATED}{_DIALOGUE_SRC}"


def _run7_r6_isomorphic_outline(*, include_s2_beat: bool = True) -> dict:
    """Committed frozen fixture isomorphic to Run 7 R6 (F1 misses S2 terms while S2 is in next beat)."""
    beats = [
        {
            "text": "少年杨旭接过账册与钥匙",
            "purpose": "交代十六岁接手家业",
            "source": _S1,
            "voice_kind": "narration",
            "voice_text": _S1,
            "speaker": "",
            "voice_delivery": "narration",
        },
    ]
    if include_s2_beat:
        beats.append(
            {
                "text": "杨旭站在新置店铺与马场前",
                "purpose": "交代暴富跻身青州十大豪门",
                "source": _S2,
                "voice_kind": "narration",
                "voice_text": _S2,
                "speaker": "",
                "voice_delivery": "narration",
            }
        )
    else:
        beats.append(
            {
                "text": "老农牵牛从田埂走过",
                "purpose": "交代环境",
                "source": _UNRELATED,
                "voice_kind": "narration",
                "voice_text": _UNRELATED,
                "speaker": "",
                "voice_delivery": "narration",
            }
        )
    beats.append(
        {
            "text": "杨旭起身回房",
            "purpose": "收束场景",
            "source": _DIALOGUE_SRC,
            "voice_kind": "dialogue",
            "voice_text": _DIALOGUE,
            "speaker": "杨旭",
            "voice_delivery": "spoken",
        }
    )
    return {
        "characters": ["杨旭"],
        "emotional_arc": "家业迅速壮大",
        "climax": "跻身豪门",
        "end_hook": "名声传开",
        "omittable": [],
        "fatal_victims": [],
        "events": [{"summary": "杨旭接手家业并迅速暴富跻身青州十大豪门", "beats": beats}],
        "facts": [
            {
                "claim": "杨旭十六岁接手杨家产业，数年间暴富跻身青州十大豪门。",
                "evidence": _S1,
                "event": 1,
                "beat": 1,
                "carrier": "voice",
            }
        ],
    }


def _run_scripted(monkeypatch, responses: list[dict], *, max_attempts: int = 3):
    from step01_script_gen import outline

    rounds: list[dict] = []
    prompts: list[str] = []

    class _Replay:
        def generate(self, req):
            prompts.append(str(getattr(req, "user_prompt", "") or ""))
            payload = responses[len(prompts) - 1]
            return SimpleNamespace(
                success=True,
                text=json.dumps(payload, ensure_ascii=False),
                call_id=f"fix7-offline-{len(prompts)}",
                error="",
            )

    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", max_attempts)
    res = lp.generate_lightweight_outline_result(
        _NOVEL, service=_Replay(), budget_max=170.0,
    )
    return res, prompts, rounds


def test_wp1_run7_r6_isomorphic_missing_claim_terms_rebinds_in_0_llm_and_passes_v2(monkeypatch):
    """Run 7 R6 isomorphic: same-event B2 covers missing_claim_terms -> 0-LLM rebind accepts in 1 call."""
    from step01_v2.episodes import prepare_episodes

    res, prompts, rounds = _run_scripted(
        monkeypatch, [_run7_r6_isomorphic_outline(include_s2_beat=True)], max_attempts=3,
    )
    assert res["executable"] is True
    assert len(prompts) == 1
    assert rounds[-1]["next_action"] == "accept"
    schedule, _plans = prepare_episodes(
        res["plan"], _NOVEL, {"book": "测试", "part": "P1", "chapter_index": 1}, None,
    )
    assert schedule["episode_count"] >= 1
    assert not schedule["over_max_count_cap"]


def test_wp1_unrelated_same_event_beat_not_bound_and_still_rejected(monkeypatch):
    """Anti-false-convergence: unrelated same-event beat must not be bound or bypass truncation check."""
    res, _prompts, rounds = _run_scripted(
        monkeypatch,
        [_run7_r6_isomorphic_outline(include_s2_beat=False), {}],
        max_attempts=1,
    )
    assert res["executable"] is False
    codes = {str(p.get("code") or "") for p in (rounds[0].get("problems_out") or [])}
    assert "carrier_fact_voice_truncated" in codes


def _run_stubbed_unanchor_sequence(monkeypatch, round_specs: list[tuple[list[dict], dict | None]]):
    """Drive generate_lightweight_outline_result with deterministic per-round problem/voice_ctx stubs."""
    from step01_script_gen import lightweight_voice_repair as vr
    from step01_script_gen import outline

    prompts: list[str] = []
    idx = {"n": 0}

    def _make_outline(n: int) -> dict:
        ans = copy.deepcopy(_run7_r6_isomorphic_outline(include_s2_beat=True))
        ans["events"][0]["beats"][0]["voice_text"] = f"第{n}轮文本。"
        ans["events"][0]["beats"][0]["source"] = f"第{n}轮文本。"
        return ans

    class _Replay:
        def generate(self, req):
            prompts.append(str(getattr(req, "user_prompt", "") or ""))
            idx["n"] += 1
            return SimpleNamespace(
                success=True,
                text=json.dumps(_make_outline(idx["n"]), ensure_ascii=False),
                call_id=f"fix7-anchor-{idx['n']}",
                error="",
            )

    def _fake_compile(_data, _novel, **_kw):
        probs, _vctx = round_specs[idx["n"] - 1]
        return None, list(probs), []

    def _fake_prepare(*_a, **_kw):
        _probs, vctx = round_specs[idx["n"] - 1]
        return copy.deepcopy(vctx)

    monkeypatch.setattr(outline, "round_archive_writer", lambda: (lambda *_a, **_kw: None))
    monkeypatch.setattr(lp, "_compile_plan_answer", _fake_compile)
    monkeypatch.setattr(vr, "prepare", _fake_prepare)
    monkeypatch.setattr(vr, "row_unrepresentable", lambda r: float(r.get("sec") or 0) > 15.0)
    monkeypatch.setattr(lp, "_decide_retry_action", lambda *_a, **_kw: lp.ACTION_REGENERATE)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", len(round_specs))

    lp.generate_lightweight_outline_result(_NOVEL, service=_Replay(), budget_max=680.0)
    return prompts


def test_wp2a_different_unrepresentable_line_under_ceiling_keeps_anchor(monkeypatch):
    """Run 7 R2->R3 pattern: fixing line A and hitting a new line B under ceiling keeps R2 anchor."""
    vctx_a = {
        "seconds": 140.0, "ceiling": 680.0, "scope": "targeted", "ids": ["D1"], "blocked": [],
        "rows": [{"id": "D1", "sec": 22.6, "editable": False, "replacements": []}],
    }
    vctx_b = {
        "seconds": 101.6, "ceiling": 680.0, "scope": "targeted", "ids": ["N2"], "blocked": [],
        "rows": [{"id": "N2", "sec": 15.5, "editable": False, "replacements": []}],
    }
    prompts = _run_stubbed_unanchor_sequence(
        monkeypatch,
        [
            (
                [
                    {"code": "budget_unrepresentable", "path": "dialogue_lines[0]", "limits": {"source_text": "超长台词A"}},
                    {"code": "lightweight_voice_budget", "path": "events", "reason": "单条超限"},
                    {"code": "carrier_fact_voice_truncated", "path": "narration_lines[0]", "reason": "缺词"},
                ],
                vctx_a,
            ),
            (
                [
                    {"code": "budget_unrepresentable", "path": "narration_lines[1]", "limits": {"source_text": "新超长旁白B"}},
                    {"code": "lightweight_voice_budget", "path": "events", "reason": "单条超限"},
                ],
                vctx_b,
            ),
            ([], None),
        ],
    )
    assert "## 上一版大纲 JSON" in prompts[1]
    assert "## 上一版大纲 JSON" in prompts[2]


def test_wp2a_same_unrepresentable_line_repeats_clears_anchor(monkeypatch):
    """Safety guard: repeating the exact same unrepresentable line still unanchors even when _exact_repeat=False."""
    vctx_same = {
        "seconds": 120.0, "ceiling": 680.0, "scope": "targeted", "ids": ["N2"], "blocked": [],
        "rows": [{"id": "N2", "sec": 15.5, "editable": False, "replacements": []}],
    }
    prompts = _run_stubbed_unanchor_sequence(
        monkeypatch,
        [
            (
                [
                    {"code": "budget_unrepresentable", "path": "narration_lines[1]", "limits": {"source_text": "反复卡死的长句X"}},
                    {"code": "lightweight_voice_budget", "path": "events", "reason": "单条超限"},
                    {"code": "carrier_fact_voice_truncated", "path": "narration_lines[0]", "reason": "缺词"},
                ],
                vctx_same,
            ),
            (
                [
                    {"code": "budget_unrepresentable", "path": "narration_lines[1]", "limits": {"source_text": "反复卡死的长句X"}},
                    {"code": "lightweight_voice_budget", "path": "events", "reason": "单条超限"},
                ],
                vctx_same,
            ),
            ([], None),
        ],
    )
    assert "## 上一版大纲 JSON" in prompts[1]
    assert "## 上一版大纲 JSON" not in prompts[2]


def test_wp2b_local_menu_infeasible_under_ceiling_keeps_anchor(monkeypatch):
    """Run 7 R4 pattern: single unrepresentable line + menu_infeasible under ceiling must NOT wipe anchor."""
    vctx_menu_infeasible = {
        "seconds": 135.87,
        "ceiling": 680.0,
        "scope": "targeted",
        "ids": ["N3"],
        "blocked": [{"id": "*", "code": "menu_infeasible", "reason": "现有声音菜单无法同时满足时长和已覆盖的事实"}],
        "rows": [{"id": "N3", "sec": 15.5, "editable": False, "replacements": []}],
    }
    prompts = _run_stubbed_unanchor_sequence(
        monkeypatch,
        [
            (
                [
                    {"code": "budget_unrepresentable", "path": "narration_lines[2]", "limits": {"source_text": "局部超限旁白C"}},
                    {"code": "lightweight_voice_budget", "path": "events", "reason": "单条超限"},
                ],
                vctx_menu_infeasible,
            ),
            ([], None),
        ],
    )
    assert "## 上一版大纲 JSON" in prompts[1]

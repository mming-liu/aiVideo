"""R10.10-V-B7: preserve non-target voice beats on same-event carrier repair."""
from __future__ import annotations

import json
from pathlib import Path

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import plan_carrier_repair as pcr

_FIXTURE = Path(__file__).parent / "fixtures" / "r10_10_v_b7_b6_r2_r3_replay.json"
_B6_LEDGER = (
    Path(__file__).resolve().parents[2]
    / ".tmp/scratch/step01_v2_ch1_to_ch2_r10_10_v_b6/output/_work/runtime"
    / "锦衣夜行/part_01_杀青州/chapter_001/step01_calls.jsonl"
)


def _nontarget_voice_overwrite_fixture() -> tuple[str, dict, dict]:
    novel = "丙说：“先点亮灯火。”甲说：“请立刻把大门锁上。”乙说：“我这就去通知其他人。”"
    answer = {
        "characters": ["丙", "甲", "乙"],
        "emotional_arc": "紧张",
        "climax": "锁门",
        "end_hook": "通知众人",
        "omittable": [],
        "fatal_victims": [],
        "events": [
            {
                "summary": "点亮灯火",
                "beats": [{
                    "text": "丙点灯",
                    "purpose": "照亮大厅",
                    "source": "丙说：“先点亮灯火。”",
                    "voice_kind": "dialogue",
                    "speaker": "丙",
                    "voice_text": "先点亮灯火。",
                    "voice_delivery": "spoken",
                }],
            },
            {
                "summary": "乙回话",
                "beats": [{
                    "text": "乙应声",
                    "purpose": "回应甲",
                    "source": "乙说：“我这就去通知其他人。”",
                    "voice_kind": "dialogue",
                    "speaker": "乙",
                    "voice_text": "我这就去通知其他人。",
                    "voice_delivery": "spoken",
                }],
            },
        ],
        "facts": [
            {
                "claim": "甲要求立刻把大门锁上",
                "evidence": "甲说：“请立刻把大门锁上。”",
                "carrier": "voice",
                "event": 2,
                "beat": 1,
            },
            {
                "claim": "乙答应去通知其他人",
                "evidence": "乙说：“我这就去通知其他人。”",
                "carrier": "voice",
                "event": 2,
                "beat": 1,
            },
        ],
    }
    payload = {
        "fact_edits": [{
            "fact_index": 1,
            "carrier": "voice",
            "event": 2,
            "beat": 1,
            "carriers": [{"event": 2, "beat": 1}],
        }],
        "beat_voice_edits": [{
            "event": 2,
            "beat": 1,
            "voice_kind": "dialogue",
            "speaker": "甲",
            "voice_text": "请立刻把大门锁上。",
        }],
        "unfixable": [],
    }
    return novel, answer, payload


def test_v_b7_nontarget_voice_beat_is_preserved_before_new_subbeats():
    novel, answer, payload = _nontarget_voice_overwrite_fixture()
    before = lp.answer_problems(answer)
    assert [p.get("code") for p in before] == ["lightweight_fact_voice_uncovered"]
    diag = pcr.classify_carrier_problems(answer, before)
    assert diag["eligible"] is True

    out, errs = pcr.apply_carrier_repair(answer, payload, diag, novel_text=novel)

    assert errs == []
    assert out is not None
    assert lp.answer_problems(out) == []
    e2_beats = out["events"][1]["beats"]
    assert [b["voice_text"] for b in e2_beats] == [
        "我这就去通知其他人。",
        "请立刻把大门锁上。",
    ]
    # Non-target fact stays on the preserved original beat; target fact follows the new child.
    assert out["facts"][1]["beat"] == 1
    assert out["facts"][0]["beat"] == 2
    assert out["facts"][0]["carriers"] == [{"event": 2, "beat": 2}]


def _load_real_b6_pair() -> tuple[str, dict, dict]:
    frozen = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    novel = frozen["novel_text"]
    if _B6_LEDGER.is_file():
        rows = [
            json.loads(line)
            for line in _B6_LEDGER.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if len(rows) >= 3:
            answer = json.loads(Path(rows[1]["response_path"]).read_text(encoding="utf-8"))
            payload = json.loads(Path(rows[2]["response_path"]).read_text(encoding="utf-8"))
            return novel, answer, payload
    return novel, frozen["r2_answer"], frozen["r3_carrier_repair"]


def test_v_b7_real_b6_r2_r3_replay_reduces_uncovered_from_three_to_zero():
    novel, answer, payload = _load_real_b6_pair()
    before = lp.answer_problems(answer)
    before_codes = [p.get("code") for p in before]
    assert before_codes == ["lightweight_fact_voice_uncovered"] * 3
    diag = pcr.classify_carrier_problems(answer, before)
    assert diag["eligible"] is True

    out, errs = pcr.apply_carrier_repair(answer, payload, diag, novel_text=novel)

    assert errs == []
    assert out is not None
    after = lp.answer_problems(out)
    assert after == []
    assert not any(
        str(p.get("path") or "").startswith("facts[2]")
        for p in after
    )

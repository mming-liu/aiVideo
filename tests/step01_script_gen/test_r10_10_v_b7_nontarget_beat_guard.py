"""R10.10-V-B7: preserve non-target voice beats on same-event carrier repair."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from step01_script_gen import lightweight_plan as lp
from step01_script_gen import plan_carrier_repair as pcr

_FIXTURE = Path(__file__).parent / "fixtures" / "r10_10_v_b7_b6_r2_r3_replay.json"
_ROUNDS = _FIXTURE.with_name("r10_10_v_b8_carrier_rounds.json")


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


def test_v_b7_nontarget_voice_beat_follows_preceding_command():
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
        "请立刻把大门锁上。",
        "我这就去通知其他人。",
    ]
    assert out["facts"][1]["beat"] == 2
    assert out["facts"][0]["beat"] == 1
    assert out["facts"][0]["carriers"] == [{"event": 2, "beat": 1}]
    assert e2_beats[0]["voice_text"] in e2_beats[0]["source"]
    assert "乙应声" not in e2_beats[0]["text"]
    assert "回应甲" not in e2_beats[0]["purpose"]
    assert e2_beats[1] == answer["events"][1]["beats"][0]


def _load_real_b6_pair() -> tuple[str, dict, dict]:
    frozen = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    return frozen["novel_text"], frozen["r2_answer"], frozen["r3_carrier_repair"]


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


def _replay(monkeypatch, responses):
    from step01_script_gen import outline
    from step01_script_gen.validation_parts import duration_standard

    monkeypatch.setattr(duration_standard, "_REDGUO_DURATION_MAX", 170)
    rounds, requests = [], []
    monkeypatch.setattr(outline, "round_archive_writer", lambda: rounds.append)

    def generate(req):
        requests.append(req)
        return SimpleNamespace(success=True, text=json.dumps(responses[len(requests) - 1]))

    return SimpleNamespace(generate=generate), requests, rounds


def test_b6_reaches_author_with_narration_delivery(monkeypatch, tmp_path):
    import _text_gen
    from step01_v2 import production

    novel, answer, patch = _load_real_b6_pair()
    data = json.loads(_ROUNDS.read_text(encoding="utf-8"))
    service, requests, rounds = _replay(monkeypatch, [answer, patch, data["b6_r4"]])
    monkeypatch.setattr(_text_gen, "create_service", lambda: service)

    class AuthorReached(Exception):
        pass

    def stop(*args, **kwargs):
        raise AuthorReached

    with pytest.raises(AuthorReached):
        production.run_v2_chapter_pipeline(
            identity={"book_name": "样本", "book_index": 1, "chapter_index": 1},
            chapter_dir=tmp_path, novel_text=novel, two_stage_author=True,
            author_skeleton_fn=stop, author_details_fn=stop, max_total_calls=16,
        )
    assert len(requests) == 3
    assert rounds[-1]["next_action"] == "accept"
    voices = production.authoring_voice_index(rounds[-1]["plan_out"])
    assert {v["id"]: v["delivery"] for v in voices if v["id"] in ("N2", "N3")} == {
        "N2": "narration", "N3": "narration",
    }


def test_b7_routes_all_missing_facts_and_preserves_original_threat(monkeypatch):
    novel = _load_real_b6_pair()[0]
    responses = json.loads(_ROUNDS.read_text(encoding="utf-8"))["b7_r2_r4"]
    service, requests, rounds = _replay(monkeypatch, responses)
    monkeypatch.setattr(lp, "MAX_ATTEMPTS", 3)
    result = lp.generate_lightweight_outline_result(novel, service=service)
    assert [row["action"] for row in rounds] == ["initial", "voice_repair", "carrier_repair"]
    targets = json.loads(requests[-1].user_prompt.split("# 待修事实\n")[1].splitlines()[0])
    assert {t["fact_index"]: t["kind"] for t in targets} == {
        1: "content_missing", 2: "content_missing", 9: "content_missing",
    }
    assert not result["executable"]
    assert {p["required_fact_index"] for p in rounds[-1]["problems_out"]} == {1, 2}
    original = responses[0]["events"][5]["beats"]
    expected = [original[1], *responses[-1]["beat_voice_edits"], original[2]]
    lines = rounds[-1]["plan_out"]["dialogue_lines"]
    assert lines[lines.index(original[1]["voice_text"]):][:4] == [b["voice_text"] for b in expected]


def test_b7_supplemented_control_reaches_v2_with_all_bound_lines(monkeypatch):
    from step01_v2 import production

    novel = _load_real_b6_pair()[0]
    data = json.loads(_ROUNDS.read_text(encoding="utf-8"))
    responses = data["b7_r2_r4"]
    additions = data["synthetic_supplement"]["beat_voice_edits"]
    assert all(edit["voice_text"] in novel for edit in additions)
    responses[-1]["beat_voice_edits"].extend(additions)
    service, requests, rounds = _replay(monkeypatch, responses)
    bundle = production.prepare_frozen_plan(novel, service=service)
    assert not bundle["executability_problems"]
    assert len(requests) == 3 and rounds[-1]["next_action"] == "accept"
    for edit in additions:
        voice, = [v for v in bundle["voice_index"] if v["text"] == edit["voice_text"]]
        assert voice["delivery"] == "narration"
        assert voice["fact_refs"] == [
            i for i, fact in enumerate(responses[0]["facts"], 1)
            if (fact["event"], fact["beat"]) == (edit["event"], edit["beat"])
        ]


def test_rebinding_cannot_drop_a_previously_carried_quote():
    novel, answer, patch = _nontarget_voice_overwrite_fixture()
    answer["facts"][0]["evidence"] = novel.split("甲说")[0] + answer["facts"][0]["evidence"]
    answer["facts"][0].update(event=1, beat=1)
    diag = {"targets": [{"fact_index": 1}], "target_events": [1, 2]}
    out, errors = pcr.apply_carrier_repair(answer, patch, diag, novel_text=novel)
    assert out is None and errors[0]["code"] == "carrier_repair_fact_invalid"


@pytest.mark.parametrize("text", ["我这就去通知其他人。", "去通知其他人。"])
def test_reject_changed_speaker_on_protected_line(text):
    novel, answer, patch = _nontarget_voice_overwrite_fixture()
    patch["beat_voice_edits"].append(dict(patch["beat_voice_edits"][0], voice_text=text))
    before = deepcopy(answer)
    diag = pcr.classify_carrier_problems(answer, lp.answer_problems(answer))
    out, errors = pcr.apply_carrier_repair(answer, patch, diag, novel_text=novel)
    assert out is None and errors
    assert answer == before


def test_shared_original_can_split_only_at_sentence_boundaries():
    novel, answer, patch = _nontarget_voice_overwrite_fixture()
    old = answer["events"][1]["beats"][0]
    parts = ["我这就去通知其他人。", "马上回来。"]
    novel = novel.replace(old["voice_text"], "".join(parts))
    old.update(voice_text="".join(parts), source=novel[novel.index("乙说"):])
    answer["facts"][1]["evidence"] = old["source"]
    diag = pcr.classify_carrier_problems(answer, lp.answer_problems(answer))
    for text in parts:
        patch["beat_voice_edits"].append(dict(patch["beat_voice_edits"][0], speaker="乙", voice_text=text))
    out, errors = pcr.apply_carrier_repair(answer, patch, diag, novel_text=novel)
    assert not errors
    assert out["facts"][1]["carriers"] == [{"event": 2, "beat": 2}, {"event": 2, "beat": 3}]
    assert out["facts"][0]["carriers"] == [{"event": 2, "beat": 1}]
    patch["beat_voice_edits"][1]["voice_text"] = parts[0][:4]
    patch["beat_voice_edits"][2]["voice_text"] = parts[0][4:] + parts[1]
    out, errors = pcr.apply_carrier_repair(answer, patch, diag, novel_text=novel)
    assert out is None and errors


def test_reject_wrong_source_or_mismatched_delivery():
    novel, answer, patch = _nontarget_voice_overwrite_fixture()
    diag = pcr.classify_carrier_problems(answer, lp.answer_problems(answer))
    for changes in ({"source": "乙说：“我这就去通知其他人。”"}, {"voice_delivery": "narration"}):
        invalid = deepcopy(patch)
        invalid["beat_voice_edits"][0].update(changes)
        out, errors = pcr.apply_carrier_repair(answer, invalid, diag, novel_text=novel)
        assert out is None and errors


def test_inner_monologue_speaker_reaches_frozen_plan(monkeypatch):
    from step01_v2 import production

    novel, answer, patch = _nontarget_voice_overwrite_fixture()
    novel = novel.replace("甲说", "甲心想")
    fact = answer["facts"][0]
    fact.update(claim="甲内心希望立刻把大门锁上", evidence=fact["evidence"].replace("甲说", "甲心想"))
    edit = patch["beat_voice_edits"][0]
    edit.update(voice_kind="narration", voice_delivery="inner_monologue",
                source=fact["evidence"], position="before")
    service, _, _ = _replay(monkeypatch, [answer, patch])
    bundle = production.prepare_frozen_plan(novel, service=service)
    assert not bundle["executability_problems"]
    voice = next(v for v in bundle["voice_index"] if v["delivery"] == "inner_monologue")
    assert voice["speaker_name"] == "甲"
    voice["speaker_name"] = ""
    assert production.validate_plan_executability(bundle)

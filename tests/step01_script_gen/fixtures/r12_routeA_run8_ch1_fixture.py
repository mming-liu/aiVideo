"""Frozen isomorphic fixture reproducing R12 Run 8 Ch1 R3 false rejection.

Self-contained (zero dependency on .tmp/scratch or production output/).
Preserves the exact semantic-equivalence case from Run 8 R3:
- F1 claim: "杨旭十六岁接手杨家产业，数年间迅速发家。"
- B3/旁白1: "把兴步维艰的的家当一股脑儿交到了他年仅十六岁的独生子杨旭手中"
- B4/旁白2: "财富像滚雪团一般暴增，如今已跻身青州十大豪门之列了。"
Neighboring paragraphs inside the ±2 window contain summary 2-grams
("接手", "杨家", "迅速") that are absent from the verbatim B3/B4 narration.
"""
from __future__ import annotations

import copy

F1_CLAIM = "杨旭十六岁接手杨家产业，数年间迅速发家。"
F1_B3_TEXT = "把兴步维艰的的家当一股脑儿交到了他年仅十六岁的独生子杨旭手中"
F1_B4_TEXT = "财富像滚雪团一般暴增，如今已跻身青州十大豪门之列了。"
F1_EVIDENCE_SPANS = (F1_B3_TEXT, F1_B4_TEXT)

NOVEL_TEXT = "\n".join([
    "杨家原本是青州城里的寻常商户。",
    f"老太爷撒手人寰前，{F1_B3_TEXT}，{F1_B4_TEXT}",
    "谁也没想到，杨家产业换人接手之后竟能迅速站稳脚跟。",
])

# Unsplitable (>15s with only commas, zero sentence-end punctuation)
UNSPLITABLE_OVER_15S_SPAN = (
    "他站在青州城外冰冷的石桥边上望着远处缓缓驶来的乌篷船心里反复盘算着这笔生意究竟值不值得冒这么大的风险"
    "，毕竟一旦失手不仅杨家多年来攒下的家当会瞬间化为乌有连带城里那几位老掌柜也会立刻翻脸不认人"
)

COUNTEREXAMPLE_NOVEL_WITH_UNSPLITABLE = NOVEL_TEXT + "\n" + UNSPLITABLE_OVER_15S_SPAN

# Truncated tail of B4 (drops conclusion)
F1_B4_TRUNCATED_HEAD = "财富像滚雪团一般暴增，"

# Subject swap / negation counterexample sentences (not in NOVEL_TEXT)
F1_SWAPPED_SUBJECT_TEXT = "把兴步维艰的的家当一股脑儿交到了他年仅十六岁的独生子周某手中"
F1_NEGATED_TEXT = "并未把兴步维艰的的家当一股脑儿交到了他年仅十六岁的独生子杨旭手中"

#: Batch 2 replay: a verbatim spoken line lets the legacy (v5) plan satisfy its
#: "must select at least one dialogue line" gate while keeping F1's summary-vs-
#: verbatim gap identical to Run 8 R3.
F1_DIALOGUE_SOURCE = "账房先生在一旁低声道"
F1_DIALOGUE_TEXT = "账本都在柜里。"
F1_DEATH_TEXT = "老太爷在卧榻上咽了气。"
NOVEL_TEXT_WITH_DIALOGUE = (
    NOVEL_TEXT + "\n" + F1_DIALOGUE_SOURCE + "：“" + F1_DIALOGUE_TEXT + "”"
    + "\n" + F1_DEATH_TEXT
)


def make_legacy_plan_for_r3() -> dict:
    """Compiled plan dict reproducing Run 8 R3 (shortened evidence + B3/B4 carriers)."""
    return {
        "characters": [{"name": "杨旭"}],
        "main_events": ["杨旭继承家业并发家。"],
        "required_facts": [
            f"{F1_CLAIM}｜原文证据：“{F1_B3_TEXT}”｜承载：B1/旁白1、B2/旁白2"
        ],
        "shot_beats": [
            {"id": "B1", "event": 1, "beat": 1, "text": "老太爷将账本交到杨旭手中。", "carrier": "旁白1"},
            {"id": "B2", "event": 1, "beat": 2, "text": "杨家铺面迅速扩张。", "carrier": "旁白2"},
        ],
        "dialogue_lines": [],
        "narration_lines": [
            {"text": F1_B3_TEXT, "source": F1_B3_TEXT, "fact_refs": [1]},
            {"text": F1_B4_TEXT, "source": F1_B4_TEXT, "fact_refs": [1]},
        ],
        "end_hook": "",
        "hook_spoken": [],
        "hook_carrier": "",
        "fatal_victims": [],
    }


def make_valid_stage1() -> dict:
    """Valid Stage 1 object locking F1 claim and verbatim evidence spans."""
    return {
        "characters": ["杨旭"],
        "events": [
            {"id": "E1", "summary": "杨旭十六岁继承家业并在数年间跻身青州十大豪门。", "kind": "exposition"},
        ],
        "facts": [
            {
                "id": "F1",
                "event_id": "E1",
                "claim": F1_CLAIM,
                "carrier_mode": "voice",
                "evidence_spans": list(F1_EVIDENCE_SPANS),
            },
        ],
        "fatal_victims": [],
    }


def make_valid_stage2() -> dict:
    """Valid Stage 2 object binding F1 across two consecutive narration beats."""
    return {
        "shot_beats": [
            {
                "text": "老太爷卧榻前将账本交到年仅十六岁的杨旭手中。",
                "purpose": "交代家业交接",
                "source": F1_B3_TEXT,
                "carrier": "旁白1",
            },
            {
                "text": "商行铺面连年扩张，财富滚雪团般暴增。",
                "purpose": "交代发家结果",
                "source": F1_B4_TEXT,
                "carrier": "旁白2",
            },
        ],
        "dialogue_lines": [],
        "narration_lines": [
            {"text": F1_B3_TEXT, "source": F1_B3_TEXT},
            {"text": F1_B4_TEXT, "source": F1_B4_TEXT},
        ],
        "fact_bindings": [
            {"fact_id": "F1", "carriers": ["B1/旁白1", "B2/旁白2"]},
        ],
        "beat_fatal_victims": [],
        "end_hook": "",
        "hook_spoken": [],
    }


def make_swapped_subject_stage2() -> dict:
    """Counterexample: swaps subject 杨旭 -> 周某 in voice carrier."""
    s2 = copy.deepcopy(make_valid_stage2())
    s2["narration_lines"][0]["text"] = F1_SWAPPED_SUBJECT_TEXT
    s2["narration_lines"][0]["source"] = F1_SWAPPED_SUBJECT_TEXT
    return s2


def make_negated_stage2() -> dict:
    """Counterexample: negates the action in voice carrier."""
    s2 = copy.deepcopy(make_valid_stage2())
    s2["narration_lines"][0]["text"] = F1_NEGATED_TEXT
    s2["narration_lines"][0]["source"] = F1_NEGATED_TEXT
    return s2


def make_truncated_stage2() -> dict:
    """Counterexample: drops F1_B4_TEXT tail (conclusion lost)."""
    s2 = copy.deepcopy(make_valid_stage2())
    s2["narration_lines"][1]["text"] = F1_B4_TRUNCATED_HEAD
    s2["narration_lines"][1]["source"] = F1_B4_TRUNCATED_HEAD
    return s2


def make_tampered_evidence_stage2() -> dict:
    """Counterexample: attempts to sneak shortened facts/evidence inside Stage 2."""
    s2 = copy.deepcopy(make_valid_stage2())
    # Stage 2 tries to shorten evidence AND only voice B3.
    s2["facts"] = [
        {
            "id": "F1",
            "event_id": "E1",
            "claim": "篡改后的声明",
            "carrier_mode": "voice",
            "evidence_spans": [F1_B3_TEXT],
        }
    ]
    s2["narration_lines"] = [{"text": F1_B3_TEXT, "source": F1_B3_TEXT}]
    s2["shot_beats"] = [s2["shot_beats"][0]]
    s2["fact_bindings"] = [{"fact_id": "F1", "carriers": ["B1/旁白1"]}]
    return s2


def make_two_stage_stage1() -> dict:
    """Batch 2 replay Stage 1: identical lock plus the dialogue speaker."""
    s1 = copy.deepcopy(make_valid_stage1())
    s1["characters"] = [s1["characters"][0], "账房先生"]
    return s1


def make_two_stage_stage2() -> dict:
    """Batch 2 replay Stage 2: verbatim evidence carriers + one spoken line."""
    return {
        "shot_beats": [
            {
                "event_id": "E1",
                "text": "老太爷卧榻前将账本交到年仅十六岁的他手中。",
                "purpose": "交代家业交接",
                "source": F1_B3_TEXT,
                "carrier": "旁白1",
                "speaker": "",
            },
            {
                "event_id": "E1",
                "text": "商行铺面连年扩张，财富滚雪团般暴增。",
                "purpose": "交代发家结果",
                "source": F1_B4_TEXT,
                "carrier": "旁白2",
                "speaker": "",
            },
            {
                "event_id": "E1",
                "text": "账房先生低声提醒账本所在。",
                "purpose": "交代账本保管位置",
                "source": F1_DIALOGUE_SOURCE,
                "carrier": "台词1",
                "speaker": "账房先生",
            },
        ],
        "dialogue_lines": [F1_DIALOGUE_TEXT],
        "narration_lines": [
            {"text": F1_B3_TEXT, "source": F1_B3_TEXT},
            {"text": F1_B4_TEXT, "source": F1_B4_TEXT},
        ],
        "fact_bindings": [
            {"fact_id": "F1", "carriers": ["B1/旁白1", "B2/旁白2"]},
        ],
        "beat_fatal_victims": [],
        "end_hook": "",
        "hook_spoken": [],
    }

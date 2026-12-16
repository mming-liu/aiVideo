"""Exercise the actual WP8 subject contract and per-shot acceptance."""
from copy import deepcopy
import json
import re

import pytest

from step01_script_gen.orchestrator.repair_prompt import build_narrow_guidance
from tests.step01_script_gen.test_wp8_prop_additions import _draft, _round


def test_repair_prompt_requires_ground_rewrite_when_space_id_is_named():
    """常规修复提示：报错指明具体 {"id": "<space_id>"} 时必须把 ground 改写为该 id."""
    from step01_script_gen.orchestrator import repair_prompt as rp

    shot = {"index": 1, "duration_sec": 5.0, "frame_layouts": {"ff": [], "lf": [], "kfs": []}}
    turn = rp.build_repair_turn(
        {}, "", "", "", {"shot_1": shot}, {"shot_1": ["spatial_support_missing"]},
        narrow_modes=None)
    fallback = rp.build_fallback_prompt(
        "base", [], "", "", "", "", {"shot_1": shot}, {"shot_1": ["spatial_support_missing"]})
    for text in (turn, fallback):
        assert "spatial_support_missing" in text
        assert '{"id": "<space_id>"}' in text
        assert '{"kind": "ground"}' in text
        assert "禁止原样保留 ground" in text
        assert "仅在报错未指明任何已登记空间时才可保留 ground" in text


@pytest.mark.parametrize("illegal_id, accepted", [(None, True), ("unregistered_deck", False)])
def test_subject_local_contact_prompt_example_and_illegal_reference(monkeypatch, illegal_id, accepted):
    guidance = build_narrow_guidance({"shot_3": "subject"}, [])
    sample = json.loads(re.search(r'\{"name":"甲".*?"support":\{[^}]*\}\}', guidance).group())
    assert sample["on_screen"] is True and sample["presence"] == "unknown"
    assert sample["position"].startswith("画中")
    if illegal_id:
        sample["support"]["id"] = illegal_id
    draft = _draft()
    original = draft["shots"][2]
    entries = deepcopy(original["frame_layouts"]["ff"]) + [sample]
    patch = {"shot_id": "3", "updates": {"frame_layouts.ff": entries}}
    audit_issue = {"code": "model_audit_SUBJECT_MISSING", "severity": "visual_risk",
                   "shot_id": 3, "message": "构图缺少石凳上的甲"}
    result, diag, _ = _round(monkeypatch, draft, {"shot_replacements": [patch]},
                             audit_issues=[audit_issue])
    decision = next(x for x in diag if x["kind"] == "per_shot_commit")
    assert ("shot_3" in decision["accepted_targets"]) is accepted
    if accepted:
        assert result["shots"][2]["frame_layouts"]["ff"] == entries
        for field in ("frame_coverage", "frame_assets", "frame_prop_states"):
            assert result["shots"][2][field] == original[field]
    else:
        assert result == draft

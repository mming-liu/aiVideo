"""No production entry or model is needed to exercise the ledger compiler."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from shared.quality_gate import compute_script_revision
from shared.spatial_contract import spatial_contract_findings, verified_spatial_transition_indexes
from step01_script_gen.constraints import world_state as ws
from step01_script_gen.spatial_ledger_accept import compile_ledger
from step01_script_gen.spatial_ledger_compile import expand_private, frame_ids
from step01_script_gen.validation_parts import state as validation_state
from step01_v2 import compile_slice

_FIXTURES = Path(__file__).resolve().parents[1] / "step01_v2" / "fixtures"
_BUCKETS = {"coverage": "frame_coverage", "assets": "frame_assets", "props": "frame_prop_states"}


def _fixture(name):
    ir = json.loads((_FIXTURES / (name + ".json")).read_bytes())
    result = compile_slice(ir)
    if ir.get("props"):
        result["props"] = [{"id": row["id"], "name": row["label"]} for row in ir["props"]]
    return result


def _wire(source, outcome):
    shoots = []
    for shot in outcome["shots"]:
        ids = frame_ids(shot)
        rows = []
        refs = {}
        for fid in ids:
            row = {key: ws._at(shot, field, fid) for key, field in _BUCKETS.items()}
            if row not in rows:
                rows.append(row)
            refs[fid] = rows.index(row)
        shoots.append({"shot_id": shot["index"], "frame_rows": rows, "frame_refs": refs,
                       "spatial_continuity": shot.get("spatial_continuity"),
                       "spatial_transitions": shot.get("spatial_transitions", [])})
    return {"source_revision": compute_script_revision(source), "shots": shoots, "layout_fills": [], "unresolved": []}


def _submit(source, packet):
    original = deepcopy(source)
    last_text = validation_state._novel_text_for_validation
    result = compile_ledger(source, json.dumps(packet, ensure_ascii=False), novel_text="甲核对现场。")
    assert source == original
    assert validation_state._novel_text_for_validation == last_text
    return result


def _bare(golden):
    source = deepcopy(golden)
    for shot in source["shots"]:
        for f in _BUCKETS.values():
            shot.pop(f, None)
    return source


@pytest.fixture
def isolate_quality(monkeypatch):
    # IR fixtures are spatial fragments, not a whole narrative. The four native
    # gates are real here; the frozen W2 replay separately runs full story scoring.
    monkeypatch.setattr("step01_script_gen.spatial_ledger_accept._quality",
                        lambda s, text: {"hard": [], "visual_risk": [], "checker_failed": False})


@pytest.mark.parametrize("name", ["vehicle", "area"])
def test_real_four_layers_and_existing_layout_survive_ledger_compile(name, isolate_quality):
    golden = _fixture(name)
    for shot in golden["shots"]:
        for row in shot["frame_layouts"]["ff"]:
            row["pose"] = "逐字保留站姿"
            row["position"] = [0.3, 0.4]
    source = _bare(golden)
    result = _submit(source, _wire(source, golden))
    assert result.admitted, result.diagnostics
    assert result.candidate == golden
    assert result.candidate is not source
    assert all(not rows for rows in result.diagnostics["after"].values())
    assert result.diagnostics["generation_gate_applicable"] is (name == "vehicle")


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(source_revision="stale"),
    lambda d: d.update(assets=[]),
    lambda d: d["shots"].pop(),
    lambda d: d["shots"].append(d["shots"][0]),
    lambda d: d["shots"][0].update(shot_id=True),
    lambda d: d["shots"][0].update(duration_sec=99),
    lambda d: d["shots"][0].update(ff_desc="forged picture"),
    lambda d: d["shots"][0]["frame_refs"].pop("ff"),
    lambda d: d["shots"][0]["frame_refs"].update(ff=-1),
    lambda d: d["shots"][0]["frame_refs"].update(ff=True),
    lambda d: d["shots"][0]["frame_refs"].update(kf99=0),
    lambda d: d["shots"][0]["frame_rows"][0].update(extra=True),
])
def test_bad_identity_keys_refs_and_unauthorized_fields_are_diagnostic_only(mutate):
    golden = _fixture("vehicle")
    source = _bare(golden)
    packet = _wire(source, golden)
    mutate(packet)
    r = _submit(source, packet)
    assert not r.admitted and "contract_error" in r.diagnostics


def test_duplicate_json_key_is_invalid_even_with_matching_values():
    source = _fixture("vehicle")
    x = compile_ledger(source, '{"source_revision":"same","source_revision":"same"}')
    assert x.diagnostics["contract_error"] == "JSON: duplicate object key"


def test_partial_source_allows_missing_slots_but_not_replacing_authored_rows(isolate_quality):
    golden = _fixture("vehicle")
    source = deepcopy(golden)
    del source["shots"][0]["frame_assets"]["lf"]
    assert _submit(source, _wire(source, golden)).admitted
    bad = deepcopy(golden)
    bad["shots"][0]["frame_assets"]["ff"] = []
    r = _submit(source, _wire(source, bad))
    assert not r.admitted and "overwrite" in r.diagnostics["contract_error"]


def test_short_keyframe_bucket_cannot_be_padded_by_the_decoder(isolate_quality):
    golden = _fixture("vehicle")
    sh = golden["shots"][0]
    sh["keyframes"] = [{"desc": "第一处画面"}, {"desc": "第二处画面"}, {"desc": "第三处画面"}]
    # Encode a complete table, then only send references for two of the three KF slots.
    for field in _BUCKETS.values():
        sh[field]["kfs"] = [deepcopy(sh[field]["ff"]) for _ in sh["keyframes"]]
    sh["frame_layouts"]["kfs"] = [deepcopy(sh["frame_layouts"]["ff"]) for _ in sh["keyframes"]]
    source = _bare(golden)
    packet = _wire(source, golden)
    packet["shots"][0]["frame_refs"].pop("kf2")
    r = _submit(source, packet)
    assert not r.admitted and "frame_refs" in r.diagnostics["contract_error"]


def test_shared_frame_rows_expand_to_independent_copies():
    golden = _fixture("vehicle")
    source = _bare(golden)
    packet = _wire(source, golden)
    original = packet["shots"][0]
    row = original["frame_refs"]["ff"]
    matching = [fid for fid, ref in original["frame_refs"].items() if ref == row]
    if len(matching) < 2:
        original["frame_rows"] = [original["frame_rows"][row]]
        original["frame_refs"] = dict.fromkeys(original["frame_refs"], 0)
        matching = list(original["frame_refs"])
    expanded, _, _ = expand_private(source, json.dumps(packet))
    shot = expanded["shots"][0]
    a, b = (ws._at(shot, "frame_coverage", fid) for fid in matching[:2])
    a["coverage"] = "unknown"
    assert b["coverage"] != "unknown"


def test_empty_shell_cannot_turn_structural_zero_into_admission(isolate_quality):
    golden = _fixture("vehicle")
    source = _bare(golden)
    packet = _wire(source, golden)
    for s in packet["shots"]:
        s["frame_rows"] = [{"coverage": {"coverage": "unknown"}, "assets": [], "props": []}]
        s["frame_refs"] = dict.fromkeys(s["frame_refs"], 0)
    r = _submit(source, packet)
    assert not r.admitted
    assert not r.diagnostics["after"]["generation"] and not r.diagnostics["after"]["binding"]
    assert any(x["code"] == "empty_visible_space_ledger" for x in r.diagnostics["evidence_findings"])


def test_missing_support_can_be_filled_but_known_or_unquoted_support_cannot(isolate_quality):
    golden = _fixture("vehicle")
    person = golden["shots"][0]["frame_layouts"]["ff"][0]
    name, support = person["name"], person["support"]
    quote = f"{name}站在{support['region_id']}。"
    golden["shots"][0]["ff_desc"] = quote
    source = _bare(golden)
    del source["shots"][0]["frame_layouts"]["ff"][0]["support"]
    packet = _wire(source, golden)
    fill = {"shot_id": 1, "frame_id": "ff", "name": name,
            "field": "support", "value": support, "evidence": quote}
    packet["layout_fills"] = [fill]
    r = _submit(source, packet)
    assert r.admitted, r.diagnostics
    assert r.candidate["shots"][0]["frame_layouts"]["ff"][0] == person
    packet["layout_fills"][0] = {**fill, "evidence": "另一镜的说法"}
    assert not _submit(source, packet).admitted
    complete = _bare(golden)
    packet = _wire(complete, golden)
    packet["layout_fills"] = [fill]
    assert "authored layout" in _submit(complete, packet).diagnostics["contract_error"]


def test_unresolved_or_a_new_quality_key_never_returns_a_candidate(isolate_quality, monkeypatch):
    g = _fixture("vehicle")
    source = _bare(g)
    packet = _wire(source, g)
    packet["unresolved"] = [{"shot_id": 1, "frame_id": None, "code": "gap", "evidence": "画面不足"}]
    r = _submit(source, packet)
    assert not r.admitted and r.diagnostics["residual"]["within_four_shots"]
    packet["unresolved"] = []

    def quality(script, novel):
        return {"hard": [], "checker_failed": False,
                "visual_risk": ([{"severity": "visual_risk", "code": "new_test_key", "shot_id": 1}]
                                if "frame_assets" in script["shots"][0] else [])}

    monkeypatch.setattr("step01_script_gen.spatial_ledger_accept._quality", quality)
    r = _submit(source, packet)
    assert not r.admitted and r.diagnostics["added_blocking_keys"]


def test_unproven_in_between_state_remains_unresolved(isolate_quality):
    g = _fixture("vehicle")
    sh = g["shots"][0]
    row = sh["frame_layouts"]["ff"][0]
    name, sid = row["name"], row["support"]["id"]
    sh["keyframes"] = [{"desc": f"{name}在空中。"}]
    sh["frame_layouts"]["kfs"] = [[{"name": name, "presence": "unknown", "on_screen": False}]]
    sh["frame_layouts"]["lf"] = [{"name": name, "presence": "present", "on_screen": True,
                                 "support": {"id": sid, "region_id": "cargo"}}]
    sh["lf_desc"] = f"{name}落在cargo。"
    for f in _BUCKETS.values():
        sh[f]["kfs"] = [deepcopy(sh[f]["ff"])]
    sh["frame_coverage"]["lf"] = {"coverage": "partial", "space_id": sid, "included_regions": ["cargo"]}
    source = _bare(g)
    packet = _wire(source, g)
    packet["unresolved"] = [{"shot_id": 1, "frame_id": "kf0", "code": "clear_support_unknown",
                              "evidence": sh["keyframes"][0]["desc"]}]
    packet["shots"][0]["spatial_transitions"] = [
        {"name": name, "from": f"{sid}:driver", "to": f"{sid}:cargo", "start": "ff", "end": "lf", "event": sh["lf_desc"]},
    ]
    attempted, _, _ = expand_private(source, json.dumps(packet))
    assert not verified_spatial_transition_indexes(attempted).get(1)
    r = _submit(source, packet)
    assert not r.admitted and r.diagnostics["unresolved"][0]["frame_id"] == "kf0"
    assert any(x["code"] == "new_transition_unverified" for x in r.diagnostics["evidence_findings"])


def test_ambiguous_prop_label_is_not_an_instance_and_no_guess_is_accepted(isolate_quality):
    g = _fixture("area")
    g["props"].extend([{"id": "badge_a", "name": "徽章"}, {"id": "badge_b", "name": "徽章"}])
    visible = next(row for row in g["shots"][0]["frame_layouts"]["ff"] if row["on_screen"])
    visible["props"] = ["徽章"]
    source = _bare(g)
    r = _submit(source, _wire(source, g))
    assert not r.admitted
    assert any(row["code"] == "ambiguous_prop_anchor" for row in r.diagnostics["evidence_findings"])
    assert not [row for row in spatial_contract_findings(g) if row["severity"] == "hard"]

def test_unknown_holder_and_evidenceless_loss_cannot_be_invented(isolate_quality):
    g = _fixture("area")
    source = _bare(g)
    packet = _wire(source, g)
    item = next(p for row in packet["shots"][0]["frame_rows"] for p in row["props"] if p["state"] == "held")
    held = deepcopy(item)
    item["holder"] = "未在任何原镜出现的角色"
    assert "frozen actor" in _submit(source, packet).diagnostics["contract_error"]
    item.update(held)
    item["state"] = "lost"
    assert "lacks frame evidence" in _submit(source, packet).diagnostics["contract_error"]


def test_legitimate_unknown_and_empty_assets_still_admit(isolate_quality):
    script = {"spatial_contract": {"version": 1, "spaces": []}, "shots": [
        {"index": 1, "keyframes": [], "frame_layouts": {"ff": [], "lf": []}},
    ]}
    answer = _wire(script, script)
    answer["shots"][0]["frame_rows"] = [{"coverage": {"coverage": "unknown"}, "assets": [], "props": []}]
    answer["shots"][0]["frame_refs"] = {"ff": 0, "lf": 0}
    assert _submit(script, answer).admitted

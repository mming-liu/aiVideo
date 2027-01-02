from copy import deepcopy

import pytest

from step01_v2.frame_note_closure import normalize_frame_notes, verify_note_only_projection


def test_crop_witness_keeps_physical_id_and_drops_render_name():
    text = "取乙上半身，甲遗体被裁在画框下方之外。乙转身。"
    source = {"actors": [{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}], "shots": [{"frames": {
        "first": {"visual_note": text, "framing": {"cropped_actors": [{"actor_id": "a", "basis": "甲遗体被裁在画框下方之外"}]}},
        "last": {"visual_note": "乙转身。", "framing": {}}}, "speech": []}]}
    projected = {"shots": [{"ff_desc": text, "lf_desc": "乙转身。", "frame_layouts": {
        "ff": [{"name": "甲", "on_screen": False}, {"name": "乙", "on_screen": True}], "lf": [{"name": "乙", "on_screen": True}]}}]}
    changed, records = normalize_frame_notes(source, projected, None)
    frame = changed["shots"][0]["frames"]["first"]
    assert records[0]["kind"] == "explicit_camera_exclusion" and "甲" not in frame["visual_note"]
    assert frame["framing"]["cropped_actors"] == [{"actor_id": "a", "basis": "画框下方裁切"}]
    assert "画框下方裁切" in frame["visual_note"] and source["shots"][0]["frames"]["first"]["visual_note"] == text
    assert changed["shots"][0]["speech"] == source["shots"][0]["speech"]
    for misleading in ("取乙上半身，并非甲遗体被裁在画框下方之外。乙转身。", "取乙上半身，老甲遗体被裁在画框下方之外。乙转身。"):
        bad_source, bad_projection = deepcopy(source), deepcopy(projected)
        bad_source["shots"][0]["frames"]["first"]["visual_note"] = misleading
        bad_projection["shots"][0]["ff_desc"] = misleading
        unchanged, bad_recs = normalize_frame_notes(bad_source, bad_projection, None)
        assert unchanged == bad_source and not bad_recs
    after = deepcopy(projected); after["shots"][0]["ff_desc"] = frame["visual_note"]
    verify_note_only_projection(projected, after)
    after["shots"][0]["frame_layouts"]["ff"][0]["on_screen"] = True
    with pytest.raises(ValueError, match="immutable"):
        verify_note_only_projection(projected, after)


def test_passive_body_requires_explicit_prior_death_and_never_masks_action():
    text = "乙望向远处，甲遗体保持静止仰卧。"
    source = {"actors": [{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}], "shots": [{"frames": {
              "first": {"visual_note": text, "framing": {}}, "last": {"visual_note": "甲遗体抬手。", "framing": {}}}}]}
    projected = {"shots": [{"ff_desc": text, "lf_desc": "甲遗体抬手。", "frame_layouts": {
                "ff": [{"name": "甲", "on_screen": True}, {"name": "乙", "on_screen": True}], "lf": [{"name": "甲", "on_screen": True}]}}]}
    assert normalize_frame_notes(source, projected, None)[0] == source
    death = {"characters": {"甲": {"alive": False}}, "death_evidence": {"甲": {"marker": "气绝"}}}
    changed, records = normalize_frame_notes(source, projected, death)
    assert len(records) == 1 and changed["shots"][0]["frames"]["first"]["visual_note"] == "乙望向远处；已故甲遗体静止仰卧。"
    assert changed["shots"][0]["frames"]["last"]["visual_note"] == "甲遗体抬手。"


def test_passive_motion_equivalence_preserves_timing_and_rejects_other_subject():
    motion = "车驶出门。车厢内甲遗体保持静止。"
    source = {"actors": [{"id": "a", "name": "甲"}], "shots": [{"frames": {"first": {"visual_note": "车辆"},
        "last": {"visual_note": "车辆"}}, "segments": [{"motion": motion, "start_ms": 0, "end_ms": 2000}]}]}
    projected = {"shots": [{"ff_desc": "车辆", "lf_desc": "车辆", "frame_layouts": {}, "motion_desc": "0-2秒：" + motion,
                              "motion_segments": [{"start": 0, "end": 2, "text": motion}]}]}
    handoff = {"characters": {"甲": {"alive": False}}, "death_evidence": {"甲": {"marker": "气绝"}}}
    changed, records = normalize_frame_notes(source, projected, handoff)
    seg = changed["shots"][0]["segments"][0]
    assert seg == {"motion": "车驶出门。车厢内甲遗体静止。", "start_ms": 0, "end_ms": 2000}
    assert records[0]["kind"] == "verified_prior_death_passive_motion"
    after = deepcopy(projected); after["shots"][0]["motion_desc"] = "0-2秒：" + seg["motion"]
    after["shots"][0]["motion_segments"][0]["text"] = seg["motion"]
    verify_note_only_projection(projected, after, records)
    after["shots"][0]["motion_segments"][0]["end"] = 3
    with pytest.raises(ValueError, match="immutable"):
        verify_note_only_projection(projected, after, records)
    for bad in ("车厢内老甲遗体保持静止。", "并非车厢内甲遗体保持静止。", "车厢内甲遗体保持静止后起身。"):
        b = deepcopy(source); b["shots"][0]["segments"][0]["motion"] = bad
        assert normalize_frame_notes(b, projected, handoff)[0] == b

def test_exact_crop_outside_frame_variant_neutralizes_two_named_witnesses():
    text = "画面只取丙；甲被裁于画外，乙被裁于画外。"
    source = {"actors": [{"id":"a","name":"甲"},{"id":"b","name":"乙"},{"id":"c","name":"丙"}],
              "shots":[{"frames":{"first":{"visual_note":text,"framing":{"cropped_actors":[
                  {"actor_id":"a","basis":"甲被裁于画外"},{"actor_id":"b","basis":"乙被裁于画外"}]}},
                  "last":{"visual_note":"丙站立。","framing":{}}}}]}
    projected = {"shots":[{"ff_desc":text,"lf_desc":"丙站立。","frame_layouts":{
        "ff":[{"name":"甲","on_screen":False},{"name":"乙","on_screen":False},{"name":"丙","on_screen":True}],
        "lf":[{"name":"丙","on_screen":True}]}}]}
    changed, records = normalize_frame_notes(source, projected, None)
    frame=changed["shots"][0]["frames"]["first"]
    assert len(records)==2 and "甲" not in frame["visual_note"] and "乙" not in frame["visual_note"]
    assert [r["actor_id"] for r in frame["framing"]["cropped_actors"]]==["a","b"]
    assert all(r["basis"] in frame["visual_note"] for r in frame["framing"]["cropped_actors"])
    assert normalize_frame_notes(changed,{**projected,"shots":[{**projected["shots"][0],"ff_desc":frame["visual_note"]}]},None)[0]==changed
    for bad in ("未见甲被裁于画外，乙被裁于画外。","甲被裁于画外又走进画面，乙被裁于画外。"):
        raw,proj=deepcopy(source),deepcopy(projected)
        raw["shots"][0]["frames"]["first"]["visual_note"]=bad
        proj["shots"][0]["ff_desc"]=bad
        updated,_=normalize_frame_notes(raw,proj,None)
        assert "甲被裁于画外" in updated["shots"][0]["frames"]["first"]["visual_note"]


def test_shared_group_crop_witness_is_atomic_and_exact():
    basis = "甲、乙与丁被紧裁在画外"
    note = "丙站立。" + basis + "。"
    source = {"actors": [{"id": k, "name": n} for k, n in zip("abcd", "甲乙丙丁", strict=True)],
              "shots": [{"frames": {"first": {"visual_note": note, "framing": {"cropped_actors": [
                  {"actor_id": k, "basis": basis} for k in "abd"]}}, "last": {"visual_note": "丙站立。"}}}]}
    projected = {"shots": [{"ff_desc": note, "lf_desc": "丙站立。", "frame_layouts": {
        "ff": [{"name": n, "on_screen": n == "丙"} for n in "甲乙丙丁"], "lf": []}}]}
    changed, records = normalize_frame_notes(source, projected, None)
    frame = changed["shots"][0]["frames"]["first"]
    assert len(records) == 3 and frame["visual_note"] == "丙站立。画框边缘紧裁切。"
    assert frame["framing"]["cropped_actors"] == [
        {"actor_id": k, "basis": "画框边缘紧裁切"} for k in "abd"]
    for bad in ("并非" + basis, basis + "又走进画内", "老" + basis):
        raw, proj = deepcopy(source), deepcopy(projected)
        raw["shots"][0]["frames"]["first"]["visual_note"] = bad
        proj["shots"][0]["ff_desc"] = bad
        assert normalize_frame_notes(raw, proj, None) == (raw, [])
    raw = deepcopy(source)
    raw["shots"][0]["frames"]["first"]["framing"]["cropped_actors"].pop()
    assert normalize_frame_notes(raw, projected, None) == (raw, [])
    proj = deepcopy(projected)
    proj["shots"][0]["frame_layouts"]["ff"][-1]["on_screen"] = True
    assert normalize_frame_notes(source, proj, None) == (source, [])


def test_paired_visible_and_cropped_witness_preserves_visible_prefix():
    basis = "画面只取丙与丁尸首，甲、乙被裁在画外。"
    source = {"actors": [{"id": k, "name": n} for k, n in zip("abcd", "甲乙丙丁", strict=True)],
              "shots": [{"frames": {"first": {"visual_note": "丙站着。" + basis, "framing": {
                  "cropped_actors": [{"actor_id": k, "basis": basis} for k in "ab"]}},
                  "last": {"visual_note": "丙站着。"}}}]}
    projected = {"shots": [{"ff_desc": "丙站着。" + basis, "lf_desc": "丙站着。", "frame_layouts": {
        "ff": [{"name": n, "on_screen": n in "丙丁"} for n in "甲乙丙丁"], "lf": []}}]}
    updated, records = normalize_frame_notes(source, projected, None)
    frame = updated["shots"][0]["frames"]["first"]
    expected = "画面只取丙与丁尸首，画框边缘裁切。"
    assert len(records) == 2 and frame["visual_note"] == "丙站着。" + expected
    assert all(x["basis"] == expected for x in frame["framing"]["cropped_actors"])
    for bad in ("画面只取丙，甲、乙被裁在画外。", "画面只取丙与甲，甲、乙被裁在画外。",
                "画面只取丙与丁尸首，甲、乙又走进画内。", "并非" + basis,
                "画面只取丙与丁尸首，甲、乙与丁被裁在画外。"):
        raw, proj = deepcopy(source), deepcopy(projected)
        fr = raw["shots"][0]["frames"]["first"]
        fr["visual_note"] = bad
        for crop in fr["framing"]["cropped_actors"]:
            crop["basis"] = bad
        proj["shots"][0]["ff_desc"] = bad
        assert normalize_frame_notes(raw, proj, None) == (raw, [])

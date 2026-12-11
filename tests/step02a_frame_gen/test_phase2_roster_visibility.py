from step02a_frame_gen.main import check_frame_layout_roster_consistency


PEOPLE = [{"identifier": "鸣玉", "aliases": ["店主"]}, {"identifier": "秋池"}]


def _issues(desc, entry=None):
    layout = [] if entry is None else [{**entry, "name": "鸣玉"}]
    shot = {"index": 1, "frame_layouts": {"ff": [{"name": "秋池"}], "lf": layout}}
    return check_frame_layout_roster_consistency(shot, "last_frame", desc, PEOPLE)


def test_nearby_offscreen_clause_is_not_a_waiver():
    assert _issues("画外传来掌声，店主站在门前。")
    assert _issues("画外传来店主喊声，店主扶车。")
    assert not _issues("画外传来店主喊声。")


def test_explicit_offscreen_layout_cannot_erase_positive_appearance():
    assert _issues("店主与邻人并排站在船头。", {"on_screen": False})
    assert not _issues("店主在画外呼喊。", {"on_screen": False})


def test_covered_body_counts_as_placement_without_requiring_a_face():
    assert not _issues("布下的店主由众人抬进车厢。", {
        "on_screen": False, "presence": "present",
        "visibility_reason": "occluded", "occluded_by": "素布",
    })


def test_keyframe_contract_uses_its_own_roster():
    shot = {"index": 2, "keyframes": [{"desc": "店主已经上岸"}], "frame_layouts": {
        "ff": [{"name": "鸣玉"}], "lf": [{"name": "鸣玉"}],
        "kfs": [[{"name": "鸣玉", "on_screen": False}]],
    }}
    issues = check_frame_layout_roster_consistency(
        shot, "keyframe", "店主站在岸边。", PEOPLE, kf_index=0)
    assert [issue["frame"] for issue in issues] == ["kf0"]

"""Frame-local bearing evidence regression tests."""

from step01_script_gen.constraints.surface_backfill import _derive_surface


def test_support_uses_only_the_current_frame_without_location_water():
    shot = {
        "location": "荷塘水面",
        "ff_desc": "人物蹲在中舱，目光望向水面。",
        "lf_desc": "人物仰卧船板。",
        "keyframes": [{"desc": "人物站在岸边。"}],
    }
    role = {"position": "画中", "pose": "望向水面"}
    assert _derive_surface(shot, role, 1, "ff") == "中舱"
    assert _derive_surface(shot, role, 1, "lf") == "船板"
    assert _derive_surface(shot, role, 1, "kfs[0]") == "岸边"
    assert _derive_surface(shot, role, 1, "kfs[1]") == ""


def test_background_or_other_character_does_not_supply_support():
    role = {"position": "画中", "pose": "站立"}
    shot = {"location": "木栈桥旁的水面", "ff_desc": "远处有桥面，水面泛光。"}
    assert _derive_surface(shot, role, 1) == ""
    assert _derive_surface({"ff_desc": "另一人站在船头。"}, role, 2) == ""


def test_role_position_has_priority():
    assert _derive_surface(
        {"ff_desc": "人物站在船头。"}, {"position": "船梢", "pose": "屈膝"}, 1
    ) == "船梢"

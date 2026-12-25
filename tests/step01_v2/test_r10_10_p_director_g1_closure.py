"""R10.10-P: Director visual FACT_MISSING G1 three-proof closure tests."""
from __future__ import annotations

from copy import deepcopy

from step01_script_gen.orchestrator import repair_accept as ra

Issue = ra._mrt.Issue


def _make_shots(lf_desc: str, prompt: str = "原 prompt", kf_desc: str = "原 kf") -> dict:
    return {
        "shots": [
            {
                "index": 4,
                "ff_desc": "马场全景",
                "lf_desc": lf_desc,
                "motion_desc": "镜头缓推",
                "prompt": prompt,
                "keyframes": [{"desc": kf_desc}],
                "director_state_delta": {},
            },
            {
                "index": 12,
                "ff_desc": "船舱内景",
                "lf_desc": "船舱尾帧",
                "motion_desc": "平移",
                "prompt": "船舱",
                "keyframes": [{"desc": "船舱 kf"}],
                "director_state_delta": {},
            },
        ]
    }


def _fact_missing_issue(*, closure_condition: str = "") -> Issue:
    return Issue(
        code="model_audit_FACT_MISSING",
        severity="visual_risk",
        message="未出现秀才巾/青衫/府学报喜匾额等可见标识",
        shot_id="4",
        frame_id="lf",
        entity_id="主角色",
        field_path="lf_desc",
        evidence="马场内骏马成列，主角色意气渐盛，远处货栈繁忙",
        closure_condition=closure_condition,
        repair_targets=[
            {"shot_id": "4", "field_path": "lf_desc"},
            {"shot_id": "4", "field_path": "prompt"},
            {"shot_id": "4", "field_path": "keyframes[0].desc"},
        ],
        repairable=True,
    )


def test_r10_10_p_visual_fact_missing_closes_with_three_proofs():
    prev_script = _make_shots("马场内骏马成列，主角色意气渐盛，远处货栈繁忙")
    curr_script = _make_shots("马场内骏马成列，头戴秀才巾、身着青衫的主角色意气渐盛，府学报喜匾额可见")
    issue = _fact_missing_issue()
    closures: list[dict] = []

    still = ra._g1_unclosed_issues(
        [issue],
        set(),
        curr_script,
        prev_det_families=set(),
        now_det_families=set(),
        det_checked=True,
        prev_script=prev_script,
        director=True,
        director_closures=closures,
        audit_verified_shots={"4"},
    )
    assert still == []
    assert len(closures) == 1
    assert closures[0]["criterion"] == "visual_fact_reaudited"
    assert closures[0]["shot_id"] == "4"
    assert "lf_desc" in closures[0]["changed_fields"]


def test_r10_10_p_visual_fact_missing_blocks_when_target_fields_unchanged():
    prev_script = _make_shots("马场内骏马成列，主角色意气渐盛，远处货栈繁忙")
    curr_script = deepcopy(prev_script)
    issue = _fact_missing_issue()
    closures: list[dict] = []

    still = ra._g1_unclosed_issues(
        [issue],
        set(),
        curr_script,
        prev_det_families=set(),
        now_det_families=set(),
        det_checked=True,
        prev_script=prev_script,
        director=True,
        director_closures=closures,
        audit_verified_shots={"4"},
    )
    assert len(still) == 1
    assert closures == []


def test_r10_10_p_visual_fact_missing_blocks_when_reaudit_does_not_cover_shot():
    prev_script = _make_shots("马场内骏马成列，主角色意气渐盛，远处货栈繁忙")
    curr_script = _make_shots("马场内骏马成列，头戴秀才巾、身着青衫的主角色意气渐盛，府学报喜匾额可见")
    issue = _fact_missing_issue()

    for covered in ({"12"}, set(), None):
        closures: list[dict] = []
        still = ra._g1_unclosed_issues(
            [issue],
            set(),
            curr_script,
            prev_det_families=set(),
            now_det_families=set(),
            det_checked=True,
            prev_script=prev_script,
            director=True,
            director_closures=closures,
            audit_verified_shots=covered,
        )
        assert len(still) == 1, f"expected block for audit_verified_shots={covered!r}"
        assert closures == []


def test_r10_10_p_visual_fact_missing_never_bypasses_structured_predicate():
    prev_script = _make_shots("马场内骏马成列，主角色意气渐盛，远处货栈繁忙")
    curr_script = _make_shots("马场内骏马成列，头戴秀才巾、身着青衫的主角色意气渐盛，府学报喜匾额可见")
    issue = _fact_missing_issue(closure_condition="actor_exit")
    closures: list[dict] = []

    still = ra._g1_unclosed_issues(
        [issue],
        set(),
        curr_script,
        prev_det_families=set(),
        now_det_families=set(),
        det_checked=True,
        prev_script=prev_script,
        director=True,
        director_closures=closures,
        audit_verified_shots={"4"},
    )
    assert len(still) == 1
    assert closures == []


def test_r10_10_s2_verify_only_audit_verified_shots_excludes_unchanged_neighbors():
    from step01_script_gen.orchestrator.commit import _audit_verified_shots_for_g1

    script = _make_shots("马场内骏马成列，头戴秀才巾、身着青衫的主角色意气渐盛，府学报喜匾额可见")
    script["shots"].append({"index": 5, "ff_desc": "街口", "lf_desc": "街口尾", "motion_desc": "停", "prompt": "街口"})
    prev_script = _make_shots("马场内骏马成列，主角色意气渐盛，远处货栈繁忙")
    issue_on_4 = _fact_missing_issue()

    # verify_only=True: neighbor shot 4 is in audit_delta.scope but NOT in changed_shots_now.
    audit_verify_only = {
        "status": "ok",
        "truncated": False,
        "audit_delta": {"verify_only": True, "scope": [3, 4, 5]},
    }
    verified = _audit_verified_shots_for_g1(audit_verify_only, script, {"shot_5"})
    assert verified == {"5"}

    closures: list[dict] = []
    still = ra._g1_unclosed_issues(
        [issue_on_4],
        set(),
        script,
        prev_det_families=set(),
        now_det_families=set(),
        det_checked=True,
        prev_script=prev_script,
        director=True,
        director_closures=closures,
        audit_verified_shots=verified,
    )
    assert len(still) == 1
    assert closures == []

    # Full delta re-audit (verify_only=False): entire scope is verified.
    audit_full_delta = {
        "status": "ok",
        "truncated": False,
        "audit_delta": {"verify_only": False, "scope": [3, "shot_4", 5]},
    }
    assert _audit_verified_shots_for_g1(audit_full_delta, script, {"5"}) == {"3", "4", "5"}

    # Failed or truncated audit: nothing is verified.
    assert _audit_verified_shots_for_g1({"status": "error", "truncated": False}, script, {"4"}) == set()
    assert _audit_verified_shots_for_g1({"status": "ok", "truncated": True}, script, {"4"}) == set()


def test_r10_10_s2_visual_fact_missing_normalizes_shot_prefix_ids():
    prev_script = _make_shots("马场内骏马成列，主角色意气渐盛，远处货栈繁忙")
    curr_script = _make_shots("马场内骏马成列，头戴秀才巾、身着青衫的主角色意气渐盛，府学报喜匾额可见")

    for issue_sid, target_sid, verified_set in (
        ("shot_4", "shot_4", {"shot_4"}),
        ("shot_4", "4", {"4"}),
        ("4", "shot_4", {"shot_4"}),
    ):
        issue = _fact_missing_issue()
        issue.shot_id = issue_sid
        issue.repair_targets = [{"shot_id": target_sid, "field_path": "lf_desc"}]
        closures: list[dict] = []
        still = ra._g1_unclosed_issues(
            [issue],
            set(),
            curr_script,
            prev_det_families=set(),
            now_det_families=set(),
            det_checked=True,
            prev_script=prev_script,
            director=True,
            director_closures=closures,
            audit_verified_shots=verified_set,
        )
        assert still == [], (issue_sid, target_sid, verified_set)
        assert len(closures) == 1
        assert closures[0]["shot_id"] == "4"
        assert closures[0]["criterion"] == "visual_fact_reaudited"

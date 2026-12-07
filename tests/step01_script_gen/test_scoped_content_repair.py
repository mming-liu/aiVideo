"""单事实槽位修订：**可编辑范围同源**（请求权限 → 动作有效权限）与越权拒收.

覆盖：
1. `build_editable_scope` 请求阶段列出可能面、`answer` 阶段收敛到实际授权面；
2. `scope_violations` 对越权字段给出具体路径（声音/归属/保护字段/非目标绑定/钩子）；
3. 真实入口：编译出的合法 delta 在**收窄范围**下被 `stage="scope"` 拒收，
   且该判断发生在内容核验之前。
"""
from __future__ import annotations

import copy

import pytest

from shared import presentation_contract as pc
from step01_script_gen import outline as o

def _view() -> dict:
    """最小匿名视图：b01 画面、b02 承声；f01 绑 b01、f02 绑 b02、f03 与 f01 同载 b01."""
    return {
        "beats": [
            {"uid": "b01", "text": "甲推门进屋。", "event_uids": [],
             "voice_ref": {"kind": "visual", "uid": "b01"}},
            {"uid": "b02", "text": "甲说：走。", "event_uids": [],
             "voice_ref": {"kind": "narration", "uid": "n01"}},
        ],
        "narration_units": [{"uid": "n01", "text": "甲说走。"}],
        "dialogue_units": [],
        "screen_cards": [],
        "fact_bindings": [
            {"fact_uid": "f01", "carriers": [{"kind": "visual", "uid": "b01"}]},
            {"fact_uid": "f02", "carriers": [{"kind": "narration", "uid": "n01"}]},
            {"fact_uid": "f03", "carriers": [{"kind": "visual", "uid": "b01"}]},
        ],
        "hook_bindings": {"spoken_uids": [], "carriers": []},
        "frozen_facts": [{"uid": "f01", "claim": "甲进屋"},
                         {"uid": "f02", "claim": "甲说话"},
                         {"uid": "f03", "claim": "甲又离开"}],
        "frozen_events": [],
    }


def _slots() -> list:
    return [
        {"slot_id": "slot:fact:f01", "kind": "fact_visual", "fact_uid": "f01",
         "claim": "甲进屋", "allowed_actions": [pcr.ACT_REWRITE, pcr.ACT_BIND],
         "target_uids": ["b01"], "insert_positions": []},
        {"slot_id": "slot:fact:f02", "kind": "fact_visual", "fact_uid": "f02",
         "claim": "甲说话", "allowed_actions": [pcr.ACT_BIND],
         "target_uids": ["b01", "b02"], "insert_positions": []},
    ]








def _legal_candidate() -> dict:
    _v = copy.deepcopy(_view())
    _v["fact_bindings"][1]["carriers"] = [{"kind": "visual", "uid": "b01"}]
    return _v




def test_every_out_of_scope_change_names_its_field():
    _s = {"allowed_fact_uids": ["f02"], "allowed_rewrite_beat_uids": ["b01"],
          "allowed_bind_beat_uids": [], "allowed_card_ids": []}
    _c = _legal_candidate()
    _c["beats"][1]["text"] = "甲改口：留。"                        # 未授权节拍正文
    _c["beats"][0]["event_uids"] = ["e1"]                          # 授权节拍的受保护字段
    _c["beats"][1]["voice_ref"] = {"kind": "visual", "uid": "b02"}  # 声音归属
    _c["narration_units"][0]["text"] = "甲改口。"                   # 声音正文
    _c["fact_bindings"][0]["carriers"] = [{"kind": "visual", "uid": "b02"}]  # 非目标绑定
    _c["hook_bindings"]["carriers"] = [{"kind": "visual", "uid": "b01"}]     # 钩子
    _codes = {x["code"]: x["path"] for x in pc.scope_violations(_view(), _c, _s)}
    assert _codes["scope_uneditable_beat_modified"] == "beats[b02].text"
    assert _codes["scope_beat_protected_field_modified"] == "beats[b01].event_uids"
    assert _codes["scope_beat_voice_ref_modified"] == "beats[b02].voice_ref"
    assert _codes["scope_voice_unit_modified"] == "narration_units[n01].text"
    assert _codes["scope_uneditable_binding_modified"] in (
        "fact_bindings[f01].carriers", "hook_bindings")


def test_an_unauthorised_insert_is_rejected_but_an_authorised_one_is_not():
    _c = copy.deepcopy(_view())
    _c["beats"].insert(1, {"uid": "new:b", "text": "甲停步。", "event_uids": [],
                           "voice_ref": {"kind": "visual", "uid": "new:b"}})
    _deny = {"allowed_fact_uids": [], "allowed_rewrite_beat_uids": [],
             "allowed_insert_after_uids": []}
    assert [x["code"] for x in pc.scope_violations(_view(), _c, _deny)] == \
        ["scope_uneditable_beat_modified"]
    _allow = {"allowed_fact_uids": [], "allowed_rewrite_beat_uids": [],
              "allowed_insert_after_uids": ["b01"]}
    assert pc.scope_violations(_view(), _c, _allow) == []


def _outcome(problems, **kw):
    return o._slots_revision_outcome(problems, **kw)




















def test_a_voice_source_change_is_an_out_of_scope_edit():
    """P1 复核：只比"类型+正文"时，改 `source`（说话人）会漏检."""
    _c = _legal_candidate()
    _c["narration_units"][0]["source"] = {"speaker": "乙"}
    _codes = {x["code"]: x["path"] for x in pc.scope_violations(
        _view(), _c, {"allowed_fact_uids": ["f02"], "allowed_rewrite_beat_uids": ["b01"],
                      "allowed_bind_beat_uids": [], "allowed_card_ids": []})}
    assert _codes.get("scope_voice_unit_modified") == "narration_units[n01].source", _codes







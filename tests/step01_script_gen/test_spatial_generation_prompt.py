import pytest

from _text_gen.deepseek_schema import SCRIPT_SCHEMA
from step01_script_gen.orchestrator import runtime
from step01_script_gen.prompts import append_execution_contract


@pytest.mark.parametrize("model", ["deepseek-v4.1-flash", "doubao-seed-2-1-turbo"])
def test_spatial_proof_is_optional_in_both_rendered_profiles(model):
    build, system = runtime.resolve_model_prompt_profile(model)
    prompt = append_execution_contract(build("甲查看设备。"), "")
    instructions, example = prompt.split("## 输出 JSON 骨架", 1)[1].split("```json", 1)
    assert "spatial_continuity 不要求逐镜填写" in instructions
    assert "无需为每镜填写转移表" in instructions
    assert 'support: {"kind":"ground"}' in instructions
    assert "未知或腾空不可标 ground" in instructions
    assert "证据不足时省略，不猜前序" in instructions
    assert "未核实的事件或道具终态不补猜" in instructions
    assert "重复同实例指真正前序正片镜" not in system + prompt
    assert '"spatial_continuity":' in example
    assert '"spatial_transitions":' in example


@pytest.mark.parametrize("model", ["deepseek-v4.1-flash", "doubao-seed-2-1-turbo"])
def test_spatial_binding_hard_rules_are_present_in_both_profiles(model):
    build, system = runtime.resolve_model_prompt_profile(model)
    prompt = append_execution_contract(build("甲查看设备。"), "")
    body = system + prompt
    assert 'state="placed"' in body
    assert "必须同时填已登记的 `space_id`" in body
    assert '`spatial_transitions` 的 `from`/`to` 只能填 `"absent"`、已登记 `space_id` 或 `<space_id>:<region_id>`' in body
    assert '严禁填 `"present"`、`"ground"` 或任何未登记名称' in body
    assert "本镜没有把道具或人物绑定到已登记空间时 `spatial_transitions` 写 `[]`" in body
    assert "`spatial_contract.spaces` 登记的空间必须在其出现的镜头通过 `frame_coverage.space_id`、`frame_layouts.support.id` 或 `frame_assets` 实际绑定" in body
    assert "不得登记空间后全篇写 `coverage=\"unknown\"`" in body
    # 模板 `{{...}}` 必须已被 .format 还原成可读 JSON 片段
    assert 'support={"kind":"ground"}' in body


def test_spatial_binding_code_set_matches_prompt_guard():
    """新增绑定码会改变此指纹：同时更新 prompts/main.md 的空间绑定硬约束。"""
    from step01_script_gen.constraints.world_state import _SPATIAL_BINDING_CODES

    assert _SPATIAL_BINDING_CODES == frozenset({
        "spatial_contract_version_invalid", "spatial_space_invalid", "spatial_region_id_conflict",
        "spatial_space_kind_invalid",
        "spatial_scene_object_unknown", "spatial_ref_unknown", "spatial_coverage_region_unknown",
        "world_asset_unknown", "world_prop_space_unknown", "spatial_transition_endpoint_unknown",
        "world_prop_registry_invalid", "world_prop_registry_duplicate", "world_prop_id_unknown",
    })


def test_spatial_proof_keeps_native_optional_schema_fields():
    shot = SCRIPT_SCHEMA["schema"]["properties"]["shots"]["items"]
    for field in ("spatial_continuity", "spatial_transitions"):
        assert field in shot["properties"]
        assert field not in shot["required"]

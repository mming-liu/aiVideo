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


def test_spatial_proof_keeps_native_optional_schema_fields():
    shot = SCRIPT_SCHEMA["schema"]["properties"]["shots"]["items"]
    for field in ("spatial_continuity", "spatial_transitions"):
        assert field in shot["properties"]
        assert field not in shot["required"]

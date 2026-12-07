# -*- coding: utf-8 -*-
"""S10：角色锚点跳过前镜已丢失/脱落的配饰（2026-12-05 精简方案 A-①）.

现场（run 20261205T152235-36440，镜 17）：角色库 static_features 里有
「斜插一枝步摇」，第 7 镜已写明「步摇落水」，之后每镜 prompt 的角色锚点仍带
该饰物 → 审计 `PROP_CONTINUITY` 与代码注入的静态锚点互锁，修复轮改不掉。

本文件的角色/饰物名来自测试输入（甲/玉佩/发簪），不依赖当前小说。
"""
from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

BANK = {"甲": {"static_features": "面白，戴玉佩，束发"}}


def _apply(shots):
    from tests.step01_script_gen.conftest import make_ctx, make_script
    from step01_script_gen.constraints.role_anchor import RoleAnchorConstraint

    script = make_script(shots)
    RoleAnchorConstraint().apply(make_ctx(script, characters_bank=BANK))
    return script


def _shot(index, prompt, subject="甲"):
    from tests.step01_script_gen.conftest import make_shot
    return make_shot(index=index, prompt=prompt, main_subject=subject)


def test_ornament_lost_in_earlier_shot_is_stripped_from_later_anchor():
    script = _apply([
        _shot(1, "甲抬手，玉佩坠地摔碎"),
        _shot(2, "甲站在船头"),
    ])
    first, second = script["shots"]
    assert "玉佩" in first["prompt"], "丢失发生在首镜，本镜锚点不应被改"
    assert "玉佩" not in second["prompt"]
    assert "[甲: 面白，束发]" in second["prompt"], second["prompt"]


def test_existing_anchor_prefix_is_rewritten_not_duplicated():
    """模型自己写了 `[甲: …玉佩…]` 前缀时，注入点不新增第二块，而是就地剥离."""
    script = _apply([
        _shot(1, "甲抬手，玉佩坠地摔碎"),
        _shot(2, "[甲: 面白，戴玉佩，束发] 甲站在船头"),
    ])
    prompt = script["shots"][1]["prompt"]
    assert prompt.count("[甲:") == 1, prompt
    assert "玉佩" not in prompt, prompt
    assert "面白" in prompt and "束发" in prompt


def test_reacquired_ornament_is_kept_after_recovery_marker():
    script = _apply([
        _shot(1, "甲抬手，玉佩坠地摔碎"),
        _shot(2, "甲俯身捡起玉佩，重新戴上"),
        _shot(3, "甲站在船头"),
    ])
    assert "玉佩" in script["shots"][2]["prompt"], "已明确捡回/戴回后不得再当永久丢失"


def test_unrelated_features_are_not_stripped():
    script = _apply([
        _shot(1, "甲抬手，玉佩坠地摔碎"),
        _shot(2, "甲站在船头"),
    ])
    prompt = script["shots"][1]["prompt"]
    assert "面白" in prompt and "束发" in prompt


def test_no_loss_marker_keeps_the_anchor_intact():
    script = _apply([
        _shot(1, "甲抬手理了理玉佩"),
        _shot(2, "甲站在船头"),
    ])
    assert "玉佩" in script["shots"][1]["prompt"]


def test_hook_is_not_stripped_by_later_shot_losses():
    """hook 是预告位，不参与前镜丢失时间线（不因正片后段丢失而剥锚）."""
    from tests.step01_script_gen.conftest import make_ctx, make_script
    from step01_script_gen.constraints.role_anchor import RoleAnchorConstraint

    hook = {"index": "hook", "prompt": "特写，甲立于船头", "main_subject": "甲"}
    script = make_script([
        _shot(1, "甲抬手，玉佩坠地摔碎"),
        _shot(2, "甲站在船头"),
    ], hook=hook)
    RoleAnchorConstraint().apply(make_ctx(script, characters_bank=BANK))
    assert "玉佩" in script["hook"]["prompt"]


def test_clean_role_anchor_prefixes_accepts_character_bank_object():
    """提交流程传的是 CharacterBank 实例（不是 dict）：确定性同步不得抛 TypeError."""
    from step01_script_gen.constraints.role_anchor import clean_role_anchor_prefixes

    class _Bank:
        _data = {"甲": {"static_features": "面白，束发"}}

        def get_all_identifiers(self):
            return list(self._data)

        def get_character(self, ident):
            return self._data.get(ident)

    script = {"characters": [{"identifier": "甲", "static_features": "面白，束发"}],
              "shots": [{"index": 1, "prompt": "[甲: 面白，束发] 站在船头",
                         "main_subject": "甲"}]}
    changed = clean_role_anchor_prefixes(script, characters_bank=_Bank(),
                                         shot_indices={1})
    assert isinstance(changed, int)

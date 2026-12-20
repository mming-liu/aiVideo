"""步骤 2: 语义审计标准无损迁移兼容校验（fail-closed）单测."""
from __future__ import annotations

from shared import shot_ledger as sl


def test_semantic_standard_compat_accepts_registered_lossless_pair_and_rejects_mismatch(monkeypatch):
    old_std, new_std = next(iter(sl.SEMANTIC_STANDARD_COMPAT_PAIRS))
    monkeypatch.setattr(sl, "current_semantic_standard", lambda script: new_std)
    monkeypatch.setattr("step01_script_gen.audit.audit_prompt_version", lambda director=False: "c63bc810928a")

    # 1. 已登记无损迁移对 + 同 prompt 版本 -> 放行
    assert sl.semantic_standard_compatible(
        {"semantic_standard": old_std, "audit_prompt_version": "c63bc810928a"},
        {},
    ) is True

    # 2. 已登记迁移对但 prompt 版本不一致 -> 拒收（fail-closed）
    assert sl.semantic_standard_compatible(
        {"semantic_standard": old_std, "audit_prompt_version": "different_ver"},
        {},
    ) is False

    # 3. 未登记的旧标准 -> 拒收（fail-closed）
    assert sl.semantic_standard_compatible(
        {"semantic_standard": "0" * 64, "audit_prompt_version": "c63bc810928a"},
        {},
    ) is False

    # 4. 完全匹配 -> 放行
    assert sl.semantic_standard_compatible(
        {"semantic_standard": new_std, "audit_prompt_version": "any"},
        {},
    ) is True


def test_verify_ledger_accepts_registered_compat_pair_and_rejects_unknown():
    old_std, new_std = next(iter(sl.SEMANTIC_STANDARD_COMPAT_PAIRS))
    assert sl.semantic_standard_matches(old_std, new_std) is True
    assert sl.semantic_standard_matches(new_std, new_std) is True
    assert sl.semantic_standard_matches("deadbeef" * 8, new_std) is False

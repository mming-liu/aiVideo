"""R11 WP2: unified read-only chapter context snapshot & lifecycle tests.

Content-agnostic controlled fixtures; zero dependency on `.tmp/` or `output/`.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from shared.character_bank import CharacterBank
from shared.assets_bank import PropAssetsBank
from step01_v2.handoff import (
    CHAPTER_CONTEXT_SCHEMA,
    build_chapter_context_snapshot,
    validate_context_lifecycle_consistency,
)
from step01_v2.production import build_author_user_prompt


class _FakeBank:
    def __init__(self, chars: dict, aliases: dict[str, str]):
        self._chars = chars
        self._aliases = aliases

    def get_all_identifiers(self):
        return list(self._chars.keys())

    def get_character(self, name):
        return self._chars.get(name)

    def get_unique_alias_map(self):
        return dict(self._aliases)


def test_alias_deduplication_in_chapter_context():
    bank = _FakeBank(
        chars={
            "甲": {
                "asset_id": "C01",
                "static_features": "青衫",
                "address_forms": [{"term": "老甲", "by": ""}],
            }
        },
        aliases={"老甲": "甲"},
    )
    prior = {
        "source_binding": {"script_revision": "rev-1"},
        "characters": {
            "老甲": {"alive": True, "present_at_tail": True, "carried_props": ["P01"]},
        },
    }
    ctx = build_chapter_context_snapshot(
        identity={"book_name": "卷一", "book_index": 1, "chapter_index": 2},
        novel_text="正文",
        prior_handoff=prior,
        character_bank=bank,
    )
    assert ctx["schema"] == CHAPTER_CONTEXT_SCHEMA
    assert list(ctx["known_characters"].keys()) == ["甲"]
    assert ctx["lifecycle"]["living_characters"] == ["甲"]
    assert ctx["lifecycle"]["held_props"] == {"P01": "甲"}
    assert ctx["character_address_forms"]["甲"] == [{"term": "老甲", "by": ""}]


def test_deceased_persists_across_absent_chapter_and_flashback_allowed():
    ch1 = {
        "source_binding": {"script_revision": "rev-ch1"},
        "characters": {
            "甲": {"alive": False, "present_at_tail": False},
            "乙": {"alive": True, "present_at_tail": True},
        },
    }
    ch2_absent = {
        "source_binding": {"script_revision": "rev-ch2"},
        "characters": {
            "乙": {"alive": True, "present_at_tail": True},
        },
    }
    ctx = build_chapter_context_snapshot(
        identity={"book_name": "卷一", "book_index": 1, "chapter_index": 3},
        novel_text="第三章正文",
        prior_handoff=ch2_absent,
        prior_history=[ch1],
    )
    assert "甲" in ctx["lifecycle"]["deceased_characters"]
    assert "甲" not in ctx["lifecycle"]["living_characters"]
    assert ctx["prior_handoff_revision"] == "rev-ch2"

    # Present timeline active appearance of deceased character -> rejected
    bad_ir = {
        "actors": [{"id": "a1", "name": "甲"}],
        "shots": [{"index": 1, "timeline": "present", "actors": [{"id": "a1", "state": "alive"}]}],
    }
    issues = validate_context_lifecycle_consistency(bad_ir, ctx)
    assert len(issues) == 1
    assert issues[0]["code"] == "LIFECYCLE_DECEASED_RESURRECTED"
    assert issues[0]["character"] == "甲"

    # Flashback appearance & corpse & verbal mention -> allowed
    ok_ir = {
        "actors": [{"id": "a1", "name": "甲"}],
        "shots": [
            {"index": 1, "timeline": "flashback", "actors": [{"id": "a1", "state": "alive"}]},
            {"index": 2, "timeline": "present", "actors": [{"id": "a1", "state": "corpse"}]},
            {"index": 3, "timeline": "present", "actors": [{"id": "a1", "mentioned_only": True}]},
        ],
    }
    assert validate_context_lifecycle_consistency(ok_ir, ctx) == []


def test_unknown_identity_never_guessed():
    prior = {
        "source_binding": {"script_revision": "rev-1"},
        "characters": {
            "蒙面客": {"alive": True, "identity_status": "unknown"},
        },
    }
    ctx = build_chapter_context_snapshot(
        identity={"book_name": "卷一", "book_index": 1, "chapter_index": 2},
        novel_text="蒙面客未摘面巾。",
        prior_handoff=prior,
    )
    assert ctx["known_characters"]["蒙面客"]["identity_status"] == "unknown"
    assert "蒙面客" in ctx["lifecycle"]["unknown_identities"]


def test_readonly_snapshot_does_not_mutate_bank_files(tmp_path: Path):
    char_path = tmp_path / "characters_bank.json"
    prop_path = tmp_path / "props_bank.json"
    char_path.write_text(
        json.dumps(
            {
                "meta": {"schema_version": 1},
                "characters": {
                    "甲": {"identifier": "甲", "asset_id": "C01", "static_features": "灰衣", "address_forms": []}
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    prop_path.write_text(
        json.dumps(
            {
                "meta": {"schema_version": 1, "total_props": 1, "last_updated_chapter": 1},
                "props": {"玉佩": {"asset_id": "P01", "description": "青玉"}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    char_sha_before = hashlib.sha256(char_path.read_bytes()).hexdigest()
    prop_sha_before = hashlib.sha256(prop_path.read_bytes()).hexdigest()

    cb = CharacterBank(bank_dir=str(tmp_path))
    cb.load(read_only=True)
    pb = PropAssetsBank(bank_dir=str(tmp_path))
    pb.load(read_only=True)
    ctx = build_chapter_context_snapshot(
        identity={"book_name": "卷一", "book_index": 1, "chapter_index": 2},
        novel_text="甲持玉佩入内。",
        character_bank=cb,
        prop_bank=pb,
    )
    # Mutating returned snapshot must not affect banks or disk.
    ctx["known_characters"]["甲"]["static_features"] = "篡改"
    assert cb.get_character("甲")["static_features"] == "灰衣"
    assert hashlib.sha256(char_path.read_bytes()).hexdigest() == char_sha_before
    assert hashlib.sha256(prop_path.read_bytes()).hexdigest() == prop_sha_before


def test_author_prompt_embeds_chapter_context_when_provided():
    ctx = build_chapter_context_snapshot(
        identity={"book_name": "卷一", "book_index": 1, "chapter_index": 2},
        novel_text="正文",
        prior_handoff={
            "source_binding": {"script_revision": "rev-1"},
            "characters": {"甲": {"alive": False}},
        },
    )
    bundle = {
        "plan_sha256": "a" * 64,
        "beats": ["B1：开场"],
        "required_facts": ["F1：事实"],
        "voice_index": [],
    }
    prompt_with = build_author_user_prompt(
        identity={"book_name": "卷一", "book_index": 1, "chapter_index": 2},
        novel_text="正文",
        plan_bundle=bundle,
        chapter_context=ctx,
    )
    prompt_without = build_author_user_prompt(
        identity={"book_name": "卷一", "book_index": 1, "chapter_index": 2},
        novel_text="正文",
        plan_bundle=bundle,
    )
    assert '"chapter_context"' in prompt_with
    assert '"deceased_characters"' in prompt_with
    assert '"chapter_context"' not in prompt_without


def test_bound_history_reads_all_predecessors_and_checks_scope(tmp_path, monkeypatch):
    import pytest
    from step01_script_gen import chapter_handoff
    from step01_v2 import handoff
    from step01_v2.compiler import SpatialIrError

    identity = {"book_name": "卷一", "book_index": 1, "chapter_index": 3}
    for n in (1, 2):
        path = tmp_path / f"chapter_{n:03d}"
        path.mkdir()
        data = {"chapter_index": n, "characters": {"甲": {"alive": False}} if n == 1 else {}}
        (path / handoff.HANDOFF_FILENAME).write_text(json.dumps(data), encoding="utf-8")
        receipt = {"status": "adopted_and_verified", "scope": {**identity, "chapter": n}}
        (path / "step01_adoption.json").write_text(json.dumps(receipt), encoding="utf-8")

    monkeypatch.setattr(chapter_handoff, "ensure_prior_handoff_ready",
                        lambda *a, **kw: {"prior_dir": tmp_path / "chapter_002"})
    monkeypatch.setattr(handoff, "prior_handoff_binding_problems", lambda *a: [])
    current = tmp_path / "chapter_003"
    direct, history = handoff.read_chapter_history(current, identity)
    assert direct.name == "chapter_002"
    assert [h["chapter_index"] for h in history] == [1, 2]
    context = build_chapter_context_snapshot(identity=identity, novel_text="新章", prior_history=history)
    shot = {"frames": {"samples": [{"events": [{"op": "move", "actor_id": "a"}]}]}}
    ir = {"actors": [{"id": "a", "name": "甲"}], "shots": [shot]}
    assert validate_context_lifecycle_consistency(ir, context)[0]["character"] == "甲"
    shot["timeline"] = "earlier_scene"
    assert not validate_context_lifecycle_consistency(ir, context)
    with pytest.raises(SpatialIrError) as err:
        handoff.read_chapter_history(current, {**identity, "book_index": 2})
    assert err.value.code == "HANDOFF_IDENTITY_MISMATCH"

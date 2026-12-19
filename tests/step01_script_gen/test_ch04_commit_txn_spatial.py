import hashlib
import json
from pathlib import Path

from step01_script_gen.constraints import world_state as ws
from step01_script_gen.orchestrator import commit as _commit, persist as _persist, runtime as _mrt


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_extract_assets_and_update_script_defers_save_until_commit(monkeypatch, tmp_path):
    """persist._extract_assets_and_update_script 仅更新内存候选库，不写盘."""
    scenes_file = tmp_path / "scenes_bank.json"
    props_file = tmp_path / "props_bank.json"
    scenes_file.write_text(json.dumps({"scenes": {}}, ensure_ascii=False), encoding="utf-8")
    props_file.write_text(json.dumps({"props": {}}, ensure_ascii=False), encoding="utf-8")
    scenes_sha0 = _sha(scenes_file)
    props_sha0 = _sha(props_file)

    class _FakeSceneBank:
        def __init__(self):
            self.data = {}
            self.saved = False

        def load(self):
            return None

        def register_scene(self, sa, ch):
            self.data[sa["identifier"]] = {**sa, "last_chapter": ch}

        def get_all_identifiers(self):
            return list(self.data.keys())

        def get_scene(self, sid):
            return self.data.get(sid)

        def save(self):
            self.saved = True
            scenes_file.write_text(json.dumps({"scenes": self.data}, ensure_ascii=False), encoding="utf-8")

    class _FakePropBank:
        def __init__(self):
            self.data = {}
            self.saved = False

        def load(self):
            return None

        def register_prop(self, pa, ch):
            self.data[pa["identifier"]] = {**pa, "last_chapter": ch}

        def get_all_identifiers(self):
            return list(self.data.keys())

        def get_prop(self, pid):
            return self.data.get(pid)

        def save(self):
            self.saved = True
            props_file.write_text(json.dumps({"props": self.data}, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(_mrt, "SceneAssetsBank", _FakeSceneBank)
    monkeypatch.setattr(_mrt, "PropAssetsBank", _FakePropBank)
    monkeypatch.setattr(_mrt, "SCENE_ASSET_EXTRACTION_ENABLED", True)
    monkeypatch.setattr(_mrt, "PROP_ASSET_EXTRACTION_ENABLED", True)
    monkeypatch.setattr(_mrt, "NOVEL_CHAPTER", 4)
    monkeypatch.setattr(
        "step01_script_gen.concurrent_extract.extract_assets_concurrent",
        lambda *a, **kw: {
            "scene_assets": [{"identifier": "客栈前堂", "location": "客栈", "wide_desc": "木桌长凳"}],
            "props": [{"identifier": "青瓷茶碗", "category": "器皿", "appearance": "青瓷碗", "consistent_terms": ["茶碗"]}],
        },
    )

    script = {"shots": [{"index": 1, "scene": "客栈前堂", "prompt": "桌上放着青瓷茶碗"}]}
    pending = _persist._extract_assets_and_update_script(script)

    assert _sha(scenes_file) == scenes_sha0
    assert _sha(props_file) == props_sha0
    assert not pending["scene_assets_bank"].saved
    assert not pending["prop_assets_bank"].saved
    assert "客栈前堂" in script["scene_assets"]
    assert "青瓷茶碗" in script["prop_assets"]

    # 仅在显式提交（COMMITTED）时落盘
    pending["scene_assets_bank"].save()
    pending["prop_assets_bank"].save()
    assert _sha(scenes_file) != scenes_sha0
    assert _sha(props_file) != props_sha0


def test_four_banks_unchanged_on_block_and_flushed_on_committed(monkeypatch, tmp_path):
    """BLOCK 终局下四库 SHA-256 全部不变；COMMITTED 终局下 scene/prop 资产库落盘."""
    ch_dir = tmp_path / "chapter_004"
    ch_dir.mkdir(parents=True)
    out_file = ch_dir / "script_result.json"

    chars_file = tmp_path / "characters_bank.json"
    objs_file = tmp_path / "objects_bank.json"
    scenes_file = tmp_path / "scenes_bank.json"
    props_file = tmp_path / "props_bank.json"
    for f, init in (
        (chars_file, {"characters": {}}),
        (objs_file, {"objects": {}}),
        (scenes_file, {"scenes": {}}),
        (props_file, {"props": {}}),
    ):
        f.write_text(json.dumps(init, ensure_ascii=False), encoding="utf-8")

    before = {f.name: _sha(f) for f in (chars_file, objs_file, scenes_file, props_file)}

    class _MemAssetBank:
        def __init__(self, path: Path, payload: dict):
            self.path = path
            self.payload = payload

        def save(self):
            self.path.write_text(json.dumps(self.payload, ensure_ascii=False), encoding="utf-8")

    sa_bank = _MemAssetBank(scenes_file, {"scenes": {"客栈前堂": {"last_chapter": 4}}})
    pa_bank = _MemAssetBank(props_file, {"props": {"青瓷茶碗": {"last_chapter": 4}}})

    monkeypatch.setattr(_mrt, "CHAPTER_DIR", ch_dir)
    monkeypatch.setattr(_mrt, "OUTPUT_FILE", out_file)
    monkeypatch.setattr(_mrt, "NOVEL_CHAPTER", 4)
    monkeypatch.setattr(_mrt, "RULE_VERSION", "v1")
    monkeypatch.setattr(_mrt, "STEP01_AUDIT_SCOPE", "full")
    monkeypatch.setattr(_mrt, "PROMPT_SOURCE_FINGERPRINT", "fp")

    # 1. BLOCK 路径：_record_pre_audit_blocked 不触碰任何全局库
    summary = {"status": "BLOCK", "blocking": []}
    _commit._record_pre_audit_blocked(
        summary,
        revision="rev-block",
        run_id="run-block",
        detail="空间预检失败",
        blocking=[{"code": "world_prop_space_unknown", "severity": "hard", "message": "x"}],
        repair_outcome="spatial_binding_invalid",
    )
    after_block = {f.name: _sha(f) for f in (chars_file, objs_file, scenes_file, props_file)}
    assert after_block == before

    # 2. COMMITTED 路径：_publish_committed_bundle 内统一落盘 scene_assets_bank / prop_assets_bank
    monkeypatch.setattr("shared.quality_gate.collect_kf_gated_issues", lambda q: ([], []))
    monkeypatch.setattr("shared.quality_gate.build_step01_commit_manifest", lambda **kw: {"status": "COMMITTED", "revision": "rev-ok"})
    monkeypatch.setattr("shared.quality_gate.write_step01_commit_manifest", lambda d, m: None)
    monkeypatch.setattr("shared.quality_gate.require_semantic_gate", lambda *a, **kw: None)
    monkeypatch.setattr(_commit, "_sync_adoption_receipt", lambda r, rid: {})
    monkeypatch.setattr("shared.quality_gate.verify_step01_commit_manifest", lambda *a, **kw: None)
    monkeypatch.setattr("step01_script_gen.chapter_handoff.ensure_prior_handoff_ready", lambda *a, **kw: {})
    monkeypatch.setattr("step01_script_gen.chapter_handoff.export_handoff", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr("step01_script_gen.chapter_handoff.episode_index_of", lambda *a, **kw: 4)

    class _FakeTxn:
        def __init__(self, *a, **kw):
            pass

        def begin(self):
            pass

        def commit(self):
            pass

        def rollback(self, *a, **kw):
            return []

    monkeypatch.setattr("shared.publish_txn.PublishTransaction", _FakeTxn)

    script_ok = {"shots": [], "book_name": "测试", "chapter_index": 4}
    manifest, err = _commit._publish_committed_bundle(
        script_ok,
        audit={"status": "PASS"},
        quality={"score": 95},
        plan=None,
        revision="rev-ok",
        run_id="run-ok",
        summary={"audit_status": "PASS"},
        hook_ctx={"scene_assets_bank": sa_bank, "prop_assets_bank": pa_bank},
        prior_handoff_revision=None,
    )
    assert err is None and manifest["status"] == "COMMITTED"
    assert _sha(scenes_file) != before["scenes_bank.json"]
    assert _sha(props_file) != before["props_bank.json"]


def test_world_prop_space_unknown_allows_empty_space_in_unknown_coverage_and_rejects_fabricated():
    """standalone outdoor (coverage=unknown, space_id='') 放行；伪造 space_id 或已入镜空间缺 space_id 仍拦截."""
    base = {
        "spatial_contract": {"version": 1, "spaces": [{"id": "sp_inn", "kind": "area", "regions": [{"id": "z1"}]}]},
        "props": [{"id": "p_bag", "name": "行囊"}],
        "shots": [{
            "index": 1,
            "keyframes": [],
            "frame_layouts": {
                "ff": [{"name": "角色甲", "presence": "present", "on_screen": True, "support": {"kind": "ground"}}],
                "lf": [{"name": "角色甲", "presence": "present", "on_screen": True, "support": {"kind": "ground"}}],
            },
            "frame_coverage": {"ff": {"coverage": "unknown"}, "lf": {"coverage": "unknown"}},
            "frame_assets": {"ff": [], "lf": []},
            "frame_prop_states": {"ff": [{"id": "p_bag", "state": "placed"}], "lf": []},
        }],
    }
    codes_outdoor = [r["code"] for r in ws.spatial_binding_findings(base)]
    assert "world_prop_space_unknown" not in codes_outdoor

    fabricated = json.loads(json.dumps(base))
    fabricated["shots"][0]["frame_prop_states"]["ff"][0]["space_id"] = "s_fabricated"
    assert "world_prop_space_unknown" in [r["code"] for r in ws.spatial_binding_findings(fabricated)]

    partial_missing = json.loads(json.dumps(base))
    partial_missing["shots"][0]["frame_coverage"]["ff"] = {"coverage": "partial", "space_id": "sp_inn"}
    assert "world_prop_space_unknown" in [r["code"] for r in ws.spatial_binding_findings(partial_missing)]


def test_repair_linked_spatial_bindings_normalizes_placed_with_holder_to_held():
    """穿戴/手持道具误标 placed+holder 时，repair_linked_spatial_bindings 归一为 held，消除误报."""
    doc = {
        "spatial_contract": {"version": 1, "spaces": [{"id": "sp_inn", "kind": "area", "regions": [{"id": "z1"}]}]},
        "props": [{"id": "p_badge", "name": "腰牌"}, {"id": "p_cup", "name": "茶碗"}],
        "shots": [
            {
                "index": 1,
                "keyframes": [],
                "frame_layouts": {
                    "ff": [{"name": "角色甲", "presence": "present", "on_screen": True, "support": {"id": "sp_inn", "region_id": "z1"}}],
                    "lf": [{"name": "角色甲", "presence": "present", "on_screen": True, "support": {"id": "sp_inn", "region_id": "z1"}}],
                },
                "frame_coverage": {
                    "ff": {"coverage": "partial", "space_id": "sp_inn", "included_regions": ["z1"]},
                    "lf": {"coverage": "partial", "space_id": "sp_inn", "included_regions": ["z1"]},
                },
                "frame_assets": {"ff": ["sp_inn"], "lf": ["sp_inn"]},
                "frame_prop_states": {
                    "ff": [
                        {"id": "p_badge", "state": "placed", "holder": "角色甲", "space_id": "sp_inn", "region_id": "z1"},
                        {"id": "p_cup", "state": "placed", "space_id": "sp_inn", "region_id": "z1"},
                    ],
                    "lf": [
                        {"id": "p_badge", "state": "placed", "holder": "角色甲", "space_id": "sp_inn", "region_id": "z1"},
                        {"id": "p_cup", "state": "placed", "space_id": "sp_inn", "region_id": "z1"},
                    ],
                },
            },
            {
                "index": 2,
                "spatial_continuity": {"mode": "continuous", "prev_shot": 1},
                "keyframes": [],
                "frame_layouts": {"ff": [], "lf": []},
                "frame_coverage": {
                    "ff": {"coverage": "partial", "space_id": "sp_inn", "included_regions": ["z1"]},
                    "lf": {"coverage": "partial", "space_id": "sp_inn", "included_regions": ["z1"]},
                },
                "frame_assets": {"ff": ["sp_inn"], "lf": ["sp_inn"]},
                "frame_prop_states": {"ff": [], "lf": []},
            },
        ],
    }
    before_codes = [f["code"] for f in ws.replay_world_state(doc)["findings"]]
    assert "world_placed_prop_missing" in before_codes

    changes = ws.repair_linked_spatial_bindings(doc)
    assert any(c.get("field") == "frame_prop_states.state" and c.get("entity") == "p_badge" and c.get("to") == "held" for c in changes)
    assert doc["shots"][0]["frame_prop_states"]["ff"][1]["state"] == "placed"
    after_codes = [f["code"] for f in ws.replay_world_state(doc)["findings"]]
    assert "world_placed_prop_missing" not in after_codes

"""Read-only batch offline replay over .tmp/scratch/step01-chain-ch01-04-* CP2 snapshots."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from shared.character_bank import CharacterBank  # noqa: E402
from step01_script_gen.character_identity import reconcile_candidate_characters_with_bank  # noqa: E402
from step01_script_gen.constraints import world_state as ws  # noqa: E402
from step01_script_gen.orchestrator.commit import assess_duration_budget  # noqa: E402


def _count_transitions(script: dict) -> int:
    return sum(len(s.get("spatial_transitions") or []) for s in (script.get("shots") or []) if isinstance(s, dict))


def replay_cp2_file(cp2_path: Path) -> dict:
    raw = json.loads(cp2_path.read_text(encoding="utf-8"))
    orig = raw.get("script") if isinstance(raw.get("script"), dict) else raw
    work = copy.deepcopy(orig)

    before_bind = len(ws.spatial_binding_findings(orig))
    before_adm = sum(1 for r in ws.spatial_admission_findings(orig) if r.get("severity") == "hard")
    before_trs = _count_transitions(orig)

    changes = ws.repair_linked_spatial_bindings(work)
    idempotent = ws.repair_linked_spatial_bindings(work) == []
    after_bind = len(ws.spatial_binding_findings(work))
    after_adm = sum(1 for r in ws.spatial_admission_findings(work) if r.get("severity") == "hard")
    after_trs = _count_transitions(work)

    budget = assess_duration_budget(work, max_sec=170.0)
    mem_bank = CharacterBank(str(cp2_path.parent / "_nonexistent_mem_bank.json"))
    for c in (work.get("characters") or []):
        if isinstance(c, dict) and c.get("identifier"):
            mem_bank.register_character(
                c["identifier"], c.get("static_features", ""), c.get("dynamic_features", ""),
                1, address_forms=list(c.get("address_forms") or []),
            )
    _, roster_diff = reconcile_candidate_characters_with_bank(work, list(work.get("characters") or []), mem_bank)

    return {
        "sample": str(cp2_path.relative_to(cp2_path.parents[6])) if len(cp2_path.parents) > 6 else cp2_path.name,
        "bind": f"{before_bind}->{after_bind}",
        "adm_hard": f"{before_adm}->{after_adm}",
        "trs": f"{before_trs}->{after_trs}",
        "changes": len(changes),
        "idempotent": idempotent,
        "dur_feasible": budget["feasible"],
        "total_sec": budget["total_sec"],
        "unreg_missing": roster_diff.get("unregistered_missing") or [],
    }


def main(scratch_root: Path | None = None) -> int:
    root = scratch_root or next(
        (p / ".tmp/scratch" for p in (_REPO_ROOT, *_REPO_ROOT.parents) if (p / ".tmp/scratch").is_dir()),
        _REPO_ROOT / ".tmp/scratch",
    )
    cp2s = sorted(root.glob("step01-chain-ch01-04-*/**/cp_CP2_CANDIDATE_GENERATED.json"))
    rows = [replay_cp2_file(p) for p in cp2s]
    print(json.dumps({"count": len(rows), "rows": rows}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Reparse an existing final audit response without another model call.

必须显式指定目标：`--path` 指向审计文件，或 `--chapter-dir` 指向章目录（取其中 `step01_audit.json`）。
不再自动选择任何章节，避免无参数时误选当前正式章。

输出默认写入隔离候选 `.tmp/reparse_final_audit/<路径哈希>/step01_audit.json`，输入文件只读。
`--out` 可指定候选根（`.tmp/reparse_final_audit`）之下的路径，解析后越界即拒绝。正式产物的更新须走既有提交机制
（`step01_commit` 摘要保护），本工具不提供原位写回。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.json_io import atomic_dump_json  # noqa: E402
from step01_script_gen.audit import _parse_issues_with_status  # noqa: E402
from step01_script_gen.quality_issues import Issue  # noqa: E402

CANDIDATE_ROOT = ROOT / ".tmp" / "reparse_final_audit"


def resolve_target(path: str = "", chapter_dir: str = "") -> Path:
    if path:
        return Path(path)
    if chapter_dir:
        return Path(chapter_dir) / "step01_audit.json"
    raise SystemExit("必须指定 --path 或 --chapter-dir（不再自动选择章节）")


def default_out(target: Path) -> Path:
    digest = hashlib.sha256(str(target.resolve()).encode("utf-8")).hexdigest()[:12]
    return CANDIDATE_ROOT / digest / "step01_audit.json"


def checked_out(out: Path, target: Path) -> Path:
    """解析输出路径并校验边界：必须严格位于隔离候选根之下，且不得等于输入。

    解析后再判断（跟随 `..` 与符号链接），因此无法借相对路径逃逸到正式树。
    """
    cand_root = CANDIDATE_ROOT.resolve()
    resolved = out.resolve()
    if resolved == target.resolve():
        raise SystemExit("--out 不得与输入审计文件相同（输入只读）")
    if resolved == cand_root:
        raise SystemExit("--out 必须是候选根下的文件，不能是候选根本身")
    try:
        resolved.relative_to(cand_root)
    except ValueError:
        raise SystemExit("--out 必须位于隔离候选根 %s 之下，拒绝写入：%s" % (cand_root, resolved)) from None
    return resolved


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--path", default="", help="step01_audit.json 路径（只读输入）")
    ap.add_argument("--chapter-dir", default="", help="章目录（取其中 step01_audit.json）")
    ap.add_argument("--out", default="", help="候选输出路径（默认 .tmp/reparse_final_audit/...）")
    args = ap.parse_args(argv)

    path = resolve_target(args.path, args.chapter_dir)
    if not path.is_file():
        raise SystemExit("审计文件不存在: %s" % path)
    out = checked_out(Path(args.out) if args.out else default_out(path), path)

    payload = json.loads(path.read_text(encoding="utf-8"))
    parsed, status = _parse_issues_with_status(payload.get("raw_response", ""))
    issues = []
    for item in parsed:
        severity_raw = str(item.get("severity") or "").strip().lower()
        impact = str(item.get("impact") or "")
        severity = "visual_risk" if severity_raw == "blocking" or impact.lower().startswith("blocking") else "advisory"
        shot_id = item.get("shot_id")
        issues.append(Issue(
            code=f"model_audit_{item.get('code') or 'issue'}",
            severity=severity,
            message=f"{impact}；建议：{item.get('minimal_fix') or ''}",
            shot_id=str(shot_id) if shot_id is not None else None,
            frame_id=str(item.get("frame_id") or ""),
            entity_id=str(item.get("entity_id") or ""),
            field_path=str(item.get("field_path") or ""),
            evidence=str(item.get("evidence") or ""),
            repairable=True,
        ).to_dict())
    payload["status"] = status
    payload["issues"] = issues
    if status == "ok":
        payload["error"] = ""
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_dump_json(out, payload, ensure_ascii=False, indent=2)
    print("candidate:", out)
    print(status, len(issues))
    for item in issues:
        print(item["severity"], item["shot_id"], item["frame_id"], item["message"])
    return 0 if status == "ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())

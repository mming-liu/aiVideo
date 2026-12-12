"""Compile one explicitly supplied JSON slice to stdout; no filesystem writes."""
import argparse
import json
import sys
from pathlib import Path

from .compiler import SpatialIrError, compile_slice


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--plan", type=Path, help="Frozen plan JSON for a Phase 2 chapter")
    args = parser.parse_args()
    try:
        source = json.loads(args.input.read_text(encoding="utf-8-sig"))
        if args.plan:
            from .chapter import compile_chapter

            result = compile_chapter(source, json.loads(args.plan.read_text(encoding="utf-8-sig")))
        else:
            result = compile_slice(source)
    except SpatialIrError as exc:
        print(json.dumps({"status": "BLOCK", "error": exc.as_dict()}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, UnicodeError, ValueError) as exc:
        print(json.dumps({"status": "BLOCK", "error": {"code": "INPUT_ERROR", "message": str(exc)}},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

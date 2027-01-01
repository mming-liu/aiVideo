"""Read-only boundary for independently reviewed placement in native readback.

An archived successful model response is revalidated against the complete
candidate, frozen plan and original text. No path or review context is taken
from the IR or the projection.
"""
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .source_placement import _fail
from .source_placement_review import (
    REVIEW_PHASE, REVIEW_SCHEMA, build_review_batch, review_prompt, reviewed_projection_context,
)

REVIEW_FIELD = "director_source_placement_review"


def requires_placement_review(source):
    """Recognize explicit typed inputs; ordinary IR retains the original path."""
    if not isinstance(source, dict):
        return False
    if "illustrations" in source:
        return True
    initial = source.get("initial")
    actors = initial.get("actors", {}) if isinstance(initial, dict) else {}
    if isinstance(actors, dict) and any(v == {"state": "unestablished"} for v in actors.values()):
        return True
    for shot in source.get("shots") or []:
        if not isinstance(shot, dict):
            continue
        frames = shot.get("frames")
        if not isinstance(frames, dict):
            continue  # Director IR/1 uses its legacy list of frames.
        first = frames.get("first")
        if not isinstance(first, dict):
            continue
        if any(isinstance(v, dict) and ("placement" in v or v.get("op") == "establish")
               for v in first.get("events") or []):
            return True
    return False


def verify_projection_receipt(source, plan, novel, *, ledger, receipt):
    """Proof supplied by the projection is only an archive identifier, not trust."""
    if not requires_placement_review(source):
        if receipt is not None:
            _fail("Ordinary IR must not carry an unrelated placement receipt")
        return None
    if not isinstance(receipt, dict) or not isinstance(receipt.get("call_id"), str):
        _fail("Native placement projection requires its independent archived receipt")
    context = reviewed_projection_context(source, plan, novel, ledger, receipt["call_id"])
    if receipt != context:
        _fail("Native placement projection receipt differs from the verified archive")
    return context


def committed_placement_context(source, plan, directory, accepted):
    """Reconstruct from the configured original and scope-derived chapter ledger."""
    receipt = accepted.get(REVIEW_FIELD)
    if not requires_placement_review(source):
        if receipt is not None:
            _fail("Unexpected placement receipt on ordinary committed IR")
        return None
    from shared.chapter_reader import extract_section
    from shared.config import resolve_novel_file
    identity = source.get("identity") or {}
    chapter = identity.get("chapter_index")
    if type(chapter) is not int or chapter <= 0:
        _fail("Missing reviewed source chapter identity")
    novel = extract_section(resolve_novel_file(), chapter, analyze_scenes=False)
    return native_placement_archive(novel, directory).context(source, plan, receipt=receipt)



_LOOKUP = object()


@dataclass(frozen=True)
class PlacementReviewArchive:
    """Trusted caller-supplied original and runtime ledger, never an author payload.

    Lookup is read-only: the native pipeline cannot silently initiate an audit.
    Each compilation re-authenticates the entire archive and exact candidate.
    """
    novel: str
    ledger: Path

    def context(self, source, plan, *, receipt=_LOOKUP):
        typed = requires_placement_review(source)
        if typed:
            try:
                if self.ledger.resolve(strict=True) != self.ledger.absolute():
                    _fail("Native review ledger must not redirect outside its trusted runtime")
            except OSError:
                _fail("Native review ledger is unavailable")
        if receipt is not _LOOKUP:
            return verify_projection_receipt(source, plan, self.novel, ledger=self.ledger, receipt=receipt)
        if not typed:
            return None
        batch = build_review_batch(source, plan, self.novel)
        prompt_sha = hashlib.sha256(review_prompt(batch, source, self.novel).encode("utf8")).hexdigest()
        try:
            rows = [json.loads(line) for line in self.ledger.read_text(encoding="utf-8-sig").splitlines()
                    if line.strip()]
            matches = [row for row in rows if row.get("schema") == REVIEW_SCHEMA
                       and row.get("phase") == REVIEW_PHASE and row.get("prompt_sha256") == prompt_sha
                       and row.get("ok") is True and row.get("archived") is True
                       and row.get("truncated") is False and row.get("finish_reason") == "stop"]
        except (OSError, ValueError, TypeError, AttributeError):
            _fail("Native placement requires a readable scope-bound review ledger")
        if len(matches) != 1:
            _fail("Native placement needs one unambiguous exact archived review")
        return reviewed_projection_context(source, plan, self.novel, self.ledger, matches[0].get("call_id"))


def compile_archive_bound(source, plan, *, archive=None, receipt=_LOOKUP):
    """Native compile boundary. Without a trusted archive, typed IR fails closed."""
    from .chapter import _compile
    if archive is None:
        if receipt is not _LOOKUP and receipt is not None:
            _fail("A projection receipt without a trusted archive cannot authorize compilation")
        return _compile(source, plan)
    if not isinstance(archive, PlacementReviewArchive):
        _fail("Native placement requires a trusted runtime archive")
    return _compile(source, plan, _placement_review=archive.context(source, plan, receipt=receipt))


def native_placement_archive(novel, directory):
    """Resolve exact chapter runtime, including episodes whose calls use parent ledger."""
    from shared.paths import chapter_runtime_dir_at
    from step01_script_gen.chapter_handoff import episode_index_of

    directory = Path(directory).resolve()
    chapter_dir = directory.parent if episode_index_of(directory) is not None else directory
    return PlacementReviewArchive(novel, chapter_runtime_dir_at(chapter_dir) / "step01_calls.jsonl")

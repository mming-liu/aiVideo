# -*- coding: utf-8 -*-
"""production_context - 从 step01 采纳凭据建立后续阶段的运行上下文（P02 单源）.

**为什么需要它**：正式章节目录在 `output/<小说>/part_NN_<部>/chapter_NNN`，而
`.env.content` 的 `OUTPUT_BASE` 默认是 `./output`；`DURATION_*` 在
`shared/config.py` 里是 **import 期求值**的常量，`shared/quality_gate.py` 又用
它们核 `step01_commit.json` 里的 `duration_band`。两者任一不一致，下游阶段会在
`_require_duration_band` 处被判 `duration_band mismatch`——而错误信息只会说
"re-run the upstream stage"（重跑上游同样会失败，因为上游其实没问题）。

本模块把"采纳时到底用了哪套输出根/时长合同/章部范围"变成**机器可读的输入**：

1. :func:`load_receipt` 读 `step01_adoption.json`（schema=step01.formal_adoption/1）；
2. :func:`apply_context` 在 **import 任何阶段模块之前** 把 `OUTPUT_BASE` /
   `NOVEL_*` / `BOOK_*` / `DURATION_*` / `HOOK_ENABLED` 写进 `os.environ`；
3. :func:`verify` 用正式入口（`shared.quality_gate.require_step01_upstream`）
   核提交清单、三份产物摘要与 revision，并核对 `shared.paths` 解析出的章目录
   确实是被采纳的那个（不按"最新目录"猜）；
4. `--run` 把同一套 env 交给子进程——子进程是全新解释器，import 顺序天然正确。

典型用法::

    # 只核上下文（零模型调用、零写入）
    python tools/production_context.py --receipt <正式章>/step01_adoption.json

    # 写运行记录（P01—P14 进度表 + 已验证身份）
    python tools/production_context.py --receipt ... --write-record

    # 带着正确的 OUTPUT_BASE / 时长合同跑下游阶段
    python tools/production_context.py --receipt ... --run -- python step02a_frame_gen/main.py --shots 1

失败语义：凭据不可读/字段缺失 -> 退出码 3；身份或摘要不符、import 顺序违反了
"env 先于 shared.config" -> 退出码 2。任一失败都**不**写记录、不启动子进程。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:                     # 供 ~python tools/xxx.py~ 直接运行
    sys.path.insert(0, str(ROOT))

RECEIPT_SCHEMA = "step01.formal_adoption/1"
RECORD_SCHEMA = "production.run_context/1"
DEFAULT_PHASES = ("P01", "P02", "P03", "P04", "P05", "P06", "P07",
                  "P08", "P09", "P10", "P11", "P12", "P13", "P14")

#: 必须与采纳时一致的环境键。**只放"会改变下游判定"的键**：模型/通道选择
#: （IMAGE_PROVIDER / VIDEO_PROVIDER / TTS_PROVIDER / VIDEO_REFERENCE_MODE）
#: 属于"本次实际调用"的事实，应在费用关口核对，不在此处静默覆盖。
CONTEXT_ENV_KEYS = (
    "OUTPUT_BASE", "NOVEL_NAME", "BOOK_INDEX", "BOOK_NAME", "NOVEL_CHAPTER",
    "HOOK_ENABLED",
    "DURATION_MIN_SEC", "DURATION_MAX_SEC",
    "DURATION_TARGET_MIN_SEC", "DURATION_TARGET_MAX_SEC",
    "VOICE_ADAPTATION_ENABLED",
)

#: 凭据里 `effective_config` 允许携带的键（其余忽略并记入 ignored_keys）。
CONFIG_KEYS = ("HOOK_ENABLED", "DURATION_MIN_SEC", "DURATION_MAX_SEC",
               "DURATION_TARGET_MIN_SEC", "DURATION_TARGET_MAX_SEC",
               "VOICE_ADAPTATION_ENABLED")


#: ~shared.config.duration_band()~ 的键名与 env 键名不同，比较时按这张表换算
#: （写死对应关系，避免"两个地方各自拼一遍 key"——拼错就会把合法上下文判成不符）。
_BAND_ENV_TO_KEY = {
    "DURATION_MIN_SEC": "min",
    "DURATION_MAX_SEC": "max",
    "DURATION_TARGET_MIN_SEC": "target_min",
    "DURATION_TARGET_MAX_SEC": "target_max",
}


class ContextError(RuntimeError):
    """上下文不可用（带稳定 code，供 CLI 退出码与记录使用）。"""

    def __init__(self, code: str, message: str, **fields):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.fields = dict(fields)

    def payload(self) -> dict:
        return {"code": self.code, "message": self.message, **self.fields}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 1) 凭据
# ---------------------------------------------------------------------------
def validate_receipt(raw, *, path: str = "") -> dict:
    """**不落盘**的结构校验：入参是已解析的凭据字典，身份核对仍在 :func:`verify`.

    分成"读盘"与"校验"两步，是为了让**写凭据的一方**能在写之前就把结构验完：
    先写 `.tmp` 再验证、失败再删掉，会在失败路径上产生一次删除——在带删除审计的
    环境里这次删除会顶替掉真正的错误（进程被审计中断，看到的是"退出码 1"
    而不是"凭据第几个字段不对"）。2026-11-14 在 47 条用例上实测到过这种遮蔽。
    """
    if not isinstance(raw, dict):
        raise ContextError("receipt_not_object", "采纳凭据不是 JSON 对象", path=path)
    if str(raw.get("schema") or "") != RECEIPT_SCHEMA:
        raise ContextError("receipt_schema_mismatch",
                           "采纳凭据 schema 不是 %s：%r" % (RECEIPT_SCHEMA, raw.get("schema")),
                           path=path)
    status = str(raw.get("status") or "")
    if status != "adopted_and_verified":
        raise ContextError("receipt_not_adopted",
                           "采纳凭据 status 不是 adopted_and_verified：%r" % status,
                           path=path)
    for key in ("formal_chapter", "output_base_override", "script_revision", "scope"):
        if not raw.get(key):
            raise ContextError("receipt_field_missing", "采纳凭据缺字段 %s" % key,
                               path=path, field=key)
    if not isinstance(raw.get("scope"), dict):
        raise ContextError("receipt_field_invalid", "scope 不是对象", path=path)
    if not isinstance(raw.get("formal_sha256"), dict) or \
            not raw["formal_sha256"].get("script_result.json"):
        raise ContextError("receipt_field_missing",
                           "采纳凭据缺 formal_sha256['script_result.json']", path=path)
    return raw


def load_receipt(path) -> dict:
    """读并校验采纳凭据；只做**结构**校验，身份核对在 :func:`verify` 里."""
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ContextError("receipt_unreadable", "采纳凭据不可读：%s" % exc,
                           path=str(p)) from exc
    except json.JSONDecodeError as exc:
        raise ContextError("receipt_not_json", "采纳凭据不是合法 JSON：%s" % exc,
                           path=str(p)) from exc
    validate_receipt(raw, path=str(p))
    raw["_receipt_path"] = str(p)
    raw["_receipt_sha256"] = _sha256_file(p)
    return raw


def context_env(receipt: dict) -> dict:
    """凭据 -> 应生效的环境变量（全部为字符串，值来自凭据而非当前 .env）."""
    scope = receipt["scope"]
    env = {
        "OUTPUT_BASE": str(receipt["output_base_override"]),
        "NOVEL_NAME": str(scope.get("novel") or ""),
        "BOOK_INDEX": str(scope.get("book_index") or 1),
        "BOOK_NAME": str(scope.get("book_name") or ""),
        "NOVEL_CHAPTER": str(scope.get("chapter") or 1),
    }
    cfg = receipt.get("effective_config") or {}
    if isinstance(cfg, dict):
        for key in CONFIG_KEYS:
            if cfg.get(key) is not None:
                env[key] = str(cfg[key])
    return env


def apply_context(receipt: dict) -> dict:
    """把上下文写进 `os.environ`（幂等）.

    **必须在 import** `shared.config` / `shared.paths` / 任何阶段模块**之前**调用：
    `shared/config.py` 的 `DURATION_*` 是 import 期常量，晚于 import 的写入对
    已经加载的模块无效（:func:`verify` 会显式检出这种情形）。
    """
    env = context_env(receipt)
    previous = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    changed = {k: (previous[k], env[k]) for k in env if previous[k] != env[k]}
    return {"applied": env, "previous": previous, "changed": changed}


# ---------------------------------------------------------------------------
# 2) 核验（正式入口）
# ---------------------------------------------------------------------------
def _same_path(a, b) -> bool:
    if not a or not b:
        return False
    try:
        pa = Path(a).resolve()
        pb = Path(b).resolve()
    except OSError:
        return False
    return os.path.normcase(str(pa)) == os.path.normcase(str(pb))


def verify(receipt: dict, *, apply: bool = True,
           allow_rule_source_drift: bool = False) -> dict:
    """核验当前进程上下文确实指向被采纳的那一章（fail-closed）.

    检查项：env 与凭据一致 -> `shared.paths` 解析出的章目录 == `formal_chapter`
    -> `script_result.json` 的 SHA-256 与 revision -> 语义门 + 提交清单
    （`require_step01_upstream`）。任一项失败抛 :class:`ContextError`。

    `allow_rule_source_drift=True`：**只给差异复核用**。跳过语义门里「规则源指纹
    必须等于当前源码」那一步（`require_semantic_gate` 会直接拒收），改为只核提交
    清单（`verify_step01_commit_manifest`：摘要 / revision / 章号 / 时长带仍然逐项
    核对）。`tools/diff_step01_gate.py` 要评估的正是「当前规则与产物记录不一致」，
    用默认严格入口会先被指纹检查挡下。默认 False，生产路径行为不变。
    """
    if apply:
        apply_context(receipt)

    # import 顺序守卫：shared.config 若在本进程里已被先行 import，其 DURATION_* 是
    # 旧值——此时 gate 会用错的时长带核 manifest，报出来的却是"上游要重跑"。
    from shared import config as _cfg
    want_band = {_BAND_ENV_TO_KEY[k]: float(v)
                 for k, v in context_env(receipt).items() if k in _BAND_ENV_TO_KEY}
    have_band = _cfg.duration_band()
    if want_band and any(float(have_band[k]) != v for k, v in want_band.items()):
        raise ContextError(
            "import_order_violation",
            "shared.config 已按旧环境求值，DURATION_* 常量与本凭据不符："
            "current=%r expected=%r；请在 import 阶段模块之前调用 apply_context()，"
            "或改用本工具的 --run 启动子进程" % (have_band, want_band),
            current=have_band, expected=want_band)

    from shared.paths import chapter_dir
    from shared.plan_cache import PlanCacheError, load_script_plan
    from shared.quality_gate import (require_step01_upstream,
                                     verify_step01_commit_manifest)

    ch = Path(chapter_dir())
    if not _same_path(ch, receipt["formal_chapter"]):
        raise ContextError("chapter_dir_mismatch",
                           "shared.paths 解析到 %s，但凭据的正式目录是 %s"
                           % (ch, receipt["formal_chapter"]),
                           resolved=str(ch), expected=str(receipt["formal_chapter"]))
    if "snapshots" in Path(receipt["formal_chapter"]).parts or str(receipt["formal_chapter"]).lower().endswith(".zip"):
        raise ContextError("invalid_formal_chapter_path",
                           "凭据指向备份或快照路径而非正式章节目录: %s" % receipt["formal_chapter"])

    script_path = ch / "script_result.json"
    if not script_path.exists():
        raise ContextError("script_missing", "正式 script_result.json 不存在",
                           path=str(script_path))
    actual_sha = _sha256_file(script_path)
    expected_sha = str((receipt.get("formal_sha256") or {}).get("script_result.json") or "")
    if actual_sha != expected_sha:
        raise ContextError("script_digest_mismatch",
                           "script_result.json 与采纳凭据的摘要不符（正式产物被改动？）",
                           expected=expected_sha, actual=actual_sha)

    try:
        script = json.loads(script_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContextError("script_unreadable", "正式 script_result.json 不可读：%s" % exc) from exc

    revision = str(script.get("script_revision") or "")
    if revision != str(receipt["script_revision"]):
        raise ContextError("revision_mismatch", "script_revision 与凭据不符",
                           expected=str(receipt["script_revision"]), actual=revision)

    expected_chapter = int((receipt.get("scope") or {}).get("chapter") or 0) or None
    if expected_chapter is not None and script.get("chapter_index") is not None:
        if int(script["chapter_index"]) != expected_chapter:
            raise ContextError("script_chapter_mismatch",
                               "script_result.json 的 chapter_index=%r 与凭据第 %d 章不符"
                               % (script.get("chapter_index"), expected_chapter))
    try:
        if allow_rule_source_drift:
            # 差异复核：只核提交清单（不含「规则源指纹必须等于当前源码」那一步）
            manifest = verify_step01_commit_manifest(
                ch, script, stage="step01", expected_chapter=expected_chapter)
        else:
            manifest = require_step01_upstream(ch, script, stage="step01",
                                               expected_chapter=expected_chapter)
    except Exception as exc:                                  # noqa: BLE001 - 统一成 code
        raise ContextError("upstream_gate_failed", "step01 准入未通过：%s" % exc) from exc

    if manifest.get("plan_cache_required"):
        try:
            load_script_plan(ch, script, scope=receipt.get("scope"),
                             script_revision=revision, commit_manifest=manifest)
        except PlanCacheError as exc:
            raise ContextError("plan_cache_invalid", "计划缓存核验未通过：%s" % exc) from exc

    timeline = script.get("timeline") or []
    ctx_out = {
        "chapter_dir": str(ch),
        "script_sha256": actual_sha,
        "script_revision": revision,
        "commit_status": str(manifest.get("status") or ""),
        "commit_run_id": str(manifest.get("run_id") or ""),
        "duration_band": manifest.get("duration_band"),
        "blocking_count": manifest.get("blocking_count"),
        "body_shots": len(script.get("shots") or []),
        "hook_present": bool(isinstance(script.get("hook"), dict) and script["hook"].get("prompt")),
        "total_duration": script.get("total_duration"),
        "timeline_entries": len(timeline),
    }
    from shared.publish_txn import check_stale_prior_handoff
    stale = check_stale_prior_handoff(ch, manifest)
    if stale is not None:
        import warnings as _warnings
        _warnings.warn(stale["message"], UserWarning, stacklevel=2)
        ctx_out["warnings"] = [stale]
    return ctx_out


# ---------------------------------------------------------------------------
# 3) 运行记录
# ---------------------------------------------------------------------------
def default_record_path(receipt: dict) -> Path:
    """运行记录落在正式章目录的 `_production/` 子目录.

    **不放在章目录顶层**：`step02b_video_gen.main.production_snapshot` 会把章目录
    顶层的 `*.json/*.log/*.mp4/*.srt` 纳入"正式产物是否被动过"的逐文件摘要，
    运行记录本身不该出现在那份对比里。
    """
    return Path(receipt["formal_chapter"]) / "_production" / "run_context.json"


def build_record(receipt: dict, verified: dict, *, phases: "dict | None" = None,
                 extra: "dict | None" = None) -> dict:
    env = context_env(receipt)
    record = {
        "schema": RECORD_SCHEMA,
        "created_at": _now(),
        "receipt": {"path": receipt["_receipt_path"],
                    "sha256": receipt["_receipt_sha256"],
                    "source_run_id": receipt.get("source_run_id")},
        "formal_chapter": verified["chapter_dir"],
        "script_revision": verified["script_revision"],
        "scope": dict(receipt.get("scope") or {}),
        "effective_config": {k: env[k] for k in CONTEXT_ENV_KEYS if k in env},
        "verification": {
            "script_sha256": verified["script_sha256"],
            "commit_status": verified["commit_status"],
            "commit_run_id": verified["commit_run_id"],
            "duration_band": verified["duration_band"],
            "blocking_count": verified["blocking_count"],
            "gate": "passed",
            "model_sends": 0,
        },
        "script_facts": {
            "body_shots": verified["body_shots"],
            "hook_present": verified["hook_present"],
            "total_duration": verified["total_duration"],
            "timeline_entries": verified["timeline_entries"],
        },
        "phases": dict(phases or {k: "pending" for k in DEFAULT_PHASES}),
        "limitations": list(receipt.get("limitations") or []),
    }
    if extra:
        record.update(extra)
    return record


def write_record(path, record: dict) -> Path:
    """原子写（先写 .tmp 再 replace）：半个 JSON 比没有记录更危险."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


def load_record(path) -> "dict | None":
    p = Path(path)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None




# ---------------------------------------------------------------------------
# 5) 门禁离线重签（S10R：零模型调用）
# ---------------------------------------------------------------------------
REFRESH_SCHEMA = "step01.gate_refresh/1"
HANDOFF_FILENAME = "chapter_handoff_state.json"
REFRESH_ARTIFACTS = ("step01_quality.json", "step01_audit.json",
                     "step01_commit.json", "step01_adoption.json",
                     HANDOFF_FILENAME)


def _staging_root() -> Path:
    """可写的暂存根：优先用调用方给的（沙箱里由上层预建），否则临时目录."""
    env = os.environ.get("PRODUCTION_CONTEXT_STAGING")
    if env:
        root = Path(env)
        root.mkdir(parents=True, exist_ok=True)
        return root
    import tempfile
    return Path(tempfile.mkdtemp(prefix="pc_stage_"))


def _chapter_rel(chapter_dir: Path, output_base=None) -> Path:
    """章目录相对**输出根**的路径（暂存时保持同构，质量门按 OUTPUT_BASE 读取同一位置）.

    输出根由收据的 ``output_base_override`` 给出（正式章与候选各自的根），不依赖目录名
    是否叫 ``output``；给了根但章目录不在其下时，才退回旧的字面量推断。
    """
    if output_base is not None:
        try:
            return Path(chapter_dir).resolve().relative_to(Path(output_base).resolve())
        except ValueError:
            pass
    parts = list(Path(chapter_dir).parts)
    try:
        i = parts.index("output")
    except ValueError:
        return Path(Path(chapter_dir).name)
    return Path(*parts[i + 1:])


def _read_novel_text(chapter: int, novel_file: "str | None") -> str:
    """读本章原文；**禁用场景分析**（该分析会真实调用文本模型，违反 model_sends=0）.

    `shared.chapter_reader._analyzing_scenes` 是既有的防递归守卫：置 True 时
    `_get_chapter_scenes` 直接返回空分析、不调用模型、不写缓存；而
    `filter_section_by_chapter` 当前只记录分析结果、不过滤正文（见其 docstring），
    因此原文与有缓存时一致。
    """
    import shared.chapter_reader as chapter_reader
    import step01_script_gen.main as step01_main

    previous = chapter_reader._analyzing_scenes
    chapter_reader._analyzing_scenes = True
    try:
        if novel_file:
            return step01_main.read_chapter(novel_file, chapter=chapter)
        return step01_main.read_chapter(chapter=chapter)
    finally:
        chapter_reader._analyzing_scenes = previous


def _stage_chapter(receipt: dict) -> tuple[Path, Path, dict]:
    """把本章 script / plan cache 复制到可写暂存根，返回 `(root, staging, script)`.

    正式目录只读：后续所有重算都在 staging 内进行（step01 的确定性检查器会按
    `OUTPUT_BASE` 写日志）。`_staging_root()` 每次调用可能新建临时根，因此调用方
    必须复用同一次返回值，不要各调一次。
    """
    import json as _json

    ch = Path(receipt["formal_chapter"])
    script_path = ch / "script_result.json"
    script = _json.loads(script_path.read_text(encoding="utf-8"))

    root = _staging_root()
    staging = root / _chapter_rel(ch, receipt.get("output_base_override"))
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "script_result.json").write_bytes(script_path.read_bytes())
    plan_cache_src = ch / "chapter_outline.cache.json"
    if plan_cache_src.is_file():
        (staging / "chapter_outline.cache.json").write_bytes(plan_cache_src.read_bytes())
    _stage_prior_handoff(receipt, ch, root)
    return root, staging, script


def _formal_prior_source(formal_chapter) -> "str | None":
    """候选校验时的前章来源：正式章的前一章目录（候选目录下没有前章）."""
    from step01_script_gen.chapter_handoff import prior_chapter_dir
    prior = prior_chapter_dir(Path(formal_chapter))
    return str(prior) if prior is not None else None


def _stage_prior_handoff(receipt: dict, ch: Path, root: Path) -> None:
    """第 2 章起：把前章正式交接与提交清单复制到暂存根的同构位置，使门禁能核对前章身份.

    前章来源：候选预检/采纳时由调用方经 ``prior_source_dir`` 指定**正式**前章（候选目录下
    没有前章）；否则取本章目录同级的前章。前章文件真实缺失时不复制，门禁自然 fail-closed。
    """
    from step01_script_gen.chapter_handoff import (FORMAL_COMMIT_FILENAME, HANDOFF_FILENAME,
                                                   prior_chapter_dir)
    target_prior = prior_chapter_dir(ch)
    if target_prior is None:
        return
    source_prior = Path(receipt["prior_source_dir"]) if receipt.get("prior_source_dir") \
        else target_prior
    staged_prior = root / _chapter_rel(target_prior, receipt.get("output_base_override"))
    for name in (HANDOFF_FILENAME, FORMAL_COMMIT_FILENAME):
        src = source_prior / name
        if src.is_file():
            staged_prior.mkdir(parents=True, exist_ok=True)
            (staged_prior / name).write_bytes(src.read_bytes())


def recompute_step01_quality(receipt: dict, *, novel_file: "str | None" = None,
                             staged: tuple | None = None) -> dict:
    """按**当前**规则重算本章确定性质量门（暂存根内、零模型调用、正式目录只读）.

    2026-11-28 O2：`build_refreshed_gate` 与只读差异复核工具
    （`tools/diff_step01_gate.py`）共用这一段重算逻辑——否则「离线重签」与
    「差异复核」会各自复制一份重算入口，迟早漂移。
    """
    apply_context(receipt)
    root, _staging, script = staged or _stage_chapter(receipt)

    # 导入 step01.main 会按 OUTPUT_BASE 建日志；确定性检查器运行时也会写日志。
    # 暂存根可写、正式根在沙箱里不可写，因此整段构建期都把 OUTPUT_BASE 指向暂存根
    # （构建只依赖 script 字典与原文，不依赖正式目录里的其它产物）。
    previous_base = os.environ.get("OUTPUT_BASE")
    os.environ["OUTPUT_BASE"] = str(root)
    try:
        import step01_script_gen.main as step01_main
        novel_text = _read_novel_text(
            int((receipt.get("scope") or {}).get("chapter") or 1), novel_file)
        return step01_main._build_step01_quality_gate(script, novel_text)
    finally:
        if previous_base is None:
            os.environ.pop("OUTPUT_BASE", None)
        else:
            os.environ["OUTPUT_BASE"] = previous_base


def build_refreshed_gate(receipt: dict, *, novel_file: "str | None" = None) -> dict:
    """在暂存目录重建四份门禁产物（不触碰正式目录、零模型调用）.

    返回 `{name: 文本}`；调用方按 quality → audit → commit → adoption 顺序落盘
    （manifest 最后写，崩溃时摘要对不上即拒用）。
    """
    import json as _json

    staged = _stage_chapter(receipt)
    _root, staging, script = staged
    ch = Path(receipt["formal_chapter"])
    quality = recompute_step01_quality(receipt, novel_file=novel_file, staged=staged)
    from shared.quality_gate import (ensure_script_revision,
                                     rebuild_step01_commit_manifest_preserving_contract,
                                     sha1_file)
    revision = ensure_script_revision(script)
    if quality.get("status") != "PASS" or quality.get("blocking"):
        raise ContextError(
            "refresh_gate_blocked",
            "确定性质量门未通过（status=%s blocking=%s hard=%s visual=%s）："
            "不得用重签掩盖真实 blocking" % (
                quality.get("status"), quality.get("blocking"),
                quality.get("hard_count"), quality.get("visual_risk_count")),
            categories=quality.get("blocking_categories") or [])
    if str(quality.get("script_revision") or "") != revision or \
            revision != str(receipt.get("script_revision") or ""):
        raise ContextError("refresh_revision_mismatch",
                           "重算质量门的 revision 与采纳凭据不一致",
                           expected=str(receipt.get("script_revision") or ""),
                           actual=str(quality.get("script_revision") or ""))

    audit = _json.loads((ch / "step01_audit.json").read_text(encoding="utf-8"))
    if str(audit.get("status") or "").strip().lower() != "ok":
        raise ContextError("refresh_audit_not_ok",
                           "原审计结论不是 ok，不能离线重签：status=%r" % audit.get("status"))
    ledger = audit.get("shot_ledger")
    if ledger is not None:
        # 计划阶段 2：镜头级台账校验（与 require_semantic_gate 同口径）。
        # 规则指纹变化时，台账逐镜结论来自原审计（上面已要求无 blocking、语义身份与章级上下文
        # 仍须一致），因此只把台账的规则指纹同步为本次重算的指纹；其余校验全部照常执行。
        from shared.shot_ledger import current_semantic_identity, verify_ledger
        new_fp = str(quality.get("rule_source_fingerprint") or "")
        restamped = dict(ledger)
        restamped["rule_source_fingerprint"] = new_fp
        # 发布前必须与严格校验同口径：语义判定身份（提示词/判据）缺失或过期即拒收，
        # 不能先发布、再被后续 verify 拒绝。
        problems = verify_ledger(restamped, script, rule_fingerprint=new_fp,
                                 semantic_identity=current_semantic_identity())
        if problems:
            raise ContextError("refresh_audit_ledger_rejected",
                               "镜头台账未通过，不能离线重签：%s" % "; ".join(problems[:5]),
                               problems=problems[:10])
        ledger = restamped
    elif str(audit.get("input_revision") or "") != revision:
        raise ContextError("refresh_audit_revision_mismatch",
                           "原审计 input_revision 与当前 revision 不一致",
                           audit=str(audit.get("input_revision") or ""), current=revision)
    blocking_sev = {"hard", "visual_risk", "blocking"}
    blocking = [i for i in (audit.get("issues") or [])
                if str((i or {}).get("severity") or "").strip() in blocking_sev]
    if blocking:
        raise ContextError("refresh_audit_blocking",
                           "原审计仍含 blocking 条目，不能离线重签",
                           blocking=len(blocking))
    if not str(audit.get("audit_scope") or "").strip():
        raise ContextError("refresh_audit_scope_missing", "原审计缺 audit_scope")

    previous_fp = str(quality.get("rule_source_fingerprint") or "")
    old_audit_fp = str(audit.get("rule_source_fingerprint") or "")
    audit["rule_source_fingerprint"] = previous_fp
    if ledger is not None:
        audit["shot_ledger"] = ledger
    audit["duration_band"] = quality.get("duration_band")
    audit["reverified_from_fingerprint"] = old_audit_fp
    audit["reverified_at"] = _now()
    audit["reverified_by"] = REFRESH_SCHEMA

    from shared.json_io import atomic_dump_json
    atomic_dump_json(staging / "step01_quality.json", quality, ensure_ascii=False, indent=2)
    atomic_dump_json(staging / "step01_audit.json", audit, ensure_ascii=False, indent=2)

    previous_manifest = {}
    try:
        previous_manifest = _json.loads((ch / "step01_commit.json").read_text(encoding="utf-8"))
    except (OSError, _json.JSONDecodeError):
        previous_manifest = {}
    manifest = rebuild_step01_commit_manifest_preserving_contract(
        previous_manifest,
        run_id=str(previous_manifest.get("run_id") or ""),
        created_at=str(previous_manifest.get("created_at") or _now()),
        revision=revision,
        rule_source_fingerprint=previous_fp,
        rule_version=str(quality.get("rule_version") or ""),
        audit_scope=str(audit.get("audit_scope") or ""),
        chapter_dir=staging,
        quality=quality,
        status="COMMITTED",
        blocking=[],
        detail="gate refreshed offline (rule-source decoupled); script bytes unchanged",
        prompt_source_fingerprint=str(previous_manifest.get("prompt_source_fingerprint") or ""),
        audit_status=str(audit.get("status") or ""),
    )
    manifest["gate_refresh"] = {
        "schema": REFRESH_SCHEMA,
        "at": _now(),
        "from_fingerprint": old_audit_fp,
        "to_fingerprint": previous_fp,
        "script_sha1": sha1_file(staging / "script_result.json"),
        "model_sends": 0,
    }
    atomic_dump_json(staging / "step01_commit.json", manifest, ensure_ascii=False, indent=2)

    adoption = _json.loads((ch / "step01_adoption.json").read_text(encoding="utf-8"))
    formal = dict(adoption.get("formal_sha256") or {})
    for name in ("script_result.json", "step01_quality.json", "step01_audit.json",
                 "step01_commit.json"):
        # adoption 的 formal_sha256 全部是 SHA-256（与 verify() 的 _sha256_file 对齐）；
        # commit manifest 的 artifacts 才是 SHA-1。两者不能混用。
        formal[name] = _sha256_file(staging / name)
    adoption["formal_sha256"] = formal
    adoption["gate_refresh"] = {
        "schema": REFRESH_SCHEMA,
        "at": _now(),
        "from_fingerprint": old_audit_fp,
        "to_fingerprint": previous_fp,
        "script_sha256": _sha256_file(staging / "script_result.json"),
        "script_revision": revision,
        "duration_band": quality.get("duration_band"),
        "model_sends": 0,
    }
    atomic_dump_json(staging / "step01_adoption.json", adoption, ensure_ascii=False, indent=2)

    chapter_index = int((receipt.get("scope") or {}).get("chapter") or 0) or 1
    handoff_obj = _build_chapter_handoff_obj(
        ch, script, chapter_index=chapter_index,
        revision=revision, rule_fingerprint=previous_fp,
    )
    atomic_dump_json(staging / HANDOFF_FILENAME, handoff_obj, ensure_ascii=False, indent=2)

    return {name: (staging / name).read_text(encoding="utf-8")
            for name in REFRESH_ARTIFACTS}


def build_shot_patch_gate(receipt: dict, new_script: dict, *, patch_meta: dict,
                          novel_file: "str | None" = None) -> tuple:
    """单镜画面字段补丁：离线重建 quality/audit/commit/adoption（零模型调用）.

    只允许改非锁定画面字段；调用方必须先做逐镜/锁定契约/质量门校验。
    返回 (files, new_adoption, revision)。
    """
    import json as _json

    apply_context(receipt)
    ch = Path(receipt["formal_chapter"])
    root = _staging_root()
    staging = root / _chapter_rel(ch, receipt.get("output_base_override"))
    staging.mkdir(parents=True, exist_ok=True)
    _stage_prior_handoff(receipt, ch, root)
    # 镜头台账章节：补丁会改变被锁定镜头的内容哈希，离线改写会绕过“内容变化必须复审”。
    # 台账章节只能经增量审计（阶段 2）+ --adopt-candidate 正式采纳。
    _formal_audit = _json.loads((ch / "step01_audit.json").read_text(encoding="utf-8"))
    if _formal_audit.get("shot_ledger") is not None:
        raise ContextError(
            "shot_patch_ledger_requires_audit",
            "正式章带镜头台账（shot_ledger），单镜补丁不能离线重签；"
            "请对该镜做增量语义审计，再经 --adopt-candidate 正式采纳")

    previous_base = os.environ.get("OUTPUT_BASE")
    os.environ["OUTPUT_BASE"] = str(root)
    try:
        import step01_script_gen.main as step01_main
        novel_text = _read_novel_text(
            int((receipt.get("scope") or {}).get("chapter") or 1), novel_file)
        quality = step01_main._build_step01_quality_gate(new_script, novel_text)
    finally:
        if previous_base is None:
            os.environ.pop("OUTPUT_BASE", None)
        else:
            os.environ["OUTPUT_BASE"] = previous_base

    from shared.quality_gate import (ensure_script_revision,
                                     rebuild_step01_commit_manifest_preserving_contract,
                                     require_semantic_gate)
    revision = ensure_script_revision(new_script, force=True)
    if quality.get("status") != "PASS" or quality.get("blocking"):
        raise ContextError(
            "shot_patch_gate_blocked",
            "补丁后质量门未通过（status=%s blocking=%s hard=%s visual=%s）"
            % (quality.get("status"), quality.get("blocking"),
               quality.get("hard_count"), quality.get("visual_risk_count")),
            categories=quality.get("blocking_categories") or [])
    if str(quality.get("script_revision") or "") != revision:
        raise ContextError("shot_patch_revision_mismatch",
                           "质量门 revision 与重算结果不一致",
                           gate=str(quality.get("script_revision") or ""), actual=revision)

    from shared.json_io import atomic_dump_json
    # 先算 revision/质量门（会写回 script_revision），再落暂存脚本；
    # 否则暂存脚本缺新 revision，adoption 的 sha 与实际文件对不上。
    atomic_dump_json(staging / "script_result.json", new_script,
                     ensure_ascii=False, indent=2)
    plan_cache_src = ch / "chapter_outline.cache.json"
    if plan_cache_src.is_file():
        (staging / "chapter_outline.cache.json").write_bytes(plan_cache_src.read_bytes())

    audit = _json.loads((ch / "step01_audit.json").read_text(encoding="utf-8"))
    if str(audit.get("status") or "").strip().lower() != "ok":
        raise ContextError("shot_patch_audit_not_ok",
                           "原审计不是 ok，不能离线重签：%r" % audit.get("status"))
    old_audit_fp = str(audit.get("rule_source_fingerprint") or "")
    audit["input_revision"] = revision
    audit["rule_source_fingerprint"] = str(quality.get("rule_source_fingerprint") or "")
    audit["duration_band"] = quality.get("duration_band")
    audit["reverified_from_fingerprint"] = old_audit_fp
    audit["reverified_at"] = _now()
    audit["reverified_by"] = "shot_patch.v1"
    audit["shot_patch"] = dict(patch_meta)

    from shared.json_io import atomic_dump_json
    atomic_dump_json(staging / "step01_quality.json", quality, ensure_ascii=False, indent=2)
    atomic_dump_json(staging / "step01_audit.json", audit, ensure_ascii=False, indent=2)
    # 暂存产物同样过正式语义门禁（dry-run 也执行），避免“离线通过、写入即拒”的假绿。
    require_semantic_gate(staging / "step01_quality.json", staging / "step01_audit.json",
                          new_script, stage="shot_patch")

    previous_manifest = {}
    try:
        previous_manifest = _json.loads((ch / "step01_commit.json").read_text(encoding="utf-8"))
    except (OSError, _json.JSONDecodeError):
        previous_manifest = {}
    manifest = rebuild_step01_commit_manifest_preserving_contract(
        previous_manifest,
        run_id=str(previous_manifest.get("run_id") or ""),
        created_at=_now(),
        revision=revision,
        rule_source_fingerprint=str(quality.get("rule_source_fingerprint") or ""),
        rule_version=str(quality.get("rule_version") or ""),
        audit_scope=str(audit.get("audit_scope") or ""),
        chapter_dir=staging,
        quality=quality,
        status="COMMITTED",
        blocking=[],
        detail="single-shot visual patch (zero model sends)",
        prompt_source_fingerprint=str(previous_manifest.get("prompt_source_fingerprint") or ""),
        audit_status=str(audit.get("status") or ""),
    )
    manifest["shot_patch"] = dict(patch_meta)
    atomic_dump_json(staging / "step01_commit.json", manifest, ensure_ascii=False, indent=2)

    adoption = _json.loads((ch / "step01_adoption.json").read_text(encoding="utf-8"))
    formal = dict(adoption.get("formal_sha256") or {})
    for name in ("script_result.json", "step01_quality.json", "step01_audit.json",
                 "step01_commit.json"):
        formal[name] = _sha256_file(staging / name)
    adoption["formal_sha256"] = formal
    adoption["script_revision"] = revision
    adoption["shot_patch"] = dict(patch_meta)
    atomic_dump_json(staging / "step01_adoption.json", adoption, ensure_ascii=False, indent=2)

    chapter_index = int((receipt.get("scope") or {}).get("chapter") or 0) or 1
    handoff_obj = _build_chapter_handoff_obj(
        ch, new_script, chapter_index=chapter_index,
        revision=revision, rule_fingerprint=str(quality.get("rule_source_fingerprint") or ""),
    )
    atomic_dump_json(staging / HANDOFF_FILENAME, handoff_obj, ensure_ascii=False, indent=2)

    files = {name: (staging / name).read_text(encoding="utf-8")
             for name in REFRESH_ARTIFACTS}
    return files, adoption, revision


def apply_refreshed_gate(receipt: dict, files: dict, *,
                         script_payload: "dict | None" = None,
                         label: str = "production_context.gate_refresh") -> list:
    """在同一 PublishTransaction 内原子替换正式产物，提交后生成 snapshots/step01_previous.zip."""
    from shared.json_io import atomic_dump_json
    from shared.publish_txn import PublishTransaction

    ch = Path(receipt["formal_chapter"])
    expected_old = str(receipt.get("script_revision") or "")
    txn = PublishTransaction(ch, expected_old=expected_old or None, label=label)
    written = []
    txn.begin()
    try:
        if script_payload is not None:
            atomic_dump_json(ch / "script_result.json", script_payload,
                             ensure_ascii=False, indent=2)
            written.append("script_result.json")
        for name in REFRESH_ARTIFACTS:
            payload = json.loads(files[name])
            atomic_dump_json(ch / name, payload, ensure_ascii=False, indent=2)
            written.append(name)
        txn.commit()
    except Exception as exc:
        if getattr(txn, "_begun", False) and not getattr(txn, "_done", False):
            txn.rollback("门禁/补丁发布失败: %s" % exc)
        raise
    return written


def parse_phase_updates(items) -> dict:
    out = {}
    for item in items or ():
        text = str(item or "")
        if "=" not in text:
            raise ContextError("phase_update_invalid", "阶段更新格式应为 P02=completed：%r" % text)
        key, value = text.split("=", 1)
        key, value = key.strip().upper(), value.strip()
        if key not in DEFAULT_PHASES:
            raise ContextError("phase_update_invalid", "未知阶段编号：%r" % key)
        if value not in ("pending", "in_progress", "completed", "blocked"):
            raise ContextError("phase_update_invalid", "未知阶段状态：%r" % value)
        out[key] = value
    return out


# ---------------------------------------------------------------------------
# 4) CLI
# ---------------------------------------------------------------------------
def _print_json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


SHOT_PATCH_ALLOWED_FIELDS = frozenset({
    "prompt", "ff_desc", "lf_desc", "motion_desc", "camera_movement",
    "frame_layouts", "keyframes",
})


def apply_shot_patch(script: dict, patch: dict, shot_index: int) -> tuple:
    """把单镜画面字段补丁应用到脚本副本，并校验逐镜/锁定契约不变量."""
    import copy
    from shared.quality_gate import changed_shot_keys, per_shot_revisions

    if not isinstance(patch, dict):
        raise ContextError("shot_patch_invalid", "补丁必须是 JSON 对象")
    if int(patch.get("shot_index") or 0) != int(shot_index):
        raise ContextError("shot_patch_index_mismatch",
                           "补丁 shot_index=%r 与 --shot=%r 不一致"
                           % (patch.get("shot_index"), shot_index))
    changes = patch.get("set") or {}
    if not isinstance(changes, dict) or not changes:
        raise ContextError("shot_patch_empty", "补丁 set 不能为空")
    bad = sorted(set(changes) - SHOT_PATCH_ALLOWED_FIELDS)
    if bad:
        raise ContextError("shot_patch_field_not_allowed",
                           "不允许通过补丁修改字段：%r" % bad, fields=bad)

    before = copy.deepcopy(script)
    after = copy.deepcopy(script)
    target = next((s for s in (after.get("shots") or [])
                   if isinstance(s, dict) and int(s.get("index", -1)) == int(shot_index)), None)
    if target is None:
        raise ContextError("shot_patch_shot_missing", "脚本里没有 shot %r" % shot_index)
    for key, value in changes.items():
        target[key] = copy.deepcopy(value)

    changed = changed_shot_keys(per_shot_revisions(before), per_shot_revisions(after))
    if changed != [int(shot_index)]:
        raise ContextError("shot_patch_changed_other_shots",
                           "补丁影响了目标之外的镜头：%r" % changed, changed=changed)
    # Phase 1（2026-12）：字段级锁定签名随整镜替换模式退役——补丁通道只允许
    # `SHOT_PATCH_ALLOWED_FIELDS` 里的画面字段，合同字段已在上面被白名单拒收。

    from shared.prompt_contradiction import assert_no_contradictions
    for field in ("ff_desc", "lf_desc"):
        if field in changes:
            assert_no_contradictions(str(target.get(field) or ""),
                                     "shot%d %s" % (int(shot_index), field))
    return after, {"shot_index": int(shot_index), "changed_fields": sorted(changes)}


# ---------------------------------------------------------------------------
# 台账采纳（计划阶段 2 · 跨章节通用的正式采纳入口，不借用单镜补丁通道）
# ---------------------------------------------------------------------------
# 只接受「镜头级台账」审计（`step01_audit.json` 含 `shot_ledger`）。拒收条件：
#   · 审计 status 不是 ok / 缺台账；
#   · 台账校验未通过（任一镜哈希不符、任一镜 BLOCK、整章级 blocking、镜头增删、指纹不符）；
#   · 确定性质量门重算结果不是 PASS 或仍有 blocking；
#   · 质量门 revision 与稿件重算 revision 不一致；
#   · 审计/质量门指纹不一致；审计仍含 blocking 条目。
# 通过后：备份正式产物 → 经 `PublishTransaction`（`apply_refreshed_gate`）原子替换 →
# 回读 `require_semantic_gate` 与提交清单核验；回读失败则从备份恢复。
ADOPT_SCHEMA = "production.ledger_adopt/1"
ADOPT_BACKUP_FILES = ("script_result.json", "chapter_outline.cache.json",
                      "step01_adoption.json", "step01_commit.json",
                      "step01_quality.json", "step01_audit.json",
                      "step01_publish_journal.json")


def _candidate_output_base(candidate_dir) -> str:
    """候选目录的 output 根：候选必须落在 `<output_base>/<novel>/<part>/<chapter>`.

    质量门重算需要临时根与正式章同构（`_chapter_rel`）；层级不足时直接拒收，
    不靠 IndexError 或猜测目录。
    """
    cand = Path(candidate_dir).resolve()
    if len(cand.parents) < 3:
        raise ContextError("candidate_layout_invalid",
                           "候选目录层级不足（期望 <base>/<novel>/<part>/<chapter>）：%s"
                           % cand)
    return str(cand.parents[2])


def check_candidate_for_adoption(script: dict, quality: dict, audit: dict) -> list:
    """采纳前拒收判定（纯函数，零模型调用）。返回问题列表，空表示可采纳."""
    from shared.quality_gate import ensure_script_revision
    from shared.shot_ledger import current_semantic_identity, verify_ledger
    problems: list = []
    if not isinstance(audit, dict):
        return ["semantic audit missing"]
    if str(audit.get("status") or "").strip().lower() != "ok":
        problems.append("semantic audit status is %r, not ok" % audit.get("status"))
    ledger = audit.get("shot_ledger")
    if ledger is None:
        problems.append("semantic audit carries no shot ledger")
    else:
        problems += verify_ledger(
            ledger, script, rule_fingerprint=str(quality.get("rule_source_fingerprint") or ""),
            semantic_identity=current_semantic_identity())
    if str(quality.get("status") or "") != "PASS" or quality.get("blocking"):
        problems.append("deterministic gate not PASS (status=%r blocking=%r)"
                        % (quality.get("status"), quality.get("blocking")))
    if str(quality.get("script_revision") or "") != ensure_script_revision(script):
        problems.append("quality revision differs from recomputed script revision")
    q_fp = str(quality.get("rule_source_fingerprint") or "")
    if str(audit.get("rule_source_fingerprint") or "") != q_fp:
        problems.append("audit fingerprint %r differs from quality fingerprint %r"
                        % (audit.get("rule_source_fingerprint"), q_fp))
    blocking_sev = ("hard", "visual_risk", "blocking")
    open_items = [i for i in (audit.get("issues") or [])
                  if str((i or {}).get("severity") or "").strip() in blocking_sev]
    if open_items:
        problems.append("semantic audit still lists %d blocking item(s)" % len(open_items))
    return problems


PRECHECK_SCHEMA = "production.ledger_adopt_precheck/1"


def precheck_adoption_candidate(receipt: dict, candidate_dir, *, novel_file=None) -> dict:
    """只读预检：候选当前是否满足台账采纳条件（零模型、正式章零写入）.

    判据与 ``--adopt-candidate`` **同源**：质量门重算走
    :func:`recompute_step01_quality`，拒收判定走 :func:`check_candidate_for_adoption`。
    预检只负责把"采纳会被拒"提前暴露在写正式产物之前；它不产生任何正式写入，
    也不改变候选目录。
    """
    import copy

    ch = Path(receipt["formal_chapter"])
    cand = Path(candidate_dir).resolve()
    script = json.loads((cand / "script_result.json").read_text(encoding="utf-8"))
    audit = json.loads((cand / "step01_audit.json").read_text(encoding="utf-8"))
    cand_receipt = copy.deepcopy(receipt)
    cand_receipt["formal_chapter"] = str(cand)
    cand_receipt["output_base_override"] = _candidate_output_base(cand)
    cand_receipt["prior_source_dir"] = _formal_prior_source(ch)
    quality = recompute_step01_quality(cand_receipt, novel_file=novel_file)
    problems = check_candidate_for_adoption(script, quality, audit)
    ledger = audit.get("shot_ledger") if isinstance(audit, dict) else None
    blocking_sev = ("hard", "visual_risk", "blocking")
    blocking = [i for i in ((audit.get("issues") or []) if isinstance(audit, dict) else [])
                if str((i or {}).get("severity") or "").strip() in blocking_sev]
    from shared.quality_gate import ensure_script_revision
    return {
        "schema": PRECHECK_SCHEMA,
        "ok": not problems,
        "formal_chapter": str(ch),
        "candidate": str(cand),
        "script_revision": ensure_script_revision(script),
        "quality": {k: quality.get(k) for k in ("status", "blocking",
                                                "rule_source_fingerprint",
                                                "script_revision")},
        "audit": {
            "status": audit.get("status") if isinstance(audit, dict) else None,
            "has_shot_ledger": isinstance(ledger, dict),
            "semantic_hash": (ledger or {}).get("semantic_hash")
            if isinstance(ledger, dict) else None,
            "has_context_hash": bool((ledger or {}).get("context_hash"))
            if isinstance(ledger, dict) else False,
            "blocking_issue_count": len(blocking),
        },
        "problems": problems,
        "model_sends": 0,
    }


def backup_formal_chapter(ch: Path, backup_root: Path) -> Path:
    """复制正式章的关键产物到带时间戳的备份目录，并写摘要清单（先于任何写入）."""
    from shared.json_io import atomic_dump_json
    stamp = _now().replace(":", "").replace("+", "_")
    dest = Path(backup_root) / ("ledger_adopt_%s" % stamp)
    dest.mkdir(parents=True, exist_ok=False)
    import shutil
    present = []
    for name in ADOPT_BACKUP_FILES:
        src = ch / name
        if src.is_file():
            shutil.copy2(src, dest / name)
            present.append(name)
    atomic_dump_json(dest / "backup_manifest.json", {
        "schema": ADOPT_SCHEMA + ".backup", "chapter_dir": str(ch), "at": _now(),
        "files": {n: _sha256_file(dest / n) for n in present}}, ensure_ascii=False, indent=2)
    return dest


def restore_formal_chapter(ch: Path, backup_dir: Path) -> list:
    """从备份恢复正式章；逐文件核对摘要，任一不符即抛 ContextError."""
    import shutil
    manifest = json.loads((Path(backup_dir) / "backup_manifest.json").read_text(encoding="utf-8"))
    for name, digest in (manifest.get("files") or {}).items():
        shutil.copy2(Path(backup_dir) / name, ch / name)
        if _sha256_file(ch / name) != digest:
            raise ContextError("ledger_adopt_restore_mismatch", "恢复后摘要不符：%s" % name)
    return sorted((manifest.get("files") or {}).keys())


def adopt_ledger_candidate(receipt: dict, candidate_dir, *, novel_file=None,
                           backup_root=None) -> dict:
    """把通过台账校验的隔离候选正式采纳到 `receipt` 所指的正式章."""
    import copy
    from shared.json_io import atomic_dump_json
    from shared.quality_gate import (ensure_script_revision,
                                     rebuild_step01_commit_manifest_preserving_contract,
                                     require_semantic_gate, verify_step01_commit_manifest)
    ch = Path(receipt["formal_chapter"])
    cand = Path(candidate_dir).resolve()
    script = json.loads((cand / "script_result.json").read_text(encoding="utf-8"))
    audit = json.loads((cand / "step01_audit.json").read_text(encoding="utf-8"))
    cand_receipt = copy.deepcopy(receipt)
    cand_receipt["formal_chapter"] = str(cand)
    cand_receipt["output_base_override"] = _candidate_output_base(cand)
    cand_receipt["prior_source_dir"] = _formal_prior_source(ch)
    quality = recompute_step01_quality(cand_receipt, novel_file=novel_file)
    problems = check_candidate_for_adoption(script, quality, audit)
    if problems:
        raise ContextError("ledger_adopt_rejected",
                           "候选未通过台账采纳校验：%s" % "; ".join(problems[:5]),
                           problems=problems[:10])
    backup = backup_formal_chapter(ch, backup_root or (ch / "snapshots"))
    revision = ensure_script_revision(script, force=True)
    staging = _staging_root() / _chapter_rel(ch, receipt.get("output_base_override"))
    staging.mkdir(parents=True, exist_ok=True)
    atomic_dump_json(staging / "script_result.json", script, ensure_ascii=False, indent=2)
    q_fp = str(quality.get("rule_source_fingerprint") or "")
    out_audit = dict(audit)
    out_audit["rule_source_fingerprint"] = q_fp
    out_audit["duration_band"] = quality.get("duration_band")
    out_audit["reverified_by"] = ADOPT_SCHEMA
    out_audit["reverified_at"] = _now()
    atomic_dump_json(staging / "step01_quality.json", quality, ensure_ascii=False, indent=2)
    atomic_dump_json(staging / "step01_audit.json", out_audit, ensure_ascii=False, indent=2)
    prev_manifest = {}
    try:
        prev_manifest = json.loads((ch / "step01_commit.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        prev_manifest = {}
    manifest = rebuild_step01_commit_manifest_preserving_contract(
        prev_manifest,
        run_id=str(prev_manifest.get("run_id") or ""), created_at=_now(),
        revision=revision,
        rule_source_fingerprint=q_fp, rule_version=str(quality.get("rule_version") or ""),
        audit_scope=str(out_audit.get("audit_scope") or ""), chapter_dir=staging,
        quality=quality,
        status="COMMITTED", blocking=[], detail="ledger adopt (stage-2 shot ledger)",
        prompt_source_fingerprint=str(prev_manifest.get("prompt_source_fingerprint") or ""),
        audit_status="ok")
    atomic_dump_json(staging / "step01_commit.json", manifest, ensure_ascii=False, indent=2)
    # 章末交接与采纳的新脚本同批发布（同一事务、同一修订号），不再采纳后单独导出。
    from step01_script_gen.chapter_handoff import export_handoff as _export_handoff
    handoff_obj = _export_handoff(
        script, chapter_index=int((receipt.get("scope") or {}).get("chapter") or 0),
        revision=revision, rule_fingerprint=q_fp)
    atomic_dump_json(staging / HANDOFF_FILENAME, handoff_obj, ensure_ascii=False, indent=2)
    adoption = json.loads((ch / "step01_adoption.json").read_text(encoding="utf-8"))
    adoption["script_revision"] = revision
    formal = dict(adoption.get("formal_sha256") or {})
    # 采纳凭据自身不入哈希（它在哈希算完后才生成），口径与单镜补丁一致
    for name in ("script_result.json", "step01_quality.json",
                 "step01_audit.json", "step01_commit.json"):
        formal[name] = _sha256_file(staging / name)
    adoption["formal_sha256"] = formal
    adoption["gate_refresh"] = {
        "schema": ADOPT_SCHEMA, "at": _now(), "from_fingerprint": None,
        "to_fingerprint": q_fp, "script_sha256": _sha256_file(staging / "script_result.json"),
        "script_revision": revision, "duration_band": quality.get("duration_band"),
        "backup": str(backup), "model_sends": 0,
    }
    atomic_dump_json(staging / "step01_adoption.json", adoption, ensure_ascii=False, indent=2)
    files = {name: (staging / name).read_text(encoding="utf-8")
             for name in REFRESH_ARTIFACTS}
    from shared.publish_txn import PublishError, PublishTransaction
    txn = PublishTransaction(ch, expected_old=str(receipt.get("script_revision") or "") or None,
                             label=ADOPT_SCHEMA)
    txn.begin()  # 持发布锁：回读与提交之间，其他发布者不能插入
    try:
        # 备份副本必须与正式原件逐文件一致；不一致在写入前即拒绝
        for name in txn.existing:
            if _sha256_file(txn.backup_dir / name) != _sha256_file(ch / name):
                raise ContextError("ledger_adopt_backup_mismatch", "事务备份与原件不符：%s" % name)
        atomic_dump_json(ch / "script_result.json", script, ensure_ascii=False, indent=2)
        for name in REFRESH_ARTIFACTS:
            (ch / name).write_text(files[name], encoding="utf-8")
        # 回读 1：正式产物摘要与采纳凭据一致
        published = json.loads((ch / "step01_adoption.json").read_text(encoding="utf-8"))
        for name, digest in (published.get("formal_sha256") or {}).items():
            if _sha256_file(ch / name) != digest:
                raise ContextError("ledger_adopt_readback_failed", "摘要不符：%s" % name)
        # 回读 2：门禁与提交清单
        formal_script = json.loads((ch / "script_result.json").read_text(encoding="utf-8"))
        require_semantic_gate(ch / "step01_quality.json", ch / "step01_audit.json", formal_script)
        verify_step01_commit_manifest(ch, formal_script)
        # 回读 3：章末交接与本次采纳的修订号一致
        if json.loads((ch / HANDOFF_FILENAME).read_text(encoding="utf-8")) != handoff_obj:
            raise ContextError("ledger_adopt_readback_failed", "章末交接回读与暂存不符")
    except Exception as exc:
        try:
            txn.rollback("ledger_adopt 回读失败: %s" % exc)
        except PublishError as rb_exc:
            raise ContextError("ledger_adopt_rollback_failed",
                               "回读失败且回滚不完整（锁保留，需 recover_pending）：%s；%s"
                               % (exc, rb_exc)) from exc
        raise ContextError("ledger_adopt_readback_failed",
                           "正式回读失败，已在事务内回滚：%s" % exc) from exc
    txn.commit()
    return {"schema": ADOPT_SCHEMA, "ok": True, "formal_chapter": str(ch), "handoff": handoff_obj,
            "script_revision": revision, "backup": str(backup),
            "written": ["script_result.json"] + list(REFRESH_ARTIFACTS),
            "model_sends": 0}


# ---------------------------------------------------------------------------
# 跨章状态交接（计划阶段 3）：章末导出与入场校验（零模型调用）
# ---------------------------------------------------------------------------
def _build_chapter_handoff_obj(
    chapter_dir: Path,
    script: dict,
    *,
    chapter_index: int,
    revision: str,
    rule_fingerprint: str,
) -> dict:
    """按生产提交同源口径构建章末交接（继承前章持久状态与死亡证据）."""
    from step01_script_gen.chapter_handoff import (
        ensure_prior_handoff_ready,
        episode_index_of,
        export_handoff,
    )

    prior_res = ensure_prior_handoff_ready(chapter_dir, novel_chapter=int(chapter_index))
    prior_hf = prior_res.get("handoff") if isinstance(prior_res, dict) else None
    handoff_obj = export_handoff(
        script,
        chapter_index=int(chapter_index),
        revision=revision,
        rule_fingerprint=rule_fingerprint,
        prior_handoff=prior_hf,
    )
    ep_idx = episode_index_of(chapter_dir)
    if ep_idx is not None:
        handoff_obj["episode_index"] = int(ep_idx)
    return handoff_obj


def export_handoff_formal(receipt: dict) -> dict:
    """从正式章（已采纳）导出章末持久状态到 `chapter_handoff_state.json`（原子写）."""
    from shared.json_io import atomic_dump_json
    from shared.quality_gate import ensure_script_revision

    ch = Path(receipt["formal_chapter"])
    script = json.loads((ch / "script_result.json").read_text(encoding="utf-8"))
    quality = json.loads((ch / "step01_quality.json").read_text(encoding="utf-8"))
    chapter_index = int((receipt.get("scope") or {}).get("chapter") or 0)
    handoff = _build_chapter_handoff_obj(
        ch, script,
        chapter_index=chapter_index,
        revision=ensure_script_revision(script),
        rule_fingerprint=str(quality.get("rule_source_fingerprint") or ""),
    )
    atomic_dump_json(ch / HANDOFF_FILENAME, handoff, ensure_ascii=False, indent=2)
    return {"schema": "production.handoff_export/1", "ok": True,
            "path": str(ch / HANDOFF_FILENAME), "lost_props": handoff["lost_props"],
            "dead": [n for n, c in handoff["characters"].items() if not c["alive"]],
            "scene_tail": handoff["scene_tail"], "model_sends": 0}


def check_handoff_entry(receipt: dict, handoff_path) -> dict:
    """只读：用上一章的交接状态校验本章（下一章）开篇，不写任何文件."""
    from step01_script_gen.chapter_handoff import check_entry
    handoff = json.loads(Path(handoff_path).read_text(encoding="utf-8"))
    ch = Path(receipt["formal_chapter"])
    script = json.loads((ch / "script_result.json").read_text(encoding="utf-8"))
    problems = check_entry(handoff, script)
    return {"schema": "production.handoff_check/1", "ok": not problems,
            "formal_chapter": str(ch), "problems": problems, "model_sends": 0}

# ---------------------------------------------------------------------------
# 只读检视（复用本入口；零模型调用；不写任何文件）
# ---------------------------------------------------------------------------
INSPECT_DEFAULT_FIELDS = ("narration_segment", "subtitle", "prompt", "ff_desc",
                          "lf_desc", "motion_desc", "duration_sec")
INSPECT_VOICE_KEYS = ("narration_segment", "subtitle")


def _shots_by_index(script: dict) -> dict:
    out = {}
    for s in script.get("shots") or []:
        if not isinstance(s, dict):
            continue
        try:
            out[int(s.get("index"))] = s
        except (TypeError, ValueError):
            continue
    return out


def _formal_json(receipt: dict, name: str):
    return json.loads((Path(receipt["formal_chapter"]) / name).read_text(encoding="utf-8"))


def inspect_shot_fields(receipt: dict, shot: int, fields=None) -> dict:
    """只读：查看正式章第 shot 镜的指定字段（缺省为常用文案字段）."""
    shots = _shots_by_index(_formal_json(receipt, "script_result.json"))
    if int(shot) not in shots:
        raise ContextError("inspect_shot_missing", "正式章不存在第 %s 镜" % shot)
    keys = tuple(fields) if fields else INSPECT_DEFAULT_FIELDS
    s = shots[int(shot)]
    return {"schema": "production.inspect_shot/1", "shot": int(shot),
            "fields": {k: s.get(k) for k in keys}, "model_sends": 0}


def inspect_audit_issues(receipt: dict, shot=None, severity=None) -> dict:
    """只读：列出正式审计问题，可按镜头号与严重度筛选."""
    audit = _formal_json(receipt, "step01_audit.json")
    rows = []
    for i in audit.get("issues") or []:
        if not isinstance(i, dict):
            continue
        if shot is not None and str(i.get("shot_id")) != str(shot):
            continue
        if severity and str(i.get("severity")) != str(severity):
            continue
        rows.append({"shot_id": i.get("shot_id"), "severity": i.get("severity"),
                     "code": i.get("code"), "field_path": i.get("field_path"),
                     "message": str(i.get("message") or "")})
    return {"schema": "production.inspect_audit/1", "count": len(rows),
            "issues": rows, "model_sends": 0}


def inspect_revoice_diff(receipt: dict, other_script_path) -> dict:
    """只读：与另一份脚本比较，列出发声文本（旁白/台词/字幕）变化的候选镜头."""
    formal = _shots_by_index(_formal_json(receipt, "script_result.json"))
    other_script = json.loads(Path(other_script_path).read_text(encoding="utf-8"))
    other = _shots_by_index(other_script)
    voice = [n for n in sorted(set(formal) & set(other))
             if any(formal[n].get(k) != other[n].get(k) for k in INSPECT_VOICE_KEYS)]
    return {"schema": "production.inspect_revoice/1",
            "formal_shots": len(formal), "other_shots": len(other),
            "only_in_one_side": sorted(set(formal) ^ set(other)),
            "revoice_candidates": voice, "model_sends": 0}


# ---------------------------------------------------------------------------
# 只读诊断（由 .tmp 临时脚本迁入；零模型调用；不写文件）
# ---------------------------------------------------------------------------
def inspect_channel() -> dict:
    """只读：核对文本核验通道的生效配置（不发请求、不输出任何密钥）."""
    import os
    import shared.config  # noqa: F401  加载 .env.content 进环境
    from _text_gen import agent_plan_provider as ap
    from _text_gen import config as tcfg
    base = tcfg.AGENT_PLAN_TEXT_BASE_URL
    return {"schema": "production.inspect_channel/1", "base_url": base,
            "endpoint": base.rstrip("/") + "/chat/completions",
            "subscription": bool(ap.is_subscription_endpoint(base)),
            "model": tcfg.AGENT_PLAN_TEXT_MODEL,
            "max_tokens": tcfg.CONTENT_VERIFY_MAX_TOKENS,
            "audit_provider_env": os.environ.get("AUDIT_TEXT_PROVIDER"),
            "repair_provider_env": os.environ.get("REPAIR_TEXT_PROVIDER"),
            "model_sends": 0}


def inspect_novel(receipt: dict, *, keywords=None, head=None, novel_file=None) -> dict:
    """只读：查看本章原文的开头几行，或含指定关键词的原文行（按章号读取，不依赖写死章节）."""
    chapter = int((receipt.get("scope") or {}).get("chapter") or 1)
    text = _read_novel_text(chapter, novel_file)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    out = {"schema": "production.inspect_novel/1", "chapter": chapter,
           "line_count": len(lines), "model_sends": 0}
    if head:
        out["head"] = lines[:int(head)]
    if keywords:
        out["matches"] = [{"line_no": i, "text": ln} for i, ln in enumerate(lines)
                          if any(k in ln for k in keywords)]
    return out


def scan_cross_field(root) -> dict:
    """只读：遍历目录下所有 script_result.json，统计跨字段确定性检查的命中（零模型调用）."""
    from collections import Counter
    from step01_script_gen.cross_field_checks import cross_field_issues
    totals: Counter = Counter()
    scripts = []
    for path in sorted(Path(root).rglob("script_result.json")):
        try:
            script = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(script, dict) or not script.get("shots"):
            continue
        issues, failures = cross_field_issues(script)
        hits = Counter(i.code for i in issues)
        totals.update(hits)
        scripts.append({"path": str(path), "shots": len(script["shots"]),
                        "hits": dict(hits), "failures": len(failures)})
    return {"schema": "production.scan_cross_field/1", "root": str(Path(root)),
            "scripts": scripts, "totals": dict(totals), "model_sends": 0}


def plan_ledger(script_path, ledger_path) -> dict:
    """只读：按台账计算增量送审集合（不调用模型、不写台账）."""
    from shared.shot_ledger import plan_incremental
    script = json.loads(Path(script_path).read_text(encoding="utf-8"))
    ledger = json.loads(Path(ledger_path).read_text(encoding="utf-8"))
    # 接受完整审计产物（台账在 shot_ledger 子字段）或裸台账；直接传审计会误判 context_changed。
    if isinstance(ledger, dict) and isinstance(ledger.get("shot_ledger"), dict):
        ledger = ledger["shot_ledger"]
    plan = plan_incremental(ledger, script)
    return {"schema": "production.ledger_plan/1", **plan, "model_sends": 0}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="从 step01 采纳凭据建立后续运行上下文")
    ap.add_argument("--receipt", default=None, help="step01_adoption.json 路径（章节类命令必填）")
    ap.add_argument("--check-channel", action="store_true",
                    help="只读：核对文本核验通道的生效配置（不发请求、不输出密钥）")
    ap.add_argument("--novel-lines", default=None, metavar="K1,K2",
                    help="只读：列出本章原文中含任一关键词的行（配合 --receipt）")
    ap.add_argument("--novel-head", type=int, default=None, metavar="N",
                    help="只读：列出本章原文前 N 行（配合 --receipt）")
    ap.add_argument("--scan-cross-field", default=None, metavar="ROOT",
                    help="只读：遍历 ROOT 下所有 script_result.json 统计跨字段命中")
    ap.add_argument("--ledger-plan", default=None, metavar="SCRIPT",
                    help="只读：按 --ledger-file 台账计算增量送审集合")
    ap.add_argument("--ledger-file", default=None, metavar="LEDGER",
                    help="配合 --ledger-plan：台账 JSON 路径")
    ap.add_argument("--write-record", action="store_true", help="写运行记录（默认路径见 --record-out）")
    ap.add_argument("--record-out", default=None, help="运行记录路径（默认 <正式章>/_production/run_context.json）")
    ap.add_argument("--phase", action="append", default=None, metavar="ID=STATE",
                    help="更新阶段状态，如 --phase P02=completed（可重复）")
    ap.add_argument("--expect-chapter", type=int, default=None, help="额外核对章号")
    ap.add_argument("--print-record", action="store_true",
                    help="只把运行记录 JSON 打到 stdout（沙箱不允许子进程写 output/ 时，"
                         "交由上层用文件 API 落盘；内容与 --write-record 同一构造函数）")
    ap.add_argument("--refresh-gate", action="store_true",
                    help="零模型调用重签 step01 门禁（重建 quality/audit/commit/adoption）")
    ap.add_argument("--print-refresh", action="store_true",
                    help="配合 --refresh-gate：只把四份产物 JSON 打到 stdout，由上层落盘")
    ap.add_argument("--export-handoff", action="store_true",
                    help="导出本正式章的章末持久状态 chapter_handoff_state.json（零模型调用）")
    ap.add_argument("--check-handoff", default=None, metavar="HANDOFF_JSON",
                    help="只读：用上一章交接状态校验本章开篇（零模型调用，不写文件）")
    ap.add_argument("--adopt-candidate", default=None, metavar="DIR",
                    help="台账采纳：把通过镜头台账校验的隔离候选目录正式采纳到本章（备份→原子替换→回读）")
    ap.add_argument("--inspect-shot", type=int, default=None, metavar="N",
                    help="只读：查看正式章第 N 镜字段（配合 --inspect-fields，逗号分隔）")
    ap.add_argument("--inspect-fields", default=None, metavar="F1,F2",
                    help="配合 --inspect-shot：要查看的字段名")
    ap.add_argument("--inspect-audit", action="store_true",
                    help="只读：列出正式审计问题（可配合 --shot、--severity 筛选）")
    ap.add_argument("--severity", default=None,
                    help="配合 --inspect-audit：按严重度筛选（如 visual_risk、advisory）")
    ap.add_argument("--inspect-revoice", default=None, metavar="SCRIPT",
                    help="只读：与另一份脚本比较，列出发声文本变化的重配音候选镜头")
    ap.add_argument("--precheck-candidate", default=None, metavar="DIR",
                    help="只读预检：候选是否满足台账采纳条件（零模型；判据与 --adopt-candidate 同源）")
    ap.add_argument("--novel-file", default=None,
                    help="重签时读取的原文文件（默认沿用 step01 入口的默认小说路径）")
    ap.add_argument("--apply-shot-patch", default=None, metavar="PATCH",
                    help="应用单镜画面字段补丁（JSON；零模型调用，默认 dry-run）")
    ap.add_argument("--shot", type=int, default=None, help="配合 --apply-shot-patch 的镜头号")
    ap.add_argument("--write", action="store_true", help="配合 --apply-shot-patch：落盘脚本与四份门禁")
    ap.add_argument("--run", action="store_true",
                    help="核验通过后用同一套 env 启动子进程：--run -- python step02a_frame_gen/main.py ...")
    # `--run -- <cmd>` 必须在 argparse 之前手工切开：argparse 会把 `--` 当成"选项结束"，
    # REMAINDER 拿不到后面的命令（实测报 unrecognized arguments）。
    raw = list(sys.argv[1:] if argv is None else argv)
    run_cmd: list = []
    if "--run" in raw:
        cut = raw.index("--run")
        run_cmd = raw[cut + 1:]
        if run_cmd and run_cmd[0] == "--":
            run_cmd = run_cmd[1:]
        raw = raw[:cut] + ["--run"]
    args = ap.parse_args(raw)

    # 不需要章节凭据的只读诊断：在加载 receipt 之前分派
    if args.check_channel:
        _print_json(inspect_channel())
        return 0
    if args.scan_cross_field:
        _print_json(scan_cross_field(args.scan_cross_field))
        return 0
    if args.ledger_plan:
        if not args.ledger_file:
            _print_json({"schema": "production.error/1", "ok": False,
                         "error": {"code": "ledger_file_missing", "message": "--ledger-plan 需要 --ledger-file"}})
            return 2
        _print_json(plan_ledger(args.ledger_plan, args.ledger_file))
        return 0
    if args.novel_lines or args.novel_head:
        if not args.receipt:
            _print_json({"schema": "production.error/1", "ok": False,
                         "error": {"code": "receipt_required", "message": "--novel-lines/--novel-head 需要 --receipt"}})
            return 2
        kws = [k.strip() for k in args.novel_lines.split(",") if k.strip()] if args.novel_lines else None
        _print_json(inspect_novel(load_receipt(args.receipt), keywords=kws,
                                  head=args.novel_head, novel_file=args.novel_file))
        return 0
    try:
        if not args.receipt:
            raise ContextError("receipt_required", "该命令需要 --receipt（step01_adoption.json）")
        receipt = load_receipt(args.receipt)
        env_plan = context_env(receipt)
        unknown = sorted(k for k in (receipt.get("effective_config") or {}) if k not in CONFIG_KEYS)
        if args.expect_chapter is not None:
            got = int((receipt.get("scope") or {}).get("chapter") or 0)
            if got != args.expect_chapter:
                raise ContextError("chapter_request_mismatch",
                                   "请求第 %d 章，凭据是第 %d 章" % (args.expect_chapter, got))
        if args.export_handoff:
            _print_json(export_handoff_formal(receipt))
            return 0
        if args.check_handoff:
            result = check_handoff_entry(receipt, args.check_handoff)
            _print_json(result)
            return 0
        if args.inspect_shot is not None:
            fields = [f.strip() for f in args.inspect_fields.split(",")] if args.inspect_fields else None
            _print_json(inspect_shot_fields(receipt, args.inspect_shot, fields))
            return 0
        if args.inspect_audit:
            _print_json(inspect_audit_issues(receipt, shot=args.shot, severity=args.severity))
            return 0
        if args.inspect_revoice:
            _print_json(inspect_revoice_diff(receipt, args.inspect_revoice))
            return 0
        if args.precheck_candidate:
            result = precheck_adoption_candidate(receipt, args.precheck_candidate,
                                                 novel_file=args.novel_file)
            _print_json(result)
            return 0 if result.get("ok") else 1
        if args.adopt_candidate:
            result = adopt_ledger_candidate(receipt, args.adopt_candidate, novel_file=args.novel_file)
            _print_json(result)
            return 0
        if args.apply_shot_patch:
            if args.shot is None:
                raise ContextError("shot_patch_shot_missing", "--apply-shot-patch 需要 --shot")
            patch_path = Path(args.apply_shot_patch)
            try:
                patch = json.loads(patch_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ContextError("shot_patch_unreadable", "补丁不可读：%s" % exc) from exc
            ch = Path(receipt["formal_chapter"])
            script_path = ch / "script_result.json"
            script = json.loads(script_path.read_text(encoding="utf-8"))
            new_script, patch_meta = apply_shot_patch(script, patch, args.shot)
            files, adoption, revision = build_shot_patch_gate(
                receipt, new_script, patch_meta=patch_meta, novel_file=args.novel_file)
            if not args.write:
                _print_json({"schema": "production.shot_patch/1", "ok": True,
                             "dry_run": True, "revision": revision,
                             "before_revision": receipt.get("script_revision"),
                             "meta": patch_meta})
                return 0
            written = apply_refreshed_gate(
                receipt, files, script_payload=new_script, label="shot_patch")
            # 修订号已变：章末交接必须同步重导，否则下一章会报 handoff_prior_mismatch。
            handoff_export = export_handoff_formal(receipt)
            record_dir = ch / "_production" / "shot_patches"
            record_dir.mkdir(parents=True, exist_ok=True)
            stamp = _now().replace(":", "").replace("+", "_")
            from shared.json_io import atomic_dump_json
            atomic_dump_json(record_dir / ("shot_patch_%s.json" % stamp), {
                "schema": "production.shot_patch_record/1", "at": _now(),
                "meta": patch_meta, "before_revision": receipt.get("script_revision"),
                "after_revision": revision, "patch": patch}, ensure_ascii=False, indent=2)
            receipt.update({"script_revision": revision,
                            "formal_sha256": adoption.get("formal_sha256") or {}})
            print(json.dumps({"schema": "production.shot_patch/1", "ok": True,
                              "written": written, "revision": revision,
                              "handoff": handoff_export.get("path"),
                              "meta": patch_meta, "model_sends": 0}, ensure_ascii=False))

        refreshed = None
        if args.refresh_gate:
            files = build_refreshed_gate(receipt, novel_file=args.novel_file)
            if args.print_refresh:
                _print_json({"schema": "production.gate_refresh/1", "ok": True,
                             "formal_chapter": receipt["formal_chapter"],
                             "files": files})
                return 0
            refreshed = apply_refreshed_gate(receipt, files)
        verified = verify(receipt)
    except ContextError as exc:
        _print_json({"schema": "production.run_context.failure/1", **exc.payload()})
        return 2

    result = {"schema": "production.run_context.verify/1", "ok": True,
              "receipt": receipt["_receipt_path"],
              "context_env": env_plan, "verified": verified}
    if unknown:
        result["ignored_config_keys"] = unknown
    if refreshed:
        result["gate_refresh"] = {"schema": "production.gate_refresh/1",
                                  "written": refreshed, "model_sends": 0}

    if args.run:
        cmd = list(run_cmd)
        if not cmd:
            _print_json({"schema": "production.run_context.failure/1",
                         "code": "run_command_missing",
                         "message": "--run 后面没有命令"})
            return 3
        env = dict(os.environ)
        env.update(env_plan)
        result["run"] = {"command": cmd, "env_keys": sorted(env_plan)}
        _print_json(result)
        sys.stdout.flush()
        return subprocess.call(cmd, cwd=str(ROOT), env=env)

    if args.print_record:
        out = Path(args.record_out) if args.record_out else default_record_path(receipt)
        existing = load_record(out) or {}
        phases = dict(existing.get("phases") or {k: "pending" for k in DEFAULT_PHASES})
        phases.update(parse_phase_updates(args.phase))
        record = build_record(receipt, verified, phases=phases)
        if existing.get("created_at"):
            record["first_created_at"] = existing["created_at"]
        _print_json(record)
        return 0

    if args.write_record or args.phase:
        out = Path(args.record_out) if args.record_out else default_record_path(receipt)
        existing = load_record(out) or {}
        phases = dict(existing.get("phases") or {k: "pending" for k in DEFAULT_PHASES})
        phases.update(parse_phase_updates(args.phase))
        record = build_record(receipt, verified, phases=phases)
        if existing.get("created_at"):
            record["first_created_at"] = existing["created_at"]
        path = write_record(out, record)
        result["record"] = {"path": str(path),
                            "phases": {k: record["phases"].get(k, "pending") for k in DEFAULT_PHASES}}

    _print_json(result)
    return 0


def refresh_isolated_quality(chapter_dir) -> dict:
    """SC4：隔离副本内**重算**确定性质量门（零模型调用；只允许 `.tmp/` 下的章节）。

    正式 `output/` 下的章节一律拒绝。采纳凭据在副本内改写到隔离路径后，按当前规则
    真实重算 quality 报告；只有 PASS 且无 blocking 才写回副本的 step01_quality.json。
    不改写审计、commit、采纳凭据的修订号，也不把旧报告的修订号直接改掉。
    """
    import copy
    import json
    from shared.json_io import atomic_dump_json
    ch = Path(chapter_dir).resolve()
    iso_root = (Path(__file__).resolve().parent.parent / ".tmp").resolve()
    try:
        ch.relative_to(iso_root)
    except ValueError:
        raise ContextError("isolated_refresh_outside_tmp",
                           "只允许刷新 .tmp/ 隔离副本，拒绝：%s" % ch) from None
    receipt_path = ch / "step01_adoption.json"
    if not receipt_path.is_file():
        raise ContextError("isolated_receipt_missing", "副本缺少采纳凭据：%s" % receipt_path)
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContextError("isolated_receipt_corrupt", "副本采纳凭据无法读取/解析：%s" % exc) from None
    if not isinstance(receipt, dict):
        raise ContextError("isolated_receipt_corrupt", "副本采纳凭据不是 JSON 对象")
    if len(ch.parents) < 3:
        raise ContextError("isolated_base_outside_tmp", "副本路径层级不足：%s" % ch)
    base = ch.parents[2]  # <base>/<小说>/<部>/<章>
    try:
        base.relative_to(iso_root)
    except ValueError:
        raise ContextError("isolated_base_outside_tmp", "输出根不在 .tmp/ 下：%s" % base) from None
    iso_receipt = copy.deepcopy(receipt)
    iso_receipt["formal_chapter"] = str(ch)
    iso_receipt["output_base_override"] = str(base)
    quality = recompute_step01_quality(iso_receipt)
    if quality.get("status") != "PASS" or quality.get("blocking"):
        raise ContextError(
            "isolated_quality_blocked",
            "副本确定性质量门未通过（status=%s blocking=%s）" % (
                quality.get("status"), quality.get("blocking")),
            categories=quality.get("blocking_categories") or [])
    atomic_dump_json(ch / "step01_quality.json", quality, ensure_ascii=False, indent=2)
    return {"ok": True, "chapter": str(ch), "status": quality.get("status"),
            "script_revision": quality.get("script_revision"), "model_sends": 0}


if __name__ == "__main__":
    raise SystemExit(main())

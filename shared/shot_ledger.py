# -*- coding: utf-8 -*-
"""镜头级审计台账（计划阶段 2：按镜头内容哈希锁定 + 增量复审）。

问题：每改 1 镜就要整章重审，未改动镜头会因模型波动冒出新的 visual_risk，
整章审计的修订号永远对不上，循环不收敛。

机制（纯计算，零模型调用，本模块不发请求、不写盘）：
  1. `build_ledger`：整章审计结束后，按每镜规范内容哈希登记 PASS / BLOCK；
     整章级（无 shot_id）的 blocking 单独记在 `global_blocking`。
  2. `plan_incremental`：修改后对比哈希，决定送审集合 = 改动镜 ∪ 仍为 BLOCK 的镜
     ∪ 它们的紧邻前后镜（保证跨镜衔接仍受检）；其余未改动且 PASS 的镜直接锁定沿用。
  3. `merge_incremental`：只采纳送审镜的 issues，锁定镜的任何新波动一律丢弃，
     产出新台账。
  4. `verify_ledger`：门禁校验。以下任一成立即拒收：
     - 台账哈希与当前稿件不符（已通过的镜被偷改而未复审）；
     - 任一镜不是 PASS（未闭合 blocking）；
     - 存在整章级 blocking；
     - 镜头增删（台账与稿件的镜头集合不同）；
     - 规则指纹与当前门禁不一致。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

LEDGER_SCHEMA = "step01.shot_audit_ledger/1"
BLOCKING_SEVERITIES = ("hard", "visual_risk", "blocking")
HOOK_KEY = "hook"
# 章级上下文 = 顶层除镜头与派生字段外的全部内容（角色、道具、场景、大纲、风格…）。
# 派生字段（总时长、时间线、修订号）随镜头变化，不计入，避免单镜改时长就让整章失效。
CONTEXT_EXCLUDED = frozenset({"shots", "hook", "script_revision", "shot_count",
                              "total_duration", "total_effective_duration", "timeline"})


def shot_hash(shot: dict) -> str:
    """镜头的规范内容哈希：键排序、紧凑 JSON；任何字段改动都会改变哈希。"""
    text = json.dumps(shot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# 语义判定身份只绑定**审计**侧：审计系统提示词与构建、定向项（final_audit）。
# 不得使用 quality_issues.PROMPT_SOURCE_FINGERPRINT：它按字节覆盖 prompts.py / outline.py /
# main.py / orchestrator/* / prompts/*，即生成与修复提示词，改它会误伤已审台账。
SEMANTIC_AUDIT_SOURCES = ("step01_script_gen/audit.py",
                          "step01_script_gen/orchestrator/final_audit.py")


_DIRECTOR_SEMANTIC_SOURCES = ("step01_script_gen/director_closure.py",
                              "step01_v2/handoff_evidence.py")
_DIRECTOR_PRIVATE_PREFIXES = ("_director_", "_DIRECTOR_", "_OPTIONAL_DIRECTOR_", "_VERIFY_PROP_",
                               "_VERIFY_UNLOCATED", "_VERIFY_LOCATED")


def current_semantic_identity(script: dict | None = None) -> dict:
    """语义判定身份：审计提示词版本 + 审计源文件（AST 归一化）摘要。审计口径变即变。"""
    from step01_script_gen.audit import audit_prompt_version
    from step01_script_gen.quality_issues import _module_ast_digest
    root = Path(__file__).resolve().parent.parent
    from step01_script_gen.director_projection import is_director_projection
    director = is_director_projection(script or {})
    paths = SEMANTIC_AUDIT_SOURCES + (_DIRECTOR_SEMANTIC_SOURCES if director else ())
    digests = {rel: _module_ast_digest(
        root / rel, omit_prefixes=() if director else _DIRECTOR_PRIVATE_PREFIXES,
    ).hex() for rel in paths}
    return {"profile": "director" if director else "default",
            "audit_prompt_version": str(audit_prompt_version(director=director)),
            "audit_sources": digests}


#: 仅当审计源码变动经核验为「纯无损序列化 / 离线诊断重构」（不改变任何语义审查规则、
#: 输出 schema、定向审查项或字段覆盖范围）时，才在此登记 `(old_standard, new_standard)`。
SEMANTIC_STANDARD_COMPAT_PAIRS: frozenset[tuple[str, str]] = frozenset({
    # R5-C (da3fa97e): audit.py 无损紧凑 JSON 序列化 + audit_prompt_cost_breakdown 离线拆解
    (
        "9735ec644ae95d618c197e615503b9f332dea264b7d0f38e8e903e2450817ae1",
        "7e14260101a9687dc9ba91e7349f5adf1ffe931c9535adce1b41d7c0a02b42c0",
    ),
})


def semantic_standard_matches(recorded: str, expected: str) -> bool:
    rec = str(recorded or "").strip()
    exp = str(expected or "").strip()
    if not rec or not exp:
        return False
    return rec == exp or (rec, exp) in SEMANTIC_STANDARD_COMPAT_PAIRS


def semantic_standard_compatible(audit: dict, script: dict) -> bool:
    """核验审计记录的 `semantic_standard` 与当前标准一致或属于已登记的无损迁移对."""
    actual = str((audit or {}).get("semantic_standard") or "").strip()
    expected = current_semantic_standard(script)
    if not actual:
        return False
    if actual == expected:
        return True
    if (actual, expected) not in SEMANTIC_STANDARD_COMPAT_PAIRS:
        return False
    from step01_script_gen.audit import audit_prompt_version
    from step01_script_gen.director_projection import is_director_projection
    director = is_director_projection(script or {})
    return str((audit or {}).get("audit_prompt_version") or "").strip() == str(
        audit_prompt_version(director=director)
    )


def current_semantic_standard(script: dict) -> str:
    return semantic_hash(current_semantic_identity(script))


def semantic_hash(identity: dict) -> str:
    text = json.dumps(identity or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def audit_inputs_hash(novel_text: str, plan: dict | None) -> str:
    """Freeze original text and the concrete planning input independently of shot revisions."""
    return semantic_hash({"novel_text": novel_text or "", "plan": plan or {}})


def _norm_key(value) -> str:
    text = str(value if value is not None else "").strip()
    return str(int(text)) if text.isdigit() else text


def context_hash(script: dict) -> str:
    """章级上下文身份：任一非派生顶层字段变化（角色、大纲、道具…）都改变此哈希。"""
    ctx = {k: v for k, v in (script or {}).items() if k not in CONTEXT_EXCLUDED}
    text = json.dumps(ctx, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _script_entries(script: dict) -> dict:
    """稿件中全部需要登记的条目：`{key: shot_dict}`，hook（若存在）使用 HOOK_KEY。"""
    out: dict = {}
    hook = script.get("hook")
    if isinstance(hook, dict):
        out[HOOK_KEY] = hook
    for shot in script.get("shots") or []:
        if isinstance(shot, dict):
            out[_norm_key(shot.get("index"))] = shot
    return out


def _is_blocking(issue: dict) -> bool:
    return str((issue or {}).get("severity") or "").strip() in BLOCKING_SEVERITIES


def audit_key(value) -> str:
    """审计协议与台账的统一键：钩子在协议里是 shot_id "0"，台账里是 HOOK_KEY。"""
    text = str(value if value is not None else "").strip()
    if text in ("0", HOOK_KEY):
        return HOOK_KEY
    return _norm_key(text)


def _issue_key(issue: dict):
    raw = (issue or {}).get("shot_id")
    if raw is None or str(raw).strip() == "":
        return None
    return audit_key(raw)


def issue_keys(issue: dict) -> set:
    """问题关联的全部镜头键：主 shot_id、修复目标 repair_targets、related_shot_ids 的并集。"""
    keys: set = set()
    primary = _issue_key(issue)
    if primary is not None:
        keys.add(primary)
    for target in (issue or {}).get("repair_targets") or []:
        if isinstance(target, dict) and str(target.get("shot_id") or "").strip():
            keys.add(audit_key(target["shot_id"]))
    for raw in (issue or {}).get("related_shot_ids") or []:
        if str(raw or "").strip():
            keys.add(audit_key(raw))
    return keys


def _global_summary(issue: dict) -> dict:
    return {"code": issue.get("code"), "severity": issue.get("severity"),
            "message": str(issue.get("message") or "")[:200]}


def _blocking_by_key(issues: list, keys: set | None = None):
    """blocking 条目按镜头分组；`keys` 非空时只采纳这些镜头（增量合并用）。"""
    by_key: dict = {}
    global_open: list = []
    for issue in issues or []:
        if not isinstance(issue, dict) or not _is_blocking(issue):
            continue
        key = _issue_key(issue)
        if key is None:
            global_open.append(_global_summary(issue))
        elif keys is None or key in keys:
            by_key.setdefault(key, []).append(_global_summary(issue))
    return by_key, global_open


def _blocking_by_scope(issues: list, scope: set):
    """增量合并用：与送审范围有关联（主镜头或修复目标）的 blocking 问题才采纳。

    问题归属于其主镜头；主镜头不在送审范围内（锁定镜）时仍挂在它上面，使该镜变为 BLOCK，
    而不是因为问题的修复目标落在送审镜上就被静默丢弃。无任何镜头归属的整章级问题单独返回。
    """
    by_key: dict = {}
    global_open: list = []
    for issue in issues or []:
        if not isinstance(issue, dict) or not _is_blocking(issue):
            continue
        keys = issue_keys(issue)
        if not keys:
            global_open.append(_global_summary(issue))
            continue
        if not (keys & scope):
            continue
        primary = _issue_key(issue)
        for key in ({primary} if primary is not None else (keys & scope)):
            by_key.setdefault(key, []).append(_global_summary(issue))
    return by_key, global_open


def build_ledger(script: dict, issues: list, *, rule_fingerprint: str,
                 audit_run: str = "", semantic_identity: dict | None = None,
                 audit_inputs: str = "") -> dict:
    """整章审计后生成台账（每镜 PASS/BLOCK + 整章级 blocking）。"""
    blocked, global_open = _blocking_by_key(issues)
    shots = {}
    for key, shot in _script_entries(script).items():
        shots[key] = {
            "shot_hash": shot_hash(shot),
            "status": "BLOCK" if key in blocked else "PASS",
            "open_blocking": blocked.get(key, []),
            "audit_run": audit_run,
        }
    return {"schema": LEDGER_SCHEMA, "rule_source_fingerprint": rule_fingerprint,
            "context_hash": context_hash(script),
            **({"audit_inputs_hash": audit_inputs} if audit_inputs else {}),
            "semantic_hash": semantic_hash(semantic_identity) if semantic_identity is not None else None,
            "shots": shots, "global_blocking": global_open, "audit_run": audit_run}


def _neighbors(key: str, present: set) -> set:
    if key == HOOK_KEY or not key.lstrip("-").isdigit():
        return set()
    n = int(key)
    return {str(x) for x in (n - 1, n + 1) if str(x) in present}


def plan_incremental(ledger: dict, script: dict, *, semantic_identity: dict | None = None,
                     audit_inputs: str = "") -> dict:
    """决定本轮送审集合。返回 {to_audit, locked, changed, blocked, removed, global_open}。"""
    current = {k: shot_hash(v) for k, v in _script_entries(script).items()}
    recorded = (ledger or {}).get("shots") or {}
    changed = {k for k, h in current.items()
               if k not in recorded or recorded[k].get("shot_hash") != h}
    blocked = {k for k in current
               if k in recorded and recorded[k].get("status") == "BLOCK"}
    seeds = changed | blocked
    to_audit = set(seeds)
    for key in seeds:
        to_audit |= _neighbors(key, set(current))
    context_changed = ((ledger or {}).get("context_hash") != context_hash(script)
                       or bool(audit_inputs and (ledger or {}).get("audit_inputs_hash") != audit_inputs))
    semantic_changed = (semantic_identity is not None and
                        (ledger or {}).get("semantic_hash") != semantic_hash(semantic_identity))
    if context_changed or semantic_changed:
        to_audit = set(current)  # 章级上下文或语义判定口径变化：整章重审
    if (ledger or {}).get("global_blocking"):
        to_audit |= set(current)  # 整章级 blocking 没有镜头归属，只能整章重判
    locked = {k for k in current
              if k not in to_audit and recorded.get(k, {}).get("status") == "PASS"
              and recorded[k].get("shot_hash") == current[k]}
    removed = set(recorded) - set(current)
    return {"to_audit": sorted(to_audit, key=_sort_key),
            "locked": sorted(locked, key=_sort_key),
            "changed": sorted(changed, key=_sort_key),
            "blocked": sorted(blocked, key=_sort_key),
            "removed": sorted(removed, key=_sort_key),
            "context_changed": context_changed,
            "semantic_changed": semantic_changed,
            "global_open": list((ledger or {}).get("global_blocking") or [])}


def _sort_key(key: str):
    return (0, int(key)) if key.lstrip("-").isdigit() else (1, key)


def merge_incremental(ledger: dict, script: dict, issues: list, to_audit,
                      *, rule_fingerprint: str, audit_run: str = "",
                      semantic_identity: dict | None = None, audit_inputs: str = "") -> dict:
    """合并增量复审：送审镜采纳新结论，锁定镜沿用原台账，其余新波动丢弃。"""
    scope = {audit_key(k) for k in to_audit}
    plan = plan_incremental(ledger, script, semantic_identity=semantic_identity, audit_inputs=audit_inputs)
    all_keys = set(_script_entries(script))
    if (plan["context_changed"] or plan["semantic_changed"]) and not scope >= all_keys:
        raise ValueError("chapter context or semantic identity changed: merge must cover the whole chapter")
    locked = set(plan["locked"])
    blocked, global_open = _blocking_by_scope(issues, scope)
    # 锁定镜若被送审问题关联为阻断，按 BLOCK 记录并进入下一轮重审，不得沿用 PASS。
    scope_eff = scope | set(blocked)
    recorded = (ledger or {}).get("shots") or {}
    shots = {}
    for key, shot in _script_entries(script).items():
        h = shot_hash(shot)
        if key in locked and key not in blocked:
            shots[key] = dict(recorded[key])
            continue
        if key not in scope_eff:
            raise ValueError("shot %s is neither locked nor in audit scope" % key)
        shots[key] = {"shot_hash": h,
                      "status": "BLOCK" if key in blocked else "PASS",
                      "open_blocking": blocked.get(key, []),
                      "audit_run": audit_run}
    # 整章级 blocking：只要本轮送审覆盖了整章（scope 为全部镜头）才以本轮为准，
    # 否则沿用台账中已有的整章 blocking（它不属于任何单镜，不能因局部复审被静默清掉）。
    if scope >= set(_script_entries(script)):
        new_global = global_open
    else:
        new_global = list((ledger or {}).get("global_blocking") or [])
        new_global += [g for g in global_open if g not in new_global]
    return {"schema": LEDGER_SCHEMA, "rule_source_fingerprint": rule_fingerprint,
            "context_hash": context_hash(script),
            **({"audit_inputs_hash": audit_inputs} if audit_inputs else {}),
            "semantic_hash": semantic_hash(semantic_identity) if semantic_identity is not None else None,
            "shots": shots, "global_blocking": new_global, "audit_run": audit_run}


def verify_ledger(ledger: dict, script: dict, *, rule_fingerprint: str | None = None,
                  semantic_identity: dict | None = None) -> list:
    """门禁校验。返回问题列表，空列表表示放行。"""
    problems: list = []
    if not isinstance(ledger, dict) or ledger.get("schema") != LEDGER_SCHEMA:
        return ["shot ledger missing or wrong schema"]
    if rule_fingerprint is not None and ledger.get("rule_source_fingerprint") != rule_fingerprint:
        problems.append("ledger rule fingerprint %s != gate %s" % (
            ledger.get("rule_source_fingerprint"), rule_fingerprint))
    if semantic_identity is not None:
        if not ledger.get("semantic_hash"):
            problems.append("ledger has no semantic judging identity")
        elif not semantic_standard_matches(str(ledger.get("semantic_hash") or ""), semantic_hash(semantic_identity)):
            problems.append("semantic judging identity (prompt/criteria) changed since audit")
    if not ledger.get("context_hash"):
        problems.append("ledger has no chapter context identity")
    elif ledger.get("context_hash") != context_hash(script):
        problems.append("chapter context (characters/outline/assets) changed since audit")
    if ledger.get("global_blocking"):
        problems.append("ledger has %d whole-chapter blocking item(s)" % len(ledger["global_blocking"]))
    recorded = ledger.get("shots") or {}
    current = _script_entries(script)
    for key in sorted(set(recorded) - set(current), key=_sort_key):
        problems.append("shot %s recorded in ledger but missing from script" % key)
    for key, shot in sorted(current.items(), key=lambda kv: _sort_key(kv[0])):
        entry = recorded.get(key)
        if entry is None:
            problems.append("shot %s not in ledger" % key)
            continue
        if entry.get("shot_hash") != shot_hash(shot):
            problems.append("shot %s content changed without re-audit" % key)
        if entry.get("status") != "PASS":
            problems.append("shot %s is %s" % (key, entry.get("status")))
    return problems
